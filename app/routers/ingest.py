"""Nạp tài liệu, theo dõi xử lý, duyệt thay đổi."""
import hashlib
import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from .. import auth, db
from ..config import FILES_DIR
from ..services import audit, catalog, gmail, snapshot, worker
from ..web import flash, redirect, render

router = APIRouter()
STAFF = auth.require("director")
DOC_TYPES = {"auto": "Tự phân loại theo trang", "price": "Báo giá / bảng giá",
             "datasheet": "Datasheet / thông số", "marketing": "Kế hoạch marketing"}
ALLOWED = (".pdf", ".xlsx", ".xlsm", ".docx", ".txt")


def save_upload(f: UploadFile, doc_type: str, user_id: int) -> int | None:
    name = Path(f.filename or "").name
    if not name or not name.lower().endswith(ALLOWED):
        return None
    did = db.run("INSERT INTO documents(filename,path,doc_type,uploaded_by) VALUES(?,?,?,?)",
                 (name, "", doc_type, user_id))
    dest = FILES_DIR / f"{did}_{re.sub(r'[^A-Za-z0-9._-]', '_', name)}"
    h = hashlib.sha256()
    with open(dest, "wb") as out:
        while chunk := f.file.read(1 << 20):
            out.write(chunk)
            h.update(chunk)
    db.run("UPDATE documents SET path=?, file_hash=? WHERE id=?", (str(dest), h.hexdigest(), did))
    worker.enqueue("doc", did)
    return did


@router.get("/ingest")
def ingest_page(request: Request, user=Depends(STAFF)):
    docs = db.q("SELECT d.*, (SELECT count(*) FROM staged s WHERE s.document_id=d.id AND s.status='pending') pending "
                "FROM documents d ORDER BY d.id DESC LIMIT 100")
    gmail_running = db.get_setting("gmail_running", "0") == "1"
    active = gmail_running or any(d["status"] in ("queued", "processing") for d in docs)
    return render(request, "ingest.html", user, docs=docs, active=active, doc_types=DOC_TYPES,
                  gmail=gmail.settings(), gmail_ok=gmail.configured(), gmail_running=gmail_running,
                  gmail_last=gmail.last_result())


@router.post("/ingest/upload")
def ingest_upload(request: Request, files: list[UploadFile] = File(...), doc_type: str = Form("auto"),
                  user=Depends(STAFF)):
    if doc_type not in DOC_TYPES:
        doc_type = "auto"
    n = sum(1 for f in files if save_upload(f, doc_type, user["id"]))
    flash(request, f"Đã nhận {n} tệp, đang xử lý nền" if n else "Không có tệp hợp lệ (PDF, Excel, Word, TXT)",
          "ok" if n else "err")
    return redirect("/ingest")


@router.post("/ingest/{doc_id}/retry")
def retry(doc_id: int, user=Depends(STAFF)):
    db.run("UPDATE documents SET status='queued', message='Xếp hàng lại' WHERE id=?", (doc_id,))
    worker.enqueue("doc", doc_id)
    return redirect("/ingest")


@router.post("/ingest/gmail")
def ingest_gmail(request: Request, user=Depends(STAFF)):
    if not gmail.configured():
        flash(request, "Chưa bật hoặc chưa nhập đủ Gmail, App Password, người gửi (mục Cài đặt)", "err")
    elif db.get_setting("gmail_running", "0") == "1":
        flash(request, "Đang kiểm tra email, vui lòng chờ", "err")
    else:
        db.set_setting("gmail_running", "1")
        worker.enqueue("gmail", None)
        flash(request, "Đang cập nhật từ email ở nền; tệp mới sẽ xuất hiện trong danh sách bên dưới")
    return redirect("/ingest")


# ---------- Duyệt thay đổi ----------

def _rows(doc_id):
    out = []
    for s in db.q("SELECT * FROM staged WHERE document_id=? ORDER BY "
                  "CASE change_type WHEN 'changed' THEN 0 WHEN 'new' THEN 1 ELSE 2 END, page, id", (doc_id,)):
        d = dict(s)
        d["flags"] = json.loads(s["flags"] or "[]")
        d["diff"] = json.loads(s["diff"] or "{}")
        out.append(d)
    return out


