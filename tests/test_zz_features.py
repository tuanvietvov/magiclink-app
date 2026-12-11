"""Tính năng bổ sung theo phương án chính thức. Chạy sau test_flow (tên bắt đầu bằng zz) và tự tạo dữ liệu riêng."""
import io
import os
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app import auth, db
from app.config import INBOX_DIR, OUTBOX_DIR
from app.main import app
from app.routers import quotes as quotes_router
from app.services import (backup, inbox, inventory, mailer, product_match, quote_number, scheduler, skills, snapshot,
                          techspec, warranty, worker)


@pytest.fixture(scope="module")
def client():
    mp = pytest.MonkeyPatch()
    mp.setattr(product_match, "_semantic", lambda q: [])  # không cần Ollama
    with TestClient(app, follow_redirects=False) as c:
        yield c
    mp.undo()


def login(c, user="admin", pw="admin123"):
    c.cookies.clear()
    r = c.post("/login", data={"username": user, "password": pw})
    assert r.status_code == 303 and r.headers["location"] != "/login", "đăng nhập thất bại"


def mk_user(username, role, extra=()):
    uid = auth.create_user(username, "demo123", role, username)
    for r in extra:
        db.run("INSERT INTO user_roles(user_id,role) VALUES(?,?)", (uid, r))
    return uid


def mk_product(sku, name, price=100.0):
    pid = db.run("INSERT INTO products(sku,name,line,price_dealer,price_retail,price_project,vat) VALUES(?,?,?,?,?,?,10)",
                 (sku, name, "ZZ", price, price, price))
    db.reindex_product(pid)
    return pid


def xlsx(rows, head):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(head)
    for r in rows:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


@pytest.fixture(scope="module")
def data(client):
    """Sản phẩm, khách hàng, dự án riêng cho bộ test này."""
    d = {"p1": mk_product("ZET-1", "Zeta Mixer", 100), "p2": mk_product("ZET-2", "Zeta Mixer Pro", 200),
         "p3": mk_product("ZET-3", "Zeta Mixer Pro ISO", 300)}
    admin = db.one("SELECT id FROM users WHERE username='admin'")["id"]
    mk_user("tech1", "tech")
    d["cust"] = db.run("INSERT INTO customers(name,type,owner_id) VALUES('Đài Truyền Hình Việt Nam','Dự án',?)", (admin,))
    d["proj"] = db.run("INSERT INTO projects(customer_id,name) VALUES(?,'Phòng thu A')", (d["cust"],))
    return d


# ---------- Mã báo giá ----------
def test_quote_number_format_and_monthly_reset(client, data):
    assert quote_number.customer_slug("Đài Truyền Hình Việt Nam") == "DaiTruyenHinhVietNam"
    cust = db.one("SELECT * FROM customers WHERE id=?", (data["cust"],))
    qid = quotes_router.new_quote(cust, data["proj"], 1)
    num = db.one("SELECT number FROM quotes WHERE id=?", (qid,))["number"]
    mm, yy = f"{date.today().month:02d}", date.today().year
    assert num.endswith(f"-{mm}-{yy}-DaiTruyenHinhVietNam-MagicLink") and num.split("-")[0].isdigit()
    qid2 = quotes_router.new_quote(cust, data["proj"], 1)
    n1, n2 = (int(db.one("SELECT number FROM quotes WHERE id=?", (i,))["number"].split("-")[0]) for i in (qid, qid2))
    assert n2 == n1 + 1
    # sang tháng mới thì về 01; STT chỉ tăng trong cùng tháng
    far = date(2099, 1, 5)
    assert quote_number.next_number("ABC Corp", far) == "01-01-2099-AbcCorp-MagicLink"
    db.run("INSERT INTO quotes(number,customer_id,project_id) VALUES('01-01-2099-AbcCorp-MagicLink',?,?)",
           (data["cust"], data["proj"]))
    assert quote_number.next_number("ABC Corp", far) == "02-01-2099-AbcCorp-MagicLink"
    assert quote_number.next_number("ABC Corp", date(2099, 2, 1)) == "01-02-2099-AbcCorp-MagicLink"


