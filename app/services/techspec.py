"""Thu thập & đóng gói Tech Specs (PDF tiếng Anh gốc từ blackmagicdesign.com) theo từng báo giá/dự án.

- Bộ nhớ đệm cục bộ data/spec_cache/<SKU>.pdf: có rồi thì không tải lại.
- Chỉ tải từ tên miền trong skills/techspec_skill.yaml (chống SSRF), kiểm tra từng bước chuyển hướng.
- Khớp PDF với sản phẩm theo tên file của hãng (đúng hoàn toàn); không khớp thì báo thiếu để tải/ghi đường dẫn tay,
  không đoán PDF gần giống (tránh gửi nhầm tài liệu).
"""
import io
import json
import re
import zipfile
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from .. import db
from ..config import EXPORTS_DIR, SPEC_DIR
from . import skills

UA = {"User-Agent": "Mozilla/5.0 (compatible; MagicLinkTechSpec/1.0)"}
_pages: dict[str, dict] = {}  # family -> {slug: url}, chỉ giữ trong một tiến trình


class TechSpecError(Exception):
    pass


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", s or "")[:120] or "unknown"


def cache_path(sku: str):
    return SPEC_DIR / f"{safe_name(sku)}.pdf"


def _cfg() -> dict:
    return skills.load("techspec_skill")


def host_allowed(url: str) -> bool:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    h = u.hostname.lower()
    return any(h == a or h.endswith("." + a) for a in _cfg()["allowed_hosts"])


def _get(url: str) -> tuple[bytes, str]:
    """GET có kiểm tra tên miền ở mọi bước chuyển hướng và giới hạn dung lượng."""
    cfg = _cfg()
    limit = int(cfg["max_pdf_mb"]) * 1024 * 1024
    with httpx.Client(follow_redirects=False, timeout=float(cfg["timeout_seconds"]), headers=UA) as cl:
        for _ in range(6):
            if not host_allowed(url):
                raise TechSpecError(f"Tên miền không được phép: {urlparse(url).hostname}")
            try:
                with cl.stream("GET", url) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code != 200:
                        raise TechSpecError(f"HTTP {r.status_code}")
                    buf = bytearray()
                    for chunk in r.iter_bytes():
                        buf += chunk
                        if len(buf) > limit:
                            raise TechSpecError("File quá lớn")
                    return bytes(buf), r.headers.get("content-type", "")
            except httpx.HTTPError as e:
                raise TechSpecError(f"Không kết nối được: {e}") from e
    raise TechSpecError("Quá nhiều lần chuyển hướng")


