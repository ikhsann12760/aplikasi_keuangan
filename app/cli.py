from __future__ import annotations

import argparse
import calendar
from datetime import date
from pathlib import Path

from app import db as db_mod
from app.ledger import (
    Account,
    Item,
    JournalEntryInput,
    parse_iso_date,
    parse_amount_to_cents,
    parse_lines,
    post_journal_entry,
    add_account,
    list_accounts,
    add_item,
    list_items,
    record_purchase,
    list_purchases,
    list_journals,
    get_journal_lines,
)
from app.reports import (
    balance_sheet_as_of_year_end,
    balance_sheet_as_of_month_end,
    cash_summary_for_month,
    cash_summary,
    format_cents,
    inventory_summary_as_of,
    profit_and_loss,
    profit_and_loss_for_month,
    purchases_summary_for_month,
    trial_balance_for_year,
    trial_balance_for_month,
)
from app.web import WebConfig, serve


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    col_widths = [len(h) for h in headers]
    for r in rows:
        for i, cell in enumerate(r):
            col_widths[i] = max(col_widths[i], len(cell))
    fmt = "  ".join("{:<" + str(w) + "}" for w in col_widths)
    print(fmt.format(*headers))
    print(fmt.format(*["-" * w for w in col_widths]))
    for r in rows:
        print(fmt.format(*r))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="keuangan", add_help=True)
    p.add_argument("--db", default="data/keuangan.db", help="Path database SQLite")

    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Inisialisasi database")

    a = sub.add_parser("add-account", help="Tambah akun")
    a.add_argument("--code", required=True)
    a.add_argument("--name", required=True)
    a.add_argument("--type", required=True, choices=["ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"])

    sub.add_parser("list-accounts", help="Daftar akun")

    it = sub.add_parser("add-item", help="Tambah barang")
    it.add_argument("--sku", required=True)
    it.add_argument("--name", required=True)
    it.add_argument("--unit", default="")

    sub.add_parser("list-items", help="Daftar barang")

    pur = sub.add_parser("purchase", help="Input pembelian barang + jurnal otomatis")
    pur.add_argument("--date", required=True, help="YYYY-MM-DD")
    pur.add_argument("--sku", required=True)
    pur.add_argument("--qty", type=int, required=True)
    pur.add_argument("--total", required=True, help="Total pembelian (contoh: 125000 atau 125000.50)")
    pur.add_argument("--debit-account", required=True, help="Akun debit (mis: persediaan/beban)")
    pur.add_argument("--credit-account", required=True, help="Akun kredit (mis: kas/bank/utang)")
    pur.add_argument("--memo", default="")

    lp = sub.add_parser("list-purchases", help="Daftar pembelian barang")
    lp.add_argument("--month", default=None, help="YYYY-MM (opsional)")

    post = sub.add_parser("post", help="Input jurnal (double-entry)")
    post.add_argument("--date", required=True, help="YYYY-MM-DD")
    post.add_argument("--memo", default="")
    post.add_argument("--ref", default="")
    post.add_argument(
        "--line",
        action="append",
        default=[],
        help="Format: ACCOUNT_CODE,DR|CR,AMOUNT[,DESCRIPTION]",
    )

    lj = sub.add_parser("list-journals", help="Daftar jurnal")
    lj.add_argument("--year", type=int, default=None)
    lj.add_argument("--month", default=None, help="YYYY-MM (opsional)")

    sj = sub.add_parser("show-journal", help="Detail jurnal")
    sj.add_argument("--id", type=int, required=True)

    rpt = sub.add_parser("report", help="Laporan tahunan")
    rpt.add_argument("--year", type=int, required=True)
    rpt.add_argument("--type", required=True, choices=["tb", "pl", "bs", "cash", "inventory", "purchases"])
    rpt.add_argument("--month", default=None, help="YYYY-MM (opsional)")
    rpt.add_argument("--cash-account", action="append", default=[], help="Kode akun kas/bank (opsional)")
    rpt.add_argument("--as-of", default=None, help="YYYY-MM-DD (khusus inventory)")

    w = sub.add_parser("web", help="Jalankan web UI")
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=8000)

    return p


