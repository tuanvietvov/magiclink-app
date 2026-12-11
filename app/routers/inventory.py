"""Tồn kho: nhập tồn đầu/bán hàng ngày (xem trước -> xác nhận), tra cứu, xuất Excel."""
import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response

from .. import auth, db
from ..services import audit, inventory, mailer
from ..web import flash, redirect, render

router = APIRouter()
VIEW = auth.require("director", "sales", "tech")
EDIT = auth.require("director", "sales")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_BYTES = 10 * 1024 * 1024


@router.get("/inventory")
def inventory_page(request: Request, q: str = "", user=Depends(VIEW)):
    eff = auth.effective_roles(user)
    imports = db.q("SELECT * FROM inventory_imports ORDER BY id DESC LIMIT 15")
    return render(request, "inventory.html", user, rows=inventory.listing(q), q=q, imports=imports,
                  kinds=inventory.KINDS, can_edit=bool(eff & {"admin", "director", "sales"}),
                  export_dir=str(inventory.export_dir()), recipients=mailer.settings()["stock_to"])


@router.get("/inventory/template/{kind}")
def inventory_template(kind: str, user=Depends(EDIT)):
    if kind not in inventory.KINDS:
        raise HTTPException(404)
    return Response(inventory.template_xlsx(kind), media_type=XLSX,
                    headers={"Content-Disposition": f'attachment; filename="mau_{kind}.xlsx"'})


@router.get("/inventory/export")
def inventory_export(request: Request, user=Depends(VIEW)):
    return Response(inventory.export_xlsx(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="ton_kho.xlsx"'})


@router.post("/inventory/upload")
async def inventory_upload(request: Request, kind: str = Form(...), file: UploadFile = File(...), user=Depends(EDIT)):
    data = await file.read()
    if kind not in inventory.KINDS or not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        flash(request, "Chọn loại file và tệp .xlsx hợp lệ", "err")
        return redirect("/inventory")
    if len(data) > MAX_BYTES:
        flash(request, "File quá lớn (tối đa 10 MB)", "err")
        return redirect("/inventory")
    try:
        iid = inventory.stage(kind, file.filename, data, user["id"])
    except ValueError as e:
        flash(request, str(e), "err")
        return redirect("/inventory")
    return redirect(f"/inventory/import/{iid}")


def _imp(iid):
    imp = db.one("SELECT * FROM inventory_imports WHERE id=?", (iid,))
    if not imp:
        raise HTTPException(404, "Không tìm thấy lần nhập")
    return imp


@router.get("/inventory/import/{iid}")
def import_page(iid: int, request: Request, user=Depends(VIEW)):
    imp = _imp(iid)
    return render(request, "inventory_import.html", user, imp=imp, rows=json.loads(imp["rows_json"]),
                  kinds=inventory.KINDS, can_edit=bool(auth.effective_roles(user) & {"admin", "director", "sales"}))


@router.post("/inventory/import/{iid}/confirm")
def import_confirm(iid: int, request: Request, user=Depends(EDIT)):
    try:
        n, neg = inventory.apply(iid, user["id"])
    except ValueError as e:
        flash(request, str(e), "err")
        return redirect(f"/inventory/import/{iid}")
    audit.log(request, user, "inventory_apply", f"#{iid}", f"{n} dòng, {neg} dòng làm tồn âm")
    flash(request, f"Đã cập nhật tồn kho {n} dòng; file tồn kho đã xuất lại" +
          (f". Chú ý: {neg} dòng làm tồn âm" if neg else ""), "ok" if not neg else "err")
    return redirect(f"/inventory/import/{iid}")


@router.post("/inventory/import/{iid}/undo")
def import_undo(iid: int, request: Request, user=Depends(EDIT)):
    try:
        n = inventory.undo(iid, user["id"])
        audit.log(request, user, "inventory_undo", f"#{iid}", f"{n} dòng")
        flash(request, f"Đã hoàn tác {n} biến động tồn kho")
    except ValueError as e:
        flash(request, str(e), "err")
    return redirect(f"/inventory/import/{iid}")
