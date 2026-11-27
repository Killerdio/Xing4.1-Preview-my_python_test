"""核心数据模型：账户、交易、预算。

金额一律使用 :class:`decimal.Decimal`，禁止 float 参与运算。
所有对外暴露的金额在序列化时转成字符串，避免二进制浮点精度污染。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from fractions import Fraction
from typing import Optional


class AccountType(str, Enum):
    """账户类型枚举。"""

    CASH = "cash"
    DEBIT = "debit"
    CREDIT = "credit"


class TransactionType(str, Enum):
    """交易类型枚举。转账必须同时影响两个账户。"""

    INCOME = "income"
    EXPENSE = "expense"
    TRANSFER = "transfer"


SCHEMA_VERSION = 1


def parse_amount(value: object) -> Decimal:
    """把任意输入安全地转成 Decimal。

    接受 int、str、数字字面量；拒绝 float 的二进制精度问题——
    float 一律先转 str 再解析，并要求其十进制表示可精确还原，
    否则抛 :class:`ValueError`。

    Raises:
        ValueError: 输入为空、非数字，或 float 无法精确表示。
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError("金额不能为空")
    if isinstance(value, bool):
        raise ValueError("金额不能是布尔值")
    if isinstance(value, float):
        # float 只有十进制精确表示时才安全（如 0.5）；0.1 这类二进制近似值直接拒绝。
        # Fraction 能精确表达 float 的真实值，可与 repr 得到的十进制值比对。
        try:
            result = Decimal(repr(value))
        except InvalidOperation as exc:  # pragma: no cover - 防御性
            raise ValueError(f"无法解析金额: {value!r}") from exc
        if Fraction(value) != Fraction(result):
            raise ValueError(f"浮点金额无法精确表示，请使用字符串: {value!r}")
        return result
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        text = value.strip()
        try:
            return Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"无法解析金额: {value!r}") from exc
    raise ValueError(f"不支持的金额类型: {type(value).__name__}")


def format_amount(value: Decimal) -> str:
    """Decimal -> 展示字符串，去掉多余的尾随零。"""
    normalized = value.normalize()
    # normalize 可能给出科学计数法（如 1E+2），统一回普通表示
    if normalized == normalized.to_integral_value():
        return str(normalized.quantize(Decimal("1")))
    return format(normalized, "f")


def _validate_currency(value: object) -> str:
    """校验并规范化币种代码。

    采用宽松的 ISO 4217 风格：3 位大写 ASCII 字母（如 CNY、USD、JPY）。
    不内置货币白名单，避免维护静态表；小写输入自动转大写。

    Raises:
        ValueError: 币种不是 3 位字母。
    """
    if not isinstance(value, str):
        raise ValueError(f"币种必须是字符串: {value!r}")
    text = value.strip().upper()
    if len(text) != 3 or not text.isascii() or not text.isalpha():
        raise ValueError(f"币种必须是 3 位大写字母（如 CNY）: {value!r}")
    return text


@dataclass
class Account:
    """一个账户。

    Attributes:
        id: 账户唯一标识。
        name: 账户显示名。
        type: 账户类型。
        opening_balance: 初始余额（Decimal）。
        currency: 币种代码（如 CNY、USD），3 位大写字母；跨币种转账暂不支持。
    """

    id: str
    name: str
    type: AccountType
    opening_balance: Decimal
    currency: str = "CNY"

    def __post_init__(self) -> None:
        self.opening_balance = parse_amount(self.opening_balance)
        self.currency = _validate_currency(self.currency)

    @classmethod
    def create(
        cls,
        name: str,
        account_type: AccountType | str,
        opening_balance: object,
        currency: object = "CNY",
    ) -> "Account":
        """工厂方法：生成新账户并分配 id。

        Raises:
            ValueError: 名为空、金额非法或币种非法。
        """
        if not name or not name.strip():
            raise ValueError("账户名不能为空")
        if isinstance(account_type, str):
            account_type = AccountType(account_type)
        return cls(
            id=uuid.uuid4().hex[:12],
            name=name.strip(),
            type=account_type,
            opening_balance=parse_amount(opening_balance),
            currency=currency,
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type.value,
            "opening_balance": format_amount(self.opening_balance),
            "currency": self.currency,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Account":
        # currency 缺省 CNY：兼容旧版本数据文件
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            type=AccountType(str(data["type"])),
            opening_balance=parse_amount(data["opening_balance"]),
            currency=data.get("currency", "CNY"),
        )


