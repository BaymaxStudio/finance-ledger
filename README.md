# Finance Ledger · 个人账本 Skill

把原始账单交给模型，按需要问收入、实际开销、垫付和预算。核算记录保存在自己的 SQLite 文件中，下次换一个会话也能查回每笔判断的依据。

> 用 $finance-ledger 核对这几份账单。先试算，列出重复、退款和无法判断的转账，暂时不要入账。

> 结合我的账本复盘四月。把本人承担的开销和替别人垫的钱分开，看看预算还剩多少，哪些日期的资料不全。

## 使用方式

将解压后的 `finance-ledger` 文件夹作为一个完整的 Skill 放入本机的 Skill 目录，例如 `~/.codex/skills/finance-ledger/`。入口为 [SKILL.md](SKILL.md)。把原始文件和私人账本保存在另一个目录，首次使用时说明账本位置和币种。

本地运行需要 Python 3.10 或更高版本及 SQLite。需要直接读取微信 XLSX、银行 PDF 时，在运行脚本的 Python 环境中执行 `python3 -m pip install -r requirements.txt`。仅使用 CSV、结构化草稿、已有账本和虚构演示时可只用标准库。数据处理脚本不联网。交给模型阅读的内容会进入当前模型会话，使用前请按需选择提供的资料。

| 资料或问题 | 处理方式 |
| --- | --- |
| 微信支付 XLSX、支付宝 CSV、八达通明细 CSV | [读取原始表头、交易状态与付款方式](docs/wallets.md) |
| 交通银行两种个人交易清单、招商银行交易流水 | [直接读取有文字层的 PDF，保留页码与行号](docs/banks.md) |
| 自定义 CSV、付款账户、汇率和批量试算 | [导入与核对](references/intake.md) |
| 其他银行格式、收据和截图 | 模型按[结构化草稿](references/extraction.md)提取，核实金额和位置后入账 |
| 分摊、代付回款、双向冲抵 | [关联应收、应付和实际到账](docs/sharing.md) |
| 每月预算、预留、分期付款、持续费用 | [规划与购买试算](docs/planning.md) |
| 哪些日期缺资料、余额差在哪里 | [覆盖声明、缺口、完整日日均和账户核对](docs/maintenance.md) |

[数据结构](references/data.md)区分原始凭证、人工判断、当前有效交易和待查事项。模型可以按问题组合查询，程序负责整数金额计算、整批回滚和一致性校验。个人约定、账户、汇率和分摊方式由使用者提供，新账本不预设这些值。

## 先试一笔聚餐

解压后在含有本文件的目录运行演示。也可以直接打开 [虚构月报](examples/month.html)。

```bash
python3 -m ledger demo
```

演示只使用临时空账本和两份虚构账单。钱包记录了一次 218 元的聚餐，银行卡又记录了钱包代扣。核对小票后保留钱包记录。付款人垫付了其中 140 元，本人只承担 78 元。

| 核对过程 | 全月净支出 | 本人净支出 |
| --- | ---: | ---: |
| 两份账单初次合并 | 2,540.90 | 2,540.90 |
| 排除重复的银行卡记录 | 2,322.90 | 2,322.90 |
| 写入本人份额 | 2,322.90 | 2,182.90 |

月预算为 2,500 元，剩余 317.10 元。垫付仍会影响现金流。只有实际收到还款后，才记录收回的金额。详见 [计算口径和纠错](docs/calculations.md)。

## 自己核对一次

这组命令会新建一个独立的示例账本。要重现示例中的交易编号，需从空库开始，先导入钱包，再导入银行卡。已有同名文件时请换一个路径。

```bash
python3 -m ledger --db private/example.sqlite3 init --currency CNY
python3 -m ledger --db private/example.sqlite3 import examples/wallet.csv
python3 -m ledger --db private/example.sqlite3 import examples/bank.csv --mapping examples/bank-mapping.json --rules examples/categories.json
python3 -m ledger --db private/example.sqlite3 pairs 2024-04
python3 -m ledger --db private/example.sqlite3 show 7
python3 -m ledger --db private/example.sqlite3 duplicate 7 --keep 2 --reason "银行卡记录来自同一笔钱包付款"
python3 -m ledger --db private/example.sqlite3 adjust 2 --share 78 --reason "按各自点餐金额分摊"
python3 -m ledger --db private/example.sqlite3 budget 2024-04 2500
python3 -m ledger --db private/example.sqlite3 review 2024-04 --html private/april.html
python3 -m ledger --db private/example.sqlite3 check
```

