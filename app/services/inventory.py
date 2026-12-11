"""Tồn kho theo bán hàng ngày: đọc Excel -> xem trước -> xác nhận -> trừ tồn (một transaction) -> xuất file Excel.

Khớp sản phẩm chỉ theo SKU/tên đúng (không đoán gần đúng). Mọi biến động nằm trong inventory_moves nên hoàn tác được.
Kiểu file: 'sales' (bán hàng ngày: trừ tồn) và 'opening' (tồn đầu/kiểm kê: đặt số tồn thành SL trong file).
"""
import hashlib
import io
import json
import re
from datetime import date, timedelta
from pathlib import Path

from .. import timeutil
from .. import db
from ..config import OUTBOX_DIR
from . import mailer, skills, snapshot
from .purchase_import import _date, _match

KINDS = {"sales": "Bán hàng ngày (trừ tồn)", "opening": "Tồn đầu / kiểm kê (đặt số tồn)"}
MAX_ROWS = 5000
TEMPLATE_HEAD = {"sales": ["SKU / Mã SP", "Tên sản phẩm", "Số lượng", "Ngày bán", "Ghi chú"],
                 "opening": ["SKU / Mã SP", "Tên sản phẩm", "Số lượng", "Ngày", "Ghi chú"]}


def _hdr_patterns():
    cols = skills.load("inventory_skill")["columns"]
    return [(f, r"\b(" + "|".join(re.escape(db.unaccent(w)) for w in ws) + r")\b") for f, ws in cols.items()]


def _map(cells) -> dict:
    mapping = {}
    pats = _hdr_patterns()
    for i, c in enumerate(cells):
        h = db.unaccent(c).strip()
        for field, pat in pats:
            if h and field not in mapping and re.search(pat, h):
                mapping[field] = i
                break
    return mapping