@dataclass
class Transaction:
    """一笔交易。

    转账类型必须同时给出 ``account_id``（转出）与 ``to_account_id``（转入），
    且两者不能相同。

    Attributes:
        id: 交易唯一标识。
        date: 交易日期。
        type: 交易类型。
        amount: 金额（正数，Decimal）。
        category: 分类标签。
        account_id: 主账户（收入/支出为记账账户，转账为转出账户）。
        to_account_id: 转账目标账户，仅转账类型使用。
        note: 备注，可空。
    """

    id: str
    date: date
    type: TransactionType
    amount: Decimal
    category: str
    account_id: str
    to_account_id: Optional[str] = None
    note: Optional[str] = None

    def __post_init__(self) -> None:
        self.amount = parse_amount(self.amount)
        if self.amount <= 0:
            raise ValueError("交易金额必须大于零")
        if isinstance(self.type, str):
            self.type = TransactionType(self.type)
        if not self.category or not self.category.strip():
            raise ValueError("分类不能为空")
        if self.type is TransactionType.TRANSFER:
            if not self.to_account_id:
                raise ValueError("转账必须指定转入账户")
            if self.to_account_id == self.account_id:
                raise ValueError("转账转出与转入账户不能相同")
        else:
            if self.to_account_id:
                raise ValueError("非转账交易不能带转入账户")

    @classmethod
    def create(
        cls,
        tx_date: date | str,
        tx_type: TransactionType | str,
        amount: object,
        category: str,
        account_id: str,
        to_account_id: Optional[str] = None,
        note: Optional[str] = None,
        tx_id: Optional[str] = None,
    ) -> "Transaction":
        """工厂方法：生成新交易并分配 id。

        Raises:
            ValueError: 日期非法、金额非法或转账字段缺失。
        """
        if isinstance(tx_date, str):
            tx_date = date.fromisoformat(tx_date)
        if not isinstance(tx_date, date):
            raise ValueError(f"非法日期: {tx_date!r}")
        if isinstance(tx_type, str):
            tx_type = TransactionType(tx_type)
        return cls(
            id=tx_id or uuid.uuid4().hex[:12],
            date=tx_date,
            type=tx_type,
            amount=parse_amount(amount),
            category=category.strip(),
            account_id=account_id,
            to_account_id=to_account_id,
            note=note,
        )

    @property
    def month(self) -> str:
        """该交易所属月份，格式 ``YYYY-MM``。"""
        return self.date.strftime("%Y-%m")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "date": self.date.isoformat(),
            "type": self.type.value,
            "amount": format_amount(self.amount),
            "category": self.category,
            "account_id": self.account_id,
            "to_account_id": self.to_account_id,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Transaction":
        return cls(
            id=str(data["id"]),
            date=date.fromisoformat(str(data["date"])),
            type=TransactionType(str(data["type"])),
            amount=parse_amount(data["amount"]),
            category=str(data["category"]),
            account_id=str(data["account_id"]),
            to_account_id=(
                str(data["to_account_id"]) if data.get("to_account_id") else None
            ),
            note=data.get("note"),
        )


@dataclass
class Budget:
    """某分类的月度预算上限。

    Attributes:
        category: 分类名。
        limit: 月度上限（Decimal）。
    """

    category: str
    limit: Decimal

    def __post_init__(self) -> None:
        self.limit = parse_amount(self.limit)
        if self.limit < 0:
            raise ValueError("预算上限不能为负")
        if not self.category or not self.category.strip():
            raise ValueError("预算分类不能为空")

    @classmethod
    def create(cls, category: str, limit: object) -> "Budget":
        return cls(category=category.strip(), limit=parse_amount(limit))

    def to_dict(self) -> dict:
        return {"category": self.category, "limit": format_amount(self.limit)}

    @classmethod
    def from_dict(cls, data: dict) -> "Budget":
        return cls(category=str(data["category"]), limit=parse_amount(data["limit"]))
