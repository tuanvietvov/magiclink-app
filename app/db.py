"""SQLite + FTS5 (tìm không dấu)."""
import re
import sqlite3
import unicodedata
from contextlib import contextmanager

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, full_name TEXT,
  role TEXT NOT NULL, salt TEXT NOT NULL, pw_hash TEXT NOT NULL,
  must_change INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, filename TEXT, path TEXT, doc_type TEXT,
  status TEXT DEFAULT 'queued', message TEXT DEFAULT '', pages INTEGER DEFAULT 0,
  source TEXT DEFAULT 'upload', uploaded_by INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS staged(
  id INTEGER PRIMARY KEY, document_id INTEGER, key TEXT, sku TEXT, name TEXT,
  name_vi TEXT, line TEXT, price_dealer REAL, price_retail REAL, price_project REAL,
  effective_date TEXT, summary_vi TEXT, image TEXT, page INTEGER,
  flags TEXT DEFAULT '[]', change_type TEXT, diff TEXT DEFAULT '{}',
  product_id INTEGER, status TEXT DEFAULT 'pending',
  UNIQUE(document_id, key));
CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY, sku TEXT UNIQUE, name TEXT, name_vi TEXT, line TEXT,
  price_dealer REAL, price_retail REAL, price_project REAL, vat REAL,
  effective_date TEXT, summary_vi TEXT, image TEXT,
  prod_status TEXT DEFAULT 'Đang sản xuất', embedding TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS price_history(
  id INTEGER PRIMARY KEY, product_id INTEGER, price_dealer REAL, price_retail REAL,
  price_project REAL, effective_date TEXT, document_id INTEGER,
  recorded_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE VIRTUAL TABLE IF NOT EXISTS products_fts USING fts5(txt, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS customers(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, type TEXT DEFAULT 'Bán lẻ',
  tax_code TEXT, contact TEXT, phone TEXT, email TEXT, address TEXT, notes TEXT,
  owner_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY, customer_id INTEGER, name TEXT NOT NULL,
  description TEXT, status TEXT DEFAULT 'Đang triển khai',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS supplied(
  id INTEGER PRIMARY KEY, customer_id INTEGER, project_id INTEGER, product_id INTEGER,
  qty INTEGER DEFAULT 1, supplied_date TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS quotes(
  id INTEGER PRIMARY KEY, number TEXT UNIQUE, customer_id INTEGER, project_id INTEGER,
  created_by INTEGER, status TEXT DEFAULT 'Nháp', fx REAL, discount_pct REAL DEFAULT 0,
  approved_by INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS quote_items(
  id INTEGER PRIMARY KEY, quote_id INTEGER, product_id INTEGER, sku TEXT, name TEXT,
  qty INTEGER DEFAULT 1, unit_usd REAL, vat_pct REAL, price_note TEXT);
CREATE TABLE IF NOT EXISTS product_changes(
  id INTEGER PRIMARY KEY, product_id INTEGER, document_id INTEGER, source TEXT,
  kind TEXT, diff TEXT DEFAULT '{}', created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_changes_doc ON product_changes(document_id);
CREATE TABLE IF NOT EXISTS customer_changes(
  id INTEGER PRIMARY KEY, customer_id INTEGER, field TEXT, old_value TEXT, new_value TEXT,
  changed_by INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_cust_changes ON customer_changes(customer_id);
CREATE TABLE IF NOT EXISTS purchase_imports(
  id INTEGER PRIMARY KEY, customer_id INTEGER, filename TEXT, file_hash TEXT,
  status TEXT DEFAULT 'preview', rows_json TEXT DEFAULT '[]', n_ok INTEGER DEFAULT 0,
  n_bad INTEGER DEFAULT 0, n_dup INTEGER DEFAULT 0, created_by INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS suggestion_log(
  id INTEGER PRIMARY KEY, customer_id INTEGER, product_id INTEGER, kind TEXT,
  quote_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS campaigns(
  id INTEGER PRIMARY KEY, document_id INTEGER, title TEXT, content TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS posts(
  id INTEGER PRIMARY KEY, campaign_id INTEGER, content TEXT, source TEXT,
  status TEXT DEFAULT 'Chờ duyệt', created_by INTEGER, approved_by INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
"""


# Bảng bổ sung (phương án chính thức): đa vai trò, audit, snapshot, tồn kho, bảo hành, Tech Specs...
SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS user_roles(user_id INTEGER NOT NULL, role TEXT NOT NULL, PRIMARY KEY(user_id, role));
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP, user_id INTEGER, username TEXT, ip TEXT,
  action TEXT, target TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(id DESC);
CREATE TABLE IF NOT EXISTS login_attempts(
  id INTEGER PRIMARY KEY, ip TEXT, username TEXT, ok INTEGER, at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_login_ip ON login_attempts(ip, id);
CREATE TABLE IF NOT EXISTS snapshots(
  id INTEGER PRIMARY KEY, kind TEXT, label TEXT, path TEXT, created_by INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY, user_id INTEGER, title TEXT, body TEXT, link TEXT, is_read INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, is_read);
CREATE TABLE IF NOT EXISTS job_runs(name TEXT PRIMARY KEY, last_key TEXT, last_at TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS inventory(
  sku TEXT PRIMARY KEY, product_id INTEGER, name TEXT, qty INTEGER DEFAULT 0,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS inventory_moves(
  id INTEGER PRIMARY KEY, sku TEXT, product_id INTEGER, delta INTEGER, kind TEXT, ref TEXT, note TEXT,
  move_date TEXT, import_id INTEGER, created_by INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_inv_moves_imp ON inventory_moves(import_id);
CREATE TABLE IF NOT EXISTS inventory_imports(
  id INTEGER PRIMARY KEY, kind TEXT, filename TEXT, file_hash TEXT, source TEXT DEFAULT 'upload',
  status TEXT DEFAULT 'preview', rows_json TEXT DEFAULT '[]', n_ok INTEGER DEFAULT 0, n_bad INTEGER DEFAULT 0,
  n_dup INTEGER DEFAULT 0, created_by INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS warranty_cases(
  id INTEGER PRIMARY KEY, sku TEXT, product_id INTEGER, device_name TEXT, serial TEXT, customer_id INTEGER,
  project_id INTEGER, issue TEXT, start_date TEXT, tech_id INTEGER, status TEXT DEFAULT 'Mới tiếp nhận',
  next_check_date TEXT, last_reminded TEXT, note TEXT, source TEXT DEFAULT 'web', created_by INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS warranty_events(
  id INTEGER PRIMARY KEY, case_id INTEGER, status TEXT, note TEXT, by_user INTEGER,
  at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS techspec_jobs(
  id INTEGER PRIMARY KEY, quote_id INTEGER, status TEXT DEFAULT 'queued', message TEXT DEFAULT '',
  zip_path TEXT, missing TEXT DEFAULT '[]', created_by INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS inbox_files(
  id INTEGER PRIMARY KEY, file_hash TEXT UNIQUE, filename TEXT, channel TEXT, result TEXT,
  at TEXT DEFAULT CURRENT_TIMESTAMP);
"""


def unaccent(s) -> str:
    s = unicodedata.normalize("NFD", str(s or "")).replace("đ", "d").replace("Đ", "D")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return s.lower()


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    try:
        yield c
        c.commit()
    finally:
        c.close()


# Cột thêm sau này (SQLite không có ADD COLUMN IF NOT EXISTS)
EXTRA_COLUMNS = [
    ("products", "web_id", "INTEGER"), ("products", "price_web_vnd", "REAL"), ("products", "brand", "TEXT"),
    ("products", "short_desc", "TEXT"), ("products", "detail_html", "TEXT"), ("products", "spec_html", "TEXT"),
    ("products", "images", "TEXT"), ("products", "source_url", "TEXT"), ("products", "categories", "TEXT"),
    ("documents", "file_hash", "TEXT"),
    ("users", "position", "TEXT"), ("users", "birth_date", "TEXT"), ("users", "phone", "TEXT"),
    ("users", "email", "TEXT"), ("users", "is_active", "INTEGER DEFAULT 1"),
    ("customers", "is_active", "INTEGER DEFAULT 1"), ("customers", "industry", "TEXT"),
    ("customers", "website", "TEXT"), ("customers", "contact_position", "TEXT"),
    ("customers", "source", "TEXT"), ("customers", "updated_at", "TEXT"), ("customers", "updated_by", "INTEGER"),
    ("supplied", "import_id", "INTEGER"),
    ("quote_items", "unit_vnd_fixed", "REAL"),  # dòng chỉ có giá niêm yết VNĐ: giữ VNĐ, không quy đổi USD
    ("products", "spec_url", "TEXT"),  # đường dẫn PDF Tech Specs nhập tay (ghi đè tự dò)
]


def init_db():
    with conn() as c:
        c.executescript(SCHEMA)
        c.executescript(SCHEMA_V2)
        for table, col, typ in EXTRA_COLUMNS:
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_products_web_id ON products(web_id)")


def q(sql, args=()):
    with conn() as c:
        return c.execute(sql, args).fetchall()


def one(sql, args=()):
    with conn() as c:
        return c.execute(sql, args).fetchone()


def run(sql, args=()):
    with conn() as c:
        return c.execute(sql, args).lastrowid


def get_setting(key, default=None):
    r = one("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default


def set_setting(key, value):
    run("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value))


def reindex_product(pid: int):
    p = one("SELECT * FROM products WHERE id=?", (pid,))
    if not p:
        return
    txt = unaccent(" ".join(str(p[k] or "") for k in ("sku", "name", "name_vi", "line", "summary_vi", "short_desc",
                                                      "brand", "categories")))
    with conn() as c:
        c.execute("DELETE FROM products_fts WHERE rowid=?", (pid,))
        c.execute("INSERT INTO products_fts(rowid, txt) VALUES(?,?)", (pid, txt))


def search_ids(query: str):
    toks = re.findall(r"[a-z0-9]+", unaccent(query))
    if not toks:
        return None
    expr = " ".join(f'"{t}"*' for t in toks)
    return [r["rowid"] for r in q("SELECT rowid FROM products_fts WHERE products_fts MATCH ?", (expr,))]