def template_xlsx(kind: str = "sales") -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ban hang ngay" if kind == "sales" else "Ton dau"
    ws.append(TEMPLATE_HEAD[kind])
    ws.append(["ATEM-MINI-PRO", "ATEM Mini Pro", 2, timeutil.today(), ""])
    for c in ws[1]:
        c.font = Font(bold=True)
    for col, w in zip("ABCDE", (22, 34, 10, 14, 28)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _int(v):
    try:
        f = float(str(v).replace(",", ".").strip())
    except ValueError:
        return None
    return int(f) if f == int(f) else None


def parse(data: bytes, kind: str) -> list[dict]:
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Không đọc được file Excel: {e}") from e
    out = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        hdr_i, mp = None, {}
        for i, r in enumerate(rows[:15]):
            m = _map(r)
            if ("sku" in m or "name" in m) and "qty" in m:
                hdr_i, mp = i, m
                break
        if hdr_i is None:
            continue
        for n, r in enumerate(rows[hdr_i + 1:], start=hdr_i + 2):
            if not any(c not in (None, "") for c in r):
                continue
            g = lambda f: (r[mp[f]] if f in mp and mp[f] < len(r) else None)  # noqa: E731
            sku, name = str(g("sku") or "").strip(), str(g("name") or "").strip()
            raw_d = g("date")
            d = _date(raw_d) if raw_d not in (None, "") else None
            qty = _int(g("qty")) if g("qty") not in (None, "") else None
            rec = {"row": n, "sheet": ws.title, "sku": sku, "name": name, "qty": qty, "date": d,
                   "note": str(g("note") or "").strip(), "product_id": None, "error": "", "warn": ""}
            if raw_d not in (None, "") and not d:
                rec["error"] = f"Ngày không hợp lệ: {raw_d}"
            elif qty is None or qty < 0 or (kind == "sales" and qty == 0):
                rec["error"] = "Số lượng không hợp lệ"
            elif not sku and not name:
                rec["error"] = "Thiếu mã và tên sản phẩm"
            else:
                rec["product_id"] = _match(sku, name)
                if not rec["product_id"]:
                    rec["error"] = "Không tìm thấy sản phẩm trong kho (cần đúng SKU/tên)"
            out.append(rec)
            if len(out) > MAX_ROWS:
                raise ValueError(f"File có quá {MAX_ROWS} dòng")
    wb.close()
    if not out:
        raise ValueError("Không nhận ra tiêu đề cột. Cần cột SKU (hoặc Tên) và Số lượng (xem file mẫu).")
    return out


def _stock(product_id) -> int:
    r = db.one("SELECT qty FROM inventory WHERE product_id=?", (product_id,))
    return r["qty"] if r else 0


def stage(kind: str, filename: str, data: bytes, user_id, source: str = "upload") -> int:
    if kind not in KINDS:
        raise ValueError("Loại file không hợp lệ")
    h = hashlib.sha256(data).hexdigest()
    dup = db.one("SELECT id FROM inventory_imports WHERE file_hash=? AND kind=? AND status IN ('preview','applied')",
                 (h, kind))
    if dup:
        raise ValueError(f"File này đã được nhập (lần nhập #{dup['id']})")
    recs = parse(data, kind)
    run = {}
    for r in recs:  # cảnh báo bán vượt tồn (tính cộng dồn theo thứ tự dòng)
        pid = r["product_id"]
        if pid and not r["error"] and kind == "sales":
            run.setdefault(pid, _stock(pid))
            run[pid] -= r["qty"]
            if run[pid] < 0:
                r["warn"] = f"Vượt tồn: còn {run[pid] + r['qty']}, bán {r['qty']}"
    n_ok = sum(1 for r in recs if r["product_id"] and not r["error"])
    return db.run("INSERT INTO inventory_imports(kind,filename,file_hash,source,rows_json,n_ok,n_bad,created_by) "
                  "VALUES(?,?,?,?,?,?,?,?)",
                  (kind, filename, h, source, json.dumps(recs, ensure_ascii=False), n_ok, len(recs) - n_ok, user_id))


def apply(import_id: int, user_id=None) -> tuple[int, int]:
    """Ghi các dòng hợp lệ. Trả (số dòng đã ghi, số dòng làm tồn âm). Chỉ chạy được một lần."""
    imp = db.one("SELECT * FROM inventory_imports WHERE id=?", (import_id,))
    if not imp or imp["status"] != "preview":
        raise ValueError("Lần nhập này đã được xử lý")
    snapshot.take("inventory", f"Trước khi nhập tồn kho #{import_id} ({imp['filename']})", user_id)
    n = neg = 0
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        for r in json.loads(imp["rows_json"]):
            if not r["product_id"] or r["error"]:
                continue
            p = c.execute("SELECT id, sku, name FROM products WHERE id=?", (r["product_id"],)).fetchone()
            if not p:
                continue
            sku = p["sku"] or f"ID{p['id']}"
            cur = c.execute("SELECT qty FROM inventory WHERE sku=?", (sku,)).fetchone()
            now = cur["qty"] if cur else 0
            delta = -r["qty"] if imp["kind"] == "sales" else r["qty"] - now
            new = now + delta
            neg += 1 if new < 0 else 0
            c.execute("INSERT INTO inventory(sku,product_id,name,qty,updated_at) VALUES(?,?,?,?,CURRENT_TIMESTAMP) "
                      "ON CONFLICT(sku) DO UPDATE SET qty=excluded.qty, updated_at=CURRENT_TIMESTAMP, name=excluded.name",
                      (sku, p["id"], p["name"], new))
            c.execute("INSERT INTO inventory_moves(sku,product_id,delta,kind,ref,note,move_date,import_id,created_by) "
                      "VALUES(?,?,?,?,?,?,?,?,?)",
                      (sku, p["id"], delta, imp["kind"], imp["filename"], r["note"], r["date"], import_id, user_id))
            n += 1
        c.execute("UPDATE inventory_imports SET status='applied' WHERE id=?", (import_id,))
    write_export()
    return n, neg


def undo(import_id: int, user_id=None) -> int:
    imp = db.one("SELECT * FROM inventory_imports WHERE id=?", (import_id,))
    if not imp or imp["status"] != "applied":
        raise ValueError("Lần nhập này không thể hoàn tác")
    snapshot.take("inventory", f"Trước khi hoàn tác nhập tồn kho #{import_id}", user_id)
    with db.conn() as c:
        moves = c.execute("SELECT * FROM inventory_moves WHERE import_id=?", (import_id,)).fetchall()
        for m in moves:
            c.execute("UPDATE inventory SET qty=qty-?, updated_at=CURRENT_TIMESTAMP WHERE sku=?", (m["delta"], m["sku"]))
        c.execute("DELETE FROM inventory_moves WHERE import_id=?", (import_id,))
        c.execute("UPDATE inventory_imports SET status='undone' WHERE id=?", (import_id,))
    write_export()
    return len(moves)


# ---------- Xuất file & email báo cáo ----------

def export_xlsx() -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    cfg = skills.load("inventory_skill")["export"]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (cfg.get("sheet") or "Ton kho")[:31]
    ws.append(["SKU", "Tên sản phẩm", "Số lượng tồn", "Cập nhật lúc"])
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in db.q("SELECT * FROM inventory ORDER BY sku"):
        ws.append([r["sku"], r["name"], r["qty"], r["updated_at"]])
    for col, w in zip("ABCD", (24, 44, 14, 20)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_dir() -> Path:
    d = db.get_setting("inventory_export_dir", "") or skills.load("inventory_skill")["export"].get("directory") or ""
    p = Path(d) if d else OUTBOX_DIR
    p.mkdir(parents=True, exist_ok=True)
    return p


def write_export() -> Path | None:
    """Ghi đè file tồn kho mới nhất vào thư mục chỉ định. Lỗi ghi (ổ mạng mất) không làm hỏng nghiệp vụ chính."""
    name = skills.load("inventory_skill")["export"].get("filename") or "ton_kho_moi_nhat.xlsx"
    try:
        p = export_dir() / Path(name).name
        p.write_bytes(export_xlsx())
        return p
    except OSError:
        return None


def send_weekly_report() -> tuple[bool, str]:
    """Email file tồn kho chốt cuối tuần trước tới danh sách người nhận."""
    last = timeutil.today() - timedelta(days=7)
    week = f"{last.isocalendar().year}-W{last.isocalendar().week:02d}"
    cfg = skills.load("inventory_skill")["weekly_email"]
    to = mailer.settings()["stock_to"]
    if not to:
        return False, "Chưa có danh sách email nhận báo cáo tồn kho (Cài đặt > Email)"
    write_export()
    fname = f"ton_kho_{week}.xlsx"
    return mailer.send(to, cfg["subject"].format(week=week), cfg["body"].format(week=week),
                       [(fname, export_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")])


def listing(q: str = ""):
    rows = db.q("SELECT i.*, p.name_vi FROM inventory i LEFT JOIN products p ON p.id=i.product_id ORDER BY i.sku")
    if q.strip():
        k = db.unaccent(q)
        rows = [r for r in rows if k in db.unaccent(f"{r['sku']} {r['name']} {r['name_vi'] or ''}")]
    return rows
