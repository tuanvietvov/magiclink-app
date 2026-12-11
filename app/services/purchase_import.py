"""Nhập lịch sử mua hàng của khách từ Excel: đọc -> xem trước -> xác nhận mới ghi vào `supplied`."""
import hashlib
import io
import json
import re
from datetime import date, datetime

from .. import db

HDR = [
    ("sku", r"\b(sku|part|model|ma|code)\b|ma (sp|hang|san pham)|order code"),
    ("name", r"\b(ten|name|product|san pham|thiet bi|hang hoa)\b|ten (sp|hang|san pham|thiet bi)"),
    ("qty", r"\b(sl|qty|quantity)\b|so luong"),
    ("date", r"\bngay\b|\bdate\b"),
    ("project", r"du an|project"),
    ("note", r"ghi chu|note"),
]
TEMPLATE_HEAD = ["SKU / Mã SP", "Tên sản phẩm", "Số lượng", "Ngày mua", "Dự án", "Ghi chú"]
MAX_ROWS = 5000


def _map(cells) -> dict:
    mapping = {}
    for i, c in enumerate(cells):
        h = db.unaccent(c).strip()
        for field, pat in HDR:
            if h and field not in mapping and re.search(pat, h):
                mapping[field] = i
                break
    return mapping


def _date(v):
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = str(v or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _qty(v) -> int:
    try:
        return max(1, int(float(str(v).replace(",", ".").strip()))) if v not in (None, "") else 1
    except ValueError:
        return 1


def _match(sku: str, name: str):
    """SKU khớp đúng trước, rồi tên khớp đúng (không dấu). Không đoán gần đúng."""
    if sku:
        r = db.one("SELECT id FROM products WHERE lower(trim(sku))=lower(?)", (sku.strip(),))
        if r:
            return r["id"]
    if name:
        key = db.unaccent(name).strip()
        for r in db.q("SELECT id, name, name_vi FROM products WHERE name LIKE ? OR name_vi LIKE ? LIMIT 50",
                      (f"%{name.strip()[:40]}%",) * 2):
            if key in (db.unaccent(r["name"]).strip(), db.unaccent(r["name_vi"]).strip()):
                return r["id"]
    return None


def template_xlsx() -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Lich su mua"
    ws.append(TEMPLATE_HEAD)
    ws.append(["ATEM-MINI-PRO", "ATEM Mini Pro", 2, date(2025, 3, 15), "Phòng thu VOV", ""])
    for c in ws[1]:
        c.font = Font(bold=True)
    for col, w in zip("ABCDEF", (22, 34, 10, 14, 24, 28)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def parse(data: bytes) -> list[dict]:
    """Trả danh sách dòng {row, sku, name, qty, date, project, note, product_id|None, error}. Ném ValueError nếu file sai."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as e:  # file hỏng / không phải xlsx
        raise ValueError(f"Không đọc được file Excel: {e}") from e
    out = []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        hdr_i, mp = None, {}
        for i, r in enumerate(rows[:15]):
            m = _map(r)
            if ("sku" in m or "name" in m) and len(m) >= 2:
                hdr_i, mp = i, m
                break
        if hdr_i is None:
            continue
        for n, r in enumerate(rows[hdr_i + 1:], start=hdr_i + 2):
            if not any(c not in (None, "") for c in r):
                continue
            g = lambda f: (r[mp[f]] if f in mp and mp[f] < len(r) else None)  # noqa: E731
            sku, name = str(g("sku") or "").strip(), str(g("name") or "").strip()
            raw_date = g("date")
            d = _date(raw_date) if raw_date not in (None, "") else None
            rec = {"row": n, "sheet": ws.title, "sku": sku, "name": name, "qty": _qty(g("qty")), "date": d,
                   "project": str(g("project") or "").strip(), "note": str(g("note") or "").strip(),
                   "product_id": None, "error": ""}
            if raw_date not in (None, "") and not d:
                rec["error"] = f"Ngày không hợp lệ: {raw_date}"
            elif not sku and not name:
                rec["error"] = "Thiếu mã và tên sản phẩm"
            else:
                rec["product_id"] = _match(sku, name)
                if not rec["product_id"]:
                    rec["error"] = "Không tìm thấy sản phẩm trong kho"
            out.append(rec)
            if len(out) > MAX_ROWS:
                raise ValueError(f"File có quá {MAX_ROWS} dòng")
    wb.close()
    if not out:
        raise ValueError("Không nhận ra tiêu đề cột. Cần có cột SKU hoặc Tên sản phẩm (xem file mẫu).")
    return out


def _is_dup(customer_id: int, rec: dict) -> bool:
    return bool(db.one("SELECT 1 FROM supplied WHERE customer_id=? AND product_id=? AND "
                       "coalesce(supplied_date,'')=coalesce(?,'') AND qty=?",
                       (customer_id, rec["product_id"], rec["date"], rec["qty"])))


def stage(customer_id: int, filename: str, data: bytes, user_id: int) -> int:
    """Đọc file, lưu bản xem trước (chưa ghi vào supplied). Trả import_id."""
    recs = parse(data)
    seen = set()
    for r in recs:
        if r["product_id"]:
            key = (r["product_id"], r["date"], r["qty"])
            if _is_dup(customer_id, r) or key in seen:
                r["error"] = "Trùng với dữ liệu đã có"
                r["dup"] = True
            seen.add(key)
    n_ok = sum(1 for r in recs if r["product_id"] and not r["error"])
    n_dup = sum(1 for r in recs if r.get("dup"))
    return db.run("INSERT INTO purchase_imports(customer_id,filename,file_hash,rows_json,n_ok,n_bad,n_dup,created_by)"
                  " VALUES(?,?,?,?,?,?,?,?)",
                  (customer_id, filename, hashlib.sha256(data).hexdigest(), json.dumps(recs, ensure_ascii=False),
                   n_ok, len(recs) - n_ok - n_dup, n_dup, user_id))


def apply(import_id: int) -> int:
    """Ghi các dòng hợp lệ vào supplied. Chỉ chạy một lần cho mỗi lần nhập."""
    imp = db.one("SELECT * FROM purchase_imports WHERE id=?", (import_id,))
    if not imp or imp["status"] != "preview":
        raise ValueError("Lần nhập này đã được xử lý")
    n = 0
    with db.conn() as c:
        for r in json.loads(imp["rows_json"]):
            if r["product_id"] and not r["error"]:
                proj = None
                if r["project"]:
                    p = c.execute("SELECT id FROM projects WHERE customer_id=? AND name=?",
                                  (imp["customer_id"], r["project"])).fetchone()
                    proj = p["id"] if p else c.execute(
                        "INSERT INTO projects(customer_id,name) VALUES(?,?)", (imp["customer_id"], r["project"])).lastrowid
                c.execute("INSERT INTO supplied(customer_id,project_id,product_id,qty,supplied_date,note,import_id) "
                          "VALUES(?,?,?,?,?,?,?)", (imp["customer_id"], proj, r["product_id"], r["qty"], r["date"],
                                                    r["note"], import_id))
                n += 1
        c.execute("UPDATE purchase_imports SET status='applied' WHERE id=?", (import_id,))
    return n


def undo(import_id: int) -> int:
    imp = db.one("SELECT * FROM purchase_imports WHERE id=?", (import_id,))
    if not imp or imp["status"] != "applied":
        raise ValueError("Lần nhập này không thể hoàn tác")
    with db.conn() as c:
        n = c.execute("DELETE FROM supplied WHERE import_id=?", (import_id,)).rowcount
        c.execute("UPDATE purchase_imports SET status='undone' WHERE id=?", (import_id,))
    return n
