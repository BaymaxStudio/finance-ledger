"""区分账单已观察到的日期与明确核实过的完整区间。"""

from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date

from .amounts import fmt
from .core import possible_pairs, validate_day

WRITE_COMMANDS = {"sources", "coverage", "gap", "scope", "resolve", "reopen-gap"}
COMMANDS = WRITE_COMMANDS | {"todo", "daily", "reconcile"}
SOURCES = ("wechat", "alipay", "bocom", "cmb", "octopus", "manual", "csv", "extracted")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("sources", help="查看来源，或用重复的 --source 声明日均需要核实的全部来源")
    p.add_argument("--source", dest="sources", action="append", choices=SOURCES)
    p.add_argument("--reason")
    p = sub.add_parser("coverage", help="查看或登记来源覆盖范围。--complete 明确声明完整")
    p.add_argument("--source", choices=SOURCES)
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--complete", action="store_true")
    p.add_argument("--gap", action="append", default=[], help="例外缺日，可重复")
    p.add_argument("--reason")
    p = sub.add_parser("gap", help="查看或登记待补账的缺口")
    p.add_argument("--key")
    p.add_argument("--message")
    p.add_argument("--severity", choices=("info", "warning", "error"))
    p.add_argument("--source", choices=SOURCES)
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--reason")
    p.add_argument("--all", action="store_true", help="包括已解决的缺口")
    for name, title in (("scope", "给缺口指定来源及起止日期"), ("resolve", "登记缺口已解决"),
                        ("reopen-gap", "重新打开已解决的缺口")):
        p = sub.add_parser(name, help=title)
        p.add_argument("--key", required=True)
        p.add_argument("--reason", required=True)
        if name == "scope":
            p.add_argument("--source", choices=SOURCES, required=True)
            p.add_argument("--start", required=True)
            p.add_argument("--end", required=True)
    p = sub.add_parser("todo", help="列出未确认的来源、待补缺口和导入问题")
    p.add_argument("--start")
    p.add_argument("--end")
    p = sub.add_parser("daily", help="只用完整日期计算本人日均生活费")
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--exclude-category", action="append", default=[], help="排除指定分类，可重复")
    p = sub.add_parser("reconcile", help="根据两天的日终快照核对账户余额")
    p.add_argument("--account")
    p.add_argument("--start")
    p.add_argument("--end")


def writes(a: argparse.Namespace) -> bool:
    if a.action == "sources":
        return a.sources is not None
    if a.action == "coverage":
        return bool(a.complete or a.gap or a.start is not None or a.end is not None)
    if a.action == "gap":
        return a.message is not None
    return a.action in WRITE_COMMANDS


def _required(value: str | None) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("缺口标识、说明与变更理由不能为空，写入时请提供 --reason")
    return value.strip()


def _period(start: str | None, end: str | None) -> None:
    if not start or not end or validate_day(start) > validate_day(end):
        raise ValueError("请同时指定 --start 和 --end，结束日不能早于开始日")


def _sources(db: sqlite3.Connection) -> dict:
    observed = [dict(r) for r in db.execute("""SELECT source,min(date) AS first,max(date) AS last
                 FROM entries GROUP BY source ORDER BY source""")]
    current = db.execute("SELECT * FROM source_versions ORDER BY id DESC LIMIT 1").fetchone()
    declared = {r["source"] for r in db.execute("SELECT DISTINCT source FROM coverage_intervals")}
    inferred = sorted(declared | {r["source"] for r in observed if r["source"] != "manual"})
    return {"sources": json.loads(current["sources"]) if current else inferred,
            "configured": bool(current), "observed": observed, "reason": current["reason"] if current else None}


def _gaps(db: sqlite3.Connection, all_rows: bool = False) -> list[dict]:
    return [dict(r) for r in db.execute("""SELECT * FROM current_gaps
        WHERE resolved=0 OR ? ORDER BY start,gap_key""", (all_rows,))]


def _add_gap(db: sqlite3.Connection, key: str, message: str, severity: str, reason: str,
             source: str | None, start: str | None, end: str | None) -> None:
    key = _required(key)
    if start is not None or end is not None:
        _period(start, end)
        if not source:
            raise ValueError("带日期的缺口还需指定 --source")
    if db.execute("SELECT 1 FROM gap_versions WHERE gap_key=?", (key,)).fetchone():
        raise ValueError("缺口标识已使用，请另选标识或用 reopen-gap 重新打开")
    db.execute("""INSERT INTO gap_versions(gap_key,message,severity,source,start,end,resolved,reason)
                  VALUES(?,?,?,?,?,?,0,?)""", (key, _required(message), severity, source, start, end, _required(reason)))


