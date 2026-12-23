"""用独立的虚构账单校验 CSV 输入边界。"""
import csv
from decimal import localcontext
from pathlib import Path
import tempfile
import unittest

from ledger.importer import read_rows


class CsvImportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "statement.csv"

    def parse(self, text: str, mapping: dict | None = None) -> list[dict]:
        self.path.write_bytes(text.encode("utf-8"))
        return read_rows(self.path, mapping)

    def test_utf8_bom_quotes_optional_fields_and_physical_line_numbers(self) -> None:
        data = ('\ufeff date , amount ,account,description,external_id,currency,extra\r\n'
                '2024-02-29,"-1,234.56", A ,"水果, 牛奶\r\n""样例""",00008,eur,x\r\n'
                '\r\n'
                '2024-03-01,+2.3,A,,,,x\r\n')
        rows = self.parse(data)
        self.assertEqual(rows[0], {
            "line": 2, "date": "2024-02-29", "account": "A", "currency": "EUR",
            "amount_minor": -123456, "external_id": "00008", "kind": "expense",
            "description": '水果, 牛奶\r\n"样例"', "category": "未分类",
        })
        self.assertEqual(rows[1], {
            "line": 5, "date": "2024-03-01", "account": "A", "currency": "",
            "amount_minor": 230, "external_id": "", "kind": "income",
            "description": "", "category": "未分类",
        })

    def test_column_mapping_uses_declared_direction_and_datetime(self) -> None:
        mapping = {"columns": {"date": "交易时间", "amount": "金额", "description": "摘要",
                                "kind": "性质", "category": "类别", "external_id": "编号"},
                   "date_format": "%Y/%m/%d %H:%M:%S", "expense_positive": True,
                   "account": "钱包", "currency": "cny"}
        rows = self.parse("交易时间,摘要,金额,类别,性质,编号\n"
                          "2024/3/8 09:30:25,茶点,2.30,餐饮,,0004\n"
                          "2024/3/8 09:31:14,退回,-0.7,餐饮,REFUND,0005\n", mapping)
        self.assertEqual([r["amount_minor"] for r in rows], [-230, 70])
        self.assertEqual([r["kind"] for r in rows], ["expense", "refund"])
        self.assertEqual(rows[0]["date"], "2024-03-08")
        self.assertEqual(rows[1]["external_id"], "0005")
        self.assertEqual(rows[1]["category"], "餐饮")
        self.assertEqual(rows[1]["currency"], "CNY")
        self.assertEqual(rows[1]["account"], "钱包")

    def test_debit_and_credit_allow_only_one_nonzero_direction(self) -> None:
        mapping = {"columns": {"debit": "支出", "credit": "入账"}, "account": "账户"}
        header = "date,支出,入账,kind\n"
        rows = self.parse(header + "2024-09-01,12,,transfer\n2024-09-02,0,9.7,transfer\n", mapping)
        self.assertEqual([r["amount_minor"] for r in rows], [-1200, 970])
        self.assertTrue(all(r["kind"] == "transfer" for r in rows))
        for values in ("1,2", "-1,", ",-1", "0,0", ","):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "第 2 行"):
                self.parse(header + f"2024-10-01,{values},\n", mapping)

    def test_exact_cents_near_sqlite_integer_limit_with_low_context_precision(self) -> None:
        with localcontext() as context:
            context.prec = 3
            rows = self.parse("date,amount,account\n2024-02-29,92233720368547758.07,A\n"
                              "2024-02-29,-0.29,A\n")
        self.assertEqual([r["amount_minor"] for r in rows], [2**63 - 1, -29])

    def test_no_silent_rounding_or_malformed_amounts(self) -> None:
        for value in ("0", "-0.00", "", ".2", "2.", "0.001", "01,23", "1,000,01", "1234,567",
                      "+-5", "(20.10)", "NaN", "1e3", "∞", "1 200", "1_000", "EUR 12.00",
                      "92233720368547758.08", "-92233720368547758.08"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "第 2 行"):
                self.parse(f'date,amount,account\n2024-03-01,"{value}",A\n')

    def test_kind_and_sign_must_agree(self) -> None:
        for values in ("income,-1", "refund,-2", "expense,2", "other,3"):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "第 2 行"):
                self.parse(f"date,account,kind,amount\n2024-07-01,A,{values}\n")

    def test_fixed_fields_fill_empty_cells_but_do_not_hide_conflicts(self) -> None:
        mapping = {"currency": "EUR", "account": "A"}
        data = "account,currency,date,amount\n"
        rows = self.parse(data + ",,2024-07-01,-1\nA,eur,2024-07-01,-1\n", mapping)
        self.assertEqual([r["currency"] for r in rows], ["EUR", "EUR"])
        self.assertEqual([r["account"] for r in rows], ["A", "A"])
        for values in ("A,USD", "B,EUR", "A,EU", "A,123"):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "第 2 行"):
                self.parse(data + f"{values},2024-07-01,-1\n", mapping)
        with self.assertRaisesRegex(ValueError, "第 2 行"):
            self.parse(data + " ,eur,2024-07-01,-1\n")

    def test_incomplete_or_ambiguous_dates_are_refused(self) -> None:
        header = "date,account,amount\n"
        row = self.parse(header + "20241101,A,1", {"date_format": "%Y%m%d"})[0]
        self.assertEqual(row["date"], "2024-11-01")
        for when, fmt in (("2024-1-01", "%Y-%m-%d"), ("2023-02-29", "%Y-%m-%d"),
                          ("2024111", "%Y%m%d"), ("2024-08-11 24:01", "%Y-%m-%d %H:%M")):
            with self.subTest(when=when), self.assertRaisesRegex(ValueError, "第 2 行"):
                self.parse(header + f"{when},A,1", {"date_format": fmt})

    def test_header_and_mapping_fail_early(self) -> None:
        for data in ("", "date, amount ,amount,account", "date,amount,account,", "date,account",
                     "date,amount", "account,amount", "date,account,amount,debit,credit",
                     "date,account,credit", "date,account,amount,unused\x00"):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "第 1 行"):
                self.parse(data)
        for mapping in ({"columns": {"account": "amount"}}, {"columns": {"description": "missing"}},
                        {"columns": {"amount": "金额"}}, {"columns": {"kind": "date"}}):
            with self.subTest(mapping=mapping), self.assertRaisesRegex(ValueError, "第 1 行"):
                self.parse("date,account,amount\n2024-07-01,A,5\n", mapping)
        with self.assertRaisesRegex(ValueError, "没有交易"):
            self.parse("date,account,amount\n\n")

    def test_mapping_typos_and_incompatible_options_are_rejected(self) -> None:
        for mapping in ({"sign": 1}, {"columns": {"typo": "amount"}}, {"account": " "},
                        {"currency": "us"}, {"expense_positive": "false"}, {"columns": []},
                        {"columns": {"amount": None}}, {"columns": {"debit": "out"}},
                        {"columns": {"debit": "out", "credit": "in", "amount": "amt"}},
                        {"date_format": "%m/%d"}, {"date_format": "%Y-%m-%d %d"}):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                self.parse("date,account,amount\n2024-07-01,A,5\n", mapping)
        with self.assertRaisesRegex(ValueError, "第 1 行"):
            self.parse("date,account,debit,credit\n2024-07-01,A,1,\n", {"expense_positive": True})

    def test_one_bad_row_blocks_the_file_and_reports_its_line_without_row_data(self) -> None:
        first = 'date,amount,account,description\n2024-01-01,1,A,"first\nline"\n\n'
        for last in ('2024-01-02,foo,secret,bar', '2024-01-02,1,A,"secret',
                     '2024-01-02,1,A,secret,extra', '2024-01-02,1,secret',
                     '2024-01-02,1,A,secret\x00'):
            with self.subTest(last=last), self.assertRaisesRegex(ValueError, "第 5 行") as err:
                self.parse(first + last)
            self.assertNotIn("secret", str(err.exception))
        self.path.write_bytes(first.encode() + b"2024-01-02,1,A,\xff")
        with self.assertRaisesRegex(ValueError, "第 5 行.*UTF-8"):
            read_rows(self.path)

    def test_missing_file_and_overlong_fields_are_reported(self) -> None:
        with self.assertRaisesRegex(ValueError, "无法打开"):
            read_rows(self.path)
        # Python 的 csv 模块有单字段长度限制。测试只修改本进程的临时值。
        previous = csv.field_size_limit(80)
        self.addCleanup(csv.field_size_limit, previous)
        with self.assertRaisesRegex(ValueError, "第 2 行"):
            self.parse("date,amount,account\n2024-01-02,12," + "X" * 81)


if __name__ == "__main__":
    unittest.main()
