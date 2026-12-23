"""多人分摊、应收应付、收付款关联与双向结算。"""

from __future__ import annotations

import argparse
import json
import sqlite3

from . import core
from .amounts import fmt, money

WRITE_COMMANDS = {"claim", "owe", "receive", "repay", "offset", "void-payment", "cancel", "settlement-note"}
COMMANDS = WRITE_COMMANDS | {"claims", "settlement"}


def register(sub: argparse._SubParsersAction) -> None:
    def command(name: str, title: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=title)
        if name in WRITE_COMMANDS:
            p.add_argument("--reason", required=True, help="记录本次操作的依据")
        if name not in ("claims", "settlement", "settlement-note"):
            p.add_argument("key", help="自定编号，撤销后仍保留")
        return p

    p = command("claim", "从本人付款中登记对方承担的金额")
    p.add_argument("--txn-id", type=int, required=True)
    p.add_argument("--debtor", required=True, help="对方别名")
    p.add_argument("--amount", type=money, required=True)
    p = command("owe", "登记对方代付后本人应付的金额")
    p.add_argument("--creditor", required=True, help="对方别名")
    p.add_argument("--date", required=True)
    p.add_argument("--amount", type=money, required=True)
    for key, title in (("receive", "把实际入账关联到应收款"), ("repay", "把本人实际付款关联到应付款"),
                       ("offset", "经核实后用同一对方的应付抵减应收")):
        p = command(key, title)
        p.add_argument("--claim", required=True, help="往来单编号")
        if key != "offset":
            p.add_argument("--txn-id", type=int, required=True)
        else:
            p.add_argument("--against", required=True, help="应付单编号")
        p.add_argument("--amount", type=money, required=key == "offset", help="默认使用整笔尚未分配的流水")
    command("void-payment", "撤销收付款或冲抵关联")
    command("cancel", "取消无有效付款的往来单")
    p = command("claims", "查看应收应付、部分结算和流水分配")
    p.add_argument("--party", help="只看指定别名")
    p.add_argument("--all", action="store_true", help="包括取消和撤销记录")
    p = command("settlement", "复算与某人的双向往来余额")
    p.add_argument("party")
    p = command("settlement-note", "记录双方确认的余额和差异说明，不改动流水")
    p.add_argument("party")
    p.add_argument("--expected", type=money, required=True, help="对方应付本人为正，本人应付对方为负")


def protected(db: sqlite3.Connection, entry_id: int) -> bool:
    return db.execute("""SELECT 1 FROM share_claims WHERE entry_id=? AND cancelled IS NULL
                         UNION ALL SELECT 1 FROM share_payments WHERE entry_id=? AND revoked IS NULL""",
                      (entry_id, entry_id)).fetchone() is not None


def _entry(db: sqlite3.Connection, entry_id: int) -> dict:
    row = core.get_entry(db, entry_id)
    if row["voided"] or row["duplicate_of"] is not None:
        raise ValueError("不能引用已作废或已排除的流水")
    return row


def _basis(db: sqlite3.Connection, entry_id: int, *, purchase: bool = False) -> int:
    # 已有独立退款时仍可分摊原消费，退款本身和规划、往来付款均不能产生新应收。
    if purchase:
        from . import planning

        if protected(db, entry_id) or planning.protected(db, entry_id):
            raise ValueError("请先核实已有的往来或规划关联")
        if db.execute("SELECT 1 FROM refund_links WHERE credit=? AND revoked IS NULL", (entry_id,)).fetchone():
            raise ValueError("退款到账不能作为应收款的原支出")
    else:
        core.check_editable(db, entry_id)
    return db.execute("SELECT max(id) FROM revisions WHERE entry_id=?", (entry_id,)).fetchone()[0]


def _previous(db: sqlite3.Connection, entry_id: int, basis: int) -> dict:
    row = db.execute("SELECT * FROM revisions WHERE id=? AND entry_id=?", (basis, entry_id)).fetchone()
    if row is None or row["voided"] or row["duplicate_of"] is not None:
        raise ValueError("关联前的有效流水版本不存在")
    return dict(row)


def _claim(db: sqlite3.Connection, key: str, side: str | None = None) -> dict:
    row = db.execute("SELECT * FROM share_balances WHERE claim_key=? AND cancelled IS NULL",
                     (core._required(key, "往来单编号"),)).fetchone()
    if row is None or (side and row["side"] != side):
        raise ValueError("往来单不存在、已取消或方向不符")
    return dict(row)


