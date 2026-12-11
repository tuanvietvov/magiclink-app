"""Nạp config.toml và định nghĩa các đường dẫn dữ liệu."""
import os
import tomllib
from pathlib import Path

ROOT = Path(os.environ.get("MAGICLINK_ROOT", Path(__file__).resolve().parent.parent))
DATA_DIR = Path(os.environ.get("MAGICLINK_DATA", ROOT / "data"))
FILES_DIR = DATA_DIR / "files"
IMAGES_DIR = DATA_DIR / "images"
EXPORTS_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "magiclink.db"
SNAP_DIR = DATA_DIR / "snapshots"       # bản sao lưu từng bảng để Rollback
SPEC_DIR = DATA_DIR / "spec_cache"      # PDF Tech Specs tải từ blackmagicdesign.com
INBOX_DIR = DATA_DIR / "inbox"          # thư mục giám sát: pricing/, sales/, warranty/
OUTBOX_DIR = DATA_DIR / "outbox"        # file tồn kho xuất ra, thư gửi chưa cấu hình SMTP
SKILLS_DIR = Path(os.environ.get("MAGICLINK_SKILLS", ROOT / "skills"))
BACKUP_DIR = Path(os.environ.get("MAGICLINK_BACKUPS", ROOT / "backups"))
BACKUP_KEY_FILE = Path(os.environ.get("MAGICLINK_BACKUP_KEY", ROOT / "backup.key"))

for _d in (DATA_DIR, FILES_DIR, IMAGES_DIR, EXPORTS_DIR, SNAP_DIR, SPEC_DIR, OUTBOX_DIR, SKILLS_DIR, BACKUP_DIR,
           *(INBOX_DIR / s for s in ("pricing", "sales", "warranty"))):
    _d.mkdir(parents=True, exist_ok=True)


def _load() -> dict:
    path = Path(os.environ.get("MAGICLINK_CONFIG", ROOT / "config.toml"))
    with open(path, "rb") as f:
        return tomllib.load(f)


CFG = _load()


def secret_key() -> str:
    p = DATA_DIR / "secret.key"
    if not p.exists():
        p.write_text(os.urandom(32).hex())
    return p.read_text().strip()
