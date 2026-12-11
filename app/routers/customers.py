"""Khách hàng, dự án, sản phẩm đã cung cấp, gợi ý. Sales chỉ thấy khách của mình."""
import json
from datetime import date, datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from .. import timeutil
from .. import auth, db
from ..config import CFG
from ..services import purchase_import, recommender, snapshot
from ..web import flash, redirect, render
from . import quotes as quotes_router

router = APIRouter()
SALES = auth.require("director", "sales")
TYPES = list(CFG["pricing"]["customer_type_price"].keys())


def get_customer(cid: int, user):
    c = db.one("SELECT * FROM customers WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Không tìm thấy khách hàng")
    if user["role"] == "sales" and c["owner_id"] != user["id"]:
        raise HTTPException(403, "Đây không phải khách hàng của bạn")
    return c


@router.get("/customers")
def customers_page(request: Request, q: str = "", show: str = "active", user=Depends(SALES)):
    sql, args = "SELECT c.*, u.full_name owner FROM customers c LEFT JOIN users u ON u.id=c.owner_id WHERE 1=1", []
    if show == "active":
        sql += " AND coalesce(c.is_active,1)=1"
    elif show == "inactive":
        sql += " AND c.is_active=0"
    if user["role"] == "sales":
        sql += " AND c.owner_id=?"
        args.append(user["id"])
    if q.strip():
        sql += " AND (c.name LIKE ? OR c.contact LIKE ? OR c.tax_code LIKE ?)"
        args += [f"%{q.strip()}%"] * 3
    return render(request, "customers.html", user, rows=db.q(sql + " ORDER BY c.name", args), q=q, show=show)


FIELDS = ["name", "type", "tax_code", "contact", "contact_position", "phone", "email", "address", "industry",
          "website", "source", "notes"]
LABELS = {"name": "Tên", "type": "Loại khách", "tax_code": "Mã số thuế", "contact": "Người liên hệ",
          "contact_position": "Chức vụ liên hệ", "phone": "Điện thoại", "email": "Email", "address": "Địa chỉ",
          "industry": "Lĩnh vực", "website": "Website", "source": "Nguồn khách", "notes": "Ghi chú",
          "owner_id": "Người phụ trách", "is_active": "Trạng thái"}
MANAGERS = ("admin", "director")


def _owners():
    return db.q("SELECT id, full_name, username FROM users WHERE is_active=1 AND role IN ('admin','director','sales') "
                "ORDER BY full_name, username")


def _clean(form: dict) -> dict:
    d = {k: str(form.get(k) or "").strip() for k in FIELDS}
    if d["type"] not in TYPES:
        d["type"] = "Bán lẻ" if "Bán lẻ" in TYPES else TYPES[0]
    return d


def _duplicate(d: dict, exclude_id=None):
    sql, args = "SELECT id, name FROM customers WHERE (lower(trim(name))=lower(?)", [d["name"]]
    if d["tax_code"]:
        sql += " OR trim(tax_code)=?"
        args.append(d["tax_code"])
    sql += ")"
    if exclude_id:
        sql += " AND id!=?"
        args.append(exclude_id)
    return db.one(sql, args)


def _form_page(request, user, c, d=None, warn="", status=200):
    return render(request, "customer_form.html", user, c=c, f=d, types=TYPES, warn=warn, owners=_owners(),
                  can_assign=user["role"] in MANAGERS, status_code=status)


@router.get("/customers/new")
def customer_new(request: Request, user=Depends(SALES)):
    return _form_page(request, user, None)


