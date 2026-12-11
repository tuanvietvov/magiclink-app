"""Đối chiếu bảng giá bán lẻ (PDF: tên / Order Code / giá VNĐ đã gồm VAT) với CSDL và sửa giá bán lẻ cho đúng.

Chạy thử (không ghi):   python -m scripts.reconcile_retail_pdf <file.pdf>
Ghi thật:               python -m scripts.reconcile_retail_pdf <file.pdf> --apply

Quy tắc: chỉ khớp theo Order Code đúng 100%; price_retail = giá PDF; price_dealer/price_project của sản phẩm đó bị xóa
(file bảng giá bán lẻ không có hai loại giá này). Sản phẩm không có trong PDF không bị đụng tới.
Trước khi ghi tự chụp snapshot 'catalog' (khôi phục ở trang Giám sát > Snapshot).
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fitz  # noqa: E402

from app import db  # noqa: E402
from app.services import catalog, snapshot  # noqa: E402

PRICE = re.compile(r"^\d{1,3}(\.\d{3})+$")


def parse(pdf_path: str) -> dict:
    lines = [ln.strip() for pg in fitz.open(pdf_path) for ln in pg.get_text().split("\n") if ln.strip()]
    out, i = {}, 0
    while i < len(lines) - 2:
        if PRICE.match(lines[i + 2]) and not PRICE.match(lines[i + 1]):
            out[lines[i + 1]] = (lines[i], int(lines[i + 2].replace(".", "")))
            i += 3
        else:
            i += 1
    return out


def main(pdf_path: str, apply: bool):
    pdf = parse(pdf_path)
    doc = db.one("SELECT id FROM documents WHERE filename LIKE '%ban le%' OR filename LIKE '%ban_le%' ORDER BY id LIMIT 1")
    doc_id = doc["id"] if doc else None
    changes, missing = [], []
    for sku, (name, price) in pdf.items():
        p = db.one("SELECT * FROM products WHERE sku=?", (sku,))
        if not p:
            missing.append(sku)
            continue
        old = {f: p[f] for f in catalog.PRICE_FIELDS}
        new = {"price_dealer": None, "price_retail": float(price), "price_project": None}
        if old != new:
            changes.append((p, old, new))
    print(f"PDF: {len(pdf)} dòng · cần sửa: {len(changes)} · không có trong CSDL (bỏ qua): {len(missing)} {missing}")
    if not apply:
        print("Chạy lại với --apply để ghi.")
        return
    sid = snapshot.take("catalog", f"Trước khi sửa giá bán lẻ theo PDF ({len(changes)} sản phẩm)")
    print(f"Đã chụp snapshot #{sid}")
    for p, old, new in changes:
        db.run("UPDATE products SET price_dealer=NULL, price_retail=?, price_project=NULL, updated_at=CURRENT_TIMESTAMP "
               "WHERE id=?", (new["price_retail"], p["id"]))
        diff = {f: [old[f], new[f]] for f in new if old[f] != new[f]}
        catalog.log_change(p["id"], doc_id, "Sửa giá theo bảng giá bán lẻ PDF", "price", diff)
        db.run("INSERT INTO price_history(product_id,price_dealer,price_retail,price_project,effective_date,document_id) "
               "VALUES(?,?,?,?,?,?)", (p["id"], None, new["price_retail"], None, "2026-10-20", doc_id))
    print(f"Đã sửa {len(changes)} sản phẩm")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--apply"]
    if len(args) != 1:
        sys.exit(__doc__)
    main(args[0], "--apply" in sys.argv)
