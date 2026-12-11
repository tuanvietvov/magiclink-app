"""Marketing: kế hoạch chiến dịch -> bài Facebook -> kiểm thử -> duyệt một cấp -> xuất TXT."""
import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse

from .. import auth, db
from ..services import facebook, worker
from ..web import flash, redirect, render
from .ingest import save_upload

router = APIRouter()
MK = auth.require("director", "marketing")


@router.get("/marketing")
def marketing_page(request: Request, user=Depends(MK)):
    camps = db.q("SELECT c.*, (SELECT count(*) FROM posts p WHERE p.campaign_id=c.id) n_posts FROM campaigns c "
                 "ORDER BY id DESC")
    pending_docs = db.q("SELECT * FROM documents WHERE doc_type='marketing' AND status IN ('queued','processing','error') "
                        "ORDER BY id DESC LIMIT 10")
    posts = db.q("SELECT p.*, c.title FROM posts p LEFT JOIN campaigns c ON c.id=p.campaign_id "
                 "ORDER BY p.id DESC LIMIT 50")
    return render(request, "marketing.html", user, camps=camps, posts=posts, pending_docs=pending_docs,
                  products=db.q("SELECT id, sku, name FROM products ORDER BY sku, name"), kinds=facebook.KINDS,
                  active=any(d["status"] in ("queued", "processing") for d in pending_docs)
                  or any(p["status"] == "Đang sinh" for p in posts))


@router.post("/marketing/products/generate")
async def generate_for_products(request: Request, user=Depends(MK)):
    """Tạo bài Facebook trực tiếp cho các sản phẩm được chọn (không cần kế hoạch chiến dịch)."""
    form = await request.form()
    pids = [int(x) for x in form.getlist("pids") if str(x).isdigit()]
    if not pids:
        flash(request, "Hãy chọn ít nhất một sản phẩm", "err")
        return redirect("/marketing")
    kind = form.get("kind") if form.get("kind") in dict(facebook.KINDS) else "intro"
    deadline = str(form.get("deadline") or "")
    opts = {"kind": kind, "note": str(form.get("note") or "").strip(), "link": str(form.get("link") or "").strip(),
            "discount_text": str(form.get("discount_text") or "").strip(), "deadline": deadline}
    post_id = facebook.create_post(None, pids, user["id"], opts)
    worker.enqueue("post", post_id)
    flash(request, "Đang sinh bài, trang sẽ tự cập nhật")
    return redirect(f"/marketing/post/{post_id}")


@router.post("/marketing/upload")
def marketing_upload(request: Request, files: list[UploadFile] = File(...), user=Depends(MK)):
    n = sum(1 for f in files if save_upload(f, "marketing", user["id"]))
    flash(request, "Đã nhận kế hoạch, đang xử lý" if n else "Không có tệp hợp lệ", "ok" if n else "err")
    return redirect("/marketing")


@router.get("/marketing/campaign/{cid}")
def campaign_page(cid: int, request: Request, user=Depends(MK)):
    c = db.one("SELECT * FROM campaigns WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "Không tìm thấy chiến dịch")
    found = {p["id"] for p in facebook.mentioned_products(c["content"])}
    return render(request, "campaign.html", user, c=c, products=db.q("SELECT id,sku,name FROM products ORDER BY sku"),
                  found=found, kinds=facebook.KINDS)


@router.post("/marketing/campaign/{cid}/generate")
async def generate(cid: int, request: Request, user=Depends(MK)):
    form = await request.form()
    pids = [int(x) for x in form.getlist("pids")]
    kind = form.get("kind") if form.get("kind") in dict(facebook.KINDS) else "intro"
    post_id = facebook.create_post(cid, pids, user["id"], {"kind": kind, "note": str(form.get("note") or "").strip(),
                                                           "discount_text": str(form.get("discount_text") or "").strip(),
                                                           "deadline": str(form.get("deadline") or ""),
                                                           "link": str(form.get("link") or "").strip()})
    worker.enqueue("post", post_id)
    flash(request, "Đang sinh bài, trang sẽ tự cập nhật")
    return redirect(f"/marketing/post/{post_id}")


@router.get("/marketing/post/{pid}")
def post_page(pid: int, request: Request, user=Depends(MK)):
    p = db.one("SELECT * FROM posts WHERE id=?", (pid,))
    if not p:
        raise HTTPException(404, "Không tìm thấy bài")
    return render(request, "post.html", user, p=p, src=json.loads(p["source"]),
                  camp=db.one("SELECT * FROM campaigns WHERE id=?", (p["campaign_id"],)) if p["campaign_id"] else None,
                  kinds=dict(facebook.KINDS))


@router.post("/marketing/post/{pid}/save")
def post_save(pid: int, request: Request, content: str = Form(...), user=Depends(MK)):
    db.run("UPDATE posts SET content=?, status='Chờ duyệt', approved_by=NULL WHERE id=? AND status!='Đang sinh'",
           (content, pid))
    flash(request, "Đã lưu, bài quay lại trạng thái chờ duyệt")
    return redirect(f"/marketing/post/{pid}")


@router.post("/marketing/post/{pid}/decide")
def post_decide(pid: int, request: Request, decision: str = Form(...), user=Depends(MK)):
    if decision == "approve":
        db.run("UPDATE posts SET status='Đã duyệt', approved_by=? WHERE id=? AND status='Chờ duyệt'",
               (user["id"], pid))
        flash(request, "Đã duyệt bài")
    else:
        db.run("UPDATE posts SET status='Từ chối', approved_by=NULL WHERE id=?", (pid,))
        flash(request, "Đã từ chối bài")
    return redirect(f"/marketing/post/{pid}")


@router.post("/marketing/post/{pid}/regenerate")
def post_regen(pid: int, user=Depends(MK)):
    db.run("UPDATE posts SET status='Đang sinh', content='' WHERE id=?", (pid,))
    worker.enqueue("post", pid)
    return redirect(f"/marketing/post/{pid}")


@router.get("/marketing/post/{pid}/export")
def post_export(pid: int, user=Depends(MK)):
    p = db.one("SELECT * FROM posts WHERE id=?", (pid,))
    if not p or p["status"] != "Đã duyệt":
        raise HTTPException(403, "Chỉ xuất được bài đã duyệt")
    return PlainTextResponse(p["content"], headers={
        "Content-Disposition": f'attachment; filename="facebook_post_{pid}.txt"',
        "Content-Type": "text/plain; charset=utf-8"})
