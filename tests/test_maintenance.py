"""账单覆盖、缺口与账户核对的独立行为测试。"""

import argparse
import tempfile
import unittest
from pathlib import Path

from ledger import core, maintenance, storage


class MaintenanceTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.book = Path(folder.name) / "test.db"
        storage.initialize(self.book, "CNY")
        self.parser = argparse.ArgumentParser()
        maintenance.register(self.parser.add_subparsers(dest="action", required=True))

    def cmd(self, *args: str) -> dict:
        a = self.parser.parse_args(args)
        with storage.connect(self.book, write=maintenance.writes(a)) as db:
            result = maintenance.run(db, a)
            maintenance.validate(db)
            return result

    def cover(self, source: str, start: str, end: str, *opts: str) -> dict:
        return self.cmd("coverage", "--source", source, "--start", start, "--end", end,
                        "--complete", "--reason", "逐日核实", *opts)

    def test_daily_uses_only_intersection_including_verified_empty_days(self) -> None:
        self.cmd("sources", "--source", "manual", "--source", "csv", "--reason", "使用两种来源")
        with storage.connect(self.book, write=True) as db:
            for day, amount in (("01", -300), ("02", -502), ("03", -800), ("05", -701)):
                core.add_manual(db, "2025-04-" + day, "A", amount, "午餐")
        args = ("daily", "--start", "2025-04-01", "--end", "2025-04-05")
        self.assertIsNone(self.cmd(*args)["daily_minor"])
        self.cover("manual", "2025-04-01", "2025-04-05")
        self.assertIsNone(self.cmd(*args)["daily_minor"])
        gap = self.cover("csv", "2025-04-02", "2025-04-05", "--gap", "2025-04-03")["gaps"][0]
        self.cover("csv", "2025-04-03", "2025-04-03")
        report = self.cmd(*args)
        self.assertEqual((report["days"], report["excluded_days"]), (3, 2))
        self.assertEqual((report["daily_minor"], report["total_minor"]), (401, 1203))
        self.assertEqual(report["transaction_ids"], [2, 4])
        self.cmd("resolve", "--key", gap["gap_key"], "--reason", "已补齐")
        self.assertEqual(self.cmd(*args)["days"], 4)
        self.cmd("reopen-gap", "--key", gap["gap_key"], "--reason", "需要再核对")
        self.assertEqual(self.cmd(*args)["days"], 3)
        self.assertEqual(self.cmd("todo", *args[1:])["unconfirmed"]["csv"],
                         [["2025-04-01", "2025-04-01"], ["2025-04-03", "2025-04-03"]])

    def test_separate_intervals_and_unscoped_gap(self) -> None:
        args = ("daily", "--start", "2024-02-28", "--end", "2024-03-01")
        for day in ("2024-02-28", "2024-03-01"):
            self.cover("manual", day, day)
        self.assertEqual(self.cmd(*args)["days"], 2)
        self.cmd("gap", "--key", "receipt", "--message", "缺小票", "--reason", "尚未找到")
        self.assertIsNone(self.cmd(*args)["daily_minor"])
        self.cmd("scope", "--key", "receipt", "--source", "manual", "--start", "2024-02-28",
                 "--end", "2024-02-28", "--reason", "核对日期")
        report = self.cmd(*args)
        self.assertEqual(report["days"], 1)
        self.assertEqual(report["daily_minor"], 0)
        self.assertEqual(report["intervals"], [["2024-03-01", "2024-03-01"]])
        self.cmd("resolve", "--key", "receipt", "--reason", "找到小票")
        self.assertEqual(self.cmd("gap")["gaps"], [])
        self.assertEqual(self.cmd("gap", "--all")["gaps"][0]["reason"], "找到小票")

    def test_invalid_declaration_does_not_change_coverage(self) -> None:
        with self.assertRaises(ValueError):
            self.cover("csv", "2025-01-01", "2025-01-02", "--gap", "2025-01-03")
        self.assertEqual(self.cmd("coverage")["intervals"], [])
        with self.assertRaises(ValueError):
            self.cmd("sources", "--source", "csv")
        with self.assertRaises(ValueError):
            self.cmd("sources", "--source", "csv", "--source", "csv", "--reason", "重复")
        with self.assertRaises(ValueError):
            self.cmd("reconcile", "--start", "2025-01-01")
        with self.assertRaises(ValueError):
            self.cmd("gap", "--message", "缺日", "--reason", "未提供标识")
        self.assertEqual(self.cmd("sources")["sources"], [])

    def test_daily_share_refund_and_treatment(self) -> None:
        day = "2025-04-10"
        self.cover("manual", day, day)
        with storage.connect(self.book, write=True) as db:
            meal = core.add_manual(db, day, "A", -2000, "套餐", "餐饮")
            core.adjust(db, meal, "分摊", share_minor=900)
            core.add_manual(db, day, "A", 100, "退餐", "餐饮", "refund")
            core.add_manual(db, day, "A", -300, "出租车", "交通")
            book = core.add_manual(db, day, "A", -200, "购书")
            db.execute("""INSERT INTO spending_notes(entry_id,treatment,note,reason)
                         VALUES(?,'discretionary','','偶发支出')""", (book,))
        args = ("daily", "--start", day, "--end", day)
        self.assertEqual(self.cmd(*args)["daily_minor"], 1100)
        report = self.cmd(*args, "--exclude-category", "交通")
        self.assertEqual(report["daily_minor"], 800)

    def test_reconcile_uses_latest_end_of_day_snapshot_and_cash_movements(self) -> None:
        start, end = "2025-03-10", "2025-03-11"
        with storage.connect(self.book, write=True) as db:
            core.set_balance(db, "A", start, 9700)
            core.set_balance(db, "A", start, 10000)
            core.set_balance(db, "A", end, 8900)
            core.add_manual(db, start, "A", -300, "之前发生")
            purchase = core.add_manual(db, end, "A", -1000, "原消费")
            core.adjust(db, purchase, "已部分退款", refund_minor=200, share_minor=400)
            duplicate = core.add_manual(db, end, "A", -1000, "银行卡重复")
            core.decide_pair(db, duplicate, purchase, "同一笔")
            core.add_manual(db, end, "A", -600, "转出", kind="transfer")
            core.add_manual(db, end, "A", 300, "收回垫付", kind="reimbursement")
            wrong = core.add_manual(db, end, "A", -500, "误记")
            core.void(db, wrong, "误记")
        args = ("reconcile", "--account", "A")
        result = self.cmd(*args)["accounts"][0]
        self.assertEqual(result["status"], "matched_with_gaps")
        self.assertEqual((result["net_minor"], result["difference_minor"]), (-1100, 0))
        self.cover("manual", end, end)
        self.assertTrue(self.cmd(*args)["accounts"][0]["verified"])
        with storage.connect(self.book, write=True) as db:
            core.set_balance(db, "A", end, 8932)
        result = self.cmd(*args, "--start", start, "--end", end)["accounts"][0]
        self.assertEqual((result["status"], result["difference_minor"]), ("difference", 32))
        self.assertFalse(result["verified"])

    def test_unknown_wallet_funding_is_not_guessed(self) -> None:
        start, end = "2025-03-10", "2025-03-11"
        self.cover("manual", end, end)
        with storage.connect(self.book, write=True) as db:
            core.set_balance(db, "A", start, 10000)
            core.set_balance(db, "A", end, 9800)
            core.add_manual(db, end, "A", -200, "刷卡")
            wallet = core.add_manual(db, end, "A", -300, "钱包")
            db.execute("UPDATE entries SET source='wechat',funding='' WHERE id=?", (wallet,))
        row = self.cmd("reconcile", "--account", "A")["accounts"][0]
        self.assertEqual(row["unknown_funding_ids"], [wallet])
        self.assertEqual(row["net_minor"], -200)
        self.assertFalse(row["verified"])
        self.assertEqual(self.cmd("reconcile", "--account", "B")["accounts"][0]["status"], "missing_snapshots")

    def test_matching_balance_does_not_settle_an_ambiguous_pair(self) -> None:
        start, end = "2025-03-10", "2025-03-11"
        self.cover("manual", end, end)
        with storage.connect(self.book, write=True) as db:
            core.set_balance(db, "A", start, 10000)
            core.set_balance(db, "A", end, 9600)
            first = core.add_manual(db, end, "A", -200, "文具")
            second = core.add_manual(db, end, "A", -200, "食品")
        result = self.cmd("reconcile")["accounts"][0]
        self.assertEqual(result["pending_ids"], [first, second])
        self.assertFalse(result["verified"])
        self.assertEqual(self.cmd("todo")["pending_pairs"], 1)
        with storage.connect(self.book, write=True) as db:
            core.decide_pair(db, first, second, "不同小票", separate=True)
        self.assertTrue(self.cmd("reconcile")["accounts"][0]["verified"])


if __name__ == "__main__":
    unittest.main()
