"""Hàng đợi nền: xử lý tuần tự từng tác vụ (GPU 8GB chỉ chạy một việc một lúc)."""
import queue
import threading

from .. import db

_q: queue.Queue = queue.Queue()
_started = False


def enqueue(kind: str, arg):
    _q.put((kind, arg))


def _handle(kind, arg):
    from . import catalog, extractor, facebook
    if kind == "doc":
        extractor.process_document(arg)
    elif kind == "embed":
        try:
            catalog.compute_embeddings(arg)
        except Exception:  # noqa: BLE001  (không có Ollama: gợi ý dùng so khớp chữ)
            pass
    elif kind == "post":
        facebook.generate_post(arg)
    elif kind == "gmail":
        from . import gmail
        gmail.run_and_record()
    elif kind == "magiclink":
        from . import magiclink_import
        magiclink_import.run_import()
        enqueue("embed", None)
    elif kind in ("inbox_scan", "stock_email", "warranty_remind", "backup", "techspec"):
        _run_extra(kind, arg)


def _run_extra(kind, arg):
    """Các việc nền bổ sung (phương án chính thức). Lỗi được ghi vào job_runs thay vì nuốt im lặng."""
    from . import scheduler
    try:
        if kind == "inbox_scan":
            from . import inbox
            inbox.scan()
        elif kind == "stock_email":
            from . import inventory
            scheduler.record(kind, inventory.send_weekly_report()[1])
        elif kind == "warranty_remind":
            from . import warranty
            scheduler.record(kind, f"Đã nhắc {warranty.send_reminders()} ca bảo hành")
        elif kind == "backup":
            from . import backup
            scheduler.record(kind, "Đã sao lưu: " + backup.run_backup().name)
        elif kind == "techspec":
            from . import techspec
            techspec.run_job(arg)
    except Exception as e:  # noqa: BLE001
        scheduler.record(kind, f"LỖI: {e}")


def _loop():
    while True:
        kind, arg = _q.get()
        try:
            _handle(kind, arg)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _q.task_done()


def start():
    global _started
    if _started:
        return
    _started = True
    db.set_setting("gmail_running", "0")  # cờ có thể còn sót nếu ứng dụng tắt giữa chừng
    # xử lý lại các tài liệu dở dang khi khởi động lại
    for d in db.q("SELECT id FROM documents WHERE status IN ('queued','processing')"):
        enqueue("doc", d["id"])
    for p in db.q("SELECT id FROM posts WHERE status='Đang sinh'"):
        enqueue("post", p["id"])
    threading.Thread(target=_loop, daemon=True, name="magiclink-worker").start()
