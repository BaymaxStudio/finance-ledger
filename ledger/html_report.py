"""把单月汇总做成无脚本、无外部资源的静态报表。"""

from html import escape


def _money(minor: int) -> str:
    """始终从整数拆出小数位，避免大额账目在展示时损失精度。"""
    if type(minor) is not int:
        raise ValueError("金额须按整数最小货币单位传入")
    whole, cents = divmod(abs(minor), 100)
    return f"{'-' if minor < 0 else ''}{whole:,}.{cents:02d}"


def _line(label: str, minor: int) -> str:
    return f"<div><dt>{label}</dt><dd>{_money(minor)}</dd></div>"


def _budget(summary: dict) -> str:
    budget = summary["budget_minor"]
    if budget is None:
        return '<p class="muted">本月未设置预算，暂不计算剩余额度。</p>'
    remaining = summary["remaining_minor"]
    label = "超出预算" if remaining < 0 else "预算剩余"
    return (
        f'<dl class="budget">{_line("本月预算", budget)}'
        f'{_line(label, abs(remaining))}</dl>'
    )


def _categories(categories: dict[str, int]) -> str:
    if not categories:
        return '<p class="muted">本月没有已计入的支出或退款。</p>'

    # 正负金额共用一把尺子。只有正数或只有负数时，零线在相应的边缘。
    low = min(0, min(categories.values()))
    high = max(0, max(categories.values()))
    span = max(high - low, 1)
    zero = (-low * 10_000) // span
    rows = []
    for name, amount in sorted(categories.items(), key=lambda pair: (-pair[1], pair[0])):
        end = ((amount - low) * 10_000) // span
        start = min(end, zero)
        width = abs(end - zero)
        style = f"left:{start / 100}%;width:{width / 100}%"
        kind = ' class="refund"' if amount < 0 else ""
        rows.append(
            f'<tr{kind}><th scope="row"><bdi>{escape(name)}</bdi></th>'
            f'<td aria-hidden="true"><div class="track"><i style="{style}"></i></div></td>'
            f'<td>{_money(amount)}</td></tr>'
        )
    note = (
        "负数表示该类别的本人退款份额超过了本月支出份额。"
        if low < 0 else "每类金额均已扣除本月收到的本人退款份额。"
    )
    return (
        f'<p class="muted">{note}</p>'
        f'<table aria-label="各类别本人净支出" style="--zero:{zero / 100}%">'
        '<colgroup><col class="name"><col class="chart"><col class="amount"></colgroup>'
        '<thead><tr><th scope="col">类别</th><th aria-hidden="true"></th>'
        '<th scope="col">本人净额</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
    )


def render_report(summary: dict, currency: str, *, demo: bool = False) -> str:
    """读取 monthly 的汇总及本月核对计数，返回可保存为 UTF-8 的 HTML。"""
    month = escape(summary["month"])
    count = summary["transaction_count"]
    pending = summary["pending_pairs"]
    excluded = summary["excluded_count"]
    transfers = summary["transfer_count"]
    voided = summary.get("voided_count", 0)
    if any(type(n) is not int or n < 0 for n in (count, pending, excluded, transfers, voided)):
        raise ValueError("笔数和待核对对数须为非负整数")
    void_note = f"另有 {voided} 笔已作废。" if voided else ""
    coverage = ""
    if "covered_days" in summary:
        days, total = summary["covered_days"], summary["calendar_days"]
        if type(days) is not int or type(total) is not int or not 0 <= days <= total <= 31:
            raise ValueError("完整日天数无效")
        coverage = f"已核实完整日期 {days}/{total} 天。"
    label = "虚构示例" if demo else "个人账本"
    share = summary["personal_expense_minor"]
    flow = summary["net_flow_minor"]
    warning = ""
    issues = summary.get("issue_count", 0)
    if type(issues) is not int or issues < 0:
        raise ValueError("待查问题数应为非负整数")
    if issues:
        warning += f"<aside>本月有 {issues} 条导入提示尚未核实，请运行 issues 查看。</aside>"
    if pending:
        warning += (
            f'<aside><strong>{pending} 对交易待核对</strong>'
            '每对中的两笔都暂时计入，核对后请重新生成月报。</aside>'
        )
    if count == 0:
        warning += '<aside>本月没有可统计的记录。报表中的零金额不能证明本月没有收支。</aside>'
    personal_note = (
        "本月分给本人的退款超过了本人支出。"
        if share < 0 else "按本人承担的份额计算，扣除对应退款。"
    )
    details = "".join([
        _line("收入", summary["income_minor"]),
        _line("支出总额", summary["gross_expense_minor"]),
        _line("收到退款", summary["refund_minor"]),
        _line("支出净额", summary["net_expense_minor"]),
        _line("往来净回款", summary["reimbursement_minor"]) if summary.get("reimbursement_minor") else "",
    ])
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{month} 收支月报</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
<header><span>{label}</span><span>金额单位　{escape(currency)}</span></header>
<h1>{month} <span>收支月报</span></h1>
<p class="scope">仅汇总已录入的记录。{coverage}共计入 {count} 笔，其中转账 {transfers} 笔。已排除 {excluded} 笔重复记录。{void_note}</p>
{warning}
<div class="overview">
<section>
<h2>本人净支出</h2>
<p class="value">{_money(share)}</p>
<p class="muted">{personal_note}</p>
{_budget(summary)}
</section>
<section>
<h2>净现金流</h2>
<p class="value">{_money(flow)}</p>
<p class="muted">按实际收付全额计算，转账除外。</p>
<dl>{details}</dl>
</section>
</div>
<section class="breakdown">
<h2>本人支出分类</h2>
{_categories(summary["categories"])}
</section>
<footer>预算只计本人份额，现金流包含垫付。账单可能不完整，净现金流不代表账户余额。</footer>
</main>
</body>
</html>
"""


_STYLE = """
* { box-sizing:border-box }
body {
  --ink:#192e33; --muted:#516268; --teal:#00665c; --line:#cfd9d6; --amber:#8b421a;
  margin:0; color:var(--ink); background:#edf1ef;
  font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
  font-variant-numeric:tabular-nums; overflow-wrap:anywhere;
}
main { max-width:900px; margin:30px auto; padding:28px min(6%,54px) 32px;
  background:white; border-top:5px solid var(--teal) }
