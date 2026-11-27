# ledger-cli

个人多账户收支管理与月度报表命令行工具。Python 3.10+，仅标准库，金额全程 `decimal.Decimal`。

## 安装与运行

无需安装步骤，在项目目录直接调用：

```bash
python -m ledger_cli --help
```

数据目录默认在 `~/.ledger-cli/ledger`（目录），可用 `--data <路径>` 覆盖。

### 存储布局与迁移

`--data` 指向一个目录，内部按「每账户一个 JSON 文件 + 一个索引文件」组织：

```
<data>/
├── index.json            # 版本、账户清单（id → 文件名）、预算
└── accounts/
    └── <账户id>.json     # 账户元数据 + 以该账户为源的交易
```

转账交易记在转出账户的文件里；读入时合并全部账户文件，在内存中仍是全量账本。

- 每个文件写入都走「临时文件 + fsync + 原子替换」，`index.json` 最后写，作为提交点；
- 旧版单文件（`ledger.json`）首次访问时自动迁移：先写通全部新文件，成功后才把旧文件改名 `*.legacy` 保留；迁移中途失败旧文件原样不动；
- `accounts/` 下出现索引未登记的账户文件时读取报错，不会静默丢弃。

## 快速上手

```bash
# 建账户
python -m ledger_cli account add --name 现金 --type cash --opening 1000
python -m ledger_cli account add --name 银行卡 --type debit --opening 0
python -m ledger_cli account add --name 美元账户 --type debit --opening 0 --currency USD
# 币种默认 CNY，--currency 需 3 位大写字母（JPY、USD 等）

# 记一笔
python -m ledger_cli tx add --date 2026-11-01 --type income \
    --amount 8000 --category 工资 --account 现金
python -m ledger_cli tx add --date 2026-11-03 --type expense \
    --amount 300 --category 餐饮 --account 现金

# 转账（同时影响转出与转入两个账户）
python -m ledger_cli tx add --date 2026-11-07 --type transfer \
    --amount 500 --category 日常 --account 现金 --to 银行卡

# 查询：--month / --account / --category / --type 可任意组合
python -m ledger_cli tx list --month 2026-11 --category 餐饮
python -m ledger_cli balance --account 现金

# 月度报表
python -m ledger_cli report --month 2026-11 --out report.md

# 预算：>=80% 接近预算告警，>=100% 超预算
python -m ledger_cli budget set --category 餐饮 --limit 400
python -m ledger_cli budget check --month 2026-11

# 模拟运行：只打印将发生的变更，不写任何文件
python -m ledger_cli --dry-run account add --name 试用 --type cash --opening 0
```

## dry-run（模拟运行）

`--dry-run` 是全局参数，须放在子命令之前（和 `--data` 一样）：

- 所有写操作（`account add/remove`、`tx add/remove`、`budget set/remove`）只回显「将创建账户…」「将记支出…」这类变更摘要，结尾统一提示「未写入任何文件」；
- 读取类命令（`account list`、`tx list`、`balance`、`budget list/check`、`report`）照常可用，报表照常打印；
- `--dry-run` 下 `report --out` 不写文件：报表打印到终端并提示未写入报表文件；
- dry-run 完全不触碰磁盘：连数据目录都不会创建，旧版 `.json` 文件也不会被迁移改名；
- 校验照常生效：账户不存在、金额非法等仍以退出码 1 报错——模拟也要先确认操作合法。

## 子命令一览

| 分组 | 子命令 | 说明 |
|---|---|---|
| `account` | `add` / `remove` / `list` | 账户增删查；删账户前须无交易引用 |
| `tx` | `add` / `remove` / `list` | 记一笔（income/expense/transfer）、删交易、组合查询 |
| `report` | — | 月度 Markdown 报表，`--out` 写文件，缺省打印 |
| `budget` | `set` / `remove` / `list` / `check` | 预算增删查；`check` 超预算时退出码 1 |
| `balance` | — | 查看单个或全部账户余额 |

`--account` / `--to` 支持账户 id 或名称。

## 金额规则

- 金额一律 `Decimal`，JSON 里存字符串（如 `"12.50"`），杜绝二进制浮点累加误差。
- float 输入只有在十进制可精确表示时才接受（如 `0.5`），`0.1` 这类会被拒绝并提示改用字符串。
- 交易金额必须大于零；初始余额可为负（信用卡场景）。

## 多币种

- 每个账户有独立 `currency`（3 位大写字母，如 CNY、USD、JPY），新建账户默认 CNY，小写输入自动转大写。
- 跨币种转账**暂不支持**：转出与转入账户币种不同时，记账直接拒绝并提示两个账户的币种，不会写入任何交易。
- 月度报表的账户余额表含「币种」列，各账户余额按各自币种展示，不做汇率折算。
- 旧版本数据文件（账户无 `currency` 字段）读取时自动回退为 CNY，向后兼容。

## 数据安全

- 每个文件写入都走「临时文件 → fsync → `os.replace`」原子替换，中途失败不会破坏已提交状态（index），也不留临时文件；
- 数据带 `version` 字段，高于本程序支持版本时明确报错要求升级，绝不静默覆盖；
- JSON 损坏或结构不合法时报清晰错误并以退出码 1 结束，原文件保持原样；
- 旧版单文件首次访问自动迁移，迁移成功后旧文件改名 `*.legacy` 保留，迁移失败旧文件原样不动。

## 报表结构

月度报表含四节（`--no-transfers` 可省略第四节）：账户余额表、收支汇总、分类支出（含占比）、转账流水；若有预算越线，追加「预算告警」一节。账户名与分类名中的 `|` 会转义，避免破坏 Markdown 表格。

## 运行测试

```bash
python -m unittest discover -s tests -v
```

覆盖模型校验、存储原子性与损坏检测、业务逻辑、报表、CLI 端到端，共 100 个用例。

## 设计说明

- 转账不计入分类预算：转账是资金搬家而非消费，计入会导致重复计算，故报表单列转账流水一节。
- `tx list --account` 按交易主账户匹配，转账会命中转出账户（`--to` 命中转入账户需按日期反查）。
- 币种校验采用宽松 ISO 4217 风格（3 位大写字母）而非白名单：避免维护静态货币表，未来扩展汇率转换时再收紧。
