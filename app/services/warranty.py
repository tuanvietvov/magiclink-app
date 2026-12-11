"""Bảo hành chủ động: Kỹ thuật thêm thiết bị, theo dõi trạng thái từ ngày tiếp nhận, nhắc lịch kiểm tra/bàn giao."""
import io
import re
from datetime import date, datetime

from .. import timeutil
from .. import db
from . import mailer, notify, skills
from .purchase_import import _date, _match


def statuses() -> list[str]:
    return skills.load("warranty_skill")["statuses"]


def is_done(status: str) -> bool:
    return status == statuses()[-1]


def _event(c, case_id, status, note, user_id):
    c.execute("INSERT INTO warranty_events(case_id,status,note,by_user) VALUES(?,?,?,?)",
              (case_id, status, note, user_id))


def create(d: dict, user_id) -> int:
    """d: sku, device_name, serial, customer_id, project_id, issue, start_date, tech_id, next_check_date."""
    sku = (d.get("sku") or "").strip()
    pid = _match(sku, d.get("device_name") or "") if (sku or d.get("device_name")) else None
    name = (d.get("device_name") or "").strip()
    if pid and not name:
        name = db.one("SELECT name FROM products WHERE id=?", (pid,))["name"] or ""
    if pid and not sku:
        sku = db.one("SELECT sku FROM products WHERE id=?", (pid,))["sku"] or ""
    if not sku and not name:
        raise ValueError("Cần Order Code hoặc tên thiết bị")
    with db.conn() as c:
        cid = c.execute(
            "INSERT INTO warranty_cases(sku,product_id,device_name,serial,customer_id,project_id,issue,start_date,"
            "tech_id,next_check_date,created_by,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (sku, pid, name, (d.get("serial") or "").strip(), d.get("customer_id") or None, d.get("project_id") or None,
             (d.get("issue") or "").strip(), d.get("start_date") or timeutil.today().isoformat(),
             d.get("tech_id") or user_id, d.get("next_check_date") or None, user_id, d.get("source", "web"))).lastrowid
        _event(c, cid, statuses()[0], "Tiếp nhận", user_id)
    return cid


