"""Sao lưu mã hóa tự động (AES-256-GCM): CSDL + skills/ + dữ liệu nạp vào + file xuất.

Khóa nằm ở BACKUP_KEY_FILE (mặc định cạnh thư mục ứng dụng, KHÔNG nằm trong data/): hãy chép khóa này ra nơi an toàn,
mất khóa thì không giải mã được bản sao lưu. Khôi phục: python -m scripts.restore_backup <file.mlbak> <thư mục đích>.
"""
import io
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .. import timeutil
from ..config import BACKUP_DIR, BACKUP_KEY_FILE, CFG, DATA_DIR, DB_PATH, SKILLS_DIR

MAGIC = b"MLBK1"
KEEP = int(CFG.get("backup", {}).get("keep", 14))
INCLUDE_DIRS = ("files", "outbox", "inbox")  # dưới DATA_DIR (spec_cache/images tải lại được nên không sao lưu)


def key() -> bytes:
    if not BACKUP_KEY_FILE.exists():
        BACKUP_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        BACKUP_KEY_FILE.write_text(os.urandom(32).hex())
        try:
            BACKUP_KEY_FILE.chmod(0o600)
        except OSError:
            pass
    return bytes.fromhex(BACKUP_KEY_FILE.read_text().strip())


def build_archive() -> bytes:
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory(prefix="mlbk_") as tmp:
        snap = Path(tmp) / "magiclink.db"
        src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(snap)
        try:
            src.backup(dst)  # bản sao nhất quán kể cả khi ứng dụng đang ghi
        finally:
            dst.close()
            src.close()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "magiclink.db")
            for root, base in ((SKILLS_DIR, "skills"), *((DATA_DIR / d, f"data/{d}") for d in INCLUDE_DIRS)):
                for f in Path(root).rglob("*") if Path(root).exists() else ():
                    if f.is_file():
                        z.write(f, f"{base}/{f.relative_to(root).as_posix()}")
    return buf.getvalue()


def encrypt(data: bytes) -> bytes:
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key()).encrypt(nonce, data, MAGIC)


def decrypt(blob: bytes) -> bytes:
    if not blob.startswith(MAGIC):
        raise ValueError("Không phải file sao lưu Magic Link")
    nonce, ct = blob[len(MAGIC):len(MAGIC) + 12], blob[len(MAGIC) + 12:]
    try:
        return AESGCM(key()).decrypt(nonce, ct, MAGIC)
    except Exception as e:  # noqa: BLE001  (sai khóa hoặc file bị sửa)
        raise ValueError("Giải mã thất bại: sai khóa hoặc file bị hỏng") from e


def run_backup() -> Path:
    out = BACKUP_DIR / f"magiclink_{timeutil.now():%Y%m%d_%H%M%S}.mlbak"
    out.write_bytes(encrypt(build_archive()))
    copy_to = CFG.get("backup", {}).get("copy_to", "")
    if copy_to:  # ổ cứng dự phòng / thư mục đồng bộ đám mây riêng
        try:
            Path(copy_to).mkdir(parents=True, exist_ok=True)
            shutil.copy2(out, Path(copy_to) / out.name)
        except OSError:
            pass
    for old in sorted(BACKUP_DIR.glob("magiclink_*.mlbak"), reverse=True)[KEEP:]:
        old.unlink(missing_ok=True)
    return out


def restore(path: Path, dest: Path) -> list[str]:
    """Giải mã và giải nén vào thư mục `dest` (không ghi đè dữ liệu đang chạy)."""
    data = decrypt(Path(path).read_bytes())
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        for n in names:  # chống ghi ra ngoài thư mục đích
            if n.startswith("/") or ".." in Path(n).parts:
                raise ValueError("File sao lưu chứa đường dẫn không hợp lệ")
        z.extractall(dest)
    return names


def listing():
    return sorted(BACKUP_DIR.glob("magiclink_*.mlbak"), reverse=True)
