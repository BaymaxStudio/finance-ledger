# 预算与付款计划

下面的虚构示例按顺序在独立空账本中运行。所有金额参数用主单位，输出中的 `_minor` 用分。可在子命令前加 `--json` 取得明细。

## 记录已经确定的付款

```bash
BOOK=private/planning-example.sqlite3
python3 -m ledger --db "$BOOK" init --currency CNY
python3 -m ledger --db "$BOOK" budget 2025-04 500
python3 -m ledger --db "$BOOK" budget 2025-05 300
python3 -m ledger --db "$BOOK" commitment 课程 200 --due 2025-04-30 --account 卡 --reason "分两次缴费"
python3 -m ledger --db "$BOOK" add 2025-04-03 卡 -80 首付款 --category 学习
python3 -m ledger --db "$BOOK" paid 课程 --txn-id 1 --reason "已缴首款"
python3 -m ledger --db "$BOOK" adjust-commitment 课程 180 --reason "收到减免通知"
python3 -m ledger --db "$BOOK" commitments --through 2025-04-30
```

应付总额调为 180，已经支付 80，未付 100。按付款账户核对时可用账单账户或已识别的扣款账户别名。省略 `--account` 则不限定账户。名称须唯一，分月付款可在名称中带上月份。到期清单包括尚未结清的早期款项，`--all` 另列已付清或取消的项目。

- `paid` 关联实际支出或负数转账，按已扣除退款的实际付款金额计算，允许多笔分期。不会另造一笔支出。月度预算仍按本人净支出统计。
- `undo-paid 课程 --txn-id 1 --reason "关联错误"` 解除关联，保留原流水。更正、作废或排除付款凭证前先解除关联。
- 已用于往来分摊或结算的流水不能再用作应付款凭证或核销预留，反过来也一样。
- `cancel-commitment 课程 --reason "后续课程取消"` 只取消未付余款，历史付款仍保留。已取消名称不会被重新使用。

## 调剂、预留与分类

```bash
python3 -m ledger --db "$BOOK" category-budget 2025-04 学习 200 --reason "本月学习支出计划"
python3 -m ledger --db "$BOOK" reserve 图书 2025-04 50 --reason "预计购书"
python3 -m ledger --db "$BOOK" move-budget 2025-04 2025-05 60 --rollover --reason "下月再购买其他用品"
python3 -m ledger --db "$BOOK" budget-status 2025-04
python3 -m ledger --db "$BOOK" snapshot 初次核算 2025-04 --reason "购书前"
python3 -m ledger --db "$BOOK" add 2025-04-06 卡 -35 购书 --category 学习
python3 -m ledger --db "$BOOK" use-reservation 1 --txn-id 2 --reason "书已买到"
python3 -m ledger --db "$BOOK" treatment 2 discretionary --reason "按需购书"
python3 -m ledger --db "$BOOK" feedback 2 --used partly --score 4 --note "读完前三章" --reason "使用回顾"
python3 -m ledger --db "$BOOK" budget-status 2025-04
python3 -m ledger --db "$BOOK" explain 初次核算
```

调剂后四月预算为 440，五月为 360。购书前四月的可用额度是 440 − 80 − 50 = 310。购书后已用 115，预留已核销，可用 325，增加 15。分类预算只单独比较该类支出，不重复扣钱。

- 月报的预算剩余只减本人净支出。`budget-status` 还扣除有效预留，确定应付款只有实际发生支出才进入月报。为避免重复扣减，同一计划只登记为确定应付款或预留中的一种。
- `move-budget` 同时写入两个月的新限额并保留调剂历史。调出不能超过预算和扣除预留后的可用额。`--rollover` 只允许转到后续月份。再次使用 `budget` 会把当月限额改为给定的总数。
- 不再购买时用 `release 1 --reason "取消购买"`。误核销或误释放时用 `reopen-reservation 1 --reason "恢复预留"`，再核对实际消费。一个预留用一笔同月消费核销，不要求实际金额等于预留金额。
- `treatment` 的 `recurring`、`discretionary`、`commitment` 分别标记经常性、可选或确定支出，只汇总主动标记的支出份额，不改变月报。`feedback` 可填 `yes`、`partly` 或 `no` 和 1 至 5 分评价。用 `--json budget-status 2025-04` 查看最新评价和调剂原因。
- `snapshot` 保存当月预算、预留、统计和交易状态。名称不能重复。`explain` 对比当前数据，或用 `--after 另一名称` 对比同月两份记录。差额由预算、本人净支出和预留三项变化解释。

## 试算新增购买和持续费用

```bash
python3 -m ledger --db "$BOOK" afford 120 --ongoing 10 --available 1000 --reserve 100 --daily 5 --start 2025-04-06 --through 2025-05-06
```

输入可用余额 1,000。试算期首尾都计入，31 天另扣日常费用 155、额外保留 100 和到期未付 100。购买前剩余 645。首次购买 120，购买日和一个月后各扣 10，购买后剩余 505。

试算使用当前已登记的付款状态。起止日期限定计划范围，不回放历史账本。期间涉及月份的有效预留会全额扣除，逾期未付款也会扣除。日常费用、额外保留和新增购买需排除已单独列入的支出。月度对比只看新增购买对该月预算的影响。试算不写账、不会自动推断未来收入、固定生活费或风险阈值。

多项费用可存为本地 `private/cart.json`。

```json
[
  {"name":"已购图书","txn_id":2},
  {"name":"设备","amount":"120.00","pay_date":"2025-04-08"},
  {"name":"课程材料","amount":"30","ongoing":{"amount":"6","frequency":"weekly","start_date":"2025-04-12","end_date":"2025-04-30"}}
]
```

```bash
python3 -m ledger --db "$BOOK" --json cart private/cart.json --available 1000 --start 2025-04-06 --through 2025-05-06
```

已购交易仅列出本人份额。新增项目计入设备费 120、材料费 30 和三次 6，合计 168。持续费用可选 `once`、`weekly`、`monthly`、`yearly`，默认为每月。缺少对应日期的月份使用月末，下个月恢复原日期。
