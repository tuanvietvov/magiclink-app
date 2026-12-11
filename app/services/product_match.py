"""Đối chiếu tên/mã sản phẩm người dùng nhập với kho: chỉ 'khớp 100%' mới được chốt tự động.

- exact: đúng 1 sản phẩm trùng SKU hoặc trùng tên (không dấu) -> không cần hỏi lại.
- ambiguous: khớp gần đúng hoặc nhiều mã -> bắt buộc người dùng tích chọn đúng mã.
- none: không tìm thấy -> báo để người dùng nhập lại.
Kết hợp tìm chữ không dấu (FTS) và tìm ngữ nghĩa bằng bge-m3 (nếu Ollama embedding đang chạy).
"""
import json
import math
import re

from .. import db

MAX_CAND = 8
SEM_THRESHOLD = 0.55


def _semantic(query: str) -> list[int]:
    try:
        from . import llm
        qv = llm.embed([query])[0]
    except Exception:  # noqa: BLE001  (không có Ollama/embedding: bỏ qua tìm ngữ nghĩa)
        return []
    scored = []
    nq = math.sqrt(sum(x * x for x in qv)) or 1.0
    for p in db.q("SELECT id, embedding FROM products WHERE embedding IS NOT NULL AND prod_status!='Ngừng sản xuất'"):
        try:
            v = json.loads(p["embedding"])
        except (TypeError, ValueError):
            continue
        if len(v) != len(qv):
            continue
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        s = sum(a * b for a, b in zip(qv, v)) / (nq * n)
        if s >= SEM_THRESHOLD:
            scored.append((s, p["id"]))
    return [i for _, i in sorted(scored, reverse=True)[:MAX_CAND]]


def resolve(query: str, semantic: bool = True) -> dict:
    q = (query or "").strip()
    if not q:
        return {"status": "none", "candidates": []}
    live = "AND prod_status!='Ngừng sản xuất'"
    r = db.q(f"SELECT * FROM products WHERE lower(trim(sku))=lower(?) {live}", (q,))
    if len(r) == 1:
        return {"status": "exact", "candidates": [r[0]]}
    key = db.unaccent(q).strip()
    exact = [p for p in db.q(f"SELECT * FROM products WHERE (name LIKE ? OR name_vi LIKE ?) {live} LIMIT 60",
                             (f"%{q[:40]}%",) * 2)
             if key in (db.unaccent(p["name"]).strip(), db.unaccent(p["name_vi"]).strip())]
    if len(exact) == 1:
        return {"status": "exact", "candidates": [exact[0]]}
    ids = list(dict.fromkeys([p["id"] for p in exact] + (db.search_ids(q) or [])))
    if semantic and len(ids) < MAX_CAND:
        ids += [i for i in _semantic(q) if i not in ids]
    if not ids:
        return {"status": "none", "candidates": []}
    rows = db.q(f"SELECT * FROM products WHERE id IN ({','.join('?' * len(ids))}) {live}", ids)
    toks = set(re.findall(r"[a-z0-9]+", key))

    def rank(p):
        sku = db.unaccent(p["sku"] or "")
        name_t = set(re.findall(r"[a-z0-9]+", db.unaccent(p["name"] or "")))
        return (0 if sku.startswith(key) else 1, len(name_t - toks), p["name"] or "")

    rows = sorted(rows, key=rank)[:MAX_CAND]
    return {"status": "ambiguous" if rows else "none", "candidates": rows}


def parse_lines(text: str) -> list[dict]:
    """Mỗi dòng: 'ATEM Mini Pro' hoặc 'ATEM Mini Pro x3' / '... * 3' (số lượng, mặc định 1)."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^(.*?)[\s]*[xX*×;][\s]*(\d{1,4})$", line)
        q, n = (m.group(1).strip(), int(m.group(2))) if m and m.group(1).strip() else (line, 1)
        out.append({"text": q, "qty": max(1, n)})
    return out[:100]