def _purchase_share(db: sqlite3.Connection, entry: dict, basis: int) -> int:
    initial = _previous(db, entry["id"], basis)
    if entry["kind"] != "expense" or initial["kind"] != "expense" or entry["refund_minor"] != initial["refund_minor"]:
        raise ValueError("应收款必须关联原支出，不能更改商户退款")
    active = db.execute("SELECT * FROM share_balances WHERE entry_id=? AND cancelled IS NULL",
                        (entry["id"],)).fetchall()
    if any(c["basis"] != basis for c in active):
        raise ValueError("同一原支出的分摊依据不一致")
    if not active:
        return initial["share_minor"]
    credits = db.execute("""SELECT r.amount_minor, c.share_minor FROM refund_links r
                            JOIN current_entries c ON c.id=r.credit
                            WHERE r.purchase=? AND r.revoked IS NULL""", (entry["id"],)).fetchall()
    net = -entry["amount_minor"] - entry["refund_minor"] - sum(r["amount_minor"] for r in credits)
    returned = sum(r["share_minor"] for r in credits)
    if returned > initial["share_minor"]:
        raise ValueError("本人退款份额超过原有份额，请先核对原支出与退款")
    other = sum(c["amount_minor"] for c in active)
    if other > net:
        raise ValueError("对方承担总额超过扣除商户退款后的支出")
    # 独立退款在到账月扣除。原支出保留其本人退款份额，已有人工分摊不能再减一次。
    return min(initial["share_minor"], net - other + returned) + sum(c["offset_minor"] for c in active)


def _refresh_purchase(db: sqlite3.Connection, claim: dict, reason: str) -> None:
    entry = _entry(db, claim["entry_id"])
    share = _purchase_share(db, entry, claim["basis"])
    core._record(db, dict(entry, share_minor=share), reason)


def _create(db: sqlite3.Connection, a: argparse.Namespace, reason: str) -> None:
    key = core._required(a.key, "往来单编号")
    if db.execute("SELECT 1 FROM share_claims WHERE claim_key=?", (key,)).fetchone():
        raise ValueError("往来单编号已使用")
    if a.amount <= 0:
        raise ValueError("往来金额必须大于零")
    if a.action == "claim":
        side, party, entry_id = "in", a.debtor, a.txn_id
        entry = _entry(db, entry_id)
        day = entry["date"]
        prior = db.execute("SELECT basis FROM share_claims WHERE entry_id=? AND cancelled IS NULL",
                           (entry_id,)).fetchone()
        basis = prior[0] if prior else _basis(db, entry_id, purchase=True)
    else:
        side, party, day = "out", a.creditor, core.validate_day(a.date)
        entry_id = basis = None
    db.execute("""INSERT INTO share_claims(claim_key,side,party,day,amount_minor,entry_id,basis,reason)
                  VALUES(?,?,?,?,?,?,?,?)""",
               (key, side, core._required(party, "对方别名"), day, a.amount, entry_id, basis, reason))
    if side == "in":
        _refresh_purchase(db, _claim(db, key), f"登记应收 {key}，{reason}")


def _payments(db: sqlite3.Connection, entry_id: int) -> list[sqlite3.Row]:
    return db.execute("""SELECT * FROM share_payments WHERE entry_id=? AND revoked IS NULL""",
                      (entry_id,)).fetchall()


def _payment_kind(entry: dict, previous: dict, side: str) -> str:
    if side == "in":
        if entry["amount_minor"] <= 0 or previous["kind"] not in ("income", "transfer"):
            raise ValueError("收回应收款需关联正数收入或转入记录，不能使用商户退款")
        return "reimbursement"
    if (entry["amount_minor"] >= 0 or previous["kind"] not in ("expense", "transfer")
            or previous["share_minor"] != -entry["amount_minor"] or previous["refund_minor"]):
        raise ValueError("偿还代付款需关联本人全额承担的支出或转出记录")
    return "expense"


