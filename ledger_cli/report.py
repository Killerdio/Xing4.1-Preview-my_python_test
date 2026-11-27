"""月度 Markdown 报表生成。

报表包含四节：账户余额表、收支汇总、分类支出、转账流水。
所有数字来自 :class:`LedgerService` 的计算结果，保证与查询口径一致。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List

from .models import TransactionType
from .service import LedgerService

# 报表中金额统一保留两位小数
_MONEY = Decimal("0.01")


def _money(value: Decimal) -> str:
    """金额格式化：两位小数、千分位。"""
    quantized = value.quantize(_MONEY)
    return f"{quantized:,}"


def build_report(
    service: LedgerService,
    data,
    month: str,
    *,
    include_transfers: bool = True,
) -> str:
    """生成某月的 Markdown 报表。

    Args:
        service: 业务门面，用于余额与分类计算。
        data: 账本数据。
        month: 月份，格式 ``YYYY-MM``。
        include_transfers: 是否包含转账流水一节。

    Returns:
        完整 Markdown 文本。
    """
    txs = service.query(data, month=month)
    income_txs = [t for t in txs if t.type is TransactionType.INCOME]
    expense_txs = [t for t in txs if t.type is TransactionType.EXPENSE]
    transfer_txs = [t for t in txs if t.type is TransactionType.TRANSFER]

    income_total = sum((t.amount for t in income_txs), Decimal("0"))
    expense_total = sum((t.amount for t in expense_txs), Decimal("0"))

    lines: List[str] = []
    lines.append(f"# 月度财务报表 {month}")
    lines.append("")

    # ---- 一、账户余额表 ----
    lines.append("## 一、账户余额")
    lines.append("")
    lines.append("| 账户 | 币种 | 类型 | 初始余额 | 月度收入 | 月度支出 | 月度转入 | 月度转出 | 当前余额 |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for account in data.accounts:
        month_income = sum(
            (t.amount for t in income_txs if t.account_id == account.id),
            Decimal("0"),
        )
        month_expense = sum(
            (t.amount for t in expense_txs if t.account_id == account.id),
            Decimal("0"),
        )
        month_in = sum(
            (
                t.amount
                for t in transfer_txs
                if t.type is TransactionType.TRANSFER
                and t.to_account_id == account.id
            ),
            Decimal("0"),
        )
        month_out = sum(
            (
                t.amount
                for t in transfer_txs
                if t.type is TransactionType.TRANSFER
                and t.account_id == account.id
            ),
            Decimal("0"),
        )
        balance = service.balance(data, account.id)
        lines.append(
            "| {} | {} | {} | {} | {} | {} | {} | {} | **{}** |".format(
                _escape(account.name),
                _escape(account.currency),
                _escape(account.type.value),
                _money(account.opening_balance),
                _money(month_income),
                _money(month_expense),
                _money(month_in),
                _money(month_out),
                _money(balance),
            )
        )
    lines.append("")

    # ---- 二、收支汇总 ----
    net = income_total - expense_total
    lines.append("## 二、收支汇总")
    lines.append("")
    lines.append(f"- 月度收入合计：**{_money(income_total)}**")
    lines.append(f"- 月度支出合计：**{_money(expense_total)}**")
    lines.append(
        f"- 月度净收支：{_money(net)}"
        + ("（盈余）" if net >= 0 else "（赤字）")
    )
    lines.append(f"- 交易笔数：{len(txs)}（收入 {len(income_txs)}，"
                 f"支出 {len(expense_txs)}，转账 {len(transfer_txs)}）")
    lines.append("")

    # ---- 三、分类支出 ----
    lines.append("## 三、分类支出")
    lines.append("")
    category_totals: Dict[str, Decimal] = {}
    for tx in expense_txs:
        category_totals[tx.category] = category_totals.get(tx.category, Decimal("0")) + tx.amount
    if category_totals:
        lines.append("| 分类 | 金额 | 占比 |")
        lines.append("|---|---:|---:|")
        for category in sorted(category_totals, key=lambda c: -category_totals[c]):
            amount = category_totals[category]
            ratio = (amount / expense_total * 100) if expense_total > 0 else Decimal("0")
            lines.append(
                f"| {_escape(category)} | {_money(amount)} | {ratio.quantize(_MONEY)}% |"
            )
    else:
        lines.append("本月无支出记录。")
    lines.append("")

    # ---- 四、转账流水 ----
    if include_transfers:
        lines.append("## 四、转账流水")
        lines.append("")
        if transfer_txs:
            lines.append("| 日期 | 转出账户 | 转入账户 | 金额 | 备注 |")
            lines.append("|---|---|---|---:|---|")
            name_of = {a.id: a.name for a in data.accounts}
            for tx in transfer_txs:
                lines.append(
                    "| {} | {} | {} | {} | {} |".format(
                        tx.date.isoformat(),
                        _escape(name_of.get(tx.account_id, tx.account_id)),
                        _escape(name_of.get(tx.to_account_id or "", "?")),
                        _money(tx.amount),
                        _escape(tx.note or ""),
                    )
                )
        else:
            lines.append("本月无转账记录。")
        lines.append("")

    # ---- 预算告警 ----
    alerts = service.budget_alerts(data, month)
    if alerts:
        lines.append("## 预算告警")
        lines.append("")
        for alert in alerts:
            level_text = "超预算" if alert["level"] == "over" else "接近预算"
            lines.append(
                f"- **{_escape(alert['category'])}**：{level_text}，"
                f"已用 {alert['spent']} / 预算 {alert['limit']}"
            )
        lines.append("")

    return "\n".join(lines) + "\n"


def _escape(text: str) -> str:
    """转义 Markdown 表格里的竖线，避免破坏表格结构。"""
    return text.replace("|", "\\|")
