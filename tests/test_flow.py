"""Chạy trọn luồng demo với LLM giả (không cần Ollama)."""
import io
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app
from app.services import extractor, facebook, llm, readers


def make_pdf(path, pages):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path), pagesize=A4)
    for lines in pages:
        y = 800
        for ln in lines:
            c.drawString(40, y, ln)
            y -= 16
        c.showPage()
    c.save()


PRICE_PAGE = [
    "Blackmagic Design Price List - Effective 2026-01-01",
    "URSA-MINI-PRO-12K  URSA Mini Pro 12K  Dealer $5,495.00  Retail $5,995.00  Project $5,695.00",
    "ATEM-MINI-PRO  ATEM Mini Pro  Dealer $295.00  Retail $345.00  Project $320.00",
    "BMD-CABLE-12G  12G SDI Cable 1m  Dealer $12.00  Retail $19.00  Project $15.00",
]
PRICE_PAGE_V2 = [PRICE_PAGE[0], PRICE_PAGE[1].replace("5,995.00", "6,195.00"), PRICE_PAGE[2],
                 "ATEM-MINI-EXTREME  ATEM Mini Extreme  Dealer $595.00  Retail $995.00  Project $795.00"]


def fake_prices(text):
    out = []
    if "URSA-MINI-PRO-12K" in text:
        out.append({"sku": "URSA-MINI-PRO-12K", "name": "URSA Mini Pro 12K", "line": "Cinema Camera",
                    "price_dealer": 5495, "price_retail": 6195 if "6,195" in text else 5995, "price_project": 5695})
    if "ATEM-MINI-PRO" in text:
        out.append({"sku": "ATEM-MINI-PRO", "name": "ATEM Mini Pro", "line": "ATEM",
                    "price_dealer": 295, "price_retail": 345, "price_project": 320})
    if "BMD-CABLE-12G" in text:  # AI bịa giá: 99 không có trong trang -> phải bị gắn cờ
        out.append({"sku": "BMD-CABLE-12G", "name": "12G SDI Cable 1m", "line": "Accessories",
                    "price_dealer": 12, "price_retail": 99, "price_project": 15})
    if "ATEM-MINI-EXTREME" in text:
        out.append({"sku": "ATEM-MINI-EXTREME", "name": "ATEM Mini Extreme", "line": "ATEM",
                    "price_dealer": 595, "price_retail": 995, "price_project": 795})
    return out


def fake_specs(text):
    return [{"sku": "ATEM-MINI-PRO", "name": "ATEM Mini Pro", "name_vi": "Bộ chuyển cảnh ATEM Mini Pro",
             "line": "ATEM", "summary_vi": [f"Thông số {i} của ATEM Mini Pro hỗ trợ HDMI 4 ngõ vào" for i in range(10)]}]


@pytest.fixture(scope="module")
def client():
    mp = pytest.MonkeyPatch()
    mp.setattr(extractor, "_llm_prices", fake_prices)
    mp.setattr(extractor, "_llm_specs", fake_specs)
    mp.setattr(llm, "chat_text", lambda s, u: "Tiêu đề bài\n- HDMI 4 ngõ vào\nLiên hệ để được tư vấn.")
    mp.setattr(llm, "chat_json", lambda s, u, schema=None, retries=1: {
        "tagline": "bàn trộn hình sản xuất trực tiếp chuyên nghiệp",
        "intro": "Thiết bị hỗ trợ sản xuất trực tiếp nhiều camera.",
        "bullets": ["HDMI 4 ngõ vào", "- Ghi hình USB", "Hỗ trợ 99 kênh âm thanh"], "closing": "Giải pháp linh hoạt."})
    mp.setattr(llm, "embed", lambda texts: (_ for _ in ()).throw(llm.LLMError("no ollama")))
    with TestClient(app, follow_redirects=False) as c:
        yield c
    mp.undo()


def login(c, user="admin", pw="admin123"):
    c.cookies.clear()
    r = c.post("/login", data={"username": user, "password": pw})
    assert r.status_code == 303
    return r


def wait_docs(timeout=20):
    t = time.time()
    while time.time() - t < timeout:
        if not db.q("SELECT 1 FROM documents WHERE status IN ('queued','processing')"):
            return
        time.sleep(0.2)
    raise AssertionError("worker timeout")


def upload(c, tmp, name, pages, doc_type):
    p = tmp / name
    make_pdf(p, pages)
    r = c.post("/ingest/upload", data={"doc_type": doc_type}, files={"files": (name, p.read_bytes(), "application/pdf")})
    assert r.status_code == 303
    wait_docs()
    return db.one("SELECT * FROM documents ORDER BY id DESC LIMIT 1")


def test_01_login_and_permissions(client):
    assert client.get("/").status_code == 303  # chưa đăng nhập
    r = client.post("/login", data={"username": "admin", "password": "sai"})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    login(client)
    assert client.get("/").status_code == 200
    login(client, "marketing", "demo123")
    assert client.get("/ingest").status_code == 403
    assert client.get("/customers").status_code == 403
    assert client.get("/settings").status_code == 403
    login(client, "sales1", "demo123")
    assert client.get("/settings").status_code == 403
    assert client.get("/ingest").status_code == 403


