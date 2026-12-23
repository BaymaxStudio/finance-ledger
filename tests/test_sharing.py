"""虚构的多人代付、部分收款和双向结算。"""

import argparse
import tempfile
import unittest
from pathlib import Path

from ledger import core, matching, sharing, storage


class SharingTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Path(tmp.name) / "book.sqlite3"
        storage.initialize(self.book, "CNY")
        self.parser = argparse.ArgumentParser()
        sharing.register(self.parser.add_subparsers(dest="action", required=True))
        with storage.connect(self.book, write=True) as db:
            core.add_manual(db, "2025-03-02", "现金", -10000, "活动材料", "日用")
            core.add_manual(db, "2025-03-03", "零钱", 3000, "入账")
            core.add_manual(db, "2025-03-05", "零钱", 1000, "入账", kind="transfer")
            core.add_manual(db, "2025-03-07", "零钱", -800, "转给对方", kind="transfer")
            core.add_manual(db, "2025-03-01", "零钱", 500, "上月的退货", kind="refund")

    def command(self, *args: object, invalid: str = "") -> dict:
        parsed = self.parser.parse_args([str(x) for x in args] +
            (["--reason", "虚构凭证"] if args[0] in sharing.WRITE_COMMANDS else []))
        if invalid:
            with self.assertRaisesRegex(ValueError, invalid), storage.connect(self.book, write=True) as db:
                sharing.run(db, parsed)
                sharing.validate(db)
            return {}
        with storage.connect(self.book, write=parsed.action in sharing.WRITE_COMMANDS) as db:
            result = sharing.run(db, parsed)
            sharing.validate(db)
            return result

    def claim(self, key: str, name: str, amount: int, invalid: str = "") -> dict:
        return self.command("claim", key, "--txn-id", 1, "--debtor", name, "--amount", amount, invalid=invalid)

    def owe(self, key: str, name: str, amount: int) -> dict:
        return self.command("owe", key, "--date", "2025-03-03", "--creditor", name, "--amount", amount)

    def entry(self, key: int) -> dict:
        with storage.connect(self.book) as db:
            return core.get_entry(db, key)

    def test_many_people_and_refund_amount_are_independent(self) -> None:
        with storage.connect(self.book, write=True) as db:
            core.adjust(db, 1, "商户退还差价", refund_minor=1000)
        self.claim("a", "甲", 40)
        self.claim("b", "乙", 20)
        self.claim("c", "丙", 31, invalid="超过")
        self.assertEqual(self.entry(1)["share_minor"], 3000)
        self.command("receive", "p", "--claim", "a", "--txn-id", 2)
        self.assertEqual(self.command("claims", "--party", "甲")["receivable_minor"], 1000)
        self.command("receive", "q", "--claim", "a", "--txn-id", 3)
        with storage.connect(self.book) as db:
            result = core.review(db, "2025-03")
            self.assertEqual(result["income_minor"], 0)
            self.assertEqual(result["gross_expense_minor"], 10000)
            self.assertEqual(result["refund_minor"], 1500)
            self.assertEqual(result["personal_expense_minor"], 2500)
            self.assertEqual(result["reimbursement_minor"], 4000)
            self.assertEqual(result["net_flow_minor"], -4500)
            self.assertTrue(sharing.protected(db, 1))
            self.assertTrue(sharing.protected(db, 2))
        self.command("cancel", "a", invalid="先撤销")
        self.command("void-payment", "q")
        self.assertEqual(self.entry(3)["kind"], "transfer")
        self.command("void-payment", "p")
        self.assertEqual(self.entry(2)["kind"], "income")
        self.command("cancel", "a")
        self.assertEqual(self.entry(1)["share_minor"], 7000)
        self.command("cancel", "b")
        self.assertEqual(self.entry(1)["share_minor"], 9000)
        self.assertEqual(self.entry(1)["refund_minor"], 1000)
        self.assertEqual(len(self.command("claims", "--all")["payments"]), 2)

    def test_later_merchant_refund_keeps_its_date_and_personal_portion(self) -> None:
        with storage.connect(self.book, write=True) as db:
            credit = core.add_manual(db, "2025-04-03", "现金", 2000, "商户退款", kind="refund")
            core.adjust(db, credit, "双方各分一部分退款", share_minor=1200)
            link = matching.link_refund(db, 1, credit, "退回材料费")
        self.claim("a", "甲", 30)
        self.claim("b", "乙", 51, invalid="超过")
        # 商户净收 80，甲承担 30，本人承担 50。3 月计入 62，4 月再减 12。
        self.assertEqual(self.entry(1)["share_minor"], 6200)
        with storage.connect(self.book) as db:
            self.assertEqual(core.review(db, "2025-04")["personal_expense_minor"], -1200)
            core.validate(db)
        with self.assertRaisesRegex(ValueError, "往来"), storage.connect(self.book, write=True) as db:
            matching.unlink_refund(db, link, "应先取消现有应收")
        self.command("cancel", "a")
        self.assertEqual(self.entry(1)["share_minor"], 10000)
        with storage.connect(self.book, write=True) as db:
            matching.unlink_refund(db, link, "解除关联")
            core.validate(db)

    def test_partial_allocations_and_final_revert(self) -> None:
        self.claim("a", "甲", 20)
        self.claim("b", "乙", 30)
        result = self.command("receive", "p", "--claim", "a", "--txn-id", 2, "--amount", 20)
        self.assertEqual(result["unallocated"], [{"entry_id": 2, "amount_minor": 1000}])
        self.command("receive", "q", "--claim", "b", "--txn-id", 2, "--amount", 15, invalid="流水剩余")
        result = self.command("receive", "q", "--claim", "b", "--txn-id", 2)
        self.assertEqual(result["unallocated"], [])
        self.assertEqual(result["receivable_minor"], 2000)
        self.command("void-payment", "p")
        self.assertEqual(self.entry(2)["kind"], "reimbursement")
        self.command("void-payment", "q")
        self.assertEqual(self.entry(2)["kind"], "income")

    def test_prior_personal_share_is_not_subtracted_twice(self) -> None:
        with storage.connect(self.book, write=True) as db:
            core.adjust(db, 1, "已按清单计算", share_minor=2000)
        self.claim("a", "甲", 30)
        self.claim("b", "乙", 50)
        self.assertEqual(self.entry(1)["share_minor"], 2000)
        self.command("cancel", "a")
        self.command("cancel", "b")
        self.assertEqual(self.entry(1)["share_minor"], 2000)

    def test_dual_settlement_and_stale_explanation(self) -> None:
        self.claim("a", "甲", 40)
        self.owe("b", "甲", 18)
        self.owe("c", "乙", 11)
        self.command("offset", "bad", "--claim", "a", "--against", "c", "--amount", 5, invalid="同一对方")
        result = self.command("settlement-note", "甲", "--expected", 20)
        self.assertEqual((result["net_minor"], result["difference_minor"]), (2200, 200))
        self.command("offset", "p", "--claim", "a", "--against", "b", "--amount", 10)
        self.assertEqual(self.entry(1)["share_minor"], 7000)
        result = self.command("settlement", "甲")
        self.assertTrue(result["stale"])
        self.assertEqual((result["receivable_minor"], result["payable_minor"]), (3000, 800))
        self.command("receive", "q", "--claim", "a", "--txn-id", 2)
        self.command("repay", "r", "--claim", "b", "--txn-id", 4)
        self.assertEqual(self.entry(4)["kind"], "expense")
        self.assertEqual(self.command("settlement", "甲")["net_minor"], 0)
        self.assertEqual(self.command("claims")["payable_minor"], 1100)
        self.command("void-payment", "r")
        self.assertEqual(self.entry(4)["kind"], "transfer")
        self.command("void-payment", "p")
        self.assertEqual(self.entry(1)["share_minor"], 6000)

    def test_reject_bad_references_and_overpayments(self) -> None:
        self.claim("a", "甲", 20)
        self.claim("a", "乙", 6, invalid="编号已使用")
        self.command("receive", "p", "--claim", "a", "--txn-id", 2, invalid="余额")
        self.command("receive", "p", "--claim", "a", "--txn-id", 4, invalid="正数")
        self.command("receive", "p", "--claim", "a", "--txn-id", 5, invalid="不能早于")
        self.command("receive", "p", "--claim", "a", "--txn-id", 1, invalid="关联|往来|正数")
        self.owe("b", "乙", 15)
        self.command("repay", "q", "--claim", "b", "--txn-id", 4, "--amount", 3, invalid="全额")
        self.assertEqual(self.command("claims")["payments"], [])
        self.assertEqual(self.entry(2)["kind"], "income")

    def test_corruption_is_reported(self) -> None:
        self.claim("a", "甲", 30)
        self.command("receive", "p", "--claim", "a", "--txn-id", 2)
        with storage.connect(self.book, write=True, dry_run=True) as db:
            db.execute("UPDATE share_payments SET amount_minor=3500")
            with self.assertRaisesRegex(ValueError, "超额"):
                sharing.validate(db)


if __name__ == "__main__":
    unittest.main()
