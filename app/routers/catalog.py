"""Kho sản phẩm: giao diện theo magiclink.vn (lưới thẻ, thanh bên danh mục, trang chi tiết có thư viện ảnh)."""
import json
import math

from fastapi import APIRouter, Depends, Form, Request

from .. import auth, db
from ..services import audit
from ..services import catalog as catsvc
from ..services import magiclink_import
from ..web import flash, redirect, render

router = APIRouter()
PER_PAGE = 24
SORTS = {
    "name": ("Tên A-Z", "name COLLATE NOCASE"),
    "price_asc": ("Giá thấp đến cao", "price_web_vnd IS NULL, price_web_vnd ASC"),
    "price_desc": ("Giá cao đến thấp", "price_web_vnd IS NULL, price_web_vnd DESC"),
    "new": ("Mới cập nhật", "updated_at DESC, id DESC"),
}


def sidebar():
    cats = sorted(magiclink_import.categories_with_counts(), key=lambda c: -c["count"])
    total = db.one("SELECT count(*) c FROM products")["c"]
    brands = [r["brand"] for r in db.q("SELECT DISTINCT brand FROM products WHERE brand IS NOT NULL ORDER BY brand")]
    return cats, total, brands


@router.get("/catalog")
def catalog_page(request: Request, q: str = "", cat: str = "", status: str = "", view: str = "grid",
                 sort: str = "name", page: int = 1, user=Depends(auth.current_user)):
    where, args = [], []
    ids = db.search_ids(q) if q.strip() else None
    if ids is not None:
        where.append(f"id IN ({','.join('?' * len(ids)) or 'NULL'})")
        args += ids
    if cat == "__new__":
        where.append("prod_status='Mới'")
    elif cat:
        where.append("(categories LIKE ? OR line=?)")
        args += [f'%{json.dumps(cat, ensure_ascii=False)}%', cat]
    if status:
        where.append("prod_status=?")
        args.append(status)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = db.one(f"SELECT count(*) c FROM products{clause}", args)["c"]
    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(1, page), pages)
    order = SORTS.get(sort, SORTS["name"])[1]
    per = total if view == "table" else PER_PAGE
    products = db.q(f"SELECT * FROM products{clause} ORDER BY {order} LIMIT ? OFFSET ?",
                    [*args, max(per, 1), 0 if view == "table" else (page - 1) * PER_PAGE])
    cats, n_all, brands = sidebar()
    n_new = db.one("SELECT count(*) c FROM products WHERE prod_status='Mới'")["c"]
    base = {"q": q, "cat": cat, "status": status, "view": view, "sort": sort}
    qs = lambda **kw: "&".join(f"{k}={v}" for k, v in {**base, **kw}.items() if v not in ("", None))  # noqa: E731
    return render(request, "catalog.html", user, products=products, cats=cats, n_all=n_all, n_new=n_new,
                  brands=brands, q=q, cat=cat, status=status, view=view, sort=sort, sorts=SORTS, page=page,
                  pages=pages, total=total, qs=qs, statuses=catsvc.PROD_STATUSES,
                  title=("Sản phẩm mới" if cat == "__new__" else cat or "Tất cả sản phẩm"))


@router.get("/catalog/{pid}")
def product_page(pid: int, request: Request, user=Depends(auth.current_user)):
    p = db.one("SELECT * FROM products WHERE id=?", (pid,))
    if not p:
        flash(request, "Không tìm thấy sản phẩm", "err")
        return redirect("/catalog")
    hist = db.q("SELECT * FROM price_history WHERE product_id=? ORDER BY id DESC", (pid,))
    if auth.can_see_dealer_price(user):  # Audit: ai xem giá sản phẩm nào
        audit.log(request, user, "view_price", p["sku"] or f"#{pid}")
    images = json.loads(p["images"]) if p["images"] else ([p["image"]] if p["image"] else [])
    cats, n_all, brands = sidebar()
    return render(request, "product.html", user, p=p, hist=hist, statuses=catsvc.PROD_STATUSES, images=images,
                  pcats=json.loads(p["categories"]) if p["categories"] else [],
                  specs=[s for s in (p["summary_vi"] or "").split("\n") if s.strip()],
                  cats=cats, n_all=n_all, n_new=db.one("SELECT count(*) c FROM products WHERE prod_status='Mới'")["c"],
                  brands=brands)


@router.post("/catalog/{pid}/edit")
def product_edit(pid: int, request: Request, prod_status: str = Form(...), vat: float = Form(...),
                 user=Depends(auth.require("director"))):
    if prod_status not in catsvc.PROD_STATUSES:
        prod_status = "Đang sản xuất"
    db.run("UPDATE products SET prod_status=?, vat=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
           (prod_status, vat, pid))
    flash(request, "Đã cập nhật")
    return redirect(f"/catalog/{pid}")
