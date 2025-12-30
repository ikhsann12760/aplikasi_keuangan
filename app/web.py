from __future__ import annotations

import html
import sqlite3
from dataclasses import dataclass
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app import db as db_mod
from app.ledger import (
    Account,
    Item,
    JournalEntryInput,
    parse_amount_to_cents,
    parse_iso_date,
    parse_lines,
    post_journal_entry,
    add_account,
    add_item,
    get_journal_lines,
    list_accounts,
    list_items,
    list_journals,
    list_purchases,
    record_purchase,
    delete_purchase,
    list_recent_purchases,
)
from app.reports import (
    balance_sheet_as_of_month_end,
    balance_sheet_as_of_year_end,
    cash_summary,
    cash_summary_for_month,
    format_money_id,
    inventory_summary_as_of,
    profit_and_loss,
    profit_and_loss_for_month,
    purchases_monthly_summary,
    purchases_summary_for_month,
    trial_balance_for_month,
    trial_balance_for_year,
)


def _h(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)

def _money(amount_cents: int) -> str:
    return f'<span class="money">{_h(format_money_id(amount_cents))}</span>'


def _layout(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="id">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{_h(title)}</title>
  <style>
    :root {{ color-scheme: light; }}
    body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, Arial, sans-serif; margin: 0; background: #f7f7fb; color: #111827; }}
    .container {{ max-width: 1080px; margin: 0 auto; padding: 22px; }}
    a {{ color: #0a58ca; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    nav {{ display: flex; gap: 12px; align-items: center; padding: 10px 12px; background: #ffffff; border: 1px solid #ececf3; border-radius: 12px; }}
    table {{ border-collapse: separate; border-spacing: 0; width: 100%; margin-top: 12px; background: #fff; border: 1px solid #ececf3; border-radius: 12px; overflow: hidden; }}
    th, td {{ padding: 10px 12px; vertical-align: top; border-bottom: 1px solid #f0f0f6; }}
    th {{ background: #fafafe; text-align: left; font-weight: 650; }}
    tr:last-child td {{ border-bottom: 0; }}
    tr:nth-child(even) td {{ background: #fcfcff; }}
    input, select, textarea {{ padding: 10px 12px; width: 100%; max-width: 520px; box-sizing: border-box; border: 1px solid #d6d6e7; border-radius: 10px; background: #fff; }}
    input:focus, select:focus, textarea:focus {{ outline: none; border-color: #0a58ca; box-shadow: 0 0 0 3px rgba(10, 88, 202, 0.15); }}
    textarea {{ height: 120px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
    form .row {{ margin-bottom: 10px; }}
    .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
    .card {{ border: 1px solid #ececf3; padding: 14px; border-radius: 12px; background: #fff; box-shadow: 0 1px 1px rgba(17, 24, 39, 0.04); }}
    .muted {{ color: #6b7280; }}
    .err {{ background: #fff1f1; border: 1px solid #ffd3d3; padding: 10px; border-radius: 12px; }}
    button {{ padding: 10px 14px; border-radius: 10px; border: 1px solid #0a58ca; background: #0a58ca; color: #fff; font-weight: 600; cursor: pointer; }}
    button:hover {{ filter: brightness(0.97); }}
    button:active {{ filter: brightness(0.94); }}
    .money {{ display: block; text-align: right; font-variant-numeric: tabular-nums; }}
    .actions {{ width: 1%; white-space: nowrap; }}
    .danger {{ border-color: #dc2626; background: #dc2626; }}
    .danger:hover {{ filter: brightness(0.97); }}
  </style>
</head>
<body>
  <div class="container">
    <nav>
      <a href="/">Home</a>
    </nav>
    <h1>{_h(title)}</h1>
    {body}
  </div>
</body>
</html>"""


def _table(headers: list[str], rows: list[list[str]]) -> str:
    ths = "".join(f"<th>{_h(h)}</th>" for h in headers)
    trs = ""
    for r in rows:
        tds = "".join(f"<td>{cell}</td>" for cell in r)
        trs += f"<tr>{tds}</tr>"
    return f"<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>"


def _select_accounts(rows: list[sqlite3.Row], name: str, selected: str = "") -> str:
    opts = ""
    for r in rows:
        code = str(r["code"])
        label = f"{code} - {r['name']} ({r['type']})"
        sel = " selected" if code == selected else ""
        opts += f'<option value="{_h(code)}"{sel}>{_h(label)}</option>'
    return f'<select name="{_h(name)}" required>{opts}</select>'


def _select_items(rows: list[sqlite3.Row], name: str, selected: str = "") -> str:
    opts = ""
    for r in rows:
        sku = str(r["sku"])
        label = f"{sku} - {r['name']} ({r['unit']})"
        sel = " selected" if sku == selected else ""
        opts += f'<option value="{_h(sku)}"{sel}>{_h(label)}</option>'
    return f'<select name="{_h(name)}" required>{opts}</select>'


@dataclass(frozen=True)
class WebConfig:
    db_path: Path
    host: str = "127.0.0.1"
    port: int = 8000


class _Handler(BaseHTTPRequestHandler):
    server_version = "KeuanganHTTP/0.1"

    def _send_html(self, status: int, html_text: str) -> None:
        body = html_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, to: str) -> None:
        self.send_response(303)
        self.send_header("Location", to)
        self.end_headers()

    def _read_form(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        data = parse_qs(raw, keep_blank_values=True)
        return {k: (v[0] if v else "") for k, v in data.items()}

    def _conn(self) -> sqlite3.Connection:
        cfg: WebConfig = getattr(self.server, "cfg")
        conn = db_mod.connect(db_mod.DbConfig(path=cfg.db_path))
        db_mod.init_schema(conn)
        _ensure_default_accounts(conn)
        return conn

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        try:
            if path == "/":
                year_raw = query.get("year", [str(date.today().year)])[0].strip()
                with self._conn() as conn:
                    body = _simple_input_page(
                        conn,
                        year=int(year_raw),
                        error=query.get("err", [""])[0],
                    )
                self._send_html(200, _layout("Pengeluaran Bulanan", body))
                return

            self._send_html(404, _layout("Not Found", "<p>Halaman tidak ditemukan.</p>"))
        except Exception as e:
            self._send_html(500, _layout("Error", f'<div class="err"><pre>{_h(e)}</pre></div>'))

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/quick/add":
                form = self._read_form()
                pdate = parse_iso_date(form["date"].strip())
                item_name = form["name"].strip()
                qty_raw = form.get("qty", "1").strip() or "1"
                qty = int(qty_raw)
                total_cents = parse_amount_to_cents(form["price"].strip())
                year = int(form.get("year", str(pdate.year)).strip() or str(pdate.year))
                with self._conn() as conn:
                    sku = _get_or_create_item_sku(conn, item_name)
                    record_purchase(
                        conn,
                        purchase_date=pdate,
                        sku=sku,
                        quantity=qty,
                        total_cents=total_cents,
                        debit_account_code="501",
                        credit_account_code="101",
                        memo=item_name,
                    )
                self._redirect(f"/?year={year}")
                return

            if path == "/quick/delete":
                form = self._read_form()
                purchase_id = int(form["id"].strip())
                year = int(form.get("year", str(date.today().year)).strip() or str(date.today().year))
                with self._conn() as conn:
                    delete_purchase(conn, purchase_id)
                self._redirect(f"/?year={year}")
                return

            self._send_html(404, _layout("Not Found", "<p>Endpoint tidak ditemukan.</p>"))
        except Exception as e:
            self._redirect(f"/?err={_url_quote(str(e))}")

    def log_message(self, format: str, *args: Any) -> None:
        return


def _url_quote(value: str) -> str:
    out = ""
    for ch in value:
        o = ord(ch)
        if (48 <= o <= 57) or (65 <= o <= 90) or (97 <= o <= 122) or ch in "-._~":
            out += ch
        elif ch == " ":
            out += "+"
        else:
            out += f"%{o:02X}"
    return out


def _parse_year_month(value: str) -> tuple[int, int]:
    parts = value.split("-", 1)
    if len(parts) != 2:
        raise ValueError("Format bulan harus YYYY-MM")
    year = int(parts[0])
    month = int(parts[1])
    if month < 1 or month > 12:
        raise ValueError("Bulan harus 01..12")
    return year, month


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    import calendar

    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _home_page() -> str:
    return """<div class="grid">
  <div class="card">
    <h2>Input</h2>
    <ul>
      <li><a href="/accounts">Kelola akun</a></li>
      <li><a href="/items">Kelola barang</a></li>
      <li><a href="/journals/new">Input jurnal</a></li>
      <li><a href="/purchases/new">Input pembelian</a></li>
    </ul>
  </div>
  <div class="card">
    <h2>Monitoring</h2>
    <ul>
      <li><a href="/journals">Lihat jurnal</a></li>
      <li><a href="/purchases">Lihat pembelian</a></li>
      <li><a href="/reports">Laporan</a></li>
    </ul>
  </div>
</div>"""


def _error_box(error: str) -> str:
    if not error:
        return ""
    return f'<div class="err"><div><strong>Error</strong></div><div>{_h(error)}</div></div>'


def _ensure_default_accounts(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO accounts (code, name, type) VALUES (?, ?, ?)",
        ("101", "Kas", "ASSET"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO accounts (code, name, type) VALUES (?, ?, ?)",
        ("501", "Pengeluaran", "EXPENSE"),
    )
    conn.commit()


def _normalize_sku(name: str) -> str:
    cleaned: list[str] = []
    prev_dash = False
    for ch in name.strip().upper():
        if ch.isalnum():
            cleaned.append(ch)
            prev_dash = False
        else:
            if not prev_dash and cleaned:
                cleaned.append("-")
                prev_dash = True
    sku = "".join(cleaned).strip("-")
    if not sku:
        sku = "ITEM"
    return sku[:32]


def _get_or_create_item_sku(conn: sqlite3.Connection, name: str) -> str:
    if not name.strip():
        raise ValueError("Nama barang wajib diisi")
    row = conn.execute(
        "SELECT sku FROM items WHERE lower(name) = lower(?) LIMIT 1",
        (name.strip(),),
    ).fetchone()
    if row is not None:
        return str(row["sku"])

    base = _normalize_sku(name)
    for i in range(1, 100):
        sku = base if i == 1 else f"{base}-{i}"
        try:
            conn.execute(
                "INSERT INTO items (sku, name, unit) VALUES (?, ?, '')",
                (sku, name.strip()),
            )
            conn.commit()
            return sku
        except sqlite3.IntegrityError:
            continue
    raise ValueError("Gagal membuat SKU unik untuk barang")


def _simple_input_page(conn: sqlite3.Connection, year: int, error: str = "") -> str:
    summary = purchases_monthly_summary(conn, year)
    by_month = {r.month: r for r in summary}
    rows: list[list[str]] = []
    total_qty = 0
    total_cents = 0
    for m in range(1, 13):
        key = f"{year:04d}-{m:02d}"
        r = by_month.get(key)
        qty = r.quantity if r else 0
        cents = r.total_cents if r else 0
        total_qty += qty
        total_cents += cents
        rows.append([_h(key), _h(qty), _money(cents)])

    form = f"""
<form method="get" action="/" class="card">
  <div class="row"><label>Tahun<br/><input name="year" value="{_h(year)}" /></label></div>
  <button type="submit">Tampilkan</button>
</form>

<h2>Input Pengeluaran</h2>
<form method="post" action="/quick/add" class="card">
  <input type="hidden" name="year" value="{_h(year)}" />
  <div class="row"><label>Tanggal<br/><input name="date" required placeholder="YYYY-MM-DD" value="{_h(date.today().isoformat())}" /></label></div>
  <div class="row"><label>Nama Barang<br/><input name="name" required placeholder="contoh: Beras 5kg" /></label></div>
  <div class="row"><label>Jumlah Barang<br/><input name="qty" type="number" min="1" value="1" required /></label></div>
  <div class="row"><label>Total Harga (Rp)<br/><input name="price" required placeholder="contoh: 125000,50 atau 125.000,50" /></label></div>
  <button type="submit">Simpan</button>
</form>
"""

    table = _table(
        ["Bulan", "Jumlah Barang", "Total Pengeluaran"],
        rows + [[_h("TOTAL"), _h(total_qty), _money(total_cents)]],
    )

    purchases = list_recent_purchases(conn, year, limit=25)
    purchase_rows: list[list[str]] = []
    for p in purchases:
        purchase_rows.append(
            [
                _h(p["purchase_date"]),
                _h(p["name"]),
                _h(p["quantity"]),
                _money(int(p["total_cents"])),
                f"""
<form method=\"post\" action=\"/quick/delete\" class=\"actions\" onsubmit=\"return confirm('Hapus transaksi ini?')\">\
  <input type=\"hidden\" name=\"id\" value=\"{_h(p['id'])}\" />\
  <input type=\"hidden\" name=\"year\" value=\"{_h(year)}\" />\
  <button type=\"submit\" class=\"danger\">Hapus</button>\
</form>
""",
            ]
        )

    recent_table = _table(["Tanggal", "Barang", "Qty", "Total", ""], purchase_rows) if purchase_rows else "<p class=\"muted\">Belum ada transaksi untuk tahun ini.</p>"

    return (
        _error_box(error)
        + form
        + "<h2>Ringkasan Pengeluaran per Bulan</h2>"
        + table
        + "<h2>Transaksi Terbaru</h2>"
        + recent_table
    )


def _accounts_page(rows: list[sqlite3.Row], error: str = "") -> str:
    table = _table(
        ["Code", "Name", "Type"],
        [[_h(r["code"]), _h(r["name"]), _h(r["type"])] for r in rows],
    )
    form = """
<h2>Tambah Akun</h2>
<form method="post" action="/accounts/add">
  <div class="row"><label>Kode<br/><input name="code" required /></label></div>
  <div class="row"><label>Nama<br/><input name="name" required /></label></div>
  <div class="row"><label>Tipe<br/>
    <select name="type" required>
      <option value="ASSET">ASSET</option>
      <option value="LIABILITY">LIABILITY</option>
      <option value="EQUITY">EQUITY</option>
      <option value="REVENUE">REVENUE</option>
      <option value="EXPENSE">EXPENSE</option>
    </select>
  </label></div>
  <button type="submit">Simpan</button>
</form>
"""
    return _error_box(error) + table + form


def _items_page(rows: list[sqlite3.Row], error: str = "") -> str:
    table = _table(
        ["SKU", "Name", "Unit"],
        [[_h(r["sku"]), _h(r["name"]), _h(r["unit"])] for r in rows],
    )
    form = """
<h2>Tambah Barang</h2>
<form method="post" action="/items/add">
  <div class="row"><label>SKU<br/><input name="sku" required /></label></div>
  <div class="row"><label>Nama<br/><input name="name" required /></label></div>
  <div class="row"><label>Satuan<br/><input name="unit" /></label></div>
  <button type="submit">Simpan</button>
</form>
"""
    return _error_box(error) + table + form


def _journals_page(rows: list[sqlite3.Row], year: str = "", month: str = "", error: str = "") -> str:
    filters = f"""
<form method="get" action="/journals" class="card">
  <div class="row"><label>Tahun (opsional)<br/><input name="year" value="{_h(year)}" placeholder="2025" /></label></div>
  <div class="row"><label>Bulan (opsional)<br/><input name="month" value="{_h(month)}" placeholder="2025-01" /></label></div>
  <button type="submit">Filter</button>
</form>
<p><a href="/journals/new">+ Input jurnal baru</a></p>
"""
    table_rows: list[list[str]] = []
    for r in rows:
        jid = int(r["id"])
        table_rows.append(
            [
                f'<a href="/journals/{jid}">{jid}</a>',
                _h(r["entry_date"]),
                _h(r["memo"]),
                _h(r["ref"]),
            ]
        )
    table = _table(["Id", "Date", "Memo", "Ref"], table_rows)
    return _error_box(error) + filters + table


def _journal_detail_page(jr: sqlite3.Row, lines: list[sqlite3.Row]) -> str:
    hdr = f"<p><strong>Date:</strong> {_h(jr['entry_date'])} &nbsp; <strong>Ref:</strong> {_h(jr['ref'])}</p><p><strong>Memo:</strong> {_h(jr['memo'])}</p>"
    rows: list[list[str]] = []
    for ln in lines:
        dr_cents = int(ln["debit_cents"])
        cr_cents = int(ln["credit_cents"])
        dr = _money(dr_cents) if dr_cents else ""
        cr = _money(cr_cents) if cr_cents else ""
        rows.append([_h(ln["account_code"]), _h(ln["account_name"]), dr, cr, _h(ln["description"])])
    return hdr + _table(["Account", "Name", "Debit", "Credit", "Desc"], rows)


def _journal_new_page(accounts: list[sqlite3.Row], error: str = "") -> str:
    hint = "<p class=\"muted\">Format baris: <code>KODE_AKUN,DR|CR,NOMINAL[,DESKRIPSI]</code> (1 baris per transaksi).</p>"
    default_lines = "101,DR,100000\n301,CR,100000,Setoran modal"
    return (
        _error_box(error)
        + hint
        + f"""
<form method="post" action="/journals/post">
  <div class="row"><label>Tanggal<br/><input name="date" required placeholder="YYYY-MM-DD" /></label></div>
  <div class="row"><label>Memo<br/><input name="memo" /></label></div>
  <div class="row"><label>Ref<br/><input name="ref" /></label></div>
  <div class="row"><label>Lines<br/><textarea name="lines" required>{_h(default_lines)}</textarea></label></div>
  <button type="submit">Posting</button>
</form>
<h3>Daftar Akun</h3>
"""
        + _table(
            ["Code", "Name", "Type"],
            [[_h(r["code"]), _h(r["name"]), _h(r["type"])] for r in accounts],
        )
    )


def _purchases_page(rows: list[sqlite3.Row], month: str = "", error: str = "") -> str:
    filters = f"""
<form method="get" action="/purchases" class="card">
  <div class="row"><label>Bulan (opsional)<br/><input name="month" value="{_h(month)}" placeholder="2025-01" /></label></div>
  <button type="submit">Filter</button>
</form>
<p><a href="/purchases/new">+ Input pembelian baru</a></p>
"""
    table_rows: list[list[str]] = []
    for r in rows:
        table_rows.append(
            [
                _h(r["id"]),
                _h(r["purchase_date"]),
                _h(r["sku"]),
                _h(r["name"]),
                _h(r["quantity"]),
                _money(int(r["total_cents"])),
                _h(r["debit_account_code"]),
                _h(r["credit_account_code"]),
                _h(r["memo"]),
                f'<a href="/journals/{int(r["journal_id"])}">jurnal</a>',
            ]
        )
    table = _table(["Id", "Date", "SKU", "Name", "Qty", "Total", "DR", "CR", "Memo", "Link"], table_rows)
    return _error_box(error) + filters + table


def _purchase_new_page(accounts: list[sqlite3.Row], items: list[sqlite3.Row], error: str = "") -> str:
    return _error_box(error) + f"""
<form method="post" action="/purchases/add">
  <div class="row"><label>Tanggal<br/><input name="date" required placeholder="YYYY-MM-DD" /></label></div>
  <div class="row"><label>Barang<br/>{_select_items(items, "sku")}</label></div>
  <div class="row"><label>Qty<br/><input name="qty" type="number" min="1" required /></label></div>
  <div class="row"><label>Total (Rp)<br/><input name="total" required placeholder="125000,50 atau 125.000,50" /></label></div>
  <div class="row"><label>Akun Debit<br/>{_select_accounts(accounts, "debit_account")}</label></div>
  <div class="row"><label>Akun Kredit<br/>{_select_accounts(accounts, "credit_account")}</label></div>
  <div class="row"><label>Memo<br/><input name="memo" /></label></div>
  <button type="submit">Simpan</button>
</form>
"""


def _reports_page(conn: sqlite3.Connection, year: str, month: str, report_type: str, as_of: str, error: str = "") -> str:
    form = f"""
<form method="get" action="/reports" class="card">
  <div class="row"><label>Tahun<br/><input name="year" required value="{_h(year)}" /></label></div>
  <div class="row"><label>Bulan (opsional)<br/><input name="month" value="{_h(month)}" placeholder="2025-01" /></label></div>
  <div class="row"><label>Tipe<br/>
    <select name="type" required>
      <option value="pl"{" selected" if report_type == "pl" else ""}>Laba Rugi</option>
      <option value="bs"{" selected" if report_type == "bs" else ""}>Neraca</option>
      <option value="tb"{" selected" if report_type == "tb" else ""}>Neraca Saldo</option>
      <option value="cash"{" selected" if report_type == "cash" else ""}>Arus Kas Ringkas</option>
      <option value="purchases"{" selected" if report_type == "purchases" else ""}>Ringkas Pembelian (per SKU)</option>
      <option value="inventory"{" selected" if report_type == "inventory" else ""}>Ringkas Stok (akumulasi)</option>
    </select>
  </label></div>
  <div class="row"><label>As Of (khusus stok)<br/><input name="as_of" value="{_h(as_of)}" placeholder="YYYY-MM-DD" /></label></div>
  <button type="submit">Tampilkan</button>
</form>
"""

    body = ""
    try:
        year_i = int(year)
        month_i: int | None = None
        if month:
            y2, m2 = _parse_year_month(month)
            if y2 != year_i:
                raise ValueError("Tahun di bulan harus sama dengan tahun laporan")
            month_i = m2

        if report_type == "pl":
            pl = profit_and_loss_for_month(conn, year_i, month_i) if month_i else profit_and_loss(conn, year_i)
            body = _table(
                ["Year", "Revenue", "Expense", "Net Profit"],
                [[_h(pl.year), _money(pl.revenue_cents), _money(pl.expense_cents), _money(pl.net_profit_cents)]],
            )
        elif report_type == "bs":
            bs = balance_sheet_as_of_month_end(conn, year_i, month_i) if month_i else balance_sheet_as_of_year_end(conn, year_i)
            equity_total = bs.equity_cents + bs.retained_earnings_cents
            body = _table(
                ["As Of", "Assets", "Liabilities", "Equity", "Retained Earnings", "Equity Total"],
                [[
                    _h(bs.as_of.isoformat()),
                    _money(bs.assets_cents),
                    _money(bs.liabilities_cents),
                    _money(bs.equity_cents),
                    _money(bs.retained_earnings_cents),
                    _money(equity_total),
                ]],
            )
        elif report_type == "tb":
            tb = trial_balance_for_month(conn, year_i, month_i) if month_i else trial_balance_for_year(conn, year_i)
            body = _table(
                ["Code", "Name", "Type", "Debit", "Credit", "Balance"],
                [[
                    _h(r.code),
                    _h(r.name),
                    _h(r.type),
                    _money(r.debit_cents),
                    _money(r.credit_cents),
                    _money(r.balance_cents),
                ] for r in tb],
            )
        elif report_type == "cash":
            cs = cash_summary_for_month(conn, year_i, month_i) if month_i else cash_summary(conn, year_i)
            body = _table(
                ["Year", "Cash Accounts", "Inflow", "Outflow", "Net Change"],
                [[
                    _h(cs.year),
                    _h(",".join(cs.cash_account_codes) if cs.cash_account_codes else "-"),
                    _money(cs.inflow_cents),
                    _money(cs.outflow_cents),
                    _money(cs.net_change_cents),
                ]],
            )
        elif report_type == "purchases":
            if month_i is None:
                raise ValueError("Ringkas pembelian butuh bulan (YYYY-MM)")
            ps = purchases_summary_for_month(conn, year_i, month_i)
            body = _table(
                ["SKU", "Name", "Qty", "Total"],
                [[_h(r.sku), _h(r.name), _h(r.quantity), _money(r.total_cents)] for r in ps],
            )
        elif report_type == "inventory":
            if as_of:
                as_of_date = parse_iso_date(as_of)
            elif month_i is not None:
                _, end = _month_bounds(year_i, month_i)
                as_of_date = end
            else:
                as_of_date = date(year_i, 12, 31)
            inv = inventory_summary_as_of(conn, as_of_date)
            body = _table(
                ["SKU", "Name", "Unit", "Qty", "Total Cost"],
                [[_h(r.sku), _h(r.name), _h(r.unit), _h(r.quantity), _money(r.total_cents)] for r in inv],
            )
        else:
            body = "<p>Jenis laporan tidak dikenal.</p>"
    except Exception as e:
        body = _error_box(str(e))

    return _error_box(error) + form + body


def serve(cfg: WebConfig) -> None:
    httpd = ThreadingHTTPServer((cfg.host, cfg.port), _Handler)
    setattr(httpd, "cfg", cfg)
    httpd.serve_forever()
