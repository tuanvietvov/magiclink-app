"""Cài đặt (Admin): tỷ giá, Gmail, người dùng, mô hình AI."""
import sqlite3

from fastapi import APIRouter, Depends, Form, Request

from .. import auth, db
from ..config import CFG
from ..services import audit, catalog, fx_rate, gmail, llm, mailer, worker
from ..web import flash, redirect, render

router = APIRouter()
ADMIN = auth.require()  # chỉ admin


@router.get("/settings")
def settings_page(request: Request, user=Depends(ADMIN)):
    fx, note = fx_rate.get_fx()
    g = gmail.settings()
    from ..services import magiclink_import
    return render(request, "settings.html", user, fx=fx, fx_note=note, g=g, ai=CFG["ai"],
                  sync_status=magiclink_import.status(),
                  ollama_ok=llm.available(), models=llm.models(), embed_models=llm.models(llm.embed_url()),
                  embed_url=llm.embed_url(),
                  users=db.q("SELECT * FROM users ORDER BY id"), mail=mailer.settings(),
                  export_dir=db.get_setting("inventory_export_dir", ""),
                  extra_roles={u["id"]: {r["role"] for r in db.q("SELECT role FROM user_roles WHERE user_id=?", (u["id"],))}
                               for u in db.q("SELECT id FROM users")},
                  n_noemb=db.one("SELECT count(*) c FROM products WHERE embedding IS NULL")["c"],
                  vat=CFG["pricing"]["vat_default"], thr=CFG["pricing"]["discount_approval_threshold"])


@router.post("/settings/fx")
def fx_save(request: Request, action: str = Form(...), rate: str = Form(""), user=Depends(ADMIN)):
    if action == "refresh":
        ok, msg = fx_rate.refresh()
        flash(request, msg, "ok" if ok else "err")
    else:
        try:
            v = float(rate.replace(",", ""))
            assert v > 1000
            fx_rate.set_manual(v)
            flash(request, "Đã lưu tỷ giá nhập tay")
        except (ValueError, AssertionError):
            flash(request, "Tỷ giá không hợp lệ", "err")
    return redirect("/settings")


@router.post("/settings/gmail")
def gmail_save(request: Request, enabled: str = Form(""), gmail_user: str = Form(""), gmail_pass: str = Form(""),
               senders: str = Form(""), user=Depends(ADMIN)):
    db.set_setting("gmail_enabled", "1" if enabled else "0")
    db.set_setting("gmail_user", gmail_user.strip())
    if gmail_pass.strip():
        db.set_setting("gmail_pass", gmail_pass.strip())
    db.set_setting("gmail_senders", senders.strip())
    flash(request, "Đã lưu cấu hình Gmail")
    return redirect("/settings")


@router.post("/settings/users")
def user_create(request: Request, username: str = Form(...), password: str = Form(...), role: str = Form(...),
                full_name: str = Form(""), user=Depends(ADMIN)):
    if role not in auth.ROLES or len(password) < 6:
        flash(request, "Vai trò không hợp lệ hoặc mật khẩu dưới 6 ký tự", "err")
        return redirect("/settings")
    try:
        auth.create_user(username.strip(), password, role, full_name)
        audit.log(request, user, "user_create", username.strip(), role)
        flash(request, "Đã tạo người dùng")
    except sqlite3.IntegrityError:
        flash(request, "Tên đăng nhập đã tồn tại", "err")
    return redirect("/settings")


@router.post("/settings/users/{uid}/reset")
def user_reset(uid: int, request: Request, user=Depends(ADMIN)):
    t = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not t:
        flash(request, "Không tìm thấy tài khoản", "err")
    elif uid == user["id"]:
        flash(request, "Hãy đổi mật khẩu của chính bạn ở trang Hồ sơ cá nhân", "err")
    else:
        temp = auth.reset_password(uid)
        audit.log(request, user, "user_reset", t["username"])
        flash(request, f"Mật khẩu tạm của '{t['username']}': {temp}  (chỉ hiển thị một lần; người dùng "
                       "sẽ phải đổi mật khẩu khi đăng nhập)")
    return redirect("/settings")


@router.post("/settings/users/{uid}/active")
def user_active(uid: int, request: Request, active: int = Form(...), user=Depends(ADMIN)):
    err = auth.set_active(uid, bool(active), user["id"])
    if err:
        flash(request, err, "err")
    else:
        audit.log(request, user, "user_active", f"#{uid}", "bật" if active else "tắt")
        flash(request, "Đã kích hoạt lại tài khoản" if active else
              "Đã vô hiệu hóa tài khoản (dữ liệu, báo giá và khách hàng được giữ nguyên)")
    return redirect("/settings")


@router.post("/settings/magiclink-sync")
def magiclink_sync(request: Request, user=Depends(ADMIN)):
    from ..services import magiclink_import
    db.set_setting("magiclink_sync", "Đã xếp hàng, sắp bắt đầu…")
    worker.enqueue("magiclink", None)
    flash(request, "Đang đồng bộ từ magiclink.vn ở nền (vài phút). Tải lại trang để xem tiến độ.")
    return redirect("/settings")


@router.post("/settings/embeddings")
def embeddings(request: Request, user=Depends(ADMIN)):
    ids = [r["id"] for r in db.q("SELECT id FROM products WHERE embedding IS NULL")]
    worker.enqueue("embed", ids or None)
    flash(request, f"Đã xếp hàng tính embedding cho {len(ids)} sản phẩm")
    return redirect("/settings")
