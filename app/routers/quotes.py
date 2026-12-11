"""Báo giá: giá theo loại khách + tỷ giá + VAT + chiết khấu (>17% cần giám đốc duyệt)."""
import sqlite3
from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response

from .. import timeutil
from .. import auth, db
from ..config import CFG
from ..services import audit, fx_rate, pdf_lo, quote_export, quote_number, techspec
from ..web import flash, redirect, render

router = APIRouter()
SALES = auth.require("director", "sales")
THRESHOLD = float(CFG["pricing"]["discount_approval_threshold"])
PRICE_FIELD = {"dealer": "price_dealer", "retail": "price_retail", "project": "price_project"}
FINAL = ("Nháp", "Đã duyệt")


def get_quote(qid: int, user):
    q = db.one("SELECT * FROM quotes WHERE id=?", (qid,))
    if not q:
        raise HTTPException(404, "Không tìm thấy báo giá")
    c = db.one("SELECT * FROM customers WHERE id=?", (q["customer_id"],))
    if user["role"] == "sales" and c["owner_id"] != user["id"]:
        raise HTTPException(403, "Báo giá thuộc khách hàng của người khác")
    return q, c


def new_quote(customer, project_id: int, user_id: int) -> int:
    if CFG["quote"].get("number_format") == "magiclink":  # <STT>-<MM>-<YYYY>-<TênKH>-MagicLink, reset mỗi tháng
        for _ in range(5):  # cột number UNIQUE: nếu hai người tạo cùng lúc thì tính lại số
            try:
                return db.run("INSERT INTO quotes(number,customer_id,project_id,created_by,fx) VALUES(?,?,?,?,?)",
                              (quote_number.next_number(customer["name"]), customer["id"], project_id, user_id,
                               fx_rate.get_fx()[0]))
            except sqlite3.IntegrityError:
                continue
        raise HTTPException(500, "Không cấp được mã báo giá, hãy thử lại")
    day = timeutil.today().strftime("%Y%m%d")
    n = db.one("SELECT count(*) c FROM quotes WHERE number LIKE ?", (f"{CFG['quote']['prefix']}-{day}-%",))["c"] + 1
    while db.one("SELECT 1 FROM quotes WHERE number=?", (f"{CFG['quote']['prefix']}-{day}-{n:03d}",)):
        n += 1
    return db.run("INSERT INTO quotes(number,customer_id,project_id,created_by,fx) VALUES(?,?,?,?,?)",
                  (f"{CFG['quote']['prefix']}-{day}-{n:03d}", customer["id"], project_id, user_id,
                   fx_rate.get_fx()[0]))


def add_products(qid: int, pids: list[int], customer):
    field = PRICE_FIELD[CFG["pricing"]["customer_type_price"].get(customer["type"], "retail")]
    for pid in pids:
        p = db.one("SELECT * FROM products WHERE id=?", (pid,))
        if not p:
            continue
        price, note = p[field], ""
        if price is None:  # thiếu giá theo loại khách -> dùng giá bán lẻ và ghi chú
            price, note = p["price_retail"], f"Thiếu {field}, dùng giá bán lẻ"
        fixed = None
        if price is None and p["price_web_vnd"]:  # chỉ có giá niêm yết VNĐ: giữ nguyên VNĐ, không đổi sang USD
            price, fixed, note = None, p["price_web_vnd"], "Giá niêm yết web (VNĐ)"
        elif price is None:
            price, note = 0.0, "Chưa có giá"
        ex = db.one("SELECT id FROM quote_items WHERE quote_id=? AND product_id=?", (qid, pid))
        if ex:
            db.run("UPDATE quote_items SET qty=qty+1 WHERE id=?", (ex["id"],))
        else:
            db.run("INSERT INTO quote_items(quote_id,product_id,sku,name,qty,unit_usd,unit_vnd_fixed,vat_pct,price_note) "
                   "VALUES(?,?,?,?,1,?,?,?,?)",
                   (qid, pid, p["sku"], p["name"], price, fixed, p["vat"] if p["vat"] is not None
                    else CFG["pricing"]["vat_default"], note))


@router.get("/quotes")
def quotes_page(request: Request, status: str = "", user=Depends(SALES)):
    sql = ("SELECT q.*, c.name customer, p.name project FROM quotes q JOIN customers c ON c.id=q.customer_id "
           "LEFT JOIN projects p ON p.id=q.project_id WHERE 1=1")
    args = []
    if user["role"] == "sales":
        sql += " AND c.owner_id=?"
        args.append(user["id"])
    if status:
        sql += " AND q.status=?"
        args.append(status)
    rows = db.q(sql + " ORDER BY q.id DESC", args)
    totals = {r["id"]: quote_export.compute(r["id"])["total"] for r in rows}
    return render(request, "quotes.html", user, rows=rows, totals=totals, status=status)


