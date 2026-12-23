"""交行和招行可提取文字的交易清单。银行识别只取文档内容。"""

from __future__ import annotations

import re
from datetime import date, time
from pathlib import Path

from .importer import _minor_units

_NAMES = {"bocom": "交通银行", "cmb": "招商银行"}
_DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_MONEY = r"[0-9,]+\.[0-9]{2}"
_OLD = re.compile(
    rf"[0-9]+ ({_DAY}) ([0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}) (\S+) ([DC]) "
    rf"({_MONEY}) (-?{_MONEY})(?![0-9.,])(.*)"
)
_NEW = re.compile(rf"({_DAY}) (?:(.+?) )?(\S+) ([DC]) ({_MONEY}) (-?{_MONEY})")
_CMB = re.compile(rf"({_DAY}) ([A-Z]{{3}}) ([+-]?{_MONEY}) ([+-]?{_MONEY}) (\S+)(?: (.*))?")
_DATE_LINE = re.compile(r"^(?:[0-9]+ +)?[0-9]{4}(?:[-/.年][0-9]{1,2}[-/.月]|[0-9]{4} )")
_PERIOD = re.compile(rf"^{_DAY} *(?:至|到|~|—|-) *{_DAY}(?: |$)")
_UNIT = re.compile(r"币种 *(?:[：:] *([A-Za-z]{3}|[\u4e00-\u9fff]{2,3})|([A-Z]{3}|美元|港币|港元|欧元|日元|英镑)\b)")


def _extract(path: Path) -> list[str]:
    try:
        import pdfplumber
        from pdfminer.psparser import PSException
    except ImportError as exc:
        raise ValueError("读取银行 PDF 需要 pdfplumber，请运行 python3 -m pip install -r requirements.txt") from exc

    # 新版 pdfplumber 将不同 PDF 读取错误包在同一个异常中，旧版直接抛出底层异常。
    pdf_error = getattr(pdfplumber.pdf, "PdfminerException", PSException)
    with path.open("rb") as stream:
        try:
            with pdfplumber.open(stream) as pdf:
                pages = [p.extract_text() or "" for p in pdf.pages]
        except (pdf_error, PSException, ValueError, TypeError, KeyError, IndexError, EOFError) as exc:
            raise ValueError("无法读取 PDF，请检查文件是否损坏或已加密") from exc
    if not pages or any(not page.strip() for page in pages):
        raise ValueError("PDF 有空白页或无法提取文字，请使用银行导出的文本 PDF")
    return pages


def _bank(page: str) -> str | None:
    # 交易对方也可能带有银行名称，不用交易行判断来源。
    for line in page.splitlines():
        if _DATE_LINE.match(line.strip()) and not _PERIOD.match(line.strip()):
            break
        heading = "".join(line.split())
        matches = [source for source, name in _NAMES.items() if name in heading]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ValueError("PDF 标题含多个银行名称，无法确认账单来源")
    return None


def _kind(amount: int, label: str) -> str:
    if amount > 0:
        return "refund" if "退款" in label or "退货" in label else "income"
    if ("取现" in label or "提现" in label) and "手续费" not in label:
        return "transfer"
    return "expense"


def _parse(line: str, source: str) -> dict | None:
    if source == "cmb":
        match = _CMB.fullmatch(line)
        if not match:
            return None
        day, unit, raw, balance, label, other = match.groups()
        clock = ""
        amount = _minor_units(raw)
    else:
        unit = "CNY"
        match = _OLD.fullmatch(line)
        if match:
            day, clock, label, direction, raw, balance, other = match.groups()
            time.fromisoformat(clock)
        else:
            match = _NEW.fullmatch(line)
            if not match:
                return None
            day, other, label, direction, raw, balance = match.groups()
            clock = ""
        amount = _minor_units(raw) * (-1 if direction == "D" else 1)
    date.fromisoformat(day)
    if not amount:
        raise ValueError("交易金额不能为零")
    remaining = _minor_units(balance)
    return {
        "source": source, "date": day, "time": clock, "currency": unit,
        "amount_minor": amount, "balance_minor": remaining,
        "counterparty": (other or "").strip(), "transaction_type": label,
        "kind": _kind(amount, label), "category": "未分类",
        "external_id": f"{source}:{day}:{clock}:{unit}:{amount}:{remaining}",
    }


