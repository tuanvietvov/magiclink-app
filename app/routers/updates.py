"""Cập nhật gần đây: sản phẩm nào mới, đổi giá, đổi thông tin, từ nguồn nào."""
import json

from fastapi import APIRouter, Depends, Request

from .. import auth, db
from ..web import render

router = APIRouter()
KINDS = {"new": "Sản phẩm mới", "price": "Đổi giá", "info": "Cập nhật thông tin"}
LABELS = {"name": "Tên", "name_vi": "Tên (VI)", "line": "Dòng", "price_dealer": "Giá đại lý",
          "price_retail": "Giá bán lẻ", "price_project": "Giá dự án", "price_web_vnd": "Giá web (VNĐ)",
          "summary_vi": "Tóm tắt", "short_desc": "Mô tả ngắn", "effective_date": "Hiệu lực"}
PER_PAGE = 100


def fmt(field: str, v):
    if v is None or v == "":
        return "–"
    if field == "price_web_vnd":
        return f"{float(v):,.0f} đ"
    if field.startswith("price_"):
        return f"${float(v):,.2f}"
    s = str(v).replace("\n", " ")
    return s if len(s) <= 70 else s[:67] + "…"


@router.get("/updates")
def updates_page(request: Request, doc: int = 0, kind: str = "", page: int = 1, user=Depends(auth.current_user)):
    where, args = [], []
    if doc:
        where.append("c.document_id=?")
        args.append(doc)
    if kind in KINDS:
        where.append("c.kind=?")
        args.append(kind)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = db.one(f"SELECT count(*) c FROM product_changes c{clause}", args)["c"]
    rows = db.q(f"SELECT c.*, p.name, p.sku, p.image FROM product_changes c JOIN products p ON p.id=c.product_id"
                f"{clause} ORDER BY c.id DESC LIMIT ? OFFSET ?", [*args, PER_PAGE, (max(page, 1) - 1) * PER_PAGE])
    items = []
    for r in rows:
        diff = json.loads(r["diff"] or "{}")
        if user["role"] == "marketing":  # marketing không xem giá đại lý
            diff.pop("price_dealer", None)
        items.append({**dict(r), "changes": [(LABELS.get(f, f), fmt(f, o), fmt(f, n)) for f, (o, n) in diff.items()]})
    counts = {k: db.one("SELECT count(*) c FROM product_changes c" + (clause + " AND" if clause else " WHERE") +
                        " c.kind=?", [*args, k])["c"] for k in KINDS} if not kind else {}
    batches = db.q("SELECT source, document_id, count(*) n, max(created_at) at FROM product_changes "
                   "GROUP BY source, document_id ORDER BY max(id) DESC LIMIT 15")
    return render(request, "updates.html", user, items=items, total=total, kinds=KINDS, kind=kind, doc=doc,
                  counts=counts, batches=batches, page=page, pages=max(1, -(-total // PER_PAGE)))
