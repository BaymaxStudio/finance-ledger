"""模拟录入、修订、撤销和复盘。所有金额以分断言。"""

import argparse
import json
from pathlib import Path
import tempfile
import unittest

from ledger import core, matching, planning, sharing, storage


class PlanningTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.book = self.root / "test.db"
        storage.initialize(self.book, "CNY")
        self.cli = argparse.ArgumentParser()
        planning.register(self.cli.add_subparsers(dest="action", required=True))
        with storage.connect(self.book, write=True) as db:
            core.set_budget(db, "2024-01", 10000)
            core.set_budget(db, "2024-02", 5000)

    def call(self, action: str, *args: object) -> dict:
        write = action in planning.WRITE_COMMANDS
        reason = ["--reason", "测试依据"] if write else []
        parsed = self.cli.parse_args([action, *map(str, args), *reason])
        with storage.connect(self.book, write=write) as db:
            result = planning.run(db, parsed)
            planning.validate(db)
            return result

    def purchase(self, amount: int = 1200, account: str = "卡") -> int:
        with storage.connect(self.book, write=True) as db:
            return core.add_manual(db, "2024-01-03", account, -amount, "测试书店", "阅读")

    def test_commitment_partial_refund_multiple_payments_and_cancellation(self) -> None:
        self.call("commitment", "课程", 50, "--due", "2024-01-31", "--account", "卡")
        first = self.purchase()
        with storage.connect(self.book, write=True) as db:
            core.adjust(db, first, "退差价", refund_minor=200)
        for _ in range(2):
            result = self.call("paid", "课程", "--txn-id", first)
            self.assertEqual(result["remaining_minor"], 4000)
        self.call("adjust-commitment", "课程", 45)
        self.call("paid", "课程", "--txn-id", self.purchase(1500))
        self.assertEqual(self.call("commitments", "--through", "2024-01-30")["remaining_minor"], 0)
        self.assertEqual(self.call("commitments", "--through", "2024-01-31")["remaining_minor"], 2000)
        cancelled = self.call("cancel-commitment", "课程")
        self.assertEqual((cancelled["remaining_minor"], cancelled["paid_minor"]), (0, 2500))
        self.assertFalse(self.call("commitments")["commitments"])
        self.assertEqual(self.call("commitments", "--all")["commitments"][0]["status"], "cancelled")

    def test_payment_evidence_cannot_be_reused_or_altered_until_revoked(self) -> None:
        for name in ["书籍", "文具"]:
            self.call("commitment", name, 20, "--due", "2024-01-31", "--account", "卡")
        first = self.purchase()
        self.call("paid", "书籍", "--txn-id", first)
        for args in [("paid", "文具", "--txn-id", first), ("adjust-commitment", "书籍", 8),
                     ("paid", "书籍", "--txn-id", self.purchase(900)),
                     ("paid", "书籍", "--txn-id", self.purchase(500, "现金"))]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.call(*args)
        with self.assertRaises(ValueError), storage.connect(self.book, write=True) as db:
            core.void(db, first, "取消")
        self.call("undo-paid", "书籍", "--txn-id", first)
        row = self.call("paid", "文具", "--txn-id", first)
        self.assertEqual(row["remaining_minor"], 800)

    def test_separately_credited_refund_reduces_applied_payment(self) -> None:
        first = self.purchase()
        self.call("commitment", "订阅", 20, "--due", "2024-01-31")
        with storage.connect(self.book, write=True) as db:
            credit = core.add_manual(db, "2024-02-01", "卡", 300, "退款")
            matching.link_refund(db, first, credit, "退差价")
        row = self.call("paid", "订阅", "--txn-id", first)
        self.assertEqual(row["remaining_minor"], 1100)

    def test_check_detects_swapped_amounts_even_if_the_paid_total_is_unchanged(self) -> None:
        self.call("commitment", "分期", 50, "--due", "2024-01-31")
        for amount in (1300, 1700):
            self.call("paid", "分期", "--txn-id", self.purchase(amount))
        with storage.connect(self.book, write=True, dry_run=True) as db:
            db.execute("UPDATE commitment_payments SET amount_minor=3000-amount_minor")
            with self.assertRaisesRegex(ValueError, "实际付款"):
                planning.validate(db)

    def test_budget_move_keeps_total_constant_and_respects_holds(self) -> None:
        hold = self.call("reserve", "家具", "2024-01", 40)["id"]
        with self.assertRaises(ValueError):
            self.call("move-budget", "2024-01", "2024-02", "60.01")
        result = self.call("move-budget", "2024-01", "2024-02", 60, "--rollover")
        self.assertEqual([m["budget_minor"] for m in result["months"]], [4000, 11000])
        self.assertEqual(result["months"][0]["available_minor"], 0)
        self.call("release", hold)
        self.assertEqual(self.call("budget-status", "2024-01")["available_minor"], 4000)
        with self.assertRaises(ValueError):
            self.call("move-budget", "2024-02", "2024-01", 50, "--rollover")

    def test_sharing_and_planning_links_are_exclusive_in_both_directions(self) -> None:
        cli = argparse.ArgumentParser()
        sharing.register(cli.add_subparsers(dest="action", required=True))
        entry = self.purchase()
        self.call("commitment", "订阅", 30, "--due", "2024-01-31")
        hold = self.call("reserve", "参考书", "2024-01", 30)["id"]
        claim = cli.parse_args(["claim", "a", "--txn-id", str(entry), "--debtor", "甲",
                                "--amount", "5", "--reason", "两人拼单"])
        with storage.connect(self.book, write=True) as db:
            sharing.run(db, claim)
        for args in [("paid", "订阅"), ("use-reservation", hold)]:
            with self.assertRaisesRegex(ValueError, "往来"):
                self.call(*args, "--txn-id", entry)
        with storage.connect(self.book, write=True) as db:
            sharing.run(db, cli.parse_args(["cancel", "a", "--reason", "撤销分摊"]))
        self.call("paid", "订阅", "--txn-id", entry)
        claim.key = "b"
        with self.assertRaisesRegex(ValueError, "规划"), storage.connect(self.book, write=True) as db:
            sharing.run(db, claim)

    def test_reservation_settlement_is_not_double_charged(self) -> None:
        hold = self.call("reserve", "书籍", "2024-01", 30)["id"]
        other = self.call("reserve", "文具", "2024-01", 20)["id"]
        entry = self.purchase()
        self.call("use-reservation", hold, "--txn-id", entry)
        self.assertEqual(self.call("budget-status", "2024-01")["available_minor"], 6800)
        with self.assertRaises(ValueError):
            self.call("use-reservation", other, "--txn-id", entry)
        self.call("reopen-reservation", hold)
        self.assertEqual(self.call("budget-status", "2024-01")["available_minor"], 3800)
        self.call("use-reservation", other, "--txn-id", entry)
        self.assertEqual(self.call("budget-status", "2024-01")["available_minor"], 5800)

    def test_category_budget_and_purpose_are_independent_of_personal_spend(self) -> None:
        self.call("category-budget", "2024-01", "阅读", 15)
        entry = self.purchase()
        self.call("treatment", entry, "recurring")
        self.call("treatment", entry, "discretionary")
        self.call("feedback", entry, "--used", "yes", "--score", 4)
        state = self.call("budget-status", "2024-01")
        self.assertEqual(state["purposes"], {"discretionary": 1200})
        self.assertEqual(state["feedback"][0]["score"], 4)
        self.assertEqual(state["limits"][0]["remaining_minor"], 300)
        self.assertEqual(state["spent_minor"], 1200)

    def test_snapshot_changes_reconcile_even_after_new_transactions(self) -> None:
        first = self.purchase()
        self.call("snapshot", "初始", "2024-01")
        with self.assertRaises(ValueError):
            self.call("snapshot", "初始", "2024-01")
        second = self.purchase(700)
        with storage.connect(self.book, write=True) as db:
            core.adjust(db, first, "核对小票", share_minor=500)
        self.call("move-budget", "2024-01", "2024-02", 20)
        self.call("reserve", "衣物", "2024-01", 10)
        self.call("snapshot", "月末", "2024-01")
        self.purchase(500)
        result = self.call("explain", "初始", "--after", "月末")
        self.assertEqual(result["change_minor"], -3000)
        self.assertEqual(sum(result["components"].values()), result["change_minor"])
        self.assertEqual((result["new_ids"], result["changed_ids"]), ([second], [first]))
        self.assertEqual(self.call("explain", "初始")["change_minor"], -3500)

    def test_estimate_uses_only_unpaid_due_amount_and_recurring_calendar(self) -> None:
        self.call("commitment", "分期", 50, "--due", "2024-02-06")
        self.call("paid", "分期", "--txn-id", self.purchase())
        self.call("commitment", "下一期", 50, "--due", "2024-04-01")
        self.call("reserve", "其他", "2024-02", 10)
        result = self.call("afford", 9, "--ongoing", 1, "--daily", 2, "--reserve", 5,
                           "--available", 160, "--start", "2024-01-31", "--through", "2024-03-31")
        self.assertEqual([r["date"] for r in result["schedule"] if r["kind"] == "ongoing"],
                         ["2024-01-31", "2024-02-29", "2024-03-31"])
        self.assertEqual(result["daily_total_minor"], 12200)
        self.assertEqual(result["before_minor"], -1500)
        self.assertEqual(result["after_minor"], -2700)
        self.assertIsNone(result["months"][2]["available_minor"])

    def test_cart_handles_recurring_costs_and_excludes_historical_spend(self) -> None:
        path = self.root / "list.json"
        args = ("cart", path, "--available", 240, "--start", "2024-01-05", "--through", "2024-01-20")
        past = {"txn_id": self.purchase()}
        item = {"amount": "20.30", "ongoing": {"amount_minor": 90, "frequency": "weekly"}}
        path.write_text(json.dumps([past, item, {"amount": 7.2}]), encoding="utf-8")
        self.assertEqual(self.call(*args)["cost_minor"], 3020)
        for invalid in [[past, past], [dict(past, amount=1)], [{"amount": -1}],
                        [{"amount": 2, "ongoing": {"amount": 3, "frequency": "invalid"}}]]:
            path.write_text(json.dumps(invalid), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.call(*args)


if __name__ == "__main__":
    unittest.main()
