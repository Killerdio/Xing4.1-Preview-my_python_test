"""service 单元测试。"""

import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from ledger_cli.models import TransactionType
from ledger_cli.service import LedgerService
from ledger_cli.storage import LedgerData, StorageError

SCRATCH = Path(__file__).resolve().parent / ".scratch"
SCRATCH.mkdir(exist_ok=True)


class ServiceTestBase(unittest.TestCase):
    def setUp(self) -> None:
        import shutil

        self.case = SCRATCH / "svc"
        if self.case.exists():
            shutil.rmtree(self.case, ignore_errors=True)
        self.case.mkdir(parents=True, exist_ok=True)
        self.path = self.case / "ledger"
        self.svc = LedgerService(self.path)
        self.data = self.svc.open()
        self.cash = self.svc.add_account(self.data, "现金", "cash", "500")
        self.bank = self.svc.add_account(self.data, "银行卡", "debit", "1000")

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.case, ignore_errors=True)


class TestAccounts(ServiceTestBase):
    def test_add_and_persist(self) -> None:
        self.assertEqual(len(self.data.accounts), 2)
        # 重新打开后账户仍在
        reopened = self.svc.open()
        self.assertEqual(len(reopened.accounts), 2)

    def test_duplicate_name_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.svc.add_account(self.data, "现金", "cash", "0")
        self.assertIn("已存在", str(ctx.exception))
        # 失败不应落盘
        self.assertEqual(len(self.data.accounts), 2)

    def test_remove_account(self) -> None:
        self.svc.remove_account(self.data, self.cash.id)
        self.assertEqual(len(self.data.accounts), 1)

    def test_remove_unknown_account(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.remove_account(self.data, "nope")

    def test_remove_account_with_transactions_rejected(self) -> None:
        self.svc.record(
            self.data, "2026-11-01", "income", "100", "工资", self.cash.id
        )
        with self.assertRaises(ValueError) as ctx:
            self.svc.remove_account(self.data, self.cash.id)
        self.assertIn("交易", str(ctx.exception))


class TestTransactions(ServiceTestBase):
    def test_record_income_updates_balance(self) -> None:
        self.svc.record(
            self.data, "2026-11-01", "income", "1500.50", "工资", self.cash.id
        )
        self.assertEqual(self.svc.balance(self.data, self.cash.id), Decimal("2000.50"))

    def test_record_expense(self) -> None:
        self.svc.record(
            self.data, "2026-11-01", "expense", "120", "餐饮", self.cash.id
        )
        self.assertEqual(self.svc.balance(self.data, self.cash.id), Decimal("380"))

    def test_transfer_moves_between_accounts(self) -> None:
        before_cash = self.svc.balance(self.data, self.cash.id)
        before_bank = self.svc.balance(self.data, self.bank.id)
        self.svc.record(
            self.data,
            "2026-11-02",
            "transfer",
            "300",
            "日常",
            self.cash.id,
            to_account_id=self.bank.id,
        )
        self.assertEqual(self.svc.balance(self.data, self.cash.id), before_cash - 300)
        self.assertEqual(self.svc.balance(self.data, self.bank.id), before_bank + 300)

    def test_transfer_to_unknown_account(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.record(
                self.data,
                "2026-11-02",
                "transfer",
                "300",
                "日常",
                self.cash.id,
                to_account_id="ghost",
            )

    def test_cross_currency_transfer_rejected(self) -> None:
        usd = self.svc.add_account(
            self.data, "美元账户", "debit", "0", "USD"
        )
        with self.assertRaises(ValueError) as ctx:
            self.svc.record(
                self.data,
                "2026-11-02",
                "transfer",
                "300",
                "日常",
                self.cash.id,
                to_account_id=usd.id,
            )
        self.assertIn("跨币种", str(ctx.exception))
        # 拒绝后不得留下任何交易记录
        self.assertEqual(self.data.transactions, [])

    def test_add_account_with_currency_persisted(self) -> None:
        usd = self.svc.add_account(
            self.data, "美元账户", "debit", "100", "USD"
        )
        self.assertEqual(usd.currency, "USD")
        reloaded = self.svc.open()
        restored = reloaded.account_by_id(usd.id)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.currency, "USD")

    def test_transfer_without_target(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            self.svc.record(
                self.data, "2026-11-02", "transfer", "300", "日常", self.cash.id
            )
        self.assertIn("转入账户", str(ctx.exception))

    def test_expense_on_unknown_account(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.record(
                self.data, "2026-11-02", "expense", "10", "餐饮", "ghost"
            )

    def test_invalid_type_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.record(
                self.data, "2026-11-02", "explode", "10", "餐饮", self.cash.id
            )

    def test_transfer_not_counted_as_expense(self) -> None:
        """转账是资金搬家，不应计入分类支出。"""
        self.svc.record(
            self.data,
            "2026-11-02",
            "transfer",
            "500",
            "餐饮",
            self.cash.id,
            to_account_id=self.bank.id,
        )
        self.assertEqual(
            self.svc.category_spending(self.data, "2026-11", "餐饮"),
            Decimal("0"),
        )

    def test_delete_transaction(self) -> None:
        tx = self.svc.record(
            self.data, "2026-11-01", "expense", "50", "餐饮", self.cash.id
        )
        self.svc.delete_transaction(self.data, tx.id)
        self.assertEqual(self.svc.query(self.data, month="2026-11"), [])

    def test_delete_unknown_transaction(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.delete_transaction(self.data, "ghost")


class TestQuery(ServiceTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.svc.record(
            self.data, "2026-11-01", "income", "5000", "工资", self.cash.id
        )
        self.svc.record(
            self.data, "2026-11-05", "expense", "100", "餐饮", self.cash.id
        )
        self.svc.record(
            self.data, "2026-11-06", "expense", "200", "交通", self.bank.id
        )
        self.svc.record(
            self.data,
            "2026-10-30",
            "expense",
            "300",
            "餐饮",
            self.cash.id,
        )
        self.svc.record(
            self.data,
            "2026-11-10",
            "transfer",
            "400",
            "日常",
            self.cash.id,
            to_account_id=self.bank.id,
        )

    def test_query_by_month(self) -> None:
        results = self.svc.query(self.data, month="2026-11")
        self.assertEqual(len(results), 4)

    def test_query_by_account(self) -> None:
        # 转账以 cash 为转出账户，account_id 即 cash，故计入
        results = self.svc.query(self.data, account_id=self.cash.id)
        self.assertEqual(len(results), 4)

    def test_query_by_category(self) -> None:
        results = self.svc.query(self.data, category="餐饮")
        self.assertEqual(len(results), 2)

    def test_query_combined_filters(self) -> None:
        results = self.svc.query(
            self.data, month="2026-11", account_id=self.cash.id, category="餐饮"
        )
        self.assertEqual(len(results), 1)

    def test_query_by_type(self) -> None:
        results = self.svc.query(
            self.data, month="2026-11", tx_type=TransactionType.TRANSFER
        )
        self.assertEqual(len(results), 1)

    def test_query_no_match(self) -> None:
        self.assertEqual(self.svc.query(self.data, month="2020-01"), [])


class TestBudgets(ServiceTestBase):
    def test_alerts_warn_and_over(self) -> None:
        self.svc.set_budget(self.data, "餐饮", "100")
        self.svc.set_budget(self.data, "交通", "1000")
        self.svc.record(
            self.data, "2026-11-01", "expense", "85", "餐饮", self.cash.id
        )  # 85% -> warn
        self.svc.record(
            self.data, "2026-11-02", "expense", "110", "交通", self.cash.id
        )  # 11% -> ok
        alerts = self.svc.budget_alerts(self.data, "2026-11")
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["category"], "餐饮")
        self.assertEqual(alerts[0]["level"], "warn")

    def test_alerts_over(self) -> None:
        self.svc.set_budget(self.data, "餐饮", "100")
        self.svc.record(
            self.data, "2026-11-01", "expense", "100", "餐饮", self.cash.id
        )
        self.svc.record(
            self.data, "2026-11-02", "expense", "50", "餐饮", self.cash.id
        )
        alerts = self.svc.budget_alerts(self.data, "2026-11")
        self.assertEqual(alerts[0]["level"], "over")

    def test_exactly_80_is_warn(self) -> None:
        self.svc.set_budget(self.data, "餐饮", "100")
        self.svc.record(
            self.data, "2026-11-01", "expense", "80", "餐饮", self.cash.id
        )
        self.assertEqual(len(self.svc.budget_alerts(self.data, "2026-11")), 1)

    def test_alerts_ignore_other_month(self) -> None:
        self.svc.set_budget(self.data, "餐饮", "100")
        self.svc.record(
            self.data, "2026-10-01", "expense", "999", "餐饮", self.cash.id
        )
        self.assertEqual(self.svc.budget_alerts(self.data, "2026-11"), [])

    def test_update_existing_budget(self) -> None:
        first = self.svc.set_budget(self.data, "餐饮", "100")
        second = self.svc.set_budget(self.data, "餐饮", "200")
        self.assertIs(first, second)
        self.assertEqual(len(self.data.budgets), 1)

    def test_remove_budget(self) -> None:
        self.svc.set_budget(self.data, "餐饮", "100")
        self.svc.remove_budget(self.data, "餐饮")
        self.assertEqual(self.data.budgets, [])

    def test_remove_unknown_budget(self) -> None:
        with self.assertRaises(ValueError):
            self.svc.remove_budget(self.data, "餐饮")


class TestDryRun(unittest.TestCase):
    """--dry-run：service 层只改内存，磁盘零写入。"""

    def test_dry_run_never_touches_disk(self) -> None:
        import shutil

        case = SCRATCH / "dryrun"
        if case.exists():
            shutil.rmtree(case, ignore_errors=True)
        case.mkdir(parents=True, exist_ok=True)
        try:
            svc = LedgerService(case / "ledger", dry_run=True)
            data = svc.open()
            self.assertEqual(data.accounts, [])
            # open 不创建目录
            self.assertFalse((case / "ledger").exists())
            account = svc.add_account(data, "现金", "cash", "100")
            self.assertEqual(len(data.accounts), 1)
            # 写操作后磁盘上仍无任何痕迹
            self.assertFalse((case / "ledger").exists())
            self.assertEqual(len(svc.open().accounts), 0)
        finally:
            shutil.rmtree(case, ignore_errors=True)


class TestPersistence(ServiceTestBase):
    def test_corrupt_file_raises_on_open(self) -> None:
        (self.path / "index.json").write_text("{ broken", encoding="utf-8")
        with self.assertRaises(StorageError):
            self.svc.open()


if __name__ == "__main__":
    unittest.main()
