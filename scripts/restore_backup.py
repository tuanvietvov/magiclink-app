"""Giải mã và giải nén một bản sao lưu: python -m scripts.restore_backup <file.mlbak> <thư mục đích>"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import backup  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    names = backup.restore(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"Đã giải nén {len(names)} tệp vào {sys.argv[2]}")
