"""Đọc tài liệu: PDF gốc (chữ + ảnh) bằng PyMuPDF, Excel bằng openpyxl, Word/TXT."""
import re
from pathlib import Path

from .. import db
from ..config import IMAGES_DIR

MIN_IMG_SIDE = 160


def read_pdf(path: Path, doc_id: int, progress=None) -> list[dict]:
    import pymupdf as fitz  # PyMuPDF

    pages, xref_count = [], {}
    with fitz.open(path) as pdf:
        total = len(pdf)
        for i, page in enumerate(pdf, 1):
            if progress:
                progress(f"Đọc trang {i}/{total}")
            imgs = []
            for info in (page.get_images(full=True) if doc_id else []):
                xref = info[0]
                xref_count[xref] = xref_count.get(xref, 0) + 1
                try:
                    pix = fitz.Pixmap(pdf, xref)
                    if pix.width < MIN_IMG_SIDE or pix.height < MIN_IMG_SIDE:
                        continue
                    if pix.n - pix.alpha >= 4:
                        pix = fitz.Pixmap(fitz.csRGB, pix)
                    out = IMAGES_DIR / f"doc{doc_id}_x{xref}.png"
                    if not out.exists():
                        pix.save(out)
                    imgs.append((out.name, pix.width * pix.height, xref))
                except Exception:  # noqa: BLE001  (ảnh lỗi/mask: bỏ qua)
                    continue
            pages.append({"n": i, "text": page.get_text("text"), "images": imgs})
    for p in pages:  # bỏ logo/ảnh lặp lại trên nhiều trang
        p["images"] = [im for im in p["images"] if xref_count.get(im[2], 0) <= 2]
        p["images"].sort(key=lambda im: -im[1])
    return pages


def to_float(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d.,-]", "", str(v))
    if not s:
        return None
    if "," in s and "." in s:  # dấu xuất hiện sau cùng là dấu thập phân
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif s.count(",") > 1 or re.search(r",\d{3}$", s):
        s = s.replace(",", "")
    else:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


HDR = [
    ("price_dealer", r"\b(dealer|reseller|cost)\b|dai ly|gia nhap"),
    ("price_project", r"\b(project|integrator)\b|du an"),
    ("price_retail", r"\b(retail|srp|msrp)\b|ban le|\ble\b"),
    ("sku", r"\b(sku|part|model|ma)\b|ma (sp|hang|san pham)"),
    ("name", r"\b(ten|name|description|product)\b|mo ta"),
    ("line", r"\b(dong|series|line|nhom|category|group)\b"),
    ("effective_date", r"hieu luc|effective|\bdate\b|\bngay\b"),
]


def map_header(cells) -> dict:
    mapping = {}
    for idx, c in enumerate(cells):
        h = db.unaccent(c).strip()
        if not h:
            continue
        for field, pat in HDR:
            if field not in mapping and re.search(pat, h):
                mapping[field] = idx
                break
    return mapping


def read_excel(path: Path):
    """Trả (rows có cấu trúc, chunks văn bản cho LLM khi không nhận ra tiêu đề)."""
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows_out, text_chunks = [], []
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True) if any(c not in (None, "") for c in r)]
        hdr_i, mapping = None, {}
        for i, r in enumerate(rows[:15]):
            m = map_header(r)
            if len(m) >= 3 and ("sku" in m or "name" in m):
                hdr_i, mapping = i, m
                break
        if hdr_i is not None:
            for r in rows[hdr_i + 1:]:
                rec = {f: (r[ix] if ix < len(r) else None) for f, ix in mapping.items()}
                for f in ("price_dealer", "price_retail", "price_project"):
                    rec[f] = to_float(rec.get(f))
                for f in ("sku", "name", "line", "effective_date"):
                    if rec.get(f) is not None:
                        rec[f] = str(rec[f]).strip()
                if rec.get("sku") or rec.get("name"):
                    rec["_sheet"] = ws.title
                    rows_out.append(rec)
        else:
            lines = [f"{ws.title}: " + " | ".join("" if c is None else str(c) for c in r) for r in rows]
            for k in range(0, len(lines), 40):
                text_chunks.append("\n".join(lines[k:k + 40]))
    wb.close()
    return rows_out, text_chunks


def read_text_file(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "\n\n".join(p["text"] for p in read_pdf(path, 0))
    if ext == ".docx":
        import docx
        d = docx.Document(str(path))
        return "\n".join(p.text for p in d.paragraphs)
    if ext in (".xlsx", ".xlsm"):
        rows, chunks = read_excel(path)
        if chunks:
            return "\n".join(chunks)
        return "\n".join(" | ".join(f"{k}={v}" for k, v in r.items() if v is not None and k != "_sheet") for r in rows)
    return path.read_text(encoding="utf-8", errors="ignore")