def _change_gap(db: sqlite3.Connection, a: argparse.Namespace) -> None:
    row = db.execute("SELECT * FROM current_gaps WHERE gap_key=?", (_required(a.key),)).fetchone()
    if not row:
        raise ValueError("找不到该缺口")
    values = dict(row)
    if a.action == "scope":
        _period(a.start, a.end)
        if row["resolved"]:
            raise ValueError("缺口已解决，修改范围前请先重新打开")
        values.update(source=a.source, start=a.start, end=a.end)
    elif bool(row["resolved"]) == (a.action == "resolve"):
        raise ValueError("缺口已处于该状态")
    else:
        values["resolved"] = int(a.action == "resolve")
    values["reason"] = _required(a.reason)
    db.execute("""INSERT INTO gap_versions(gap_key,message,severity,source,start,end,resolved,reason)
        VALUES(:gap_key,:message,:severity,:source,:start,:end,:resolved,:reason)""", values)


def _coverage(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    if writes(a):
        if not a.source:
            raise ValueError("登记覆盖区间须提供 --source")
        _period(a.start, a.end)
        for day in a.gap:
            if not a.start <= validate_day(day) <= a.end:
                raise ValueError("缺日须在声明的覆盖区间内")
        reason = _required(a.reason)
        interval = db.execute("""INSERT INTO coverage_intervals(source,start,end,complete,reason)
                      VALUES(?,?,?,?,?)""", (a.source, a.start, a.end, int(a.complete), reason)).lastrowid
        for day in sorted(set(a.gap)):
            _add_gap(db, f"{a.source}-{interval}-{day}", "账单缺日", "warning", reason, a.source, day, day)
    intervals = [dict(r) for r in db.execute("""SELECT * FROM coverage_intervals
        WHERE ? IS NULL OR source=? ORDER BY source,start,id""", (a.source, a.source))]
    return {"intervals": intervals, "gaps": [g for g in _gaps(db) if not a.source or g["source"] in (None, a.source)]}


def _ordinal(day: str) -> int:
    return date.fromisoformat(day).toordinal()


def _ranges(db: sqlite3.Connection, sources: list[str], start: str, end: str) -> list[tuple[int, int]]:
    """按区间边界求交，避免跨度较大时逐日展开。右端点不计入。"""
    if not sources:
        return []
    first, last = _ordinal(start), _ordinal(end) + 1
    covered = {s: [] for s in sources}
    blocked = []
    boundaries = {first, last}
    for row in db.execute("SELECT source,start,end FROM coverage_intervals WHERE complete=1"):
        if row["source"] in covered:
            span = _ordinal(row["start"]), _ordinal(row["end"]) + 1
            covered[row["source"]].append(span)
            boundaries.update(span)
    for gap in _gaps(db):
        if gap["source"] is not None and gap["source"] not in covered:
            continue
        if not gap["start"]:
            return []
        span = _ordinal(gap["start"]), _ordinal(gap["end"]) + 1
        blocked.append(span)
        boundaries.update(span)
    points = sorted(d for d in boundaries if first <= d <= last)
    result = []
    for a, b in zip(points, points[1:]):
        if any(x <= a < y for x, y in blocked):
            continue
        if all(any(x <= a < y for x, y in spans) for spans in covered.values()):
            if result and result[-1][1] == a:
                result[-1] = (result[-1][0], b)
            else:
                result.append((a, b))
    return result


def daily(db: sqlite3.Connection, start: str, end: str, excluded: list[str] | None = None) -> dict:
    _period(start, end)
    excluded_names = set(excluded or [])
    sources = _sources(db)["sources"]
    spans = _ranges(db, sources, start, end)
    days = sum(b - a for a, b in spans)
    calendar = _ordinal(end) - _ordinal(start) + 1
    amount = 0
    ids = []
    # 退款使用原单的生活费用途，保持跨期的退款也能跟随原单分类。
    rows = db.execute("""SELECT e.id,e.date,e.kind,e.share_minor,coalesce(p.category,e.category) AS category,
         (SELECT n.treatment FROM spending_notes n WHERE n.entry_id=coalesce(p.id,e.id)
          AND n.treatment IS NOT NULL ORDER BY n.id DESC LIMIT 1) AS treatment
         FROM current_entries e
         LEFT JOIN refund_links l ON e.id=l.credit AND l.revoked IS NULL
         LEFT JOIN current_entries p ON p.id=l.purchase
         WHERE e.date BETWEEN ? AND ? AND e.voided=0 AND e.duplicate_of IS NULL
         AND e.kind IN ('expense','refund') ORDER BY e.date,e.id""", (start, end))
    for row in rows:
        if row["treatment"] not in (None, "recurring") or row["category"] in excluded_names:
            continue
        day = _ordinal(row["date"])
        if any(a <= day < b for a, b in spans):
            amount += row["share_minor"] * (-1 if row["kind"] == "refund" else 1)
            ids.append(row["id"])
    # 半分时向远离零的方向舍入。无完整日时不显示虚假的零日均。
    avg = (1 if amount >= 0 else -1) * ((abs(amount) + days // 2) // days) if days else None
    return {"sources": sources, "start": start, "end": end, "calendar_days": calendar, "days": days,
            "complete": days == calendar, "excluded_days": calendar - days, "daily_minor": avg,
            "total_minor": amount if days else None, "transaction_ids": ids, "excluded_categories": sorted(excluded_names),
            "intervals": [[date.fromordinal(a).isoformat(), date.fromordinal(b-1).isoformat()] for a, b in spans]}


def _reconcile(db: sqlite3.Connection, account: str, start: str | None, end: str | None,
               unresolved: set[int]) -> dict:
    rows = db.execute("""SELECT date,amount_minor FROM balances WHERE account=?
        AND (? IS NULL OR date IN (?,?))
        AND id IN (SELECT max(id) FROM balances WHERE account=? GROUP BY date)
        ORDER BY date DESC LIMIT 2""", (account, start, start, end, account)).fetchall()
    if len(rows) < 2:
        return {"account": account, "status": "missing_snapshots", "verified": False}
    closing, opening = rows
    start, end = opening["date"], closing["date"]
    movements = db.execute("""SELECT * FROM current_entries WHERE date>? AND date<=?
                   AND duplicate_of IS NULL AND voided=0 ORDER BY date,id""", (start, end))
    ids, unknown, sources = [], [], set()
    flow = 0
    for row in movements:
        funding = row["funding"]
        if not funding and row["source"] in ("wechat", "alipay"):
            unknown.append(row["id"])
            continue
        if (funding or row["account"]) != account:
            continue
        ids.append(row["id"])
        sources.add(row["source"])
        flow += row["amount_minor"] + row["refund_minor"]
    first = date.fromordinal(_ordinal(start) + 1).isoformat()
    incomplete = [s for s in sorted(sources)
                  if _ranges(db, [s], first, end) != [(_ordinal(first), _ordinal(end) + 1)]]
    expected = opening["amount_minor"] + flow
    delta = closing["amount_minor"] - expected
    pending = sorted(unresolved.intersection(ids))
    verified = bool(sources) and not (incomplete or unknown or delta or pending)
    status = "difference" if delta else ("matched" if verified else "matched_with_gaps")
    return {"account": account, "opening": dict(opening), "closing": dict(closing),
            "net_minor": flow, "expected_minor": expected, "actual_minor": closing["amount_minor"],
            "difference_minor": delta, "transaction_ids": ids, "unknown_funding_ids": unknown,
            "incomplete_sources": incomplete, "pending_ids": pending, "verified": verified, "status": status}


def run(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    if getattr(a, "reason", None) is not None and not writes(a):
        raise ValueError("请提供要登记的内容，查询时无需 --reason")
    if a.action == "sources":
        if a.sources:
            if len(a.sources) != len(set(a.sources)):
                raise ValueError("来源不能重复")
            db.execute("INSERT INTO source_versions(sources,reason) VALUES(?,?)",
                       (json.dumps(a.sources), _required(a.reason)))
        return _sources(db)
    if a.action == "coverage":
        return _coverage(db, a)
    if a.action == "gap":
        if a.message is not None:
            _add_gap(db, a.key, a.message, a.severity or "warning", a.reason, a.source, a.start, a.end)
        elif any(v is not None for v in (a.severity, a.start, a.end)):
            raise ValueError("新建缺口须提供 --key、--message 和 --reason")
        return {"gaps": [g for g in _gaps(db, a.all) if (not a.key or g["gap_key"] == a.key)
                         and (not a.source or g["source"] == a.source)]}
    if a.action in {"scope", "resolve", "reopen-gap"}:
        _change_gap(db, a)
        return {"gaps": [g for g in _gaps(db, True) if g["gap_key"] == a.key.strip()]}
    if a.action == "daily":
        return daily(db, a.start, a.end, a.exclude_category)
    if a.action == "reconcile":
        if a.start is not None or a.end is not None:
            _period(a.start, a.end)
            if a.start == a.end:
                raise ValueError("对账需要两个不同日期的日终快照")
        accounts = [_required(a.account)] if a.account is not None else [
            r[0] for r in db.execute("SELECT DISTINCT account FROM balances ORDER BY account")]
        unresolved = {r[0] for r in db.execute(
            "SELECT entry_id FROM issues WHERE resolution IS NULL AND entry_id IS NOT NULL")}
        for pair in possible_pairs(db):
            unresolved.update((pair["left_id"], pair["right_id"]))
        return {"accounts": [_reconcile(db, name, a.start, a.end, unresolved) for name in accounts]}
    if a.action == "todo":
        sources = _sources(db)["sources"]
        declared = {r[0] for r in db.execute("SELECT DISTINCT source FROM coverage_intervals WHERE complete=1")}
        count = db.execute("SELECT count(*) FROM issues WHERE resolution IS NULL").fetchone()[0]
        missing = {}
        if a.start is not None or a.end is not None:
            _period(a.start, a.end)
            for source in sources:
                left = _ordinal(a.start)
                spans = _ranges(db, [source], a.start, a.end)
                ranges = []
                for start, end in spans + [(_ordinal(a.end)+1, 0)]:
                    if left < start:
                        ranges.append([date.fromordinal(left).isoformat(), date.fromordinal(start-1).isoformat()])
                    left = end
                if ranges:
                    missing[source] = ranges
        return {"sources": sources, "undeclared": sorted(set(sources) - declared), "gaps": _gaps(db),
                "open_issues": count, "pending_pairs": len(possible_pairs(db)), "unconfirmed": missing}
    raise ValueError("未知的账单核查命令")


def validate(db: sqlite3.Connection) -> None:
    for item in db.execute("SELECT sources FROM source_versions"):
        sources = json.loads(item[0])
        if (not isinstance(sources, list) or not sources or any(s not in SOURCES for s in sources)
                or len(set(sources)) != len(sources)):
            raise ValueError("账单来源配置无效")
    for row in db.execute("""SELECT source,start,end FROM coverage_intervals
                UNION ALL SELECT source,start,end FROM gap_versions"""):
        if row["source"] is not None and row["source"] not in SOURCES:
            raise ValueError("未知的账单来源")
        if row["start"] is not None:
            _period(row["start"], row["end"])


def display(action: str, r: dict) -> None:
    if action == "sources":
        print("指定来源" if r["configured"] else "根据导入记录和覆盖声明列出来源", "、".join(r["sources"]) or "暂无")
        for row in r["observed"]:
            print(row["source"], row["first"], "至", row["last"], "仅为已有交易范围")
    elif action == "daily":
        print(f"共同完整 {r['days']} 天，另有 {r['excluded_days']} 天未参加计算。")
        if r["days"]:
            print("本人生活费净额", fmt(r["total_minor"]), "日均", fmt(r["daily_minor"]), r["currency"])
        else:
            print("无法估算日均，请检查 sources、coverage 和 gap。")
    elif action == "reconcile":
        if not r["accounts"]:
            print("尚无余额快照。")
        for row in r["accounts"]:
            if row["status"] == "missing_snapshots":
                print(row["account"], "需要两个不同日期的日终快照。")
                continue
            label = {"matched": "金额一致", "difference": "有差额", "matched_with_gaps": "金额一致，资料仍需核实"}
            print(row["account"], row["opening"]["date"], "至", row["closing"]["date"], label[row["status"]])
            print("推算", fmt(row["expected_minor"]), "实际", fmt(row["actual_minor"]),
                  "差额", fmt(row["difference_minor"]), r["currency"])
            if row["incomplete_sources"]:
                print("待核实覆盖", "、".join(row["incomplete_sources"]))
            if row["unknown_funding_ids"]:
                print("未确定资金账户的记录", *row["unknown_funding_ids"])
            if row["pending_ids"]:
                print("仍有疑似重复或未解决导入问题的记录", *row["pending_ids"])
    elif action == "coverage":
        if not r["intervals"]:
            print("暂无覆盖声明。")
        for row in r["intervals"]:
            print(row["source"], row["start"], "至", row["end"],
                  "已声明完整，另查缺口" if row["complete"] else "未确认完整", row["reason"])
    elif action == "todo":
        if not r["sources"]:
            print("尚无核查来源。")
        if r["undeclared"]:
            print("从未确认完整的来源", "、".join(r["undeclared"]))
        for source, spans in r["unconfirmed"].items():
            for start, end in spans:
                print(source, start, "至", end, "尚未确认完整")
        print(f"未解决的导入问题 {r['open_issues']} 项，待核对 {r['pending_pairs']} 对，未补缺口 {len(r['gaps'])} 项。")
    if "gaps" in r:
        if not r["gaps"] and action == "gap":
            print("没有符合条件的缺口。")
        for gap in r["gaps"]:
            print(gap["gap_key"], "已解决" if gap["resolved"] else "待补", gap["source"] or "来源未定",
                  gap["start"] or "日期未定", gap["end"] or "", gap["message"], gap["reason"])
