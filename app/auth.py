"""Đăng nhập, băm mật khẩu, phân quyền 4 vai trò."""
import hashlib
import os
import re
import secrets
from datetime import date

from fastapi import Depends, HTTPException, Request

from . import timeutil
from . import db

ROLES = {"admin": "Admin", "director": "Giám đốc", "sales": "Sales", "tech": "Kỹ thuật", "marketing": "Marketing"}

try:  # Argon2id (khuyến nghị của phương án); không có thư viện thì vẫn dùng PBKDF2 như trước
    from argon2 import PasswordHasher
    from argon2.exceptions import InvalidHashError, VerificationError
    _ARGON = PasswordHasher()
except ImportError:  # pragma: no cover
    _ARGON = None

LOCK_AFTER, LOCK_MINUTES = 5, 30


class NeedLogin(Exception):
    pass


def hash_pw(password: str, salt: str | None = None):
    salt = salt or os.urandom(16).hex()
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()
    return salt, h


def _new_credentials(password: str):
    """(salt, hash) để lưu: Argon2id nếu có thư viện, nếu không PBKDF2."""
    if _ARGON:
        return "", _ARGON.hash(password)
    return hash_pw(password)


def _verify(u, password: str) -> bool:
    if (u["pw_hash"] or "").startswith("$argon2"):
        if not _ARGON:
            return False
        try:
            return _ARGON.verify(u["pw_hash"], password)
        except (VerificationError, InvalidHashError):
            return False
    return hash_pw(password, u["salt"])[1] == u["pw_hash"]


def create_user(username, password, role, full_name="", must_change=0):
    salt, h = _new_credentials(password)
    return db.run("INSERT INTO users(username,full_name,role,salt,pw_hash,must_change) VALUES(?,?,?,?,?,?)",
                  (username, full_name, role, salt, h, must_change))


def authenticate(username: str, password: str):
    u = db.one("SELECT * FROM users WHERE username=?", (username.strip(),))
    if not u or not _verify(u, password):
        return None
    if _ARGON and not (u["pw_hash"] or "").startswith("$argon2"):  # nâng cấp hash cũ khi đăng nhập đúng
        salt, h = _new_credentials(password)
        db.run("UPDATE users SET salt=?, pw_hash=? WHERE id=?", (salt, h, u["id"]))
    return u


def set_password(uid: int, password: str):
    salt, h = _new_credentials(password)
    db.run("UPDATE users SET salt=?, pw_hash=?, must_change=0 WHERE id=?", (salt, h, uid))


# ---------- Khóa IP khi đăng nhập sai liên tiếp ----------

def is_locked(ip: str) -> bool:
    """Khóa LOCK_MINUTES phút nếu có >= LOCK_AFTER lần sai liên tiếp (từ lần đăng nhập đúng gần nhất)."""
    last_ok = db.one("SELECT max(id) m FROM login_attempts WHERE ip=? AND ok=1", (ip,))["m"] or 0
    rows = db.q("SELECT id, at FROM login_attempts WHERE ip=? AND ok=0 AND id>? ORDER BY id DESC LIMIT ?",
                (ip, last_ok, LOCK_AFTER))
    if len(rows) < LOCK_AFTER:
        return False
    return bool(db.one("SELECT 1 WHERE datetime(?) > datetime('now', ?)", (rows[0]["at"], f"-{LOCK_MINUTES} minutes")))


def record_attempt(ip: str, username: str, ok: bool):
    db.run("INSERT INTO login_attempts(ip,username,ok) VALUES(?,?,?)", (ip, (username or "")[:80], 1 if ok else 0))


# ---------- Đa vai trò (Union) ----------

def effective_roles(user) -> set:
    """Vai trò chính (users.role) hợp với các vai trò phụ trong user_roles."""
    if not user:
        return set()
    extra = {r["role"] for r in db.q("SELECT role FROM user_roles WHERE user_id=?", (user["id"],))}
    return {user["role"]} | extra


def validate_new_password(new: str, confirm: str) -> str | None:
    """Trả thông báo lỗi (tiếng Việt) hoặc None nếu hợp lệ."""
    if len(new) < 6:
        return "Mật khẩu mới tối thiểu 6 ký tự"
    if new != confirm:
        return "Hai lần nhập mật khẩu mới không khớp"
    return None


