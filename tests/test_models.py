"""models 单元测试。"""

import unittest
from datetime import date
from decimal import Decimal

from ledger_cli.models import (
    Account,
    AccountType,
    Budget,
    Transaction,
    TransactionType,
    format_amount,
    parse_amount,
)


class TestParseAmount(unittest.TestCase):
    def test_string_parse(self) -> None:
        self.assertEqual(parse_amount("12.50"), Decimal("12.50"))

    def test_int_parse(self) -> None:
        self.assertEqual(parse_amount(100), Decimal("100"))

    def test_decimal_passthrough(self) -> None:
        self.assertEqual(parse_amount(Decimal("0.1")), Decimal("0.1"))

    def test_empty_rejected(self) -> None:
        for bad in ("", "   ", None):
            with self.assertRaises(ValueError):
                parse_amount(bad)

    def test_garbage_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_amount("abc")

    def test_bool_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_amount(True)

    def test_float_rejected_when_imprecise(self) -> None:
        # 0.1 在二进制浮点里不可精确表示
        with self.assertRaises(ValueError):
            parse_amount(0.1)

    def test_float_exact_allowed(self) -> None:
        # 0.5 是二进制可精确表示的
        self.assertEqual(parse_amount(0.5), Decimal("0.5"))

    def test_format_amount(self) -> None:
        self.assertEqual(format_amount(Decimal("12.500")), "12.5")
        self.assertEqual(format_amount(Decimal("100")), "100")
        self.assertEqual(format_amount(Decimal("0.300")), "0.3")


class TestAccount(unittest.TestCase):
    def test_create_assigns_id(self) -> None:
        acc = Account.create("现金", "cash", "100")
        self.assertTrue(acc.id)
        self.assertEqual(acc.name, "现金")
        self.assertEqual(acc.type, AccountType.CASH)
        self.assertEqual(acc.opening_balance, Decimal("100"))

    def test_empty_name_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Account.create("   ", "cash", "0")

    def test_roundtrip(self) -> None:
        acc = Account.create("银行卡", AccountType.DEBIT, "1234.56")
        restored = Account.from_dict(acc.to_dict())
        self.assertEqual(acc.id, restored.id)
        self.assertEqual(acc.name, restored.name)
        self.assertEqual(acc.type, restored.type)
        self.assertEqual(acc.opening_balance, restored.opening_balance)

    def test_negative_opening_allowed(self) -> None:
        acc = Account.create("信用卡", "credit", "-500")
        self.assertEqual(acc.opening_balance, Decimal("-500"))

    def test_default_currency_is_cny(self) -> None:
        acc = Account.create("现金", "cash", "100")
        self.assertEqual(acc.currency, "CNY")

    def test_custom_currency(self) -> None:
        acc = Account.create("美元账户", "debit", "100", "USD")
        self.assertEqual(acc.currency, "USD")

    def test_currency_lowercase_normalized(self) -> None:
        acc = Account.create("日元账户", "cash", "100", "jpy")
        self.assertEqual(acc.currency, "JPY")

    def test_invalid_currency_rejected(self) -> None:
        for bad in ("CN", "CN1", "人民币", "", 123):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    Account.create("外币", "cash", "0", bad)

    def test_roundtrip_with_currency(self) -> None:
        acc = Account.create("美元账户", "debit", "1234.56", "USD")
        restored = Account.from_dict(acc.to_dict())
        self.assertEqual(acc.currency, restored.currency)
        self.assertEqual(acc.opening_balance, restored.opening_balance)

    def test_legacy_dict_without_currency_defaults_cny(self) -> None:
        """旧版本数据文件没有 currency 字段，读取时须回退为 CNY。"""
        legacy = {
            "id": "abc123",
            "name": "现金",
            "type": "cash",
            "opening_balance": "100",
        }
        acc = Account.from_dict(legacy)
        self.assertEqual(acc.currency, "CNY")

    def test_currency_in_serialized_dict(self) -> None:
        acc = Account.create("美元账户", "debit", "100", "USD")
        self.assertEqual(acc.to_dict()["currency"], "USD")


class TestTransaction(unittest.TestCase):
    def test_create_income(self) -> None:
        tx = Transaction.create(
            date(2026, 11, 1), "income", "5000", "工资", "acc1"
        )
        self.assertEqual(tx.type, TransactionType.INCOME)
        self.assertIsNone(tx.to_account_id)
        self.assertEqual(tx.month, "2026-11")

    def test_create_transfer_requires_target(self) -> None:
        with self.assertRaises(ValueError):
            Transaction.create(
                date(2026, 11, 1), "transfer", "100", "日常", "acc1"
            )

    def test_transfer_same_account_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Transaction.create(
                date(2026, 11, 1),
                "transfer",
                "100",
                "日常",
                "acc1",
                to_account_id="acc1",
            )

    def test_non_transfer_with_target_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Transaction.create(
                date(2026, 11, 1), "expense", "10", "餐饮", "acc1", to_account_id="acc2"
            )

    def test_zero_amount_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Transaction.create(date(2026, 11, 1), "expense", "0", "餐饮", "acc1")

    def test_negative_amount_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Transaction.create(date(2026, 11, 1), "expense", "-5", "餐饮", "acc1")

    def test_empty_category_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Transaction.create(date(2026, 11, 1), "expense", "5", "  ", "acc1")

    def test_invalid_date_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Transaction.create("2026-13-01", "expense", "5", "餐饮", "acc1")

    def test_roundtrip(self) -> None:
        tx = Transaction.create(
            date(2026, 11, 15),
            "transfer",
            "200.00",
            "日常",
            "acc1",
            to_account_id="acc2",
            note="还卡",
        )
        restored = Transaction.from_dict(tx.to_dict())
        self.assertEqual(tx.id, restored.id)
        self.assertEqual(tx.date, restored.date)
        self.assertEqual(tx.type, restored.type)
        self.assertEqual(tx.amount, restored.amount)
        self.assertEqual(tx.account_id, restored.account_id)
        self.assertEqual(tx.to_account_id, restored.to_account_id)
        self.assertEqual(tx.note, restored.note)


class TestBudget(unittest.TestCase):
    def test_create(self) -> None:
        b = Budget.create("餐饮", "2000")
        self.assertEqual(b.category, "餐饮")
        self.assertEqual(b.limit, Decimal("2000"))

    def test_negative_limit_rejected(self) -> None:
        with self.assertRaises(ValueError):
            Budget.create("餐饮", "-1")

    def test_roundtrip(self) -> None:
        b = Budget.create("餐饮", "2000")
        self.assertEqual(Budget.from_dict(b.to_dict()).limit, b.limit)


if __name__ == "__main__":
    unittest.main()
