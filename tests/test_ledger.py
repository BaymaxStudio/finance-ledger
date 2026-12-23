"""用临时账本覆盖命令行、导入和人工核对之间的约束。"""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from ledger import core, storage
from ledger.__main__ import main
from ledger.demo import EXAMPLES


class LedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "book.sqlite3"
        storage.initialize(self.path, "CNY")

    def call(self, *args: object, error: str | None = None) -> dict:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", str(self.path), "--json", *map(str, args)])
        if error is not None:
            self.assertEqual(code, 2, out.getvalue())
            self.assertIn(error, err.getvalue())
            return {}
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def csv(self, name: str, rows: str) -> Path:
        path = self.root / name
        path.write_text("date,account,amount,description,external_id,category,currency\n" + rows,
                        encoding="utf-8")
        return path

    def test_demo_ignores_selected_path_and_does_not_overwrite(self) -> None:
        self.path = self.root / "absent.db"
        report = self.root / "demo.html"
        demo = self.call("demo", "--html", report)
        self.assertFalse(self.path.exists())
        self.assertEqual(demo["before"]["net_expense_minor"], 254090)
        self.assertEqual(demo["deduplicated"]["net_expense_minor"], 232290)
        self.assertEqual(demo["summary"]["personal_expense_minor"], 218290)
        self.assertEqual(demo["summary"]["net_flow_minor"], 467710)
        self.assertEqual(demo["summary"]["remaining_minor"], 31710)
        self.assertIn("虚构示例", report.read_text(encoding="utf-8"))
        self.assertEqual(report.read_bytes(), (EXAMPLES / "month.html").read_bytes())
        report.write_bytes(b"keep")
        self.call("demo", "--html", report, error="不会覆盖")
        self.assertEqual(report.read_bytes(), b"keep")

    def test_replay_and_overlapping_export_preserve_evidence_and_adjustment(self) -> None:
        row = "2025-01-03,卡A,-12.30,咖啡,0002,,CNY\n"
        path = self.csv("first.csv", row)
        self.assertEqual(self.call("import", path, "--dry-run")["inserted"], 1)
        self.assertEqual(self.call("check")["entries"], 0)
        self.call("import", path)
        self.call("adjust", 1, "--share", "7.50", "--category", "餐饮", "--reason", "按明细分摊")
        self.assertTrue(self.call("import", self.csv("copy.csv", row))["repeated"])
        self.call("import", path, "--rules", EXAMPLES / "categories.json", error="其他配置")
        other = self.csv("next.csv", "2025-01-04,卡B,8.00,退货,0002,,\n" + row)
        result = self.call("import", other)
        self.assertEqual((result["linked"], result["inserted"]), (1, 1))
        detail = self.call("show", 1)
        self.assertEqual(detail["share_minor"], 750)
        self.assertEqual(detail["category"], "餐饮")
        self.assertEqual([(s["name"], s["line"]) for s in detail["sources"]],
                         [("first.csv", 2), ("next.csv", 3)])
        self.assertEqual([v["reason"] for v in detail["history"]], ["账单导入", "按明细分摊"])
        self.call("adjust", 2, "--kind", "refund", "--category", "餐饮", "--reason", "核对原单")
        self.assertEqual(self.call("review", "2025-01")["summary"]["categories"], {"餐饮": -50})

    def test_bad_second_row_rolls_back_the_entire_batch(self) -> None:
        row = "2025-01-03,A,-18,cup,0001,,CNY\n"
        self.call("import", self.csv("original.csv", row))
        fresh = "2025-01-04,A,10,bonus,0002,,CNY\n"
        for last, message in [(fresh, "重复使用"), (row.replace("18", "19"), "冲突"),
                              (row.replace("CNY", "EUR"), "币种")]:
            with self.subTest(message=message):
                self.call("import", self.csv("bad.csv", fresh + last), error=message)
                check = self.call("check")
                self.assertEqual((check["batches"], check["entries"]), (1, 1))

    def test_missing_ids_never_merge_implicitly(self) -> None:
        line = "2025-01-03,A,-15,coffee,,,\n"
        self.call("import", self.csv("first.csv", line))
        self.call("import", self.csv("second.csv", line + "\n"))
        s = self.call("review", "2025-01")["summary"]
        self.assertEqual((s["pending_pairs"], s["net_expense_minor"]), (1, 3000))
        self.call("distinct", 2, 1, "--reason", "两张不同小票")
        self.assertEqual(self.call("pairs")["pairs"], [])
        self.assertEqual(self.call("review", "2025-01")["summary"]["net_expense_minor"], 3000)

    def test_category_rules_are_ordered_scoped_and_only_fill_blanks(self) -> None:
        source = self.csv("rows.csv", "2025-04-01,A,-1,Cafe,01,,\n"
                          "2025-04-02,B,-1,Cafe,02,,\n2025-04-03,A,-1,Cafe,03,指定,\n")
        rules = self.root / "rules.json"
        rules.write_text(json.dumps([{"contains": "cafe", "category": "甲", "account": "A"},
                                     {"contains": "caf", "category": "乙"}]), encoding="utf-8")
        self.call("import", source, "--rules", rules)
        self.assertEqual([x["category"] for x in self.call("list", "2025-04")["entries"]], ["甲", "乙", "指定"])
        self.assertIn("第 2 条", self.call("show", 2)["reason"])
        rules.write_text('[{"contains":"", "category":"X"}]', encoding="utf-8")
        self.call("import", source, "--rules", rules, error="不能为空")

    def test_distinct_survives_a_change_of_receipt_until_explicitly_reopened(self) -> None:
        for account in "ABC":
            self.call("add", "2025-02-05", account, "-12", "购物")
        self.call("distinct", 1, 2, "--reason", "原先有两张凭证")
        self.call("duplicate", 2, "--keep", 3, "--reason", "同一付款")
        self.assertEqual(self.call("pairs")["pairs"], [])
        self.call("duplicate", 1, "--keep", 3, "--reason", "尝试合并", error="reopen 1 2")
        self.assertEqual(self.call("review", "2025-02")["summary"]["net_expense_minor"], 2400)
        self.call("reopen", 2, 1, "--reason", "核对后确认为同一订单")
        self.assertEqual(len(self.call("pairs")["pairs"]), 1)
        self.call("duplicate", 1, "--keep", 3, "--reason", "同一订单")
        self.assertEqual(self.call("review", "2025-02")["summary"]["net_expense_minor"], 1200)
        self.assertEqual(self.call("check")["pending_pairs"], 0)
        history = self.call("show", 2)["pair_history"]
        self.assertEqual([v["active"] for v in history], [1, 0])
        self.assertEqual(history[0]["reason"], "原先有两张凭证")
        with storage.connect(self.path, write=True, dry_run=True) as db:
            db.execute("INSERT INTO distinct_pairs(left_id,right_id,active,reason) VALUES(1,2,1,'test')")
            with self.assertRaisesRegex(ValueError, "冲突"):
                core.validate(db)

    def test_restoring_a_duplicate_preserves_its_own_share(self) -> None:
        for account in "ABC":
            self.call("add", "2025-02-05", account, "-12", "购物")
        self.call("adjust", 1, "--share", "8", "--reason", "分摊")
        self.call("duplicate", 1, "--keep", 2, "--reason", "凭证相同")
        self.call("duplicate", 2, "--keep", 3, "--reason", "改用另一条", error="保留项")
        self.call("void", 2, "--reason", "录入错误", error="保留项")
        self.call("adjust", 1, "--share", "4", "--reason", "改动", error="已排除")
        self.call("restore", 1, "--reason", "查到不同单号")
        self.assertEqual(self.call("show", 1)["share_minor"], 800)
        self.assertEqual(self.call("review", "2025-02")["summary"]["personal_expense_minor"], 3200)

    def test_wrong_date_or_amount_can_be_voided_without_losing_history(self) -> None:
        self.call("add", "2025-03-01", "零钱", "-11.20", "早餐")
        self.call("void", 1, "--reason", "日期误录")
        self.call("add", "2025-02-28", "零钱", "-11.20", "早餐")
        report = self.root / "march.html"
        s = self.call("review", "2025-03", "--html", report)["summary"]
        self.assertEqual((s["transaction_count"], s["voided_count"], s["excluded_count"]), (0, 1, 0))
        page = report.read_text(encoding="utf-8")
        self.assertIn("1 笔已作废", page)
        self.assertNotIn("虚构示例", page)
        self.call("restore", 1, "--reason", "两天都有消费")
        self.assertEqual(self.call("review", "2025-03")["summary"]["personal_expense_minor"], 1120)
        self.assertEqual([r["voided"] for r in self.call("show", 1)["history"]], [0, 1, 0])

    def test_bad_edits_have_no_effect(self) -> None:
        self.call("add", "2025-02-05", "A", "-12", "购物")
        self.call("add", "2025-02-06", "B", "-12", "购物")
        self.call("duplicate", 1, "--keep", 2, "--reason", "日期不同", error="同日")
        self.call("adjust", 1, "--share", "12.01", "--reason", "超额", error="份额")
        self.call("adjust", 1, "--kind", "income", "--reason", "方向错误", error="方向")
        self.call("adjust", 1, "--category", "日用", "--reason", "  ", error="判断依据")
        self.assertEqual(len(self.call("show", 1)["history"]), 1)

    def test_position_uses_each_latest_snapshot_not_subsequent_cash_flows(self) -> None:
        for day, account, amount in [("01", "A", "100"), ("01", "A", "120"), ("03", "B", "-35"),
                                     ("09", "A", "1000")]:
            self.call("balance", f"2025-04-{day}", account, amount)
        self.call("add", "2025-04-02", "A", "-25", "购物")
        self.assertIsNone(self.call("position", "2025-03-31")["sum_minor"])
        self.assertEqual(self.call("position", "2025-04-03")["sum_minor"], 8500)
        self.call("budget", "2025-04", "20")
        self.call("budget", "2025-04", "0")
        self.assertEqual(self.call("review", "2025-04")["summary"]["remaining_minor"], -2500)


if __name__ == "__main__":
    unittest.main()
