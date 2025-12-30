from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import db as db_mod
from app.ledger import (
    Account,
    Item,
    JournalEntryInput,
    JournalLineInput,
    add_account,
    add_item,
    delete_purchase,
    parse_amount_to_cents,
    post_journal_entry,
    record_purchase,
)
from app.reports import (
    balance_sheet_as_of_year_end,
    cash_summary,
    inventory_summary_as_of,
    profit_and_loss,
    purchases_monthly_summary,
    purchases_summary_for_month,
    trial_balance_for_year,
)


class BasicFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = db_mod.connect(db_mod.DbConfig(path=self.db_path))
        db_mod.init_schema(self.conn)

        add_account(self.conn, Account(code="101", name="Kas", type="ASSET"))
        add_account(self.conn, Account(code="120", name="Persediaan", type="ASSET"))
        add_account(self.conn, Account(code="301", name="Modal", type="EQUITY"))
        add_account(self.conn, Account(code="401", name="Pendapatan", type="REVENUE"))
        add_account(self.conn, Account(code="501", name="Beban", type="EXPENSE"))

        add_item(self.conn, Item(sku="BRG-001", name="Barang A", unit="pcs"))

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_pl_bs_and_cash(self) -> None:
        post_journal_entry(
            self.conn,
            JournalEntryInput(
                entry_date=date(2025, 1, 1),
                memo="Setoran modal",
                lines=(
                    JournalLineInput(account_code="101", side="DR", amount_cents=1_000_00),
                    JournalLineInput(account_code="301", side="CR", amount_cents=1_000_00),
                ),
            ),
        )

        post_journal_entry(
            self.conn,
            JournalEntryInput(
                entry_date=date(2025, 2, 1),
                memo="Jual jasa",
                lines=(
                    JournalLineInput(account_code="101", side="DR", amount_cents=200_00),
                    JournalLineInput(account_code="401", side="CR", amount_cents=200_00),
                ),
            ),
        )

        post_journal_entry(
            self.conn,
            JournalEntryInput(
                entry_date=date(2025, 3, 1),
                memo="Bayar beban",
                lines=(
                    JournalLineInput(account_code="501", side="DR", amount_cents=50_00),
                    JournalLineInput(account_code="101", side="CR", amount_cents=50_00),
                ),
            ),
        )

        pl = profit_and_loss(self.conn, 2025)
        self.assertEqual(pl.revenue_cents, 200_00)
        self.assertEqual(pl.expense_cents, 50_00)
        self.assertEqual(pl.net_profit_cents, 150_00)

        bs = balance_sheet_as_of_year_end(self.conn, 2025)
        self.assertEqual(bs.assets_cents, 1_150_00)
        self.assertEqual(bs.liabilities_cents, 0)
        self.assertEqual(bs.equity_cents, 1_000_00)
        self.assertEqual(bs.retained_earnings_cents, 150_00)

        tb = trial_balance_for_year(self.conn, 2025)
        cash = next(r for r in tb if r.code == "101")
        self.assertEqual(cash.debit_cents, 1_200_00)
        self.assertEqual(cash.credit_cents, 50_00)
        self.assertEqual(cash.balance_cents, 1_150_00)

        cs = cash_summary(self.conn, 2025)
        self.assertEqual(cs.inflow_cents, 1_200_00)
        self.assertEqual(cs.outflow_cents, 50_00)
        self.assertEqual(cs.net_change_cents, 1_150_00)

    def test_purchase_inventory_flow(self) -> None:
        post_journal_entry(
            self.conn,
            JournalEntryInput(
                entry_date=date(2025, 1, 1),
                memo="Setoran modal",
                lines=(
                    JournalLineInput(account_code="101", side="DR", amount_cents=1_000_00),
                    JournalLineInput(account_code="301", side="CR", amount_cents=1_000_00),
                ),
            ),
        )

        purchase_id, journal_id = record_purchase(
            self.conn,
            purchase_date=date(2025, 1, 10),
            sku="BRG-001",
            quantity=10,
            total_cents=250_00,
            debit_account_code="120",
            credit_account_code="101",
            memo="Beli barang A",
        )
        self.assertGreater(purchase_id, 0)
        self.assertGreater(journal_id, 0)

        inv = inventory_summary_as_of(self.conn, date(2025, 12, 31))
        row = next(r for r in inv if r.sku == "BRG-001")
        self.assertEqual(row.quantity, 10)
        self.assertEqual(row.total_cents, 250_00)

        ps = purchases_summary_for_month(self.conn, 2025, 1)
        prow = next(r for r in ps if r.sku == "BRG-001")
        self.assertEqual(prow.quantity, 10)
        self.assertEqual(prow.total_cents, 250_00)

        tb = trial_balance_for_year(self.conn, 2025)
        inv_acct = next(r for r in tb if r.code == "120")
        self.assertEqual(inv_acct.debit_cents, 250_00)
        self.assertEqual(inv_acct.credit_cents, 0)

        record_purchase(
            self.conn,
            purchase_date=date(2025, 2, 5),
            sku="BRG-001",
            quantity=2,
            total_cents=40_00,
            debit_account_code="120",
            credit_account_code="101",
            memo="Beli barang A lagi",
        )

        ms = purchases_monthly_summary(self.conn, 2025)
        jan = next(r for r in ms if r.month == "2025-01")
        feb = next(r for r in ms if r.month == "2025-02")
        self.assertEqual(jan.quantity, 10)
        self.assertEqual(jan.total_cents, 250_00)
        self.assertEqual(feb.quantity, 2)
        self.assertEqual(feb.total_cents, 40_00)

    def test_parse_amount_to_cents_id_formats(self) -> None:
        cases: list[tuple[str, int]] = [
            ("0", 0),
            ("1", 100),
            ("1,2", 120),
            ("1,23", 123),
            ("1.234", 123_400),
            ("1.234,5", 123_450),
            ("1.234,56", 123_456),
            ("Rp1.234,56", 123_456),
            ("Rp 1.234,56", 123_456),
            ("125000,50", 12_500_050),
            ("125.000,50", 12_500_050),
            ("125000.50", 12_500_050),
            ("125.000.000", 12_500_000_000),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(parse_amount_to_cents(raw), expected)

    def test_delete_purchase_cascades_journal_and_lines(self) -> None:
        purchase_id, journal_id = record_purchase(
            self.conn,
            purchase_date=date(2025, 1, 10),
            sku="BRG-001",
            quantity=3,
            total_cents=150_00,
            debit_account_code="120",
            credit_account_code="101",
            memo="Beli barang A",
        )
        self.assertGreater(purchase_id, 0)
        self.assertGreater(journal_id, 0)

        delete_purchase(self.conn, purchase_id)

        p_row = self.conn.execute("SELECT id FROM purchases WHERE id = ?", (purchase_id,)).fetchone()
        self.assertIsNone(p_row)

        j_row = self.conn.execute("SELECT id FROM journals WHERE id = ?", (journal_id,)).fetchone()
        self.assertIsNone(j_row)

        jl_count = self.conn.execute(
            "SELECT COUNT(*) AS c FROM journal_lines WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        self.assertEqual(int(jl_count["c"]), 0)


if __name__ == "__main__":
    unittest.main()
