"""月报导出只依赖汇总。特意给分类名放入不应被当成 HTML 的文本。"""

import unittest
from html.parser import HTMLParser

from ledger.html_report import render_report
from ledger.reports import monthly


class VisibleReport(HTMLParser):
    def __init__(self, page: str):
        super().__init__()
        self.tags = set()
        self.content = []
        self.in_body = False
        self.feed(page)
        self.close()
        self.text = " ".join(self.content)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.tags.add(tag)
        if tag == "body":
            self.in_body = True

    def handle_data(self, data: str) -> None:
        if self.in_body:
            self.content.append(data)


def _row(amount: int, kind: str, category: str, share: int) -> dict:
    return dict(date="2025-03-03", amount_minor=amount, kind=kind,
                category=category, share_minor=share)


def _monthly(rows: list, limit: int | None = None, pending: int = 0) -> dict:
    return {**monthly(rows, "2025-03", limit), "pending_pairs": pending, "excluded_count": 0}


class ReportTests(unittest.TestCase):
    def test_actual_cash_flow_and_share_show_two_different_results(self) -> None:
        summary = _monthly([
            _row(-13000, "expense", "午餐", 6200),
            _row(-13000, "expense", "午餐", 6200),
            _row(4000, "refund", "午餐", 2000),
            _row(-50000, "transfer", "内部转出", 50000),
            _row(600000, "income", "工资", 600000),
        ], 10000, pending=1)
        summary["excluded_count"] = 2
        text = VisibleReport(render_report(summary, "CNY")).text
        for item in ("本人净支出", "104.00", "超出预算", "4.00", "净现金流", "5,780.00",
                     "1 对交易待核对", "两笔都暂时计入", "转账 1 笔", "已排除 2 笔", "CNY"):
            self.assertIn(item, text)
        self.assertNotIn("500.00", text)
        self.assertNotIn("工资", text)

    def test_negative_category_and_zero_budget(self) -> None:
        summary = _monthly([_row(8240, "refund", "退款", 4120)], 0)
        text = VisibleReport(render_report(summary, "GBP")).text
        self.assertIn("-41.20", text)
        self.assertIn("预算剩余", text)
        self.assertNotIn("未设置预算", text)
        self.assertIn("负数表示", text)

    def test_empty_month_and_zero_share(self) -> None:
        text = VisibleReport(render_report(_monthly([]), "USD")).text
        self.assertIn("本月没有可统计的记录", text)
        self.assertIn("未设置预算", text)
        self.assertNotIn("待核对", text)
        summary = _monthly([_row(-9, "expense", "代付", 0)])
        text = VisibleReport(render_report(summary, "USD")).text
        self.assertIn("代付", text)
        self.assertIn("-0.09", text)

    def test_big_integer_amount_and_unsafe_category(self) -> None:
        label = '教育 <img src="bad"> & </td><script>alert(1)</script>'
        amount = 10**18 + 1
        summary = _monthly([_row(-amount, "expense", label, amount)])
        report = VisibleReport(render_report(summary, 'USD<link href="bad">'))
        self.assertFalse(report.tags.intersection({"script", "img", "link", "iframe"}))
        self.assertIn(label, report.text)
        self.assertIn("10,000,000,000,000,000.01", report.text)


if __name__ == "__main__":
    unittest.main()
