"""Bộ lập lịch nhẹ (thay Celery Beat trong bản demo): mỗi 30 giây kiểm tra việc đến hạn và xếp vào hàng đợi
tuần tự của worker. Mỗi việc chỉ chạy một lần cho mỗi "khóa" (phút/ngày/tuần) nhờ bảng job_runs."""
import os
import threading
import time
from datetime import datetime

from .. import timeutil
from .. import db
from ..config import CFG
from . import worker

_started = False


def _key(name: str, now: datetime):
    """Khóa chạy của job nếu đã đến hạn, ngược lại None."""
    if name == "inbox_scan":
        return str(int(now.timestamp() // 60))                          # mỗi phút
    if name == "backup":                                                 # 02:00 mỗi ngày
        return now.strftime("%Y-%m-%d") if now.hour >= 2 else None
    if name == "stock_email":                                            # 08:00 sáng thứ Hai
        return now.strftime("%G-W%V") if now.weekday() == 0 and now.hour >= 8 else None
    if name == "warranty_remind":                                        # 08:30 mỗi ngày
        return now.strftime("%Y-%m-%d") if (now.hour, now.minute) >= (8, 30) else None
    return None


JOBS = ("inbox_scan", "backup", "stock_email", "warranty_remind")


def due(now: datetime | None = None) -> list[tuple[str, str]]:
    now = now or timeutil.now()
    out = []
    for name in JOBS:
        key = _key(name, now)
        if key is None:
            continue
        r = db.one("SELECT last_key FROM job_runs WHERE name=?", (name,))
        if not r or r["last_key"] != key:
            out.append((name, key))
    return out


def tick(now: datetime | None = None) -> list[str]:
    """Đánh dấu rồi xếp hàng các việc đến hạn. Trả tên các việc đã xếp."""
    now = now or timeutil.now()
    queued = []
    for name, key in due(now):
        db.run("INSERT INTO job_runs(name,last_key,last_at,message) VALUES(?,?,?,'Đã xếp hàng') "
               "ON CONFLICT(name) DO UPDATE SET last_key=excluded.last_key, last_at=excluded.last_at, "
               "message=excluded.message", (name, key, now.isoformat(timespec="seconds")))
        worker.enqueue(name, None)
        queued.append(name)
    return queued


def record(name: str, message: str):
    db.run("INSERT INTO job_runs(name,last_key,last_at,message) VALUES(?,'',?,?) "
           "ON CONFLICT(name) DO UPDATE SET last_at=excluded.last_at, message=excluded.message",
           (name, timeutil.now().isoformat(timespec="seconds"), message[:500]))


def _loop():
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(30)


def start():
    global _started
    if _started or os.environ.get("MAGICLINK_NO_SCHEDULER") or not CFG.get("scheduler", {}).get("enabled", True):
        return
    _started = True
    threading.Thread(target=_loop, daemon=True, name="magiclink-scheduler").start()
