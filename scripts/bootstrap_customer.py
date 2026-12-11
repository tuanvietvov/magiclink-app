"""Chuẩn bị tài khoản cho máy khách (chạy MỘT lần sau khi cài, do script cài đặt gọi):
- tạo CSDL và tài khoản mẫu như lần chạy đầu của app,
- đặt mật khẩu ngẫu nhiên cho admin (buộc đổi ở lần đăng nhập đầu), in ra đúng một lần,
- vô hiệu hóa các tài khoản demo (giamdoc, sales1, sales2, marketing) để không còn mật khẩu mặc định.
Chạy lại không làm gì (đã có cờ 'bootstrapped'). Tài khoản demo chỉ bị vô hiệu hóa, không xóa."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import auth, db  # noqa: E402

DEMO_USERS = ("giamdoc", "sales1", "sales2", "marketing")


def main() -> int:
    db.init_db()
    auth.seed_users()
    if db.get_setting("bootstrapped") == "1":
        print("Đã chuẩn bị tài khoản từ trước, bỏ qua.")
        return 0
    admin = db.one("SELECT id FROM users WHERE username='admin'")
    temp = auth.reset_password(admin["id"])
    for u in DEMO_USERS:
        db.run("UPDATE users SET is_active=0 WHERE username=?", (u,))
    db.set_setting("bootstrapped", "1")
    print("=" * 60)
    print("TÀI KHOẢN QUẢN TRỊ (ghi lại ngay, chỉ hiển thị một lần):")
    print(f"  Tên đăng nhập: admin\n  Mật khẩu tạm : {temp}")
    print("  Hệ thống sẽ bắt đổi mật khẩu ở lần đăng nhập đầu tiên.")
    print("  Các tài khoản mẫu đã bị vô hiệu hóa; tạo tài khoản thật ở Cài đặt > Người dùng.")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
