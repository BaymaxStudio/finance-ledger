"""把 UTF-8 CSV 转为待导入记录，整份通过校验后才返回。"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path


_FIELDS = (
    "date", "amount", "account", "description", "category", "kind",
    "external_id", "currency", "debit", "credit",
)
_OPTIONS = {"columns", "date_format", "expense_positive", "account", "currency"}
_AMOUNT = re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?")
_INVALID_UTF8 = re.compile(r"[\udc80-\udcff]")


def _currency(text: str) -> str:
    if text and not re.fullmatch(r"[A-Za-z]{3}", text):
        raise ValueError("币种须为三个英文字母，例如 CNY")
    return text.upper()


def _options(mapping: dict | None) -> dict:
    if mapping is None:
        mapping = {}
    if not isinstance(mapping, dict) or mapping.keys() - _OPTIONS:
        raise ValueError("映射配置须为 JSON 对象，且只含支持的选项")
    columns = mapping.get("columns", {})
    if not isinstance(columns, dict) or columns.keys() - set(_FIELDS):
        raise ValueError("columns 须为对象，键应为支持的字段名")
    if any(not isinstance(name, str) or not name.strip() or "\0" in name for name in columns.values()):
        raise ValueError("映射的列名须为非空字符串")
    if ("debit" in columns) != ("credit" in columns):
        raise ValueError("借贷分列时须同时指定 debit 和 credit")
    if "amount" in columns and "debit" in columns:
        raise ValueError("amount 与借贷分列不能同时指定")
    opts = {"account": "", "currency": "", "expense_positive": False,
            "date_format": "%Y-%m-%d", **mapping}
    opts["columns"] = {key: name.strip() for key, name in columns.items()}
    if type(opts["expense_positive"]) is not bool:
        raise ValueError("expense_positive 须为布尔值")
    for key in ("account", "currency", "date_format"):
        if key in mapping and (not isinstance(opts[key], str) or not opts[key].strip() or "\0" in opts[key]):
            raise ValueError(f"{key} 须为非空字符串")
        opts[key] = opts[key].strip()
    opts["currency"] = _currency(opts["currency"])
    fmt = opts["date_format"]
    directives = re.findall(r"%[A-Za-z%]", fmt)
    if (not {"%Y", "%m", "%d"}.issubset(directives)
            or not set(directives) <= {"%Y", "%m", "%d", "%H", "%M", "%S", "%f"}
            or len(directives) != len(set(directives)) or fmt.count("%") != len(directives)):
        raise ValueError("date_format 须包含 %Y、%m、%d，时间可用 %H、%M、%S、%f")
    # strptime 会把 2026111 猜作 11 月 1 日，无法排除原意为 1 月 11 日。
    # 无分隔符的连续字段要求补零，明确分隔的自定义日期仍允许一位月、日。
    parts = re.split(r"(%[A-Za-z])", fmt)
    pattern = []
    for idx, part in enumerate(parts):
        if idx % 2 == 0:
            pattern.append(re.escape(part))
            continue
        adjacent = (idx > 1 and not parts[idx - 1]) or (idx < len(parts) - 2 and not parts[idx + 1])
        width = "{2}" if adjacent or fmt == "%Y-%m-%d" else "{1,2}"
        pattern.append("[0-9]" + {"%Y": "{4}", "%f": "{1,6}"}.get(part, width))
    opts["date_pattern"] = re.compile("".join(pattern))
    return opts


def _column_names(header: list[str], opts: dict) -> dict[str, str]:
    if not header or not all(header) or len(header) != len(set(header)):
        raise ValueError("第 1 行缺少表头、列名为空或列名重复")
    columns = opts["columns"]
    names = {key: columns.get(key, key) for key in _FIELDS}
    # 只比较真实存在的列，防止同一列既被当作金额又被当作账户等。
    selected = {key: name for key, name in names.items() if name in header}
    if len(set(selected.values())) != len(selected):
        raise ValueError("第 1 行的同一列不能映射给多个字段")
    required = {"date", *columns}
    if not opts["account"]:
        required.add("account")
    if "debit" in selected or "credit" in selected:
        required.update(("debit", "credit"))
        if "amount" in selected or opts["expense_positive"]:
            raise ValueError("第 1 行使用借贷分列时，不能同时使用 amount 或正数支出模式")
    else:
        required.add("amount")
    if missing := sorted(required - selected.keys()):
        raise ValueError(f"第 1 行缺少对应列 {', '.join(missing)}，请检查表头或映射")
    return selected


def _minor_units(text: str) -> int:
    if not _AMOUNT.fullmatch(text):
        raise ValueError("金额应为十进制数字，最多两位小数，千分位须每三位一组")
    value = Decimal(text.replace(",", ""))
    if value.adjusted() > 16:
        raise ValueError("金额超出可存储范围")
    # 比例换算使用整数，独立于调用方的 Decimal 精度设置。
    numerator, denominator = value.as_integer_ratio()
    minor = numerator * 100 // denominator
    if abs(minor) > 2**63 - 1:
        raise ValueError("金额超出可存储范围")
    return minor


def _signed_amount(row: dict[str, str], opts: dict) -> int:
    if "amount" in row:
        amount = _minor_units(row["amount"])
        if opts["expense_positive"]:
            amount = -amount
    else:
        debit = _minor_units(row["debit"] or "0")
        credit = _minor_units(row["credit"] or "0")
        if debit < 0 or credit < 0 or (debit and credit):
            raise ValueError("借贷列只能填写非负金额，且只能有一列非零")
        amount = credit - debit
    if not amount:
        raise ValueError("金额不能为零")
    return amount


def _record(row: dict[str, str], line: int, opts: dict) -> dict:
    fmt = opts["date_format"]
    if not opts["date_pattern"].fullmatch(row["date"]):
        raise ValueError("日期格式不符，请检查 date_format 和连续数字字段的前导零")
    try:
        date = datetime.strptime(row["date"], fmt).date().isoformat()
    except (ValueError, OverflowError, re.error) as exc:
        raise ValueError("日期无效或与 date_format 不符") from exc
    amount = _signed_amount(row, opts)
    kind = row.get("kind", "").lower() or ("expense" if amount < 0 else "income")
    if kind not in {"expense", "income", "refund", "transfer"}:
        raise ValueError("kind 仅支持 expense、income、refund、transfer")
    if (kind == "expense" and amount > 0) or (kind in {"income", "refund"} and amount < 0):
        raise ValueError("交易种类与金额方向冲突，请检查符号或借贷映射")
    account = row.get("account") or opts["account"]
    if not account:
        raise ValueError("账户不能为空")
    if opts["account"] and account != opts["account"]:
        raise ValueError("账户与映射指定的固定账户冲突")
    currency = _currency(row.get("currency", "")) or opts["currency"]
    if opts["currency"] and currency != opts["currency"]:
        raise ValueError("币种与映射指定的固定币种冲突")
    return {
        "line": line, "date": date, "amount_minor": amount, "account": account,
        "description": row.get("description", ""), "category": row.get("category") or "未分类",
        "kind": kind, "external_id": row.get("external_id", ""), "currency": currency,
    }


def _validated_lines(stream: Iterable[str]) -> Iterator[str]:
    # 逐行定位解码错误，避免文本缓冲区预读取将远处的无效字节报在首行。
    for number, text in enumerate(stream, 1):
        if _INVALID_UTF8.search(text):
            raise ValueError(f"第 {number} 行包含无效字节，请将 CSV 转为 UTF-8 编码")
        if "\0" in text:
            raise ValueError(f"第 {number} 行含空字符")
        yield text


def read_rows(path: Path, mapping: dict | None = None) -> list[dict]:
    """读取一份 CSV，line 为记录起始物理行号。失败时抛出 ValueError。"""
    opts = _options(mapping)
    results = []
    line = 1
    try:
        with Path(path).open("r", encoding="utf-8-sig", newline="", errors="surrogateescape") as stream:
            reader = csv.reader(_validated_lines(stream), strict=True)
            header = [name.strip() for name in next(reader, [])]
            selected = _column_names(header, opts)
            while True:
                line = reader.line_num + 1
                values = next(reader, None)
                if values is None:
                    break
                if not values:
                    continue
                if len(values) != len(header):
                    raise ValueError(f"第 {line} 行列数与表头不符，请检查逗号和引号")
                cells = dict(zip(header, values))
                row = {key: cells[name].strip() for key, name in selected.items()}
                try:
                    results.append(_record(row, line, opts))
                except ValueError as exc:
                    raise ValueError(f"第 {line} 行{exc}") from exc
    except csv.Error as exc:
        raise ValueError(f"第 {line} 行 CSV 格式错误，请检查引号与字段长度") from exc
    except (OSError, TypeError) as exc:
        raise ValueError("无法打开或读取 CSV 文件，请检查路径和权限") from exc
    if not results:
        raise ValueError("CSV 只有表头或空行，没有交易记录")
    return results
