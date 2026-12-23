"""只接收可回查原文件的结构化草稿。尚未解决的判断不会写入账本。"""

import json
import re
from pathlib import Path

from .core import _required, validate_day


def _unique(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"草稿 JSON 有重复字段 {key}")
        result[key] = value
    return result


def read_extraction(path: Path, digest: str) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(data, dict) or set(data) != {"version", "sha256", "account", "currency", "questions", "records"}:
        raise ValueError("草稿字段须符合 extraction.schema.json")
    if type(data["version"]) is not int or data["version"] != 1 or data["sha256"] != digest:
        raise ValueError("草稿版本或原件校验值不符，拒绝入账")
    if data["questions"] != []:
        raise ValueError("草稿仍有未解决的问题，核实后再入账")
    account = _required(data["account"], "账户")
    if not isinstance(data["currency"], str) or not re.fullmatch("[A-Z]{3}", data["currency"]):
        raise ValueError("草稿币种须为三个大写英文字母")
    if not isinstance(data["records"], list) or not data["records"]:
        raise ValueError("草稿没有交易")
    required = {"date", "amount_minor", "kind", "description", "locator"}
    rows, locators = [], set()
    for i, item in enumerate(data["records"], 1):
        if (not isinstance(item, dict) or not required <= item.keys()
                or item.keys() - required - {"external_id", "category"}):
            raise ValueError(f"草稿第 {i} 笔字段不符")
        amount = item["amount_minor"]
        if type(amount) is not int or not 0 < abs(amount) < 2**63:
            raise ValueError("草稿金额须为非零整数分")
        if item["kind"] not in ("income", "expense", "transfer", "refund"):
            raise ValueError("草稿交易性质无效")
        locator = _required(item["locator"], "原件位置")
        if locator in locators:
            raise ValueError("原件位置重复，须逐笔定位")
        locators.add(locator)
        rows.append({"date": validate_day(_required(item["date"], "交易日期")), "currency": data["currency"],
                     "account": account, "amount_minor": amount, "source": "extracted", "line": i,
                     "locator": locator, "kind": item["kind"], "description": _required(item["description"], "摘要"),
                     "category": _required(item.get("category", "未分类"), "分类"),
                     "external_id": _required(item["external_id"], "单号") if "external_id" in item else ""})
    return rows