@router.get("/quotes/new")
def quote_new_page(request: Request, customer_id: int = 0, user=Depends(SALES)):
    sql, args = "SELECT * FROM customers WHERE coalesce(is_active,1)=1", []
    if user["role"] == "sales":
        sql += " AND owner_id=?"
        args.append(user["id"])
    customers = db.q(sql + " ORDER BY name", args)
    projects = db.q("SELECT * FROM projects WHERE customer_id IN (%s)" % (",".join(str(c["id"]) for c in customers) or "0"))
    return render(request, "quote_new.html", user, customers=customers, projects=projects, customer_id=customer_id)


@router.post("/quotes/new")
def quote_create(request: Request, customer_id: int = Form(...), project_id: int = Form(0), user=Depends(SALES)):
    c = db.one("SELECT * FROM customers WHERE id=?", (customer_id,))
    if not c or (user["role"] == "sales" and c["owner_id"] != user["id"]):
        raise HTTPException(403, "Khách hàng không hợp lệ")
    pr = db.one("SELECT * FROM projects WHERE id=? AND customer_id=?", (project_id, customer_id))
    if not pr:
        flash(request, "Báo giá bắt buộc gắn khách hàng và dự án (hãy tạo dự án trước nếu chưa có)", "err")
        return redirect("/quotes/new")
    qid = new_quote(c, pr["id"], user["id"])
    audit.log(request, user, "quote_create", db.one("SELECT number FROM quotes WHERE id=?", (qid,))["number"], c["name"])
    return redirect(f"/quotes/{qid}")


@router.get("/quotes/{qid}")
def quote_page(qid: int, request: Request, q: str = "", user=Depends(SALES)):
    qt, c = get_quote(qid, user)
    results = []
    if q.strip():
        ids = db.search_ids(q) or []
        if ids:
            results = db.q(f"SELECT * FROM products WHERE id IN ({','.join('?' * len(ids))}) "
                           "AND prod_status!='Ngừng sản xuất' LIMIT 40", ids)
    return render(request, "quote.html", user, qt=qt, c=c, calc=quote_export.compute(qid), q=q, results=results,
                  spec_job=techspec.latest_job(qid),
                  project=db.one("SELECT * FROM projects WHERE id=?", (qt["project_id"],)),
                  threshold=THRESHOLD, price_label=CFG["pricing"]["customer_type_price"].get(c["type"], "retail"),
                  can_approve=user["role"] in ("admin", "director"))


@router.get("/quotes/{qid}/search")
def quote_search(qid: int, q: str = "", user=Depends(SALES)):
    """Gợi ý sản phẩm khi gõ (JSON), giá theo loại khách của báo giá."""
    qt, c = get_quote(qid, user)
    ids = db.search_ids(q) if len(q.strip()) >= 2 else None
    if not ids:
        return {"items": []}
    field = "price_" + CFG["pricing"]["customer_type_price"].get(c["type"], "retail")
    rows = db.q(f"SELECT * FROM products WHERE id IN ({','.join('?' * len(ids))}) AND prod_status!='Ngừng sản xuất'",
                ids)
    key = db.unaccent(q).strip()

    def rank(p):
        sku = db.unaccent(p["sku"] or "")
        return (0 if sku == key else 1 if sku.startswith(key) else 2, sku or "~", p["name"] or "")

    have = {r["product_id"] for r in db.q("SELECT product_id FROM quote_items WHERE quote_id=?", (qid,))}
    return {"items": [{"id": p["id"], "sku": p["sku"] or "", "name": p["name"] or "", "in_quote": p["id"] in have,
                       "price_usd": p[field], "price_vnd": p["price_web_vnd"]}
                      for p in sorted(rows, key=rank)[:20]]}


@router.post("/quotes/{qid}/add")
async def quote_add(qid: int, request: Request, user=Depends(SALES)):
    qt, c = get_quote(qid, user)
    form = await request.form()
    pids = [int(x) for x in form.getlist("pids")]
    add_products(qid, pids, c)
    flash(request, f"Đã thêm {len(pids)} sản phẩm" if pids else "Chưa chọn sản phẩm", "ok" if pids else "err")
    return redirect(f"/quotes/{qid}")


def _apply_status(qid, discount, user):
    if discount > THRESHOLD:
        if user["role"] in ("admin", "director"):
            db.run("UPDATE quotes SET status='Đã duyệt', approved_by=? WHERE id=?", (user["id"], qid))
        else:
            db.run("UPDATE quotes SET status='Chờ giám đốc duyệt', approved_by=NULL WHERE id=?", (qid,))
    else:
        db.run("UPDATE quotes SET status='Nháp', approved_by=NULL WHERE id=?", (qid,))


