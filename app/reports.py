from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
import calendar
from decimal import Decimal
from typing import Literal, Sequence


AccountType = Literal["ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"]


DEBIT_NORMAL: set[AccountType] = {"ASSET", "EXPENSE"}
credit_normal: set[AccountType] = {"LIABILITY", "EQUITY", "REVENUE"}


def format_cents(amount_cents: int) -> str:
    dec = (Decimal(amount_cents) / Decimal(100)).quantize(Decimal("0.01"))
    return f"{dec:.2f}"


def format_money_id(amount_cents: int) -> str:
    dec = (Decimal(amount_cents) / Decimal(100)).quantize(Decimal("0.01"))
    raw = f"{dec:,.2f}"
    return raw.replace(",", "_").replace(".", ",").replace("_", ".")


@dataclass(frozen=True)
class TrialBalanceRow:
    code: str
    name: str
    type: AccountType
    debit_cents: int
    credit_cents: int
    balance_cents: int


def _date_bounds_for_year(year: int) -> tuple[str, str]:
    return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat()


def _date_bounds_for_month(year: int, month: int) -> tuple[str, str]:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1).isoformat(), date(year, month, last_day).isoformat()


def _trial_balance_for_period(conn: sqlite3.Connection, start: str, end: str) -> list[TrialBalanceRow]:
    rows = conn.execute(
        """
        SELECT a.code, a.name, a.type,
               COALESCE(SUM(CASE WHEN j.entry_date BETWEEN ? AND ? THEN jl.debit_cents ELSE 0 END), 0) AS debit_cents,
               COALESCE(SUM(CASE WHEN j.entry_date BETWEEN ? AND ? THEN jl.credit_cents ELSE 0 END), 0) AS credit_cents
        FROM accounts a
        LEFT JOIN journal_lines jl ON jl.account_id = a.id
        LEFT JOIN journals j ON j.id = jl.journal_id
        GROUP BY a.id
        ORDER BY a.code
        """,
        (start, end, start, end),
    ).fetchall()

    out: list[TrialBalanceRow] = []
    for r in rows:
        acct_type = r["type"]
        debit_cents = int(r["debit_cents"])
        credit_cents = int(r["credit_cents"])
        if acct_type in DEBIT_NORMAL:
            balance_cents = debit_cents - credit_cents
        else:
            balance_cents = credit_cents - debit_cents
        out.append(
            TrialBalanceRow(
                code=str(r["code"]),
                name=str(r["name"]),
                type=acct_type,
                debit_cents=debit_cents,
                credit_cents=credit_cents,
                balance_cents=balance_cents,
            )
        )
    return out


def trial_balance_for_year(conn: sqlite3.Connection, year: int) -> list[TrialBalanceRow]:
    start, end = _date_bounds_for_year(year)
    return _trial_balance_for_period(conn, start, end)


def trial_balance_for_month(conn: sqlite3.Connection, year: int, month: int) -> list[TrialBalanceRow]:
    start, end = _date_bounds_for_month(year, month)
    return _trial_balance_for_period(conn, start, end)


@dataclass(frozen=True)
class ProfitLoss:
    year: int
    revenue_cents: int
    expense_cents: int
    net_profit_cents: int


def _profit_and_loss_for_period(conn: sqlite3.Connection, start: str, end: str) -> tuple[int, int]:
    row = conn.execute(
        """
        SELECT
          COALESCE(SUM(CASE WHEN a.type = 'REVENUE' THEN (jl.credit_cents - jl.debit_cents) ELSE 0 END), 0) AS revenue_cents,
          COALESCE(SUM(CASE WHEN a.type = 'EXPENSE' THEN (jl.debit_cents - jl.credit_cents) ELSE 0 END), 0) AS expense_cents
        FROM journal_lines jl
        JOIN journals j ON j.id = jl.journal_id
        JOIN accounts a ON a.id = jl.account_id
        WHERE j.entry_date BETWEEN ? AND ?
        """,
        (start, end),
    ).fetchone()
    revenue_cents = int(row["revenue_cents"]) if row is not None else 0
    expense_cents = int(row["expense_cents"]) if row is not None else 0
    return revenue_cents, expense_cents


def profit_and_loss(conn: sqlite3.Connection, year: int) -> ProfitLoss:
    start, end = _date_bounds_for_year(year)
    revenue_cents, expense_cents = _profit_and_loss_for_period(conn, start, end)
    return ProfitLoss(
        year=year,
        revenue_cents=revenue_cents,
        expense_cents=expense_cents,
        net_profit_cents=revenue_cents - expense_cents,
    )


def profit_and_loss_for_month(conn: sqlite3.Connection, year: int, month: int) -> ProfitLoss:
    start, end = _date_bounds_for_month(year, month)
    revenue_cents, expense_cents = _profit_and_loss_for_period(conn, start, end)
    return ProfitLoss(
        year=year,
        revenue_cents=revenue_cents,
        expense_cents=expense_cents,
        net_profit_cents=revenue_cents - expense_cents,
    )