# ---------- Hộp thoại xác nhận sản phẩm ----------
def test_product_match_requires_confirmation(client, data):
    r = product_match.resolve("Zeta")
    assert r["status"] == "ambiguous" and len(r["candidates"]) == 3
    assert product_match.resolve("zet-2")["status"] == "exact"                # đúng SKU
    assert product_match.resolve("Zeta Mixer Pro")["status"] == "exact"       # đúng tên, duy nhất
    assert product_match.resolve("zeta mixer pr")["status"] == "ambiguous"    # chưa chính xác -> phải hỏi lại
    assert product_match.resolve("khongtontai999")["status"] == "none"
    assert product_match.parse_lines("A x3\n\nB\nC * 2") == [{"text": "A", "qty": 3}, {"text": "B", "qty": 1},
                                                             {"text": "C", "qty": 2}]


def test_match_endpoints_add_with_qty(client, data):
    login(client)
    cust = db.one("SELECT * FROM customers WHERE id=?", (data["cust"],))
    qid = quotes_router.new_quote(cust, data["proj"], 1)
    r = client.post(f"/quotes/{qid}/match", data={"lines": "Zeta x2\nzet-1 x3\nkhongtontai999"})
    j = r.json()
    assert [x["status"] for x in j["rows"]] == ["ambiguous", "exact", "none"] and j["need_confirm"]
    r = client.post(f"/quotes/{qid}/add-matched", json={"items": [{"product_id": data["p2"], "qty": 2},
                                                                   {"product_id": data["p1"], "qty": 3}]})
    assert r.json()["added"] == 2
    items = {i["product_id"]: i for i in db.q("SELECT * FROM quote_items WHERE quote_id=?", (qid,))}
    assert items[data["p2"]]["qty"] == 2 and items[data["p1"]]["qty"] == 3
    assert items[data["p2"]]["unit_usd"] == 200  # giá khóa theo loại khách "Dự án"
    assert client.post(f"/quotes/{qid}/add-matched", json={"items": "x"}).status_code == 400
    data["quote"] = qid


# ---------- Tech Specs ----------
def _pdf(text="spec"):
    import fitz
    d = fitz.open()
    d.new_page().insert_text((50, 50), text)
    return d.tobytes()


def test_techspec_package_and_ssrf(client, data, monkeypatch):
    assert techspec.host_allowed("https://www.blackmagicdesign.com/x.pdf")
    assert not techspec.host_allowed("http://evil.com/x.pdf") and not techspec.host_allowed("file:///etc/passwd")
    assert not techspec.host_allowed("https://blackmagicdesign.com.evil.com/x.pdf")
    with pytest.raises(techspec.TechSpecError):
        techspec._get("http://127.0.0.1/secret")

    html = ('<a href="/api/print/to-pdf/products/zetamixer/techspecs/W-1?filename=zeta-mixer-pro-techspecs.pdf">x</a>'
            '<a href="https://evil.com/a?filename=zeta-mixer-techspecs.pdf">evil</a>')

    def fake_get(url):
        return (html.encode(), "text/html") if url.endswith("/techspecs") else (_pdf("Zeta Mixer Pro spec"), "application/pdf")
    monkeypatch.setattr(techspec, "_get", fake_get)
    techspec._pages.clear()
    qid = data["quote"]
    zpath, missing = techspec.build_package(qid)
    assert [m["sku"] for m in missing] == ["ZET-1"]  # liên kết ngoài tên miền bị loại -> báo thiếu, không đoán
    z = zipfile.ZipFile(zpath)
    names = z.namelist()
    assert "00_MucLuc.pdf" in names and "ZET-2.pdf" in names and "THIEU.txt" in names
    assert any(n.endswith("_TechSpecs_GopChung.pdf") for n in names)
    assert techspec.cache_path("ZET-2").exists()
    # tải qua giao diện (job nền chạy tuần tự)
    login(client)
    assert client.post(f"/quotes/{qid}/techspecs").status_code == 303
    for _ in range(50):
        j = techspec.latest_job(qid)
        if j["status"] in ("done", "error"):
            break
        time.sleep(0.2)
    assert j["status"] == "done"
    assert client.get(f"/quotes/{qid}/techspecs/download").headers["content-type"] == "application/zip"
    assert client.get("/techspecs/file/ZET-2").status_code == 200
    assert client.get("/techspecs/file/..%2Fx").status_code == 404
    login(client, "marketing", "demo123")  # mọi vai trò xem & tải được kho Tech Specs
    assert client.get("/techspecs").status_code == 200