def set_status(case_id: int, status: str, note: str, user_id):
    if status not in statuses():
        raise ValueError("Trạng thái không hợp lệ")
    with db.conn() as c:
        c.execute("UPDATE warranty_cases SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, case_id))
        _event(c, case_id, status, note, user_id)


def set_schedule(case_id: int, next_check: str | None, note: str = ""):
    if next_check:
        date.fromisoformat(next_check)  # ném ValueError nếu sai định dạng
    db.run("UPDATE warranty_cases SET next_check_date=?, last_reminded=NULL, note=COALESCE(NULLIF(?,''),note), "
           "updated_at=CURRENT_TIMESTAMP WHERE id=?", (next_check or None, note, case_id))


HEAD = ["SKU / Order Code", "Tên thiết bị", "Số Serial", "Khách hàng", "Mô tả lỗi", "Ngày tiếp nhận"]


def template_xlsx() -> bytes:
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bao hanh"
    ws.append(HEAD)
    ws.append(["ATEM-MINI-PRO", "ATEM Mini Pro", "SN123456", "Công ty ABC", "Không lên nguồn", timeutil.today()])
    for c in ws[1]:
        c.font = Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def import_xlsx(data: bytes, user_id, source: str = "upload") -> tuple[int, list[str]]:
    """Nhập danh sách thiết bị cần bảo hành từ Excel. Trả (số ca đã thêm, danh sách lỗi theo dòng)."""
    import openpyxl
    cols = skills.load("warranty_skill")["columns"]
    pats = [(f, r"\b(" + "|".join(re.escape(db.unaccent(w)) for w in ws) + r")\b") for f, ws in cols.items()]
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Không đọc được file Excel: {e}") from e
    n, errs = 0, []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        hdr_i, mp = None, {}
        for i, r in enumerate(rows[:15]):
            m = {}
            for j, cell in enumerate(r):
                h = db.unaccent(cell).strip()
                for f, p in pats:
                    if h and f not in m and re.search(p, h):
                        m[f] = j
                        break
            if ("sku" in m or "name" in m) and "serial" in m:
                hdr_i, mp = i, m
                break
        if hdr_i is None:
            continue
        for k, r in enumerate(rows[hdr_i + 1:], start=hdr_i + 2):
            if not any(c not in (None, "") for c in r):
                continue
            g = lambda f: str((r[mp[f]] if f in mp and mp[f] < len(r) else "") or "").strip()  # noqa: E731
            raw_date = r[mp["date"]] if "date" in mp and mp["date"] < len(r) else None
            d = _date(raw_date) if raw_date not in (None, "") else None
            if raw_date not in (None, "") and not d:
                errs.append(f"Dòng {k}: ngày không hợp lệ")
                continue
            cust = None
            if g("customer"):
                row = db.one("SELECT id FROM customers WHERE lower(trim(name))=lower(?)", (g("customer"),))
                cust = row["id"] if row else None
            try:
                create({"sku": g("sku"), "device_name": g("name"), "serial": g("serial"), "customer_id": cust,
                        "issue": g("issue"), "start_date": d, "source": source}, user_id)
                n += 1
            except ValueError as e:
                errs.append(f"Dòng {k}: {e}")
    wb.close()
    if not n and not errs:
        raise ValueError("Không nhận ra tiêu đề cột. Cần SKU/Tên thiết bị và Số Serial (xem file mẫu).")
    return n, errs


# ---------- Nhắc lịch ----------

def due_cases(today: date | None = None):
    today = today or timeutil.today()
    every = int(skills.load("warranty_skill").get("remind_every_days") or 7)
    out = []
    for c in db.q("SELECT * FROM warranty_cases WHERE status!=?", (statuses()[-1],)):
        if c["last_reminded"] == today.isoformat():
            continue
        if c["next_check_date"]:
            if c["next_check_date"] <= today.isoformat():
                out.append((c, "đến hạn kiểm tra/cập nhật"))
        else:
            ref = (c["updated_at"] or c["start_date"] or "")[:10]
            try:
                if (today - date.fromisoformat(ref)).days >= every:
                    out.append((c, f"chưa cập nhật {every} ngày"))
            except ValueError:
                pass
    return out


def send_reminders(today: date | None = None) -> int:
    """Thông báo trên giao diện + email cho Kỹ thuật phụ trách và Kinh doanh phụ trách khách hàng."""
    today = today or timeutil.today()
    n = 0
    for c, why in due_cases(today):
        cust = db.one("SELECT name, owner_id FROM customers WHERE id=?", (c["customer_id"],)) if c["customer_id"] else None
        targets = {c["tech_id"]} if c["tech_id"] else set()
        if cust and cust["owner_id"]:
            targets.add(cust["owner_id"])
        title = f"Bảo hành #{c['id']} {c['device_name'] or c['sku']}: {why}"
        body = f"S/N {c['serial'] or '–'} · Trạng thái: {c['status']}" + (f" · Khách: {cust['name']}" if cust else "")
        emails = []
        for uid in filter(None, targets):
            notify.notify(uid, title, body, f"/warranty/{c['id']}")
            u = db.one("SELECT email FROM users WHERE id=? AND is_active=1", (uid,))
            if u and u["email"]:
                emails.append(u["email"])
        if emails:
            mailer.send(emails, title, body + f"\n\nMở hệ thống: /warranty/{c['id']}")
        db.run("UPDATE warranty_cases SET last_reminded=? WHERE id=?", (today.isoformat(), c["id"]))
        n += 1
    return n


def listing(user, status: str = "", q: str = ""):
    sql = ("SELECT w.*, c.name customer, u.full_name tech, c.owner_id FROM warranty_cases w "
           "LEFT JOIN customers c ON c.id=w.customer_id LEFT JOIN users u ON u.id=w.tech_id WHERE 1=1")
    args = []
    from .. import auth
    eff = auth.effective_roles(user)
    if "sales" in eff and not (eff & {"admin", "director", "tech"}):  # Kinh doanh chỉ xem khách của mình
        sql += " AND c.owner_id=?"
        args.append(user["id"])
    if status:
        sql += " AND w.status=?"
        args.append(status)
    rows = db.q(sql + " ORDER BY (w.status=?), w.id DESC", args + [statuses()[-1]])
    if q.strip():
        k = db.unaccent(q)
        rows = [r for r in rows if k in db.unaccent(f"{r['sku']} {r['device_name']} {r['serial']} {r['customer'] or ''}")]
    return rows


def today_iso() -> str:
    return timeutil.now().date().isoformat()