@dataclass(frozen=True)
class BalanceSheet:
    as_of: date
    assets_cents: int
    liabilities_cents: int
    equity_cents: int
    retained_earnings_cents: int


def _account_balances_as_of(conn: sqlite3.Connection, as_of: date) -> list[sqlite3.Row]:
    end = as_of.isoformat()
    rows = conn.execute(
        """
        SELECT a.code, a.name, a.type,
               COALESCE(SUM(CASE WHEN j.entry_date <= ? THEN jl.debit_cents ELSE 0 END), 0) AS debit_cents,
               COALESCE(SUM(CASE WHEN j.entry_date <= ? THEN jl.credit_cents ELSE 0 END), 0) AS credit_cents
        FROM accounts a
        LEFT JOIN journal_lines jl ON jl.account_id = a.id
        LEFT JOIN journals j ON j.id = jl.journal_id
        GROUP BY a.id
        ORDER BY a.code
        """,
        (end, end),
    ).fetchall()
    return list(rows)


def balance_sheet_as_of(conn: sqlite3.Connection, as_of: date) -> BalanceSheet:
    rows = _account_balances_as_of(conn, as_of)

    assets = 0
    liabilities = 0
    equity = 0
    for r in rows:
        acct_type = r["type"]
        debit_cents = int(r["debit_cents"])
        credit_cents = int(r["credit_cents"])
        if acct_type in DEBIT_NORMAL:
            bal = debit_cents - credit_cents
        else:
            bal = credit_cents - debit_cents

        if acct_type == "ASSET":
            assets += bal
        elif acct_type == "LIABILITY":
            liabilities += bal
        elif acct_type == "EQUITY":
            equity += bal

    year_start = date(as_of.year, 1, 1).isoformat()
    year_end = as_of.isoformat()
    revenue_cents, expense_cents = _profit_and_loss_for_period(conn, year_start, year_end)
    return BalanceSheet(
        as_of=as_of,
        assets_cents=assets,
        liabilities_cents=liabilities,
        equity_cents=equity,
        retained_earnings_cents=revenue_cents - expense_cents,
    )


def balance_sheet_as_of_year_end(conn: sqlite3.Connection, year: int) -> BalanceSheet:
    return balance_sheet_as_of(conn, date(year, 12, 31))


def balance_sheet_as_of_month_end(conn: sqlite3.Connection, year: int, month: int) -> BalanceSheet:
    last_day = calendar.monthrange(year, month)[1]
    return balance_sheet_as_of(conn, date(year, month, last_day))


@dataclass(frozen=True)
class CashSummary:
    year: int
    inflow_cents: int
    outflow_cents: int
    net_change_cents: int
    cash_account_codes: tuple[str, ...]