def _parse_year_month(value: str) -> tuple[int, int]:
    parts = value.split("-", 1)
    if len(parts) != 2:
        raise ValueError("Invalid month format, expected YYYY-MM")
    year = int(parts[0])
    month = int(parts[1])
    if month < 1 or month > 12:
        raise ValueError("Month must be 01..12")
    return year, month


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    conn = db_mod.connect(db_mod.DbConfig(path=db_path))

    if args.cmd == "init":
        db_mod.init_schema(conn)
        print(f"OK: schema siap di {db_path}")
        return 0

    db_mod.init_schema(conn)

    if args.cmd == "web":
        print(f"OK: web UI aktif di http://{args.host}:{args.port}/")
        serve(WebConfig(db_path=db_path, host=str(args.host), port=int(args.port)))
        return 0

    if args.cmd == "add-account":
        add_account(conn, Account(code=args.code, name=args.name, type=args.type))
        print("OK: akun ditambahkan")
        return 0

    if args.cmd == "list-accounts":
        rows = list_accounts(conn)
        table_rows = [[str(r["code"]), str(r["name"]), str(r["type"])] for r in rows]
        _print_table(["Code", "Name", "Type"], table_rows)
        return 0

    if args.cmd == "add-item":
        add_item(conn, Item(sku=args.sku, name=args.name, unit=args.unit))
        print("OK: barang ditambahkan")
        return 0

    if args.cmd == "list-items":
        rows = list_items(conn)
        table_rows = [[str(r["sku"]), str(r["name"]), str(r["unit"])] for r in rows]
        _print_table(["SKU", "Name", "Unit"], table_rows)
        return 0

    if args.cmd == "purchase":
        pdate = parse_iso_date(args.date)
        total_cents = parse_amount_to_cents(args.total)
        purchase_id, journal_id = record_purchase(
            conn,
            purchase_date=pdate,
            sku=args.sku,
            quantity=int(args.qty),
            total_cents=total_cents,
            debit_account_code=args.debit_account,
            credit_account_code=args.credit_account,
            memo=args.memo,
        )
        print(f"OK: pembelian tersimpan id={purchase_id} jurnal={journal_id}")
        return 0

    if args.cmd == "list-purchases":
        if args.month:
            y, m = _parse_year_month(args.month)
            last_day = calendar.monthrange(y, m)[1]
            rows = list_purchases(conn, date(y, m, 1), date(y, m, last_day))
        else:
            rows = list_purchases(conn)
        table_rows = []
        for r in rows:
            table_rows.append(
                [
                    str(r["id"]),
                    str(r["purchase_date"]),
                    str(r["sku"]),
                    str(r["name"]),
                    str(r["quantity"]),
                    format_cents(int(r["total_cents"])),
                    str(r["debit_account_code"]),
                    str(r["credit_account_code"]),
                    str(r["memo"]),
                ]
            )
        _print_table(["Id", "Date", "SKU", "Name", "Qty", "Total", "DR", "CR", "Memo"], table_rows)
        return 0

    if args.cmd == "post":
        entry_date = parse_iso_date(args.date)
        lines = parse_lines(args.line)
        journal_id = post_journal_entry(
            conn,
            JournalEntryInput(
                entry_date=entry_date,
                memo=args.memo,
                ref=args.ref,
                lines=lines,
            ),
        )
        print(f"OK: jurnal tersimpan id={journal_id}")
        return 0

    if args.cmd == "list-journals":
        if args.month:
            y, _ = _parse_year_month(args.month)
            rows = list_journals(conn, y)
            rows = [r for r in rows if str(r["entry_date"]).startswith(args.month)]
        else:
            rows = list_journals(conn, args.year)
        table_rows = [[str(r["id"]), str(r["entry_date"]), str(r["memo"]), str(r["ref"])] for r in rows]
        _print_table(["Id", "Date", "Memo", "Ref"], table_rows)
        return 0

    if args.cmd == "show-journal":
        jrows = list_journals(conn)
        jr = next((r for r in jrows if int(r["id"]) == int(args.id)), None)
        if jr is None:
            raise SystemExit(f"Journal not found: {args.id}")
        print(f"Journal {jr['id']}  {jr['entry_date']}  {jr['memo']}  {jr['ref']}")
        lines = get_journal_lines(conn, int(args.id))
        table_rows = []
        for ln in lines:
            dr = format_cents(int(ln["debit_cents"])) if int(ln["debit_cents"]) else ""
            cr = format_cents(int(ln["credit_cents"])) if int(ln["credit_cents"]) else ""
            table_rows.append([str(ln["account_code"]), str(ln["account_name"]), dr, cr, str(ln["description"])])
        _print_table(["Account", "Name", "Debit", "Credit", "Desc"], table_rows)
        return 0

    if args.cmd == "report":
        year = int(args.year)
        month: int | None = None
        if args.month:
            y2, m2 = _parse_year_month(args.month)
            if y2 != year:
                raise SystemExit("--year harus sama dengan tahun di --month")
            month = m2
        if args.type == "tb":
            tb = trial_balance_for_month(conn, year, month) if month else trial_balance_for_year(conn, year)
            table_rows = []
            for r in tb:
                table_rows.append(
                    [
                        r.code,
                        r.name,
                        r.type,
                        format_cents(r.debit_cents),
                        format_cents(r.credit_cents),
                        format_cents(r.balance_cents),
                    ]
                )
            _print_table(["Code", "Name", "Type", "Debit", "Credit", "Balance"], table_rows)
            return 0

        if args.type == "pl":
            pl = profit_and_loss_for_month(conn, year, month) if month else profit_and_loss(conn, year)
            _print_table(
                ["Year", "Revenue", "Expense", "Net Profit"],
                [[str(pl.year), format_cents(pl.revenue_cents), format_cents(pl.expense_cents), format_cents(pl.net_profit_cents)]],
            )
            return 0

        if args.type == "bs":
            bs = balance_sheet_as_of_month_end(conn, year, month) if month else balance_sheet_as_of_year_end(conn, year)
            equity_total = bs.equity_cents + bs.retained_earnings_cents
            _print_table(
                ["As Of", "Assets", "Liabilities", "Equity", "Retained Earnings", "Equity Total"],
                [
                    [
                        bs.as_of.isoformat(),
                        format_cents(bs.assets_cents),
                        format_cents(bs.liabilities_cents),
                        format_cents(bs.equity_cents),
                        format_cents(bs.retained_earnings_cents),
                        format_cents(equity_total),
                    ]
                ],
            )
            return 0

        if args.type == "cash":
            cs = cash_summary_for_month(conn, year, month, args.cash_account) if month else cash_summary(conn, year, args.cash_account)
            _print_table(
                ["Year", "Cash Accounts", "Inflow", "Outflow", "Net Change"],
                [
                    [
                        str(cs.year),
                        ",".join(cs.cash_account_codes) if cs.cash_account_codes else "-",
                        format_cents(cs.inflow_cents),
                        format_cents(cs.outflow_cents),
                        format_cents(cs.net_change_cents),
                    ]
                ],
            )
            return 0

        if args.type == "inventory":
            if args.as_of:
                as_of = parse_iso_date(args.as_of)
            elif month:
                last_day = calendar.monthrange(year, month)[1]
                as_of = date(year, month, last_day)
            else:
                as_of = date(year, 12, 31)
            inv = inventory_summary_as_of(conn, as_of)
            table_rows = []
            for r in inv:
                table_rows.append(
                    [r.sku, r.name, r.unit, str(r.quantity), format_cents(r.total_cents)]
                )
            _print_table(["SKU", "Name", "Unit", "Qty", "Total Cost"], table_rows)
            return 0

        if args.type == "purchases":
            if month is None:
                raise SystemExit("--type purchases wajib pakai --month")
            rows = purchases_summary_for_month(conn, year, month)
            table_rows = [
                [r.sku, r.name, str(r.quantity), format_cents(r.total_cents)] for r in rows
            ]
            _print_table(["SKU", "Name", "Qty", "Total"], table_rows)
            return 0

    raise SystemExit("Unhandled command")
