"""Thông báo trong ứng dụng (chuông ở thanh trên)."""
from .. import db


def notify(user_id, title: str, body: str = "", link: str = ""):
    if user_id:
        db.run("INSERT INTO notifications(user_id,title,body,link) VALUES(?,?,?,?)",
               (user_id, title[:200], body[:1000], link))


def notify_roles(roles, title: str, body: str = "", link: str = ""):
    """Gửi cho mọi tài khoản đang hoạt động có vai trò chính hoặc phụ thuộc `roles`."""
    ph = ",".join("?" * len(roles))
    ids = {r["id"] for r in db.q(f"SELECT id FROM users WHERE is_active=1 AND role IN ({ph})", list(roles))}
    ids |= {r["user_id"] for r in db.q(f"SELECT ur.user_id FROM user_roles ur JOIN users u ON u.id=ur.user_id "
                                       f"WHERE u.is_active=1 AND ur.role IN ({ph})", list(roles))}
    for uid in ids:
        notify(uid, title, body, link)


def unread(user_id) -> int:
    return db.one("SELECT count(*) c FROM notifications WHERE user_id=? AND is_read=0", (user_id,))["c"]