@router.post("/customers/new")
async def customer_create(request: Request, user=Depends(SALES)):
    form = dict(await request.form())
    d = _clean(form)
    if not d["name"]:
        return _form_page(request, user, None, d, "Hãy nhập tên khách hàng", 400)
    dup = _duplicate(d)
    if dup and not form.get("force"):
        return _form_page(request, user, None, d, f"Đã có khách hàng trùng tên hoặc mã số thuế: “{dup['name']}”. "
                          "Tick “Vẫn lưu” nếu đây là khách khác.", 409)
    cols = FIELDS + ["owner_id", "updated_at", "updated_by"]
    vals = [d[k] for k in FIELDS] + [user["id"], timeutil.now().isoformat(timespec="seconds"), user["id"]]
    cid = db.run(f"INSERT INTO customers({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)
    flash(request, "Đã tạo khách hàng")
    return redirect(f"/customers/{cid}")


@router.get("/customers/{cid}/edit")
def customer_edit(cid: int, request: Request, user=Depends(SALES)):
    return _form_page(request, user, get_customer(cid, user))


def _user_name(c, uid):
    r = c.execute("SELECT full_name, username FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    return (r["full_name"] or r["username"]) if r else ""


@router.post("/customers/{cid}/edit")
async def customer_update(cid: int, request: Request, user=Depends(SALES)):
    old = get_customer(cid, user)
    form = dict(await request.form())
    d = _clean(form)
    if not d["name"]:
        return _form_page(request, user, old, d, "Hãy nhập tên khách hàng", 400)
    dup = _duplicate(d, cid)
    if dup and not form.get("force"):
        return _form_page(request, user, old, d, f"Trùng tên hoặc mã số thuế với khách hàng “{dup['name']}”. "
                          "Tick “Vẫn lưu” nếu đây là khách khác.", 409)
    new = dict(d)
    if user["role"] in MANAGERS and str(form.get("owner_id") or "").isdigit():
        owner = db.one("SELECT id FROM users WHERE id=? AND is_active=1", (int(form["owner_id"]),))
        if owner:
            new["owner_id"] = owner["id"]
    changes = [(k, old[k], v) for k, v in new.items() if (old[k] or "") != (v or "")]
    if changes:
        with db.conn() as c:
            c.execute(f"UPDATE customers SET {','.join(k + '=?' for k, _, _ in changes)},updated_at=?,updated_by=? "
                      "WHERE id=?", [v for _, _, v in changes] + [timeutil.now().isoformat(timespec="seconds"),
                                                                  user["id"], cid])
            for k, o, v in changes:
                if k == "owner_id":
                    o, v = _user_name(c, o), _user_name(c, v)
                c.execute("INSERT INTO customer_changes(customer_id,field,old_value,new_value,changed_by) "
                          "VALUES(?,?,?,?,?)", (cid, k, o, v, user["id"]))
    flash(request, "Đã lưu" if changes else "Không có thay đổi")
    return redirect(f"/customers/{cid}")


@router.post("/customers/{cid}/active")
def customer_active(cid: int, request: Request, active: int = Form(...), user=Depends(SALES)):
    c = get_customer(cid, user)
    active = 1 if active else 0
    if (c["is_active"] if c["is_active"] is not None else 1) != active:
        names = {1: "Đang theo dõi", 0: "Ngưng theo dõi"}
        db.run("UPDATE customers SET is_active=?,updated_at=?,updated_by=? WHERE id=?",
               (active, timeutil.now().isoformat(timespec="seconds"), user["id"], cid))
        db.run("INSERT INTO customer_changes(customer_id,field,old_value,new_value,changed_by) VALUES(?,?,?,?,?)",
               (cid, "is_active", names[1 - active], names[active], user["id"]))
    flash(request, "Đã kích hoạt lại khách hàng" if active else "Đã chuyển khách hàng sang Ngưng theo dõi")
    return redirect(f"/customers/{cid}")


# ---- Nhập lịch sử mua hàng từ Excel ----
@router.get("/customers/{cid}/purchases/template")
def purchase_template(cid: int, user=Depends(SALES)):
    get_customer(cid, user)
    return Response(purchase_import.template_xlsx(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="mau-lich-su-mua-hang.xlsx"'})


@router.post("/customers/{cid}/purchases/upload")
async def purchase_upload(cid: int, request: Request, file: UploadFile = File(...), user=Depends(SALES)):
    get_customer(cid, user)
    data = await file.read()
    if not (file.filename or "").lower().endswith(".xlsx"):
        flash(request, "Chỉ nhận file .xlsx", "err")
        return redirect(f"/customers/{cid}")
    try:
        iid = purchase_import.stage(cid, file.filename, data, user["id"])
    except ValueError as e:
        flash(request, str(e), "err")
        return redirect(f"/customers/{cid}")
    return redirect(f"/customers/{cid}/purchases/{iid}")


def _get_import(cid: int, iid: int):
    imp = db.one("SELECT * FROM purchase_imports WHERE id=? AND customer_id=?", (iid, cid))
    if not imp:
        raise HTTPException(404, "Không tìm thấy lần nhập")
    return imp


@router.get("/customers/{cid}/purchases/{iid}")
def purchase_preview(cid: int, iid: int, request: Request, user=Depends(SALES)):
    c = get_customer(cid, user)
    imp = _get_import(cid, iid)
    return render(request, "purchase_preview.html", user, c=c, imp=imp, rows=json.loads(imp["rows_json"]))


@router.post("/customers/{cid}/purchases/{iid}/confirm")
def purchase_confirm(cid: int, iid: int, request: Request, user=Depends(SALES)):
    get_customer(cid, user)
    _get_import(cid, iid)
    try:
        if db.one("SELECT 1 FROM purchase_imports WHERE id=? AND status='preview'", (iid,)):
            snapshot.take("customers", f"Trước khi nhập lịch sử mua hàng #{iid} (khách #{cid})", user["id"])
        n = purchase_import.apply(iid)
        flash(request, f"Đã nhập {n} dòng lịch sử mua hàng. Gợi ý sản phẩm đã được cập nhật theo dữ liệu mới.")
    except ValueError as e:
        flash(request, str(e), "err")
    return redirect(f"/customers/{cid}")


@router.post("/customers/{cid}/purchases/{iid}/undo")
def purchase_undo(cid: int, iid: int, request: Request, user=Depends(SALES)):
    get_customer(cid, user)
    _get_import(cid, iid)
    try:
        flash(request, f"Đã hoàn tác, xoá {purchase_import.undo(iid)} dòng của lần nhập này")
    except ValueError as e:
        flash(request, str(e), "err")
    return redirect(f"/customers/{cid}")


@router.get("/customers/{cid}")
def customer_page(cid: int, request: Request, user=Depends(SALES)):
    c = get_customer(cid, user)
    sup = db.q("SELECT s.*, p.sku, p.name, p.prod_status, pr.name project FROM supplied s "
               "JOIN products p ON p.id=s.product_id LEFT JOIN projects pr ON pr.id=s.project_id "
               "WHERE s.customer_id=? ORDER BY s.id DESC", (cid,))
    sugg = recommender.suggest(cid)
    converted = db.one("SELECT count(*) n FROM suggestion_log WHERE customer_id=?", (cid,))["n"]
    return render(request, "customer.html", user, c=c, sup=sup, sugg=sugg, kinds=recommender.KINDS,
                  projects=db.q("SELECT * FROM projects WHERE customer_id=? ORDER BY id DESC", (cid,)),
                  quotes=db.q("SELECT * FROM quotes WHERE customer_id=? ORDER BY id DESC", (cid,)),
                  history=db.q("SELECT h.*, u.full_name who, u.username FROM customer_changes h LEFT JOIN users u "
                               "ON u.id=h.changed_by WHERE h.customer_id=? ORDER BY h.id DESC LIMIT 30", (cid,)),
                  imports=db.q("SELECT i.*, u.full_name who FROM purchase_imports i LEFT JOIN users u ON "
                               "u.id=i.created_by WHERE i.customer_id=? AND i.status!='preview' ORDER BY i.id DESC",
                               (cid,)), labels=LABELS,
                  converted=converted, products=db.q("SELECT id, sku, name FROM products ORDER BY sku"),
                  today=timeutil.today().isoformat())


@router.post("/customers/{cid}/project")
def project_create(cid: int, request: Request, name: str = Form(...), description: str = Form(""),
                   user=Depends(SALES)):
    get_customer(cid, user)
    db.run("INSERT INTO projects(customer_id,name,description) VALUES(?,?,?)", (cid, name.strip(), description))
    flash(request, "Đã tạo dự án")
    return redirect(f"/customers/{cid}")


@router.post("/customers/{cid}/supplied")
def supplied_add(cid: int, request: Request, product_id: int = Form(...), qty: int = Form(1),
                 project_id: str = Form(""), supplied_date: str = Form(""), user=Depends(SALES)):
    get_customer(cid, user)
    db.run("INSERT INTO supplied(customer_id,project_id,product_id,qty,supplied_date) VALUES(?,?,?,?,?)",
           (cid, int(project_id) if project_id else None, product_id, qty, supplied_date or None))
    flash(request, "Đã ghi nhận sản phẩm đã cung cấp")
    return redirect(f"/customers/{cid}")


@router.post("/customers/{cid}/supplied/bulk")
async def supplied_bulk(cid: int, request: Request, user=Depends(SALES)):
    """Ghi nhận nhiều sản phẩm đã cung cấp cùng lúc (gắn vào một dự án của khách nếu chọn)."""
    get_customer(cid, user)
    form = await request.form()
    pids = sorted({int(x) for x in form.getlist("product_id") if str(x).isdigit()})
    if not pids:
        flash(request, "Hãy chọn ít nhất một sản phẩm", "err")
        return redirect(f"/customers/{cid}")
    proj = None
    if str(form.get("project_id") or "").isdigit():
        p = db.one("SELECT id FROM projects WHERE id=? AND customer_id=?", (int(form["project_id"]), cid))
        if not p:
            raise HTTPException(400, "Dự án không thuộc khách hàng này")
        proj = p["id"]
    day = str(form.get("supplied_date") or "") or None
    added = skipped = 0
    with db.conn() as c:
        for pid in pids:
            if not c.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
                continue
            if c.execute("SELECT 1 FROM supplied WHERE customer_id=? AND product_id=? AND coalesce(project_id,0)=? "
                         "AND coalesce(supplied_date,'')=coalesce(?,'')", (cid, pid, proj or 0, day)).fetchone():
                skipped += 1
                continue
            qty = str(form.get(f"qty_{pid}") or "1")
            c.execute("INSERT INTO supplied(customer_id,project_id,product_id,qty,supplied_date) VALUES(?,?,?,?,?)",
                      (cid, proj, pid, max(1, int(qty)) if qty.isdigit() else 1, day))
            added += 1
    msg = f"Đã ghi nhận {added} sản phẩm" + (" vào dự án" if proj else "")
    flash(request, msg + (f" ({skipped} sản phẩm đã có, bỏ qua)" if skipped else ""))
    return redirect(f"/customers/{cid}")


@router.post("/customers/{cid}/suggest/{pid}")
def suggestion_to_quote(cid: int, pid: int, request: Request, kind: str = Form(""), user=Depends(SALES)):
    """Đưa gợi ý vào báo giá nháp mới (cần có dự án) và ghi nhận đã chuyển."""
    c = get_customer(cid, user)
    proj = db.one("SELECT * FROM projects WHERE customer_id=? ORDER BY id DESC LIMIT 1", (cid,))
    if not proj:
        flash(request, "Hãy tạo dự án cho khách hàng trước khi lập báo giá", "err")
        return redirect(f"/customers/{cid}")
    qid = quotes_router.new_quote(c, proj["id"], user["id"])
    quotes_router.add_products(qid, [pid], c)
    db.run("INSERT INTO suggestion_log(customer_id,product_id,kind,quote_id) VALUES(?,?,?,?)",
           (cid, pid, kind, qid))
    flash(request, "Đã tạo báo giá nháp từ gợi ý")
    return redirect(f"/quotes/{qid}")