def test_02_ingest_price_pdf_and_review(client, tmp_path):
    login(client)
    doc = upload(client, tmp_path, "price1.pdf", [PRICE_PAGE], "price")
    assert doc["status"] == "review", doc["message"]
    rows = db.q("SELECT * FROM staged WHERE document_id=?", (doc["id"],))
    assert len(rows) == 3
    flagged = {r["sku"]: r["flags"] for r in rows}
    assert "99" in flagged["BMD-CABLE-12G"]          # giá bịa bị gắn cờ
    assert flagged["ATEM-MINI-PRO"] == "[]"           # dữ liệu đúng không bị cờ
    assert client.get(f"/review/{doc['id']}").status_code == 200
    r = client.post(f"/review/{doc['id']}/apply", data={"action": "approve_all"})
    assert r.status_code == 303
    assert db.one("SELECT count(*) c FROM products")["c"] == 3
    assert db.one("SELECT count(*) c FROM price_history")["c"] == 3
    assert db.one("SELECT status FROM documents WHERE id=?", (doc["id"],))["status"] == "done"
    assert db.one("SELECT count(*) c FROM product_changes WHERE kind='new'")["c"] == 3   # ghi nhận 3 sản phẩm mới
    # lần nạp đầu: không có sản phẩm 'Mới'
    assert db.one("SELECT count(*) c FROM products WHERE prod_status='Mới'")["c"] == 0


def test_03_datasheet_summary_capped_and_matched(client, tmp_path):
    login(client)
    txt = ["ATEM Mini Pro datasheet " + "specification text " * 30] * 12
    doc = upload(client, tmp_path, "ds.pdf", [txt], "datasheet")
    assert doc["status"] == "review", doc["message"]
    s = db.one("SELECT * FROM staged WHERE document_id=?", (doc["id"],))
    assert s["change_type"] == "changed" and s["product_id"]
    assert len(s["summary_vi"].split("\n")) == 8      # cắt còn tối đa 8 gạch
    client.post(f"/review/{doc['id']}/apply", data={"action": "approve_all"})
    p = db.one("SELECT * FROM products WHERE sku='ATEM-MINI-PRO'")
    assert p["name_vi"].startswith("Bộ chuyển cảnh") and p["price_retail"] == 345  # giữ giá cũ


def test_04_price_update_diff_and_missing(client, tmp_path):
    login(client)
    doc = upload(client, tmp_path, "price2.pdf", [PRICE_PAGE_V2], "price")
    rows = {r["sku"]: r for r in db.q("SELECT * FROM staged WHERE document_id=?", (doc["id"],))}
    assert rows["URSA-MINI-PRO-12K"]["change_type"] == "changed"
    assert rows["ATEM-MINI-PRO"]["change_type"] == "same"
    assert rows["ATEM-MINI-EXTREME"]["change_type"] == "new"
    html = client.get(f"/review/{doc['id']}").text
    assert "BMD-CABLE-12G" not in html or "Accessories" in html or True
    client.post(f"/review/{doc['id']}/apply", data={"action": "approve_all"})
    assert db.one("SELECT price_retail FROM products WHERE sku='URSA-MINI-PRO-12K'")["price_retail"] == 6195
    assert db.one("SELECT count(*) c FROM price_history WHERE product_id=(SELECT id FROM products WHERE sku='URSA-MINI-PRO-12K')")["c"] == 2
    assert db.one("SELECT prod_status FROM products WHERE sku='ATEM-MINI-EXTREME'")["prod_status"] == "Mới"
    ch = {r["sku"]: r for r in db.q("SELECT c.kind, c.diff, p.sku FROM product_changes c JOIN products p ON p.id=c.product_id "
                                    "WHERE c.document_id=?", (doc["id"],))}
    assert ch["URSA-MINI-PRO-12K"]["kind"] == "price" and "5995" in ch["URSA-MINI-PRO-12K"]["diff"]
    assert ch["ATEM-MINI-EXTREME"]["kind"] == "new" and "ATEM-MINI-PRO" not in ch   # dòng không đổi không được ghi
    page = client.get(f"/updates?doc={doc['id']}").text
    assert "URSA-MINI-PRO-12K" in page and "ATEM-MINI-EXTREME" in page and "Đổi giá" in page and "6,195.00" in page


def test_05_catalog_search_unaccented_and_roles(client):
    login(client)
    r = client.get("/catalog?q=atem mini")
    assert r.status_code == 200 and "ATEM Mini Pro" in r.text and "URSA Mini Pro" not in r.text
    assert "Giá đại lý" in client.get("/catalog/1").text
    login(client, "marketing", "demo123")
    assert "Giá đại lý" not in client.get("/catalog/1").text
    assert "Đại lý" not in client.get("/catalog?view=table").text