def _slug(name: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", db.unaccent(name)))


def _slug_candidates(p) -> list[str]:
    s = _slug(p["name"] or "")
    out = [s] if s else []
    for pre in ("blackmagic-design-", "blackmagic-"):
        if s.startswith(pre):
            out.append(s[len(pre):])
    return out


def _families(p) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", db.unaccent(p["name"] or ""))
    return list(dict.fromkeys("".join(toks[:n]) for n in (2, 1, 3, 4) if toks[:n]))


def _page_links(family: str) -> dict:
    if family in _pages:
        return _pages[family]
    links: dict[str, str] = {}
    for tpl in _cfg()["page_templates"]:
        url = tpl.format(family=family)
        try:
            html = _get(url)[0].decode("utf-8", "ignore")
        except TechSpecError:
            continue
        for href in re.findall(r"""href=["']([^"']+)["']""", html, re.I):
            href = href.replace("&amp;", "&")
            fn = parse_qs(urlparse(href).query).get("filename", [""])[0] or urlparse(href).path.rsplit("/", 1)[-1]
            if fn.lower().endswith("-techspecs.pdf"):
                full = urljoin(url, href)
                if host_allowed(full):
                    links[fn[: -len("-techspecs.pdf")].lower()] = full
        if links:
            break
    _pages[family] = links
    return links


def discover_url(p) -> str | None:
    if p["spec_url"]:
        return p["spec_url"] if host_allowed(p["spec_url"]) else None
    slugs = _slug_candidates(p)
    for fam in _families(p):
        links = _page_links(fam)
        for s in slugs:
            if s in links:
                return links[s]
    return None


def valid_pdf(data: bytes) -> bool:
    if not data.startswith(b"%PDF"):
        return False
    try:
        import fitz
        with fitz.open(stream=data, filetype="pdf") as d:
            return d.page_count > 0
    except Exception:  # noqa: BLE001
        return False


def store(sku: str, data: bytes):
    if not valid_pdf(data):
        raise TechSpecError("Không phải file PDF hợp lệ")
    p = cache_path(sku)
    tmp = p.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(p)


def ensure(p) -> tuple[bool, str]:
    """Bảo đảm PDF của sản phẩm có trong cache. Trả (có file?, thông báo)."""
    sku = p["sku"] or f"ID{p['id']}"
    if cache_path(sku).exists():
        return True, "có sẵn trong cache"
    url = discover_url(p)
    if not url:
        return False, "không tìm thấy PDF trên blackmagicdesign.com (hãy tải tay hoặc nhập đường dẫn)"
    try:
        data, _ = _get(url)
        store(sku, data)
        return True, "đã tải về"
    except TechSpecError as e:
        return False, str(e)


# ---------- Đóng gói theo báo giá ----------

def _toc_pdf(title: str, sub: str, rows: list[dict]) -> bytes:
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from .quote_export import _register_fonts
    f, fb = _register_fonts()
    st = ParagraphStyle("n", fontName=f, fontSize=9, leading=12)
    h = ParagraphStyle("h", fontName=fb, fontSize=15, leading=19)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm)
    data = [[Paragraph(x, st) for x in ("#", "Order Code", "Thiết bị", "Số trang")]]
    for i, r in enumerate(rows, 1):
        data.append([Paragraph(str(i), st), Paragraph(escape(r["sku"]), st), Paragraph(escape(r["name"]), st),
                     Paragraph(str(r["pages"]) if r["ok"] else "THIẾU", st)])
    t = Table(data, colWidths=[10 * mm, 42 * mm, 95 * mm, 22 * mm], repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                           ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    doc.build([Paragraph("BỘ TÀI LIỆU KỸ THUẬT (TECH SPECS)", h), Spacer(1, 4 * mm),
               Paragraph(escape(sub), st), Spacer(1, 6 * mm), t])
    return buf.getvalue()


def build_package(quote_id: int) -> tuple[str, list[dict]]:
    """Trả (đường dẫn zip, danh sách thiết bị thiếu PDF)."""
    import fitz
    qt = db.one("SELECT * FROM quotes WHERE id=?", (quote_id,))
    cust = db.one("SELECT name FROM customers WHERE id=?", (qt["customer_id"],))
    proj = db.one("SELECT name FROM projects WHERE id=?", (qt["project_id"],))
    items = db.q("SELECT product_id, min(sku) sku, min(name) name FROM quote_items WHERE quote_id=? GROUP BY product_id "
                 "ORDER BY min(id)", (quote_id,))
    rows, missing, merged = [], [], fitz.open()
    for it in items:
        p = db.one("SELECT * FROM products WHERE id=?", (it["product_id"],))
        sku = (p["sku"] if p else it["sku"]) or f"ID{it['product_id']}"
        ok, msg = ensure(p) if p else (False, "sản phẩm không còn trong kho")
        pages = 0
        if ok:
            with fitz.open(cache_path(sku)) as d:
                pages = d.page_count
        rows.append({"sku": sku, "name": it["name"] or "", "ok": ok, "pages": pages, "msg": msg})
        if not ok:
            missing.append({"sku": sku, "name": it["name"] or "", "reason": msg})
    toc = _toc_pdf(qt["number"], f"Khách hàng: {cust['name']} · Dự án: {proj['name'] if proj else ''} · "
                                 f"Báo giá: {qt['number']}", rows)
    with fitz.open(stream=toc, filetype="pdf") as t:
        merged.insert_pdf(t)
    outline = [[1, "Mục lục", 1]]
    for r in rows:
        if r["ok"]:
            outline.append([1, f"{r['sku']} - {r['name']}"[:80], merged.page_count + 1])
            with fitz.open(cache_path(r["sku"])) as d:
                merged.insert_pdf(d)
    merged.set_toc(outline)
    zpath = EXPORTS_DIR / f"techspecs_{safe_name(qt['number'])}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("00_MucLuc.pdf", toc)
        z.writestr(f"{safe_name(qt['number'])}_TechSpecs_GopChung.pdf", merged.tobytes(garbage=3, deflate=True))
        for r in rows:
            if r["ok"]:
                z.write(cache_path(r["sku"]), f"{safe_name(r['sku'])}.pdf")
        if missing:
            z.writestr("THIEU.txt", "Các thiết bị chưa có Tech Specs:\n" +
                       "\n".join(f"- {m['sku']} {m['name']}: {m['reason']}" for m in missing))
    merged.close()
    return str(zpath), missing


def enqueue_job(quote_id: int, user_id) -> int:
    from . import worker
    jid = db.run("INSERT INTO techspec_jobs(quote_id,created_by) VALUES(?,?)", (quote_id, user_id))
    worker.enqueue("techspec", jid)
    return jid


def run_job(job_id: int):
    j = db.one("SELECT * FROM techspec_jobs WHERE id=?", (job_id,))
    if not j:
        return
    db.run("UPDATE techspec_jobs SET status='processing' WHERE id=?", (job_id,))
    try:
        zpath, missing = build_package(j["quote_id"])
        db.run("UPDATE techspec_jobs SET status='done', zip_path=?, missing=?, message=? WHERE id=?",
               (zpath, json.dumps(missing, ensure_ascii=False),
                f"Thiếu {len(missing)} thiết bị" if missing else "Đủ bộ", job_id))
    except Exception as e:  # noqa: BLE001
        db.run("UPDATE techspec_jobs SET status='error', message=? WHERE id=?", (str(e)[:300], job_id))


def latest_job(quote_id: int):
    return db.one("SELECT * FROM techspec_jobs WHERE quote_id=? ORDER BY id DESC LIMIT 1", (quote_id,))
