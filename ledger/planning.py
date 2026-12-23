"""保存每次预算安排的理由，只把已有的实际交易用作付款凭证。"""

from __future__ import annotations

import argparse
import calendar
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from . import core, sharing
from .amounts import fmt, money

WRITE_COMMANDS = {
    "commitment", "adjust-commitment", "cancel-commitment", "paid", "undo-paid",
    "reserve", "release", "use-reservation", "reopen-reservation", "move-budget",
    "category-budget", "snapshot", "feedback", "treatment",
}
COMMANDS = WRITE_COMMANDS | {"commitments", "budget-status", "afford", "cart", "explain"}
_PURPOSES = {"recurring": "经常性", "discretionary": "可选", "commitment": "确定支出"}


def register(sub: argparse._SubParsersAction) -> None:
    def command(name: str, title: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=title)
        if name in WRITE_COMMANDS:
            p.add_argument("--reason", required=True, help="记录此次变更的依据")
        return p

    for name, title in (("commitment", "登记确定要付的款项"), ("adjust-commitment", "改为新的应付总额"),
                        ("cancel-commitment", "取消尚未支付的部分"), ("paid", "把实际付款关联到确定支出"),
                        ("undo-paid", "撤销付款关联，保留原始支出")):
        p = command(name, title)
        p.add_argument("name")
        if name in {"commitment", "adjust-commitment"}:
            p.add_argument("amount", type=money)
        if name == "commitment":
            p.add_argument("--due", required=True)
            p.add_argument("--account", help="限定付款账户")
        if name in {"paid", "undo-paid"}:
            p.add_argument("--txn-id", type=int, required=True)
    p = command("commitments", "按到期日列出未付款及逾期款")
    p.add_argument("--through", help="截至该日，含该日")
    p.add_argument("--all", action="store_true", help="包括已付清及取消的项目")
    p = command("reserve", "从月度预算中预留款项")
    p.add_argument("name")
    p.add_argument("month")
    p.add_argument("amount", type=money)
    for name, title in (("release", "释放预留"), ("use-reservation", "用实际消费核销预留"),
                        ("reopen-reservation", "恢复预留并解除原关联")):
        p = command(name, title)
        p.add_argument("id", type=int)
        if name == "use-reservation":
            p.add_argument("--txn-id", type=int, required=True)
    p = command("category-budget", "设置当月某一分类的预算")
    p.add_argument("month")
    p.add_argument("category")
    p.add_argument("amount", type=money)
    p = command("move-budget", "在两个月份间调剂预算")
    p.add_argument("source")
    p.add_argument("target")
    p.add_argument("amount", type=money)
    p.add_argument("--rollover", action="store_true", help="只允许向后续月份结转")
    p = command("budget-status", "查看实际支出、预留、可用预算与分类")
    p.add_argument("month")
    for name, title in (("afford", "试算单笔购买及后续费用"), ("cart", "试算 JSON 购物清单")):
        p = command(name, title)
        p.add_argument("--available", type=money, required=True, help="当前可用余额")
        p.add_argument("--start", default=date.today().isoformat(), help="起始日期，默认本地今天")
        p.add_argument("--through", required=True, help="截止日期，含当日")
        p.add_argument("--reserve", type=money, default=0, help="额外保留的金额")
        p.add_argument("--daily", type=money, default=0, help="每天另需的生活费")
        if name == "afford":
            p.add_argument("amount", type=money)
            p.add_argument("--ongoing", type=money, default=0, help="从购买日开始每月扣取的费用")
        else:
            p.add_argument("file", type=Path)
    p = command("snapshot", "保存当月预算、支出及其依据")
    p.add_argument("name")
    p.add_argument("month")
    p = command("explain", "对比已保存的月度快照和当前数据")
    p.add_argument("before")
    p.add_argument("--after", help="同月的另一份快照名称")
    p = command("treatment", "标记支出用途，不更改消费分类")
    p.add_argument("txn_id", type=int)
    p.add_argument("treatment", choices=_PURPOSES)
    p = command("feedback", "记录购后评价")
    p.add_argument("txn_id", type=int)
    p.add_argument("--used", choices=("yes", "no", "partly"), required=True)
    p.add_argument("--score", type=int, choices=range(1, 6))
    p.add_argument("--note", default="")


