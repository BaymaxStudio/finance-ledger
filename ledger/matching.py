"""跨渠道和退款关联。证据不能唯一确定时保留原记录，供人工核对。"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime

from . import core
from .statements import BANKS, WALLETS


def _same_merchant(a: str, b: str) -> bool:
    a, b = (re.sub(r"[\W_]+", "", value).casefold() for value in (a, b))
    minimum = 2 if re.search(r"[\u4e00-\u9fff]", a + b) else 3
    return min(len(a), len(b)) >= minimum and (a in b or b in a)


def _timestamp(entry: dict) -> datetime:
    return datetime.fromisoformat(entry["date"] + "T" + entry["time"])


def _bank_reason(bank: dict, wallet: dict) -> str:
    if bank["time"] and wallet["time"]:
        gap = abs((_timestamp(bank) - _timestamp(wallet)).total_seconds())
        if gap <= 120:
            return f"时间相差 {int(gap)} 秒"
    if _same_merchant(bank["counterparty"], wallet["counterparty"]):
        return "商户相符"
    if ("微信转账" in bank["description"] and wallet["source"] == "wechat"
            and "转账备注" in wallet["description"]):
        return "双方均标明微信转账"
    return ""


def _unmodified(db: sqlite3.Connection, entry: dict, *, retaining: bool = False) -> bool:
    # 人工复原、重新判定或已经用于其他业务的凭证均不自动修改。
    if (db.execute("SELECT count(*) FROM revisions WHERE entry_id=?", (entry["id"],)).fetchone()[0] != 1
            and not (retaining and entry["reason"] == "较新平台账单确认退款")):
        return False
    try:
        if retaining:
            core.check_editable(db, entry["id"])
        else:
            core._check_dependents(db, entry["id"])
    except ValueError:
        return False
    return True


def _unique(options: dict[int, list[tuple[int, str]]]) -> list[tuple[int, int, str]]:
    uses = Counter(target for choices in options.values() for target, _ in choices)
    return [(left, target, reason) for left, choices in options.items() if len(choices) == 1
            for target, reason in choices if uses[target] == 1]


def _banks(db: sqlite3.Connection, entries: list[dict], touched: set[int]) -> int:
    by_id = {e["id"]: e for e in entries}
    wallets = defaultdict(list)
    separate = core._separate_pairs(db)
    for r in entries:
        if r["source"] in WALLETS and r["funding"]:
            wallets[(r["funding"], r["date"], r["amount_minor"])].append(r)
    choices = {}
    for bank in entries:
        if bank["source"] not in BANKS:
            continue
        key = (bank["account"], bank["date"], bank["amount_minor"])
        evidence = []
        for wallet in wallets.get(key, []):
            if (bank["original_currency"], bank["original_minor"]) != (wallet["original_currency"], wallet["original_minor"]):
                continue
            if tuple(sorted((bank["id"], wallet["id"]))) in separate:
                continue
            reason = _bank_reason(bank, wallet)
            if reason:
                evidence.append((wallet["id"], reason))
        choices[bank["id"]] = [i for i in evidence if i[1].startswith("时间")] or evidence
    matched = 0
    for bank, wallet, reason in _unique(choices):
        if not touched.intersection((bank, wallet)):
            continue
        if db.execute("SELECT 1 FROM refund_links WHERE credit=? AND revoked IS NULL", (bank,)).fetchone():
            # 已用银行到账日冲销原单时，后补的钱包退款作为重复凭证。
            if by_id[wallet]["kind"] == "refund" and _unmodified(db, by_id[wallet]):
                core.decide_pair(db, wallet, bank, "银行已有退款到账凭证，" + reason)
                matched += 1
            continue
        if not _unmodified(db, by_id[bank]):
            continue
        if db.execute("SELECT 1 FROM current_entries WHERE duplicate_of=? AND source IN ('bocom','cmb')",
                      (wallet,)).fetchone():
            continue
        core.decide_pair(db, bank, wallet, "账单自动核对，同付款账户、同日同额，" + reason)
        matched += 1
    return matched


def link_refund(db: sqlite3.Connection, purchase: int, credit: int | list[int], reason: str) -> int:
    """到账凭证替代原单内的退款金额，将退款放在真实到账日。一次核对可关联多笔到账。"""
    keys = [credit] if isinstance(credit, int) else credit
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("退款到账凭证必须唯一")
    paid = core.get_entry(db, purchase)
    credits = [core.get_entry(db, key) for key in keys]
    versions = {}
    for record in [paid, *credits]:
        if record["duplicate_of"] or record["voided"]:
            raise ValueError("请用仍在统计的交易关联退款")
        core.check_editable(db, record["id"])
        versions[record["id"]] = db.execute("SELECT max(id) FROM revisions WHERE entry_id=?",
                                             (record["id"],)).fetchone()[0]
    total = sum(back["amount_minor"] for back in credits)
    personal = sum(back["share_minor"] for back in credits)
    if (paid["kind"] != "expense" or total > -paid["amount_minor"] or
            any(b["kind"] not in ("income", "refund") or b["date"] < paid["date"] for b in credits)):
        raise ValueError("请核对付款和退款的方向、日期及金额")
    if not paid["refund_minor"] and personal > paid["share_minor"]:
        raise ValueError("本人退款份额超过原支出份额，请先核实并调整退款份额")
    reason = core._required(reason, "退款依据")
    if paid["refund_minor"]:
        if paid["refund_minor"] != total:
            raise ValueError("已退金额和到账合计不一致，请核对原单及分次退款")
        paid["refund_minor"] = 0
        paid["share_minor"] += personal
        core._record(db, paid, f"按到账记录 {keys} 的日期计算退款，" + reason)
    for back in credits:
        back.update(kind="refund", category=paid["category"])
        core._record(db, back, f"关联原付款 #{purchase}，" + reason)
        link_id = db.execute("""INSERT INTO refund_links(purchase,credit,amount_minor,reason,purchase_version,credit_version)
                                VALUES (?,?,?,?,?,?)""", (purchase, back["id"], back["amount_minor"], reason,
                                                          versions[purchase], versions[back["id"]])).lastrowid
    return link_id


def unlink_refund(db: sqlite3.Connection, link_id: int, reason: str) -> None:
    row = db.execute("SELECT * FROM refund_links WHERE id=? AND revoked IS NULL", (link_id,)).fetchone()
    if not row:
        raise ValueError("没有有效的退款关联")
    reason = core._required(reason, "撤销依据")
    versions = {row["purchase"]: row["purchase_version"]}
    versions.update(db.execute("SELECT credit,credit_version FROM refund_links WHERE purchase=? AND revoked IS NULL",
                               (row["purchase"],)).fetchall())
    db.execute("UPDATE refund_links SET revoked=? WHERE purchase=? AND revoked IS NULL", (reason, row["purchase"]))
    for entry_id, revision in versions.items():
        core.check_editable(db, entry_id)
        version = dict(db.execute("SELECT * FROM revisions WHERE id=?", (revision,)).fetchone())
        core._record(db, dict(version, id=entry_id, amount_minor=core.get_entry(db, entry_id)["amount_minor"]),
                     "撤销退款关联，" + reason)


def _refunds(db: sqlite3.Connection, entries: list[dict], touched: set[int]) -> int:
    credits = defaultdict(list)
    by_id = {e["id"]: e for e in entries}
    for row in entries:
        if row["kind"] == "refund":
            credits[(row["source"], row["account"])].append(row)
    choices = defaultdict(list)
    possible = set()
    partial = defaultdict(list)
    for paid in entries:
        if not paid["refund_minor"] or paid["source"] not in WALLETS:
            continue
        candidates = list(credits[(paid["source"], paid["account"])])
        for bank in BANKS:
            candidates.extend(credits[(bank, paid["funding"])])
        for back in candidates:
            if paid["original_currency"] != back["original_currency"] or back["date"] < paid["date"]:
                continue
            merchant = _same_merchant(paid["counterparty"], back["counterparty"])
            if not back["time"]:
                span = (datetime.fromisoformat(back["date"]) - datetime.fromisoformat(paid["date"])).total_seconds()
            else:
                span = (_timestamp(back) - _timestamp(paid)).total_seconds()
            if span < 0 or back["amount_minor"] > paid["refund_minor"]:
                continue
            same_amount = back["amount_minor"] == paid["refund_minor"]
            if not same_amount and not merchant:
                continue
            possible.add((paid["id"], back["id"]))
            if not same_amount and merchant and span <= 48 * 3600 and back["source"] == paid["source"]:
                partial[paid["id"]].append(back["id"])
            if back["source"] in BANKS:
                debit = db.execute("""SELECT 1 FROM current_entries WHERE duplicate_of=?
                          AND account=? AND source=?""", (paid["id"], back["account"], back["source"])).fetchone()
                if debit and merchant and same_amount and span <= 48 * 3600:
                    choices[paid["id"]].append((back["id"], "银行扣款已配对，到账商户、币种及金额与原单退款一致"))
            elif same_amount and span <= 48 * 3600 and (merchant
                                    or (paid["source"] == "wechat" and "转账" in paid["description"]
                                        and "退回" in back["description"])):
                choices[paid["id"]].append((back["id"], "同一钱包的原单退款与到账金额、时间及对方信息吻合"))
    linked = 0
    for paid, back, why in _unique(choices):
        if not touched.intersection((paid, back)) or not _unmodified(db, by_id[back], retaining=True):
            continue
        if not _unmodified(db, by_id[paid], retaining=True):
            continue
        link_refund(db, paid, back, why)
        linked += 1
        possible.discard((paid, back))
    # 只在完整候选组唯一、同商户、分次金额合计与原单已退金额一致时自动核销。
    uses = Counter(back for _, back in possible)
    for paid, parts in partial.items():
        if (len(parts) < 2 or choices[paid] or not touched.intersection([paid, *parts])
                or not _unmodified(db, by_id[paid], retaining=True)
                or any(uses[k] != 1 or not _unmodified(db, by_id[k], retaining=True) for k in parts)
                or sum(by_id[k]["amount_minor"] for k in parts) != by_id[paid]["refund_minor"]):
            continue
        link_refund(db, paid, parts, "同一钱包和商户的分次到账合计与原单已退金额一致")
        linked += len(parts)
        possible.difference_update((paid, k) for k in parts)
    for paid, back in possible:
        if touched.intersection((paid, back)):
            issue = f"原单已含退款，另有退款 #{back}，未自动关联，可能重复冲减"
            if not db.execute("SELECT 1 FROM issues WHERE entry_id=? AND message=?", (paid, issue)).fetchone():
                db.execute("INSERT INTO issues(entry_id,message) VALUES(?,?)", (paid, issue))
    return linked


def match_import(db: sqlite3.Connection, batches: list[int]) -> dict:
    if not batches:
        return {"matched": 0, "refund_links": 0}
    touched = {r[0] for batch in batches for r in db.execute("SELECT entry_id FROM evidence WHERE batch_id=?", (batch,))}
    entries = [dict(r) for r in db.execute("""SELECT * FROM current_entries
               WHERE NOT voided AND duplicate_of IS NULL AND source IN ('wechat','alipay','bocom','cmb')""")]
    count = _banks(db, entries, touched) + match_manual(db, touched)
    active = [dict(r) for r in db.execute("""SELECT * FROM current_entries
              WHERE NOT voided AND duplicate_of IS NULL AND source IN ('wechat','alipay','bocom','cmb')""")]
    return {"matched": count, "refund_links": _refunds(db, active, touched)}


def match_manual(db: sqlite3.Connection, touched: set[int]) -> int:
    entries = [dict(r) for r in db.execute("""SELECT * FROM current_entries WHERE source IN
           ('manual','wechat','alipay','bocom','cmb') AND NOT voided AND duplicate_of IS NULL
           AND time<>'' AND counterparty<>'' AND kind='expense'""")]
    groups = defaultdict(list)
    separate = core._separate_pairs(db)
    for row in entries:
        if row["source"] != "manual":
            groups[(row["date"], row["amount_minor"], row["funding"])].append(row)
    choices = defaultdict(list)
    for row in entries:
        if row["source"] != "manual" or not _unmodified(db, row):
            continue
        for other in groups[(row["date"], row["amount_minor"], row["account"])]:
            if (tuple(sorted((row["id"], other["id"]))) not in separate
                    and _same_merchant(row["counterparty"], other["counterparty"])
                    and abs((_timestamp(row) - _timestamp(other)).total_seconds()) <= 120):
                choices[row["id"]].append((other["id"], "正式账单与补录的账户、商户、时间及金额吻合"))
    count = 0
    for manual, other, why in _unique(choices):
        if other in touched:
            core.decide_pair(db, manual, other, why)
            count += 1
    return count
