"""用虚构原件验证模型提取、查询、回滚、恢复和退款口径。"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from ledger.__main__ import run, parser


class SkillTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.book = self.root / "empty.sqlite3"
        self.args = parser()
        self.call("init", "--currency", "CNY")
        self.original = self.root / "receipt.txt"
        self.original.write_text("2025-04-03\n示例书店 -42.80\n", encoding="utf-8")
        self.draft = self.root / "draft.json"
        self.data = {"version": 1, "sha256": hashlib.sha256(self.original.read_bytes()).hexdigest(),
                     "account": "示例卡", "currency": "CNY", "questions": [],
                     "records": [{"date": "2025-04-03", "description": "示例书店", "locator": "第 2 行",
                                  "amount_minor": -4280, "kind": "expense"}]}

    def call(self, *args: object) -> dict:
        return run(self.args.parse_args(["--db", str(self.book), *map(str, args)]))

    def ingest(self, *args: str) -> dict:
        self.draft.write_text(json.dumps(self.data), encoding="utf-8")
        return self.call("import", self.original, "--extracted", self.draft, *args)

    def test_provenance_dry_run_and_replay(self) -> None:
        self.assertEqual(self.call("fingerprint", self.original)["sha256"], self.data["sha256"])
        self.assertEqual(self.ingest("--dry-run")["monthly_after"][0]["personal_expense_minor"], 4280)
        self.assertEqual(self.call("check")["entries"], 0)
        self.ingest()
        self.assertEqual(self.call("show", 1)["sources"][0]["observation"]["locator"], "第 2 行")
        self.assertTrue(self.ingest()["repeated"])
        self.data["records"][0]["amount_minor"] = -1234
        with self.assertRaises(ValueError):
            self.ingest()
        self.assertEqual(self.call("check")["entries"], 1)

    def test_uncertain_inconsistent_or_untraceable_extraction_never_enters_book(self) -> None:
        self.data["questions"] = ["原件金额看不清"]
        with self.assertRaises(ValueError):
            self.ingest()
        self.data["questions"] = []
        for bad in ({"amount_minor": True}, {"amount_minor": -12.3}, {"amount_minor": 1234},
                    {"locator": " "}, {"date": "2025-04-31"}, {"override": "未经核实"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                old = self.data["records"][0].copy()
                self.data["records"][0].update(bad)
                try:
                    self.ingest()
                finally:
                    self.data["records"][0] = old
        self.original.write_text("已换原件", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "校验"):
            self.ingest()
        self.assertEqual(self.call("check")["batches"], 0)

    def test_no_implicit_coverage_or_future_user_facts(self) -> None:
        self.ingest()
        for name, day in (("本期", "2025-04-01"), ("以后", "2025-05-01")):
            self.call("fact", "分类约定", name, "--as-of", day, "--reason", "用户确认")
        summary = self.call("context", "2025-04")
        self.assertEqual([x["value"] for x in summary["user_facts"]], ["本期"])
        self.assertIsNone(summary["verified_days"]["daily_minor"])
        self.assertNotIn("示例书店", json.dumps(summary, ensure_ascii=False))
        self.call("coverage", "--source", "extracted", "--complete", "--start", "2025-04-01",
                  "--end", "2025-04-30", "--reason", "完整核对")
        self.assertEqual(self.call("context", "2025-04")["verified_days"]["daily_minor"], 143)
        html = self.root / "out.html"
        self.call("review", "2025-04", "--html", html)
        self.assertIn("30/30", html.read_text(encoding="utf-8"))

    def test_logical_snapshot_recovers_relationships_to_new_file_only(self) -> None:
        self.ingest()
        self.call("claim", "item", "--txn-id", 1, "--debtor", "甲", "--amount", 10, "--reason", "分担")
        self.call("budget", "2025-04", "50")
        self.call("reserve", "文具", "2025-04", "5", "--reason", "预留")
        snapshot = self.root / "data.json"
        self.call("export", snapshot)
        with self.assertRaises(FileExistsError):
            self.call("recover", snapshot)
        expected = self.call("context", "2025-04")
        self.book = self.root / "new.sqlite3"
        self.call("recover", snapshot)
        self.assertEqual(self.call("context", "2025-04"), expected)
        self.assertEqual(self.call("budget-status", "2025-04")["available_minor"], 1220)
        broken = json.loads(snapshot.read_text())
        broken["tables"].pop("entries")
        snapshot.write_text(json.dumps(broken))
        self.book = self.root / "broken.sqlite3"
        with self.assertRaises(ValueError):
            self.call("recover", snapshot)
        self.assertFalse(self.book.exists())

    def test_manual_split_refunds_can_be_reversed_as_one_decision(self) -> None:
        self.ingest()
        self.call("adjust", 1, "--refunded", "15", "--reason", "已退")
        for value in (10, 5):
            self.call("add", "2025-05-03", "示例卡", value, "退回")
        key = self.call("refund-link", 1, 2, 3, "--reason", "分两笔到账")["link_id"]
        self.assertEqual(self.call("review", "2025-05")["summary"]["refund_minor"], 1500)
        self.assertEqual(self.call("review", "2025-04")["summary"]["refund_minor"], 0)
        self.call("undo-refund", key, "--reason", "凭证有误")
        self.assertEqual(self.call("review", "2025-04")["summary"]["refund_minor"], 1500)
        self.assertEqual(self.call("review", "2025-05")["summary"]["income_minor"], 1500)

    def test_hkd_and_manual_matching(self) -> None:
        path = self.root / "octopus.csv"
        path.write_text("日期,时间,方向,商户,金额HKD,类别\n2025-04-05,10:23,-,车站,12.30,交通\n", encoding="utf-8")
        self.call("import", path, "--rate", "0.91")
        x = self.call("show", 1)
        self.assertEqual((x["original_minor"], x["original_currency"], x["amount_minor"]), (-1230, "HKD", -1119))
        self.call("add", "2025-04-08", "零钱", "-2", "买笔", "--merchant", "文具店", "--time", "10:01:00")
        other = self.root / "alipay.csv"
        other.write_text("交易时间,交易分类,交易对方,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号\n"
                         "2025-04-08 10:02:00,购物,文具店,笔,支出,2,余额,交易成功,ABC\n", encoding="gb18030")
        self.assertEqual(self.call("import", other, "--account", "零钱")["matched"], 1)
        self.assertEqual(self.call("show", 2)["duplicate_of"], 3)


if __name__ == "__main__":
    unittest.main()
