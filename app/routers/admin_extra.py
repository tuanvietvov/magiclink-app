"""Quản trị bổ sung: Audit Log, Snapshot/Rollback, Sao lưu, Skill, Thông báo, SMTP, đa vai trò."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse

from .. import auth, db
from ..config import BACKUP_DIR
from ..services import audit, backup, inbox, mailer, skills, snapshot
from ..web import flash, redirect, render

router = APIRouter()
ADMIN = auth.require()
OVERSIGHT = auth.require("director")  # Giám đốc: xem Audit, duyệt/rollback snapshot


# ---------- Audit ----------
@router.get("/audit")
def audit_page(request: Request, action: str = "", username: str = "", user=Depends(OVERSIGHT)):
    sql, args = "SELECT * FROM audit_log WHERE 1=1", []
    if action:
        sql += " AND action=?"
        args.append(action)
    if username.strip():
        sql += " AND username LIKE ?"
        args.append(f"%{username.strip()}%")
    rows = db.q(sql + " ORDER BY id DESC LIMIT 300", args)
    return render(request, "audit.html", user, rows=rows, actions=audit.ACTIONS, action=action, username=username)


# ---------- Snapshot / Rollback ----------
@router.get("/snapshots")
def snapshots_page(request: Request, user=Depends(OVERSIGHT)):
    return render(request, "snapshots.html", user, snaps=snapshot.listing(), kinds=snapshot.KINDS)


@router.post("/snapshots/take")
def snapshot_take(request: Request, kind: str = Form(...), user=Depends(OVERSIGHT)):
    if kind not in snapshot.SCOPES:
        raise HTTPException(400, "Nhóm dữ liệu không hợp lệ")
    snapshot.take(kind, "Chụp thủ công", user["id"])
    flash(request, "Đã chụp snapshot")
    return redirect("/snapshots")


@router.post("/snapshots/{sid}/rollback")
def snapshot_rollback(sid: int, request: Request, user=Depends(OVERSIGHT)):
    try:
        msg = snapshot.rollback(sid, user["id"])
        audit.log(request, user, "snapshot_rollback", f"#{sid}", msg)
        flash(request, msg + ". Một snapshot 'trước khi khôi phục' đã được tạo để hoàn tác nếu cần.")
    except ValueError as e:
        flash(request, str(e), "err")
    return redirect("/snapshots")


# ---------- Sao lưu ----------
@router.get("/backup")
def backup_page(request: Request, user=Depends(ADMIN)):
    files = [(p.name, round(p.stat().st_size / 1024 / 1024, 2)) for p in backup.listing()]
    jobs = db.q("SELECT * FROM job_runs ORDER BY name")
    return render(request, "backup.html", user, files=files, jobs=jobs, key_file=str(backup.BACKUP_KEY_FILE),
                  inbox_recent=inbox.recent(15))


@router.post("/backup/run")
def backup_run(request: Request, user=Depends(ADMIN)):
    try:
        p = backup.run_backup()
        audit.log(request, user, "backup", p.name)
        flash(request, f"Đã sao lưu mã hóa: {p.name}")
    except Exception as e:  # noqa: BLE001
        flash(request, f"Sao lưu lỗi: {e}", "err")
    return redirect("/backup")


@router.get("/backup/download/{name}")
def backup_download(name: str, request: Request, user=Depends(ADMIN)):
    p = BACKUP_DIR / name
    if not name.endswith(".mlbak") or "/" in name or "\\" in name or not p.is_file():
        raise HTTPException(404)
    audit.log(request, user, "backup", f"tải {name}")
    return FileResponse(p, filename=name)


@router.post("/backup/scan-inbox")
def scan_inbox(request: Request, user=Depends(ADMIN)):
    res = inbox.scan()
    flash(request, "; ".join(res) if res else "Thư mục giám sát không có file mới")
    return redirect("/backup")


# ---------- Skill ----------
@router.get("/skills")
def skills_page(request: Request, name: str = "inventory_skill", user=Depends(OVERSIGHT)):
    if name not in skills.DEFAULTS:
        raise HTTPException(404)
    return render(request, "skills.html", user, names=list(skills.DEFAULTS), skill=name, text=skills.read_text(name),
                  versions=skills.versions(name), can_edit=user["role"] == "admin")


@router.post("/skills/{name}")
def skills_save(name: str, request: Request, text: str = Form(...), user=Depends(ADMIN)):
    if name not in skills.DEFAULTS:
        raise HTTPException(404)
    err = skills.save_text(name, text.replace("\r\n", "\n"))
    if err:
        flash(request, err, "err")
    else:
        audit.log(request, user, "skill_edit", name)
        flash(request, f"Đã lưu {name}.yaml (bản cũ được giữ trong danh sách phiên bản)")
    return redirect(f"/skills?name={name}")


@router.post("/skills/{name}/restore")
def skills_restore(name: str, request: Request, version: str = Form(...), user=Depends(ADMIN)):
    err = skills.restore(name, version) if name in skills.DEFAULTS else "Skill không tồn tại"
    flash(request, err or f"Đã khôi phục {name} về phiên bản {version}", "err" if err else "ok")
    if not err:
        audit.log(request, user, "skill_edit", name, f"restore {version}")
    return redirect(f"/skills?name={name}")


# ---------- Thông báo ----------
@router.get("/notifications")
def notifications_page(request: Request, user=Depends(auth.current_user)):
    rows = db.q("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100", (user["id"],))
    return render(request, "notifications.html", user, rows=rows)


@router.post("/notifications/read")
def notifications_read(user=Depends(auth.current_user)):
    db.run("UPDATE notifications SET is_read=1 WHERE user_id=?", (user["id"],))
    return redirect("/notifications")


# ---------- SMTP, người nhận báo cáo, thư mục xuất tồn kho ----------
@router.post("/admin/mail")
def mail_save(request: Request, host: str = Form(""), port: str = Form("587"), tls: str = Form("starttls"),
              smtp_user: str = Form(""), smtp_pass: str = Form(""), sender: str = Form(""),
              stock_recipients: str = Form(""), export_dir: str = Form(""), user=Depends(ADMIN)):
    if tls not in ("starttls", "ssl", "none") or not port.strip().isdigit():
        flash(request, "Cổng phải là số, kiểu mã hóa không hợp lệ", "err")
        return redirect("/settings")
    for k, v in (("smtp_host", host), ("smtp_port", port), ("smtp_tls", tls), ("smtp_user", smtp_user),
                 ("smtp_sender", sender), ("stock_recipients", ", ".join(mailer.split(stock_recipients))),
                 ("inventory_export_dir", export_dir.strip())):
        db.set_setting(k, v.strip())
    if smtp_pass.strip():
        db.set_setting("smtp_pass", smtp_pass.strip())
    audit.log(request, user, "settings", "mail/tồn kho")
    flash(request, "Đã lưu cấu hình email và thư mục xuất tồn kho")
    return redirect("/settings")


@router.post("/admin/mail/test-weekly")
def mail_test_weekly(request: Request, user=Depends(ADMIN)):
    from ..services import inventory
    ok, msg = inventory.send_weekly_report()
    flash(request, msg, "ok" if ok else "err")
    return redirect("/settings")


# ---------- Đa vai trò ----------
@router.post("/admin/users/{uid}/roles")
async def user_roles(uid: int, request: Request, user=Depends(ADMIN)):
    t = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not t:
        raise HTTPException(404)
    form = await request.form()
    extra = {r for r in form.getlist("roles") if r in auth.ROLES and r != t["role"]}
    with db.conn() as c:
        c.execute("DELETE FROM user_roles WHERE user_id=?", (uid,))
        c.executemany("INSERT INTO user_roles(user_id,role) VALUES(?,?)", [(uid, r) for r in sorted(extra)])
    audit.log(request, user, "user_roles", t["username"], ",".join(sorted(extra)) or "(không có vai trò phụ)")
    flash(request, f"Đã cập nhật vai trò phụ của '{t['username']}'")
    return redirect("/settings")