# ---------- Tồn kho ----------
def test_inventory_flow(client, data):
    head = ["SKU", "Tên", "Số lượng", "Ngày", "Ghi chú"]
    opening = xlsx([["ZET-1", "Zeta Mixer", 10, "", ""], ["NOPE-9", "Khong co", 5, "", ""]], head)
    op = inventory.stage("opening", "tondau.xlsx", opening, 1)
    assert db.one("SELECT n_ok, n_bad FROM inventory_imports WHERE id=?", (op,))["n_bad"] == 1
    assert inventory.apply(op, 1) == (1, 0)
    assert db.one("SELECT qty FROM inventory WHERE sku='ZET-1'")["qty"] == 10
    with pytest.raises(ValueError):
        inventory.apply(op, 1)  # chỉ áp dụng một lần
    with pytest.raises(ValueError):
        inventory.stage("opening", "tondau.xlsx", opening, 1)  # trùng nội dung file
    s = inventory.stage("sales", "ban1.xlsx", xlsx([["ZET-1", "", 3, "2026-11-10", "KH A"]], head), 1)
    assert inventory.apply(s, 1) == (1, 0) and db.one("SELECT qty FROM inventory WHERE sku='ZET-1'")["qty"] == 7
    over = inventory.stage("sales", "ban2.xlsx", xlsx([["ZET-1", "", 9, "2026-11-11", ""]], head), 1)
    assert "Vượt tồn" in __import__("json").loads(db.one("SELECT rows_json FROM inventory_imports WHERE id=?", (over,))["rows_json"])[0]["warn"]
    assert inventory.undo(s, 1) == 1 and db.one("SELECT qty FROM inventory WHERE sku='ZET-1'")["qty"] == 10
    assert (OUTBOX_DIR / "ton_kho_moi_nhat.xlsx").exists()  # xuất file sau mỗi lần cập nhật
    # báo cáo email: chưa cấu hình SMTP -> lưu .eml; có người nhận mới gửi
    ok, msg = inventory.send_weekly_report()
    assert not ok and "danh sách email" in msg
    db.set_setting("stock_recipients", "kho@example.com, ketoan@example.com")
    ok, msg = inventory.send_weekly_report()
    assert not ok and ".eml" in msg and list((OUTBOX_DIR / "mail").glob("*.eml"))
    assert mailer.settings()["stock_to"] == ["kho@example.com", "ketoan@example.com"]
    # phân quyền: kỹ thuật chỉ xem, marketing không vào được
    login(client, "tech1", "demo123")
    assert client.get("/inventory").status_code == 200
    assert client.post("/inventory/upload", data={"kind": "sales"}, files={"file": ("a.xlsx", b"x")}).status_code == 403
    login(client, "marketing", "demo123")
    assert client.get("/inventory").status_code == 403


# ---------- Bảo hành ----------
def test_warranty_flow_and_reminders(client, data):
    tech = db.one("SELECT id FROM users WHERE username='tech1'")["id"]
    cid = warranty.create({"sku": "ZET-2", "serial": "SN001", "customer_id": data["cust"], "issue": "Không lên nguồn",
                           "next_check_date": (date.today() - timedelta(days=1)).isoformat(), "tech_id": tech}, tech)
    c = db.one("SELECT * FROM warranty_cases WHERE id=?", (cid,))
    assert c["device_name"] == "Zeta Mixer Pro" and c["status"] == "Mới tiếp nhận"
    assert warranty.send_reminders() == 1 and warranty.send_reminders() == 0  # mỗi ngày nhắc một lần
    assert db.one("SELECT count(*) c FROM notifications WHERE user_id=?", (tech,))["c"] >= 1
    warranty.set_status(cid, "Đang kiểm tra", "đã nhận máy", tech)
    warranty.set_schedule(cid, (date.today() + timedelta(days=3)).isoformat())
    assert warranty.send_reminders() == 0  # lịch hẹn chưa tới
    with pytest.raises(ValueError):
        warranty.set_status(cid, "Không có", "", tech)
    warranty.set_status(cid, "Hoàn tất / Trả thiết bị", "", tech)
    assert warranty.due_cases(date.today() + timedelta(days=30)) == []  # ca hoàn tất không nhắc nữa
    # nhập Excel
    n, errs = warranty.import_xlsx(xlsx([["ZET-1", "", "SN777", "Đài Truyền Hình Việt Nam", "Lỗi HDMI", "2026-11-01"],
                                         ["", "", "SN888", "", "", ""]],
                                        ["SKU", "Tên thiết bị", "Số Serial", "Khách hàng", "Mô tả lỗi", "Ngày tiếp nhận"]), tech)
    assert n == 1 and len(errs) == 1
    # phân quyền: Kỹ thuật thêm được, Kinh doanh chỉ xem
    login(client, "tech1", "demo123")
    r = client.post("/warranty/new", data={"sku": "ZET-3", "serial": "SN9", "issue": "x"})
    assert r.status_code == 303 and "/warranty/" in r.headers["location"]
    assert client.get("/warranty").status_code == 200
    login(client, "sales1", "demo123")
    assert client.get("/warranty").status_code == 200
    assert client.post("/warranty/new", data={"sku": "ZET-3"}).status_code == 403
    login(client, "marketing", "demo123")
    assert client.get("/warranty").status_code == 403


