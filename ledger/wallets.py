"""读取微信 XLSX、支付宝 CSV、八达通明细 CSV。只解释账单，不猜测资金账户。"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile


_HEADERS = {
    "wechat": {"交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号"},
    "alipay": {"交易时间", "交易分类", "交易对方", "商品说明", "收/支", "金额", "收/付款方式", "交易状态", "交易订单号"},
    "octopus": {"日期", "时间", "方向", "商户", "金额HKD", "类别"},
}
_LABELS = {"wechat": "微信", "alipay": "支付宝", "octopus": "八达通"}
_REFUND_VALUE = re.compile(r"(?:退款金额|已退款|已退回|退款|已退)[：:\s（(]*[¥￥]?\s*([0-9][0-9,.]*)")
_FAILURE = ("交易关闭", "交易失败", "支付失败", "付款失败", "交易取消", "已取消", "已关闭", "已撤销")


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _amount(text: str) -> int:
    from .importer import _minor_units

    return _minor_units(re.sub(r"^[¥￥]\s*", "", text))


def _time(text: str) -> tuple[str, str]:
    try:
        stamp = datetime.strptime(text.split(".")[0], "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise ValueError("交易时间无效") from exc
    if "." in text and not re.fullmatch(r"[^.]+\.[0-9]{1,6}", text):
        raise ValueError("交易时间无效")
    return stamp.date().isoformat(), stamp.time().isoformat()


def _decode(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise ValueError("CSV 编码无效，请使用 UTF-8 或 GB18030") from exc


def _csv_rows(path: Path) -> Iterator[tuple[int, list[str]]]:
    reader = csv.reader(io.StringIO(_decode(path), newline=""), strict=True)
    while True:
        # 跨行的商品摘要只占一条记录，来源定位到该条的第一行。
        start = reader.line_num + 1
        try:
            row = next(reader, None)
        except csv.Error as exc:
            raise ValueError(f"第 {start} 行 CSV 格式无效") from exc
        if row is None:
            return
        yield start, [_text(v) for v in row]


def detect_csv(path: Path) -> str:
    """通过表头识别来源，保留其他 CSV 使用自定义映射的能力。"""
    for _, row in _csv_rows(path):
        if not any(row):
            continue
        fields = set(row)
        if {"日期", "方向", "金额HKD"} <= fields:
            return "octopus"
        if "交易时间" in fields and {"交易订单号", "收/付款方式", "交易分类", "商品说明"} & fields:
            return "alipay"
        if "date" in fields and ("amount" in fields or "debit" in fields):
            return "csv"
    return "csv"


def _xlsx_rows(path: Path) -> Iterator[tuple[int, list]]:
    try:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
    except ImportError as exc:
        raise ValueError("导入微信 XLSX 需要 openpyxl，请运行 python3 -m pip install openpyxl") from exc

    try:
        with path.open("rb") as stream:
            book = load_workbook(stream, data_only=True, read_only=True)
            try:
                sheet = book.worksheets[0]
                for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    yield number, list(row)
            finally:
                book.close()
    except (BadZipFile, InvalidFileException, ValueError, TypeError, KeyError, IndexError,
            RuntimeError, SyntaxError, EOFError) as exc:
        raise ValueError("无法读取微信 XLSX，请检查文件是否完整、已解密且含工作表") from exc


def _reported_refund(status: str, total: int) -> tuple[int, str]:
    """只记录原支付状态中可以确定的退款，不在这里冲减金额。"""
    if any(word in status for word in ("退款中", "退款失败", "退回失败", "退回中", "待退回", "待退款", "退款申请", "退款处理中", "退回中")):
        return 0, "退款未确认到账，请核对退款进度"
    if any(label in status for label in ("已全额退款", "全额退回", "已全部退款")) or status == "全额退款":
        return total, ""
    values = _REFUND_VALUE.findall(status)
    if len(values) == 1:
        refund = _amount(values[0])
        if 0 < refund <= total and not ("部分" in status and refund == total):
            return refund, ""
    if "退款" in status or "退回" in status or "已退" in status:
        return 0, "无法确定已退金额，请核对退款记录"
    return 0, ""


def _wallet_row(data: dict[str, str], source: str, raw_id: object) -> dict:
    wechat = source == "wechat"
    day, clock = _time(data["交易时间"])
    category = data["交易类型" if wechat else "交易分类"]
    partner = data["交易对方"]
    item = data["商品" if wechat else "商品说明"]
    payment = data["支付方式" if wechat else "收/付款方式"]
    status = data["当前状态" if wechat else "交易状态"]
    direction = data["收/支"]
    total = _amount(data["金额(元)" if wechat else "金额"])
    if total <= 0:
        raise ValueError("平台交易金额须为正，方向由收支列指定")
    if direction not in ("收入", "支出", "/", "不计收支"):
        raise ValueError("未知收支方向")

    pending = any(word in status for word in ("待付款", "待支付", "支付中", "付款中", "等待付款", "待收款", "待对方确认"))
    refund_pending = any(word in status for word in (
        "退款失败", "退回失败", "退回中", "待退回", "待退款", "退款中", "处理中", "退款申请", "退款审核", "退款关闭", "退款取消", "退款未成功"))
    ignored = any(word in status for word in _FAILURE) or pending or (direction != "支出" and refund_pending)
    issues = ["支付或退款尚未确认完成，请核实实际收付"] if pending or refund_pending else []
    external_id = _text(raw_id)
    # Excel 长数字可能已被截断，不能再作为两份账单共用的流水号。
    if (external_id.casefold() in {"", "/", "-", "null", "none", "manual"}
            or (not isinstance(raw_id, str) and not re.fullmatch(r"[0-9]{1,15}", external_id))):
        external_id = ""
        issues.append("缺少可靠平台单号，重叠账单请核对")

    refund = 0
    if direction == "支出":
        kind = "expense"
        if not ignored and not refund_pending:
            refund, issue = _reported_refund(status, total)
            if issue:
                issues.append(issue)
    elif not ignored and any(word in category or word in status for word in ("退款", "退回")):
        # 有的平台把实际退回款标为不计收支。独立退款行不能再按状态抵扣一遍。
        kind = "refund"
    elif direction == "收入":
        kind = "income"
    else:
        kind = "transfer"
        if not ignored:
            issues.append("账单未给出收支方向，暂列转账，请核对")
    description = " ".join(v for v in (partner, item) if v not in ("", "/")) or category
    return {
        "date": day, "time": clock, "amount_minor": -total if direction == "支出" else total,
        "currency": "CNY", "description": description, "counterparty": partner,
        "transaction_type": category, "payment_method": payment, "status": status,
        "external_id": external_id, "kind": kind,
        "category": "未分类" if wechat or category in ("", "/") else category,
        "refund_minor": refund, "ignored": ignored, "issue": "。".join(issues),
    }


def _octopus_row(data: dict[str, str]) -> dict:
    clock = data["时间"]
    if clock.count(":") == 1:
        clock += ":00"
    day, clock = _time(f'{data["日期"]} {clock}')
    direction = data["方向"]
    if direction not in ("+", "-"):
        raise ValueError("八达通方向须为 + 或 -")
    total = abs(_amount(data["金额HKD"]))
    if total == 0:
        raise ValueError("八达通交易金额不能为零")
    category, partner = data["类别"], data["商户"]
    if direction == "-":
        kind = "expense"
    elif any(word in category for word in ("退款", "退回")):
        kind = "refund"
    elif any(word in category + partner for word in ("充值", "增值")):
        kind = "transfer"
    else:
        kind = "income"
    return {
        "date": day, "time": clock, "amount_minor": -total if direction == "-" else total,
        "currency": "HKD", "description": partner or category, "counterparty": partner,
        "transaction_type": category, "payment_method": "八达通", "status": "",
        "external_id": "", "kind": kind, "category": category or "未分类",
        "refund_minor": 0, "ignored": False,
        "issue": "请确认八达通入账是否属于增值或退款" if kind == "income" else "",
    }


def read_wallet(path: Path, source: str) -> list[dict]:
    """读取整份账单。格式不符时中止，不返回部分交易。"""
    if source not in _HEADERS:
        raise ValueError("钱包来源仅支持 wechat、alipay、octopus")
    required = _HEADERS[source]
    marker = "日期" if source == "octopus" else "交易时间"
    rows = _xlsx_rows(path) if source == "wechat" else _csv_rows(path)
    header = []
    records = []
    try:
        for line, raw in rows:
            fields = [_text(cell) for cell in raw]
            if not any(fields):
                continue
            if any("\0" in field for field in fields):
                raise ValueError(f"第 {line} 行含空字符")
            if marker in fields and (not header or len(required.intersection(fields)) > 1):
                header = ["金额(元)" if f == "金额（元）" else f for f in fields]
                if missing := required - set(header):
                    raise ValueError(f"第 {line} 行缺少{_LABELS[source]}字段 {', '.join(sorted(missing))}")
                if any(header.count(key) != 1 for key in required):
                    raise ValueError(f"第 {line} 行必需列名重复")
                continue
            if not header:
                if re.match(r"^\d{4}-\d{2}-\d{2}", fields[0]):
                    raise ValueError(f"第 {line} 行交易前缺少表头")
                continue
            if source == "alipay" and fields[0].startswith(("-", "共", "交易记录", "总", "注")):
                continue
            try:
                data = dict(zip(header, fields))
                if not required <= data.keys():
                    raise ValueError("交易字段不完整")
                if source == "octopus":
                    row = _octopus_row(data)
                else:
                    key = "交易单号" if source == "wechat" else "交易订单号"
                    row = _wallet_row(data, source, raw[header.index(key)])
            except ValueError as exc:
                raise ValueError(f"第 {line} 行{exc}") from exc
            records.append(dict(row, source=source, line=line))
    finally:
        rows.close()
    if not header:
        raise ValueError(f"未找到{_LABELS[source]}账单表头")
    if not records:
        raise ValueError(f"{_LABELS[source]}账单中没有交易")
    return records
