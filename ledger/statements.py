"""统一导入入口。源文件只读，观察记录随批次保留。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
from pathlib import Path

from . import core
from .banks import read_bank
from .importer import read_rows
from .storage import currency
from .wallets import detect_csv, read_wallet

ALIASES = {"wechat": "微信", "alipay": "支付宝", "octopus": "八达通", "bocom": "交通银行", "cmb": "招商银行"}
SOURCES = ("auto", "csv", *ALIASES)
WALLETS = {"wechat", "alipay"}
BANKS = {"bocom", "cmb"}


def _priority(path: Path, as_of: str | None) -> str:
    if as_of:
        return core.validate_day(as_of) + " 23:59:59"
    dates = re.findall(r"(?<!\d)(20\d{12}|20\d{6})(?!\d)", path.stem)
    dates += ["".join(parts) for parts in re.findall(
        r"(20\d\d)年(\d\d)月(\d\d)日(\d\d)时(\d\d)分(\d\d)秒", path.stem)]
    for value in sorted(dates, reverse=True):
        try:
            return str(datetime.strptime(value, "%Y%m%d%H%M%S" if len(value) == 14 else "%Y%m%d"))
        except ValueError:
            continue
    return str(datetime.fromtimestamp(path.stat().st_mtime))


def read_statement(path: Path, source: str, mapping: dict | None, account: str | None) -> list[dict]:
    if source not in SOURCES:
        raise ValueError("无法识别的账单来源")
    suffix = path.suffix.lower()
    if source == "auto":
        if suffix == ".xlsx":
            source = "wechat"
        elif suffix == ".csv":
            source = "csv" if mapping is not None else detect_csv(path)
        elif suffix != ".pdf":
            raise ValueError("自动识别支持 .xlsx、.csv 和 .pdf，自定义文件请指定 --source")
    if source == "csv":
        mapping = dict(mapping or {})
        if account is not None:
            if "account" in mapping and mapping["account"] != account:
                raise ValueError("账户别名与映射冲突")
            mapping["account"] = account
        return [dict(row, source="csv") for row in read_rows(path, mapping)]
    if mapping is not None:
        raise ValueError("--mapping 仅用于普通 CSV，原始账单可用 --accounts 指定付款账户")
    rows = read_bank(path, source) if source in BANKS or source == "auto" else read_wallet(path, source)
    for row in rows:
        row["account"] = account or ALIASES[row["source"]]
    return rows


def _convert(amount: int, rate: Decimal) -> int:
    with localcontext() as ctx:
        ctx.prec = 50
        value = int((amount * rate).to_integral_value(rounding=ROUND_HALF_UP))
    if (amount and not value) or abs(value) > 2**63 - 1:
        raise ValueError("折算后的金额超出范围或不足一分")
    return value


def _normalize(raw: dict, unit: str, accounts: dict, rate: str | None) -> dict:
    source = raw["source"]
    row = dict(raw, original_minor=raw["amount_minor"], currency=raw["currency"] or unit,
               voided=int(raw.get("ignored", False)))
    if row["currency"] != unit:
        if rate is None:
            raise ValueError(f"第 {row['line']} 行币种与账本 {unit} 不符，请分账本或用 --rate 指定汇率")
        row["amount_minor"] = _convert(raw["amount_minor"], Decimal(rate))
        row["refund_minor"] = _convert(raw.get("refund_minor", 0), Decimal(rate))
    if source in WALLETS:
        method = row["payment_method"]
        row["funding"] = accounts.get(method, "")
        if not row["funding"] and method in ("零钱", "余额", "账户余额"):
            row["funding"] = row["account"]
        if not row["funding"] and row["amount_minor"] < 0 and not row["voided"]:
            row["issue"] = (row.get("issue", "") + " 未指定实际付款账户，无法自动配对银行流水").strip()
        if row["external_id"]:
            row["external_id"] = source + ":" + row["external_id"]
    else:
        row["funding"] = row["account"]
    if source == "bocom":
        # 同一份交行交易的新旧版可能只有一边提供时分秒。
        row["external_id"] = f"bocom:{row['date']}:{row['currency']}:{row['original_minor']}:{row['balance_minor']}"
    return row


def _refresh(db: sqlite3.Connection, earlier: sqlite3.Row, row: dict, priority: str) -> str:
    """原始金额、日期、方向不得被新版导出悄悄替换。"""
    item = core.get_entry(db, earlier["id"])
    source = row["source"]
    conflict = (earlier["source"] != source or earlier["date"] != row["date"]
                or earlier["amount_minor"] != row["amount_minor"]
                or (earlier["original_minor"] is not None and
                    (earlier["original_minor"] != row["original_minor"] or earlier["original_currency"] != row["currency"])))
    if source in ("csv", "extracted"):
        conflict |= (earlier["description"] != row["description"] or earlier["original_kind"] != row["kind"]
                     or earlier["original_category"] != row["category"])
    if conflict:
        raise ValueError(f"第 {row['line']} 行流水号与记录 #{item['id']} 内容冲突，本次不会入账")
    if source in BANKS:
        before, after = earlier["counterparty"], row["counterparty"]
        if before and after and before not in after and after not in before:
            raise ValueError("银行流水的日期、金额和余额相同但交易对方冲突，请核对原件")
        if earlier["time"] and row["time"] and earlier["time"] != row["time"]:
            raise ValueError("银行记录日期、金额和余额相同但时间冲突，请核对")
        if row["time"] and not earlier["time"]:
            db.execute("UPDATE entries SET time=? WHERE id=?", (row["time"], item["id"]))
        return ""
    if source not in WALLETS:
        return ""
    if earlier["time"] != row["time"] or earlier["counterparty"] != row["counterparty"]:
        raise ValueError("同一平台单号的交易时间或交易对方冲突，请核对")
    if row["funding"] and not item["funding"]:
        db.execute("UPDATE entries SET funding=? WHERE id=?", (row["funding"], item["id"]))
    if row["funding"] and item["funding"] and row["funding"] != item["funding"]:
        return "同一单号对应多个付款账户，保留原有判断"
    previous = db.execute("""SELECT priority,observation FROM evidence JOIN batches ON batch_id=batches.id
                           WHERE entry_id=? ORDER BY priority DESC,batches.id DESC LIMIT 1""", (item["id"],)).fetchone()
    if previous and priority < previous["priority"]:
        return ""
    prior = json.loads(previous["observation"]) if previous else {}
    if (prior.get("refund_minor", 0) > row["refund_minor"] and
            db.execute("SELECT 1 FROM refund_links WHERE purchase=? AND revoked IS NULL", (item["id"],)).fetchone()):
        return "较新导出标记的退款减少，已有关联到账记录，请核实"
    if (row["voided"], row["refund_minor"], row["kind"]) == (
            int(prior.get("ignored", False)), item["refund_minor"], item["kind"]):
        return ""
    if (prior.get("status") == row["status"] and prior.get("kind") == row["kind"] and
            db.execute("SELECT 1 FROM refund_links WHERE purchase=? AND revoked IS NULL", (item["id"],)).fetchone()):
        return ""
    if (previous and priority == previous["priority"]) or row["voided"] != item["voided"] or row["kind"] != item["kind"]:
        return "导出版本时间相同或收支状态发生变化，请对照原始观察核实"
    if row["refund_minor"] < item["refund_minor"]:
        return "新导出中的已退金额减少，保留之前金额待核实"
    if row["refund_minor"] > item["refund_minor"]:
        try:
            core.check_editable(db, item["id"])
        except ValueError:
            return "新版显示退款，已有其他关联，需人工核对"
        if item["share_minor"] != abs(item["amount_minor"]) - item["refund_minor"] or item["duplicate_of"]:
            return "新版显示退款，保留现有分摊和排除判断待核实"
        core.adjust(db, item["id"], "较新平台账单确认退款", refund_minor=row["refund_minor"])
    return ""


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def import_file(db: sqlite3.Connection, path: Path, *, source: str = "auto", account: str | None = None,
                mapping: dict | None = None, rules: list[dict] | None = None, accounts: dict | None = None,
                rate: str | None = None, as_of: str | None = None, extracted: Path | None = None) -> dict:
    """调用方管理事务，目录里的多个文件也可以一起回滚。"""
    rules = [] if rules is None else rules
    accounts = {} if accounts is None else accounts
    core._validate_rules(rules)
    if account is not None:
        account = core._required(account, "账户")
    for key, alias in accounts.items():
        core._required(key, "付款方式")
        core._required(alias, "账户")
    if rate is not None and (not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,12})?", rate) or Decimal(rate) <= 0):
        raise ValueError("汇率应为正十进制数，每单位原币折合多少账本币种")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if extracted is not None:
        from .extraction import read_extraction
        if source != "auto" or mapping is not None or account is not None or accounts:
            raise ValueError("提取草稿已含账户和字段，不能与来源或映射选项同时使用")
        rows = read_extraction(extracted, digest)
    else:
        rows = read_statement(path, source, mapping, account)
    if not rows or digest != hashlib.sha256(path.read_bytes()).hexdigest():
        raise ValueError("没有数据或文件在导入期间发生变化")
    source = rows[0]["source"]
    unit = currency(db)
    foreign = {r["currency"] for r in rows if r["currency"] and r["currency"] != unit}
    if len(foreign) > 1 or (not foreign and rate is not None):
        raise ValueError("单份文件的汇率只适用于一种不同于账本的外币")
    settings = dict(mapping or {})
    if extracted is not None:
        settings["extraction_digest"] = hashlib.sha256(_json(rows).encode()).hexdigest()
    for key, value in (("account", account), ("accounts", accounts), ("rate", rate), ("as_of", as_of)):
        if value:
            settings[key] = value
    previous = db.execute("SELECT * FROM batches WHERE digest=?", (digest,)).fetchone()
    if previous:
        if previous["mapping"] != _json(settings) or previous["rules"] != _json(rules) or previous["source"] != source:
            raise ValueError("同一文件已用其他配置入账。修改规则不会覆盖历史，请逐笔更正")
        return {"batch": previous["id"], "source": source, "inserted": 0, "linked": 0, "repeated": True}
    priority = _priority(path, as_of)
    batch = db.execute("""INSERT INTO batches(name,digest,mapping,rules,source,priority,file_size)
                          VALUES (?,?,?,?,?,?,?)""", (path.name, digest, _json(settings), _json(rules), source,
                                                     priority, path.stat().st_size)).lastrowid
    added = linked = 0
    seen = set()
    for raw in rows:
        row = _normalize(raw, unit, accounts, rate)
        existing = None
        if row["external_id"]:
            key = (row["account"], row["external_id"])
            if key in seen:
                raise ValueError(f"第 {row['line']} 行在同一文件内重复使用账户流水号，请核实来源")
            seen.add(key)
            existing = db.execute("SELECT * FROM entries WHERE account=? AND external_id=?", key).fetchone()
        warning = ""
        if existing is not None:
            warning = _refresh(db, existing, row, priority)
            entry_id = existing["id"]
            linked += 1
        else:
            reason = "账单显示未完成，保留记录并排除" if row["voided"] else "账单导入"
            entry_id = core._new_entry(db, row, reason, rules)
            added += 1
        db.execute("INSERT INTO evidence(entry_id,batch_id,line,observation) VALUES(?,?,?,?)",
                   (entry_id, batch, row["line"], _json(raw)))
        for issue in (warning, row.get("issue")):
            if issue:
                db.execute("INSERT INTO issues(entry_id,batch_id,message) VALUES(?,?,?)", (entry_id, batch, issue))
    return {"batch": batch, "source": source, "inserted": added, "linked": linked, "repeated": False}