# ---------- Đa vai trò & ẩn giá ----------
def test_multi_role_union_and_price_hiding(client, data):
    mk_user("mixed", "marketing", extra=["sales"])
    login(client, "marketing", "demo123")
    assert client.get("/quotes").status_code == 403
    login(client, "mixed", "demo123")
    assert client.get("/quotes").status_code == 200  # hợp quyền của marketing + sales
    assert auth.can_see_dealer_price(db.one("SELECT * FROM users WHERE username='mixed'"))
    assert not auth.can_see_dealer_price(db.one("SELECT * FROM users WHERE username='tech1'"))
    login(client, "tech1", "demo123")
    assert client.get("/quotes").status_code == 403 and client.get("/customers").status_code == 403
    login(client)
    uid = db.one("SELECT id FROM users WHERE username='mixed'")["id"]
    r = client.post(f"/admin/users/{uid}/roles", data={"roles": ["tech", "marketing"]})  # marketing là vai trò chính -> bỏ qua
    assert r.status_code == 303
    assert {x["role"] for x in db.q("SELECT role FROM user_roles WHERE user_id=?", (uid,))} == {"tech"}


# ---------- Audit, khóa IP, Argon2 ----------
def test_audit_lockout_and_argon2(client, data):
    login(client)
    assert any(a["action"] == "login" for a in db.q("SELECT action FROM audit_log"))
    qid = data["quote"]
    db.run("UPDATE quotes SET status='Nháp' WHERE id=?", (qid,))
    assert client.get(f"/quotes/{qid}/export/xlsx").status_code == 200
    assert db.one("SELECT 1 FROM audit_log WHERE action='quote_export'")
    pid = data["p1"]
    client.get(f"/catalog/{pid}")
    assert db.one("SELECT 1 FROM audit_log WHERE action='view_price' AND target='ZET-1'")
    assert client.get("/audit").status_code == 200
    login(client, "sales1", "demo123")
    assert client.get("/audit").status_code == 403
    login(client, "marketing", "demo123")
    client.get(f"/catalog/{pid}")
    assert not db.one("SELECT 1 FROM audit_log WHERE action='view_price' AND username='marketing'")  # ẩn giá thì không log xem giá
    # Argon2id cho tài khoản mới; hash PBKDF2 cũ vẫn đăng nhập được và được nâng cấp
    assert db.one("SELECT pw_hash FROM users WHERE username='mixed'")["pw_hash"].startswith("$argon2id$")
    salt, h = auth.hash_pw("legacy-pass")
    db.run("INSERT INTO users(username,full_name,role,salt,pw_hash) VALUES('legacy','L','sales',?,?)", (salt, h))
    assert auth.authenticate("legacy", "legacy-pass") and auth.authenticate("legacy", "sai") is None
    assert db.one("SELECT pw_hash FROM users WHERE username='legacy'")["pw_hash"].startswith("$argon2id$")
    assert auth.authenticate("legacy", "legacy-pass")
    # khóa sau 5 lần sai liên tiếp, kể cả khi lần thứ 6 nhập đúng
    client.cookies.clear()
    for _ in range(5):
        assert client.post("/login", data={"username": "admin", "password": "sai"}).headers["location"] == "/login"
    r = client.post("/login", data={"username": "admin", "password": "admin123"})
    assert r.headers["location"] == "/login" and auth.is_locked("testclient")
    assert db.one("SELECT 1 FROM audit_log WHERE action='login_locked'")
    db.run("DELETE FROM login_attempts")  # mở khóa để không ảnh hưởng các test khác
    login(client)


