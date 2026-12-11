"""Sinh bài Facebook theo form fanpage Magic Link (facebook.com/magiclinkjsc).

AI chỉ viết phần nội dung (tagline, mở đầu, các ý nổi bật, câu kết). Tiêu đề, danh sách giá, hạn ưu đãi,
khối liên hệ và hashtag do hệ thống dựng từ dữ liệu kho và config, không để AI tự viết.
"""
import json
import re
import unicodedata
from datetime import date

from .. import db
from ..config import CFG
from . import llm

FB = CFG["marketing"]["facebook"]
KINDS = [("intro", "Giới thiệu sản phẩm"), ("new", "Sản phẩm mới ra mắt"), ("promo", "Khuyến mãi / bảng giá ưu đãi")]
MAX_PRODUCTS = 12

SYS = (
    "Bạn là chuyên viên nội dung của công ty phân phối thiết bị Blackmagic Design tại Việt Nam. "
    "Viết nội dung một bài đăng Facebook bằng tiếng Việt, giọng " + CFG["marketing"]["tone"] + ". "
    "Chỉ dùng thông tin trong phần DỮ LIỆU NGUỒN; không bịa thông số, giá, ngày hay khuyến mãi. "
    "Không dùng emoji, không chèn liên kết, không nêu giá. Giữ nguyên thuật ngữ kỹ thuật tiếng Anh. "
    "Trả về JSON gồm: tagline (mô tả ngắn công dụng sản phẩm, tối đa 12 từ, không dấu chấm cuối, "
    "KHÔNG lặp lại tên sản phẩm), "
    "intro (1-3 câu mở đầu), bullets (3-6 ý nổi bật, mỗi ý một câu ngắn lấy từ thông số), "
    "closing (một câu kết ngắn, có thể để rỗng)."
)
SCHEMA = {"type": "object", "required": ["tagline", "intro", "bullets"],
          "properties": {"tagline": {"type": "string"}, "intro": {"type": "string"},
                         "bullets": {"type": "array", "items": {"type": "string"}}, "closing": {"type": "string"}}}


def mentioned_products(text: str) -> list:
    t = db.unaccent(text)
    out = []
    for p in db.q("SELECT * FROM products"):
        keys = [p["sku"], p["name"]]
        if any(k and len(k) >= 4 and db.unaccent(k) in t for k in keys):
            out.append(p)
    return out


def build_source(campaign, products, opts=None) -> dict:
    opts = opts or {}
    return {
        "kind": opts.get("kind") or "intro",
        "note": (opts.get("note") or "")[:500], "discount_text": (opts.get("discount_text") or "")[:80],
        "deadline": opts.get("deadline") or "", "link": (opts.get("link") or "")[:300],
        "campaign_title": campaign["title"] if campaign else "",
        "campaign_text": campaign["content"][:3000] if campaign else "",
        "products": [{"id": p["id"], "sku": p["sku"], "name": p["name"], "name_vi": p["name_vi"],
                      "line": p["line"], "brand": p["brand"],
                      "specs_vi": [x for x in (p["summary_vi"] or "").split("\n") if x.strip()]
                      or ([p["short_desc"]] if p["short_desc"] else []),
                      "retail_usd": p["price_retail"], "price_web_vnd": p["price_web_vnd"]} for p in products],
        "warnings": [],
    }


def create_post(campaign_id, product_ids: list[int], user_id: int, opts=None) -> int:
    """campaign_id có thể None: bài tạo trực tiếp cho các sản phẩm đã chọn."""
    c = db.one("SELECT * FROM campaigns WHERE id=?", (campaign_id,)) if campaign_id else None
    if product_ids:
        ids = list(dict.fromkeys(product_ids))[:MAX_PRODUCTS]
        prods = db.q(f"SELECT * FROM products WHERE id IN ({','.join('?' * len(ids))})", ids)
    else:
        prods = mentioned_products(c["content"])[:5] if c else []
    src = build_source(c, prods, opts)
    return db.run("INSERT INTO posts(campaign_id,content,source,status,created_by) VALUES(?,?,?,?,?)",
                  (campaign_id, "", json.dumps(src, ensure_ascii=False), "Đang sinh", user_id))


# ---------- dựng bài ----------
def _names(src) -> str:
    names = [(p["name"] or p["sku"] or "").strip() for p in src["products"] if (p["name"] or p["sku"])]
    if not names:
        return "BLACKMAGIC DESIGN"
    if len(names) > FB.get("max_names", 3):
        return "BLACKMAGIC DESIGN"
    return ", ".join(names).upper()


def _vnd(v) -> str:
    return f"{v:,.0f}".replace(",", ".")


def _deadline_text(s: str) -> str:
    try:
        return date.fromisoformat(s).strftime("%d/%m/%Y")
    except ValueError:
        return s.strip()


