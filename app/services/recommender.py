"""Gợi ý sản phẩm ở trang khách hàng: 4 loại, kèm lý do.

Dùng embedding bge-m3 nếu đã tính; nếu chưa có thì so khớp theo từ (không cần Ollama).
"""
import json
import math
import re
from datetime import date

from .. import timeutil
from .. import db

ACCESSORY_RE = re.compile(r"cable|battery|cage|mount|adapter|bracket|handle|power|case|rig|lens|card|ssd|"
                          r"accessor|phu kien|grip|plate|dock|strap|hub", re.I)
KINDS = [("replace", "Thay thế sản phẩm ngừng sản xuất / hết bảo hành"), ("newer", "Đời mới"),
         ("accessory", "Phụ kiện"), ("new", "Sản phẩm mới"), ("also", "Khách hàng khác cùng mua")]
LIMIT = 5


def _years_ago(d) -> float:
    try:
        return max(0.0, (timeutil.today() - date.fromisoformat(str(d)[:10])).days / 365.0)
    except (TypeError, ValueError):
        return 1.0   # không rõ ngày: coi như mua cách đây ~1 năm


def purchase_stats(customer_id: int) -> dict:
    """{product_id: {qty, times, last, weight}} — weight tăng theo số lượng, giảm theo độ cũ (nửa đời 3 năm)."""
    stats = {}
    for r in db.q("SELECT product_id, qty, supplied_date FROM supplied WHERE customer_id=?", (customer_id,)):
        s = stats.setdefault(r["product_id"], {"qty": 0, "times": 0, "last": None, "w": 0.0})
        q = max(1, r["qty"] or 1)
        s["qty"] += q
        s["times"] += 1
        s["w"] += (1 + math.log(q)) * 0.5 ** (_years_ago(r["supplied_date"]) / 3)
        if r["supplied_date"] and (not s["last"] or r["supplied_date"] > s["last"]):
            s["last"] = r["supplied_date"]
    return stats


def _note(st) -> str:
    if not st or (st["qty"] < 2 and st["times"] < 2):
        return ""
    when = f", gần nhất {st['last']}" if st["last"] else ""
    return f" (khách đã mua {st['qty']} cái{when})"


def _tokens(p) -> set:
    return set(re.findall(r"[a-z0-9]+", db.unaccent(" ".join(str(p[k] or "") for k in ("name", "line", "sku")))))


def _vec(p):
    try:
        return json.loads(p["embedding"]) if p["embedding"] else None
    except (TypeError, ValueError):
        return None


def similarity(a, b) -> tuple[float, float]:
    """Trả (điểm, ngưỡng) - ngưỡng phụ thuộc phương pháp."""
    va, vb = _vec(a), _vec(b)
    if va and vb and len(va) == len(vb):
        dot = sum(x * y for x, y in zip(va, vb))
        na, nb = math.sqrt(sum(x * x for x in va)), math.sqrt(sum(y * y for y in vb))
        return (dot / (na * nb) if na and nb else 0.0), 0.55  # bge-m3: liên quan ~0.7, không liên quan ~0.4
    ta, tb = _tokens(a), _tokens(b)
    return (len(ta & tb) / len(ta | tb) if ta | tb else 0.0), 0.08


def _best(cand, supplied):
    best = (-1.0, None, 0.0)
    for s in supplied:
        sc, thr = similarity(cand, s)
        if sc > best[0]:
            best = (sc, s, thr)
    return best


