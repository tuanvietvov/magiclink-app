"""Mã báo giá chuẩn Magic Link: <STT trong tháng>-<MM>-<YYYY>-<TênKháchHàng>-MagicLink (reset STT mỗi tháng)."""
import re
from datetime import date

from .. import timeutil
from .. import db


def customer_slug(name: str) -> str:
    """'Đài Truyền Hình Việt Nam' -> 'DaiTruyenHinhVietNam'."""
    words = re.findall(r"[a-z0-9]+", db.unaccent(name))
    return "".join(w.capitalize() for w in words)[:60] or "KhachHang"


def next_number(customer_name: str, today: date | None = None) -> str:
    today = today or timeutil.today()
    mm, yyyy = f"{today.month:02d}", str(today.year)
    best = 0
    pat = re.compile(rf"^(\d+)-{mm}-{yyyy}-")
    for r in db.q("SELECT number FROM quotes WHERE number LIKE ?", (f"%-{mm}-{yyyy}-%-MagicLink",)):
        m = pat.match(r["number"])
        if m:
            best = max(best, int(m.group(1)))
    return f"{best + 1:02d}-{mm}-{yyyy}-{customer_slug(customer_name)}-MagicLink"
