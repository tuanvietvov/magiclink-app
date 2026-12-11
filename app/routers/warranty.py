"""Bảo hành chủ động: Kỹ thuật thêm thiết bị, cập nhật trạng thái/lịch hẹn; Kinh doanh xem tiến độ."""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from .. import auth, db
from ..services import audit, warranty
from ..web import flash, redirect, render

router = APIRouter()
VIEW = auth.require("director", "sales", "tech")
WORK = auth.require("director", "tech")  # thêm & xử lý (Admin luôn được)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _case(cid: int, user):
    rows = [r for r in warranty.listing(user) if r["id"] == cid]
    if not rows:
        raise HTTPException(404, "Không tìm thấy ca bảo hành hoặc bạn không có quyền xem")
    return rows[0]


@router.get("/warranty")
def warranty_page(request: Request, status: str = "", q: str = "", user=Depends(VIEW)):
    eff = auth.effective_roles(user)
    return render(request, "warranty.html", user, rows=warranty.listing(user, status, q), status=status, q=q,
                  statuses=warranty.statuses(), can_work=bool(eff & {"admin", "director", "tech"}),
                  customers=db.q("SELECT id, name FROM customers WHERE coalesce(is_active,1)=1 ORDER BY name"),
                  techs=db.q("SELECT id, full_name, username FROM users WHERE is_active=1 ORDER BY full_name"),
                  due=len(warranty.due_cases()))


@router.post("/warranty/new")
def warranty_new(request: Request, sku: str = Form(""), device_name: str = Form(""), serial: str = Form(""),
                 customer_id: int = Form(0), issue: str = Form(""), start_date: str = Form(""),
                 next_check_date: str = Form(""), tech_id: int = Form(0), user=Depends(WORK)):
    try:
        for d in (start_date, next_check_date):
            if d:
                from datetime import date
                date.fromisoformat(d)
        cid = warranty.create({"sku": sku, "device_name": device_name, "serial": serial, "customer_id": customer_id,
                               "issue": issue, "start_date": start_date or None,
                               "next_check_date": next_check_date or None, "tech_id": tech_id or user["id"]}, user["id"])
    except ValueError as e:
        flash(request, str(e) if "Order" in str(e) else "Ngày không hợp lệ (định dạng YYYY-MM-DD)", "err")
        return redirect("/warranty")
    audit.log(request, user, "warranty", f"#{cid}", f"thêm {sku or device_name} S/N {serial}")
    flash(request, f"Đã thêm ca bảo hành #{cid}")
    return redirect(f"/warranty/{cid}")


@router.get("/warranty/template")
def warranty_template(user=Depends(WORK)):
    return Response(warranty.template_xlsx(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="mau_bao_hanh.xlsx"'})


@router.post("/warranty/upload")
async def warranty_upload(request: Request, file: UploadFile = File(...), user=Depends(WORK)):
    data = await file.read()
    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")) or len(data) > 10 * 1024 * 1024:
        flash(request, "Chọn tệp .xlsx hợp lệ (tối đa 10 MB)", "err")
        return redirect("/warranty")
    try:
        n, errs = warranty.import_xlsx(data, user["id"])
    except ValueError as e:
        flash(request, str(e), "err")
        return redirect("/warranty")
    audit.log(request, user, "warranty", "upload", f"{n} ca, {len(errs)} lỗi")
    flash(request, f"Đã thêm {n} ca bảo hành" + (f". Lỗi: {'; '.join(errs[:5])}" if errs else ""), "ok" if not errs else "err")
    return redirect("/warranty")


@router.get("/warranty/{cid}")
def warranty_detail(cid: int, request: Request, user=Depends(VIEW)):
    c = _case(cid, user)
    eff = auth.effective_roles(user)
    return render(request, "warranty_case.html", user, c=c, statuses=warranty.statuses(),
                  events=db.q("SELECT e.*, u.full_name FROM warranty_events e LEFT JOIN users u ON u.id=e.by_user "
                              "WHERE case_id=? ORDER BY e.id DESC", (cid,)),
                  can_work=bool(eff & {"admin", "director", "tech"}))


@router.post("/warranty/{cid}/status")
def warranty_status(cid: int, request: Request, status: str = Form(...), note: str = Form(""), user=Depends(WORK)):
    _case(cid, user)
    try:
        warranty.set_status(cid, status, note.strip(), user["id"])
    except ValueError as e:
        flash(request, str(e), "err")
    else:
        audit.log(request, user, "warranty", f"#{cid}", f"trạng thái → {status}")
        flash(request, "Đã cập nhật trạng thái")
    return redirect(f"/warranty/{cid}")


@router.post("/warranty/{cid}/schedule")
def warranty_schedule(cid: int, request: Request, next_check_date: str = Form(""), note: str = Form(""),
                      user=Depends(WORK)):
    _case(cid, user)
    try:
        warranty.set_schedule(cid, next_check_date.strip() or None, note.strip())
        audit.log(request, user, "warranty", f"#{cid}", f"lịch hẹn {next_check_date or 'bỏ'}")
        flash(request, "Đã lưu lịch hẹn" if next_check_date.strip() else "Đã bỏ lịch hẹn")
    except ValueError:
        flash(request, "Ngày không hợp lệ (định dạng YYYY-MM-DD)", "err")
    return redirect(f"/warranty/{cid}")