def suggest(customer_id: int) -> dict:
    sup = db.q("SELECT DISTINCT p.* FROM supplied s JOIN products p ON p.id=s.product_id WHERE s.customer_id=?",
               (customer_id,))
    out = {k: [] for k, _ in KINDS}
    if not sup:
        return out
    sup_ids = {p["id"] for p in sup}
    cands = [p for p in db.q("SELECT * FROM products") if p["id"] not in sup_ids]
    used = set()
    stats = purchase_stats(customer_id)
    wmax = max((s["w"] for s in stats.values()), default=1.0) or 1.0
    line_w, total_w = {}, 0.0
    for p in sup:
        w = stats.get(p["id"], {}).get("w", 0.0)
        total_w += w
        if p["line"]:
            line_w[p["line"]] = line_w.get(p["line"], 0.0) + w

    def boost(c, matched=None):
        """Điều chỉnh điểm theo nhu cầu đã học: SP khớp được mua nhiều/gần đây, nhóm hàng khách hay mua."""
        b = 0.7 + 0.3 * (stats.get(matched["id"], {}).get("w", 0.0) / wmax) if matched is not None else 1.0
        if c["line"] and total_w:
            b *= 1 + 0.2 * line_w.get(c["line"], 0.0) / total_w
        return b

    def add(kind, p, reason, score, matched=None):
        if p["id"] in used:
            return
        out[kind].append({"p": p, "reason": reason + (_note(stats.get(matched["id"])) if matched is not None else ""),
                          "score": score * boost(p, matched)})
        used.add(p["id"])

    # 1. thay thế: sản phẩm khách đang dùng đã ngừng sản xuất
    for old in [s for s in sup if s["prod_status"] == "Ngừng sản xuất"]:
        ranked = sorted(((similarity(c, old), c) for c in cands if c["prod_status"] != "Ngừng sản xuất"),
                        key=lambda t: -t[0][0])
        for (sc, thr), c in ranked[:3]:
            if sc >= thr:
                add("replace", c, f"Thay thế {old['sku'] or old['name']} (đã ngừng sản xuất)", sc, old)
    # 2. đời mới: cùng dòng, hiệu lực mới hơn hoặc đánh dấu Mới
    for c in cands:
        for s in sup:
            if c["line"] and c["line"] == s["line"] and c["prod_status"] != "Ngừng sản xuất":
                newer = (c["effective_date"] or "") > (s["effective_date"] or "") or c["prod_status"] == "Mới"
                sc, thr = similarity(c, s)
                if newer and sc >= thr and not ACCESSORY_RE.search(db.unaccent(c["name"] or "")):
                    add("newer", c, f"Cùng dòng {c['line']} với {s['sku'] or s['name']}, "
                                    f"bản mới hơn (hiệu lực {c['effective_date'] or 'gần đây'})", sc, s)
                    break
    # 3. phụ kiện
    for c in cands:
        if c["prod_status"] == "Ngừng sản xuất" or not ACCESSORY_RE.search(db.unaccent(c["name"] or "")):
            continue
        sc, s, thr = _best(c, sup)
        if s is not None and sc >= thr:
            add("accessory", c, f"Phụ kiện phù hợp với {s['sku'] or s['name']}", sc, s)
    # 4. sản phẩm mới
    for c in cands:
        if c["prod_status"] != "Mới":
            continue
        sc, s, thr = _best(c, sup)
        if s is not None and sc >= thr:
            add("new", c, f"Sản phẩm mới, cùng nhóm với {s['sku'] or s['name']}", sc, s)
    # 5. khách khác cùng mua: đồng xuất hiện trong lịch sử mua của các khách hàng khác (chỉ đếm, không lộ tên)
    marks = ",".join("?" * len(sup_ids))
    for r in db.q(f"SELECT s2.product_id pid, COUNT(DISTINCT s2.customer_id) n FROM supplied s1 "
                  f"JOIN supplied s2 ON s2.customer_id=s1.customer_id AND s2.product_id!=s1.product_id "
                  f"WHERE s1.customer_id!=? AND s1.product_id IN ({marks}) AND s2.product_id NOT IN ({marks}) "
                  f"GROUP BY s2.product_id ORDER BY n DESC LIMIT 20", (customer_id, *sup_ids, *sup_ids)):
        c = next((x for x in cands if x["id"] == r["pid"]), None)
        if c and c["prod_status"] != "Ngừng sản xuất":
            add("also", c, f"{r['n']} khách hàng khác đã mua sản phẩm này cùng với sản phẩm khách đang dùng",
                min(1.0, r["n"] / 5))
    for k in out:
        out[k] = sorted(out[k], key=lambda x: -x["score"])[:LIMIT]
    return out
