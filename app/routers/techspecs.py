"""Tech Specs: đóng gói theo báo giá/dự án và kho PDF cục bộ (mọi vai trò được xem & tải)."""
import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .. import auth, db
from ..services import audit, techspec
from ..web import flash, redirect, render
from .quotes import SALES, get_quote

router = APIRouter()
MANAGE = auth.require("director", "sales", "tech")


@router.post("/quotes/{qid}/techspecs")
def build(qid: int, request: Request, user=Depends(SALES)):
    get_quote(qid, user)
    if not db.one("SELECT 1 FROM quote_items WHERE quote_id=?", (qid,)):
        flash(request, "Báo giá chưa có sản phẩm", "err")
    else:
        j = techspec.latest_job(qid)
        if j and j["status"] in ("queued", "processing"):
            flash(request, "Đang tổng hợp Tech Specs, vui lòng chờ", "err")
        else:
            techspec.enqueue_job(qid, user["id"])
            audit.log(request, user, "techspec", f"quote #{qid}", "tổng hợp bộ Tech Specs")
            flash(request, "Đang tải & đóng gói Tech Specs ở nền. Tải lại trang để xem tiến độ.")
    return redirect(f"/quotes/{qid}")


@router.get("/quotes/{qid}/techspecs/download")
def download(qid: int, request: Request, user=Depends(SALES)):
    get_quote(qid, user)
    j = techspec.latest_job(qid)
    if not j or j["status"] != "done" or not j["zip_path"]:
        raise HTTPException(404, "Chưa có bộ Tech Specs đã đóng gói")
    audit.log(request, user, "techspec", f"quote #{qid}", "tải zip")
    return FileResponse(j["zip_path"], media_type="application/zip", filename=Path(j["zip_path"]).name)


@router.get("/techspecs")
def library(request: Request, q: str = "", user=Depends(auth.current_user)):
    files = sorted(techspec.SPEC_DIR.glob("*.pdf"))
    key = db.unaccent(q)
    cached = [{"sku": f.stem, "kb": round(f.stat().st_size / 1024)} for f in files if key in db.unaccent(f.stem)]
    return render(request, "techspecs.html", user, cached=cached, q=q,
                  can_manage=bool(auth.effective_roles(user) & {"admin", "director", "sales", "tech"}))


@router.get("/techspecs/file/{sku}")
def file(sku: str, user=Depends(auth.current_user)):
    p = techspec.cache_path(sku)
    if techspec.safe_name(sku) != sku or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p, media_type="application/pdf", filename=f"{sku}_techspecs.pdf")


@router.post("/techspecs/upload")
async def upload(request: Request, sku: str = Form(...), file: UploadFile = File(...), user=Depends(MANAGE)):
    sku = sku.strip()
    data = await file.read()
    if not sku or len(data) > 40 * 1024 * 1024:
        flash(request, "Cần mã sản phẩm; PDF tối đa 40 MB", "err")
        return redirect("/techspecs")
    p = db.one("SELECT 1 FROM products WHERE lower(trim(sku))=lower(?)", (sku,))
    if not p:
        flash(request, "Order Code không có trong kho sản phẩm", "err")
        return redirect("/techspecs")
    try:
        techspec.store(sku, data)
    except techspec.TechSpecError as e:
        flash(request, str(e), "err")
        return redirect("/techspecs")
    audit.log(request, user, "techspec", sku, "tải PDF thủ công")
    flash(request, f"Đã lưu Tech Specs cho {sku}")
    return redirect("/techspecs")


@router.post("/techspecs/url")
def set_url(request: Request, sku: str = Form(...), url: str = Form(""), user=Depends(MANAGE)):
    url = url.strip()
    if url and not techspec.host_allowed(url):
        flash(request, "Chỉ chấp nhận đường dẫn thuộc blackmagicdesign.com", "err")
        return redirect("/techspecs")
    if not db.one("SELECT 1 FROM products WHERE lower(trim(sku))=lower(?)", (sku.strip(),)):
        flash(request, "Order Code không có trong kho sản phẩm", "err")
        return redirect("/techspecs")
    db.run("UPDATE products SET spec_url=? WHERE lower(trim(sku))=lower(?)", (url or None, sku.strip()))
    flash(request, "Đã lưu đường dẫn Tech Specs")
    return redirect("/techspecs")


def missing_of(job) -> list:
    try:
        return json.loads(job["missing"] or "[]") if job else []
    except ValueError:
        return []