def _continuation(line: str) -> bool:
    # 部分版式把交易对方印在金额行的上方或下方。表头、页脚及账户资料不得并入摘要。
    return bool(line) and not line.startswith((
        "序号", "交易日期", "交易时间", "交易日", "交易清单", "交易对方", "Trans Date", "日期 ",
        "Transaction", "Account", "Date ", "——", "温馨提示", "招商银行", "交通银行",
        "第", "合计", "共计", "打印", "查询", "姓名", "户名", "账号", "账户", "卡号",
        "币种", "开户", "说明", "注：", "注:", "余额", "本页", "本期", "Page ",
    )) and not _PERIOD.match(line) and not re.fullmatch(r"[\d /.-]+", line)


def _join_names(rows: list[dict], lines: list[str]) -> None:
    """在同一页内把断开的对方名称归回缺名行。两笔都缺名时按相邻位置拆分。"""
    names = [[] for _ in rows]
    for i in range(len(rows) + 1):
        prior = rows[i - 1] if i else None
        following = rows[i] if i < len(rows) else None
        left = bool(prior and not prior["counterparty"])
        right = bool(following and not following["counterparty"])
        if not (left or right):
            continue
        start = prior["page_line"] if prior else 0
        end = following["page_line"] - 1 if following else len(lines)
        between = lines[start:end]
        # 遇到表头或页脚就停，不越过它寻找商户。
        if left and right and all(map(_continuation, between)):
            split = len(between) // 2
            names[i - 1].extend(between[:split])
            names[i].extend(between[split:])
            continue
        if left:
            for line in between:
                if not _continuation(line):
                    break
                names[i - 1].append(line)
        if right:
            for line in reversed(between):
                if not _continuation(line):
                    break
                names[i].insert(0, line)
    for row, parts in zip(rows, names):
        other = row["counterparty"] or " ".join(parts)
        if row["source"] == "bocom":
            other = other.partition("|")[0].strip()
        row["counterparty"] = other
        row["description"] = " ".join(filter(None, (other, row["transaction_type"])))


def read_bank(path: Path, source: str = "auto") -> list[dict]:
    """返回交易、金额、余额和证据位置。无法确认版式或账单不完整时整份拒绝。"""
    if source not in ("auto", *_NAMES):
        raise ValueError("银行来源须为 auto、bocom 或 cmb")
    pages = _extract(path)
    bank = _bank(pages[0])
    if not bank:
        raise ValueError("PDF 首页未识别到交通银行或招商银行标题")
    if source != "auto" and source != bank:
        raise ValueError("PDF 银行标题与指定来源不符")
    result = []
    offset = 0
    for number, page in enumerate(pages, 1):
        if number > 1 and _bank(page) not in (None, bank):
            raise ValueError(f"PDF 第 {number} 页的银行与首页不符")
        lines = [" ".join(line.split()) for line in page.splitlines()]
        rows = []
        for index, line in enumerate(lines, 1):
            if bank == "bocom" and not _DATE_LINE.match(line):
                unit = _UNIT.search(line)
                if unit and (unit[1] or unit[2]) not in ("CNY", "RMB", "人民币"):
                    raise ValueError(f"PDF 第 {number} 页的交行账单币种未能确认是人民币")
            if not _DATE_LINE.match(line) or _PERIOD.match(line):
                continue
            try:
                row = _parse(line, bank)
                if row is None:
                    raise ValueError(f"{_NAMES[bank]}交易行格式无效")
            except ValueError as exc:
                raise ValueError(f"PDF 第 {number} 页第 {index} 行，{exc}") from exc
            row.update(line=offset + index, page=number, page_line=index)
            rows.append(row)
        _join_names(rows, lines)
        result.extend(rows)
        offset += len(lines)
    if not result:
        raise ValueError("未识别到银行交易，请核对账单版式")
    return result