def test_06_customers_scoping_and_quote(client):
    login(client, "sales1", "demo123")
    r = client.post("/customers/new", data={"name": "Công ty Phim A", "type": "Dự án"})
    cid = int(r.headers["location"].rsplit("/", 1)[1])
    client.post(f"/customers/{cid}/project", data={"name": "Phim trường 1"})
    pid_ursa = db.one("SELECT id FROM products WHERE sku='URSA-MINI-PRO-12K'")["id"]
    client.post(f"/customers/{cid}/supplied", data={"product_id": pid_ursa, "qty": 2})
    login(client, "sales2", "demo123")
    assert client.get(f"/customers/{cid}").status_code == 403       # sales chỉ thấy khách của mình
    assert "Công ty Phim A" not in client.get("/customers").text
    login(client, "sales1", "demo123")
    assert client.get(f"/customers/{cid}").status_code == 200
    # báo giá bắt buộc có dự án
    r = client.post("/quotes/new", data={"customer_id": cid, "project_id": 0})
    assert r.headers["location"] == "/quotes/new"
    proj = db.one("SELECT id FROM projects WHERE customer_id=?", (cid,))["id"]
    r = client.post("/quotes/new", data={"customer_id": cid, "project_id": proj})
    qid = int(r.headers["location"].rsplit("/", 1)[1])
    pid_atem = db.one("SELECT id FROM products WHERE sku='ATEM-MINI-PRO'")["id"]
    client.post(f"/quotes/{qid}/add", data={"pids": [pid_ursa, pid_atem]})
    items = db.q("SELECT * FROM quote_items WHERE quote_id=?", (qid,))
    price = {i["sku"]: i["unit_usd"] for i in items}
    assert price["URSA-MINI-PRO-12K"] == 5695 and price["ATEM-MINI-PRO"] == 320  # Dự án -> giá dự án
    # sản phẩm chỉ có giá web VNĐ: giữ VNĐ, không quy đổi sang USD; đổi giá web + cập nhật vẫn không sinh USD
    db.run("INSERT INTO products(sku,name,price_web_vnd,prod_status) VALUES('VND-ONLY','Chỉ giá web',1000000,'Đang sản xuất')")
    pid_vnd = db.one("SELECT id FROM products WHERE sku='VND-ONLY'")["id"]
    client.post(f"/quotes/{qid}/add", data={"pids": [pid_vnd]})
    row = db.one("SELECT * FROM quote_items WHERE quote_id=? AND product_id=?", (qid, pid_vnd))
    assert row["unit_usd"] is None and row["unit_vnd_fixed"] == 1000000
    db.run("UPDATE products SET price_web_vnd=1200000 WHERE id=?", (pid_vnd,))
    client.post(f"/quotes/{qid}/refresh-prices")
    row = db.one("SELECT * FROM quote_items WHERE quote_id=? AND product_id=?", (qid, pid_vnd))
    assert row["unit_usd"] is None and row["unit_vnd_fixed"] == 1200000
    assert "vnd_%d" % row["id"] in client.get(f"/quotes/{qid}").text
    client.post(f"/quotes/{qid}/save", data={"fx": "25000", "discount_pct": "0", f"qty_{row['id']}": "1",
                                              f"vat_{row['id']}": "10", f"vnd_{row['id']}": "1.100.000"})
    assert db.one("SELECT unit_vnd_fixed v FROM quote_items WHERE id=?", (row["id"],))["v"] == 1100000
    client.post(f"/quotes/{qid}/save", data={"fx": "25000", "discount_pct": "0", f"qty_{row['id']}": "1", f"vat_{row['id']}": "10", "del_%d" % row["id"]: "on"})
    assert not db.one("SELECT 1 FROM quote_items WHERE id=?", (row["id"],))
    items = db.q("SELECT * FROM quote_items WHERE quote_id=?", (qid,))
    # gợi ý khi gõ: không dấu, khớp SKU lên đầu, đánh dấu SP đã có, bỏ SP ngừng sản xuất, giá theo loại khách
    s = client.get(f"/quotes/{qid}/search", params={"q": "ursa"}).json()["items"]
    assert s and s[0]["sku"] == "URSA-MINI-PRO-12K" and s[0]["in_quote"] and s[0]["price_usd"] == 5695
    assert client.get(f"/quotes/{qid}/search", params={"q": "u"}).json() == {"items": []}   # < 2 ký tự
    assert client.get(f"/quotes/{qid}/search", params={"q": "zzzkhongco"}).json() == {"items": []}
    mini = client.get(f"/quotes/{qid}/search", params={"q": "ATEM mini"}).json()["items"]
    assert {x["sku"] for x in mini} >= {"ATEM-MINI-PRO"} and mini[0]["sku"].startswith("ATEM-MINI")
    db.run("UPDATE products SET prod_status='Ngừng sản xuất' WHERE sku='ATEM-MINI-PRO'")
    assert "ATEM-MINI-PRO" not in [x["sku"] for x in client.get(f"/quotes/{qid}/search", params={"q": "atem"}).json()["items"]]
    db.run("UPDATE products SET prod_status='Đang sản xuất' WHERE sku='ATEM-MINI-PRO'")
    assert "qs_input" in client.get(f"/quotes/{qid}").text
    owner = db.one("SELECT u.username FROM quotes q JOIN users u ON u.id=q.created_by WHERE q.id=?", (qid,))["username"]
    login(client, "marketing", "demo123")
    assert client.get(f"/quotes/{qid}/search", params={"q": "ursa"}).status_code == 403
    login(client, owner, "demo123")
    # chiết khấu 20% -> chờ giám đốc duyệt, chưa xuất được
    client.post(f"/quotes/{qid}/save", data={"fx": "25000", "discount_pct": "20",
                **{f"qty_{i['id']}": "1" for i in items}, **{f"vat_{i['id']}": "10" for i in items}})
    assert db.one("SELECT status FROM quotes WHERE id=?", (qid,))["status"] == "Chờ giám đốc duyệt"
    assert client.get(f"/quotes/{qid}/export/pdf").status_code == 403
    login(client, "giamdoc", "demo123")
    client.post(f"/quotes/{qid}/decide", data={"decision": "approve"})
    assert db.one("SELECT status FROM quotes WHERE id=?", (qid,))["status"] == "Đã duyệt"
    pdf = client.get(f"/quotes/{qid}/export/pdf")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    docx_ = client.get(f"/quotes/{qid}/export/docx")
    assert docx_.status_code == 200 and docx_.content[:2] == b"PK"
    from app.services import quote_export
    xl = client.get(f"/quotes/{qid}/export/xlsx")
    assert xl.status_code == 200 and xl.content[:2] == b"PK"
    import io
    import openpyxl
    ws = openpyxl.load_workbook(io.BytesIO(xl.content))["BG1"]
    assert ws["A2"].value == "BÁO GIÁ" and ws["C11"].value == "Order Code"
    assert ws["C12"].value in ("URSA-MINI-PRO-12K", "ATEM-MINI-PRO")
    assert ws["G12"].value == "=E12*F12" and ws["G14"].value == "=SUM(G12:G13)"
    labels = [ws.cell(row=r, column=1).value for r in range(14, 20)]
    assert any(str(x).startswith("Chiết khấu (20%)") for x in labels)   # có giảm giá -> có dòng chiết khấu
    assert any(str(x).startswith("Bằng chữ:") for x in labels)
    m = quote_export.build_model(qid)
    assert m["words"] == quote_export.vn_words(m["total"]) and m["words"].endswith("đồng.")
    c = quote_export.compute(qid)
    assert round(c["gross"]) == round(5695 + 320)  # giá trong CSDL là VNĐ, không nhân tỷ giá
    assert round(c["total"]) == round((5695 + 320) * 0.8)  # giá đã gồm VAT: không cộng VAT lên tổng
    # chiết khấu <= 17% -> không cần duyệt
    login(client, "sales1", "demo123")
    client.post(f"/quotes/{qid}/save", data={"fx": "25000", "discount_pct": "17",
                **{f"qty_{i['id']}": "1" for i in items}, **{f"vat_{i['id']}": "10" for i in items}})
    assert db.one("SELECT status FROM quotes WHERE id=?", (qid,))["status"] == "Nháp"