_PHONE_RE = re.compile(r"^\+?[0-9][0-9 .\-]{6,18}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_profile(full_name, position, birth_date, phone, email) -> tuple[dict, str | None]:
    """Chuẩn hóa và kiểm tra hồ sơ cá nhân. Trả (dữ liệu đã làm sạch, lỗi hoặc None)."""
    d = {"full_name": (full_name or "").strip(), "position": (position or "").strip(),
         "birth_date": (birth_date or "").strip(), "phone": (phone or "").strip(), "email": (email or "").strip()}
    if not d["full_name"]:
        return d, "Họ tên không được để trống"
    if len(d["full_name"]) > 100 or len(d["position"]) > 100 or len(d["email"]) > 120:
        return d, "Họ tên, chức vụ tối đa 100 ký tự; email tối đa 120 ký tự"
    if d["birth_date"]:
        try:
            b = date.fromisoformat(d["birth_date"])
        except ValueError:
            return d, "Ngày sinh không hợp lệ"
        if b > timeutil.today() or b.year < 1900:
            return d, "Ngày sinh không hợp lệ"
    if d["phone"] and not (_PHONE_RE.match(d["phone"]) and 8 <= len(re.sub(r"\D", "", d["phone"])) <= 15):
        return d, "Số điện thoại không hợp lệ (8-15 chữ số)"
    if d["email"] and not _EMAIL_RE.match(d["email"]):
        return d, "Email không hợp lệ"
    return d, None


def update_profile(uid: int, d: dict):
    db.run("UPDATE users SET full_name=?, position=?, birth_date=?, phone=?, email=? WHERE id=?",
           (d["full_name"], d["position"] or None, d["birth_date"] or None, d["phone"] or None,
            d["email"] or None, uid))


_TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # bỏ ký tự dễ nhầm (0/O, 1/l/I)


def reset_password(uid: int) -> str:
    """Admin đặt lại mật khẩu cho người khác: sinh mật khẩu tạm, buộc đổi ở lần đăng nhập sau."""
    temp = "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(10))
    salt, h = _new_credentials(temp)
    db.run("UPDATE users SET salt=?, pw_hash=?, must_change=1 WHERE id=?", (salt, h, uid))
    return temp


def set_active(target_id: int, active: bool, acting_id: int) -> str | None:
    """Vô hiệu hóa / kích hoạt lại tài khoản. Trả thông báo lỗi nếu bị chốt chặn."""
    t = db.one("SELECT * FROM users WHERE id=?", (target_id,))
    if not t:
        return "Không tìm thấy tài khoản"
    if not active:
        if target_id == acting_id:
            return "Không thể vô hiệu hóa chính tài khoản đang đăng nhập"
        if t["role"] == "admin" and t["is_active"]:
            others = db.one("SELECT count(*) c FROM users WHERE role='admin' AND is_active=1 AND id!=?",
                            (target_id,))["c"]
            if others < 1:
                return "Phải còn ít nhất một tài khoản admin đang hoạt động"
    db.run("UPDATE users SET is_active=? WHERE id=?", (1 if active else 0, target_id))
    return None


def seed_users():
    if db.one("SELECT 1 FROM users"):
        return
    create_user("admin", "admin123", "admin", "Quản trị viên", must_change=1)
    create_user("giamdoc", "demo123", "director", "Giám đốc (mẫu)")
    create_user("sales1", "demo123", "sales", "Sales 1 (mẫu)")
    create_user("sales2", "demo123", "sales", "Sales 2 (mẫu)")
    create_user("marketing", "demo123", "marketing", "Marketing (mẫu)")


def current_user(request: Request):
    uid = request.session.get("uid")
    u = db.one("SELECT * FROM users WHERE id=?", (uid,)) if uid else None
    if not u or not u["is_active"]:  # tài khoản bị vô hiệu hóa mất phiên ngay ở yêu cầu kế tiếp
        raise NeedLogin()
    return u


def require(*roles):
    """Admin luôn có toàn quyền; vai trò khác phải thuộc `roles` (xét hợp mọi vai trò được gán)."""
    def dep(user=Depends(current_user)):
        eff = effective_roles(user)
        if "admin" not in eff and not (eff & set(roles)):
            raise HTTPException(403, "Bạn không có quyền truy cập chức năng này")
        return user
    return dep


def can_see_dealer_price(user) -> bool:
    """Chỉ Admin/Giám đốc/Kinh doanh xem giá; Marketing và Kỹ thuật bị ẩn giá."""
    return bool(effective_roles(user) & {"admin", "director", "sales"})