@router.post("/quotes/{qid}/save")
async def quote_save(qid: int, request: Request, user=Depends(SALES)):
    get_quote(qid, user)
    form = await request.form()
    try:
        fx = float(form.get("fx") or 0)
        disc = float(form.get("discount_pct") or 0)
        assert fx > 0 and 0 <= disc <= 100
    except (ValueError, AssertionError):
        flash(request, "Tỷ giá phải > 0 và chiết khấu trong khoảng 0–100%", "err")
        return redirect(f"/quotes/{qid}")
    for it in db.q("SELECT id FROM quote_items WHERE quote_id=?", (qid,)):
        k = it["id"]
        if form.get(f"del_{k}"):
            db.run("DELETE FROM quote_items WHERE id=?", (k,))
            continue
        try:
            qty = max(1, int(form.get(f"qty_{k}") or 1))
            vat = float(form.get(f"vat_{k}") or 0)
        except ValueError:
            continue
        db.run("UPDATE quote_items SET qty=?, vat_pct=? WHERE id=?", (qty, vat, k))
        raw = form.get(f"vnd_{k}")
        if raw is not None:  # chỉ dòng giá VNĐ cố định mới có ô sửa đơn giá VNĐ
            try:
                v = float(str(raw).replace(".", "").replace(",", "").strip())
            except ValueError:
                continue
            if v >= 0:
                db.run("UPDATE quote_items SET unit_vnd_fixed=? WHERE id=? AND unit_vnd_fixed IS NOT NULL", (v, k))
    db.run("UPDATE quotes SET fx=?, discount_pct=? WHERE id=?", (fx, disc, qid))
    _apply_status(qid, disc, user)
    if disc > THRESHOLD and user["role"] == "sales":
        flash(request, f"Chiết khấu {disc:g}% vượt {THRESHOLD:g}%: báo giá chuyển sang 'Chờ giám đốc duyệt'")
    else:
        flash(request, "Đã lưu báo giá")
    return redirect(f"/quotes/{qid}")


@router.post("/quotes/{qid}/refresh-prices")
def quote_refresh(qid: int, request: Request, user=Depends(SALES)):
    qt, c = get_quote(qid, user)
    ids = [r["product_id"] for r in db.q("SELECT product_id FROM quote_items WHERE quote_id=?", (qid,))]
    qty = {r["product_id"]: (r["qty"], r["vat_pct"]) for r in db.q("SELECT * FROM quote_items WHERE quote_id=?", (qid,))}
    db.run("DELETE FROM quote_items WHERE quote_id=?", (qid,))
    add_products(qid, ids, c)
    for pid, (n, v) in qty.items():
        db.run("UPDATE quote_items SET qty=?, vat_pct=? WHERE quote_id=? AND product_id=?", (n, v, qid, pid))
    flash(request, "Đã cập nhật lại đơn giá theo kho hiện tại")
    return redirect(f"/quotes/{qid}")


@router.post("/quotes/{qid}/decide")
def quote_decide(qid: int, request: Request, decision: str = Form(...), user=Depends(auth.require("director"))):
    if decision == "approve":
        db.run("UPDATE quotes SET status='Đã duyệt', approved_by=? WHERE id=?", (user["id"], qid))
        flash(request, "Đã duyệt báo giá")
    else:
        db.run("UPDATE quotes SET status='Nháp', approved_by=NULL, discount_pct=? WHERE id=?", (THRESHOLD, qid))
        flash(request, f"Đã từ chối: chiết khấu được đặt lại về {THRESHOLD:g}%")
    return redirect(f"/quotes/{qid}")


@router.get("/quotes/{qid}/export/{fmt}")
def quote_export_file(qid: int, fmt: str, request: Request, user=Depends(SALES)):
    qt, c = get_quote(qid, user)
    if qt["status"] not in FINAL:
        raise HTTPException(403, "Báo giá đang chờ giám đốc duyệt, chưa thể xuất")
    if not db.one("SELECT 1 FROM quote_items WHERE quote_id=?", (qid,)):
        raise HTTPException(400, "Báo giá chưa có sản phẩm")
    if fmt == "xlsx":
        data, mime = quote_export.export_xlsx(qid), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif fmt == "docx":
        data, mime = quote_export.export_docx(qid), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif fmt == "pdf":
        data, mime = pdf_lo.try_export(qid) or quote_export.export_pdf(qid), "application/pdf"
    else:
        raise HTTPException(404)
    audit.log(request, user, "quote_export", qt["number"], fmt)
    return Response(data, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="{qt["number"]}.{fmt}"'})
