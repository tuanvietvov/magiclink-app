"""Gửi email đi (báo cáo tồn kho, nhắc bảo hành) qua SMTP. Chưa cấu hình SMTP thì lưu thư thành file .eml
trong data/outbox/mail/ để vẫn kiểm tra được nội dung. (Nhận email vào/Gmail 4 lớp: triển khai sau.)"""
import re
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage

from .. import timeutil
from .. import db
from ..config import OUTBOX_DIR


def settings() -> dict:
    g = db.get_setting
    return {"host": g("smtp_host", ""), "port": int(g("smtp_port", "587") or 587), "user": g("smtp_user", ""),
            "password": g("smtp_pass", ""), "sender": g("smtp_sender", "") or g("smtp_user", ""),
            "tls": g("smtp_tls", "starttls"), "stock_to": split(g("stock_recipients", ""))}


def split(s: str) -> list[str]:
    return [x.strip() for x in re.split(r"[,;\s]+", s or "") if "@" in x]


def configured() -> bool:
    s = settings()
    return bool(s["host"] and s["sender"])


def send(to: list[str], subject: str, body: str, attachments=()) -> tuple[bool, str]:
    """attachments: [(filename, bytes, mimetype)]. Trả (đã gửi thật?, thông báo)."""
    to = [t for t in to if t]
    if not to:
        return False, "Không có người nhận"
    s = settings()
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s["sender"] or "magiclink@localhost", ", ".join(to), subject
    msg.set_content(body)
    for name, data, mime in attachments:
        mt, _, st = mime.partition("/")
        msg.add_attachment(data, maintype=mt or "application", subtype=st or "octet-stream", filename=name)
    if not configured():
        d = OUTBOX_DIR / "mail"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{timeutil.now():%Y%m%d_%H%M%S_%f}.eml"
        p.write_bytes(bytes(msg))
        return False, f"Chưa cấu hình SMTP, đã lưu thư tại {p}"
    try:
        if s["tls"] == "ssl":
            srv = smtplib.SMTP_SSL(s["host"], s["port"], timeout=30, context=ssl.create_default_context())
        else:
            srv = smtplib.SMTP(s["host"], s["port"], timeout=30)
            if s["tls"] == "starttls":
                srv.starttls(context=ssl.create_default_context())
        with srv:
            if s["user"]:
                srv.login(s["user"], s["password"])
            srv.send_message(msg)
        return True, "Đã gửi"
    except (OSError, smtplib.SMTPException) as e:
        return False, f"Gửi email lỗi: {e}"
