# 从陌生版式提取结构化草稿

适用于现有解析器未覆盖的原件，例如能读清的收据、图片或其他银行格式。模型负责看懂列名、日期、扣款方向、币种、分页和交易状态。能使用已知格式解析器时优先用它。仅有模糊图像或无法访问的附件时，不编造交易。

1. 用 `python3 "$SKILL/scripts/book.py" fingerprint 原件` 计算 SHA-256。把原件保留在私人目录中。
2. 每份原件写一份 UTF-8 JSON，按[结构定义](extraction.schema.json)填入已核实内容。金额单位为整数分。按原始顺序逐笔填写，每笔用唯一的 `locator` 标出页码和行号或画面位置。下例为虚构数据，校验值需换为实际命令的输出。

```json
{
  "version": 1,
  "sha256": "使用原件的校验值",
  "account": "示例卡",
  "currency": "CNY",
  "questions": [],
  "records": [
    {"date": "2025-04-03", "locator": "第 1 页第 5 行", "description": "示例书店", "amount_minor": -4280, "kind": "expense"}
  ]
}
```

3. `expense` 支出为负，`income` 收入和 `refund` 退款为正，`transfer` 转账保留原方向。原件无交易号时省略 `external_id`。不把总计行或余额当交易。金额、方向、账户或关键字段未确认时把问题放进 `questions`，停止该份入账，集中询问。入账结构要求该列表为空。
4. 对照原件笔数、总额和逐笔来源。运行 `python3 "$SKILL/scripts/book.py" --db "$BOOK" --json import 原件 --extracted 草稿.json --dry-run`。校验值只能证明草稿对应哪份原件，无法证明理解正确。核对无误且用户要求入账时再去掉试算参数。草稿与原件同样敏感。
