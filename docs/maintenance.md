# 账单覆盖、缺口与余额核对

如果某天没有消费记录，可能是当天没花钱，也可能是当天的账单还没拿到。生活费日均值只使用自己已核实的完整日期。月报仍然展示所有已录入的有效记录。

## 确定要核查的来源

先用 `sources` 查看观察到的来源和日期范围。最早和最晚的交易日期只表示发现了交易，不能证明中间资料齐全。

```bash
python3 -m ledger sources
python3 -m ledger sources --source wechat --source bocom --reason "本期使用这两种渠道"
python3 -m ledger coverage --source wechat --start 2025-04-01 --end 2025-04-30 --complete --reason "已核对整月导出"
python3 -m ledger coverage --source bocom --start 2025-04-01 --end 2025-04-30 --complete --gap 2025-04-08 --reason "除八日外均已核对"
python3 -m ledger coverage
python3 -m ledger todo --start 2025-04-01 --end 2025-04-30
python3 -m ledger daily --start 2025-04-01 --end 2025-04-30
```

示例中，两种来源均确认完整的日期共 29 天。4 月 8 日的支出和这一天都不参与日均计算。如果某个完整日没有支出，当天以零计入。区间包含起止日，两个分开的区间之间不会自动补齐。

- 来源可选 `wechat`、`alipay`、`bocom`、`cmb`、`octopus`、`csv`、`extracted` 和 `manual`。每次用 `sources --source` 设置整组必需来源，后一次配置替换前一次。未设置时采用全部已导入的来源和有覆盖声明的来源。仅手工记账时，可直接为 `manual` 登记覆盖。
- 只有加上 `--complete` 才算完整。登记时请核实该来源下的全部账户。`--gap` 可以重复传入多个缺日。遗漏一段时间时，也可以用下一节的 `gap` 单独登记。
- `todo` 列出未确认过完整区间的来源、待补缺口、疑似重复交易对数和未处理的导入问题数。附上起止日期，可列出各渠道在这段时间内的未确认区间。
- `daily` 用声明的来源确定样本日期，再汇总当天所有有效交易的本人支出份额，扣除本人退款份额。已关联的退款沿用原消费的用途和分类。用 `treatment` 标记的可选支出和确定支出不参加计算。未标记的支出默认参加，可重复传入 `--exclude-category` 排除指定分类。没有共同完整日期时不计算日均。
- 加上全局参数 `--json` 可以查看实际纳入的日期区间、交易编号和精确到分的结果。核对资料覆盖之外，还要自行检查分类、未解决的导入问题和重复交易。

## 登记和解决缺口

```bash
python3 -m ledger gap --key slip --message "少一张回单" --reason "尚未找到"
python3 -m ledger scope --key slip --source bocom --start 2025-04-09 --end 2025-04-10 --reason "查到回单日期"
python3 -m ledger gap
python3 -m ledger resolve --key slip --reason "已补录并对照原件"
python3 -m ledger gap --all
```

缺口的标识由使用者指定。`coverage --gap` 生成的缺口也会显示在 `gap` 清单中，可以用清单上的标识单独解决。来源和时间都明确时，可以在新增缺口时直接填写 `--source`、`--start`、`--end`。

尚未注明日期的缺口会阻止对应来源进入完整样本。来源也未明确时，所有来源暂时都不能确认完整。与其他声明重叠的未解决缺口仍然有效。错误解决时用 `reopen-gap --key slip --reason "账单还有缺页"` 重新打开。每次变更都会保存理由。

## 用日终余额核对账户

```bash
python3 -m ledger balance 2025-04-01 卡片A 3000
python3 -m ledger balance 2025-04-30 卡片A 2750
python3 -m ledger reconcile --account 卡片A
```

默认取最近两个不同日期的余额，同日多条使用最后一次。也可以用 `--start`、`--end` 选择有快照的两个日期。不指定账户时会列出全部有快照的账户。

期初日终余额加上次日至期末日终的实际资金变化，得到期末推算余额。资金变化使用账本币种，包含转账和收到的垫款回款，支出按实际付出的全额核对，原单上已登记的退款会加回。重复项与作废项不计。差额等于实际期末余额减去推算余额。

资金账户不明确的钱包流水会单独列出，不会猜测是哪张卡付款。如果有疑似重复、导入问题、来源未确认完整、资金账户未知或没有可核对的交易，即便金额相等也会提示资料仍需核实。余额相等不能排除多笔误差互相抵消。
