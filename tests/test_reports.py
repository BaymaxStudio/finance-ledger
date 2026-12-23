import copy
import unittest

from ledger.reports import monthly, plan


def entry(day: str, amount: int, kind: str, category: str, share: int | None = None,
          account: str = "A") -> dict:
    row = {"date": day, "amount_minor": amount, "kind": kind,
           "category": category, "account": account}
    if share is not None:
        row["share_minor"] = share
    return row


class MonthlyTests(unittest.TestCase):
    def test_month_boundaries_shared_expenses_and_internal_transfers(self) -> None:
        rows = [
            entry("2024-01-31", -999, "expense", "上月"),
            entry("2024-02-01", 30000, "income", "收入"),
            entry("2024-02-10", -12000, "expense", "餐饮", 4000),
            entry("2024-02-10", 3000, "refund", "餐饮", 1000),
            entry("2024-02-17", -8000, "transfer", "转账"),
            entry("2024-02-17", 8000, "transfer", "转账", account="B"),
            entry("2024-02-29", -2000, "expense", "交通", account="B"),
            entry("2024-03-01", 5000, "income", "下月"),
        ]
        saved = copy.deepcopy(rows)
        self.assertEqual(monthly(rows, "2024-02", 8000), {
            "month": "2024-02",
            "transaction_count": 6,
            "gross_expense_minor": 14000,
            "refund_minor": 3000,
            "net_expense_minor": 11000,
            "personal_expense_minor": 5000,
            "income_minor": 30000,
            "net_flow_minor": 19000,
            "transfer_count": 2,
            "budget_minor": 8000,
            "remaining_minor": 3000,
            "categories": {"交通": 2000, "餐饮": 3000},
        })
        self.assertEqual(rows, saved)

    def test_refund_in_later_month_keeps_negative_expense(self) -> None:
        rows = [
            entry("2024-12-31", -9000, "expense", "购物", 4500),
            entry("2025-01-02", 9000, "refund", "购物", 4500),
        ]
        december = monthly(rows, "2024-12")
        january = monthly(rows, "2025-01", 0)
        self.assertEqual(december["personal_expense_minor"], 4500)
        self.assertEqual(january["categories"], {"购物": -4500})
        self.assertEqual(january["net_expense_minor"], -9000)
        self.assertEqual(january["remaining_minor"], 4500)
        self.assertEqual(january["net_flow_minor"], 9000)
        self.assertEqual(january["income_minor"], 0)

    def test_zero_share_and_unpaired_transfer_do_not_consume_budget(self) -> None:
        rows = [
            entry("2025-01-02", -5000, "expense", "代付", 0),
            entry("2025-01-03", -490, "expense", "交通"),
            entry("2025-01-04", -2000, "transfer", "转账"),
        ]
        result = monthly(rows, "2025-01", 0)
        self.assertEqual(result["categories"], {"代付": 0, "交通": 490})
        self.assertEqual(result["remaining_minor"], -490)
        self.assertEqual(result["net_flow_minor"], -5490)
        self.assertEqual(result["transfer_count"], 1)

    def test_no_matching_rows_and_unset_budget(self) -> None:
        result = monthly([entry("2024-03-01", 1, "income", "收入")], "2025-03")
        self.assertEqual(result["transaction_count"], 0)
        self.assertEqual(result["categories"], {})
        self.assertEqual(result["net_flow_minor"], 0)
        self.assertIsNone(result["budget_minor"])
        self.assertIsNone(result["remaining_minor"])
        self.assertEqual(monthly([], "2025-03", 500)["remaining_minor"], 500)

    def test_strict_calendar(self) -> None:
        for invalid in ("2025-02-01", "2025-2", "2025-13", "0000-01", "202502"):
            with self.subTest(month=invalid), self.assertRaises(ValueError):
                monthly([], invalid)
        for invalid in ("2025-02-29", "20250201", "2025-W01-1"):
            with self.subTest(day=invalid), self.assertRaises(ValueError):
                monthly([entry(invalid, 100, "income", "收入")], "2025-02")

    def test_invalid_signed_amount_kind_or_share(self) -> None:
        for amount, kind, share in [
            (-1, "income", 0), (-1, "refund", 1), (1, "expense", 1),
            (1, "unknown", 1), (-100, "expense", -1), (-100, "expense", True),
            (True, "income", 1), (-12.5, "expense", 1),
            (-1, "expense", 2), (1, "refund", 2), (0, "transfer", 0),
            (100, "income", 20), (-100, "transfer", 20),
        ]:
            with self.subTest(amount=amount, kind=kind, share=share), self.assertRaises(ValueError):
                monthly([entry("2025-01-01", amount, kind, "其他", share)], "2025-01")
        for budget in (-1, False, 2.5):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                monthly([], "2025-01", budget)


class PlanTests(unittest.TestCase):
    def test_purchase_crosses_zero_with_remainders(self) -> None:
        self.assertEqual(plan(1001, 300, 200, 2, 602), {
            "disposable_minor": 501, "monthly_minor": 250,
            "after_purchase_minor": -101, "monthly_after_minor": -51,
        })

    def test_negative_balance_without_purchase(self) -> None:
        result = plan(-101, 0, 0, 2)
        self.assertEqual(result["disposable_minor"], -101)
        self.assertEqual(result["monthly_minor"], -51)
        self.assertEqual(result["monthly_after_minor"], -51)
        self.assertEqual(result["after_purchase_minor"], -101)

    def test_large_integer_precision(self) -> None:
        result = plan(3 * 10**20 + 3, 1, 1, 3, 2)
        self.assertEqual(result["disposable_minor"], 3 * 10**20 + 1)
        self.assertEqual(result["monthly_minor"], 10**20)
        self.assertEqual(result["monthly_after_minor"], 10**20 - 1)

    def test_invalid_months_or_amounts(self) -> None:
        for args in [
            (0, 0, 0, 0), (0, 0, 0, -1), (0, 0, 0, 2.5), (0, 0, 0, True),
            (0, -1, 0, 1), (0, 0, -1, 1), (10, 0, 0, 1, -1), (3.2, 0, 0, 1),
        ]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                plan(*args)


if __name__ == "__main__":
    unittest.main()
