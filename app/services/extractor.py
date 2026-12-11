"""Bóc tách sản phẩm từ tài liệu -> bảng `staged` (chờ duyệt).

Chống bịa: mã sản phẩm và giá phải tìm thấy nguyên văn trong văn bản trang nguồn,
nếu không bản ghi bị gắn cờ để người duyệt kiểm tra.
"""
import json
import re
from datetime import date
from pathlib import Path

from .. import timeutil
from .. import db
from . import llm, readers

PRICE_SCHEMA = {
    "type": "object",
    "properties": {"products": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "sku": {"type": ["string", "null"]}, "name": {"type": "string"},
            "line": {"type": ["string", "null"]},
            "price_dealer": {"type": ["number", "null"]},
            "price_retail": {"type": ["number", "null"]},
            "price_project": {"type": ["number", "null"]},
            "effective_date": {"type": ["string", "null"]}},
        "required": ["name"]}}},
    "required": ["products"]}

SPEC_SCHEMA = {
    "type": "object",
    "properties": {"products": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "sku": {"type": ["string", "null"]}, "name": {"type": "string"},
            "name_vi": {"type": ["string", "null"]},
            "line": {"type": ["string", "null"]},
            "summary_vi": {"type": "array", "items": {"type": "string"}}},
        "required": ["name", "summary_vi"]}}},
    "required": ["products"]}

PRICE_SYS = (
    "Bạn là công cụ bóc tách bảng giá của Blackmagic Design. Chỉ trích xuất thông tin CÓ THẬT trong văn bản, "
    "không suy đoán, không tạo mã hay giá. Mỗi sản phẩm một phần tử. Giá là số USD (không ký hiệu). "
    "Cột Dealer/Reseller/Cost/Giá đại lý -> price_dealer; Retail/SRP/MSRP/Giá bán lẻ -> price_retail; "
    "Project/Integrator/Giá dự án -> price_project. Không có thì để null. "
    "sku là mã đặt hàng/part number nguyên văn (một chuỗi liền, thường gồm chữ HOA, số, dấu gạch). "
    "name là tên sản phẩm bằng chữ mô tả, KHÔNG phải mã. line là tên nhóm/dòng sản phẩm lấy từ tiêu đề nhóm "
    "(ví dụ Cinema Camera, ATEM, DaVinci Resolve); nếu văn bản không nêu nhóm thì để null, không lấy tên sản phẩm làm line. "
    "Ví dụ: dòng 'ABC-123  Camera X 6K  Dealer $1,000  Retail $1,200' cho "
    "{\"sku\":\"ABC-123\",\"name\":\"Camera X 6K\",\"line\":null,\"price_dealer\":1000,\"price_retail\":1200,"
    "\"price_project\":null,\"effective_date\":null}. "
    "effective_date dạng YYYY-MM-DD nếu văn bản nêu ngày hiệu lực, nếu không để null. Trả về JSON."
)
SPEC_SYS = (
    "Bạn là biên tập viên kỹ thuật cho công ty phân phối thiết bị Blackmagic Design tại Việt Nam. "
    "Từ datasheet tiếng Anh, với mỗi sản phẩm: giữ nguyên name (tên gốc), name_vi là tên dịch/giải thích ngắn bằng "
    "tiếng Việt (giữ nguyên thương hiệu và model), sku nếu có nguyên văn, line là dòng sản phẩm, "
    "summary_vi là danh sách 5 đến 8 gạch đầu dòng bằng tiếng Việt, mỗi gạch khoảng 15–20 chữ, nêu thông số kỹ thuật "
    "quan trọng NHẤT có trong văn bản. Giữ nguyên thuật ngữ kỹ thuật và số liệu (6K, SDI, 12G...). "
    "Tuyệt đối không thêm thông số không có trong văn bản. Trả về JSON."
)

PRICE_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|\bUSD\s?\d", re.I)


def classify_page(text: str) -> str:
    if len(PRICE_RE.findall(text)) >= 3:
        return "price"
    return "spec" if len(text.strip()) > 300 else "skip"


def _nums(text: str) -> set:
    out = set()
    for m in re.findall(r"\d[\d,]*\.?\d*", text):
        v = readers.to_float(m)
        if v is not None:
            out.add(round(v, 2))
    return out


def verify(rec: dict, page_text: str) -> list[str]:
    """Trả danh sách cờ cảnh báo cho bản ghi."""
    flags = []
    flat = re.sub(r"\s+", "", page_text).lower()
    sku = (rec.get("sku") or "").strip()
    if not sku:
        flags.append("Thiếu mã sản phẩm")
    elif re.sub(r"\s+", "", sku).lower() not in flat:
        flags.append(f"Mã '{sku}' không có nguyên văn trong trang nguồn")
    nums = _nums(page_text)
    for f, label in (("price_dealer", "đại lý"), ("price_retail", "bán lẻ"), ("price_project", "dự án")):
        v = rec.get(f)
        if v is not None and round(float(v), 2) not in nums:
            flags.append(f"Giá {label} {v:g} không có nguyên văn trong trang nguồn")
    return flags