def _ascii(s: str) -> str:
    """Bỏ dấu tiếng Việt nhưng giữ nguyên chữ hoa/thường (ATEM không thành Atem)."""
    s = unicodedata.normalize("NFD", s).replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _hashtags(src) -> str:
    tags = list(FB.get("base_hashtags", []))
    for p in src["products"][:6]:
        t = "".join(w[:1].upper() + w[1:] for w in re.findall(r"[A-Za-z0-9]+", _ascii(p["name"] or p["sku"] or "")))
        if t and t not in tags:
            tags.append(t)
    return " ".join("#" + t for t in tags)


def compose(src: dict, ai: dict) -> str:
    kind = src.get("kind") or "intro"
    names = _names(src)
    tagline = str(ai.get("tagline") or "").strip().rstrip(".!").upper()
    for n in [names] + [(p["name"] or "").upper() for p in src["products"]]:   # AI hay lặp lại tên sản phẩm
        if n and tagline.startswith(n):
            tagline = tagline[len(n):]
    tagline = tagline.strip(" -–:,")
    if kind == "new":
        head = f"🎉 BLACKMAGIC DESIGN GIỚI THIỆU {names}"
    elif kind == "promo":
        d = (src.get("discount_text") or "").strip().upper()
        head = f"✨🎉 {d + ' - ' if d else ''}{names}" + (f", {tagline}!" if tagline else "!")
    else:
        head = f"✨🔥 {names}" + (f" – {tagline}!" if tagline else "")
    lines = [head, "🔥 " + str(ai.get("intro") or "").strip()]
    bullets = [str(b).strip().lstrip("-•* ").strip() for b in (ai.get("bullets") or []) if str(b).strip()]
    bullets = [b for b in bullets if len(b) >= 8 and not b.endswith(("...", "…"))]   # bỏ ý bị cắt dở / quá ngắn
    if kind == "promo":
        lines.append("💥 DANH SÁCH GIÁ ƯU ĐÃI")
        for p in src["products"]:
            price = f"{_vnd(p['price_web_vnd'])} VNĐ" if p.get("price_web_vnd") else "Liên hệ"
            lines.append(f"• {p['name'] or p['sku']}: {price}")
        if src.get("deadline"):
            lines.append(f"⏰ THỜI GIAN ƯU ĐÃI: ĐẾN HẾT {_deadline_text(src['deadline']).upper()}")
    else:
        if kind == "intro" and bullets:
            lines.append("⚙️ CÁC TÍNH NĂNG CHÍNH")
        lines += [f"• {b}" for b in bullets]
    closing = str(ai.get("closing") or "").strip()
    if closing:
        lines.append("✨ " + closing)
    if src.get("link"):
        lines.append(f"Tìm hiểu thêm tại: {src['link']}")
    lines += [FB["cta"], FB["separator"], FB["page_title"], f"📍 {FB['address']}", f"☎️ {FB['phone']}",
              _hashtags(src)]
    return "\n".join(lines)


def _numbers(text: str) -> set:
    return set(re.findall(r"\d+(?:[.,]\d+)?", text))


def check_numbers(src: dict, ai: dict) -> list[str]:
    """Số liệu trong phần AI viết mà không có trong dữ liệu nguồn -> cảnh báo để người duyệt đối chiếu."""
    allowed = _numbers(json.dumps({k: v for k, v in src.items() if k != "warnings"}, ensure_ascii=False))
    text = " ".join([str(ai.get("tagline") or ""), str(ai.get("intro") or ""), str(ai.get("closing") or ""),
                     *[str(b) for b in ai.get("bullets") or []]])
    return sorted(n for n in _numbers(text) if n not in allowed)


def generate_post(post_id: int):
    p = db.one("SELECT * FROM posts WHERE id=?", (post_id,))
    if not p:
        return
    src = json.loads(p["source"])
    ctx = {k: v for k, v in src.items() if k not in ("warnings", "discount_text", "deadline", "link")}
    try:
        ai = llm.chat_json(SYS, "DỮ LIỆU NGUỒN:\n" + json.dumps(ctx, ensure_ascii=False, indent=1), SCHEMA)
        src["warnings"] = [f"Số “{n}” trong bài không có trong dữ liệu nguồn, hãy kiểm tra lại"
                           for n in check_numbers(src, ai)]
        db.run("UPDATE posts SET content=?, source=?, status='Chờ duyệt' WHERE id=?",
               (compose(src, ai), json.dumps(src, ensure_ascii=False), post_id))
    except (llm.LLMError, AttributeError, TypeError, ValueError) as e:
        db.run("UPDATE posts SET content=?, status='Lỗi' WHERE id=?", (f"Không sinh được bài: {e}", post_id))