def _detect_cash_account_ids(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute(
        """
        SELECT id
        FROM accounts
        WHERE type = 'ASSET'
          AND (lower(name) LIKE '%kas%' OR lower(name) LIKE '%bank%')
        ORDER BY code
        """
    ).fetchall()
    return [int(r["id"]) for r in rows]


def _ids_for_account_codes(conn: sqlite3.Connection, account_codes: Sequence[str]) -> list[int]:
    ids: list[int] = []
    for code in account_codes:
        row = conn.execute("SELECT id FROM accounts WHERE code = ?", (code,)).fetchone()
        if row is None:
            raise ValueError(f"Account not found: {code}")
        ids.append(int(row["id"]))
    return ids


def cash_summary(conn: sqlite3.Connection, year: int, cash_account_codes: Sequence[str] = ()) -> CashSummary:
    start, end = _date_bounds_for_year(year)
    if cash_account_codes:
        ids = _ids_for_account_codes(conn, cash_account_codes)
        codes = tuple(cash_account_codes)
    else:
        ids = _detect_cash_account_ids(conn)
        rows = conn.execute(
            "SELECT code FROM accounts WHERE id IN ({}) ORDER BY code".format(
                ",".join("?" for _ in ids) if ids else "NULL"
            ),
            tuple(ids),
        ).fetchall()
        codes = tuple(str(r["code"]) for r in rows)

    if not ids:
        return CashSummary(
            year=year,
            inflow_cents=0,
            outflow_cents=0,
            net_change_cents=0,
            cash_account_codes=(),
        )

    placeholders = ",".join("?" for _ in ids)
    row = conn.execute(
        f"""
        SELECT
          COALESCE(SUM(jl.debit_cents), 0) AS inflow_cents,
          COALESCE(SUM(jl.credit_cents), 0) AS outflow_cents
        FROM journal_lines jl
        JOIN journals j ON j.id = jl.journal_id
        WHERE j.entry_date BETWEEN ? AND ?
          AND jl.account_id IN ({placeholders})
        """,
        (start, end, *ids),
    ).fetchone()
    inflow = int(row["inflow_cents"]) if row is not None else 0
    outflow = int(row["outflow_cents"]) if row is not None else 0

    return CashSummary(
        year=year,
        inflow_cents=inflow,
        outflow_cents=outflow,
        net_change_cents=inflow - outflow,
        cash_account_codes=codes,
    )


def cash_summary_for_month(
    conn: sqlite3.Connection, year: int, month: int, cash_account_codes: Sequence[str] = ()
) -> CashSummary:
    start, end = _date_bounds_for_month(year, month)
    if cash_account_codes:
        ids = _ids_for_account_codes(conn, cash_account_codes)
        codes = tuple(cash_account_codes)
    else:
        ids = _detect_cash_account_ids(conn)
        rows = conn.execute(
            "SELECT code FROM accounts WHERE id IN ({}) ORDER BY code".format(
                ",".join("?" for _ in ids) if ids else "NULL"
            ),
            tuple(ids),
        ).fetchall()
        codes = tuple(str(r["code"]) for r in rows)

    if not ids:
        return CashSummary(
            year=year,
            inflow_cents=0,
            outflow_cents=0,
            net_change_cents=0,
            cash_account_codes=(),
        )

    placeholders = ",".join("?" for _ in ids)
    row = conn.execute(
        f"""
        SELECT
          COALESCE(SUM(jl.debit_cents), 0) AS inflow_cents,
          COALESCE(SUM(jl.credit_cents), 0) AS outflow_cents
        FROM journal_lines jl
        JOIN journals j ON j.id = jl.journal_id
        WHERE j.entry_date BETWEEN ? AND ?
          AND jl.account_id IN ({placeholders})
        """,
        (start, end, *ids),
    ).fetchone()
    inflow = int(row["inflow_cents"]) if row is not None else 0
    outflow = int(row["outflow_cents"]) if row is not None else 0

    return CashSummary(
        year=year,
        inflow_cents=inflow,
        outflow_cents=outflow,
        net_change_cents=inflow - outflow,
        cash_account_codes=codes,
    )


@dataclass(frozen=True)
class InventoryRow:
    sku: str
    name: str
    unit: str
    quantity: int
    total_cents: int


def inventory_summary_as_of(conn: sqlite3.Connection, as_of: date) -> list[InventoryRow]:
    end = as_of.isoformat()
    rows = conn.execute(
        """
        SELECT i.sku, i.name, i.unit,
               COALESCE(SUM(CASE WHEN p.purchase_date <= ? THEN p.quantity ELSE 0 END), 0) AS quantity,
               COALESCE(SUM(CASE WHEN p.purchase_date <= ? THEN p.total_cents ELSE 0 END), 0) AS total_cents
        FROM items i
        LEFT JOIN purchases p ON p.item_id = i.id
        GROUP BY i.id
        ORDER BY i.sku
        """,
        (end, end),
    ).fetchall()
    return [
        InventoryRow(
            sku=str(r["sku"]),
            name=str(r["name"]),
            unit=str(r["unit"]),
            quantity=int(r["quantity"]),
            total_cents=int(r["total_cents"]),
        )
        for r in rows
    ]


@dataclass(frozen=True)
class PurchaseSummaryRow:
    sku: str
    name: str
    quantity: int
    total_cents: int


def purchases_summary_for_month(conn: sqlite3.Connection, year: int, month: int) -> list[PurchaseSummaryRow]:
    start, end = _date_bounds_for_month(year, month)
    rows = conn.execute(
        """
        SELECT i.sku, i.name,
               COALESCE(SUM(p.quantity), 0) AS quantity,
               COALESCE(SUM(p.total_cents), 0) AS total_cents
        FROM purchases p
        JOIN items i ON i.id = p.item_id
        WHERE p.purchase_date BETWEEN ? AND ?
        GROUP BY i.id
        ORDER BY i.sku
        """,
        (start, end),
    ).fetchall()
    return [
        PurchaseSummaryRow(
            sku=str(r["sku"]),
            name=str(r["name"]),
            quantity=int(r["quantity"]),
            total_cents=int(r["total_cents"]),
        )
        for r in rows
    ]


@dataclass(frozen=True)
class MonthlyPurchaseSummaryRow:
    month: str
    quantity: int
    total_cents: int


def purchases_monthly_summary(conn: sqlite3.Connection, year: int) -> list[MonthlyPurchaseSummaryRow]:
    start, end = _date_bounds_for_year(year)
    rows = conn.execute(
        """
        SELECT substr(p.purchase_date, 1, 7) AS month,
               COALESCE(SUM(p.quantity), 0) AS quantity,
               COALESCE(SUM(p.total_cents), 0) AS total_cents
        FROM purchases p
        WHERE p.purchase_date BETWEEN ? AND ?
        GROUP BY substr(p.purchase_date, 1, 7)
        ORDER BY month
        """,
        (start, end),
    ).fetchall()
    return [
        MonthlyPurchaseSummaryRow(
            month=str(r["month"]),
            quantity=int(r["quantity"]),
            total_cents=int(r["total_cents"]),
        )
        for r in rows
    ]