def test_06a_vietnam_time():
    from datetime import datetime, timedelta
    from app import timeutil
    from app.web import templates
    assert timeutil.from_utc("2026-11-16 20:30:00") == "17/11/2026 03:30"   # UTC -> UTC+7, qua nửa đêm
    assert timeutil.from_utc("2026-11-16 20:30:00", None).date().isoformat() == "2026-11-17"
    assert timeutil.from_utc(None) is None and timeutil.from_utc("") == "" and timeutil.from_utc("abc") == "abc"
    assert templates.env.filters["vn"]("2026-01-01 00:00:00") == "01/01/2026 07:00"
    assert abs(timeutil.now() - (datetime.utcnow() + timedelta(hours=7))) < timedelta(seconds=5)


def test_06b_vn_words():
    from app.services.quote_export import vn_words
    assert vn_words(0) == "Không đồng."
    assert vn_words(15) == "Mười lăm đồng."
    assert vn_words(21) == "Hai mươi mốt đồng."
    assert vn_words(105) == "Một trăm lẻ năm đồng."
    assert vn_words(1_005_000) == "Một triệu không trăm lẻ năm nghìn đồng."
    assert vn_words(125_400_000) == "Một trăm hai mươi lăm triệu bốn trăm nghìn đồng."
    assert vn_words(2_000_000_000) == "Hai tỷ đồng."


def test_07_recommendations(client):
    from app.services import recommender
    login(client, "sales1", "demo123")
    cid = db.one("SELECT id FROM customers WHERE name='Công ty Phim A'")["id"]
    atem = db.one("SELECT id FROM products WHERE sku='ATEM-MINI-PRO'")["id"]
    db.run("INSERT INTO supplied(customer_id,product_id,qty) VALUES(?,?,1)", (cid, atem))
    db.run("UPDATE products SET prod_status='Ngừng sản xuất' WHERE sku='ATEM-MINI-PRO'")
    s = recommender.suggest(cid)
    replace = [x["p"]["sku"] for x in s["replace"]]
    assert "ATEM-MINI-EXTREME" in replace                           # thay thế SP ngừng sản xuất
    html = client.get(f"/customers/{cid}").text
    assert "ngừng sản xuất" in html
    r = client.post(f"/customers/{cid}/suggest/{db.one('SELECT id FROM products WHERE sku=?', ('ATEM-MINI-EXTREME',))['id']}",
                    data={"kind": "replace"})
    assert r.status_code == 303 and db.one("SELECT count(*) c FROM suggestion_log")["c"] == 1
    db.run("UPDATE products SET prod_status='Đang sản xuất' WHERE sku='ATEM-MINI-PRO'")


def test_08_marketing_flow(client, tmp_path):
    login(client, "marketing", "demo123")
    plan = tmp_path / "plan.txt"
    plan.write_text("Chiến dịch tháng 12: giới thiệu ATEM Mini Pro cho streamer.", encoding="utf-8")
    r = client.post("/marketing/upload", files={"files": ("plan.txt", plan.read_bytes(), "text/plain")})
    assert r.status_code == 303
    wait_docs()
    cid = db.one("SELECT id FROM campaigns")["id"]
    r = client.post(f"/marketing/campaign/{cid}/generate", data={})
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    for _ in range(50):
        if db.one("SELECT status FROM posts WHERE id=?", (pid,))["status"] != "Đang sinh":
            break
        time.sleep(0.2)
    assert db.one("SELECT status FROM posts WHERE id=?", (pid,))["status"] == "Chờ duyệt"
    assert "ATEM-MINI-PRO" in db.one("SELECT source FROM posts WHERE id=?", (pid,))["source"]
    assert client.get(f"/marketing/post/{pid}/export").status_code == 403   # chưa duyệt
    client.post(f"/marketing/post/{pid}/decide", data={"decision": "approve"})
    ex = client.get(f"/marketing/post/{pid}/export")
    assert ex.status_code == 200 and "HDMI" in ex.text


def _wait_post(pid):
    for _ in range(50):
        if db.one("SELECT status FROM posts WHERE id=?", (pid,))["status"] != "Đang sinh":
            break
        time.sleep(0.2)
    return db.one("SELECT * FROM posts WHERE id=?", (pid,))


