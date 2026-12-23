"""入账与核对。账单格式、个人分类和人工判断彼此独立。"""

from __future__ import annotations

import calendar
import json
import sqlite3
from datetime import date, time
from pathlib import Path

from .reports import monthly


def _required(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{label}不能为空或含空字符")
    return value.strip()


def validate_day(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("日期使用 YYYY-MM-DD")
    return value


def validate_month(value: str) -> str:
    validate_day(f"{value}-01")
    return value


def _check_state(amount: int, kind: str, share: int, refund: int = 0) -> None:
    if kind not in ("expense", "income", "refund", "transfer", "reimbursement"):
        raise ValueError("不支持的交易性质")
    if amount == 0 or (kind == "expense" and amount > 0) or (kind in ("income", "refund") and amount < 0):
        raise ValueError("交易性质与金额方向不符")
    if type(refund) is not int or refund < 0 or (refund and kind != "expense"):
        raise ValueError("只允许在支出上登记非负的已退金额")
    if type(share) is not int or not 0 <= share <= abs(amount) - refund:
        raise ValueError("个人份额必须在零和该笔金额之间")
    if kind in ("income", "transfer", "reimbursement") and share != abs(amount):
        raise ValueError("仅支出和退款支持设置本人份额")


def _record(db: sqlite3.Connection, row: dict, reason: str) -> None:
    refund = row.get("refund_minor", 0)
    _check_state(row["amount_minor"], row["kind"], row["share_minor"], refund)
    db.execute("""INSERT INTO revisions(entry_id,kind,category,share_minor,duplicate_of,voided,reason,refund_minor)
                  VALUES (?,?,?,?,?,?,?,?)""",
               (row["id"], row["kind"], _required(row["category"], "分类"), row["share_minor"],
                row.get("duplicate_of"), row.get("voided", 0), _required(reason, "判断依据"), refund))


def _validate_rules(rules: list[dict]) -> None:
    if not isinstance(rules, list):
        raise ValueError("分类规则须为 JSON 数组")
    for rule in rules:
        if (not isinstance(rule, dict) or set(rule) - {"contains", "category", "account"}
                or not {"contains", "category"} <= set(rule)):
            raise ValueError("规则需要 contains 和 category，可另指定 account")
        for key, value in rule.items():
            _required(value, key)


def _new_entry(db: sqlite3.Connection, row: dict, reason: str, rules: list[dict]) -> int:
    account = _required(row["account"], "账户")
    entry_id = db.execute("""INSERT INTO entries
        (date,account,external_id,description,amount_minor,original_kind,original_category,
         source,funding,time,counterparty,original_currency,original_minor)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (validate_day(row["date"]), account, row.get("external_id") or None, row["description"],
         row["amount_minor"], row["kind"], row["category"], row.get("source", "manual"),
         row.get("funding", account), row.get("time", ""), row.get("counterparty", ""),
         row.get("currency", ""), row.get("original_minor"))).lastrowid
    state = dict(row, id=entry_id, share_minor=abs(row["amount_minor"]) - row.get("refund_minor", 0))
    if row["category"] == "未分类":
        for i, rule in enumerate(rules, 1):
            if (rule.get("account", account) == account and
                    rule["contains"].casefold() in row["description"].casefold()):
                state["category"] = rule["category"]
                reason += f"，匹配本批次第 {i} 条分类规则"
                break
    _record(db, state, reason)
    return entry_id


def add_manual(db: sqlite3.Connection, day: str, account: str, amount: int,
               description: str, category: str = "未分类", kind: str | None = None, *,
               clock: str | None = None, merchant: str | None = None) -> int:
    if clock is not None and (time.fromisoformat(clock).isoformat(timespec="seconds") != clock or len(clock) != 8):
        raise ValueError("付款时间须为 HH:MM:SS")
    return _new_entry(db, {"date": day, "account": account, "amount_minor": amount,
                           "time": clock or "", "counterparty": merchant or "",
                           "description": _required(description, "摘要"), "category": category,
                           "kind": kind or ("expense" if amount < 0 else "income")}, "手工补录", [])


def import_csv(db: sqlite3.Connection, path: Path, mapping: dict | None = None,
               rules: list[dict] | None = None) -> dict:
    """兼容旧版通用 CSV 接口。"""
    from .statements import import_file
    return import_file(db, path, source="csv", mapping=mapping, rules=rules)


def get_entry(db: sqlite3.Connection, entry_id: int) -> dict:
    row = db.execute("SELECT * FROM current_entries WHERE id=?", (entry_id,)).fetchone()
    if not row:
        raise ValueError(f"找不到交易 #{entry_id}")
    return dict(row)


def explain(db: sqlite3.Connection, entry_id: int) -> dict:
    entry = get_entry(db, entry_id)
    entry["sources"] = [dict(r) for r in db.execute("""
        SELECT b.id,b.name,b.digest,e.line,b.created_utc,b.mapping,b.rules,b.source,b.file_size,e.observation
        FROM evidence e JOIN batches b ON b.id=e.batch_id WHERE e.entry_id=? ORDER BY b.id""", (entry_id,))]
    for item in entry["sources"]:
        item["observation"] = json.loads(item["observation"])
    entry["refund_links"] = [dict(r) for r in db.execute(
        "SELECT * FROM refund_links WHERE purchase=? OR credit=?", (entry_id, entry_id))]
    entry["issues"] = [dict(r) for r in db.execute("SELECT * FROM issues WHERE entry_id=?", (entry_id,))]
    entry["history"] = [dict(r) for r in db.execute(
        "SELECT * FROM revisions WHERE entry_id=? ORDER BY id", (entry_id,))]
    entry["pair_history"] = [dict(r) for r in db.execute(
        "SELECT * FROM distinct_pairs WHERE left_id=? OR right_id=? ORDER BY id", (entry_id, entry_id))]
    return entry


def adjust(db: sqlite3.Connection, entry_id: int, reason: str, *, kind: str | None = None,
           category: str | None = None, share_minor: int | None = None, refund_minor: int | None = None) -> None:
    entry = get_entry(db, entry_id)
    check_editable(db, entry_id)
    if entry["duplicate_of"] is not None or entry["voided"]:
        raise ValueError("该条已排除，请更正保留的记录，或先恢复")
    if all(x is None for x in (kind, category, share_minor, refund_minor)):
        raise ValueError("请指定要更正的性质、分类或本人份额")
    if kind is not None and kind != entry["kind"]:
        entry.update(kind=kind, share_minor=abs(entry["amount_minor"]), refund_minor=0)
    if refund_minor is not None:
        if entry["share_minor"] == abs(entry["amount_minor"]) - entry["refund_minor"]:
            entry["share_minor"] = abs(entry["amount_minor"]) - refund_minor
        entry["refund_minor"] = refund_minor
    if category is not None:
        entry["category"] = category
    if share_minor is not None:
        entry["share_minor"] = share_minor
    _record(db, entry, reason)


def _separate_pairs(db: sqlite3.Connection) -> dict[tuple[int, int], tuple[int, int]]:
    return {tuple(sorted((p["aroot"], p["broot"]))): (p["left_id"], p["right_id"])
            for p in db.execute("SELECT * FROM distinct_roots")}


def possible_pairs(db: sqlite3.Connection, month: str | None = None) -> list[dict]:
    """同日同额只用于提示，不自动认定是重复。"""
    prefix = validate_month(month) + "-" if month else ""
    sql = """SELECT a.id AS left_id,b.id AS right_id,a.date,a.amount_minor,
           a.account AS left_account,b.account AS right_account,
           a.description AS left_text,b.description AS right_text
           FROM current_entries a JOIN current_entries b
           ON a.date=b.date AND a.amount_minor=b.amount_minor AND a.id<b.id
           WHERE a.duplicate_of IS NULL AND b.duplicate_of IS NULL AND a.date LIKE ?
           AND a.voided=0 AND b.voided=0
           ORDER BY a.date,a.id,b.id"""
    separate = _separate_pairs(db)
    return [dict(r) for r in db.execute(sql, (prefix + "%",))
            if (r["left_id"], r["right_id"]) not in separate]


def check_editable(db: sqlite3.Connection, entry_id: int) -> None:
    from . import planning, sharing
    if sharing.protected(db, entry_id):
        raise ValueError("请先撤销该笔交易的往来关联")
    if planning.protected(db, entry_id):
        raise ValueError("请先撤销该笔交易的规划关联")
    if db.execute("SELECT 1 FROM refund_links WHERE revoked IS NULL AND (purchase=? OR credit=?)",
                  (entry_id, entry_id)).fetchone():
        raise ValueError("请先撤销退款关联")


def _check_dependents(db: sqlite3.Connection, entry_id: int) -> None:
    check_editable(db, entry_id)
    if db.execute("SELECT 1 FROM current_entries WHERE duplicate_of=?", (entry_id,)).fetchone():
        raise ValueError("该条已是其他记录的保留项，请先恢复依赖它的记录")


def decide_pair(db: sqlite3.Connection, entry_id: int, keep_id: int, reason: str,
                *, separate: bool = False) -> None:
    reason = _required(reason, "判断依据")
    row, keep = get_entry(db, entry_id), get_entry(db, keep_id)
    if entry_id == keep_id or row["duplicate_of"] or keep["duplicate_of"] or row["voided"] or keep["voided"]:
        raise ValueError("请选择两笔不同且仍在统计的记录")
    if (row["amount_minor"], row["date"]) != (keep["amount_minor"], keep["date"]):
        raise ValueError("只支持核对同日、同方向、同金额的交易")
    pair = tuple(sorted((entry_id, keep_id)))
    prior = _separate_pairs(db).get(pair)
    if prior:
        raise ValueError(f"已有独立交易判断。要改判，请先用 reopen {prior[0]} {prior[1]} --reason 依据")
    if separate:
        db.execute("INSERT INTO distinct_pairs(left_id,right_id,active,reason) VALUES(?,?,1,?)", (*pair, reason))
        return
    _check_dependents(db, entry_id)
    _record(db, dict(row, duplicate_of=keep_id), reason)


def reopen(db: sqlite3.Connection, entry_id: int, other_id: int, reason: str) -> None:
    pair = sorted((entry_id, other_id))
    if not db.execute("SELECT 1 FROM distinct_roots WHERE left_id=? AND right_id=?", pair).fetchone():
        raise ValueError("这对记录没有生效中的独立交易判断")
    db.execute("INSERT INTO distinct_pairs(left_id,right_id,active,reason) VALUES(?,?,0,?)",
               (*pair, _required(reason, "判断依据")))


def void(db: sqlite3.Connection, entry_id: int, reason: str) -> None:
    row = get_entry(db, entry_id)
    if row["duplicate_of"] is not None or row["voided"]:
        raise ValueError("该条已排除")
    _check_dependents(db, entry_id)
    _record(db, dict(row, voided=1), reason)


def restore(db: sqlite3.Connection, entry_id: int, reason: str) -> None:
    row = get_entry(db, entry_id)
    if row["duplicate_of"] is None and not row["voided"]:
        raise ValueError("该条仍在统计中")
    _record(db, dict(row, duplicate_of=None, voided=0), reason)


def month_entries(db: sqlite3.Connection, month: str) -> list[dict]:
    return [dict(r) for r in db.execute("SELECT * FROM current_entries WHERE date LIKE ? ORDER BY date,id",
                                        (validate_month(month) + "-%",))]


def set_budget(db: sqlite3.Connection, month: str, limit_minor: int) -> None:
    if limit_minor < 0:
        raise ValueError("预算不能为负")
    db.execute("INSERT INTO budgets(month,limit_minor) VALUES(?,?)", (validate_month(month), limit_minor))


def review(db: sqlite3.Connection, month: str) -> dict:
    entries = month_entries(db, month)
    budget = db.execute("SELECT limit_minor FROM budgets WHERE month=? ORDER BY id DESC LIMIT 1",
                        (month,)).fetchone()
    included = [r for r in entries if r["duplicate_of"] is None and not r["voided"]]
    result = monthly(included, month, budget[0] if budget else None)
    from .maintenance import daily
    end = month + "-" + str(calendar.monthrange(int(month[:4]), int(month[5:]))[1])
    days = daily(db, month + "-01", end)
    result.update(covered_days=days["days"], calendar_days=days["calendar_days"])
    result.update(excluded_count=sum(r["duplicate_of"] is not None for r in entries),
                  voided_count=sum(r["voided"] for r in entries), pending_pairs=len(possible_pairs(db, month)),
                  issue_count=db.execute("""SELECT count(*) FROM issues i JOIN entries e ON i.entry_id=e.id
                        WHERE resolution IS NULL AND date LIKE ?""", (month + "-%",)).fetchone()[0])
    return result


def set_balance(db: sqlite3.Connection, account: str, day: str, amount_minor: int) -> None:
    db.execute("INSERT INTO balances(account,date,amount_minor) VALUES(?,?,?)",
               (_required(account, "账户"), validate_day(day), amount_minor))


def position(db: sqlite3.Connection, day: str) -> list[dict]:
    """每个账户只取指定日期之前（含当日）最新的一次快照。"""
    return [dict(r) for r in db.execute("""
        SELECT b.account, b.date, b.amount_minor FROM balances b WHERE id = (
        SELECT id FROM balances x WHERE x.account=b.account AND x.date<=?
        ORDER BY date DESC,id DESC LIMIT 1) ORDER BY account""", (validate_day(day),))]


def validate(db: sqlite3.Connection) -> dict:
    from . import maintenance, planning, sharing
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("数据库完整性检查失败")
    entries = {r["id"]: dict(r) for r in db.execute("SELECT * FROM current_entries")}
    if len(entries) != db.execute("SELECT count(*) FROM entries").fetchone()[0]:
        raise ValueError("存在缺少有效版本的记录")
    for row in entries.values():
        validate_day(row["date"])
        _check_state(row["amount_minor"], row["kind"], row["share_minor"], row["refund_minor"])
        if row["duplicate_of"] is not None:
            kept = entries[row["duplicate_of"]]
            if (kept["duplicate_of"] or kept["voided"] or kept["date"] != row["date"] or
                    kept["amount_minor"] != row["amount_minor"]):
                raise ValueError("发现不一致的去重关系")
    if db.execute("SELECT 1 FROM distinct_roots WHERE aroot=broot").fetchone():
        raise ValueError("独立交易判断与去重关系冲突")
    for link in db.execute("SELECT * FROM refund_links WHERE revoked IS NULL"):
        paid, back = entries[link["purchase"]], entries[link["credit"]]
        if (paid["voided"] or back["voided"] or paid["duplicate_of"] or back["duplicate_of"]
                or paid["kind"] != "expense" or back["kind"] != "refund" or paid["refund_minor"]
                or link["amount_minor"] != back["amount_minor"] or -paid["amount_minor"] < back["amount_minor"]):
            raise ValueError("退款关联与当前交易冲突")
    planning.validate(db)
    sharing.validate(db)
    maintenance.validate(db)
    return {"entries": len(entries), "batches": db.execute("SELECT count(*) FROM batches").fetchone()[0],
            "pending_pairs": len(possible_pairs(db))}


def context(db: sqlite3.Connection, month: str) -> dict:
    """为模型提供必要的月度事实，不在默认结果中展开逐笔商户、单号和原件信息。"""
    from . import maintenance

    start = validate_month(month) + "-01"
    end = month + "-" + str(calendar.monthrange(int(month[:4]), int(month[5:]))[1])
    coverage = maintenance.daily(db, start, end)
    coverage.pop("transaction_ids")
    facts = db.execute("""SELECT name,value,as_of,reason FROM facts f WHERE id=(
                   SELECT id FROM facts WHERE name=f.name AND as_of<=? ORDER BY as_of DESC,id DESC LIMIT 1)
                   ORDER BY name""", (end,))
    claims = db.execute("""SELECT side, sum(remaining_minor) AS outstanding_minor FROM share_balances
                           WHERE remaining_minor>0 GROUP BY side""")
    sources = db.execute("""SELECT source,count(*) AS records,min(date) AS first_observed,max(date) AS last_observed
                         FROM entries WHERE date BETWEEN ? AND ? GROUP BY source""", (start, end))
    return {"month_report": review(db, month), "balance_snapshots": position(db, end),
            "user_facts": [dict(r) for r in facts], "observed_sources": [dict(r) for r in sources],
            "verified_days": coverage, "open_claims_now": [dict(r) for r in claims],
            "open_gaps_now": db.execute("SELECT count(*) FROM current_gaps WHERE resolved=0").fetchone()[0]}
