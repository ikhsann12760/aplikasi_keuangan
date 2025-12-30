from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable, Literal, Sequence


AccountType = Literal["ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"]
LineSide = Literal["DR", "CR"]


@dataclass(frozen=True)
class Account:
    code: str
    name: str
    type: AccountType


@dataclass(frozen=True)
class Item:
    sku: str
    name: str
    unit: str = ""


@dataclass(frozen=True)
class JournalLineInput:
    account_code: str
    side: LineSide
    amount_cents: int
    description: str = ""


@dataclass(frozen=True)
class JournalEntryInput:
    entry_date: date
    memo: str = ""
    ref: str = ""
    lines: Sequence[JournalLineInput] = ()


def parse_iso_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def parse_amount_to_cents(value: str) -> int:
    raw = value.strip()
    if not raw:
        raise ValueError("Invalid amount: empty")

    s = raw.replace(" ", "")
    if s[:2].casefold() == "rp":
        s = s[2:]
    s = s.replace("_", "")

    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(".", "").replace(",", ".")
    else:
        dot_count = s.count(".")
        if dot_count > 1:
            s = s.replace(".", "")
        elif dot_count == 1:
            left, right = s.split(".", 1)
            if right == "":
                s = left
            elif len(right) in (1, 2):
                s = f"{left}.{right}"
            else:
                s = f"{left}{right}"

    try:
        dec = Decimal(s)
    except InvalidOperation as e:
        raise ValueError(f"Invalid amount: {value}") from e
    cents = (dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(cents)


def add_account(conn: sqlite3.Connection, account: Account) -> None:
    conn.execute(
        "INSERT INTO accounts (code, name, type) VALUES (?, ?, ?)",
        (account.code, account.name, account.type),
    )
    conn.commit()


def list_accounts(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = conn.execute("SELECT code, name, type FROM accounts ORDER BY code").fetchall()
    return list(rows)


def add_item(conn: sqlite3.Connection, item: Item) -> None:
    conn.execute(
        "INSERT INTO items (sku, name, unit) VALUES (?, ?, ?)",
        (item.sku, item.name, item.unit),
    )
    conn.commit()


def list_items(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    rows = conn.execute("SELECT sku, name, unit FROM items ORDER BY sku").fetchall()
    return list(rows)


def _get_item_id(conn: sqlite3.Connection, sku: str) -> int:
    row = conn.execute("SELECT id FROM items WHERE sku = ?", (sku,)).fetchone()
    if row is None:
        raise ValueError(f"Item not found: {sku}")
    return int(row["id"])


def _get_account_id(conn: sqlite3.Connection, code: str) -> int:
    row = conn.execute("SELECT id FROM accounts WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise ValueError(f"Account not found: {code}")
    return int(row["id"])


def post_journal_entry(conn: sqlite3.Connection, entry: JournalEntryInput) -> int:
    if not entry.lines:
        raise ValueError("Journal entry must have at least one line")

    debit_total = 0
    credit_total = 0
    for line in entry.lines:
        if line.amount_cents <= 0:
            raise ValueError("Line amount must be positive")
        if line.side == "DR":
            debit_total += line.amount_cents
        else:
            credit_total += line.amount_cents

    if debit_total != credit_total:
        raise ValueError(
            f"Unbalanced entry: debit {debit_total} != credit {credit_total}"
        )

    cur = conn.cursor()
    cur.execute(
        "INSERT INTO journals (entry_date, memo, ref) VALUES (?, ?, ?)",
        (entry.entry_date.isoformat(), entry.memo, entry.ref),
    )
    journal_id = int(cur.lastrowid)

    for line in entry.lines:
        account_id = _get_account_id(conn, line.account_code)
        debit_cents = line.amount_cents if line.side == "DR" else 0
        credit_cents = line.amount_cents if line.side == "CR" else 0
        cur.execute(
            """
            INSERT INTO journal_lines (journal_id, account_id, description, debit_cents, credit_cents)
            VALUES (?, ?, ?, ?, ?)
            """,
            (journal_id, account_id, line.description, debit_cents, credit_cents),
        )

    conn.commit()
    return journal_id


def list_journals(conn: sqlite3.Connection, year: int | None = None) -> list[sqlite3.Row]:
    if year is None:
        rows = conn.execute(
            """
            SELECT id, entry_date, memo, ref
            FROM journals
            ORDER BY entry_date, id
            """
        ).fetchall()
        return list(rows)

    start = date(year, 1, 1).isoformat()
    end = date(year, 12, 31).isoformat()
    rows = conn.execute(
        """
        SELECT id, entry_date, memo, ref
        FROM journals
        WHERE entry_date BETWEEN ? AND ?
        ORDER BY entry_date, id
        """,
        (start, end),
    ).fetchall()
    return list(rows)


def get_journal_lines(conn: sqlite3.Connection, journal_id: int) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT a.code AS account_code, a.name AS account_name, jl.description, jl.debit_cents, jl.credit_cents
        FROM journal_lines jl
        JOIN accounts a ON a.id = jl.account_id
        WHERE jl.journal_id = ?
        ORDER BY jl.id
        """,
        (journal_id,),
    ).fetchall()
    return list(rows)


def record_purchase(
    conn: sqlite3.Connection,
    purchase_date: date,
    sku: str,
    quantity: int,
    total_cents: int,
    debit_account_code: str,
    credit_account_code: str,
    memo: str = "",
) -> tuple[int, int]:
    if quantity <= 0:
        raise ValueError("Quantity must be positive")
    if total_cents < 0:
        raise ValueError("Total must be non-negative")

    item_id = _get_item_id(conn, sku)
    debit_account_id = _get_account_id(conn, debit_account_code)
    credit_account_id = _get_account_id(conn, credit_account_code)

    unit_cost_cents = int(
        (Decimal(total_cents) / Decimal(quantity)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )

    journal_id = post_journal_entry(
        conn,
        JournalEntryInput(
            entry_date=purchase_date,
            memo=memo,
            ref="PURCHASE",
            lines=(
                JournalLineInput(
                    account_code=debit_account_code,
                    side="DR",
                    amount_cents=total_cents,
                    description=f"Purchase {sku} x{quantity}",
                ),
                JournalLineInput(
                    account_code=credit_account_code,
                    side="CR",
                    amount_cents=total_cents,
                    description=f"Purchase {sku} x{quantity}",
                ),
            ),
        ),
    )

    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO purchases
            (purchase_date, item_id, quantity, total_cents, unit_cost_cents, memo,
             debit_account_id, credit_account_id, journal_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            purchase_date.isoformat(),
            item_id,
            quantity,
            total_cents,
            unit_cost_cents,
            memo,
            debit_account_id,
            credit_account_id,
            journal_id,
        ),
    )
    purchase_id = int(cur.lastrowid)
    conn.commit()
    return purchase_id, journal_id


def list_purchases(
    conn: sqlite3.Connection, start_date: date | None = None, end_date: date | None = None
) -> list[sqlite3.Row]:
    if start_date is None or end_date is None:
        rows = conn.execute(
            """
            SELECT p.id, p.purchase_date, i.sku, i.name, p.quantity, p.total_cents, p.unit_cost_cents,
                   da.code AS debit_account_code, ca.code AS credit_account_code, p.memo, p.journal_id
            FROM purchases p
            JOIN items i ON i.id = p.item_id
            JOIN accounts da ON da.id = p.debit_account_id
            JOIN accounts ca ON ca.id = p.credit_account_id
            ORDER BY p.purchase_date, p.id
            """
        ).fetchall()
        return list(rows)

    rows = conn.execute(
        """
        SELECT p.id, p.purchase_date, i.sku, i.name, p.quantity, p.total_cents, p.unit_cost_cents,
               da.code AS debit_account_code, ca.code AS credit_account_code, p.memo, p.journal_id
        FROM purchases p
        JOIN items i ON i.id = p.item_id
        JOIN accounts da ON da.id = p.debit_account_id
        JOIN accounts ca ON ca.id = p.credit_account_id
        WHERE p.purchase_date BETWEEN ? AND ?
        ORDER BY p.purchase_date, p.id
        """,
        (start_date.isoformat(), end_date.isoformat()),
    ).fetchall()
    return list(rows)

def list_recent_purchases(conn: sqlite3.Connection, year: int, limit: int = 20) -> list[sqlite3.Row]:
    if limit <= 0:
        return []
    start = date(year, 1, 1).isoformat()
    end = date(year, 12, 31).isoformat()
    rows = conn.execute(
        """
        SELECT p.id, p.purchase_date, i.name, p.quantity, p.total_cents
        FROM purchases p
        JOIN items i ON i.id = p.item_id
        WHERE p.purchase_date BETWEEN ? AND ?
        ORDER BY p.purchase_date DESC, p.id DESC
        LIMIT ?
        """,
        (start, end, int(limit)),
    ).fetchall()
    return list(rows)


def delete_purchase(conn: sqlite3.Connection, purchase_id: int) -> None:
    row = conn.execute(
        "SELECT journal_id FROM purchases WHERE id = ?",
        (int(purchase_id),),
    ).fetchone()
    if row is None:
        raise ValueError("Pembelian tidak ditemukan")
    journal_id = int(row["journal_id"])
    conn.execute("DELETE FROM journals WHERE id = ?", (journal_id,))
    conn.commit()


def parse_lines(line_args: Iterable[str]) -> list[JournalLineInput]:
    parsed: list[JournalLineInput] = []
    for raw in line_args:
        parts = [p.strip() for p in raw.split(",", 3)]
        if len(parts) < 3:
            raise ValueError(
                "Invalid --line format. Use ACCOUNT_CODE,DR|CR,AMOUNT[,DESCRIPTION]"
            )
        account_code, side_raw, amount_raw = parts[0], parts[1].upper(), parts[2]
        description = parts[3] if len(parts) == 4 else ""
        if side_raw not in ("DR", "CR"):
            raise ValueError("Line side must be DR or CR")
        amount_cents = parse_amount_to_cents(amount_raw)
        parsed.append(
            JournalLineInput(
                account_code=account_code,
                side=side_raw,  # type: ignore[assignment]
                amount_cents=amount_cents,
                description=description,
            )
        )
    return parsed
