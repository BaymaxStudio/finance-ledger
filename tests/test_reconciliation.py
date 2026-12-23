"""用合成账单检查跨文件导入、银行核对和退款的最终金额。"""

import tempfile
import unittest
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from ledger import storage
from ledger.__main__ import parser, run


HEADER = "交易时间,交易分类,交易对方,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号\n"
DEBIT = "2026-01-01 CNY -100.00 200.00 消费 示例餐厅\n"
CREDIT = "2026-01-01 CNY +100.00 300.00 退款 示例餐厅\n"


def purchase(status: str) -> str:
    return f"2026-01-01 12:00:00,餐饮,示例餐厅,午餐,支出,100.00,测试卡,{status},A1\n"


def refund(status: str = "退款成功", amount: int = 100, number: int = 1) -> str:
    return f"2026-01-01 13:00:00,退款,示例餐厅,原路退回,不计收支,{amount},测试卡,{status},B{number}\n"


class ReconciliationTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.accounts = self.write("accounts.json", '{"测试卡":"卡A"}')
        self.cli = parser()
        self.new_book("book")
        # PDF 字节解析由 test_banks 覆盖。此处从银行页面文字开始，仍走完整的交易解析及入账流程。
        pages = patch("ledger.banks._extract", side_effect=lambda p: [p.read_text(encoding="utf-8")])
        pages.start()
        self.addCleanup(pages.stop)

    def new_book(self, name: str) -> None:
        self.book = self.root / (name + ".sqlite3")
        storage.initialize(self.book, "CNY")

    def write(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def command(self, *args: object) -> dict:
        return run(self.cli.parse_args(["--db", str(self.book), *map(str, args)]))

    def wallet(self, rows: str, *options: str) -> dict:
        path = self.write("alipay.csv", HEADER + rows)
        return self.command("import", path, "--accounts", self.accounts, *options)

    def bank(self, rows: str, *options: str) -> dict:
        path = self.write("bank.pdf", "招商银行交易清单\n" + rows)
        return self.command("import", path, "--account", "卡A", *options)

    def summary(self) -> dict:
        return self.command("review", "2026-01")["summary"]

    def test_unfinished_refund_does_not_reverse_a_payment(self) -> None:
        for i, status in enumerate(("退款失败", "待退款", "退款中", "退款处理中", "退款申请", "退回中")):
            with self.subTest(status=status):
                self.new_book(f"refund-{i}")
                self.wallet(purchase("交易成功") + refund(status))
                report = self.summary()
                self.assertEqual((report["refund_minor"], report["net_expense_minor"]), (0, 10000))
                self.assertEqual(report["income_minor"], 0)

    def test_pending_payment_is_not_an_expense(self) -> None:
        for i, status in enumerate(("支付中", "待支付", "付款中", "待付款")):
            with self.subTest(status=status):
                self.new_book(f"payment-{i}")
                self.wallet(purchase(status))
                self.assertEqual(self.summary()["gross_expense_minor"], 0)

    def test_conversion_does_not_make_two_currencies_the_same_transaction(self) -> None:
        self.wallet(purchase("交易成功"))
        result = self.bank("2026-01-01 USD -20.00 200.00 消费 示例餐厅\n", "--rate", "5")
        self.assertEqual(result["matched"], 0)
        self.assertEqual(self.summary()["gross_expense_minor"], 20000)

    def test_one_rate_cannot_cover_two_foreign_currencies_in_a_folder(self) -> None:
        folder = self.root / "statements"
        folder.mkdir()
        for currency in ("HKD", "USD"):
            self.write(f"statements/{currency}.csv",
                       f"date,account,currency,amount\n2026-01-01,卡A,{currency},-10\n")
        with self.assertRaises(ValueError):
            self.command("import", folder, "--rate", "7.20")
        check = self.command("check")
        self.assertEqual((check["batches"], check["entries"]), (0, 0))

    def test_same_bank_balance_with_conflicting_merchants_is_not_merged(self) -> None:
        self.bank(DEBIT)
        with self.assertRaises(ValueError):
            self.bank(DEBIT.replace("示例餐厅", "服装商城"))
        self.assertEqual(len(self.command("show", 1)["sources"]), 1)

    def test_wallet_and_bank_refund_count_once_in_every_import_order(self) -> None:
        operations = {
            "purchase": lambda: self.wallet(purchase("已全额退款")),
            "credit": lambda: self.wallet(refund()),
            "bank": lambda: self.bank(DEBIT + CREDIT),
        }
        for order in permutations(operations):
            with self.subTest(order=order):
                self.new_book("-".join(order))
                for name in order:
                    operations[name]()
                report = self.summary()
                self.assertEqual((report["gross_expense_minor"], report["refund_minor"]), (10000, 10000))
                self.assertEqual((report["net_expense_minor"], report["personal_expense_minor"]), (0, 0))
                self.assertEqual(self.command("check")["entries"], 4)

    def test_bank_refund_and_inline_refund_cannot_silently_count_twice(self) -> None:
        self.wallet(purchase("已全额退款"))
        self.bank(DEBIT + CREDIT)
        report = self.summary()
        if report["refund_minor"] != 10000:
            self.assertGreater(report["issue_count"], 0)

    def test_split_refunds_and_inline_total_cannot_silently_count_twice(self) -> None:
        self.wallet(purchase("部分退款（退款金额：30.00元）") + refund(amount=10) + refund(amount=20, number=2))
        report = self.summary()
        if report["refund_minor"] != 3000:
            self.assertGreater(report["issue_count"], 0)

    def test_later_export_loses_refund_after_linking(self) -> None:
        self.wallet(purchase("已全额退款") + refund(), "--as-of", "2026-01-02")
        self.assertEqual(self.summary()["issue_count"], 0)
        self.wallet(purchase("交易成功"), "--as-of", "2026-01-03")
        report = self.summary()
        self.assertGreater(report["issue_count"], 0)
        self.assertEqual(report["refund_minor"], 10000)


if __name__ == "__main__":
    unittest.main()