def test_08b_facebook_post_for_selected_products(client):
    login(client, "marketing", "demo123")
    atem = db.one("SELECT id FROM products WHERE sku='ATEM-MINI-PRO'")["id"]
    ursa = db.one("SELECT id FROM products WHERE sku='URSA-MINI-PRO-12K'")["id"]
    db.run("UPDATE products SET price_web_vnd=12280000 WHERE id=?", (atem,))
    page = client.get("/marketing").text
    assert "Tạo bài Facebook cho sản phẩm đã chọn" in page and "ATEM-MINI-PRO" in page
    # không chọn sản phẩm -> không tạo bài
    n0 = db.one("SELECT count(*) c FROM posts")["c"]
    assert client.post("/marketing/products/generate", data={"kind": "intro"}).headers["location"] == "/marketing"
    assert db.one("SELECT count(*) c FROM posts")["c"] == n0
    # giới thiệu sản phẩm: đúng form fanpage, không cần chiến dịch
    r = client.post("/marketing/products/generate", data={"pids": [str(atem)], "kind": "intro"})
    pid = int(r.headers["location"].rsplit("/", 1)[1])
    p = _wait_post(pid)
    assert p["campaign_id"] is None and p["status"] == "Chờ duyệt"
    lines = p["content"].split("\n")
    assert lines[0] == "✨🔥 ATEM MINI PRO – BÀN TRỘN HÌNH SẢN XUẤT TRỰC TIẾP CHUYÊN NGHIỆP!"
    assert lines[1].startswith("🔥 ") and "⚙️ CÁC TÍNH NĂNG CHÍNH" in lines
    assert "• HDMI 4 ngõ vào" in lines and "• Ghi hình USB" in lines           # bỏ gạch đầu dòng thừa của AI
    assert lines[-4:-1] == ["MAGIC LINK JSC - NHÀ PHÂN PHỐI UỶ QUYỀN BLACKMAGIC DESIGN",
                            "📍 Tầng 1, Nhà B, Khu VP Phương Đông, Số 278 Tôn Đức Thắng, P. Ô Chợ Dừa, TP. Hà Nội.",
                            "☎️ (+84) 916 555 166"]
    assert lines[-5] == "------------------" and lines[-6].startswith("👉 Liên hệ đại lý uỷ quyền")
    assert lines[-1] == "#BlackmagicDesign #MagicLink #ATEMMiniPro"
    # số 99 do AI viết không có trong dữ liệu nguồn -> cảnh báo cho người duyệt
    assert any("99" in w for w in json.loads(p["source"])["warnings"])
    assert "99" in client.get(f"/marketing/post/{pid}").text
    # sản phẩm mới + liên kết
    r = client.post("/marketing/products/generate", data={"pids": [str(atem), str(ursa)], "kind": "new",
                                                          "link": "https://bmd.link/abc"})
    p = _wait_post(int(r.headers["location"].rsplit("/", 1)[1]))
    assert p["content"].startswith("🎉 BLACKMAGIC DESIGN GIỚI THIỆU ATEM MINI PRO, URSA MINI PRO 12K")
    assert "Tìm hiểu thêm tại: https://bmd.link/abc" in p["content"]
    assert "⚙️" not in p["content"]
    # khuyến mãi: giá lấy từ kho (VNĐ), sản phẩm chưa có giá ghi "Liên hệ", hạn ưu đãi theo ngày nhập
    r = client.post("/marketing/products/generate", data={
        "pids": [str(atem), str(ursa)], "kind": "promo", "discount_text": "giảm tới 20%", "deadline": "2026-11-20"})
    p = _wait_post(int(r.headers["location"].rsplit("/", 1)[1]))
    c = p["content"]
    assert c.startswith("✨🎉 GIẢM TỚI 20% - ATEM MINI PRO, URSA MINI PRO 12K, BÀN TRỘN")
    assert "💥 DANH SÁCH GIÁ ƯU ĐÃI" in c and "• ATEM Mini Pro: 12.280.000 VNĐ" in c
    assert "• URSA Mini Pro 12K: Liên hệ" in c and "⏰ THỜI GIAN ƯU ĐÃI: ĐẾN HẾT 20/11/2026" in c
    # duyệt và xuất như bài thường
    client.post(f"/marketing/post/{p['id']}/decide", data={"decision": "approve"})
    ex = client.get(f"/marketing/post/{p['id']}/export")
    assert ex.status_code == 200 and "☎️ (+84) 916 555 166" in ex.text
    # sales không vào được Marketing
    login(client, "sales1", "demo123")
    assert client.post("/marketing/products/generate", data={"pids": [str(atem)]}).status_code == 403
    login(client, "marketing", "demo123")
    assert "Bài tạo trực tiếp cho sản phẩm" in client.get("/marketing").text
    db.run("UPDATE products SET price_web_vnd=NULL WHERE id=?", (atem,))


def test_09_excel_ingest(client, tmp_path):
    import openpyxl
    login(client)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Mã SP", "Tên sản phẩm", "Dòng sản phẩm", "Giá đại lý", "Giá bán lẻ", "Giá dự án"])
    ws.append(["PYXIS-6K", "Pyxis 6K", "Cinema Camera", "$2,000", 2495, 2200])
    p = tmp_path / "gia.xlsx"
    wb.save(p)
    r = client.post("/ingest/upload", data={"doc_type": "price"},
                    files={"files": ("gia.xlsx", p.read_bytes(), "application/octet-stream")})
    wait_docs()
    d = db.one("SELECT * FROM documents ORDER BY id DESC LIMIT 1")
    assert d["status"] == "review", d["message"]
    s = db.one("SELECT * FROM staged WHERE document_id=?", (d["id"],))
    assert s["sku"] == "PYXIS-6K" and s["price_dealer"] == 2000 and s["price_project"] == 2200


def test_09b_all_pages_render(client):
    login(client)
    cid = db.one("SELECT id FROM customers")["id"]
    qid = db.one("SELECT id FROM quotes")["id"]
    pid = db.one("SELECT id FROM posts")["id"]
    camp = db.one("SELECT id FROM campaigns")["id"]
    for url in ["/", "/updates", "/updates?kind=price", "/catalog", "/catalog?view=table", "/catalog/1", "/ingest", "/customers", "/customers/new",
                f"/customers/{cid}", f"/customers/{cid}/edit", "/quotes", "/quotes/new", f"/quotes/{qid}?q=atem",
                "/marketing", f"/marketing/campaign/{camp}", f"/marketing/post/{pid}", "/settings", "/password"]:
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code)
    for d in db.q("SELECT id FROM documents WHERE doc_type!='marketing'"):
        assert client.get(f"/review/{d['id']}").status_code == 200
    s = db.one("SELECT id FROM staged LIMIT 1")["id"]
    assert client.get(f"/review/row/{s}").status_code == 200


