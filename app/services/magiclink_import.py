"""Đồng bộ danh mục sản phẩm từ website công ty https://magiclink.vn/ vào kho.

Chạy tay:  .venv\\Scripts\\python -m app.services.magiclink_import
Hoặc bấm "Đồng bộ từ magiclink.vn" ở mục Cài đặt (chạy ở nền).
Chỉ đọc trang công khai, tốc độ chậm (4 luồng, nghỉ giữa các yêu cầu).
"""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .. import timeutil
from .. import db
from ..config import CFG, IMAGES_DIR

BASE = "https://magiclink.vn/"
HEADERS = {"User-Agent": "Mozilla/5.0 (MagicLink-Demo catalog sync)"}
NEW_CATEGORY_ID = 25
SKIP_CATS = {1, 25}  # "Sản phẩm" (tất cả) và "Sản phẩm mới" không dùng làm dòng sản phẩm
ALLOWED = {"p", "br", "ul", "ol", "li", "strong", "b", "em", "i", "h3", "h4", "table", "thead", "tbody", "tr",
           "td", "th", "img", "a"}
DEMOTE = {"h1": "h3", "h2": "h3", "h5": "h4", "h6": "h4"}
_status = {"msg": ""}


def status() -> str:
    return db.get_setting("magiclink_sync", "Chưa đồng bộ")


def _set(msg: str):
    db.set_setting("magiclink_sync", msg)
    _status["msg"] = msg


def _get(client: httpx.Client, url: str, tries: int = 3) -> str | None:
    for i in range(tries):
        try:
            time.sleep(0.15)
            r = client.get(url)
            if r.status_code == 200:
                return r.text
        except httpx.HTTPError:
            pass
        time.sleep(1 + i)
    return None


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def parse_vnd(text: str) -> float | None:
    m = re.search(r"(\d[\d.,]*)\s*đ", text or "")
    if not m:
        return None
    digits = re.sub(r"[^\d]", "", m.group(1))
    return float(digits) if digits else None


