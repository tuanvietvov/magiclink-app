"""Nhật ký hệ thống (Audit Log): ai, từ IP nào, làm gì, lúc nào. Chỉ ghi thêm, không bao giờ sửa/xóa."""
from .. import db


def _ip(request) -> str:
    try:
        return request.client.host if request and request.client else ""
    except AttributeError:
        return ""


def log(request, user, action: str, target: str = "", detail: str = ""):
    """Ghi một dòng audit. Lỗi ghi nhật ký không được làm hỏng thao tác chính."""
    try:
        db.run("INSERT INTO audit_log(user_id,username,ip,action,target,detail) VALUES(?,?,?,?,?,?)",
               (user["id"] if user else None, user["username"] if user else "", _ip(request),
                action[:60], str(target)[:200], str(detail)[:500]))
    except Exception:  # noqa: BLE001
        pass


ACTIONS = {
    "login": "Đăng nhập", "login_fail": "Đăng nhập sai", "login_locked": "IP bị khóa", "logout": "Đăng xuất",
    "view_price": "Xem giá sản phẩm", "quote_create": "Tạo báo giá", "quote_export": "Xuất báo giá",
    "quote_edit": "Sửa báo giá", "catalog_apply": "Duyệt vào kho", "user_create": "Tạo tài khoản",
    "user_reset": "Reset mật khẩu", "user_active": "Bật/tắt tài khoản", "user_roles": "Đổi vai trò",
    "snapshot_rollback": "Khôi phục snapshot", "inventory_apply": "Cập nhật tồn kho",
    "inventory_undo": "Hoàn tác tồn kho", "warranty": "Bảo hành", "techspec": "Tech Specs",
    "backup": "Sao lưu", "skill_edit": "Sửa Skill", "settings": "Cài đặt",
}