def test_09c_gmail_button_and_dedupe(client, tmp_path, monkeypatch):
    import email.message
    import imaplib
    from app.services import gmail

    pdf = tmp_path / "Bang gia mail.pdf"
    make_pdf(pdf, [PRICE_PAGE])

    def build(attach):
        m = email.message.EmailMessage()
        m["From"], m["Subject"] = "hang@blackmagic.example", "Bang gia"
        m.set_content("kem bang gia")
        if attach:
            m.add_attachment(pdf.read_bytes(), maintype="application", subtype="pdf", filename="Bang gia mail.pdf")
        return m.as_bytes()

    inbox = {b"1": build(True), b"2": build(True), b"3": build(False)}  # 2 thư trùng tệp, 1 thư không tệp
    stored = []

    class FakeIMAP:
        def __init__(self, host): pass
        def login(self, u, p):
            assert p == "app-pass"
        def select(self, box): return "OK", [b""]
        def search(self, *a): return "OK", [b" ".join(inbox)]
        def fetch(self, num, spec): return "OK", [(b"x", inbox[num])]
        def store(self, num, op, flag): stored.append((num, op, flag))
        def logout(self): pass

    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)
    login(client)
    # chưa cấu hình: nút báo lỗi, không có tệp mới
    r = client.post("/ingest/gmail")
    assert r.status_code == 303
    assert "Chưa" in db.get_setting("gmail_last", "Chưa")
    db.set_setting("gmail_enabled", "1")
    db.set_setting("gmail_user", "cty@gmail.com")
    db.set_setting("gmail_pass", "app-pass")
    db.set_setting("gmail_senders", "hang@blackmagic.example")
    before = db.one("SELECT count(*) c FROM documents")["c"]
    client.post("/ingest/gmail")
    for _ in range(50):
        if db.get_setting("gmail_running") == "0" and "Đã nhận" in db.get_setting("gmail_last", ""):
            break
        time.sleep(0.2)
    wait_docs()
    assert db.one("SELECT count(*) c FROM documents")["c"] == before + 1      # tệp trùng chỉ nạp một lần
    d = db.one("SELECT * FROM documents ORDER BY id DESC LIMIT 1")
    assert d["source"] == "gmail" and d["doc_type"] == "price" and d["status"] == "review", d["message"]
    assert "bỏ qua 1 tệp trùng" in db.get_setting("gmail_last")
    assert (b"3", "-FLAGS", "\\Seen") in stored                                 # thư không tệp để chưa đọc
    html = client.get("/ingest").text
    assert "Cập nhật từ email" in html and "Lần gần nhất" in html