def list_cards(html: str) -> list[dict]:
    """Các thẻ sản phẩm trong trang danh sách."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for card in soup.select("div.product-wrap"):
        a = card.select_one("h3.product-name a") or card.select_one("a[href*=idproduct]")
        if not a:
            continue
        m = re.search(r"idproduct=(\d+)", a.get("href", ""), re.I)
        if not m:
            continue
        img = card.select_one("figure img")
        price = card.select_one(".new-price")
        out.append({"id": int(m.group(1)), "name": _clean(a.get_text()),
                    "image": urljoin(BASE, img.get("data-src") or img.get("src") or "") if img else None,
                    "price": parse_vnd(price.get_text()) if price else None})
    return out


def category_links(html: str) -> dict[int, str]:
    soup = BeautifulSoup(html, "html.parser")
    cats = {}
    for a in soup.find_all("a", href=re.compile(r"prodList\.asp\?idCategory=\d+", re.I)):
        m = re.search(r"idCategory=(\d+)", a["href"], re.I)
        name = re.sub(r"\s*\(\d+\)\s*$", "", _clean(a.get_text()))
        if m and name and len(name) < 70:
            cats.setdefault(int(m.group(1)), name)
    return cats


def crawl_category(client, cid: int, max_pages: int = 40) -> list[dict]:
    items, seen = [], set()
    for page in range(1, max_pages + 1):
        html = _get(client, f"{BASE}scripts/prodList.asp?idCategory={cid}&curPage={page}&sortField=description")
        if not html:
            break
        cards = [c for c in list_cards(html) if c["id"] not in seen]
        if not cards:
            break
        for c in cards:
            seen.add(c["id"])
        items += cards
    return items


def sanitize_html(node, base: str) -> str:
    """Giữ định dạng cơ bản, bỏ style/script/thuộc tính lạ; đổi đường dẫn tương đối thành tuyệt đối."""
    if node is None:
        return ""
    soup = BeautifulSoup(str(node), "html.parser")
    for t in soup(["script", "style", "iframe", "form", "input", "button", "noscript"]):
        t.decompose()
    for t in soup.find_all(True):
        t.name = DEMOTE.get(t.name, t.name)
        if t.name not in ALLOWED:
            t.unwrap()
            continue
        keep = {}
        for k, v in t.attrs.items():
            if k == "href" and t.name == "a":
                keep["href"] = urljoin(base, v)
                keep["target"] = "_blank"
                keep["rel"] = "noopener"
            elif k in ("src", "data-src") and t.name == "img":
                keep["src"] = urljoin(base, v)
                keep["loading"] = "lazy"
            elif k in ("alt", "colspan", "rowspan"):
                keep[k] = v if isinstance(v, str) else " ".join(v)
        t.attrs = keep
    for t in soup.find_all(["p", "li", "h3", "h4", "td", "th"]):
        if not _clean(t.get_text()) and not t.find("img"):
            t.decompose()
    html = str(soup)
    return html.strip() if _clean(BeautifulSoup(html, "html.parser").get_text()) or "<img" in html else ""


def bullets_from(detail_html: str, short: str) -> list[str]:
    items = [_clean(s) for s in ([short] if short else [])]
    soup = BeautifulSoup(detail_html or "", "html.parser")
    for li in soup.find_all("li"):
        t = _clean(li.get_text())
        if 25 <= len(t) <= 220 and t not in items:
            items.append(t)
        if len(items) >= 8:
            break
    return items[:8]


def parse_product(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.select_one("h1.product-title")
    sku = soup.select_one(".product-sku span")
    brand = soup.select_one(".product-categories .product-category")
    short = soup.select_one(".product-short-desc")
    price = soup.select_one(".product-price .new-price")
    imgs, seen = [], set()
    for div in soup.select("div[data-thumb-image]"):
        u = urljoin(url, div["data-thumb-image"])
        if u not in seen:
            seen.add(u)
            imgs.append(u)
    if not imgs:
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            imgs.append(og["content"])
    cats = [(re.search(r"idCategory=(\d+)", a["href"], re.I).group(1), _clean(a.get_text()))
            for a in soup.select("nav.breadcrumb-nav a[href*=idCategory]")]
    detail = sanitize_html(soup.select_one("#product-tab-description"), url)
    spec = sanitize_html(soup.select_one("#product-tab-spec"), url)
    short_txt = _clean(short.get_text(" ")) if short else ""
    return {
        "name": _clean(h1.get_text()) if h1 else None,
        "sku": _clean(sku.get_text()) if sku else None,
        "brand": _clean(brand.get_text()) if brand else None,
        "short_desc": short_txt or None,
        "price": parse_vnd(price.get_text()) if price else None,
        "images": imgs, "breadcrumb_cats": cats,
        "detail_html": detail or None, "spec_html": spec or None,
        "summary": bullets_from(detail, short_txt),
    }


def download_image(client, url: str, web_id: int, n: int) -> str | None:
    ext = (urlparse(url).path.rsplit(".", 1)[-1] or "png").lower()[:4]
    if ext not in ("png", "jpg", "jpeg", "webp", "gif"):
        ext = "png"
    name = f"ml{web_id}_{n}.{ext}"
    dest = IMAGES_DIR / name
    if dest.exists() and dest.stat().st_size > 0:
        return name
    try:
        time.sleep(0.1)
        r = client.get(quote(url, safe=":/%?=&"))
        if r.status_code == 200 and r.content:
            dest.write_bytes(r.content)
            return name
    except (httpx.HTTPError, ValueError):  # URL ảnh hỏng thì bỏ qua ảnh đó
        pass
    return None


def upsert_product(web_id: int, d: dict, line: str | None, cats: list[str], is_new: bool, local_images: list[str],
                   vnd: float | None, url: str):
    name = d["name"]
    sku = d["sku"] or None
    row = db.one("SELECT * FROM products WHERE web_id=?", (web_id,))
    if not row and sku:
        row = db.one("SELECT * FROM products WHERE upper(sku)=upper(?) AND web_id IS NULL", (sku,))
    if sku:  # tránh trùng mã với sản phẩm web khác
        clash = db.one("SELECT id FROM products WHERE upper(sku)=upper(?) AND (web_id IS NOT NULL AND web_id!=?)",
                       (sku, web_id))
        if clash:
            sku = None
    summary = "\n".join(d["summary"]) or None
    fields = {
        "web_id": web_id, "sku": sku, "name": name, "line": line, "brand": d["brand"],
        "short_desc": d["short_desc"], "detail_html": d["detail_html"], "spec_html": d["spec_html"],
        "images": json.dumps(local_images), "image": local_images[0] if local_images else None,
        "price_web_vnd": vnd, "source_url": url, "categories": json.dumps(cats, ensure_ascii=False),
    }
    if row:
        old_price, old_name = row["price_web_vnd"], row["name"]
        # không ghi đè bản tóm tắt/dịch đã duyệt bằng tay
        if not row["summary_vi"] and summary:
            fields["summary_vi"] = summary
        if not row["name_vi"]:
            fields["name_vi"] = None
        fields = {k: v for k, v in fields.items() if v is not None or k in ("price_web_vnd",)}
        cols = ", ".join(f"{k}=?" for k in fields)
        db.run(f"UPDATE products SET {cols}, updated_at=CURRENT_TIMESTAMP WHERE id=?", (*fields.values(), row["id"]))
        pid = row["id"]
        diff = {}
        if vnd is not None and old_price != vnd:
            diff["price_web_vnd"] = [old_price, vnd]
        if name and old_name and name != old_name:
            diff["name"] = [old_name, name]
        if diff:
            from .catalog import log_change
            log_change(pid, None, "magiclink.vn", "price" if "price_web_vnd" in diff else "info", diff)
    else:
        fields.update(summary_vi=summary, vat=CFG["pricing"]["vat_default"],
                      prod_status="Mới" if is_new else "Đang sản xuất")
        fields = {k: v for k, v in fields.items() if v is not None}
        pid = db.run(f"INSERT INTO products({','.join(fields)}) VALUES({','.join('?' * len(fields))})",
                     list(fields.values()))
    db.reindex_product(pid)
    if not row:
        from .catalog import log_change
        log_change(pid, None, "magiclink.vn", "new", {"price_web_vnd": [None, vnd]} if vnd else {})
    return pid


def run_import(limit: int | None = None) -> str:
    db.init_db()
    _set("Đang đọc danh mục…")
    client = httpx.Client(headers=HEADERS, timeout=40, follow_redirects=True)
    try:
        home = _get(client, BASE + "scripts/prodList.asp?idCategory=1&title=San-pham")
        if not home:
            raise RuntimeError("Không truy cập được magiclink.vn")
        cats = category_links(home)
        cat_ids = sorted(cid for cid in cats if cid != 1)
        by_product: dict[int, dict] = {}
        cat_of: dict[int, list[tuple[int, str]]] = {}
        for i, cid in enumerate([1] + cat_ids, 1):
            _set(f"Đọc danh mục {i}/{len(cat_ids) + 1}: {cats.get(cid, 'Tất cả sản phẩm')}")
            for c in crawl_category(client, cid):
                by_product.setdefault(c["id"], c)
                if cid != 1:
                    cat_of.setdefault(c["id"], []).append((cid, cats[cid]))
        ids = sorted(by_product)[: limit or None]
        total, done, failed = len(ids), 0, []

        def work(pid_web):
            try:
                return _work(pid_web)
            except Exception:  # noqa: BLE001  (một sản phẩm lỗi không làm dừng cả lần đồng bộ)
                return pid_web, None

        def _work(pid_web):
            card = by_product[pid_web]
            url = f"{BASE}scripts/prodView.asp?idproduct={pid_web}"
            html = _get(client, url)
            if not html:
                return pid_web, None
            d = parse_product(html, url)
            if not d["name"]:
                d["name"] = card["name"]
            urls = d["images"] or ([card["image"]] if card["image"] else [])
            if card["image"] and card["image"] not in urls:
                urls.insert(0, card["image"])
            elif card["image"]:  # ảnh đại diện (như trên trang danh sách) đứng đầu
                urls.remove(card["image"])
                urls.insert(0, card["image"])
            local = [n for i, u in enumerate(urls[:8]) if (n := download_image(client, u, pid_web, i))]
            return pid_web, (d, local, card)

        with ThreadPoolExecutor(max_workers=4) as ex:
            for pid_web, res in ex.map(work, ids):
                done += 1
                if not res:
                    failed.append(pid_web)
                    continue
                d, local, card = res
                cats_here = cat_of.get(pid_web) or [(int(i), n) for i, n in d["breadcrumb_cats"]]
                names = [n for _, n in cats_here]
                main = next((n for cid, n in cats_here if cid not in SKIP_CATS), None)
                is_new = any(cid == NEW_CATEGORY_ID for cid, _ in cats_here)
                upsert_product(pid_web, d, main, names, is_new, local, d["price"] or card["price"],
                               f"{BASE}scripts/prodView.asp?idproduct={pid_web}")
                if done % 10 == 0 or done == total:
                    _set(f"Đang nhập sản phẩm {done}/{total}")
        msg = (f"Hoàn tất {timeutil.now().strftime('%d/%m/%Y %H:%M')}: {total - len(failed)}/{total} sản phẩm, "
               f"{len(cat_ids)} danh mục" + (f"; lỗi {len(failed)} (id {failed[:10]})" if failed else ""))
        _set(msg)
        return msg
    except Exception as e:  # noqa: BLE001
        msg = f"Lỗi đồng bộ: {type(e).__name__}: {e}"
        _set(msg)
        return msg
    finally:
        client.close()


def categories_with_counts() -> list[dict]:
    """Danh mục lưu trong kho (dùng cho thanh bên): lấy từ cột categories."""
    counts: dict[str, int] = {}
    for r in db.q("SELECT categories FROM products WHERE categories IS NOT NULL"):
        for c in json.loads(r["categories"] or "[]"):
            counts[c] = counts.get(c, 0) + 1
    return [{"name": k, "count": v} for k, v in counts.items()]


if __name__ == "__main__":
    import sys
    print(run_import(int(sys.argv[1]) if len(sys.argv) > 1 else None))
