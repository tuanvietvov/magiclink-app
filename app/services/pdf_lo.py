"""Tùy chọn: kết xuất PDF báo giá từ file Excel mẫu bằng LibreOffice Headless (đúng 100% layout Excel).
Chỉ dùng khi config [quote] pdf_engine = "libreoffice" và máy có soffice; ngược lại trả None để dùng reportlab như cũ."""
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..config import CFG
from . import quote_export

_WIN = (r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe")


def find_soffice() -> str | None:
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    return next((p for p in _WIN if Path(p).exists()), None)


def try_export(quote_id: int) -> bytes | None:
    if CFG.get("quote", {}).get("pdf_engine", "reportlab") != "libreoffice":
        return None
    exe = find_soffice()
    if not exe:
        return None
    with tempfile.TemporaryDirectory(prefix="mlpdf_") as tmp:
        src = Path(tmp) / "quote.xlsx"
        src.write_bytes(quote_export.export_xlsx(quote_id))
        try:
            subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(src)],
                           check=True, capture_output=True, timeout=120)
        except (subprocess.SubprocessError, OSError):
            return None
        out = Path(tmp) / "quote.pdf"
        return out.read_bytes() if out.exists() else None