def _apply(db: sqlite3.Connection, a: argparse.Namespace, reason: str) -> None:
    key = core._required(a.key, "收付款编号")
    if db.execute("SELECT 1 FROM share_payments WHERE payment_key=?", (key,)).fetchone():
        raise ValueError("收付款编号已使用")
    claim = _claim(db, a.claim, "out" if a.action == "repay" else "in")
    amount, against, entry_id, basis = a.amount, None, None, None
    if a.action == "offset":
        other = _claim(db, a.against, "out")
        if other["party"] != claim["party"] or amount > other["remaining_minor"]:
            raise ValueError("仅可冲抵同一对方的未付余额")
        against = other["claim_key"]
    else:
        entry_id = a.txn_id
        entry = _entry(db, entry_id)
        if entry["date"] < claim["day"]:
            raise ValueError("收付款日期不能早于往来单日期")
        prior = _payments(db, entry_id)
        basis = prior[0]["basis"] if prior else _basis(db, entry_id)
        kind = _payment_kind(entry, _previous(db, entry_id, basis), claim["side"])
        total = abs(entry["amount_minor"])
        left = total - sum(p["amount_minor"] for p in prior)
        amount = left if amount is None else amount
        if amount > left:
            raise ValueError("分配额超过实际流水剩余金额")
        if amount != total and a.action == "repay":
            raise ValueError("每笔偿付流水需全额关联，可分多笔偿还同一应付单")
    if amount <= 0 or amount > claim["remaining_minor"]:
        raise ValueError("本次金额必须大于零且不超过往来单余额")
    db.execute("""INSERT INTO share_payments(payment_key,claim_key,against_key,amount_minor,entry_id,basis,reason)
                  VALUES(?,?,?,?,?,?,?)""",
               (key, claim["claim_key"], against, amount, entry_id, basis, reason))
    if against is not None:
        _refresh_purchase(db, claim, f"冲抵 {key}，{reason}")
    elif not prior:
        core._record(db, dict(entry, kind=kind, share_minor=total), f"匹配往来款 {key}，{reason}")


def _undo(db: sqlite3.Connection, a: argparse.Namespace, reason: str) -> None:
    key = core._required(a.key, "编号")
    if a.action == "cancel":
        claim = _claim(db, key)
        if claim["settled_minor"]:
            raise ValueError("请先撤销该单已关联的收付款和冲抵")
        db.execute("UPDATE share_claims SET cancelled=?, cancelled_utc=CURRENT_TIMESTAMP WHERE claim_key=?",
                   (reason, key))
        if claim["side"] == "in":
            _refresh_purchase(db, claim, f"取消应收 {key}，{reason}")
        return
    payment = db.execute("SELECT * FROM share_payments WHERE payment_key=? AND revoked IS NULL", (key,)).fetchone()
    if payment is None:
        raise ValueError("收付款关联不存在或已撤销")
    db.execute("UPDATE share_payments SET revoked=?, revoked_utc=CURRENT_TIMESTAMP WHERE payment_key=?",
               (reason, key))
    if payment["against_key"] is not None:
        _refresh_purchase(db, _claim(db, payment["claim_key"]), f"撤销冲抵 {key}，{reason}")
    elif not _payments(db, payment["entry_id"]):
        entry = _entry(db, payment["entry_id"])
        previous = _previous(db, entry["id"], payment["basis"])
        core._record(db, dict(entry, kind=previous["kind"], share_minor=previous["share_minor"]),
                     f"撤销往来款 {key}，{reason}")


def _balances(db: sqlite3.Connection, party: str | None, history: bool = False) -> dict:
    claims = [dict(c) for c in db.execute("""SELECT * FROM share_balances
        WHERE (? OR cancelled IS NULL) AND (? IS NULL OR party=?) ORDER BY day,claim_key""",
        (history, party, party))]
    payments = []
    for p in db.execute("""SELECT p.*, c.side, c.party FROM share_payments p JOIN share_claims c USING(claim_key)
                           WHERE (? OR p.revoked IS NULL) AND (? IS NULL OR c.party=?) ORDER BY payment_key""",
                        (history, party, party)):
        payments.append(dict(p))
    incoming = sum(c["remaining_minor"] for c in claims if c["side"] == "in")
    outgoing = sum(c["remaining_minor"] for c in claims if c["side"] == "out")
    unallocated = []
    for entry_id in sorted({p["entry_id"] for p in payments if p["entry_id"] and not p["revoked"]}):
        entry = _entry(db, entry_id)
        amount = abs(entry["amount_minor"]) - sum(p["amount_minor"] for p in _payments(db, entry_id))
        if amount:
            unallocated.append({"entry_id": entry_id, "amount_minor": amount})
    return dict(claims=claims, payments=payments, receivable_minor=incoming, payable_minor=outgoing,
                net_minor=incoming - outgoing, unallocated=unallocated)