def _text(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("名称和理由必须是非空文本")
    return value.strip()


def _commitments(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute("""SELECT v.* FROM commitment_versions v WHERE v.id=(
        SELECT max(c.id) FROM commitment_versions c WHERE c.name=v.name)
        ORDER BY v.due_date,v.name""")
    items = []
    for v in rows:
        payments = db.execute("""SELECT p.entry_id,p.amount_minor FROM commitment_payments p
            JOIN commitment_versions c ON p.version_id=c.id
            WHERE c.name=? AND p.revoked_reason IS NULL ORDER BY p.id""", (v["name"],)).fetchall()
        paid = sum(p["amount_minor"] for p in payments)
        owing = v["amount_minor"] - paid
        if owing < 0:
            raise ValueError("已付金额大于应付总额，请核对付款")
        state = "cancelled" if v["cancelled"] else ("paid" if not owing else "open")
        items.append(dict(v, status=state, paid_minor=paid, remaining_minor=owing if state == "open" else 0,
                          payments=[dict(p) for p in payments], payment_ids=[p["entry_id"] for p in payments]))
    return items


def protected(db: sqlite3.Connection, entry_id: int) -> bool:
    return db.execute("""SELECT 1 FROM commitment_payments WHERE entry_id=? AND revoked_reason IS NULL
                         UNION ALL SELECT 1 FROM current_reservations WHERE entry_id=?""",
                      (entry_id, entry_id)).fetchone() is not None


def _expense(db: sqlite3.Connection, entry_id: int, *, transfer: bool = False) -> dict:
    row = core.get_entry(db, entry_id)
    if (row["voided"] or row["duplicate_of"] is not None or
            row["kind"] not in (("expense", "transfer") if transfer else ("expense",)) or
            -row["amount_minor"] <= row["refund_minor"] or (not transfer and row["share_minor"] == 0)):
        raise ValueError("须关联仍有效且有实际支出的交易")
    return row


def _evidence(db: sqlite3.Connection, entry_id: int, *, transfer: bool = False) -> dict:
    if sharing.protected(db, entry_id):
        raise ValueError("该交易已有往来关联，不能另作规划付款或核销预留")
    return _expense(db, entry_id, transfer=transfer)


def _payment(db: sqlite3.Connection, item: dict, entry_id: int) -> int:
    row = _evidence(db, entry_id, transfer=True)
    if item["account"] and item["account"] not in (row["account"], row["funding"]):
        raise ValueError("实际付款账户与限定账户不符")
    if row["date"] > date.today().isoformat():
        raise ValueError("不能把未来的记录当成已付款")
    # 另行到账的退款归入到账月份，核对这次付款时仍须减去已经退回的部分。
    linked = db.execute("SELECT coalesce(sum(amount_minor),0) FROM refund_links WHERE purchase=? AND revoked IS NULL",
                        (entry_id,)).fetchone()
    net = -row["amount_minor"] - row["refund_minor"] - (linked[0] if linked else 0)
    if net <= 0:
        raise ValueError("已退回全部款项，不能作为付款凭证")
    return net


def _change_commitment(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    name = _text(a.name)
    item = next((x for x in _commitments(db) if x["name"] == name), None)
    if a.action == "commitment":
        if item:
            raise ValueError("同名应付款已登记，调整总额请用 adjust-commitment")
        if a.amount <= 0:
            raise ValueError("应付金额必须为正")
        db.execute("""INSERT INTO commitment_versions(name,due_date,account,amount_minor,cancelled,reason)
                      VALUES(?,?,?,?,0,?)""",
                   (name, core.validate_day(a.due), _text(a.account) if a.account is not None else None,
                    a.amount, a.reason))
    elif not item:
        raise ValueError("未找到该笔应付款")
    elif a.action == "undo-paid":
        if a.txn_id not in item["payment_ids"]:
            raise ValueError("该交易不是这笔应付款的有效凭证")
        db.execute("""UPDATE commitment_payments SET revoked_reason=?,revoked_utc=CURRENT_TIMESTAMP
                      WHERE entry_id=? AND revoked_reason IS NULL""", (a.reason, a.txn_id))
    elif item["cancelled"]:
        raise ValueError("应付款已取消")
    elif a.action == "paid":
        if a.txn_id in item["payment_ids"]:
            return item
        if protected(db, a.txn_id):
            raise ValueError("这笔支出已用于其他应付款或预留")
        amount = _payment(db, item, a.txn_id)
        if amount > item["remaining_minor"]:
            raise ValueError("付款超过未付余额，请先核实应付总额")
        db.execute("""INSERT INTO commitment_payments(version_id,entry_id,amount_minor,reason)
                      VALUES(?,?,?,?)""", (item["id"], a.txn_id, amount, a.reason))
    else:
        cancel = a.action == "cancel-commitment"
        if cancel and item["status"] == "paid":
            raise ValueError("已全部付清，没有可取消的余额")
        total = item["amount_minor"] if cancel else a.amount
        if total < item["paid_minor"] or total <= 0:
            raise ValueError("新总额须为正且不得低于已付金额")
        db.execute("""INSERT INTO commitment_versions(name,due_date,account,amount_minor,cancelled,reason)
                      VALUES(?,?,?,?,?,?)""", (name, item["due_date"], item["account"], total, cancel, a.reason))
    return next(x for x in _commitments(db) if x["name"] == name)


def _status(db: sqlite3.Connection, month: str) -> dict:
    summary = core.review(db, month)
    holds = [dict(r) for r in db.execute("SELECT * FROM current_reservations WHERE month=? ORDER BY id", (month,))]
    reserved = sum(r["amount_minor"] for r in holds if r["state"] == "active")
    limits = db.execute("""SELECT c.* FROM category_budgets c WHERE c.month=? AND c.id=(
        SELECT max(v.id) FROM category_budgets v WHERE v.month=c.month AND v.category=c.category)
        ORDER BY c.category""", (month,))
    categories = []
    for row in limits:
        actual = summary["categories"].get(row["category"], 0)
        categories.append(dict(row, spent_minor=actual, remaining_minor=row["limit_minor"] - actual))
    movements = [dict(r) for r in db.execute(
        "SELECT * FROM budget_moves WHERE source=? OR target=? ORDER BY id", (month, month))]
    purposes: dict[str, int] = {}
    feedback = []
    for r in db.execute("""SELECT n.*,c.share_minor FROM spending_notes n JOIN current_entries c ON c.id=n.entry_id
            WHERE c.date LIKE ? AND c.kind='expense' AND c.voided=0 AND c.duplicate_of IS NULL
            AND n.id=(SELECT max(v.id) FROM spending_notes v WHERE v.entry_id=n.entry_id
                      AND (v.used IS NULL)=(n.used IS NULL)) ORDER BY n.entry_id""", (month + "-%",)):
        if r["used"]:
            feedback.append(dict(r))
        else:
            key = r["treatment"]
            purposes[key] = purposes.get(key, 0) + r["share_minor"]
    remaining = summary["remaining_minor"]
    return {"month": month, "budget_minor": summary["budget_minor"], "spent_minor": summary["personal_expense_minor"],
            "reserved_minor": reserved, "available_minor": None if remaining is None else remaining - reserved,
            "reservations": holds, "moves": movements, "limits": categories, "purposes": purposes,
            "feedback": feedback, "pending_pairs": summary["pending_pairs"], "issue_count": summary["issue_count"]}


def _budget(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    if a.action == "category-budget":
        if a.amount < 0:
            raise ValueError("分类预算不能为负")
        db.execute("INSERT INTO category_budgets(month,category,limit_minor,reason) VALUES(?,?,?,?)",
                   (core.validate_month(a.month), _text(a.category), a.amount, a.reason))
    elif a.action == "move-budget":
        if a.source == a.target or (a.rollover and a.target < a.source):
            raise ValueError("调剂月份须不同，结转只能转向后续月份")
        before, after = _status(db, a.source), _status(db, a.target)
        if before["budget_minor"] is None or after["budget_minor"] is None:
            raise ValueError("调剂前请先设置两个月的预算")
        if a.amount <= 0 or a.amount > min(before["budget_minor"], before["available_minor"]):
            raise ValueError("调剂金额须为正，且不超过原预算和扣除预留后的可用额度")
        # 在同一笔写事务中保存两个新版本，月报可直接使用最新限额。
        core.set_budget(db, a.source, before["budget_minor"] - a.amount)
        core.set_budget(db, a.target, after["budget_minor"] + a.amount)
        db.execute("INSERT INTO budget_moves(source,target,amount_minor,reason) VALUES(?,?,?,?)",
                   (a.source, a.target, a.amount, a.reason))
        return {"months": [_status(db, a.source), _status(db, a.target)]}
    elif a.action == "reserve":
        remaining = _status(db, a.month)["available_minor"]
        if remaining is None or a.amount <= 0 or a.amount > remaining:
            raise ValueError("预留金额须为正且不超出已设置的可用预算")
        return {"id": db.execute("INSERT INTO reservations(name,month,amount_minor,reason) VALUES(?,?,?,?)",
                                 (_text(a.name), a.month, a.amount, a.reason)).lastrowid}
    else:
        r = db.execute("SELECT * FROM current_reservations WHERE id=?", (a.id,)).fetchone()
        if not r:
            raise ValueError("预留不存在")
        if (r["state"] == "active") == (a.action == "reopen-reservation"):
            raise ValueError("未找到预留或预留状态不允许该操作")
        entry_id = None
        if a.action == "use-reservation":
            entry_id = a.txn_id
            day = _evidence(db, entry_id)["date"]
            if protected(db, entry_id) or day[:7] != r["month"] or day > date.today().isoformat():
                raise ValueError("须使用同月未关联其他预留或应付款的实际消费")
            state = "fulfilled"
        else:
            state = "active" if a.action == "reopen-reservation" else "released"
        db.execute("INSERT INTO reservation_events(reservation_id,state,entry_id,reason) VALUES(?,?,?,?)",
                   (a.id, state, entry_id, a.reason))
    return {"ok": True}


def _pricing(item: dict) -> int:
    if ("amount" in item) == ("amount_minor" in item):
        raise ValueError("每笔费用须提供主单位金额 amount 或分金额 amount_minor，不能同时提供")
    if "amount_minor" in item:
        value = item["amount_minor"]
    else:
        try:
            value = money(str(item["amount"]))
        except argparse.ArgumentTypeError as exc:
            raise ValueError("清单金额无效") from exc
    if type(value) is not int or value < 0:
        raise ValueError("金额须为非负整数分")
    return value


def _dates(start: date, end: date, frequency: str) -> list[date]:
    if not isinstance(frequency, str) or frequency not in {"weekly", "monthly", "yearly", "once"}:
        raise ValueError("费用频率须为 once、weekly、monthly 或 yearly")
    dates = []
    current = start
    while current <= end:
        dates.append(current)
        if frequency == "once":
            break
        if len(dates) > 5000:
            raise ValueError("单个项目费用超过 5000 期，请缩短试算区间")
        if frequency == "weekly":
            if (end - current).days < 7:
                break
            current += timedelta(days=7)
        else:
            # 始终按原起始日定位，避免 1 月 31 日的订阅经过二月后永久变成 28 日。
            next_index = current.year * 12 + current.month - 1 + (12 if frequency == "yearly" else 1)
            year, m = divmod(next_index, 12)
            if year > end.year:
                break
            current = date(year, m + 1, min(start.day, calendar.monthrange(year, m + 1)[1]))
    return dates


def _day(value: str) -> date:
    if not isinstance(value, str):
        raise ValueError("日期使用 YYYY-MM-DD")
    return date.fromisoformat(core.validate_day(value))


def _estimate(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    start, end = _day(a.start), _day(a.through)
    if end < start or min(a.reserve, a.daily) < 0:
        raise ValueError("起止日期顺序有误，或保留金额、日常费用为负")
    if a.action == "cart":
        items = json.loads(a.file.read_text(encoding="utf-8-sig"), parse_float=str)
        if isinstance(items, dict) and set(items) == {"items"}:
            items = items["items"]
    else:
        items = [{"amount_minor": a.amount, "ongoing": {"amount_minor": a.ongoing}}] if a.ongoing else [
            {"amount_minor": a.amount}]
    if not isinstance(items, list) or not items:
        raise ValueError("清单须为非空数组")
    schedule = []
    historical = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) - {"amount", "amount_minor", "name", "pay_date", "ongoing",
                                                      "ongoing_monthly", "txn_id", "category", "account"}:
            raise ValueError("清单项目须为对象，请核对支持的字段")
        name = _text(item.get("name", "购买"))
        if "txn_id" in item:
            entry_id = item["txn_id"]
            if (type(entry_id) is not int or entry_id in seen or set(item) - {"txn_id", "name"}):
                raise ValueError("已购回顾须使用不同的交易编号，不得附加新费用")
            row = _expense(db, entry_id)
            if row["date"] > a.start:
                raise ValueError("已购交易日期不能晚于试算起点")
            historical.append({"id": entry_id, "share_minor": row["share_minor"]})
            seen.add(entry_id)
            continue
        pay = _day(item.get("pay_date", a.start))
        if not start <= pay <= end:
            raise ValueError("购买日须在试算区间内")
        details = {"name": name, "category": item.get("category"), "account": item.get("account")}
        schedule.append(dict(details, date=pay.isoformat(), amount_minor=_pricing(item), kind="purchase"))
        if "ongoing" in item and "ongoing_monthly" in item:
            raise ValueError("请只提供一种持续费用")
        ongoing = item.get("ongoing")
        if "ongoing_monthly" in item:
            ongoing = {"amount": item["ongoing_monthly"]}
        if ongoing is not None:
            if not isinstance(ongoing, dict) or set(ongoing) - {"amount", "amount_minor", "frequency",
                                                               "start_date", "end_date"}:
                raise ValueError("持续费用信息有误")
            first = _day(ongoing.get("start_date", pay.isoformat()))
            last = _day(ongoing.get("end_date", a.through))
            if first < pay or first > last:
                raise ValueError("持续费用须从购买日或之后开始且不晚于结束日")
            cost = _pricing(ongoing)
            for when in _dates(first, min(last, end), ongoing.get("frequency", "monthly")):
                schedule.append(dict(details, date=when.isoformat(), amount_minor=cost, kind="ongoing"))
    schedule.sort(key=lambda r: r["date"])
    monthly: dict[str, int] = {}
    for row in schedule:
        month = row["date"][:7]
        monthly[month] = monthly.get(month, 0) + row["amount_minor"]
    checks = []
    for month, cost in monthly.items():
        state = _status(db, month)
        available = state["available_minor"]
        checks.append({"month": month, "cost_minor": cost, "available_minor": available,
                       "after_minor": None if available is None else available - cost,
                       "pending_pairs": state["pending_pairs"], "issue_count": state["issue_count"]})
    due = sum(r["remaining_minor"] for r in _commitments(db) if r["due_date"] <= a.through)
    held = sum(r[0] for r in db.execute("""SELECT amount_minor FROM current_reservations
        WHERE state='active' AND month BETWEEN ? AND ?""", (a.start[:7], a.through[:7])))
    base = ((end - start).days + 1) * a.daily
    before = a.available - due - held - a.reserve - base
    total = sum(monthly.values())
    return {"start": a.start, "through": a.through, "available_minor": a.available,
            "committed_minor": due, "reserved_minor": held, "extra_reserve_minor": a.reserve,
            "daily_total_minor": base, "before_minor": before, "cost_minor": total, "after_minor": before - total,
            "schedule": schedule, "months": checks, "historical": historical}


def _payload(db: sqlite3.Connection, month: str) -> dict:
    status = _status(db, month)
    fields = ("amount_minor", "kind", "category", "share_minor", "refund_minor", "duplicate_of", "voided")
    status["entries"] = {str(row["id"]): {key: row[key] for key in fields}
                         for row in core.month_entries(db, month)}
    return status


def _saved(db: sqlite3.Connection, name: str) -> dict:
    row = db.execute("SELECT payload FROM budget_snapshots WHERE name=?", (_text(name),)).fetchone()
    if not row:
        raise ValueError("未找到已保存的快照")
    return json.loads(row[0])


def _explain(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    before = _saved(db, a.before)
    after = _saved(db, a.after) if a.after else _payload(db, before["month"])
    if before["month"] != after["month"]:
        raise ValueError("只能对比同一月份的快照")
    actual = before["spent_minor"] - after["spent_minor"]
    hold = before["reserved_minor"] - after["reserved_minor"]
    budget = delta = None
    if before["budget_minor"] is not None and after["budget_minor"] is not None:
        budget = after["budget_minor"] - before["budget_minor"]
        delta = budget + actual + hold
    a_rows, b_rows = before["entries"], after["entries"]
    return {"month": before["month"], "before_minor": before["available_minor"],
            "after_minor": after["available_minor"], "change_minor": delta,
            "components": {"budget_minor": budget, "spending_minor": actual, "reservation_minor": hold},
            "new_ids": sorted(map(int, b_rows.keys() - a_rows.keys())),
            "changed_ids": sorted(int(i) for i in a_rows.keys() & b_rows.keys() if a_rows[i] != b_rows[i])}


def validate(db: sqlite3.Connection) -> None:
    """验证已关联付款的有效性与金额。实际超支允许如实记录。"""
    seen = set()
    for item in _commitments(db):
        for proof in item["payments"]:
            if proof["amount_minor"] != _payment(db, item, proof["entry_id"]):
                raise ValueError("实际付款与已登记付款金额不一致")
            seen.add(proof["entry_id"])
    for item in db.execute("SELECT * FROM current_reservations WHERE state='fulfilled'"):
        row = _evidence(db, item["entry_id"])
        if row["id"] in seen or row["date"][:7] != item["month"]:
            raise ValueError("该笔消费的预留关联重复或跨月")
        seen.add(row["id"])


def run(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    action = a.action
    if action in WRITE_COMMANDS:
        a.reason = _text(a.reason)
    if action == "commitments":
        through = core.validate_day(a.through) if a.through else None
        rows = [r for r in _commitments(db) if (a.all or r["status"] == "open")
                and (not through or r["due_date"] <= through)]
        return {"commitments": rows, "remaining_minor": sum(r["remaining_minor"] for r in rows)}
    if action in {"commitment", "adjust-commitment", "cancel-commitment", "paid", "undo-paid"}:
        return _change_commitment(db, a)
    if action == "budget-status":
        return _status(db, a.month)
    if action in {"afford", "cart"}:
        return _estimate(db, a)
    if action == "snapshot":
        name = _text(a.name)
        if db.execute("SELECT 1 FROM budget_snapshots WHERE name=?", (name,)).fetchone():
            raise ValueError("快照已存在，请使用新名称")
        payload = _payload(db, a.month)
        db.execute("INSERT INTO budget_snapshots(name,month,payload,reason) VALUES(?,?,?,?)",
                   (name, a.month, json.dumps(payload, ensure_ascii=False), a.reason))
        return {"ok": True, "name": name}
    if action == "explain":
        return _explain(db, a)
    if action in {"feedback", "treatment"}:
        _expense(db, a.txn_id)
        db.execute("""INSERT INTO spending_notes(entry_id,treatment,used,score,note,reason)
            VALUES(?,?,?,?,?,?)""", (a.txn_id, getattr(a, "treatment", None), getattr(a, "used", None),
                                     getattr(a, "score", None), getattr(a, "note", ""), a.reason))
        return {"ok": True}
    if action not in COMMANDS:
        raise ValueError("未知预算操作")
    return _budget(db, a)


def _value(n: int | None) -> str:
    return "未设预算" if n is None else fmt(n)


def _show_commitment(row: dict) -> None:
    label = {"open": "未结清", "cancelled": "余款已取消", "paid": "已付清"}[row["status"]]
    print(f"{row['due_date']}  {row['name']}  {label}，已付 {fmt(row['paid_minor'])}，"
          f"未付 {fmt(row['remaining_minor'])}")


def display(action: str, r: dict) -> None:
    if action == "commitments":
        for row in r["commitments"]:
            _show_commitment(row)
        print("合计未付", fmt(r["remaining_minor"]))
    elif "status" in r:
        _show_commitment(r)
    elif action == "reserve":
        print(f"已登记预留 #{r['id']}")
    elif action in {"budget-status", "move-budget"}:
        for month in r.get("months", [r]):
            print(month["month"], "预算", _value(month["budget_minor"]), "本人净支出", fmt(month["spent_minor"]),
                  "已预留", fmt(month["reserved_minor"]), "可用", _value(month["available_minor"]))
            for item in month["reservations"]:
                state = {"active": "有效", "released": "已释放", "fulfilled": "已核销"}[item["state"]]
                print(f"  预留 #{item['id']} {item['name']}  {fmt(item['amount_minor'])}  {state}")
            for item in month["limits"]:
                print(" ", item["category"], "预算", fmt(item["limit_minor"]), "余量", fmt(item["remaining_minor"]))
            for key, value in month["purposes"].items():
                print(" ", _PURPOSES[key], fmt(value))
            for item in month["feedback"]:
                print(f"  购后评价 #{item['entry_id']}  {item['used']}  {item['score'] or '未评分'}  {item['note']}")
            if month["pending_pairs"] or month["issue_count"]:
                print("有待核对的记录，金额可能变化。")
    elif action in {"afford", "cart"}:
        print(r["start"], "至", r["through"], "不计未来收入")
        print("到期未付", fmt(r["committed_minor"]), "月内预留", fmt(r["reserved_minor"]),
              "额外保留", fmt(r["extra_reserve_minor"]), "日常费用", fmt(r["daily_total_minor"]))
        print("购买前余额", fmt(r["before_minor"]), "清单合计", fmt(r["cost_minor"]), "购买后余额", fmt(r["after_minor"]))
        for item in r["months"]:
            print(item["month"], "新增", fmt(item["cost_minor"]), "扣除后预算", _value(item["after_minor"]),
                  "有待核对交易" if item["pending_pairs"] or item["issue_count"] else "")
        for item in r["historical"]:
            print(f"已购 #{item['id']}  {fmt(item['share_minor'])}，不再扣款")
    elif action == "explain":
        print(r["month"], "可用额度变化", _value(r["change_minor"]))
        c = r["components"]
        print("预算影响", _value(c["budget_minor"]), "支出影响", fmt(c["spending_minor"]),
              "预留影响", fmt(c["reservation_minor"]))
        print("新增交易", r["new_ids"], "有改动的交易", r["changed_ids"])
    else:
        print("已保存")