def _clean_sku(v):
    v = (v or "").strip() if isinstance(v, str) or v is None else str(v).strip()
    return v or None


def stage_record(doc_id: int, rec: dict, page: int | None, flags: list[str], image: str | None = None):
    name = (rec.get("name") or "").strip()
    sku = _clean_sku(rec.get("sku"))
    if not (sku or name):
        return
    key = sku.upper() if sku else "name:" + db.unaccent(name)
    summary = rec.get("summary_vi")
    if isinstance(summary, list):
        summary = "\n".join(s.strip(" -•\t") for s in summary if s and s.strip())
    vals = {
        "sku": sku, "name": name or None, "name_vi": rec.get("name_vi"), "line": rec.get("line"),
        "price_dealer": rec.get("price_dealer"), "price_retail": rec.get("price_retail"),
        "price_project": rec.get("price_project"), "effective_date": rec.get("effective_date"),
        "summary_vi": summary or None, "image": image, "page": page,
    }
    ex = db.one("SELECT * FROM staged WHERE document_id=? AND key=?", (doc_id, key))
    if not ex:
        db.run("INSERT INTO staged(document_id,key,sku,name,name_vi,line,price_dealer,price_retail,price_project,"
               "effective_date,summary_vi,image,page,flags) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (doc_id, key, vals["sku"], vals["name"], vals["name_vi"], vals["line"], vals["price_dealer"],
                vals["price_retail"], vals["price_project"], vals["effective_date"], vals["summary_vi"],
                vals["image"], vals["page"], json.dumps(flags, ensure_ascii=False)))
        return
    merged = {k: (v if v not in (None, "") else ex[k]) for k, v in vals.items()}
    old_flags = json.loads(ex["flags"] or "[]")
    new_flags = old_flags + [f for f in flags if f not in old_flags]
    db.run("UPDATE staged SET sku=?,name=?,name_vi=?,line=?,price_dealer=?,price_retail=?,price_project=?,"
           "effective_date=?,summary_vi=?,image=?,page=?,flags=? WHERE id=?",
           (merged["sku"], merged["name"], merged["name_vi"], merged["line"], merged["price_dealer"],
            merged["price_retail"], merged["price_project"], merged["effective_date"], merged["summary_vi"],
            merged["image"], merged["page"], json.dumps(new_flags, ensure_ascii=False), ex["id"]))


COMPARE = ("name", "name_vi", "line", "price_dealer", "price_retail", "price_project", "summary_vi")


def find_product(sku, name):
    if sku:
        p = db.one("SELECT * FROM products WHERE upper(sku)=upper(?)", (sku,))
        if p:
            return p
    if name:
        n = db.unaccent(name)
        for p in db.q("SELECT * FROM products WHERE name IS NOT NULL"):
            if db.unaccent(p["name"]) == n:
                return p
    return None


def finalize(doc_id: int):
    """So sánh từng dòng chờ duyệt với kho: mới / đổi / không đổi."""
    for s in db.q("SELECT * FROM staged WHERE document_id=?", (doc_id,)):
        p = find_product(s["sku"], s["name"])
        if not p:
            db.run("UPDATE staged SET change_type='new', diff='{}', product_id=NULL WHERE id=?", (s["id"],))
            continue
        diff = {}
        for f in COMPARE:
            nv, ov = s[f], p[f]
            if nv in (None, ""):
                continue
            if (isinstance(nv, float) and ov is not None and abs(nv - ov) < 0.005) or nv == ov:
                continue
            diff[f] = [ov, nv]
        db.run("UPDATE staged SET change_type=?, diff=?, product_id=? WHERE id=?",
               ("changed" if diff else "same", json.dumps(diff, ensure_ascii=False), p["id"], s["id"]))


def _group_chunks(pages, limit=5500):
    chunk, size = [], 0
    for p in pages:
        if chunk and size + len(p["text"]) > limit:
            yield chunk
            chunk, size = [], 0
        chunk.append(p)
        size += len(p["text"])
    if chunk:
        yield chunk


def _pick_image(pages) -> str | None:
    for p in pages:
        if p["images"]:
            return p["images"][0][0]
    return None


def _llm_prices(text: str):
    data = llm.chat_json(PRICE_SYS, "Văn bản bảng giá:\n\n" + text, PRICE_SCHEMA)
    return data.get("products", []) if isinstance(data, dict) else []


def _llm_specs(text: str):
    data = llm.chat_json(SPEC_SYS, "Văn bản datasheet:\n\n" + text, SPEC_SCHEMA)
    return data.get("products", []) if isinstance(data, dict) else []


