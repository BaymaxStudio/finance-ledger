# 代付、回款与双向结算

每个账本从本人视角记录。对方使用稳定的别名，同一别名下的往来可以一起结算。金额用账本币种的主单位填写，精确到分。没有预设的人员名单和分摊比例。

- 本人付款时，用 `claim` 记录每个人应当承担的金额。登记后立即调整本人的支出份额，未收到的钱不会增加现金流。
- 对方付款时，用 `owe` 登记本人欠款，在实际偿还或冲抵时计入本人支出。
- 收回垫款用 `receive` 关联实际到账记录。月报把这笔现金流单列为往来回款，收入和商户退款均不增加。

## 虚构示例

从空的演示账本开始。实际账本中请先用 `list` 查编号，已有流水直接关联，避免重复补录。

```bash
python3 -m ledger --db private/share.sqlite3 init --currency CNY
python3 -m ledger --db private/share.sqlite3 add 2025-04-01 零钱 -100 材料费 --category 活动
python3 -m ledger --db private/share.sqlite3 claim a --txn-id 1 --debtor 甲 --amount 40 --reason "甲承担材料费"
python3 -m ledger --db private/share.sqlite3 claim b --txn-id 1 --debtor 乙 --amount 20 --reason "乙承担材料费"
python3 -m ledger --db private/share.sqlite3 claims
```

本人支付了 100 元，甲应付 40 元，乙应付 20 元。此时本人承担 40 元，现金流为 −100 元，未收 60 元。每个往来单都有独立编号，如 `a`、`b`。

假设甲另替本人垫付了 18 元。双方同意先冲抵 10 元，随后甲转来 30 元，本人再转给甲 8 元。

```bash
python3 -m ledger --db private/share.sqlite3 owe c --date 2025-04-02 --creditor 甲 --amount 18 --reason "甲垫付本人材料费"
python3 -m ledger --db private/share.sqlite3 offset x --claim a --against c --amount 10 --reason "双方确认冲抵"
python3 -m ledger --db private/share.sqlite3 add 2025-04-03 零钱 30 甲还款
python3 -m ledger --db private/share.sqlite3 receive y --claim a --txn-id 2 --reason "收到甲的余额"
python3 -m ledger --db private/share.sqlite3 add 2025-04-04 零钱 -8 还给甲 --category 活动
python3 -m ledger --db private/share.sqlite3 repay z --claim c --txn-id 3 --reason "偿还剩余材料费"
python3 -m ledger --db private/share.sqlite3 settlement 甲
python3 -m ledger --db private/share.sqlite3 review 2025-04
```

甲的应收和应付都已结清。乙还有 20 元未付。本人承担共 58 元，净现金流为 −78 元。冲抵没有创建现金流水，10 元按原支出的日期和类别计入本人份额。如需严格区分每笔支出的发生月份或类别，请分别关联真实收付款。

## 分摊和部分收款

- 同一笔支出可登记多位对方。各方承担总额不能超过扣除商户退款后的支出。若已经手填过本人份额，登记应收时保留原份额上限，避免重复扣减。冲抵金额再加回本人份额。
- 请先核对并关联独立退款，再登记应收。例如 3 月支付 100 元，4 月商户退 20 元，其中本人分得 12 元。若甲最终承担 30 元，本人合计承担 50 元。3 月原单计入本人 62 元，4 月按到账日期扣除 12 元。已有往来单时，修改退款关联须先撤销相关往来。
- 同一张应收单可分多次到账。一笔到账也可分配至多张应收单。例如一笔 30 元回款要分两次匹配，第一次在 `receive` 中指定 `--amount 20`，第二次省略金额，使用该笔流水剩下的 10 元。
- 从首次匹配开始，整笔到账都按回款处理。`claims` 会提示未分配部分。若同一笔入账还包含收入，请先分清两部分，避免误把收入列为回款。
- 每笔 `repay` 必须全额关联一张应付单，允许多笔付款偿还同一张单。转出记录会改为本人承担的实际支出。已有支出沿用原金额，不重复计入。
- 往来款需要有效的交易凭证，收款或付款日期不能早于所关联的往来单。已排除或作废的记录不能使用。

## 核对差异与撤销

`claims --party 乙` 只看乙的往来。`settlement 乙` 显示未收、未付和净应收。净值为负表示本人还需要支付，零净额也可能仍有尚未逐笔冲抵的两项债务。

例如账上显示乙还欠 20 元，乙确认只欠 18 元。可用 `settlement-note 乙 --expected 18 --reason "另有两元折让待核对"` 记录差异。说明只对当前凭证组合生效，不会自动结清欠款、改动原始交易或抹去差额。后续更换凭证时系统会提示重新核对。

`void-payment y --reason "关联错了"` 撤销的是付款关联，保留原交易。最后一条关联撤销后，收付款恢复为关联前的性质。冲抵同样用 `void-payment` 撤销。待往来单上没有有效收付款或冲抵后，可用 `cancel a --reason "分摊金额填错"` 取消该单。取消后重新登记请用新编号。

用 `python3 -m ledger --db private/share.sqlite3 --json claims --all` 查看全部记录、原始理由、取消和撤销说明。
