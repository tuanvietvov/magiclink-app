"""Áp dụng bản ghi đã duyệt vào kho sản phẩm; lịch sử giá; embedding."""
import json
import shutil

from .. import db
from ..config import CFG, IMAGES_DIR
from . import extractor, llm

FIELDS = ("name", "name_vi", "line", "price_dealer", "price_retail", "price_project",
          "effective_date", "summary_vi")
PRICE_FIELDS = ("price_dealer", "price_retail", "price_project")
PROD_STATUSES = ["Đang sản xuất", "Mới", "Ngừng sản xuất"]


def log_change(pid: int, doc_id, source: str, kind: str, diff: dict):
    db.run("INSERT INTO product_changes(product_id,document_id,source,kind,diff) VALUES(?,?,?,?,?)",
           (pid, doc_id, source, kind, json.dumps(diff, ensure_ascii=False)))


def _differs(old, new) -> bool:
    if isinstance(new, float) and old is not None:
        return abs(new - old) >= 0.005
    return new != old


def apply_staged(ids: list[int]) -> tuple[list[int], dict]:
    """Duyệt các dòng chờ duyệt -> kho. Trả (danh sách product_id đã chạm tới, đếm theo loại thay đổi).
    Mỗi thay đổi được ghi vào `product_changes` để hiển thị ở trang Cập nhật gần đây."""
    touched = []
    counts = {"new": 0, "price": 0, "info": 0, "same": 0}
    had_products = bool(db.one("SELECT 1 FROM products LIMIT 1"))
    for sid in ids:
        s = db.one("SELECT * FROM staged WHERE id=?", (sid,))
        if not s or s["status"] != "pending":
            continue
        vals = {f: s[f] for f in FIELDS if s[f] not in (None, "")}
        p = extractor.find_product(s["sku"], s["name"])
        doc = db.one("SELECT filename FROM documents WHERE id=?", (s["document_id"],))
        source = doc["filename"] if doc else "tài liệu"
        if p:
            pid = p["id"]
            diff = {f: [p[f], v] for f, v in vals.items() if _differs(p[f], v)}
            sets = dict(vals)
            if s["sku"] and not p["sku"]:
                sets["sku"] = s["sku"]
            if s["image"]:
                sets["image"] = s["image"]
            if p["prod_status"] == "Ngừng sản xuất" and any(f in vals for f in PRICE_FIELDS):
                sets["prod_status"] = "Đang sản xuất"
            if sets:
                cols = ", ".join(f"{k}=?" for k in sets)
                db.run(f"UPDATE products SET {cols}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (*sets.values(), pid))
            price_changed = any(f in diff for f in PRICE_FIELDS)
            kind = "price" if price_changed else ("info" if diff else "same")
        else:
            cols = list(vals) + ["sku", "image", "vat", "prod_status"]
            args = [*vals.values(), s["sku"], s["image"], CFG["pricing"]["vat_default"],
                    "Mới" if had_products else "Đang sản xuất"]
            pid = db.run(f"INSERT INTO products({','.join(cols)}) VALUES({','.join('?' * len(cols))})", args)
            price_changed = any(f in vals for f in PRICE_FIELDS)
            diff = {f: [None, v] for f, v in vals.items() if f in PRICE_FIELDS or f == "name"}
            kind = "new"
        counts[kind] += 1
        if kind != "same":
            log_change(pid, s["document_id"], source, kind, diff)
        if price_changed:
            cur = db.one("SELECT * FROM products WHERE id=?", (pid,))
            db.run("INSERT INTO price_history(product_id,price_dealer,price_retail,price_project,"
                   "effective_date,document_id) VALUES(?,?,?,?,?,?)",
                   (pid, cur["price_dealer"], cur["price_retail"], cur["price_project"],
                    cur["effective_date"] or extractor.default_effective_date(), s["document_id"]))
        db.run("UPDATE staged SET status='approved', product_id=? WHERE id=?", (pid, sid))
        db.reindex_product(pid)
        touched.append(pid)
    return touched, counts


def reject_staged(ids: list[int]):
    for sid in ids:
        db.run("UPDATE staged SET status='rejected' WHERE id=? AND status='pending'", (sid,))


def refresh_document_status(doc_id: int):
    left = db.one("SELECT count(*) c FROM staged WHERE document_id=? AND status='pending'", (doc_id,))["c"]
    if left == 0:
        db.run("UPDATE documents SET status='done', message='Đã duyệt xong' WHERE id=? AND status='review'",
               (doc_id,))


def embed_text(p) -> str:
    return " ".join(str(p[k] or "") for k in ("name", "name_vi", "line", "summary_vi")).strip()


def compute_embeddings(ids: list[int] | None = None) -> int:
    rows = (db.q(f"SELECT * FROM products WHERE id IN ({','.join('?' * len(ids))})", ids) if ids
            else db.q("SELECT * FROM products WHERE embedding IS NULL"))
    n = 0
    for i in range(0, len(rows), 16):
        batch = rows[i:i + 16]
        vecs = llm.embed([embed_text(p) or "?" for p in batch])
        for p, v in zip(batch, vecs):
            db.run("UPDATE products SET embedding=? WHERE id=?", (json.dumps(v), p["id"]))
            n += 1
    return n


def product_image_path(name: str):
    return IMAGES_DIR / name


def copy_image(src, dst_name):
    shutil.copyfile(src, IMAGES_DIR / dst_name)
