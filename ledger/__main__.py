"""运行 python3 -m ledger --help 查看可用命令。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

from . import core, maintenance, matching, planning, sharing, statements, storage
from .amounts import fmt, money
from .demo import run_demo
from .html_report import render_report
from .reports import plan

KINDS = ("expense", "income", "refund", "transfer")
MODULES = (planning, sharing, maintenance)
WRITE_COMMANDS = {"import", "add", "adjust", "duplicate", "distinct", "reopen", "void", "fact",
                  "restore", "budget", "balance", "resolve-issue", "refund-link", "undo-refund"}
WRITE_COMMANDS |= planning.WRITE_COMMANDS | sharing.WRITE_COMMANDS


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(prog="python3 -m ledger", description="本地个人账本 · 单币种，每笔可追溯")
    main.add_argument("--db", type=Path, default=storage.DEFAULT_PATH, help="账本位置，默认 private/ledger.sqlite3")
    main.add_argument("--json", action="store_true", help="返回结构化数据，金额单位为分")
    sub = main.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init", help="新建空账本，不覆盖原文件")
    sub.add_parser("fingerprint", help="读取原件的 SHA-256 校验值").add_argument("file", type=Path)
    init.add_argument("--currency", required=True, help="三位币种代码")
    for key, title in (("demo", "用虚构账单试算，不接触已有账本"), ("review", "查看月报")):
        cmd = sub.add_parser(key, help=title)
        if key == "review":
            cmd.add_argument("month")
        cmd.add_argument("--html", type=Path, help="另存为离线月报，不覆盖已有文件")
    imp = sub.add_parser("import", help="整批导入原始账单、文件夹或通用 CSV")
    imp.add_argument("files", type=Path, nargs="+")
    imp.add_argument("--source", choices=statements.SOURCES, default="auto")
    imp.add_argument("--account", help="来源账户别名")
    imp.add_argument("--accounts", type=Path, help="支付方式到实际资金账户别名的 JSON 字典")
    imp.add_argument("--rate", help="每单位外币对应的账本币种金额")
    imp.add_argument("--as-of", help="导出版本日期 YYYY-MM-DD")
    imp.add_argument("--extracted", type=Path, help="其他格式的结构化提取文件，与原件一同校验")
    imp.add_argument("--no-match", action="store_true", help="关闭跨渠道及退款自动关联")
    imp.add_argument("--mapping", type=Path, help="列映射 JSON")
    imp.add_argument("--rules", type=Path, help="补充分类 JSON")
    imp.add_argument("--dry-run", action="store_true", help="试算后回滚，不保留导入结果")
    add = sub.add_parser("add", help="手工补录一笔")
    add.add_argument("date")
    add.add_argument("account")
    add.add_argument("amount", type=money)
    add.add_argument("description")
    add.add_argument("--category", default="未分类")
    add.add_argument("--kind", choices=KINDS)
    add.add_argument("--time", help="付款时间 HH:MM:SS")
    add.add_argument("--merchant", help="交易对方")
    sub.add_parser("list", help="查看当月明细，包含已排除记录").add_argument("month")
    sub.add_parser("show", help="查看原始数据、来源行号及修订历史").add_argument("id", type=int)
    sub.add_parser("pairs", help="列出待核对的同日同额记录").add_argument("month", nargs="?")
    for key, title in (("adjust", "更正分类、性质或本人承担金额"), ("duplicate", "排除重复交易"),
                       ("reopen", "撤销两笔独立的判断，保留理由"), ("void", "作废误录的交易"),
                       ("restore", "恢复被排除的一笔"), ("distinct", "两笔都是真实交易，停止提示")):
        cmd = sub.add_parser(key, help=title)
        cmd.add_argument("id", type=int)
        cmd.add_argument("--reason", required=True)
        if key == "adjust":
            cmd.add_argument("--refunded", type=money, help="原支出内已退金额")
            cmd.add_argument("--category")
            cmd.add_argument("--kind", choices=KINDS)
            cmd.add_argument("--share", type=money, help="本人承担的绝对金额")
        elif key == "duplicate":
            cmd.add_argument("--keep", required=True, type=int)
        elif key in {"distinct", "reopen"}:
            cmd.add_argument("other", type=int)
    budget = sub.add_parser("budget", help="设置当月本人净支出预算")
    budget.add_argument("month")
    budget.add_argument("amount", type=money)
    balance = sub.add_parser("balance", help="记录账户余额快照，负数可表示负债")
    balance.add_argument("date")
    balance.add_argument("account")
    balance.add_argument("amount", type=money)
    sub.add_parser("position", help="列出指定日期之前含当日的最新余额快照").add_argument("date")
    estimate = sub.add_parser("plan", help="试算一次性支出对月均可用金额的影响")
    for field in ("available", "committed", "reserve"):
        estimate.add_argument("--" + field, required=True, type=money)
    estimate.add_argument("--months", type=int, required=True)
    estimate.add_argument("--purchase", type=money, default=0)
    sub.add_parser("check", help="检查数据库完整性及去重关系")
    sub.add_parser("backup", help="创建独立 SQLite 备份，不覆盖旧文件").add_argument("file", type=Path)
    sub.add_parser("upgrade", help="把通用版 0.1 升级至新文件").add_argument("file", type=Path)
    sub.add_parser("export", help="导出全部私人数据为 JSON 快照").add_argument("file", type=Path)
    sub.add_parser("recover", help="从 JSON 快照重建到 --db 指定的新文件").add_argument("file", type=Path)
    sub.add_parser("issues", help="查看导入待核对事项").add_argument("--all", action="store_true")
    for key, title in (("resolve-issue", "记录核对结论"), ("refund-link", "关联原支出和实际退款"),
                       ("undo-refund", "按关联编号撤销退款匹配")):
        cmd = sub.add_parser(key, help=title)
        cmd.add_argument("id", type=int)
        if key == "refund-link":
            cmd.add_argument("credit", type=int, nargs="+")
        cmd.add_argument("--reason", required=True)
    sub.add_parser("context", help="读取月度核算所需的事实与待查事项").add_argument("month")
    sub.add_parser("facts", help="查看用户确认的事实和适用日期")
    fact = sub.add_parser("fact", help="保存明确的用户约定或更新事实")
    fact.add_argument("key")
    fact.add_argument("value")
    fact.add_argument("--as-of", required=True)
    fact.add_argument("--reason", required=True)
    for module in MODULES:
        module.register(sub)
    return main


def _load(path: Path | None, expected: type) -> dict | list | None:
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, expected):
        raise ValueError(f"请检查配置文件结构 {path.name}")
    return data


def _import(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    files = []
    for path in a.files:
        if path.is_dir():
            files.extend(sorted(p for p in path.iterdir() if p.is_file() and not p.is_symlink()
                                and not p.name.startswith((".", "~$")) and p.suffix.lower() in (".pdf", ".csv", ".xlsx")))
        else:
            files.append(path)
    if not files or (a.extracted is not None and len(files) != 1):
        raise ValueError("请提供账单。提取草稿须对应一份原件")
    mapping, accounts, rules = _load(a.mapping, dict), _load(a.accounts, dict), _load(a.rules, list)
    batches = []
    previous_version = db.execute("SELECT coalesce(max(id),0) FROM revisions").fetchone()[0]
    for path in files:
        try:
            result = statements.import_file(db, path, source=a.source, account=a.account, accounts=accounts,
                                            mapping=mapping, rules=rules, rate=a.rate, as_of=a.as_of,
                                            extracted=a.extracted)
        except ValueError as exc:
            raise ValueError(f"{path.name} · {exc}") from exc
        batches.append(result)
    fresh = [b["batch"] for b in batches if not b["repeated"]]
    if a.rate and len(batches) > 1:
        units = {row[0] for batch in batches for row in db.execute("""SELECT DISTINCT e.original_currency
                 FROM entries e JOIN evidence v ON e.id=v.entry_id
                 WHERE v.batch_id=? AND e.original_currency<>?""", (batch["batch"], storage.currency(db)))}
        if len(units) > 1:
            raise ValueError("不同外币不能共用一次汇率，请按币种分别导入")
    matched = matching.match_import(db, [] if a.no_match else fresh)
    changed = db.execute("""SELECT DISTINCT substr(date,1,7) AS month FROM entries
                            JOIN revisions r ON entries.id=r.entry_id WHERE r.id>? ORDER BY month""",
                         (previous_version,)).fetchall()
    summaries = [core.review(db, r["month"]) for r in changed]
    return {"monthly_after": summaries, "batches": batches, "batch": batches[0]["batch"] if len(batches) == 1 else None,
            "inserted": sum(b["inserted"] for b in batches), "linked": sum(b["linked"] for b in batches),
            "repeated": not fresh, "pending_pairs": len(core.possible_pairs(db)), "dry_run": a.dry_run,
            "issues": db.execute("SELECT count(*) FROM issues WHERE resolution IS NULL").fetchone()[0], **matched}


def _run(db: sqlite3.Connection, a: argparse.Namespace) -> dict:
    action = a.action
    for module in MODULES:
        if action in module.COMMANDS:
            return module.run(db, a)
    if action == "import":
        return _import(db, a)
    if action == "issues":
        return {"issues": [dict(r) for r in db.execute("SELECT * FROM issues WHERE resolution IS NULL OR ?", (a.all,))]}
    if action == "resolve-issue":
        if not db.execute("""UPDATE issues SET resolution=?,resolved_utc=CURRENT_TIMESTAMP
                          WHERE id=? AND resolution IS NULL""", (core._required(a.reason, "依据"), a.id)).rowcount:
            raise ValueError("没有这条待查事项")
        return {"ok": True}
    if action == "refund-link":
        return {"link_id": matching.link_refund(db, a.id, a.credit, a.reason)}
    if action == "undo-refund":
        matching.unlink_refund(db, a.id, a.reason)
        return {"ok": True}
    if action == "fact":
        db.execute("INSERT INTO facts(name,value,as_of,reason) VALUES(?,?,?,?)",
                   (core._required(a.key, "事实名称"), core._required(a.value, "取值"),
                    core.validate_day(a.as_of), core._required(a.reason, "依据")))
        return {"ok": True}
    if action == "facts":
        return {"facts": [dict(row) for row in db.execute("SELECT * FROM facts ORDER BY as_of,id")]}
    if action == "context":
        return core.context(db, a.month)
    if action == "add":
        return {"id": core.add_manual(db, a.date, a.account, a.amount, a.description, a.category, a.kind,
                                      clock=a.time, merchant=a.merchant)}
    if action == "list":
        return {"entries": core.month_entries(db, a.month)}
    if action == "show":
        return core.explain(db, a.id)
    if action == "pairs":
        return {"pairs": core.possible_pairs(db, a.month)}
    if action == "review":
        return {"summary": core.review(db, a.month)}
    if action == "adjust":
        core.adjust(db, a.id, a.reason, kind=a.kind, category=a.category, share_minor=a.share, refund_minor=a.refunded)
    elif action == "restore":
        core.restore(db, a.id, a.reason)
    elif action == "void":
        core.void(db, a.id, a.reason)
    elif action == "reopen":
        core.reopen(db, a.id, a.other, a.reason)
    elif action in {"distinct", "duplicate"}:
        separate = action == "distinct"
        core.decide_pair(db, a.id, a.other if separate else a.keep, a.reason, separate=separate)
    elif action == "budget":
        core.set_budget(db, a.month, a.amount)
    elif action == "balance":
        core.set_balance(db, a.account, a.date, a.amount)
    elif action == "position":
        rows = core.position(db, a.date)
        return {"balances": rows, "sum_minor": sum(r["amount_minor"] for r in rows) if rows else None}
    elif action == "plan":
        return plan(a.available, a.committed, a.reserve, a.months, a.purchase)
    elif action == "check":
        return core.validate(db)
    elif action == "backup":
        storage.backup(db, a.file)
    elif action == "export":
        storage.export(db, a.file)
    else:
        raise ValueError("无法识别的操作")
    return {"ok": True}


def run(a: argparse.Namespace) -> dict:
    if a.action == "recover":
        storage.recover(a.file, a.db)
        return {"ok": True, "file": str(a.db)}
    if a.action == "fingerprint":
        return {"sha256": hashlib.sha256(a.file.read_bytes()).hexdigest()}
    if a.action == "upgrade":
        storage.upgrade(a.db, a.file)
        return {"ok": True, "file": str(a.file)}
    if a.action == "init":
        storage.initialize(a.db, a.currency)
        return {"currency": a.currency.upper(), "ok": True}
    if a.action == "demo":
        result = run_demo()
    else:
        write = a.action in WRITE_COMMANDS or maintenance.writes(a)
        with storage.connect(a.db, write=write, dry_run=getattr(a, "dry_run", False)) as db:
            result = dict(_run(db, a), currency=storage.currency(db))
    if getattr(a, "html", None) is not None:
        if a.html.suffix.lower() != ".html":
            raise ValueError("请选择 .html 文件")
        report = render_report(result["summary"], result["currency"], demo=a.action == "demo")
        with storage.create_file(a.html):
            a.html.write_text(report, encoding="utf-8")
        result["html"] = str(a.html)
    return result


def _print_review(result: dict) -> None:
    s = result["summary"]
    if "before" in result:
        print("虚构演示 · 不写入你的账本")
        print("两份账单合计净支出", fmt(result["before"]["net_expense_minor"]))
        print("排除重复记录后", fmt(result["deduplicated"]["net_expense_minor"]))
        print(f"聚餐共付 {fmt(result['meal_minor'])}，本人承担 {fmt(result['share_minor'])}。")
    print(f"{s['month']} · {result['currency']} · 仅反映已录入记录")
    print(f"已核实完整日期 {s['covered_days']}/{s['calendar_days']} 天。")
    print(f"计入 {s['transaction_count']} 笔，含转账 {s['transfer_count']} 笔。另排除重复 {s['excluded_count']} 笔。")
    if s["voided_count"]:
        print(f"另有 {s['voided_count']} 笔已作废。")
    if s["pending_pairs"]:
        print(f"注意，仍有 {s['pending_pairs']} 组同日同额待核对，当前分别计入。请运行 pairs。")
    if s["issue_count"]:
        print(f"本月有 {s['issue_count']} 条导入提示尚未核实。请运行 issues。")
    if s.get("reimbursement_minor"):
        print("往来净回款", fmt(s["reimbursement_minor"]))
    print(f"收入 {fmt(s['income_minor'])}，支出 {fmt(s['gross_expense_minor'])}，退款 {fmt(s['refund_minor'])}")
    print(f"净支出 {fmt(s['net_expense_minor'])}，净现金流 {fmt(s['net_flow_minor'])}")
    print("本人净支出", fmt(s["personal_expense_minor"]))
    for name, value in s["categories"].items():
        print(f"  {name}  {fmt(value)}")
    if s["budget_minor"] is not None:
        print(f"预算 {fmt(s['budget_minor'])}，余量 {fmt(s['remaining_minor'])}")
    if "html" in result:
        print("月报已保存到", result["html"])


def display(a: argparse.Namespace, r: dict) -> None:
    if a.json or a.action in ("show", "issues", "context", "facts", "refund-link", "upgrade", "fingerprint", "recover"):
        print(json.dumps(r, ensure_ascii=False, indent=2))
    elif any(a.action in module.COMMANDS for module in MODULES):
        next(m for m in MODULES if a.action in m.COMMANDS).display(a.action, r)
    elif "summary" in r:
        _print_review(r)
    elif a.action == "import":
        print("试算已回滚" if r["dry_run"] else ("相同文件已跳过" if r["repeated"] else "导入完成"))
        print(f"新增 {r['inserted']} 笔，关联已有记录 {r['linked']} 笔，账本中共 {r['pending_pairs']} 组待核对。")
        print(f"自动排除重复 {r['matched']} 笔，关联退款 {r['refund_links']} 笔。待查事项 {r['issues']} 条。")
        for month in r["monthly_after"]:
            print(month["month"], "试算后" if r["dry_run"] else "入账后", "全月本人净支出",
                  fmt(month["personal_expense_minor"]), "净现金流", fmt(month["net_flow_minor"]), r["currency"])
    elif a.action == "list":
        for x in r["entries"]:
            status = f"重复，保留 #{x['duplicate_of']}" if x["duplicate_of"] else x["kind"]
            if x["voided"]:
                status = "作废"
            print(f"#{x['id']}  {x['date']}  {x['account']}  {fmt(x['amount_minor'])}  "
                  f"{x['category']}  {x['description']}  {status}")
        if not r["entries"]:
            print("所选月份尚无记录。")
    elif a.action == "pairs":
        for p in r["pairs"]:
            print(f"{p['date']}  {fmt(p['amount_minor'])}  "
                  f"#{p['left_id']} {p['left_account']} {p['left_text']}  /  "
                  f"#{p['right_id']} {p['right_account']} {p['right_text']}")
        if not r["pairs"]:
            print("没有待核对的同日同额记录。")
    elif a.action == "plan":
        print(r["currency"], "· 仅按输入金额试算，不计未来收入")
        print("原可用总额", fmt(r["disposable_minor"]), "月均", fmt(r["monthly_minor"]))
        print("购买后总额", fmt(r["after_purchase_minor"]), "月均", fmt(r["monthly_after_minor"]))
    elif a.action == "position":
        for entry in r["balances"]:
            print(entry["date"], entry["account"], fmt(entry["amount_minor"]))
        if r["sum_minor"] is not None:
            print("已记录账户快照合计", fmt(r["sum_minor"]), r["currency"], "· 各账户日期可能不同，未按流水推算")
        else:
            print("尚无余额快照。")
    elif a.action == "check":
        print(f"内部一致性检查通过。共 {r['entries']} 笔、{r['batches']} 批，待核对 {r['pending_pairs']} 组。")
    elif a.action == "add":
        print(f"已补录 #{r['id']}")
    else:
        print("已保存", r["currency"])


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        result = run(args)
        display(args, result)
    except FileExistsError as exc:
        print(f"目标已存在，不会覆盖 {exc.filename}", file=sys.stderr)
        return 2
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        print(f"操作失败 · {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