header,dl div { display:flex; justify-content:space-between; gap:16px }
header { color:var(--teal); font-size:14px; letter-spacing:.05em; font-weight:600 }
h1,h2,p,dl,dd { margin:0 }
h1 { font:600 clamp(34px,5vw,48px)/1.2 Georgia,serif; margin:20px 0 10px }
h1 span { font:600 .62em "Songti SC","SimSun",serif; letter-spacing:.06em; white-space:nowrap }
h2 { font-size:18px; letter-spacing:.035em }
.scope,.muted,footer { color:var(--muted); font-size:14px }
aside { margin:16px 0; padding:10px 14px; border-left:3px solid #bc6b31;
  font-size:14px; color:#753b14; background:#fff6e8 }
aside strong { display:inline-block; margin-right:12px }
.overview { display:grid; grid-template-columns:1fr 1fr; margin:24px 0; padding:24px 0;
  border-block:1px solid var(--ink) }
.overview section { min-width:0; padding-right:8% }
.overview section + section { padding:0 0 0 8%; border-left:1px solid var(--line) }
.value { font:500 clamp(28px,4vw,40px)/1.25 ui-monospace,Menlo,Consolas,monospace;
  margin:6px 0; letter-spacing:-.045em }
.overview section:first-child .value { color:var(--teal) }
dl { margin-top:16px; font-size:15px }
dl div { padding:4px 0; border-top:1px solid var(--line) }
dt { flex-shrink:0; color:var(--muted) }
dd,td:last-child { font-family:ui-monospace,Menlo,Consolas,monospace; text-align:right }
dl div:last-child,td:last-child { font-weight:600 }
.breakdown p { margin-top:4px }
table { width:100%; table-layout:fixed; border-collapse:collapse; margin-top:14px; font-size:15px }
.name { width:28% } .amount { width:27% }
tr { border-bottom:1px solid var(--line) }
th,td { padding:9px 0; text-align:left; font-weight:normal }
th:first-child { padding-right:1em }
thead { color:var(--muted); font-size:13px }
thead th:last-child { text-align:right }
.track { position:relative; height:9px; margin-right:12px; background:#eef3f1 }
.track::before { content:""; position:absolute; height:17px; top:-4px;
  left:var(--zero); border-left:1px solid #83928d }
i { position:absolute; height:100%; background:var(--teal) }
.refund td:last-child { color:var(--amber) }
.refund i { background:#bc6b31 }
footer { margin-top:24px; font-size:13px; line-height:1.7 }
@media screen and (max-width:700px) {
  main { margin:0; padding:22px 5% }
  .overview { display:block; padding:18px 0; margin:18px 0 }
  .overview section { padding:0 }
  .overview section + section { padding:18px 0 0; margin-top:18px; border-left:0; border-top:1px solid var(--ink) }
  .name { width:36% } .amount { width:38% }
  table,dl { font-size:14px }
  .track { margin:0 4px }
  .value { font-size:32px }
}
@media screen and (max-width:520px) {
  table,thead,tbody { display:block }
  tr { display:grid; grid-template-columns:57% 43%; padding:9px 0; row-gap:6px }
  th,td { padding:0 }
  th[aria-hidden] { display:none }
  td[aria-hidden] { grid-area:2 / 1 / 3 / 3 }
  .track { margin:0; height:6px }
  .track::before { height:10px; top:-2px }
}
@page { size:A4; margin:16mm }
@media print {
  body,main { background:white; margin:0; padding:0 }
  main { padding-top:12px }
  .overview { margin:16px 0; padding:16px 0 }
  .value { font-size:22pt }
  tr,.overview,aside,footer { break-inside:avoid }
  th,td { padding:5px 0 }
  .breakdown h2,.breakdown p,thead { break-after:avoid }
  .track { print-color-adjust:exact; -webkit-print-color-adjust:exact }
}
"""