第 7 笔会保留在明细中，可以用 `show 7` 看到来源行号和排除理由。月报应与演示数字一致。若两笔恰好同日同额但确实各付了一次，应使用 `distinct`，保留两笔。

## 给自己的账单建库

每个账本使用一种本位币，保留两位小数。外币由使用者明确指定换算率。

也可在命令行直接运行。下例演示通用 CSV 路径，受支持的原始账单可以直接导入。用 macOS 或 Linux 终端，把示例 [UTF-8 CSV 账单](docs/import.md) 存为对应目录下的 `statement.csv`，月份和币种换成自己的。

```bash
BOOK="$HOME/LocalLedger/book.sqlite3"
python3 -m ledger --db "$BOOK" init --currency CNY
python3 -m ledger --db "$BOOK" import "$HOME/LocalLedger/statement.csv" --dry-run
python3 -m ledger --db "$BOOK" import "$HOME/LocalLedger/statement.csv"
python3 -m ledger --db "$BOOK" list 2025-04
python3 -m ledger --db "$BOOK" pairs 2025-04
python3 -m ledger --db "$BOOK" review 2025-04 --html "$HOME/LocalLedger/month.html"
```

- `--db`、`--json` 放在子命令之前。省略 `--db` 会使用当前目录下的 `private/ledger.sqlite3`。命令行填写元等主单位，JSON 的金额字段以 `_minor` 结尾，单位为分。
- `--dry-run` 模拟导入并回滚，输出本次拟新增和关联的笔数，受影响月份的试算金额和全账本的待核对对数。
- 同一文件和同一配置重复导入会跳过。不同文件里的同账户、同流水号须核对原始字段，一致才关联。跨渠道记录还可按付款账户、时间和商户证据配对。只凭同日同额不会自动排除。
- `python3 -m ledger --help` 列出全部命令。支持手工补录、撤销判断、余额快照和一次性支出试算。

## 数据保管与限制

数据库、备份、账单、HTML 月报都是本地明文文件。数据库还会保存来源文件名、摘要、规则、修订和理由。命令行参数可能进入终端历史。避免在文件名、账户和理由中写入真实姓名或卡号。不要把私人数据放入 `examples/`、提交到代码仓库或附在问题反馈里。

新建、备份和导出月报都拒绝覆盖已有文件。备份会创建独立的 SQLite 文件，可直接用 `--db` 打开核对。

```bash
python3 -m ledger --db "$BOOK" backup "$HOME/LocalLedger/before-edit.sqlite3"
python3 -m ledger --db "$HOME/LocalLedger/before-edit.sqlite3" check
```

完整 JSON 快照可用 `export 新文件.json` 保存。恢复时使用 `--db 新文件.sqlite3 recover 快照.json`，只在新库写入，随后核对 `check` 和月报。旧通用版 0.1 可通过 `--db 旧库 upgrade 新文件.sqlite3` 升级副本。其他项目数据库须单独设计迁移，不能直接替换。

## 能力边界

- 没有银行实时接口。自动解析限于已支持的导出版式。扫描件和其他格式依赖模型读取原件，不能读清的交易须核实。文件校验值可确认来源，无法证明模型判断正确。
- 同一银行的多张卡需分别指定账户。跨日扣款、组合支付、来源缺失和有多种解释的退款需人工核对。未核对的记录可能影响汇总。检查通过不代表账单齐全。
- 三方分账按每人的实际金额登记。结算使用当前往来单和付款记录，历史时点的余额、成员及用户约定须由各自的账本提供。
- 导出文件、快照和原始凭证均未加密。分发包只应包含公开程序、文档、测试和虚构示例。

## 开发与许可

```bash
python3 -m unittest discover -s tests
```

测试使用临时账本及虚构记录。代码采用 [MIT 许可证](LICENSE)。
