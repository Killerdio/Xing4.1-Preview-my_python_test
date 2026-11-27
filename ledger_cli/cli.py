"""命令行入口：argparse 子命令。

子命令分组：
  account  账户管理（add / remove / list）
  tx       记一笔（income / expense / transfer / list / remove）
  report   月度报表
  budget   预算（set / remove / list / check）

所有写操作经 service 层落盘；错误统一转成非零退出码 + 可读信息。
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

from .models import TransactionType
from .report import build_report
from .service import LedgerService
from .storage import StorageError, default_data_path

PROG = "ledger-cli"


class CliError(Exception):
    """CLI 层需要向用户展示的错误。"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="个人多账户收支管理与月度报表工具",
    )
    parser.add_argument(
        "--data",
        type=Path,
        default=None,
        help="数据目录（默认 ~/.ledger-cli/ledger；旧版 .json 文件首次访问自动迁移）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="模拟运行：所有写操作只打印将要发生的变化，不写任何文件",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # ---- account --------------------------------------------------
    account = sub.add_parser("account", help="账户管理")
    account_sub = account.add_subparsers(dest="subcommand", required=True)

    acc_add = account_sub.add_parser("add", help="新增账户")
    acc_add.add_argument("--name", required=True, help="账户名")
    acc_add.add_argument(
        "--type",
        required=True,
        choices=["cash", "debit", "credit"],
        help="账户类型：cash 现金 / debit 借记卡 / credit 信用卡",
    )
    acc_add.add_argument(
        "--opening", required=True, help="初始余额，如 1000 或 -500"
    )
    acc_add.add_argument(
        "--currency", default="CNY", help="币种代码，3 位大写字母（默认 CNY）"
    )

    acc_rm = account_sub.add_parser("remove", help="删除账户")
    acc_rm.add_argument("--id", required=True, help="账户 id")

    account_sub.add_parser("list", help="列出账户")

    # ---- tx -------------------------------------------------------
    tx = sub.add_parser("tx", help="记一笔 / 查交易")
    tx_sub = tx.add_subparsers(dest="subcommand", required=True)

    tx_add = tx_sub.add_parser("add", help="记一笔")
    tx_add.add_argument("--date", required=True, help="日期 YYYY-MM-DD")
    tx_add.add_argument(
        "--type",
        required=True,
        choices=["income", "expense", "transfer"],
        help="交易类型",
    )
    tx_add.add_argument("--amount", required=True, help="金额")
    tx_add.add_argument("--category", required=True, help="分类")
    tx_add.add_argument("--account", required=True, help="账户 id 或名称")
    tx_add.add_argument("--to", default=None, help="转账目标账户 id 或名称")
    tx_add.add_argument("--note", default=None, help="备注")

    tx_rm = tx_sub.add_parser("remove", help="删除交易")
    tx_rm.add_argument("--id", required=True, help="交易 id")

    tx_list = tx_sub.add_parser("list", help="查询交易")
    tx_list.add_argument("--month", default=None, help="月份 YYYY-MM")
    tx_list.add_argument("--account", default=None, help="账户 id 或名称")
    tx_list.add_argument("--category", default=None, help="分类")
    tx_list.add_argument(
        "--type",
        default=None,
        choices=["income", "expense", "transfer"],
        help="交易类型",
    )

    # ---- report ---------------------------------------------------
    report = sub.add_parser("report", help="生成月度 Markdown 报表")
    report.add_argument("--month", required=True, help="月份 YYYY-MM")
    report.add_argument(
        "--out", type=Path, default=None, help="输出文件（默认打印到终端）"
    )
    report.add_argument(
        "--no-transfers",
        action="store_true",
        help="报表中省略转账流水一节",
    )

    # ---- budget ---------------------------------------------------
    budget = sub.add_parser("budget", help="预算管理")
    budget_sub = budget.add_subparsers(dest="subcommand", required=True)

    bud_set = budget_sub.add_parser("set", help="设置分类月度预算")
    bud_set.add_argument("--category", required=True, help="分类")
    bud_set.add_argument("--limit", required=True, help="月度上限")

    bud_rm = budget_sub.add_parser("remove", help="删除预算")
    bud_rm.add_argument("--category", required=True, help="分类")

    bud_list = budget_sub.add_parser("list", help="列出预算")
    bud_list.add_argument("--month", default=None, help="附告警信息月份")

    bud_check = budget_sub.add_parser("check", help="检查某月预算告警")
    bud_check.add_argument("--month", required=True, help="月份 YYYY-MM")

    # ---- balance --------------------------------------------------
    balance = sub.add_parser("balance", help="查看账户余额")
    balance.add_argument(
        "--account", default=None, help="账户 id 或名称（缺省为全部）"
    )

    return parser


# ---- 账户名解析 -----------------------------------------------------
def _resolve_account(service: LedgerService, data, ref: str) -> str:
    """把 id 或名称解析成账户 id。"""
    account = data.account_by_id(ref)
    if account is None:
        account = data.account_by_name(ref)
    if account is None:
        raise CliError(f"账户不存在: {ref!r}（可用 account list 查看）")
    return account.id


# ---- 回显 ---------------------------------------------------------
def _announce(service: LedgerService, pending: str, done: str) -> None:
    """写操作回显：dry-run 打印「将要发生」，正常打印「已完成」。"""
    print(pending if service.dry_run else done)


# ---- 子命令实现 -----------------------------------------------------
def cmd_account(service: LedgerService, args: argparse.Namespace) -> int:
    data = service.open()
    if args.subcommand == "add":
        account = service.add_account(
            data, args.name, args.type, args.opening, args.currency
        )
        _announce(
            service,
            pending=(f"将创建账户 {account.name}（id={account.id}，"
                     f"类型 {account.type.value}，币种 {account.currency}，"
                     f"初始余额 {account.opening_balance}）"),
            done=(f"已创建账户 {account.name}（id={account.id}，"
                  f"类型 {account.type.value}，币种 {account.currency}，"
                  f"初始余额 {account.opening_balance}）"),
        )
        return 0
    if args.subcommand == "remove":
        account_id = _resolve_account(service, data, args.id)
        account = data.account_by_id(account_id)
        name = account.name if account else account_id
        service.remove_account(data, account_id)
        _announce(service, f"将删除账户 {name}", "账户已删除")
        return 0
    # list
    if not data.accounts:
        print("暂无账户，用 account add 创建")
        return 0
    print(f"{'id':<14}{'名称':<12}{'币种':<6}{'类型':<8}{'初始余额':>12}")
    print("-" * 50)
    for acc in data.accounts:
        print(f"{acc.id:<14}{acc.name:<12}{acc.currency:<6}"
              f"{acc.type.value:<8}{acc.opening_balance:>12}")
    return 0


def cmd_tx(service: LedgerService, args: argparse.Namespace) -> int:
    data = service.open()
    if args.subcommand == "add":
        account_id = _resolve_account(service, data, args.account)
        to_account_id = (
            _resolve_account(service, data, args.to) if args.to else None
        )
        tx = service.record(
            data,
            args.date,
            args.type,
            args.amount,
            args.category,
            account_id,
            to_account_id=to_account_id,
            note=args.note,
        )
        type_label = {"income": "收入", "expense": "支出", "transfer": "转账"}[args.type]
        verb = "将记" if service.dry_run else "已记"
        if args.type == "transfer":
            print(f"{verb}转账 {tx.amount}（{tx.category}，id={tx.id}）")
        else:
            print(f"{verb}{type_label} {tx.amount}（{tx.category}，id={tx.id}）")
        return 0
    if args.subcommand == "remove":
        service.delete_transaction(data, args.id)
        _announce(service, f"将删除交易 {args.id}", "交易已删除")
        return 0
    # list
    account_id = (
        _resolve_account(service, data, args.account) if args.account else None
    )
    txs = service.query(
        data,
        month=args.month,
        account_id=account_id,
        category=args.category,
        tx_type=args.type,
    )
    if not txs:
        print("没有匹配的交易")
        return 0
    type_label = {
        TransactionType.INCOME: "收入",
        TransactionType.EXPENSE: "支出",
        TransactionType.TRANSFER: "转账",
    }
    print(f"{'日期':<12}{'类型':<6}{'金额':>10}{'分类':<10}"
          f"{'账户':<12}{'备注'}")
    print("-" * 62)
    name_of = {a.id: a.name for a in data.accounts}
    for tx in txs:
        account_name = name_of.get(tx.account_id, tx.account_id)
        extra = ""
        if tx.type is TransactionType.TRANSFER:
            target = name_of.get(tx.to_account_id or "", "?")
            extra = f" -> {target}"
        print(f"{tx.date.isoformat():<12}{type_label[tx.type]:<6}"
              f"{tx.amount:>10}{tx.category:<10}{account_name:<12}{extra}"
              f"{(' ' + tx.note) if tx.note else ''}")
    return 0


def cmd_report(service: LedgerService, args: argparse.Namespace) -> int:
    data = service.open()
    report = build_report(
        service, data, args.month, include_transfers=not args.no_transfers
    )
    if args.out is None or service.dry_run:
        # dry-run 下 --out 也视为写操作：报表打印到终端，不落盘
        print(report, end="")
        if service.dry_run and args.out is not None:
            print(f"（dry-run：未写入报表文件 {args.out}）")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(f"报表已写入 {args.out}")
    return 0


def cmd_budget(service: LedgerService, args: argparse.Namespace) -> int:
    data = service.open()
    if args.subcommand == "set":
        budget = service.set_budget(data, args.category, args.limit)
        _announce(
            service,
            pending=f"将设置预算：{budget.category} 上限 {budget.limit}/月",
            done=f"已设置预算：{budget.category} 上限 {budget.limit}/月",
        )
        return 0
    if args.subcommand == "remove":
        service.remove_budget(data, args.category)
        _announce(service, f"将删除预算 {args.category}", "预算已删除")
        return 0
    if args.subcommand == "check":
        alerts = service.budget_alerts(data, args.month)
        if not alerts:
            print(f"{args.month} 无预算告警")
            return 0
        for alert in alerts:
            level = "超预算" if alert["level"] == "over" else "接近预算"
            print(f"[{level}] {alert['category']}: "
                  f"已用 {alert['spent']} / 预算 {alert['limit']}")
        return 1 if any(a["level"] == "over" for a in alerts) else 0
    # list
    if not data.budgets:
        print("暂无预算，用 budget set 设置")
        return 0
    month = args.month
    print(f"{'分类':<12}{'上限':>10}{'已用':>10}{'状态'}")
    print("-" * 44)
    exit_code = 0
    for budget in sorted(data.budgets, key=lambda b: b.category):
        spent = (
            service.category_spending(data, month, budget.category)
            if month
            else Decimal("0")
        )
        if month and spent >= budget.limit:
            status = "超预算"
            exit_code = 1
        elif month and spent >= budget.limit * Decimal("0.8"):
            status = "接近预算"
        else:
            status = "正常"
        print(f"{budget.category:<12}{budget.limit:>10}{spent:>10}{status}")
    return exit_code


def cmd_balance(service: LedgerService, args: argparse.Namespace) -> int:
    data = service.open()
    if args.account is None:
        accounts = data.accounts
    else:
        account = None
        for acc in data.accounts:
            if acc.id == args.account or acc.name == args.account:
                account = acc
                break
        if account is None:
            raise CliError(f"账户不存在: {args.account!r}")
        accounts = [account]
    if not accounts:
        print("暂无账户")
        return 0
    for acc in accounts:
        print(f"{acc.name:<12} 余额 {service.balance(data, acc.id)}")
    return 0


_COMMANDS = {
    "account": cmd_account,
    "tx": cmd_tx,
    "report": cmd_report,
    "budget": cmd_budget,
    "balance": cmd_balance,
}


def main(argv: Optional[List[str]] = None) -> int:
    """CLI 主入口，返回进程退出码。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    data_path = args.data if args.data is not None else default_data_path()
    service = LedgerService(data_path, dry_run=args.dry_run)
    try:
        code = _COMMANDS[args.command](service, args)
    except (ValueError, StorageError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except CliError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        print("（dry-run：以上为模拟结果，未写入任何文件）")
    return code


if __name__ == "__main__":
    sys.exit(main())
