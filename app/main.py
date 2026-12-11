"""Magic Link Demo - ứng dụng FastAPI duy nhất."""
import re
import threading
from datetime import date
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import timeutil
from . import auth, db
from .config import CFG, IMAGES_DIR, secret_key
from .routers import (admin_extra, catalog, customers, ingest, inventory, marketing, quote_match, quotes, settings,
                      techspecs, updates, warranty)
from .services import audit, fx_rate, scheduler, skills, worker
from .web import BASE, flash, redirect, render


@asynccontextmanager
async def lifespan(app):
    db.init_db()
    auth.seed_users()
    skills.ensure_files()
    worker.start()
    scheduler.start()
    threading.Thread(target=fx_rate.refresh, daemon=True).start()
    yield


app = FastAPI(title="Magic Link Demo", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=secret_key(), max_age=60 * 60 * 12, same_site="lax",
                   https_only=bool(CFG["server"].get("https_only", False)))  # true khi chạy sau HTTPS (Caddy/Cloudflare)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")
for r in (catalog, customers, ingest, marketing, quotes, settings, updates,
          quote_match, techspecs, inventory, warranty, admin_extra):
    app.include_router(r.router)


@app.exception_handler(auth.NeedLogin)
async def need_login(request: Request, exc):
    return redirect("/login")


@app.exception_handler(StarletteHTTPException)  # gồm cả 404 của bộ định tuyến
async def http_error(request: Request, exc: StarletteHTTPException):
    try:
        user = auth.current_user(request)
    except auth.NeedLogin:
        user = None
    return render(request, "error.html", user, status_code=exc.status_code, code=exc.status_code, msg=exc.detail)


@app.get("/media/{name}")
def media(name: str, user=Depends(auth.current_user)):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise HTTPException(404)
    p = IMAGES_DIR / name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/")
def dashboard(request: Request, user=Depends(auth.current_user)):
    fx, note = fx_rate.get_fx()
    c = lambda sql, a=(): db.one(sql, a)["c"]  # noqa: E731
    if user["must_change"]:
        flash(request, "Bạn đang dùng mật khẩu mặc định, hãy đổi mật khẩu ngay.", "err")
    scope, args = ("", ())
    if user["role"] == "sales":
        scope, args = " WHERE owner_id=?", (user["id"],)
    return render(
        request, "dashboard.html", user, fx=fx, fx_note=note,
        n_products=c("SELECT count(*) c FROM products"),
        n_review=c("SELECT count(*) c FROM documents WHERE status='review'"),
        n_customers=c("SELECT count(*) c FROM customers" + scope, args),
        n_quotes=c("SELECT count(*) c FROM quotes"),
        n_pending=c("SELECT count(*) c FROM quotes WHERE status='Chờ giám đốc duyệt'"))


@app.get("/login")
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    ip = request.client.host if request.client else ""
    if auth.is_locked(ip):  # sai quá 5 lần liên tiếp: khóa IP 30 phút, kể cả nhập đúng
        audit.log(request, None, "login_locked", username)
        flash(request, f"Đăng nhập sai quá {auth.LOCK_AFTER} lần: địa chỉ này bị khóa {auth.LOCK_MINUTES} phút", "err")
        return redirect("/login")
    u = auth.authenticate(username, password)
    if not u:
        auth.record_attempt(ip, username, False)
        audit.log(request, None, "login_fail", username)
        flash(request, "Sai tên đăng nhập hoặc mật khẩu", "err")
        return redirect("/login")
    if not u["is_active"]:
        flash(request, "Tài khoản đã bị vô hiệu hóa, vui lòng liên hệ quản trị viên", "err")
        return redirect("/login")
    auth.record_attempt(ip, username, True)
    request.session["uid"] = u["id"]
    audit.log(request, u, "login")
    return redirect("/password" if u["must_change"] else "/")


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@app.get("/password")
def password_page(request: Request, user=Depends(auth.current_user)):
    return render(request, "password.html", user)


@app.post("/password")
def password_save(request: Request, old: str = Form(...), new: str = Form(...), confirm: str = Form(""),
                  back: str = Form(""), user=Depends(auth.current_user)):
    here = "/profile" if back == "profile" else "/password"
    if not auth.authenticate(user["username"], old):
        flash(request, "Mật khẩu hiện tại không đúng", "err")
        return redirect(here)
    err = auth.validate_new_password(new, confirm)
    if err:
        flash(request, err, "err")
        return redirect(here)
    auth.set_password(user["id"], new)
    flash(request, "Đã đổi mật khẩu")
    return redirect("/profile" if back == "profile" else "/")


@app.get("/profile")
def profile_page(request: Request, user=Depends(auth.current_user)):
    return render(request, "profile.html", user, form=dict(user), today=timeutil.today().isoformat())


@app.post("/profile")
def profile_save(request: Request, full_name: str = Form(""), position: str = Form(""), birth_date: str = Form(""),
                 phone: str = Form(""), email: str = Form(""), user=Depends(auth.current_user)):
    data, err = auth.validate_profile(full_name, position, birth_date, phone, email)
    if err:
        flash(request, err, "err")
        return render(request, "profile.html", user, status_code=400, form=data, today=timeutil.today().isoformat())
    auth.update_profile(user["id"], data)
    flash(request, "Đã lưu hồ sơ cá nhân")
    return redirect("/profile")


def run():
    import uvicorn
    uvicorn.run("app.main:app", host=CFG["server"]["host"], port=CFG["server"]["port"])


if __name__ == "__main__":
    run()
