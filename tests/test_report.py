"""report 单元测试。"""

import unittest
from decimal import Decimal
from pathlib import Path

from ledger_cli.report import build_report
from ledger_cli.service import LedgerService
from ledger_cli.storage import LedgerData

SCRATCH = Path(__file__).resolve().parent / ".scratch"


class ReportTestBase(unittest.TestCase):
    def setUp(self) -> None:
        import shutil

        self.case = SCRATCH / "report"
        if self.case.exists():
            shutil.rmtree(self.case, ignore_errors=True)
        self.case.mkdir(parents=True, exist_ok=True)
        self.path = self.case / "ledger.json"
        self.svc = LedgerService(self.path)
        self.data = self.svc.open()
        self.cash = self.svc.add_account(self.data, "现金", "cash", "1000")
        self.bank = self.svc.add_account(self.data, "银行卡", "debit", "0")

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.case, ignore_errors=True)

    def seed(self) -> None:
        self.svc.record(
            self.data, "2026-11-01", "income", "8000", "工资", self.cash.id
        )
        self.svc.record(
            self.data, "2026-11-03", "expense", "300", "餐饮", self.cash.id
        )
        self.svc.record(
            self.data, "2026-11-05", "expense", "150", "交通", self.cash.id
        )
        self.svc.record(
            self.data,
            "2026-11-07",
            "transfer",
            "500",
            "日常",
            self.cash.id,
            to_account_id=self.bank.id,
        )


class TestBuildReport(ReportTestBase):
    def test_report_has_four_sections(self) -> None:
        self.seed()
        report = build_report(self.svc, self.data, "2026-11")
        for section in (
            "## 一、账户余额",
            "## 二、收支汇总",
            "## 三、分类支出",
            "## 四、转账流水",
        ):
            self.assertIn(section, report)

    def test_currency_column_in_balance_table(self) -> None:
        self.svc.add_account(self.data, "美元账户", "debit", "0", "USD")
        self.seed()
        report = build_report(self.svc, self.data, "2026-11")
        self.assertIn("| 账户 | 币种 | 类型 |", report)
        self.assertIn("| 现金 | CNY | cash |", report)
        self.assertIn("| 美元账户 | USD | debit |", report)

    def test_income_and_expense_totals(self) -> None:
        self.seed()
        report = build_report(self.svc, self.data, "2026-11")
        self.assertIn("**8,000.00**", report)  # 收入合计
        self.assertIn("**450.00**", report)  # 300 + 150

    def test_balance_consistent_with_service(self) -> None:
        self.seed()
        report = build_report(self.svc, self.data, "2026-11")
        # 现金：1000 + 8000 - 300 - 150 - 500 = 8050
        self.assertIn("**8,050.00**", report)
        # 银行卡：0 + 500 = 500
        self.assertIn("**500.00**", report)

    def test_category_breakdown(self) -> None:
        self.seed()
        report = build_report(self.svc, self.data, "2026-11")
        self.assertIn("| 餐饮 | 300.00 |", report)
        self.assertIn("| 交通 | 150.00 |", report)

    def test_transfer_section_lists_flow(self) -> None:
        self.seed()
        report = build_report(self.svc, self.data, "2026-11")
        self.assertIn("| 2026-11-07 | 现金 | 银行卡 | 500.00 |", report)

    def test_empty_month_does_not_crash(self) -> None:
        report = build_report(self.svc, self.data, "2026-11")
        self.assertIn("本月无支出记录。", report)
        self.assertIn("本月无转账记录。", report)
        self.assertIn("**0.00**", report)

    def test_no_accounts_at_all(self) -> None:
        empty = LedgerData()
        report = build_report(self.svc, empty, "2026-11")
        self.assertIn("# 月度财务报表 2026-11", report)
        self.assertIn("本月无支出记录。", report)

    def test_other_month_excluded(self) -> None:
        self.seed()
        self.svc.record(
            self.data, "2026-10-01", "expense", "999", "餐饮", self.cash.id
        )
        report = build_report(self.svc, self.data, "2026-11")
        self.assertNotIn("999.00", report)

    def test_pipe_in_name_escaped(self) -> None:
        weird = self.svc.add_account(self.data, "账|户", "cash", "0")
        report = build_report(self.svc, self.data, "2026-11")
        self.assertIn("账\\|户", report)
        self.assertNotIn("| 账|户 |", report)

    def test_budget_alert_section(self) -> None:
        self.seed()
        self.svc.set_budget(self.data, "餐饮", "300")
        report = build_report(self.svc, self.data, "2026-11")
        self.assertIn("## 预算告警", report)
        self.assertIn("餐饮", report)

    def test_no_alert_section_when_healthy(self) -> None:
        self.seed()
        self.svc.set_budget(self.data, "餐饮", "100000")
        report = build_report(self.svc, self.data, "2026-11")
        self.assertNotIn("## 预算告警", report)

    def test_include_transfers_false(self) -> None:
        self.seed()
        report = build_report(
            self.svc, self.data, "2026-11", include_transfers=False
        )
        self.assertNotIn("## 四、转账流水", report)


if __name__ == "__main__":
    unittest.main()
