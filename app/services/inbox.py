"""Thư mục giám sát (Watched Folders): data/inbox/pricing, sales, warranty.

Thả file vào thư mục tương ứng, bộ lập lịch quét mỗi phút:
- pricing/  -> tạo tài liệu như tải lên tay, đi qua bước duyệt của luồng nạp dữ liệu (không ghi thẳng vào kho)
- sales/    -> nhập bán hàng ngày: tự trừ tồn nếu mọi dòng khớp đúng SKU, ngược lại chờ xác nhận ở trang Tồn kho
- warranty/ -> thêm thiết bị vào phân hệ Bảo hành
File đã xử lý chuyển sang _done/, lỗi chuyển sang _error/ (kèm thông báo cho Admin/Giám đốc).
"""
import hashlib
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

from .. import timeutil
from .. import db
from ..config import FILES_DIR, INBOX_DIR
from . import inventory, notify, skills, warranty, worker

CHANNELS = {"pricing": (".pdf", ".xlsx", ".xlsm", ".docx", ".txt"), "sales": (".xlsx", ".xlsm"),
            "warranty": (".xlsx", ".xlsm")}
SETTLE_SECONDS = 3  # bỏ qua file vừa được ghi (đang chép dở)


def _move(f: Path, sub: str):
    dest = f.parent / sub
    dest.mkdir(exist_ok=True)
    shutil.move(str(f), str(dest / f"{timeutil.now():%Y%m%d_%H%M%S}_{f.name}"))


def _pricing(f: Path, data: bytes, h: str) -> str:
    if db.one("SELECT 1 FROM documents WHERE file_hash=?", (h,)):
        return "Bỏ qua: file đã được nạp trước đó"
    did = db.run("INSERT INTO documents(filename,path,doc_type,source) VALUES(?,?,?,?)", (f.name, "", "auto", "folder"))
    dest = FILES_DIR / f"{did}_{re.sub(r'[^A-Za-z0-9._-]', '_', f.name)}"
    dest.write_bytes(data)
    db.run("UPDATE documents SET path=?, file_hash=? WHERE id=?", (str(dest), h, did))
    worker.enqueue("doc", did)
    return f"Đã tạo tài liệu #{did}, chờ duyệt ở mục Nạp dữ liệu"


def _sales(f: Path, data: bytes, h: str) -> str:
    iid = inventory.stage("sales", f.name, data, None, "folder")
    imp = db.one("SELECT * FROM inventory_imports WHERE id=?", (iid,))
    if skills.load("inventory_skill")["auto_apply_folder"] and imp["n_bad"] == 0 and imp["n_ok"] > 0:
        n, neg = inventory.apply(iid, None)
        return f"Đã trừ tồn {n} dòng" + (f" ({neg} dòng làm tồn âm)" if neg else "")
    notify.notify_roles(["admin", "director", "sales"], f"File bán hàng '{f.name}' cần xác nhận",
                        f"{imp['n_bad']} dòng không khớp. Mở trang Tồn kho để xem trước.", f"/inventory/import/{iid}")
    return f"Chờ xác nhận (lần nhập #{iid}, {imp['n_bad']} dòng lỗi)"


def _warranty(f: Path, data: bytes, h: str) -> str:
    n, errs = warranty.import_xlsx(data, None, "folder")
    return f"Đã thêm {n} ca bảo hành" + (f", {len(errs)} dòng lỗi" if errs else "")


HANDLERS = {"pricing": _pricing, "sales": _sales, "warranty": _warranty}


def scan() -> list[str]:
    """Quét một lượt các thư mục giám sát. Trả danh sách kết quả (để kiểm thử/hiển thị)."""
    out = []
    for channel, exts in CHANNELS.items():
        d = INBOX_DIR / channel
        d.mkdir(parents=True, exist_ok=True)
        for f in sorted(d.iterdir()):
            if (not f.is_file() or f.name.startswith(("~$", ".")) or f.suffix.lower() not in exts
                    or time.time() - f.stat().st_mtime < SETTLE_SECONDS):
                continue
            try:
                data = f.read_bytes()
                h = hashlib.sha256(data).hexdigest()
                if db.one("SELECT 1 FROM inbox_files WHERE file_hash=?", (h,)):
                    res, sub = "Bỏ qua: file trùng nội dung đã xử lý", "_done"
                else:
                    res, sub = HANDLERS[channel](f, data, h), "_done"
                    db.run("INSERT OR IGNORE INTO inbox_files(file_hash,filename,channel,result) VALUES(?,?,?,?)",
                           (h, f.name, channel, res))
            except Exception as e:  # noqa: BLE001
                res, sub = f"LỖI: {e}", "_error"
                notify.notify_roles(["admin", "director"], f"Lỗi xử lý file thư mục giám sát: {f.name}", str(e)[:300])
            out.append(f"{channel}/{f.name}: {res}")
            try:
                _move(f, sub)
            except OSError:
                pass
    return out


def recent(limit=30):
    return db.q("SELECT * FROM inbox_files ORDER BY id DESC LIMIT ?", (limit,))
