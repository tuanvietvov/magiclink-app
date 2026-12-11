"""Tạo thư mục triển khai (MagicLink-Deploy) chứa mã cần thiết để dựng lại hệ thống trên máy mới.

    python scripts/make_deploy_package.py <thư mục đích> [--force]

Chỉ chép mã và tài liệu; KHÔNG chép dữ liệu, khóa, mô hình, môi trường ảo, nhật ký hay thư mục sao lưu.
--force: xóa thư mục đích cũ, nhưng chỉ khi nó là một gói do chính script này tạo (có MANIFEST.txt).
"""
import hashlib
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "data", "models", "backups", "skills", "node_modules"}
SKIP_FILES = {"make_deploy_package.py"}  # chỉ dùng ở máy phát triển (cần deploy/config.customer.toml)
SKIP_SUFFIX = {".pyc", ".pyo", ".log", ".key", ".db", ".mlbak", ".ps1", ".bat"}

# (nguồn tương đối, đích tương đối); thư mục được chép đệ quy theo SKIP_*
COPY = [
    ("app", "app"),
    ("scripts", "scripts"),
    ("tests", "tests"),
    ("docs", "docs"),
    ("deploy/ubuntu", "deploy/ubuntu"),
    ("deploy/config.customer.toml", "config.toml"),
    ("deploy/requirements.txt", "requirements.txt"),
    ("deploy/README_PACKAGE.md", "README.md"),
    ("CLAUDE.md", "CLAUDE.md"),
]


def _files(src: Path):
    if src.is_file():
        yield src
        return
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if p.is_file() and not (set(rel.parts[:-1]) & SKIP_DIRS) and p.suffix.lower() not in SKIP_SUFFIX and p.name not in SKIP_FILES:
            yield p


def main(dest: Path, force: bool):
    if dest.exists() and any(dest.iterdir()):
        if not force:
            sys.exit(f"{dest} đã tồn tại. Dùng --force để tạo lại (chỉ xóa được gói do script này tạo).")
        if not (dest / "MANIFEST.txt").exists():
            sys.exit(f"{dest} không có MANIFEST.txt nên không phải gói do script này tạo; từ chối xóa.")
        for child in dest.iterdir():  # xóa nội dung, giữ thư mục (có thể đang là thư mục làm việc của tiến trình khác)
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    dest.mkdir(parents=True, exist_ok=True)
    lines = []
    for src_rel, dst_rel in COPY:
        src = ROOT / src_rel
        if not src.exists():
            sys.exit(f"Thiếu {src_rel} trong mã nguồn")
        for f in _files(src):
            target = (dest / dst_rel) if src.is_file() else (dest / dst_rel / f.relative_to(src))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
            lines.append(f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.relative_to(dest).as_posix()}")
    (dest / "MANIFEST.txt").write_text(
        f"MagicLink-Deploy tạo lúc {datetime.now():%Y-%m-%d %H:%M:%S}\n{len(lines)} tệp\n"
        + "\n".join(sorted(lines, key=lambda s: s.split("  ", 1)[1])) + "\n", encoding="utf-8")
    for sh in (dest / "deploy" / "ubuntu").glob("*.sh"):
        sh.chmod(0o755)
    print(f"Đã tạo {dest} với {len(lines)} tệp")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--force"]
    if len(args) != 1:
        sys.exit(__doc__)
    main(Path(args[0]).resolve(), "--force" in sys.argv)
