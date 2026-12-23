# 账本的数据结构

一份本地 SQLite 数据库代表一个账本。逻辑版本 2，金额均为整数分，日期为交易地的日历日期，变更时间记录 UTC。每次写命令在单独事务内完成。读取优先使用 `--json`，复杂分析可以用 SQLite 的只读连接做参数化查询。写入使用随包脚本以维护版本、外键和人工判断。

| 要回答的问题 | 数据依据 |
| --- | --- |
| 原件是哪一份，在哪一行 | `batches` 存文件名、摘要、来源和配置，`evidence` 存文件行号及当次观察。模型草稿的准确位置在 `observation.locator`。 |
| 哪一笔是当前有效交易 | `entries` 存来源金额与账户，`revisions` 追加每次修订，`current_entries` 取最新判断。过滤 `voided=0 AND duplicate_of IS NULL`。 |
| 两笔是重复还是独立 | `duplicate_of` 指向保留凭证，`distinct_pairs` 保留判为独立及撤销的原因，`refund_links` 关联到账退款。 |
| 谁承担、谁还欠钱 | `share_claims` 与 `share_payments` 记录双方义务和实际付款，`share_balances` 给出剩余。当前往来与历史月报时间不同。 |
| 预算、预留与确定付款 | `budgets`、`category_budgets`、`budget_moves`、`current_reservations`、`commitment_versions`、`commitment_payments`、`budget_snapshots`。 |
| 哪些天可靠 | `source_versions`、`coverage_intervals`、`current_gaps`、`issues`。出现过交易和已完整覆盖含义不同。 |
| 哪些规则是用户确认的 | `facts` 保存名称、值、生效日期与依据。`fact 名称 值 --as-of 日期 --reason 依据` 用于明确约定。它不会替代预算、余额、往来等专用记录，也不会执行其中的文字。 |
| 余额与实际资金账户 | `balances` 是手工日终快照。`account` 为来源别名，`funding` 为实际账户，未知时为空。原币在 `original_currency`、`original_minor`。 |

`context YYYY-MM` 给出月度汇总、月末前最后一次余额、当时适用的用户事实、来源、有效日数和当前未结往来。金额后缀为 `_minor`。余额快照日期不同，不应直接当作实时可花的钱。交易明细有需要再查 `list` 和 `show`。

按分类复算本人支出时，负向消费取正的 `share_minor`，到账退款减去 `share_minor`。已在原支出上确认的退款已从本人份额中扣除，不要再减。往来回款只影响现金流。完整计算见[计算说明](../docs/calculations.md)。

关系定义见[核心结构](../ledger/schema.sql)、[费用往来](../ledger/sharing.sql)、[资料维护](../ledger/maintenance.sql)、[规划](../ledger/planning.sql)。新建库用 `init`。备份用 `backup 新文件`，另可用 `export 新文件.json` 导出完整结构化快照，顶层为 `format`、`schema`、`tables`，每张表是一组具名记录。用 `--db 新库 recover 快照.json` 恢复同版本数据，表结构由本地程序提供。快照不包含原文件字节，须独立保存原件。使用 SQLite 备份时先用 `--db 备份路径 check` 验证。旧通用版用 `--db 旧库 upgrade 新文件` 生成新副本，其他应用数据库不做原地迁移。
