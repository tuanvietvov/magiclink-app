"""Đối chiếu tên sản phẩm có xác nhận (Human-in-the-Loop): chỉ khớp 100% mới tự chốt, còn lại bắt buộc chọn mã."""
from fastapi import APIRouter, Depends, Form, HTTPException, Request

from .. import db
from ..config import CFG
from ..services import product_match
from .quotes import SALES, add_products, get_quote

router = APIRouter()


def _cand(p, field):
    return {"id": p["id"], "sku": p["sku"] or "", "name": p["name"] or "", "price_usd": p[field],
            "price_vnd": p["price_web_vnd"]}


@router.post("/quotes/{qid}/match")
def match(qid: int, lines: str = Form(""), user=Depends(SALES)):
    """Nhận nhiều dòng 'tên/mã [x SL]', trả trạng thái từng dòng: exact | ambiguous | none."""
    qt, c = get_quote(qid, user)
    field = "price_" + CFG["pricing"]["customer_type_price"].get(c["type"], "retail")
    rows = []
    for item in product_match.parse_lines(lines):
        r = product_match.resolve(item["text"])
        rows.append({"text": item["text"], "qty": item["qty"], "status": r["status"],
                     "candidates": [_cand(p, field) for p in r["candidates"]]})
    return {"rows": rows, "need_confirm": any(r["status"] != "exact" for r in rows)}


@router.post("/quotes/{qid}/add-matched")
async def add_matched(qid: int, request: Request, user=Depends(SALES)):
    """Thêm các sản phẩm người dùng đã chọn/xác nhận: JSON {items:[{product_id, qty}]}."""
    qt, c = get_quote(qid, user)
    try:
        body = await request.json()
        items = [(int(i["product_id"]), max(1, min(9999, int(i.get("qty", 1))))) for i in body["items"]]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Dữ liệu không hợp lệ")
    added = 0
    for pid, qty in items:
        p = db.one("SELECT id, prod_status FROM products WHERE id=?", (pid,))
        if not p or p["prod_status"] == "Ngừng sản xuất":
            continue
        had = db.one("SELECT qty FROM quote_items WHERE quote_id=? AND product_id=?", (qid, pid))
        add_products(qid, [pid], c)  # giá khóa theo loại khách như luồng thêm sẵn có
        db.run("UPDATE quote_items SET qty=? WHERE quote_id=? AND product_id=?",
               ((had["qty"] if had else 0) + qty, qid, pid))
        added += 1
    return {"added": added}