def _norm_spec(rec):
    s = rec.get("summary_vi") or []
    if isinstance(s, str):
        s = [x for x in re.split(r"[\n•]+", s) if x.strip()]
    rec["summary_vi"] = s[:8]
    return rec


def process_pdf(doc_id: int, path: Path, doc_type: str, progress):
    pages = readers.read_pdf(path, doc_id, progress)
    db.run("UPDATE documents SET pages=? WHERE id=?", (len(pages), doc_id))
    if not any(p["text"].strip() for p in pages):
        raise RuntimeError("PDF không có lớp chữ (bản demo không hỗ trợ OCR)")
    kinds = {}
    for p in pages:
        if doc_type == "price":
            kinds[p["n"]] = "price" if p["text"].strip() else "skip"
        elif doc_type == "datasheet":
            kinds[p["n"]] = "spec" if len(p["text"].strip()) > 150 else "skip"
        else:
            kinds[p["n"]] = classify_page(p["text"])
    price_pages = [p for p in pages if kinds[p["n"]] == "price"]
    spec_pages = [p for p in pages if kinds[p["n"]] == "spec"]
    steps = len(price_pages) + sum(1 for _ in _group_chunks(spec_pages))
    done = 0
    for p in price_pages:
        done += 1
        progress(f"Bóc tách giá: trang {p['n']} ({done}/{steps})")
        for rec in _llm_prices(p["text"]):
            stage_record(doc_id, rec, p["n"], verify(rec, p["text"]))
    for chunk in _group_chunks(spec_pages):
        done += 1
        progress(f"Tóm tắt & dịch spec: trang {chunk[0]['n']}-{chunk[-1]['n']} ({done}/{steps})")
        text = "\n".join(p["text"] for p in chunk)
        img = _pick_image(chunk)
        for rec in _llm_specs(text):
            rec = _norm_spec(rec)
            flags = verify({"sku": rec.get("sku")}, text) if rec.get("sku") else []
            stage_record(doc_id, rec, chunk[0]["n"], [f for f in flags if "Thiếu mã" not in f], img)


def process_excel(doc_id: int, path: Path, progress):
    progress("Đọc Excel")
    rows, chunks = readers.read_excel(path)
    for r in rows:
        r["effective_date"] = r.get("effective_date") or None
        stage_record(doc_id, r, None, [] if (r.get("sku") or r.get("name")) else ["Thiếu dữ liệu"])
    for i, ch in enumerate(chunks, 1):
        progress(f"Bóc tách bảng tính bằng AI ({i}/{len(chunks)})")
        for rec in _llm_prices(ch):
            stage_record(doc_id, rec, None, verify(rec, ch))


def process_marketing(doc_id: int, path: Path, filename: str):
    text = readers.read_text_file(path)
    if not text.strip():
        raise RuntimeError("Không đọc được nội dung kế hoạch marketing")
    db.run("INSERT INTO campaigns(document_id,title,content) VALUES(?,?,?)",
           (doc_id, Path(filename).stem, text[:20000]))


def process_document(doc_id: int):
    d = db.one("SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d:
        return

    def progress(msg):
        db.run("UPDATE documents SET message=? WHERE id=?", (msg, doc_id))

    db.run("UPDATE documents SET status='processing', message='Bắt đầu xử lý' WHERE id=?", (doc_id,))
    db.run("DELETE FROM staged WHERE document_id=? AND status='pending'", (doc_id,))
    path = Path(d["path"])
    try:
        ext = path.suffix.lower()
        if d["doc_type"] == "marketing":
            process_marketing(doc_id, path, d["filename"])
            db.run("UPDATE documents SET status='done', message='Đã nạp kế hoạch marketing' WHERE id=?", (doc_id,))
            return
        if ext == ".pdf":
            process_pdf(doc_id, path, d["doc_type"], progress)
        elif ext in (".xlsx", ".xlsm"):
            process_excel(doc_id, path, progress)
        else:
            raise RuntimeError(f"Định dạng {ext} chưa được hỗ trợ cho bảng giá/datasheet")
        finalize(doc_id)
        n = db.one("SELECT count(*) c FROM staged WHERE document_id=?", (doc_id,))["c"]
        nf = db.one("SELECT count(*) c FROM staged WHERE document_id=? AND flags!='[]'", (doc_id,))["c"]
        if n:
            db.run("UPDATE documents SET status='review', message=? WHERE id=?",
                   (f"Bóc tách {n} sản phẩm, {nf} dòng có cờ cần kiểm tra", doc_id))
        else:
            db.run("UPDATE documents SET status='error', message='Không bóc tách được sản phẩm nào' WHERE id=?",
                   (doc_id,))
    except Exception as e:  # noqa: BLE001
        db.run("UPDATE documents SET status='error', message=? WHERE id=?", (f"{type(e).__name__}: {e}"[:500], doc_id))


def default_effective_date():
    return timeutil.today().isoformat()