# ---------- Snapshot & Rollback ----------
def test_snapshot_rollback(client, data):
    sid = snapshot.take("catalog", "test", 1)
    db.run("UPDATE products SET price_dealer=999, name='Đã sửa' WHERE id=?", (data["p1"],))
    pid_new = mk_product("ZET-NEW", "San pham moi sau snapshot")
    msg = snapshot.rollback(sid, 1)
    p = db.one("SELECT * FROM products WHERE id=?", (data["p1"],))
    assert p["price_dealer"] == 100 and p["name"] == "Zeta Mixer"
    assert not db.one("SELECT 1 FROM products WHERE id=?", (pid_new,)) and "snapshot" in msg
    assert db.search_ids("zeta") and pid_new not in (db.search_ids("moi sau snapshot") or [])
    assert db.one("SELECT 1 FROM snapshots WHERE label LIKE 'Tự động: trước khi khôi phục%'")  # có thể hoàn tác rollback
    with pytest.raises(ValueError):
        snapshot.rollback(999999, 1)
    login(client, "giamdoc", "demo123")
    assert client.get("/snapshots").status_code == 200
    login(client, "sales1", "demo123")
    assert client.get("/snapshots").status_code == 403


# ---------- Skill YAML ----------
def test_skills_validate_save_and_restore(client):
    assert "sku" in skills.load("inventory_skill")["columns"]
    assert skills.save_text("inventory_skill", "columns: [unclosed") is not None  # YAML hỏng bị từ chối
    assert skills.save_text("inventory_skill", "- a\n- b") is not None
    txt = skills.read_text("inventory_skill").replace("Ton kho", "Ton kho tuan")
    assert skills.save_text("inventory_skill", txt) is None
    assert skills.load("inventory_skill")["export"]["sheet"] == "Ton kho tuan"
    vs = skills.versions("inventory_skill")
    assert vs and skills.restore("inventory_skill", vs[0]) is None
    assert skills.load("inventory_skill")["export"]["sheet"] == "Ton kho"
    (Path(os.environ["MAGICLINK_SKILLS"]) / "warranty_skill.yaml").write_text("::: bad", encoding="utf-8")
    assert skills.load("warranty_skill")["statuses"][0] == "Mới tiếp nhận"  # file hỏng -> dùng mặc định
    skills.save_text("warranty_skill", skills.HEADER + "remind_every_days: 7\n")
    login(client)
    assert client.get("/skills?name=techspec_skill").status_code == 200
    assert client.post("/skills/techspec_skill", data={"text": "a: ["}).status_code == 303
    assert client.get("/skills?name=nope").status_code == 404


# ---------- Sao lưu mã hóa ----------
def test_backup_encrypt_restore(tmp_path):
    p = backup.run_backup()
    blob = p.read_bytes()
    assert blob.startswith(backup.MAGIC) and b"SQLite format" not in blob  # đã mã hóa
    names = backup.restore(p, tmp_path / "out")
    assert "magiclink.db" in names and any(n.startswith("skills/") for n in names)
    assert (tmp_path / "out" / "magiclink.db").stat().st_size > 0
    bad = bytearray(blob)
    bad[-1] ^= 1
    p2 = tmp_path / "bad.mlbak"
    p2.write_bytes(bytes(bad))
    with pytest.raises(ValueError):
        backup.decrypt(p2.read_bytes())
    with pytest.raises(ValueError):
        backup.decrypt(b"not a backup")