def _settlement(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    party = core._required(a.party, "对方别名")
    result = _balances(db, party)
    if not result["claims"]:
        raise ValueError("该别名没有有效往来单")
    # 仅对当前成员与金额解释差异，即使总额不变也不能沿用另一批凭证的说明。
    state = json.dumps([result["claims"], result["payments"]], sort_keys=True, ensure_ascii=False)
    if a.action == "settlement-note":
        db.execute("INSERT INTO share_notes(party,state,expected_minor,reason) VALUES(?,?,?,?)",
                   (party, state, a.expected, core._required(a.reason, "差异说明")))
    note = db.execute("SELECT * FROM share_notes WHERE party=? ORDER BY id DESC LIMIT 1", (party,)).fetchone()
    result["party"] = party
    result["stale"] = note is not None and note["state"] != state
    if note and not result["stale"]:
        result.update(expected_minor=note["expected_minor"], reason=note["reason"],
                      difference_minor=result["net_minor"] - note["expected_minor"])
    return result


def run(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    if a.action in ("settlement", "settlement-note"):
        return _settlement(db, a)
    if a.action == "claims":
        return _balances(db, core._required(a.party, "对方别名") if a.party is not None else None, a.all)
    reason = core._required(a.reason, "依据")
    if a.action in ("claim", "owe"):
        _create(db, a, reason)
    elif a.action in ("receive", "repay", "offset"):
        _apply(db, a, reason)
    elif a.action in ("void-payment", "cancel"):
        _undo(db, a, reason)
    else:
        raise ValueError("未知费用往来命令")
    return dict(_balances(db, None), ok=True)


def display(action: str, r: dict) -> None:
    for c in r["claims"]:
        side = "应收" if c["side"] == "in" else "应付"
        state = "已取消" if c["cancelled"] else f"未结 {fmt(c['remaining_minor'])}"
        print(f"{c['claim_key']}  {c['party']}  {c['day']}  {side} {fmt(c['amount_minor'])}  {state}")
    for p in r["payments"]:
        target = "冲抵 " + p["against_key"] if p["against_key"] else f"流水 #{p['entry_id']}"
        state = "已撤销" if p["revoked"] else ""
        print(f"  {p['payment_key']}  {p['claim_key']}  {target}  {fmt(p['amount_minor'])} {state}")
    print(f"未收 {fmt(r['receivable_minor'])}  未付 {fmt(r['payable_minor'])}  净应收 {fmt(r['net_minor'])}")
    for receipt in r["unallocated"]:
        print(f"注意，流水 #{receipt['entry_id']} 已整笔记为回款，待分配 {fmt(receipt['amount_minor'])}")
    if r.get("stale"):
        print("往来凭证已变动，请重新核对差异说明。")
    elif "expected_minor" in r:
        print(f"核对余额 {fmt(r['expected_minor'])}  账面差额 {fmt(r['difference_minor'])}  {r['reason']}")


def validate(db: sqlite3.Connection) -> None:
    checked = set()
    for c in db.execute("SELECT * FROM share_balances WHERE cancelled IS NULL"):
        core.validate_day(c["day"])
        if c["remaining_minor"] < 0:
            raise ValueError("往来单已超额结算")
        if c["side"] == "in":
            entry = _entry(db, c["entry_id"])
            if c["day"] != entry["date"] or _purchase_share(db, entry, c["basis"]) != entry["share_minor"]:
                raise ValueError("应收款和原支出不一致")
            checked.add(entry["id"])
    receipts = {}
    for p in db.execute("SELECT * FROM share_payments WHERE revoked IS NULL"):
        claim = _claim(db, p["claim_key"])
        if p["against_key"] is not None:
            opposing = _claim(db, p["against_key"], "out")
            if claim["side"] != "in" or claim["party"] != opposing["party"]:
                raise ValueError("冲抵双方不一致")
            continue
        entry = _entry(db, p["entry_id"])
        previous = _previous(db, entry["id"], p["basis"])
        if (entry["id"] in checked or entry["date"] < claim["day"] or
                entry["kind"] != _payment_kind(entry, previous, claim["side"]) or
                entry["share_minor"] != abs(entry["amount_minor"]) or
                receipts.setdefault(entry["id"], p["basis"]) != p["basis"]):
            raise ValueError("收付款关联或日期不一致")
    for entry_id in receipts:
        amount = _entry(db, entry_id)["amount_minor"]
        allocated = sum(p["amount_minor"] for p in _payments(db, entry_id))
        if allocated > abs(amount) or (amount < 0 and allocated != -amount):
            raise ValueError("收付款分配与流水金额不一致")