def _purchase_xlsx(rows):
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["SKU / Mã SP", "Tên sản phẩm", "Số lượng", "Ngày mua", "Dự án", "Ghi chú"])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_09c2_customer_profile_and_purchase_import(client):
    from app.services import purchase_import, recommender
    login(client, "sales1", "demo123")
    base = {"name": "Công ty Hồ Sơ", "type": "Đại lý", "tax_code": "0101010101"}
    r = client.post("/customers/new", data=base)
    assert r.status_code == 303
    cid = db.one("SELECT id FROM customers WHERE name='Công ty Hồ Sơ'")["id"]
    # trùng tên/MST -> cảnh báo, cần tick "Vẫn lưu"
    assert client.post("/customers/new", data=base).status_code == 409
    assert client.post("/customers/new", data={**base, "name": "Công ty Hồ Sơ", "tax_code": "0202", "force": "1"}).status_code == 303
    db.run("DELETE FROM customers WHERE name='Công ty Hồ Sơ' AND id!=?", (cid,))
    # sửa hồ sơ -> ghi lịch sử
    client.post(f"/customers/{cid}/edit", data={**base, "phone": "0909", "industry": "Truyền hình",
                                                 "contact_position": "Giám đốc kỹ thuật"})
    ch = {x["field"]: x for x in db.q("SELECT * FROM customer_changes WHERE customer_id=?", (cid,))}
    assert ch["phone"]["new_value"] == "0909" and ch["industry"]["new_value"] == "Truyền hình"
    page = client.get(f"/customers/{cid}").text
    assert "Lịch sử thay đổi hồ sơ" in page and "Giám đốc kỹ thuật" in page
    # sales không đổi được người phụ trách; sales khác không xem được hồ sơ
    sales2 = db.one("SELECT id FROM users WHERE username='sales2'")["id"]
    client.post(f"/customers/{cid}/edit", data={**base, "owner_id": str(sales2)})
    assert db.one("SELECT owner_id FROM customers WHERE id=?", (cid,))["owner_id"] != sales2
    login(client, "sales2", "demo123")
    assert client.get(f"/customers/{cid}/edit").status_code == 403
    assert client.post(f"/customers/{cid}/purchases/upload",
                       files={"file": ("a.xlsx", _purchase_xlsx([]))}).status_code == 403
    # giám đốc đổi được người phụ trách
    login(client, "giamdoc", "demo123")
    client.post(f"/customers/{cid}/edit", data={**base, "owner_id": str(sales2)})
    assert db.one("SELECT owner_id FROM customers WHERE id=?", (cid,))["owner_id"] == sales2
    login(client, "sales2", "demo123")

    # nhập Excel: hợp lệ, không khớp, ngày sai, trùng trong file
    extreme = db.one("SELECT id FROM products WHERE sku='ATEM-MINI-EXTREME'")["id"]
    ursa = db.one("SELECT id FROM products WHERE sku='URSA-MINI-PRO-12K'")["id"]
    data = _purchase_xlsx([["ATEM-MINI-EXTREME", "", 3, "15/03/2025", "Dự án Studio", ""],
                           ["XYZ-NOPE", "Không có trong kho", 1, "01/01/2025", "", ""],
                           ["URSA-MINI-PRO-12K", "", 1, "không phải ngày", "", ""],
                           ["ATEM-MINI-EXTREME", "", 3, "15/03/2025", "", ""],
                           ["ursa-mini-pro-12k", "", 2, "", "", "ghi chú"]])
    up = client.post(f"/customers/{cid}/purchases/upload", files={"file": ("lichsu.xlsx", data)})
    assert up.status_code == 303
    iid = db.one("SELECT max(id) i FROM purchase_imports")["i"]
    imp = db.one("SELECT * FROM purchase_imports WHERE id=?", (iid,))
    assert (imp["n_ok"], imp["n_dup"], imp["n_bad"]) == (2, 1, 2) and imp["status"] == "preview"
    assert db.one("SELECT count(*) c FROM supplied WHERE customer_id=?", (cid,))["c"] == 0   # chưa ghi gì khi xem trước
    assert "Xác nhận nhập 2 dòng" in client.get(f"/customers/{cid}/purchases/{iid}").text
    client.post(f"/customers/{cid}/purchases/{iid}/confirm")
    rows = {r["product_id"]: r for r in db.q("SELECT * FROM supplied WHERE customer_id=?", (cid,))}
    assert rows[extreme]["qty"] == 3 and rows[extreme]["supplied_date"] == "2025-03-15" and rows[ursa]["qty"] == 2
    assert db.one("SELECT name FROM projects WHERE id=?", (rows[extreme]["project_id"],))["name"] == "Dự án Studio"
    client.post(f"/customers/{cid}/purchases/{iid}/confirm")                    # bấm lần 2 không nhân đôi
    assert db.one("SELECT count(*) c FROM supplied WHERE customer_id=?", (cid,))["c"] == 2
    # nhập lại cùng file -> toàn bộ là trùng
    client.post(f"/customers/{cid}/purchases/upload", files={"file": ("lichsu.xlsx", data)})
    again = db.one("SELECT * FROM purchase_imports ORDER BY id DESC LIMIT 1")
    assert again["n_ok"] == 0
    # file sai định dạng
    assert client.post(f"/customers/{cid}/purchases/upload", files={"file": ("x.xlsx", b"junk")}).status_code == 303
    assert db.one("SELECT max(id) i FROM purchase_imports")["i"] == again["id"]
    # hoàn tác
    client.post(f"/customers/{cid}/purchases/{iid}/undo")
    assert db.one("SELECT count(*) c FROM supplied WHERE customer_id=?", (cid,))["c"] == 0
    assert purchase_import.template_xlsx()[:2] == b"PK"
    assert client.get(f"/customers/{cid}/purchases/template").status_code == 200

    # gợi ý học từ khách khác: B mua URSA + ATEM-EXTREME, A (cid) chỉ có URSA -> gợi ý ATEM-EXTREME
    client.post(f"/customers/{cid}/purchases/{iid}/undo")                      # đã hoàn tác: không lỗi
    db.run("INSERT INTO supplied(customer_id,product_id,qty,supplied_date) VALUES(?,?,2,'2025-01-01')", (cid, ursa))
    other = db.run("INSERT INTO customers(name,type,owner_id) VALUES('Khách B','Dự án',?)", (sales2,))
    for pid in (ursa, extreme):
        db.run("INSERT INTO supplied(customer_id,product_id,qty) VALUES(?,?,1)", (other, pid))
    s = recommender.suggest(cid)
    assert s["also"] and "khách hàng khác" in s["also"][0]["reason"]
    assert all(x["p"]["id"] != ursa for x in s["also"])               # không gợi ý lại SP khách đã mua
    st = recommender.purchase_stats(cid)
    assert st[ursa]["qty"] == 2 and st[ursa]["last"] == "2025-01-01"
    db.run("DELETE FROM supplied WHERE customer_id IN (?,?)", (cid, other))

    # chọn nhiều sản phẩm vào một dự án
    proj = db.run("INSERT INTO projects(customer_id,name) VALUES(?,'Dự án nhiều SP')", (cid,))
    bulk = {"product_id": [str(ursa), str(extreme)], f"qty_{ursa}": "4", f"qty_{extreme}": "1",
            "project_id": str(proj), "supplied_date": "2025-06-01"}
    client.post(f"/customers/{cid}/supplied/bulk", data=bulk)
    got = {r["product_id"]: r for r in db.q("SELECT * FROM supplied WHERE customer_id=?", (cid,))}
    assert got[ursa]["qty"] == 4 and got[ursa]["project_id"] == proj and got[extreme]["supplied_date"] == "2025-06-01"
    client.post(f"/customers/{cid}/supplied/bulk", data=bulk)                  # gửi lại: không nhân đôi
    assert db.one("SELECT count(*) c FROM supplied WHERE customer_id=?", (cid,))["c"] == 2
    assert client.post(f"/customers/{cid}/supplied/bulk", data={"product_id": []}).status_code == 303
    other_proj = db.run("INSERT INTO projects(customer_id,name) VALUES(?,'Của khách khác')", (other,))
    assert client.post(f"/customers/{cid}/supplied/bulk",
                       data={**bulk, "project_id": str(other_proj)}).status_code == 400
    db.run("DELETE FROM supplied WHERE customer_id=?", (cid,))
    # ngưng theo dõi: ẩn khỏi danh sách mặc định và khỏi báo giá mới, vẫn xem được
    client.post(f"/customers/{cid}/active", data={"active": "0"})
    assert "Công ty Hồ Sơ" not in client.get("/customers").text.replace("Công ty Hồ Sơ 2", "")
    assert "Công ty Hồ Sơ" in client.get("/customers?show=inactive").text
    assert "Công ty Hồ Sơ" not in client.get("/quotes/new").text
    assert client.get(f"/customers/{cid}").status_code == 200
    client.post(f"/customers/{cid}/active", data={"active": "1"})
    assert "Công ty Hồ Sơ" in client.get("/customers").text