def _missing(doc_id):
    rows = db.q("SELECT sku, line FROM staged WHERE document_id=?", (doc_id,))
    lines = {r["line"] for r in rows if r["line"]}
    skus = {(r["sku"] or "").upper() for r in rows}
    doc = db.one("SELECT doc_type FROM documents WHERE id=?", (doc_id,))
    if not lines or doc["doc_type"] == "datasheet":
        return []
    ph = ",".join("?" * len(lines))
    return [p for p in db.q(f"SELECT * FROM products WHERE line IN ({ph}) AND prod_status!='Ngừng sản xuất'",
                            list(lines)) if (p["sku"] or "").upper() not in skus]


@router.get("/review/{doc_id}")
def review(doc_id: int, request: Request, user=Depends(STAFF)):
    doc = db.one("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not doc:
        flash(request, "Không tìm thấy tài liệu", "err")
        return redirect("/ingest")
    return render(request, "review.html", user, doc=doc, rows=_rows(doc_id), missing=_missing(doc_id))


@router.post("/review/{doc_id}/apply")
async def review_apply(doc_id: int, request: Request, user=Depends(STAFF)):
    form = await request.form()
    action = form.get("action")
    sel = [int(x) for x in form.getlist("ids")]
    pending = [r["id"] for r in db.q("SELECT id FROM staged WHERE document_id=? AND status='pending'", (doc_id,))]
    if action == "approve_all":
        sel = pending
    sel = [i for i in sel if i in pending]
    if not sel:
        flash(request, "Chưa chọn dòng nào", "err")
    elif action == "reject":
        catalog.reject_staged(sel)
        flash(request, f"Đã từ chối {len(sel)} dòng")
    else:
        snapshot.take("catalog", f"Trước khi duyệt tài liệu #{doc_id} ({len(sel)} dòng)", user["id"])
        touched, c = catalog.apply_staged(sel)
        audit.log(request, user, "catalog_apply", f"doc #{doc_id}", f"{len(sel)} dòng: {c}")
        worker.enqueue("embed", touched)
        parts = [f"{c['new']} sản phẩm mới" if c["new"] else "", f"{c['price']} đổi giá" if c["price"] else "",
                 f"{c['info']} cập nhật thông tin" if c["info"] else "",
                 f"{c['same']} không thay đổi" if c["same"] else ""]
        flash(request, f"Đã duyệt {len(sel)} dòng vào kho: " + ", ".join(p for p in parts if p) +
              ". Xem danh sách chi tiết bên dưới hoặc ở mục Cập nhật.")
    catalog.refresh_document_status(doc_id)
    return redirect(f"/review/{doc_id}")


@router.post("/review/{doc_id}/discontinue")
async def review_discontinue(doc_id: int, request: Request, user=Depends(STAFF)):
    form = await request.form()
    ids = [int(x) for x in form.getlist("pids")]
    for pid in ids:
        db.run("UPDATE products SET prod_status='Ngừng sản xuất' WHERE id=?", (pid,))
    flash(request, f"Đã đánh dấu {len(ids)} sản phẩm ngừng sản xuất")
    return redirect(f"/review/{doc_id}")


@router.get("/review/row/{sid}")
def row_edit(sid: int, request: Request, user=Depends(STAFF)):
    s = db.one("SELECT * FROM staged WHERE id=?", (sid,))
    return render(request, "review_row.html", user, s=s)


@router.post("/review/row/{sid}")
def row_save(sid: int, request: Request, sku: str = Form(""), name: str = Form(""), name_vi: str = Form(""),
             line: str = Form(""), price_dealer: str = Form(""), price_retail: str = Form(""),
             price_project: str = Form(""), summary_vi: str = Form(""), user=Depends(STAFF)):
    from ..services.readers import to_float
    s = db.one("SELECT * FROM staged WHERE id=?", (sid,))
    db.run("UPDATE staged SET sku=?,name=?,name_vi=?,line=?,price_dealer=?,price_retail=?,price_project=?,"
           "summary_vi=?, flags='[]' WHERE id=?",
           (sku.strip() or None, name.strip() or None, name_vi.strip() or None, line.strip() or None,
            to_float(price_dealer), to_float(price_retail), to_float(price_project),
            summary_vi.strip() or None, sid))
    from ..services import extractor
    extractor.finalize(s["document_id"])
    flash(request, "Đã sửa dòng (cờ cảnh báo được xóa vì đã kiểm tra tay)")
    return redirect(f"/review/{s['document_id']}")
