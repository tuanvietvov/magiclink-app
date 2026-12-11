"""Snapshot & Rollback: chụp bản sao các bảng dữ liệu trước khi thay đổi lớn, khôi phục bằng một nút bấm.

Mỗi snapshot là một file SQLite nhỏ trong data/snapshots/ chỉ chứa các bảng của nhóm (`SCOPES`).
Khôi phục chỉ ghi đè đúng các bảng đó; tài khoản, báo giá, bảo hành... không bị đụng tới.
"""
import sqlite3
from datetime import datetime
from pathlib import Path

from .. import timeutil
from .. import db
from ..config import DB_PATH, SNAP_DIR

SCOPES = {
    "catalog": ["products", "price_history", "product_changes"],
    "customers": ["customers", "customer_changes", "supplied", "projects"],
    "inventory": ["inventory", "inventory_moves", "inventory_imports"],
}
KINDS = {"catalog": "Bảng giá & sản phẩm", "customers": "Khách hàng & lịch sử mua", "inventory": "Tồn kho"}
KEEP = 40  # số snapshot giữ lại cho mỗi nhóm


def _raw():
    return sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)


def take(kind: str, label: str, user_id=None) -> int:
    """Chụp snapshot của nhóm `kind`. Trả snapshot id."""
    tables = SCOPES[kind]
    path = SNAP_DIR / f"{timeutil.now():%Y%m%d_%H%M%S_%f}_{kind}.db"
    c = _raw()
    try:
        c.execute("ATTACH DATABASE ? AS snap", (str(path),))
        for t in tables:
            c.execute(f"CREATE TABLE snap.{t} AS SELECT * FROM main.{t}")
        c.execute("DETACH DATABASE snap")
    finally:
        c.close()
    sid = db.run("INSERT INTO snapshots(kind,label,path,created_by) VALUES(?,?,?,?)",
                 (kind, label[:200], str(path), user_id))
    _prune(kind)
    return sid


def _prune(kind: str):
    for r in db.q("SELECT id, path FROM snapshots WHERE kind=? ORDER BY id DESC LIMIT -1 OFFSET ?", (kind, KEEP)):
        try:
            Path(r["path"]).unlink(missing_ok=True)
        except OSError:
            pass
        db.run("DELETE FROM snapshots WHERE id=?", (r["id"],))


def rollback(snapshot_id: int, user_id=None) -> str:
    """Khôi phục các bảng của snapshot. Tự chụp một snapshot 'trước khi khôi phục' để hoàn tác được."""
    s = db.one("SELECT * FROM snapshots WHERE id=?", (snapshot_id,))
    if not s or not Path(s["path"]).exists():
        raise ValueError("Snapshot không tồn tại hoặc file đã bị xóa")
    kind = s["kind"]
    take(kind, f"Tự động: trước khi khôi phục #{snapshot_id}", user_id)
    c = _raw()
    try:
        c.execute("ATTACH DATABASE ? AS snap", (s["path"],))
        c.execute("BEGIN IMMEDIATE")
        try:
            for t in SCOPES[kind]:
                main_cols = [r[1] for r in c.execute(f"PRAGMA main.table_info({t})")]
                snap_cols = {r[1] for r in c.execute(f"PRAGMA snap.table_info({t})")}
                cols = ", ".join(x for x in main_cols if x in snap_cols)
                c.execute(f"DELETE FROM main.{t}")
                c.execute(f"INSERT INTO main.{t}({cols}) SELECT {cols} FROM snap.{t}")
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
        c.execute("DETACH DATABASE snap")
    finally:
        c.close()
    if kind == "catalog":
        db.run("DELETE FROM products_fts WHERE rowid NOT IN (SELECT id FROM products)")
        for r in db.q("SELECT id FROM products"):
            db.reindex_product(r["id"])
    return f"Đã khôi phục '{KINDS[kind]}' về snapshot #{snapshot_id} ({s['created_at']})"


def listing(limit=100):
    return db.q("SELECT s.*, u.username FROM snapshots s LEFT JOIN users u ON u.id=s.created_by "
                "ORDER BY s.id DESC LIMIT ?", (limit,))
