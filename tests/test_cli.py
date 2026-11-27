"""CLI 端到端测试：通过子进程调用 ``python -m ledger_cli``。"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRATCH = Path(__file__).resolve().parent / ".scratch"
SCRATCH.mkdir(exist_ok=True)


def run_cli(
    *args: str, data_path: Path, dry_run: bool = False
) -> subprocess.CompletedProcess:
    """在项目根目录调用 CLI，返回 CompletedProcess。"""
    env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    argv = [
        sys.executable, "-m", "ledger_cli", "--data", str(data_path),
        *(["--dry-run"] if dry_run else []),
        *args,
    ]
    result = subprocess.run(
        argv,
        cwd=str(ROOT),
        capture_output=True,
        env={**os.environ, **env},
    )
    return subprocess.CompletedProcess(
        result.args,
        result.returncode,
        result.stdout.decode("utf-8", errors="replace"),
        result.stderr.decode("utf-8", errors="replace"),
    )


class TestCliEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        import shutil

        self.case = SCRATCH / "cli"
        if self.case.exists():
            shutil.rmtree(self.case, ignore_errors=True)
        self.case.mkdir(parents=True, exist_ok=True)
        self.data = self.case / "ledger"

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.case, ignore_errors=True)

    def test_full_workflow(self) -> None:
        # 建账户
        result = run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "1000", data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run_cli(
            "account", "add", "--name", "银行卡", "--type", "debit",
            "--opening", "0", data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        # 查账户 id
        result = run_cli("account", "list", data_path=self.data)
        self.assertEqual(result.returncode, 0)
        self.assertIn("现金", result.stdout)

        # 记收入、支出、转账
        result = run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "income",
            "--amount", "8000", "--category", "工资", "--account", "现金",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run_cli(
            "tx", "add", "--date", "2026-11-03", "--type", "expense",
            "--amount", "300", "--category", "餐饮", "--account", "现金",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run_cli(
            "tx", "add", "--date", "2026-11-07", "--type", "transfer",
            "--amount", "500", "--category", "日常", "--account", "现金",
            "--to", "银行卡", data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        # 余额：现金 1000 + 8000 - 300 - 500 = 8200；银行卡 500
        result = run_cli("balance", "--account", "现金", data_path=self.data)
        self.assertEqual(result.returncode, 0)
        self.assertIn("8200", result.stdout)
        result = run_cli("balance", "--account", "银行卡", data_path=self.data)
        self.assertIn("500", result.stdout)

        # 查询
        result = run_cli(
            "tx", "list", "--month", "2026-11", "--category", "餐饮",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("300", result.stdout)

        # 报表
        report_path = self.case / "report.md"
        result = run_cli(
            "report", "--month", "2026-11", "--out", str(report_path),
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        text = report_path.read_text(encoding="utf-8")
        self.assertIn("# 月度财务报表 2026-11", text)
        self.assertIn("## 一、账户余额", text)
        self.assertIn("## 二、收支汇总", text)
        self.assertIn("## 三、分类支出", text)
        self.assertIn("## 四、转账流水", text)

    def test_budget_workflow(self) -> None:
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        result = run_cli(
            "budget", "set", "--category", "餐饮", "--limit", "100",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "expense",
            "--amount", "110", "--category", "餐饮", "--account", "现金",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        result = run_cli(
            "budget", "check", "--month", "2026-11", data_path=self.data,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("超预算", result.stdout)

    def test_budget_warn_exit_zero(self) -> None:
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        run_cli(
            "budget", "set", "--category", "餐饮", "--limit", "100",
            data_path=self.data,
        )
        run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "expense",
            "--amount", "85", "--category", "餐饮", "--account", "现金",
            data_path=self.data,
        )
        result = run_cli(
            "budget", "check", "--month", "2026-11", data_path=self.data,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("接近预算", result.stdout)

    def test_corrupt_file_gives_clear_error(self) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "index.json").write_text("{ broken json", encoding="utf-8")
        result = run_cli("account", "list", data_path=self.data)
        self.assertEqual(result.returncode, 1)
        self.assertIn("损坏", result.stderr)
        # 原文件未被覆盖
        self.assertIn(
            "{ broken json", (self.data / "index.json").read_text(encoding="utf-8")
        )

    def test_legacy_file_migrated_on_first_access(self) -> None:
        """旧版单文件首次访问自动迁移为目录布局，旧文件保留 .legacy。"""
        import json as jsonlib

        legacy = self.case / "ledger.json"
        payload = {
            "version": 1,
            "accounts": [
                {
                    "id": "acc000000001",
                    "name": "现金",
                    "type": "cash",
                    "opening_balance": "1000",
                    "currency": "CNY",
                }
            ],
            "transactions": [],
            "budgets": [],
        }
        legacy.write_text(jsonlib.dumps(payload, ensure_ascii=False), encoding="utf-8")
        result = run_cli("account", "list", data_path=legacy)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("现金", result.stdout)
        # 新布局已建立，旧文件改名保留
        self.assertTrue((self.case / "ledger" / "index.json").is_file())
        self.assertTrue(legacy.with_suffix(".legacy").is_file())

    def test_duplicate_account_rejected(self) -> None:
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        result = run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("已存在", result.stderr)

    def test_transfer_without_target_rejected(self) -> None:
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        result = run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "transfer",
            "--amount", "100", "--category", "日常", "--account", "现金",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("转入账户", result.stderr)

    def test_unknown_account_rejected(self) -> None:
        result = run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "expense",
            "--amount", "10", "--category", "餐饮", "--account", "ghost",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("账户不存在", result.stderr)

    def test_malformed_amount_rejected(self) -> None:
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        result = run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "expense",
            "--amount", "abc", "--category", "餐饮", "--account", "现金",
            data_path=self.data,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("无法解析金额", result.stderr)

    def test_currency_option_on_account_add(self) -> None:
        result = run_cli(
            "account", "add", "--name", "美元账户", "--type", "debit",
            "--opening", "0", "--currency", "USD", data_path=self.data,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("币种 USD", result.stdout)
        listing = run_cli("account", "list", data_path=self.data)
        self.assertIn("USD", listing.stdout)

    def test_default_currency_is_cny(self) -> None:
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        listing = run_cli("account", "list", data_path=self.data)
        self.assertIn("CNY", listing.stdout)

    def test_cross_currency_transfer_rejected(self) -> None:
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "0", data_path=self.data,
        )
        run_cli(
            "account", "add", "--name", "美元账户", "--type", "debit",
            "--opening", "0", "--currency", "USD", data_path=self.data,
        )
        result = run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "transfer",
            "--amount", "100", "--category", "日常",
            "--account", "现金", "--to", "美元账户", data_path=self.data,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("跨币种", result.stderr)
        # 拒绝后数据文件不得留下交易
        from ledger_cli.storage import load

        self.assertEqual(load(self.data).transactions, [])

    def test_invalid_currency_rejected(self) -> None:
        result = run_cli(
            "account", "add", "--name", "外币", "--type", "cash",
            "--opening", "0", "--currency", "CN", data_path=self.data,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("币种", result.stderr)


class TestDryRun(unittest.TestCase):
    """--dry-run：写操作只回显将发生的变更，不写任何文件。"""

    def setUp(self) -> None:
        import shutil

        self.case = SCRATCH / "dryrun"
        if self.case.exists():
            shutil.rmtree(self.case, ignore_errors=True)
        self.case.mkdir(parents=True, exist_ok=True)
        self.data = self.case / "ledger"

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.case, ignore_errors=True)

    def _seed(self) -> None:
        """先用真实写入建立基础数据，再进入 dry-run 场景。"""
        run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "1000", data_path=self.data,
        )
        run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "income",
            "--amount", "5000", "--category", "工资", "--account", "现金",
            data_path=self.data,
        )

    def test_dry_run_on_empty_store_creates_nothing(self) -> None:
        result = run_cli(
            "account", "add", "--name", "现金", "--type", "cash",
            "--opening", "1000", data_path=self.data, dry_run=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("将创建账户", result.stdout)
        self.assertIn("未写入任何文件", result.stdout)
        # 连数据目录都不该出现
        self.assertFalse(self.data.exists())

    def test_dry_run_tx_not_persisted(self) -> None:
        self._seed()
        result = run_cli(
            "tx", "add", "--date", "2026-11-03", "--type", "expense",
            "--amount", "300", "--category", "餐饮", "--account", "现金",
            data_path=self.data, dry_run=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("将记支出", result.stdout)
        from ledger_cli.storage import load

        self.assertEqual(len(load(self.data).transactions), 1)

    def test_dry_run_budget_not_persisted(self) -> None:
        self._seed()
        result = run_cli(
            "budget", "set", "--category", "餐饮", "--limit", "400",
            data_path=self.data, dry_run=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("将设置预算", result.stdout)
        from ledger_cli.storage import load

        self.assertEqual(load(self.data).budgets, [])

    def test_dry_run_report_out_not_written(self) -> None:
        self._seed()
        out = self.case / "report.md"
        result = run_cli(
            "report", "--month", "2026-11", "--out", str(out),
            data_path=self.data, dry_run=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("# 月度财务报表 2026-11", result.stdout)
        self.assertIn("未写入报表文件", result.stdout)
        self.assertFalse(out.exists())

    def test_dry_run_reads_existing_store_without_writing(self) -> None:
        self._seed()
        result = run_cli(
            "tx", "add", "--date", "2026-11-03", "--type", "expense",
            "--amount", "300", "--category", "餐饮", "--account", "现金",
            data_path=self.data, dry_run=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("将记支出", result.stdout)
        # 已有数据不受影响：1000 初始 + 5000 收入 = 6000
        result = run_cli("balance", "--account", "现金", data_path=self.data)
        self.assertIn("6000", result.stdout)

    def test_dry_run_still_validates(self) -> None:
        result = run_cli(
            "tx", "add", "--date", "2026-11-01", "--type", "expense",
            "--amount", "10", "--category", "餐饮", "--account", "ghost",
            data_path=self.data, dry_run=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("账户不存在", result.stderr)
        self.assertFalse(self.data.exists())

    def test_dry_run_does_not_migrate_legacy_file(self) -> None:
        """dry-run 是只读语义：旧文件不得被迁移改名。"""
        import json as jsonlib

        legacy = self.case / "ledger.json"
        payload = {
            "version": 1,
            "accounts": [
                {
                    "id": "acc000000001",
                    "name": "现金",
                    "type": "cash",
                    "opening_balance": "1000",
                    "currency": "CNY",
                }
            ],
            "transactions": [],
            "budgets": [],
        }
        legacy.write_text(jsonlib.dumps(payload, ensure_ascii=False), encoding="utf-8")
        result = run_cli("account", "list", data_path=legacy, dry_run=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("现金", result.stdout)
        # 旧文件原样保留，未迁移出目录
        self.assertTrue(legacy.is_file())
        self.assertFalse(legacy.with_suffix(".legacy").exists())
        self.assertFalse((self.case / "ledger").exists())


if __name__ == "__main__":
    unittest.main()
