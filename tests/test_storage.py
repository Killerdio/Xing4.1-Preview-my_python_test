"""storage 单元测试（多文件布局）。"""

import json
import shutil
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from ledger_cli.models import Account, AccountType, Budget, Transaction
from ledger_cli.storage import (
    LedgerData,
    StorageError,
    canonical_store_path,
    default_data_path,
    initialize,
    load,
    save,
)


# Windows 沙箱可能拒绝系统 Temp 目录的权限操作，测试改用项目内临时目录。
SCRATCH = Path(__file__).resolve().parent / ".scratch"
SCRATCH.mkdir(exist_ok=True)


class TempDir:
    """测试用临时目录。

    刻意不用 ``mkdtemp``：沙箱里 mkdtemp 建出的目录会继承受限 ACL，
    后续写入被拒；普通 mkdir 目录可正常读写。
    """

    counter = 0

    def __init__(self) -> None:
        TempDir.counter += 1
        self.path = SCRATCH / f"case{TempDir.counter}"
        self.path.mkdir(parents=True, exist_ok=True)

    def cleanup(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)


class TestSaveLoad(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TempDir()
        self.store = self._tmp.path / "ledger"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _sample(self) -> LedgerData:
        # 固定 id：让文件名可预测（Account.create 会随机分配 id）
        acc1 = Account(
            id="acc000000001", name="现金", type=AccountType.CASH, opening_balance="100"
        )
        acc2 = Account(
            id="acc000000002", name="银行卡", type=AccountType.DEBIT, opening_balance="0"
        )
        tx1 = Transaction.create("2026-11-01", "income", "5000", "工资", acc1.id)
        tx2 = Transaction.create(
            "2026-11-02", "transfer", "200", "日常", acc1.id, to_account_id=acc2.id
        )
        tx3 = Transaction.create("2026-11-03", "expense", "50", "餐饮", acc2.id)
        return LedgerData(
            accounts=[acc1, acc2],
            transactions=[tx1, tx2, tx3],
            budgets=[Budget.create("餐饮", "300")],
        )

    def test_save_then_load_roundtrip(self) -> None:
        data = self._sample()
        save(data, self.store)
        loaded = load(self.store)
        self.assertEqual(len(loaded.accounts), 2)
        self.assertEqual(len(loaded.transactions), 3)
        self.assertEqual(loaded.account_by_id(loaded.accounts[0].id).name, "现金")
        self.assertEqual(loaded.transactions[1].to_account_id, loaded.accounts[1].id)
        self.assertEqual(
            loaded.budget_by_category("餐饮").limit, Decimal("300")
        )

    def test_layout_files(self) -> None:
        save(self._sample(), self.store)
        self.assertTrue((self.store / "index.json").is_file())
        listed = json.loads(
            (self.store / "index.json").read_text(encoding="utf-8")
        )["accounts"]
        self.assertEqual(len(listed), 2)
        for entry in listed:
            self.assertTrue((self.store / "accounts" / entry["file"]).is_file())

    def test_transactions_split_per_account_file(self) -> None:
        """转账记在转出账户文件；转入账户文件不含该笔转账。"""
        data = self._sample()
        save(data, self.store)
        acc1_file = self.store / "accounts" / f"{data.accounts[0].id}.json"
        acc2_file = self.store / "accounts" / f"{data.accounts[1].id}.json"
        payload1 = json.loads(acc1_file.read_text(encoding="utf-8"))
        payload2 = json.loads(acc2_file.read_text(encoding="utf-8"))
        self.assertEqual(len(payload1["transactions"]), 2)  # income + transfer
        self.assertEqual(len(payload2["transactions"]), 1)  # expense only
        self.assertEqual(payload1["account"]["name"], "现金")

    def test_save_failure_keeps_index(self) -> None:
        save(self._sample(), self.store)
        index_before = (self.store / "index.json").read_text(encoding="utf-8")
        with mock.patch(
            "ledger_cli.storage.os.replace", side_effect=OSError("boom")
        ) as patched:
            with self.assertRaises(OSError):
                save(self._sample(), self.store)
            patched.assert_called()
        self.assertEqual(
            (self.store / "index.json").read_text(encoding="utf-8"),
            index_before,
        )
        leftovers = list(self.store.rglob(".*.tmp"))
        self.assertEqual(leftovers, [])

    def test_load_missing_dir(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load(self.store)

    def test_load_corrupted_index(self) -> None:
        self.store.mkdir(parents=True, exist_ok=True)
        (self.store / "index.json").write_text("{ not json !!", encoding="utf-8")
        with self.assertRaises(StorageError) as ctx:
            load(self.store)
        self.assertIn("损坏", str(ctx.exception))

    def test_load_index_wrong_top_level(self) -> None:
        self.store.mkdir(parents=True, exist_ok=True)
        (self.store / "index.json").write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        with self.assertRaises(StorageError):
            load(self.store)

    def test_load_index_missing_version(self) -> None:
        self.store.mkdir(parents=True, exist_ok=True)
        (self.store / "index.json").write_text(
            json.dumps({"accounts": [], "budgets": []}),
            encoding="utf-8",
        )
        with self.assertRaises(StorageError):
            load(self.store)

    def test_load_index_future_version(self) -> None:
        self.store.mkdir(parents=True, exist_ok=True)
        (self.store / "index.json").write_text(
            json.dumps({"version": 999, "accounts": [], "budgets": []}),
            encoding="utf-8",
        )
        with self.assertRaises(StorageError) as ctx:
            load(self.store)
        self.assertIn("升级", str(ctx.exception))

    def test_load_bad_account_file(self) -> None:
        save(self._sample(), self.store)
        acc_file = self.store / "accounts" / f"{self._sample().accounts[0].id}.json"
        acc_file.write_text(json.dumps({"version": 1}), encoding="utf-8")
        with self.assertRaises(StorageError):
            load(self.store)

    def test_load_account_id_mismatch(self) -> None:
        data = self._sample()
        save(data, self.store)
        acc_file = self.store / "accounts" / f"{data.accounts[0].id}.json"
        payload = json.loads(acc_file.read_text(encoding="utf-8"))
        payload["account"]["id"] = "hacker"
        acc_file.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(StorageError) as ctx:
            load(self.store)
        self.assertIn("与索引不符", str(ctx.exception))

    def test_load_unknown_account_file_rejected(self) -> None:
        """索引未登记的账户文件必须报错，不得静默丢弃。"""
        save(self._sample(), self.store)
        stray = self.store / "accounts" / "999999999999.json"
        stray.write_text(
            json.dumps(
                {
                    "version": 1,
                    "account": Account.create("孤儿", "cash", "0").to_dict(),
                    "transactions": [],
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(StorageError) as ctx:
            load(self.store)
        self.assertIn("未登记", str(ctx.exception))

    def test_load_bad_transaction_amount(self) -> None:
        save(self._sample(), self.store)
        acc_file = self.store / "accounts" / f"{self._sample().accounts[0].id}.json"
        payload = json.loads(acc_file.read_text(encoding="utf-8"))
        payload["transactions"][0]["amount"] = "abc"
        acc_file.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(StorageError):
            load(self.store)

    def test_initialize_creates_layout(self) -> None:
        data = initialize(self.store)
        self.assertEqual(len(data.accounts), 0)
        self.assertTrue((self.store / "index.json").is_file())
        self.assertTrue((self.store / "accounts").is_dir())
        again = load(self.store)
        self.assertEqual(len(again.accounts), 0)

    def test_initialize_loads_existing(self) -> None:
        save(self._sample(), self.store)
        data = initialize(self.store)
        self.assertEqual(len(data.transactions), 3)


class TestMigration(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TempDir()
        self.legacy = self._tmp.path / "ledger.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _legacy_payload(self) -> str:
        acc1 = Account.create("现金", "cash", "100")
        acc2 = Account.create("银行卡", "debit", "0")
        tx1 = Transaction.create("2026-11-01", "income", "5000", "工资", acc1.id)
        tx2 = Transaction.create(
            "2026-11-02", "transfer", "200", "日常", acc1.id, to_account_id=acc2.id
        )
        payload = {
            "version": 1,
            "accounts": [acc1.to_dict(), acc2.to_dict()],
            "transactions": [tx1.to_dict(), tx2.to_dict()],
            "budgets": [Budget.create("餐饮", "300").to_dict()],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def setUp(self) -> None:
        self._tmp = TempDir()
        self.legacy = self._tmp.path / "ledger.json"
        # 一次生成复用：Account.create 会随机分配 id，两次调用内容必然不同
        self.payload = self._legacy_payload()

    def _legacy_payload(self) -> str:
        acc1 = Account.create("现金", "cash", "100")
        acc2 = Account.create("银行卡", "debit", "0")
        tx1 = Transaction.create("2026-11-01", "income", "5000", "工资", acc1.id)
        tx2 = Transaction.create(
            "2026-11-02", "transfer", "200", "日常", acc1.id, to_account_id=acc2.id
        )
        payload = {
            "version": 1,
            "accounts": [acc1.to_dict(), acc2.to_dict()],
            "transactions": [tx1.to_dict(), tx2.to_dict()],
            "budgets": [Budget.create("餐饮", "300").to_dict()],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def test_migration_splits_files_and_keeps_legacy(self) -> None:
        self.legacy.write_text(self.payload, encoding="utf-8")
        store = canonical_store_path(self.legacy)
        self.assertTrue(store.is_dir())
        data = load(store)
        self.assertEqual(len(data.accounts), 2)
        self.assertEqual(len(data.transactions), 2)
        self.assertEqual(data.budget_by_category("餐饮").limit, Decimal("300"))
        # 旧文件改名保留，不删除
        self.assertTrue(self.legacy.with_suffix(".legacy").is_file())
        self.assertFalse(self.legacy.exists())

    def test_migration_is_idempotent_after_success(self) -> None:
        self.legacy.write_text(self.payload, encoding="utf-8")
        store = canonical_store_path(self.legacy)
        # 再次调用：目录已存在，直接返回，不重复迁移
        again = canonical_store_path(self.legacy)
        self.assertEqual(again, store)

    def test_migration_failure_keeps_legacy_intact(self) -> None:
        self.legacy.write_text(self.payload, encoding="utf-8")
        with mock.patch(
            "ledger_cli.storage._atomic_write",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                canonical_store_path(self.legacy)
        # 旧文件原样不动，且不留半成品目录
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), self.payload)
        self.assertFalse((self._tmp.path / "ledger").exists())

    def test_corrupt_legacy_not_migrated(self) -> None:
        self.legacy.write_text("{ broken", encoding="utf-8")
        with self.assertRaises(StorageError):
            canonical_store_path(self.legacy)
        self.assertEqual(self.legacy.read_text(encoding="utf-8"), "{ broken")


class TestMisc(unittest.TestCase):
    def test_default_data_path_is_directory(self) -> None:
        path = default_data_path()
        self.assertEqual(path.name, "ledger")
        self.assertEqual(path.parent.name, ".ledger-cli")

    def test_legacy_file_load_readonly(self) -> None:
        """load() 对旧文件只读加载，不触发迁移。"""
        tmp = TempDir()
        try:
            legacy = tmp.path / "ledger.json"
            legacy.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "accounts": [],
                        "transactions": [],
                        "budgets": [],
                    }
                ),
                encoding="utf-8",
            )
            data = load(legacy)
            self.assertEqual(data.accounts, [])
            # 没有迁移副作用
            self.assertFalse((tmp.path / "ledger").exists())
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
