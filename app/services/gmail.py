"""Nhận báo giá từ Gmail qua IMAP + App Password. Chỉ chạy khi người dùng bấm "Cập nhật từ email"
(chưa có kiểm tra tự động theo lịch). Tệp nhận về đi vào cùng hàng đợi xử lý như tệp upload tay
và chỉ vào kho sau khi được duyệt."""
import email
import hashlib
import imaplib
import re
from datetime import datetime
from email.header import decode_header, make_header

from .. import timeutil
from .. import db
from ..config import FILES_DIR
from . import worker

ALLOWED_EXT = (".pdf", ".xlsx", ".xlsm")
MAX_MAILS = 30


def settings() -> dict:
    return {
        "enabled": db.get_setting("gmail_enabled", "0") == "1",
        "user": db.get_setting("gmail_user", ""),
        "password": db.get_setting("gmail_pass", ""),
        "senders": [s.strip().lower() for s in db.get_setting("gmail_senders", "").split(",") if s.strip()],
    }


def configured() -> bool:
    c = settings()
    return bool(c["enabled"] and c["user"] and c["password"] and c["senders"])


def last_result() -> str:
    return db.get_setting("gmail_last", "Chưa kiểm tra lần nào")


def guess_type(filename: str) -> str:
    f = db.unaccent(filename)
    if re.search(r"price|gia|quote|bao gia", f):
        return "price"
    if re.search(r"spec|datasheet|brochure", f):
        return "datasheet"
    return "auto"


def fetch() -> tuple[int, str]:
    """Đọc thư chưa đọc từ người gửi cho phép. Trả (số tệp mới, thông báo)."""
    cfg = settings()
    if not (cfg["user"] and cfg["password"] and cfg["senders"]):
        return 0, "Chưa nhập đủ Gmail, App Password và danh sách người gửi (mục Cài đặt)"
    saved = dup = mails = 0
    try:
        m = imaplib.IMAP4_SSL("imap.gmail.com")
        m.login(cfg["user"], cfg["password"])
        m.select("INBOX")
        for sender in cfg["senders"]:
            typ, data = m.search(None, "UNSEEN", "FROM", f'"{sender}"')
            nums = data[0].split() if typ == "OK" and data and data[0] else []
            for num in nums[:MAX_MAILS]:
                typ, msg_data = m.fetch(num, "(RFC822)")  # đọc xong Gmail tự đánh dấu đã đọc
                if typ != "OK" or not msg_data or not msg_data[0]:
                    continue
                msg = email.message_from_bytes(msg_data[0][1])
                mails += 1
                got = False
                for part in msg.walk():
                    fn = part.get_filename()
                    if not fn:
                        continue
                    fn = str(make_header(decode_header(fn)))
                    payload = part.get_payload(decode=True)
                    if not fn.lower().endswith(ALLOWED_EXT) or not payload:
                        continue
                    got = True
                    digest = hashlib.sha256(payload).hexdigest()
                    if db.one("SELECT 1 FROM documents WHERE file_hash=? AND status!='error'", (digest,)):
                        dup += 1  # đã nạp tệp y hệt trước đó
                        continue
                    did = db.run("INSERT INTO documents(filename,path,doc_type,source,file_hash) "
                                 "VALUES(?,?,?,'gmail',?)", (fn, "", guess_type(fn), digest))
                    dest = FILES_DIR / f"{did}_{re.sub(r'[^A-Za-z0-9._-]', '_', fn)}"
                    dest.write_bytes(payload)
                    db.run("UPDATE documents SET path=? WHERE id=?", (str(dest), did))
                    worker.enqueue("doc", did)
                    saved += 1
                if not got:
                    m.store(num, "-FLAGS", "\\Seen")  # thư không có tệp phù hợp: để nguyên chưa đọc
        m.logout()
    except imaplib.IMAP4.error as e:
        return saved, f"Gmail từ chối đăng nhập hoặc lỗi IMAP: {e}. Kiểm tra App Password và bật IMAP."
    except Exception as e:  # noqa: BLE001
        return saved, f"Lỗi Gmail: {type(e).__name__}: {e}"
    msg = f"Đã nhận {saved} tệp mới từ {mails} thư"
    if dup:
        msg += f", bỏ qua {dup} tệp trùng đã nạp trước đó"
    if not mails:
        msg = "Không có thư mới từ người gửi cho phép"
    return saved, msg


def run_and_record():
    """Chạy ở hàng đợi nền; ghi kết quả để hiển thị ở trang Nạp dữ liệu."""
    db.set_setting("gmail_running", "1")
    try:
        _, msg = fetch()
    finally:
        db.set_setting("gmail_running", "0")
    db.set_setting("gmail_last", f"{timeutil.now():%d/%m/%Y %H:%M}: {msg}")
