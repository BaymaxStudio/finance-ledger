"""用虚构导出文件核实钱包账单的格式、方向、精度和来源定位。"""

import csv
import importlib.util
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from ledger.wallets import detect_csv, read_wallet


ALIPAY = ["交易时间", "交易分类", "交易对方", "商品说明", "收/支", "金额",
          "收/付款方式", "交易状态", "交易订单号", "商家订单号", "备注"]
WECHAT = ["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号"]
OCTOPUS = ["日期", "时间", "方向", "商户", "金额HKD", "类别"]
PURCHASE = ["2024-02-29 09:08:07", "餐饮", "示例食堂", "面,茶\n饮品", "支出",
            "1,020.39", "示例钱包", "交易成功", "00014\t", "商城一", ""]


class WalletTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sample.csv"

    def csv(self, *rows: list, encoding: str = "utf-8-sig") -> Path:
        with self.path.open("w", newline="", encoding=encoding) as output:
            csv.writer(output).writerows(rows)
        return self.path

    def xlsx(self, *rows: list) -> Path:
        from openpyxl import Workbook

        book = Workbook()
        path = self.path.with_suffix(".xlsx")
        try:
            for row in rows:
                book.active.append(row)
            book.save(path)
        finally:
            book.close()
        return path

    def test_alipay_encodings_multiline_and_summary(self) -> None:
        credit = [*PURCHASE[:3], "找零", "收入", "0.02", "余额", "已到账", "A02", "", ""]
        for encoding in ("utf-8", "utf-8-sig", "gb18030"):
            with self.subTest(encoding=encoding):
                path = self.csv(["平台导出"], [], ALIPAY, PURCHASE, credit, ["共2笔"], encoding=encoding)
                self.assertEqual(detect_csv(path), "alipay")
                a, b = read_wallet(path, "alipay")
                self.assertEqual((a["line"], b["line"]), (4, 6))
                self.assertEqual((a["date"], a["time"]), ("2024-02-29", "09:08:07"))
                self.assertEqual((a["amount_minor"], b["amount_minor"]), (-102039, 2))
                self.assertEqual((a["kind"], b["kind"]), ("expense", "income"))
                self.assertEqual((a["category"], a["payment_method"], a["external_id"]),
                                 ("餐饮", "示例钱包", "00014"))
                self.assertEqual(a["description"], "示例食堂 面,茶\n饮品")
                self.assertFalse(a["ignored"])

    def test_original_purchase_status_and_separate_refunds(self) -> None:
        for status, expected, issue in [
            ("已全额退款", 102039, False), ("全额退回", 102039, False),
            ("部分退款（退款金额：5.10元）", 510, False), ("已退款(￥3.02)", 302, False),
            ("部分退款", 0, True), ("部分退款（退款金额：1050.00元）", 0, True),
            ("退款处理中（退款金额：12.00元）", 0, True),
        ]:
            with self.subTest(status=status):
                out = [*PURCHASE[:7], status, *PURCHASE[8:]]
                refund = [PURCHASE[0], "退款", "示例食堂", "原路退回", "不计收支",
                          "5.10", "余额", "退款成功", "r01", "", ""]
                a, b = read_wallet(self.csv(ALIPAY, out, refund), "alipay")
                self.assertEqual((a["amount_minor"], a["refund_minor"]), (-102039, expected))
                self.assertEqual((a["status"], bool(a["issue"])), (status, issue))
                self.assertEqual((b["kind"], b["amount_minor"], b["refund_minor"]), ("refund", 510, 0))

    def test_missing_ids_failed_payments_and_neutral_rows(self) -> None:
        cancelled = [*PURCHASE[:7], "交易关闭", "/", "", ""]
        transfer = [*PURCHASE[:4], "不计收支", *PURCHASE[5:]]
        a, b = read_wallet(self.csv(ALIPAY, cancelled, transfer), "alipay")
        self.assertTrue(a["ignored"])
        self.assertEqual((a["external_id"], a["refund_minor"], a["amount_minor"]), ("", 0, -102039))
        self.assertIn("单号", a["issue"])
        self.assertEqual(b["kind"], "transfer")
        self.assertIn("转账", b["issue"])

    def test_invalid_header_datetime_direction_or_amount_stops_import(self) -> None:
        for index, value in [(0, "2023-02-29 09:08:07"), (4, "未知"), (5, "1.236"),
                             (5, "NaN"), (5, "-5"), (5, "0"), (5, "0,00")]:
            broken = PURCHASE.copy()
            broken[index] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "第 4 行"):
                read_wallet(self.csv(ALIPAY, PURCHASE, broken), "alipay")
        for rows, error in [([ALIPAY], "没有交易"), ([PURCHASE], "表头"),
                            ([ALIPAY[:-3]], "缺少"), ([ALIPAY + ["交易状态"]], "重复"),
                            ([ALIPAY, PURCHASE[:-3]], "交易字段不完整")]:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                read_wallet(self.csv(*rows), "alipay")

    def test_octopus_native_amount_sign_and_time(self) -> None:
        path = self.csv(OCTOPUS, ["2025-01-15", "08:15", "-", "示例车站", "8.30", "出行"],
                        ["2025-01-15", "09:00:33", "+", "便利店", "100", "增值"],
                        ["2025-01-16", "09:34", "+", "示例车站", "1.10", "退款"])
        self.assertEqual(detect_csv(path), "octopus")
        rows = read_wallet(path, "octopus")
        self.assertEqual([r["amount_minor"] for r in rows], [-830, 10000, 110])
        self.assertEqual([r["kind"] for r in rows], ["expense", "transfer", "refund"])
        self.assertEqual([r["time"] for r in rows], ["08:15:00", "09:00:33", "09:34:00"])
        self.assertEqual((rows[0]["currency"], rows[0]["category"], rows[0]["external_id"]),
                         ("HKD", "出行", ""))
        with self.assertRaisesRegex(ValueError, "第 2 行"):
            read_wallet(self.csv(OCTOPUS, ["2025-01-01", "12:00", "?", "车站", "8", "车票"]), "octopus")

    def test_custom_csv_does_not_assume_a_wallet(self) -> None:
        self.assertEqual(detect_csv(self.csv(["date", "account", "amount"])), "csv")
        self.assertEqual(detect_csv(self.csv(["交易时间", "金额", "说明"])), "csv")
        with self.assertRaisesRegex(ValueError, "来源"):
            read_wallet(self.path, "unknown")

    def test_optional_reader_unavailable(self) -> None:
        with patch.dict(sys.modules, {"openpyxl": None}):
            with self.assertRaisesRegex(ValueError, "pip install openpyxl"):
                read_wallet(self.path, "wechat")
            self.assertEqual(read_wallet(self.csv(ALIPAY, PURCHASE), "alipay")[0]["category"], "餐饮")

    @unittest.skipUnless(importlib.util.find_spec("openpyxl"), "微信 XLSX 依赖 openpyxl")
    def test_real_xlsx_preserves_excel_dates_refunds_and_text_ids(self) -> None:
        path = self.xlsx(["虚构示例"], [], WECHAT,
                         [datetime(2025, 1, 2, 13, 30, 4), "商户消费", "示例店", "早餐", "支出",
                          "￥12.00", "零钱", "支付成功", "00002"],
                         ["2025-01-03 14:05:00", "商户消费-退款", "示例店", "退款", "/",
                          0.50, "零钱", "已退款", "W03"],
                         ["2025-01-05 13:00:00", "红包", "示例对方", "/", "支出", 9,
                          "零钱", "支付失败", 10**17])
        a, b, c = read_wallet(path, "wechat")
        self.assertEqual((a["line"], a["date"], a["time"], a["currency"], a["category"]),
                         (4, "2025-01-02", "13:30:04", "CNY", "未分类"))
        self.assertEqual((a["amount_minor"], a["external_id"]), (-1200, "00002"))
        self.assertEqual((b["amount_minor"], b["kind"]), (50, "refund"))
        self.assertEqual((c["external_id"], c["ignored"]), ("", True))
        self.assertIn("单号", c["issue"])

    @unittest.skipUnless(importlib.util.find_spec("openpyxl"), "微信 XLSX 依赖 openpyxl")
    def test_bad_xlsx_and_bad_sheet_fail_clearly(self) -> None:
        with self.assertRaisesRegex(ValueError, "微信 XLSX"):
            read_wallet(self.csv(ALIPAY), "wechat")
        with self.assertRaisesRegex(ValueError, "缺少微信字段"):
            read_wallet(self.xlsx(WECHAT[:-2]), "wechat")
        with self.assertRaisesRegex(ValueError, "第 3 行"):
            read_wallet(self.xlsx(WECHAT, PURCHASE[:9], ["意外内容"]), "wechat")


if __name__ == "__main__":
    unittest.main()
