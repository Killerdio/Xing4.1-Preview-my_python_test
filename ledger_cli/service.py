"""业务逻辑层：记账、转账、查询、余额与预算。

所有方法操作 :class:`LedgerData` 并整体落盘；校验失败抛 ``ValueError``，
由 CLI 转成用户可读的错误信息与非零退出码。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional

from .models import Account, AccountType, Budget, Transaction, TransactionType
from .storage import (
    LedgerData,
    canonical_store_path,
    initialize,
    load,
    save,
)

# 预算告警阈值：达到 80% 视为接近预算，达到 100% 视为超预算
WARN_RATIO = Decimal("0.8")
OVER_RATIO = Decimal("1")


class LedgerService:
    """账本业务门面。"""

    def __init__(self, data_path: Path, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        if dry_run:
            # dry-run 下不做任何磁盘写入：路径原样保留，旧文件也不迁移
            self.data_path = Path(data_path)
        else:
            # 旧版单文件在此迁移为目录布局；此后读写都走规范目录
            self.data_path = canonical_store_path(Path(data_path))

    # ---- 加载与保存 -------------------------------------------------
    def open(self) -> LedgerData:
        """打开账本；文件不存在则创建空账本。

        dry-run 下：目录/旧文件按只读方式加载；都不存在时返回内存空账本，
        不创建任何文件。

        Raises:
            StorageError: 文件损坏。
        """
        if self.dry_run:
            if self.data_path.exists():
                return load(self.data_path)
            return LedgerData()
        return initialize(self.data_path)

    def load(self) -> LedgerData:
        """读取账本；文件必须已存在。

        Raises:
            FileNotFoundError: 文件不存在。
            StorageError: 文件损坏。
        """
        return load(self.data_path)

    def save(self, data: LedgerData) -> None:
        """原子落盘；dry-run 下只改内存，不写文件。"""
        if self.dry_run:
            return
        save(data, self.data_path)

    # ---- 账户管理 --------------------------------------------------
    def add_account(
        self, data: LedgerData, name: str, account_type: AccountType | str,
        opening_balance: object, currency: object = "CNY",
    ) -> Account:
        """新增账户。

        Raises:
            ValueError: 名称重复或参数非法。
        """
        if data.account_by_name(name) is not None:
            raise ValueError(f"账户 {name!r} 已存在")
        account = Account.create(name, account_type, opening_balance, currency)
        data.accounts.append(account)
        self.save(data)
        return account

    def remove_account(self, data: LedgerData, account_id: str) -> None:
        """删除账户。

        Raises:
            ValueError: 账户不存在，或仍有交易引用。
        """
        account = self._require_account(data, account_id)
        if any(
            tx.account_id == account_id or tx.to_account_id == account_id
            for tx in data.transactions
        ):
            raise ValueError(
                f"账户 {account.name} 仍有交易记录，请先删除相关交易"
            )
        data.accounts.remove(account)
        self.save(data)

    # ---- 交易 ------------------------------------------------------
    def record(
        self,
        data: LedgerData,
        tx_date: date | str,
        tx_type: TransactionType | str,
        amount: object,
        category: str,
        account_id: str,
        to_account_id: Optional[str] = None,
        note: Optional[str] = None,
    ) -> Transaction:
        """记一笔（收入/支出/转账），并落盘。

        Raises:
            ValueError: 账户不存在、类型与账户不匹配或参数非法。
        """
        tx_type = _as_enum(tx_type, TransactionType, "交易类型")
        if tx_type is TransactionType.TRANSFER:
            if not to_account_id:
                raise ValueError("转账必须指定转入账户")
            source = self._require_account(data, account_id)
            target = self._require_account(data, to_account_id)
            if source.id == target.id:
                raise ValueError("转账转出与转入账户不能相同")
            if source.currency != target.currency:
                raise ValueError(
                    f"暂不支持跨币种转账：{source.name}（{source.currency}）"
                    f"与 {target.name}（{target.currency}）币种不同"
                )
        else:
            self._require_account(data, account_id)
            if to_account_id:
                raise ValueError("非转账交易不能带转入账户")
        tx = Transaction.create(
            tx_date,
            tx_type,
            amount,
            category,
            account_id,
            to_account_id=to_account_id,
            note=note,
        )
        data.transactions.append(tx)
        data.transactions.sort(key=lambda t: (t.date, t.id))
        self.save(data)
        return tx

    # ---- 查询 ------------------------------------------------------
    def query(
        self,
        data: LedgerData,
        month: Optional[str] = None,
        account_id: Optional[str] = None,
        category: Optional[str] = None,
        tx_type: Optional[TransactionType | str] = None,
    ) -> List[Transaction]:
        """按月份/账户/分类/类型组合查询交易，任一条件为 None 表示不限。"""
        tx_type_enum = _as_enum(tx_type, TransactionType, "交易类型") if tx_type else None
        results = []
        for tx in data.transactions:
            if month is not None and tx.month != month:
                continue
            if account_id is not None and tx.account_id != account_id:
                continue
            if category is not None and tx.category != category:
                continue
            if tx_type_enum is not None and tx.type is not tx_type_enum:
                continue
            results.append(tx)
        return results

    def delete_transaction(self, data: LedgerData, tx_id: str) -> None:
        """删除交易。

        Raises:
            ValueError: 交易不存在。
        """
        for idx, tx in enumerate(data.transactions):
            if tx.id == tx_id:
                data.transactions.pop(idx)
                self.save(data)
                return
        raise ValueError(f"交易 {tx_id!r} 不存在")

    # ---- 余额 ------------------------------------------------------
    def balance(self, data: LedgerData, account_id: str) -> Decimal:
        """计算账户当前余额。

        余额 = 初始余额 + 收入 - 支出 + 转入 - 转出。全程 Decimal 运算。
        """
        account = self._require_account(data, account_id)
        total = account.opening_balance
        for tx in data.transactions:
            if tx.account_id != account.id:
                continue
            if tx.type is TransactionType.INCOME:
                total += tx.amount
            elif tx.type is TransactionType.EXPENSE:
                total -= tx.amount
            elif tx.type is TransactionType.TRANSFER:
                total -= tx.amount  # 本账户是转出
        for tx in data.transactions:
            if (
                tx.type is TransactionType.TRANSFER
                and tx.to_account_id == account.id
            ):
                total += tx.amount  # 本账户是转入
        return total

    def balances(self, data: LedgerData) -> Dict[str, Decimal]:
        """全部账户余额映射。"""
        return {acc.id: self.balance(data, acc.id) for acc in data.accounts}

    # ---- 预算 ------------------------------------------------------
    def set_budget(
        self, data: LedgerData, category: str, limit: object
    ) -> Budget:
        """设置或更新某分类的月度预算。

        Raises:
            ValueError: 分类为空或上限为负。
        """
        budget = Budget.create(category, limit)
        existing = data.budget_by_category(category)
        if existing is not None:
            existing.limit = budget.limit
            self.save(data)
            return existing
        data.budgets.append(budget)
        self.save(data)
        return budget

    def remove_budget(self, data: LedgerData, category: str) -> None:
        """删除预算。

        Raises:
            ValueError: 预算不存在。
        """
        budget = data.budget_by_category(category)
        if budget is None:
            raise ValueError(f"分类 {category!r} 未设置预算")
        data.budgets.remove(budget)
        self.save(data)

    def category_spending(
        self, data: LedgerData, month: str, category: str
    ) -> Decimal:
        """某分类在某月的支出合计（转账不计入）。"""
        total = Decimal("0")
        for tx in data.transactions:
            if (
                tx.month == month
                and tx.category == category
                and tx.type is TransactionType.EXPENSE
            ):
                total += tx.amount
        return total

    def budget_alerts(
        self, data: LedgerData, month: str
    ) -> List[Dict[str, str]]:
        """计算某月全部预算的告警。

        返回形如 ``{"category": ..., "level": "over"|"warn", ...}`` 的字典。
        超预算 level=over，接近预算 level=warn，正常不返回。
        """
        alerts: List[Dict[str, str]] = []
        for budget in data.budgets:
            spent = self.category_spending(data, month, budget.category)
            if budget.limit <= 0:
                continue
            ratio = spent / budget.limit
            if ratio >= OVER_RATIO:
                level = "over"
            elif ratio >= WARN_RATIO:
                level = "warn"
            else:
                continue
            alerts.append(
                {
                    "category": budget.category,
                    "limit": str(budget.limit),
                    "spent": str(spent),
                    "level": level,
                }
            )
        alerts.sort(key=lambda a: (a["level"] != "over", a["category"]))
        return alerts

    # ---- 内部工具 --------------------------------------------------
    @staticmethod
    def _require_account(data: LedgerData, account_id: str) -> Account:
        account = data.account_by_id(account_id)
        if account is None:
            raise ValueError(f"账户 {account_id!r} 不存在")
        return account


def _as_enum(value: object, enum_cls: type, label: str):
    """把字符串安全转成枚举。"""
    if isinstance(value, str):
        try:
            return enum_cls(value)
        except ValueError as exc:
            allowed = ", ".join(e.value for e in enum_cls)
            raise ValueError(f"{label}必须是 {allowed} 之一，得到 {value!r}") from exc
    return value
