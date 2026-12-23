"""从虚构 PDF 字节运行银行解析器，覆盖正常数据、分页和无法确认的版式。"""

import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from ledger.banks import read_bank


def _statement(*pages: list[str]) -> bytes:
    """用 PDF 标准的简体中文字体和编码构造测试文档，不需要外部文件。"""
    kids = " ".join(f"{5 + 2*i} 0 R" for i in range(len(pages)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>",
        "<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light "
        "/Encoding /UniGB-UCS2-H /DescendantFonts [4 0 R] >>",
        "<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
        "/FontDescriptor << /Type /FontDescriptor /FontName /STSong-Light /Flags 6 /FontBBox [-25 -250 1000 880] "
        "/ItalicAngle 0 /Ascent 880 /Descent -250 /CapHeight 740 /StemV 80 >> "
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> >>",
    ]
    for page in pages:
        stream = "BT /F 9 Tf 30 750 Td 15 TL\n"
        for line in page:
            stream += f"<{line.encode('utf-16-be').hex()}> Tj T*\n"
        stream += "ET\n"
        objects += [
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 820 800] "
            f"/Resources << /Font << /F 3 0 R >> >> /Contents {len(objects)+2} 0 R >>",
            f"<< /Length {len(stream)} >>\nstream\n{stream}endstream",
        ]
    doc = "%PDF-1.4\n"
    offsets = "0000000000 65535 f \n"
    for index, obj in enumerate(objects, start=1):
        offsets += f"{len(doc):010} 00000 n \n"
        doc += f"{index} 0 obj\n{obj}\nendobj\n"
    size = len(objects) + 1
    return (f"{doc}xref\n0 {size}\n{offsets}trailer\n<< /Size {size} /Root 1 0 R >>\n"
            f"startxref\n{len(doc)}\n%%EOF\n").encode("ascii")


class BankTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "sample.pdf"

    def test_optional_dependency_error_is_actionable(self) -> None:
        with patch.dict(sys.modules, {"pdfplumber": None}), self.assertRaisesRegex(ValueError, "pip install"):
            read_bank(self.path)

    @unittest.skipUnless(find_spec("pdfplumber"), "需要安装 pdfplumber 才能提取 PDF 文件")
    def test_bocom_two_layouts_and_line_numbers(self) -> None:
        self.path = self.path.with_name("cmb.pdf")
        self.path.write_bytes(_statement([
            "交通银行个人客户交易清单", "序号 交易日期 交易时间 摘要 借贷 金额 余额",
            "1 2025-03-08 18:06:12 消费 D 13.80 1,987.60 蜜蜂花店|其他字段",
            "2 2025-03-08 18:06:17 退款 C 5.00 1,992.60 蜜蜂花店",
        ], [
            "交通银行个人客户交易清单", "交易日期 交易地点 交易类型",
            "2025-03-09 街角面包房 消费 D 32.00 1,960.60",
        ]))
        rows = read_bank(self.path)
        self.assertEqual([r["amount_minor"] for r in rows], [-1380, 500, -3200])
        self.assertEqual([r["kind"] for r in rows], ["expense", "refund", "expense"])
        self.assertEqual([r["time"] for r in rows], ["18:06:12", "18:06:17", ""])
        self.assertEqual([r["line"] for r in rows], [3, 4, 7])
        self.assertEqual(rows[0]["counterparty"], "蜜蜂花店")
        self.assertEqual(rows[2]["counterparty"], "街角面包房")
        self.assertEqual((rows[2]["page"], rows[2]["page_line"]), (2, 3))
        self.assertEqual(rows, read_bank(self.path, "bocom"))
        with self.assertRaisesRegex(ValueError, "不符"):
            read_bank(self.path, "cmb")

    @unittest.skipUnless(find_spec("pdfplumber"), "需要安装 pdfplumber 才能提取 PDF 文件")
    def test_cmb_amounts_and_wrapped_name(self) -> None:
        self.path.write_bytes(_statement([
            "招商银行交易流水", "日期 币种 金额 余额 交易摘要 对方",
            "2025-03-20 CNY +2,000.00 2,000.00 转入 示例发款",
            "2025-03-21 CNY -12.20 1,987.80 消费", "街角面包房",
            "2025-03-22 CNY 12.20 2,000.00 退款 街角面包房",
        ]))
        rows = read_bank(self.path)
        self.assertEqual([r["kind"] for r in rows], ["income", "expense", "refund"])
        self.assertEqual([r["balance_minor"] for r in rows], [200000, 198780, 200000])
        self.assertEqual(rows[1]["counterparty"], "街角面包房")
        self.assertEqual(rows[1]["source"], "cmb")
        self.assertEqual(rows[1]["amount_minor"], -1220)
        self.assertEqual(rows[2]["line"], 6)
        self.assertEqual(rows, read_bank(self.path, "cmb"))

    @unittest.skipUnless(find_spec("pdfplumber"), "需要安装 pdfplumber 才能提取 PDF 文件")
    def test_corrupt_pdf_and_image_only_page_rejected(self) -> None:
        self.path.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "无法读取"):
            read_bank(self.path)
        self.path.write_bytes(_statement(["交通银行", "2025-03-01 消费 D 1.00 0.00"], []))
        with self.assertRaisesRegex(ValueError, "空白页"):
            read_bank(self.path)

    def parse(self, *pages: str) -> list[dict]:
        with patch("ledger.banks._extract", return_value=list(pages)):
            return read_bank(self.path)

    def test_no_fabricated_time_and_no_adjacent_transactions_in_name(self) -> None:
        rows = self.parse("交通银行\n币种：人民币\n交易日期 交易地点\n"
                          "2025-03-09 境外取现 D 50.00 125.00\n"
                          "2025-03-09 取现手续费 D 3.00 122.00\n"
                          "2025-03-09 微信转账 消费 D 3.00 119.00\n第 1 页")
        self.assertEqual([r["counterparty"] for r in rows], ["", "", "微信转账"])
        self.assertEqual([r["kind"] for r in rows], ["transfer", "expense", "expense"])
        self.assertEqual([r["time"] for r in rows], ["", "", ""])
        self.assertNotEqual(rows[1]["external_id"], rows[2]["external_id"])
        self.assertEqual(rows[1]["external_id"],
                         self.parse("交通银行\n2025-03-09 取现手续费 D 3.00 122.00")[0]["external_id"])

    def test_wrapped_bocom_and_explicit_cmb_currency(self) -> None:
        row = self.parse("交通银行\n交易日期 交易地点\n示例书店\n"
                         "2025-03-09 消费 D 8.00 15.00\n西门分店\n第 1 页")[0]
        self.assertEqual(row["counterparty"], "示例书店 西门分店")
        row = self.parse("招商银行交易清单\n2025-03-09 HKD -12.00 -3.00 消费 外币示例")[0]
        self.assertEqual(row["currency"], "HKD")
        self.assertEqual((row["amount_minor"], row["balance_minor"]), (-1200, -300))

    def test_missing_or_inconsistent_bank(self) -> None:
        for pages in [
            ("示例银行\n2025-03-09 CNY 21.00 21.00 转入",),
            ("交通银行",),
            ("招商银行\n2025-03-09 CNY 1.00 1.00 转入", "交通银行\n2025-03-09 消费 D 1.00 0.00"),
            ("交通银行\n币种：美元\n2025-03-09 消费 D 1.00 0.00",),
        ]:
            with self.subTest(pages=pages), self.assertRaises(ValueError):
                self.parse(*pages)

    def test_malformed_transaction_rejects_whole_document(self) -> None:
        for invalid in (
            "2025-02-29 消费 D 20.00 80.00", "2025-01-09 消费 ? 20.00 80.00",
            "2025-01-09 消费 D 2,0.00 80.00", "2025-01-09 消费 D 0.00 100.00",
            "2 2025-01-09 25:10:00 消费 D 20.00 80.00",
            "2 2025-01-09 21:10:00 消费 D 20.00 80.009",
        ):
            with self.subTest(line=invalid), self.assertRaisesRegex(ValueError, "第 3 行"):
                self.parse("交通银行\n2025-01-01 银行 C 100.00 100.00\n" + invalid)
        with self.assertRaisesRegex(ValueError, "第 2 页第 1 行"):
            self.parse("招商银行\n2025-03-09 CNY 1.00 1.00 转入", "2025-03-10 CNY 1.000 2.00 转入")


if __name__ == "__main__":
    unittest.main()
