"""只在新建的临时账本里运行虚构样例。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import core
from .storage import connect, initialize

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def run_demo() -> dict:
    with TemporaryDirectory(prefix="ledger-example-") as directory:
        path = Path(directory) / "demo.sqlite3"
        month = "2024-04"
        initialize(path, "CNY")
        with connect(path, write=True) as db:
            core.import_csv(db, EXAMPLES / "wallet.csv")
            mapping = json.loads((EXAMPLES / "bank-mapping.json").read_text(encoding="utf-8"))
            rules = json.loads((EXAMPLES / "categories.json").read_text(encoding="utf-8"))
            core.import_csv(db, EXAMPLES / "bank.csv", mapping, rules)
            before = core.review(db, month)
            pairs = core.possible_pairs(db, month)
            if len(pairs) != 1:
                raise ValueError("示例须恰好有一组待核对记录")
            keep, duplicate = pairs[0]["left_id"], pairs[0]["right_id"]
            core.decide_pair(db, duplicate, keep, "小票与付款记录显示银行卡为钱包扣款来源")
            full = core.review(db, month)
            core.adjust(db, keep, "按各自点餐金额分摊", share_minor=7800)
            meal = core.get_entry(db, keep)
            core.set_budget(db, month, 250000)
            final = core.review(db, month)
            core.validate(db)
        return {"before": before, "deduplicated": full, "summary": final, "currency": "CNY",
                "meal_minor": abs(meal["amount_minor"]), "share_minor": meal["share_minor"]}