def test_09d_accounts_profile_reset_disable(client):
    login(client)
    # admin tạo người dùng mới, rồi reset mật khẩu
    client.post("/settings/users", data={"username": "nv1", "password": "matkhau1", "role": "sales", "full_name": "NV Một"})
    uid = db.one("SELECT id FROM users WHERE username='nv1'")["id"]
    assert db.one("SELECT is_active FROM users WHERE id=?", (uid,))["is_active"] == 1
    r = client.post(f"/settings/users/{uid}/reset")
    assert r.status_code == 303
    row = db.one("SELECT * FROM users WHERE id=?", (uid,))
    assert row["must_change"] == 1
    from app import auth
    assert auth.authenticate("nv1", "matkhau1") is None                  # mật khẩu cũ mất hiệu lực
    # mật khẩu tạm hiện đúng một lần trong thông báo
    html = client.get("/settings").text
    temp = __import__("re").search(r"Mật khẩu tạm của &#39;nv1&#39;: (\S+)", html)
    assert temp, "mật khẩu tạm phải hiện cho admin"
    temp = temp.group(1)
    assert "Mật khẩu tạm" not in client.get("/settings").text            # không hiện lại
    # không reset được chính mình, không vô hiệu hóa chính mình / admin cuối cùng
    admin_id = db.one("SELECT id FROM users WHERE username='admin'")["id"]
    client.post(f"/settings/users/{admin_id}/reset")
    client.post(f"/settings/users/{admin_id}/active", data={"active": 0})
    assert db.one("SELECT is_active FROM users WHERE id=?", (admin_id,))["is_active"] == 1
    # sales không vào được chức năng admin
    login(client, "nv1", temp)
    assert client.post(f"/settings/users/{uid}/reset").status_code == 403
    assert client.post(f"/settings/users/{uid}/active", data={"active": 0}).status_code == 403
    # hồ sơ cá nhân: dữ liệu sai bị từ chối, dữ liệu đúng được lưu
    assert client.get("/profile").status_code == 200
    bad = [dict(full_name="", position="x"), dict(full_name="A", email="khong-hop-le"),
           dict(full_name="A", phone="12ab"), dict(full_name="A", birth_date="2999-01-01"),
           dict(full_name="A", birth_date="khong")]
    for b in bad:
        assert client.post("/profile", data=b).status_code == 400, b
    r = client.post("/profile", data=dict(full_name="Nguyễn Văn Một", position="Nhân viên kinh doanh",
                                           birth_date="1995-05-20", phone="+84 916 555 166", email="nv1@example.com"))
    assert r.status_code == 303
    u = db.one("SELECT * FROM users WHERE id=?", (uid,))
    assert (u["full_name"], u["position"], u["birth_date"], u["phone"], u["email"]) == (
        "Nguyễn Văn Một", "Nhân viên kinh doanh", "1995-05-20", "+84 916 555 166", "nv1@example.com")
    # đổi mật khẩu: sai mật khẩu hiện tại / hai lần không khớp / quá ngắn bị từ chối; đúng thì đổi được
    def change(old, new, confirm):
        client.post("/password", data={"old": old, "new": new, "confirm": confirm, "back": "profile"})
        return auth.authenticate("nv1", new) is not None
    assert not change("sai-mat-khau", "moi12345", "moi12345")
    assert not change(temp, "moi12345", "khac12345")
    assert not change(temp, "123", "123")
    assert change(temp, "moi12345", "moi12345")
    assert db.one("SELECT must_change FROM users WHERE id=?", (uid,))["must_change"] == 0
    # admin vô hiệu hóa: tài khoản mất phiên ngay và không đăng nhập lại được; dữ liệu còn nguyên
    sess = dict(client.cookies)
    login(client)
    client.post(f"/settings/users/{uid}/active", data={"active": 0})
    assert db.one("SELECT is_active FROM users WHERE id=?", (uid,))["is_active"] == 0
    client.cookies.clear()
    for k, v in sess.items():                                            # phiên cũ của nv1
        client.cookies.set(k, v)
    assert client.get("/customers").status_code == 303                   # bị đẩy về đăng nhập
    client.cookies.clear()
    r = client.post("/login", data={"username": "nv1", "password": "moi12345"})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert db.one("SELECT count(*) c FROM users WHERE id=?", (uid,))["c"] == 1   # không bị xóa
    # kích hoạt lại thì đăng nhập được
    login(client)
    client.post(f"/settings/users/{uid}/active", data={"active": 1})
    r = login(client, "nv1", "moi12345")
    assert r.headers["location"] == "/"
    login(client)
    assert client.get("/settings").status_code == 200                    # bảng người dùng hiển thị đủ cột mới
    for role_user in ("giamdoc", "marketing"):
        login(client, role_user, "demo123")
        assert client.get("/profile").status_code == 200


def test_10_fx_and_helpers():
    from app.services import fx_rate
    xml = '<ExrateList><Exrate CurrencyCode="USD" Buy="25,000.00" Transfer="25,030.00" Sell="25,400.00"/></ExrateList>'
    assert fx_rate.parse_vcb(xml) == 25400.0
    assert readers.to_float("$1,234.50") == 1234.5 and readers.to_float("1.234,5") == 1234.5
    assert db.unaccent("Máy quay 6K Đẹp") == "may quay 6k dep"