# ---------- Bộ lập lịch & thư mục giám sát ----------
def test_scheduler_due_times_and_dedup(monkeypatch):
    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda kind, arg=None: queued.append(kind))
    db.run("DELETE FROM job_runs")
    mon_0805 = datetime(2026, 11, 16, 8, 5)       # thứ Hai 08:05
    assert {n for n, _ in scheduler.due(mon_0805)} == {"inbox_scan", "backup", "stock_email"}
    assert {n for n, _ in scheduler.due(datetime(2026, 11, 16, 8, 31))} == {"inbox_scan", "backup", "stock_email", "warranty_remind"}
    assert "stock_email" not in {n for n, _ in scheduler.due(datetime(2026, 11, 17, 9, 0))}   # thứ Ba: không gửi
    assert "stock_email" not in {n for n, _ in scheduler.due(datetime(2026, 11, 16, 7, 59))}  # trước 08:00
    assert "backup" not in {n for n, _ in scheduler.due(datetime(2026, 11, 16, 1, 59))}
    assert sorted(scheduler.tick(mon_0805)) == ["backup", "inbox_scan", "stock_email"]
    assert scheduler.tick(mon_0805) == []         # cùng khóa thì không chạy lại
    assert scheduler.tick(datetime(2026, 11, 16, 8, 6)) == ["inbox_scan"]  # inbox: mỗi phút
    assert "stock_email" in {n for n, _ in scheduler.due(datetime(2026, 11, 23, 8, 0))}        # tuần sau lại gửi
    assert queued.count("stock_email") == 1


def test_watched_folders(client, data, monkeypatch):
    monkeypatch.setattr(worker, "enqueue", lambda kind, arg=None: None)  # không chạy LLM trích xuất
    old = time.time() - 30

    def drop(channel, name, content):
        p = INBOX_DIR / channel / name
        p.write_bytes(content)
        os.utime(p, (old, old))

    head = ["SKU", "Tên", "Số lượng", "Ngày"]
    before = db.one("SELECT qty FROM inventory WHERE sku='ZET-1'")["qty"]
    drop("sales", "ban_ngay_1.xlsx", xlsx([["ZET-1", "", 2, "2026-11-12"]], head))
    drop("sales", "ban_loi.xlsx", xlsx([["KHONG-CO", "", 1, "2026-11-12"]], head))
    drop("warranty", "bh.xlsx", xlsx([["ZET-1", "", "SNF1", "", "Lỗi", ""]], ["SKU", "Tên thiết bị", "Số Serial", "Khách hàng", "Mô tả lỗi", "Ngày"]))
    drop("pricing", "gia.txt", b"Price list text")
    drop("pricing", "~$lock.xlsx", b"x")  # file tạm của Excel bị bỏ qua
    res = inbox.scan()
    assert len(res) == 4
    assert db.one("SELECT qty FROM inventory WHERE sku='ZET-1'")["qty"] == before - 2           # khớp hết: tự trừ tồn
    bad = db.one("SELECT * FROM inventory_imports WHERE filename='ban_loi.xlsx'")
    assert bad["status"] == "preview" and bad["n_bad"] == 1                                        # lỗi: chờ xác nhận
    assert db.one("SELECT 1 FROM warranty_cases WHERE serial='SNF1' AND source='folder'")
    assert db.one("SELECT 1 FROM documents WHERE filename='gia.txt' AND source='folder'")
    assert (INBOX_DIR / "pricing" / "~$lock.xlsx").exists()                                        # file tạm không bị đụng
    assert not list((INBOX_DIR / "sales").glob("*.xlsx"))                                          # file đã xử lý được chuyển đi
    assert (INBOX_DIR / "sales" / "_done").exists()
    drop("sales", "ban_ngay_1_copy.xlsx", xlsx([["ZET-1", "", 2, "2026-11-12"]], head))  # nội dung trùng file đã xử lý
    assert "trùng" in inbox.scan()[0] and db.one("SELECT qty FROM inventory WHERE sku='ZET-1'")["qty"] == before - 2


# ---------- Mọi trang mới hiển thị được ----------
def test_all_new_pages_render(client, data):
    login(client)
    iid = db.one("SELECT id FROM inventory_imports ORDER BY id DESC LIMIT 1")["id"]
    wid = db.one("SELECT id FROM warranty_cases ORDER BY id DESC LIMIT 1")["id"]
    for url in ("/settings", f"/quotes/{data['quote']}", "/audit", "/snapshots", "/backup", "/skills", "/notifications",
                "/inventory", f"/inventory/import/{iid}", "/warranty", f"/warranty/{wid}", "/techspecs",
                "/inventory/export", "/inventory/template/sales", "/warranty/template", "/"):
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code)
    page = client.get("/settings").text
    assert "Vai trò phụ" in page and "Email gửi đi" in page
    assert "Tồn kho" in client.get("/").text  # menu mới
