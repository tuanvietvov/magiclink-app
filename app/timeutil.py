"""Giờ Việt Nam (UTC+7, không có giờ mùa hè) dùng chung cho cả app, không phụ thuộc múi giờ của máy.

Quy ước: cột SQLite `DEFAULT CURRENT_TIMESTAMP` lưu giờ UTC; hiển thị phải qua bộ lọc Jinja `vn`
(hoặc `from_utc`). Mã Python luôn dùng `now()` / `today()` ở đây thay cho datetime.now() / date.today().
"""
from datetime import date, datetime, timedelta, timezone

VN = timezone(timedelta(hours=7))


def now() -> datetime:
    """Giờ hiện tại ở Việt Nam, không kèm tzinfo (so sánh được với các datetime ngây thơ trong app)."""
    return datetime.now(VN).replace(tzinfo=None)


def today() -> date:
    return now().date()


def from_utc(text, fmt: str | None = "%d/%m/%Y %H:%M"):
    """Đổi chuỗi UTC của SQLite ('YYYY-MM-DD HH:MM:SS') sang giờ VN.

    fmt=None trả về datetime; chuỗi rỗng/không đọc được được trả nguyên."""
    if text is None or text == "":
        return text
    try:
        d = datetime.fromisoformat(str(text).strip().replace("Z", ""))
    except ValueError:
        return text
    d = (d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d).astimezone(VN).replace(tzinfo=None)
    return d if fmt is None else d.strftime(fmt)
