"""Tính toán báo giá và xuất Excel / Word / PDF theo mẫu "Bao Gia BMD MAGIC LINK.xlsx"."""
import io
from datetime import datetime, timedelta
from pathlib import Path

from .. import timeutil
from .. import db
from ..config import CFG

Q = CFG["quote"]
LOGO = Path(__file__).resolve().parent.parent / "static" / "logo.png"


def compute(quote_id: int) -> dict:
    qt = db.one("SELECT * FROM quotes WHERE id=?", (quote_id,))
    items = db.q("SELECT * FROM quote_items WHERE quote_id=? ORDER BY id", (quote_id,))
    d = (qt["discount_pct"] or 0) / 100
    lines, gross, disc_total, vat_total = [], 0.0, 0.0, 0.0
    for it in items:
        # Giá trong CSDL (cột unit_usd giữ tên cũ) là VNĐ lấy từ file bảng giá: dùng nguyên, không nhân tỷ giá
        unit_vnd = it["unit_vnd_fixed"] if it["unit_vnd_fixed"] is not None else (it["unit_usd"] or 0)
        amount = unit_vnd * it["qty"]
        after = amount * (1 - d)
        vat = 0.0  # giá bảng giá bán lẻ ĐÃ GỒM VAT: không cộng VAT lên tổng thanh toán
        gross += amount
        disc_total += amount - after
        vat_total += vat
        lines.append({"item": it, "unit_vnd": unit_vnd, "amount": amount, "after": after, "vat": vat})
    net = gross - disc_total
    return {"lines": lines, "gross": gross, "discount": disc_total, "net": net, "vat": vat_total,
            "total": net + vat_total}


def _vnd(v):
    return f"{v:,.0f}".replace(",", ".")


# ---------- Đọc số thành chữ (tiếng Việt) ----------
_DIGIT = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]
_UNIT = ["", "nghìn", "triệu", "tỷ"]


def _read3(n: int, full: bool) -> str:
    """Đọc nhóm 3 chữ số; full=True khi không phải nhóm đầu (cần 'không trăm')."""
    h, t, u = n // 100, n // 10 % 10, n % 10
    out = []
    if h or full:
        out.append(f"{_DIGIT[h]} trăm")
    if t > 1:
        out.append(f"{_DIGIT[t]} mươi")
    elif t == 1:
        out.append("mười")
    elif u and (h or full):
        out.append("lẻ")
    if u:
        if t > 1 and u == 1:
            out.append("mốt")
        elif t >= 1 and u == 5:
            out.append("lăm")
        else:
            out.append(_DIGIT[u])
    return " ".join(out)


def vn_words(n) -> str:
    """Số tiền (đồng) -> chữ, viết hoa chữ đầu, vd 'Một triệu không trăm lẻ năm nghìn đồng.'"""
    n = int(round(n))
    if n <= 0:
        return "Không đồng."
    groups = []
    while n:
        groups.append(n % 1000)
        n //= 1000
    parts = []
    for i in range(len(groups) - 1, -1, -1):
        g = groups[i]
        if not g:
            continue
        unit = _UNIT[i] if i < 4 else f"{_UNIT[i - 3]} tỷ".strip()
        parts.append(" ".join(x for x in (_read3(g, i != len(groups) - 1), unit) if x))
    s = " ".join(parts) + " đồng."
    return s[0].upper() + s[1:]


# ---------- Mô hình dữ liệu dùng chung cho 3 định dạng ----------
def build_model(quote_id: int) -> dict:
    qt = db.one("SELECT * FROM quotes WHERE id=?", (quote_id,))
    cu = db.one("SELECT * FROM customers WHERE id=?", (qt["customer_id"],))
    pr = db.one("SELECT * FROM projects WHERE id=?", (qt["project_id"],))
    by = db.one("SELECT * FROM users WHERE id=?", (qt["created_by"],))
    c = compute(quote_id)
    created = timeutil.from_utc(qt["created_at"], None) if qt["created_at"] else timeutil.now()
    rows = []
    for n, ln in enumerate(c["lines"], 1):
        it = ln["item"]
        p = db.one("SELECT brand FROM products WHERE id=?", (it["product_id"],)) if it["product_id"] else None
        brand = (p["brand"] if p and p["brand"] else Q.get("default_brand", ""))
        origin = Q.get("origin", "")
        rows.append({"stt": n, "name": it["name"] or "", "sku": (it["sku"] or "").strip(),
                     "maker": f"{brand}/ {origin}".strip(" /"), "qty": it["qty"],
                     "unit": round(ln["unit_vnd"]), "amount": round(ln["amount"])})
    vats = {ln["item"]["vat_pct"] or 0 for ln in c["lines"]}
    vat_pct = vats.pop() if len(vats) == 1 else CFG.get("pricing", {}).get("vat", 10)
    contact = (cu["contact"] or "").strip()
    return {
        "number": qt["number"], "created": created, "valid_days": Q.get("validity_days", 7),
        "customer": cu["name"], "contact": contact, "address": cu["address"] or "",
        "project": pr["name"] if pr else "",
        "sender": by["full_name"] or by["username"], "sender_phone": by["phone"] or "",
        "sender_email": by["email"] or "", "fx": qt["fx"], "discount_pct": qt["discount_pct"] or 0,
        "rows": rows, "gross": c["gross"], "discount": c["discount"], "vat": c["vat"], "vat_pct": vat_pct,
        "total": c["total"], "words": vn_words(c["total"]),
    }


def _summary(m) -> list:
    """Các dòng tổng (nhãn, giá trị, đậm) theo mẫu; chỉ thêm chiết khấu khi có giảm giá."""
    out = [("Cộng thiết bị", m["gross"], True)]
    if m["discount"] > 0.5:
        out.append((f"Chiết khấu ({m['discount_pct']:g}%)", -m["discount"], False))
    out += [("Tổng cộng (đã bao gồm VAT)", m["total"], True)]
    return out


def _addr_lines(m):
    return [f"Kính gửi: {m['contact'] or m['customer']}", m["customer"] if m["contact"] else "",
            f"Địa chỉ: {m['address']}" if m["address"] else ""]


# ---------- Excel ----------
def export_xlsx(quote_id: int) -> bytes:
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XImage
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    m = build_model(quote_id)
    wb = Workbook()
    ws = wb.active
    ws.title = "BG1"
    for col, w in zip("ABCDEFG", (6.7, 25.3, 17.2, 17, 8.3, 16, 17)):
        ws.column_dimensions[col].width = w
    F = lambda **k: Font(name="Arial", size=k.pop("size", 10), **k)  # noqa: E731
    thin = Side(style="thin", color="000000")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="center")
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def put(ref, val, font=None, align=None, merge=None, border=None, fmt=None):
        if merge:
            ws.merge_cells(merge)
        c = ws[ref]
        c.value = val
        c.font = font or F()
        if align:
            c.alignment = align
        if fmt:
            c.number_format = fmt
        if border and merge:
            for row in ws[merge]:
                for cell in row:
                    cell.border = border
        elif border:
            c.border = border
        return c

    if LOGO.exists():
        img = XImage(str(LOGO))
        img.height, img.width = 45, 150
        ws.add_image(img, "A1")
        ws.row_dimensions[1].height = 38
    put("A2", "BÁO GIÁ", F(bold=True, size=18), center, "A2:G2")
    put("A3", f"(Số: {m['number']})", F(italic=True), center, "A3:G3")
    a = _addr_lines(m)
    put("A5", a[0], F(bold=True), wrap, "A5:D5")
    put("A6", a[1], F(bold=True), wrap, "A6:D6")
    put("A7", a[2], F(bold=True), wrap, "A7:D7")
    ws.row_dimensions[7].height = 40
    put("E5", f"Người gửi: {m['sender']}")
    put("E6", f"Mobile: {m['sender_phone']}" if m["sender_phone"] else "")
    put("E7", f"Email: {m['sender_email']}" if m["sender_email"] else "")
    put("E8", "Ngày BG:", F(bold=True))
    put("F8", m["created"].date(), fmt="dd/mm/yyyy", align=Alignment(horizontal="left"))
    if m["project"]:
        put("A8", f"Dự án: {m['project']}", F(bold=True), wrap, "A8:D8")
    put("A10", Q.get("intro", ""), F(bold=True), wrap, "A10:G10")

    heads = ["STT", "Tên thiết bị", "Order Code", "Hãng SX/\nXuất xứ", "SL", "Đơn giá\n(VNĐ)", "Thành tiền\n(VNĐ)"]
    fill = PatternFill("solid", fgColor="D9D9D9")
    for i, h in enumerate(heads):
        c = ws.cell(row=11, column=i + 1, value=h)
        c.font, c.alignment, c.border, c.fill = F(bold=True), center, box, fill
    ws.row_dimensions[11].height = 30
    money = '_(* #,##0_);_(* \\(#,##0\\);_(* "-"??_);_(@_)'
    r = 12
    for row in m["rows"]:
        vals = [row["stt"], row["name"], row["sku"], row["maker"], row["qty"], row["unit"], f"=E{r}*F{r}"]
        for i, v in enumerate(vals):
            c = ws.cell(row=r, column=i + 1, value=v)
            c.font, c.border = F(), box
            c.alignment = center if i in (0, 4) else wrap
            if i in (5, 6):
                c.number_format = money
        ws.row_dimensions[r].height = 30
        r += 1
    first, last = 12, r - 1
    sums = _summary(m)
    rows_at = {}
    for label, val, bold in sums:
        rows_at[label] = r
        put(f"A{r}", label, F(bold=True), Alignment(horizontal="left", vertical="center"), f"A{r}:F{r}", box)
        if label == "Cộng thiết bị":
            f = f"=SUM(G{first}:G{last})"
        elif label.startswith("Chiết khấu"):
            f = f"=-G{rows_at['Cộng thiết bị']}*{m['discount_pct']:g}/100"
        elif label.startswith("Thuế"):
            base = "+".join(f"G{rows_at[k]}" for k in rows_at if k != label)
            f = f"=({base})*{m['vat_pct']:g}/100"
        else:
            f = "=" + "+".join(f"G{rows_at[k]}" for k in rows_at if k != label)
        put(f"G{r}", f, F(bold=True), None, None, box, money)
        r += 1
    put(f"A{r}", "Bằng chữ: " + m["words"], F(italic=True), wrap, f"A{r}:G{r}")
    r += 2
    put(f"A{r}", "Ghi chú:", F(bold=True))
    r += 1
    for t in Q.get("terms", []):
        put(f"A{r}", "* " + t, F(), wrap, f"A{r}:G{r}")
        ws.row_dimensions[r].height = 28 if len(t) > 85 else 15
        r += 1
    put(f"A{r}", Q.get("issuer_name", ""), F(bold=True), None, f"A{r}:G{r}")
    r += 1
    if Q.get("bank_account"):
        put(f"A{r}", f"*   Tài khoản:         {Q['bank_account']}", F(bold=True), None, f"A{r}:G{r}")
        r += 1
    if Q.get("bank_name"):
        put(f"A{r}", f"     Ngân hàng:       {Q['bank_name']}", F(bold=True), wrap, f"A{r}:G{r}")
        ws.row_dimensions[r].height = 28
        r += 1
    put(f"A{r}", f"* Hiệu lực của Báo giá: Trong vòng {m['valid_days']:02d} ngày", F(), None, f"A{r}:G{r}")
    r += 1
    put(f"A{r}", Q.get("closing", ""), F(bold=True), None, f"A{r}:G{r}")
    r += 2
    put(f"D{r}", Q.get("issuer_name", ""), F(bold=True), center, f"D{r}:G{r}")
    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------- Word ----------
def export_docx(quote_id: int) -> bytes:
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt

    m = build_model(quote_id)
    d = docx.Document()
    d.styles["Normal"].font.name = "Arial"
    d.styles["Normal"].font.size = Pt(10)

    def para(text="", bold=False, size=None, align=None, italic=False):
        p = d.add_paragraph()
        if align is not None:
            p.alignment = align
        r = p.add_run(text)
        r.bold, r.italic = bold, italic
        if size:
            r.font.size = Pt(size)
        p.paragraph_format.space_after = Pt(2)
        return p

    if LOGO.exists():
        d.add_picture(str(LOGO), height=Cm(1.6))
    para("BÁO GIÁ", True, 18, WD_ALIGN_PARAGRAPH.CENTER)
    para(f"(Số: {m['number']})", False, 10, WD_ALIGN_PARAGRAPH.CENTER, True)
    head = d.add_table(rows=1, cols=2)
    left, right = head.rows[0].cells
    a = [x for x in _addr_lines(m) if x]
    if m["project"]:
        a.append(f"Dự án: {m['project']}")
    left.text = "\n".join(a)
    right.text = "\n".join(x for x in (f"Người gửi: {m['sender']}",
                                      f"Mobile: {m['sender_phone']}" if m["sender_phone"] else "",
                                      f"Email: {m['sender_email']}" if m["sender_email"] else "",
                                      f"Ngày BG: {m['created']:%d/%m/%Y}") if x)
    for cell in (left, right):
        for p in cell.paragraphs:
            for r in p.runs:
                r.font.size = Pt(10)
    para()
    para(Q.get("intro", ""), True)
    heads = ["STT", "Tên thiết bị", "Order Code", "Hãng SX/ Xuất xứ", "SL", "Đơn giá (VNĐ)", "Thành tiền (VNĐ)"]
    tbl = d.add_table(rows=1, cols=7)
    tbl.style = "Table Grid"
    for i, h in enumerate(heads):
        tbl.rows[0].cells[i].text = h
        for run in tbl.rows[0].cells[i].paragraphs[0].runs:
            run.bold = True
    for row in m["rows"]:
        cells = tbl.add_row().cells
        for i, v in enumerate([row["stt"], row["name"], row["sku"], row["maker"], row["qty"],
                               _vnd(row["unit"]), _vnd(row["amount"])]):
            cells[i].text = str(v)
            if i in (4, 5, 6):
                cells[i].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    for label, val, bold in _summary(m):
        cells = tbl.add_row().cells
        merged = cells[0].merge(cells[5])
        merged.text = label
        cells[6].text = _vnd(val)
        cells[6].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for c in (merged, cells[6]):
            for run in c.paragraphs[0].runs:
                run.bold = bold
    para()
    para("Bằng chữ: " + m["words"], italic=True)
    para("Ghi chú:", True)
    for t in Q.get("terms", []):
        para("* " + t)
    para(Q.get("issuer_name", ""), True)
    if Q.get("bank_account"):
        para(f"*   Tài khoản:         {Q['bank_account']}", True)
    if Q.get("bank_name"):
        para(f"     Ngân hàng:       {Q['bank_name']}", True)
    para(f"* Hiệu lực của Báo giá: Trong vòng {m['valid_days']:02d} ngày")
    para(Q.get("closing", ""), True)
    para()
    para(Q.get("issuer_name", ""), True, None, WD_ALIGN_PARAGRAPH.RIGHT)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ---------- PDF ----------
def _register_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    cands = [(Path("C:/Windows/Fonts/arial.ttf"), Path("C:/Windows/Fonts/arialbd.ttf")),
             (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
              Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))]
    for reg, bold in cands:
        if reg.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont("VN", str(reg)))
            pdfmetrics.registerFont(TTFont("VN-B", str(bold)))
            return "VN", "VN-B"
    return "Helvetica", "Helvetica-Bold"


def export_pdf(quote_id: int) -> bytes:
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    m = build_model(quote_id)
    f, fb = _register_fonts()
    st = ParagraphStyle("n", fontName=f, fontSize=9, leading=12)
    sb = ParagraphStyle("b", parent=st, fontName=fb)
    sr = ParagraphStyle("r", parent=st, alignment=2)
    title = ParagraphStyle("t", parent=sb, fontSize=17, leading=22, alignment=1)
    centre = ParagraphStyle("c", parent=st, alignment=1)
    P = lambda t, s=st: Paragraph(escape(str(t)), s)  # noqa: E731
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=12 * mm, bottomMargin=12 * mm)
    e = []
    if LOGO.exists():
        from reportlab.platypus import Image
        img = Image(str(LOGO), width=50 * mm, height=50 * mm * 60 / 179)
        img.hAlign = "LEFT"
        e += [img, Spacer(1, 2)]
    e += [P("BÁO GIÁ", title), Paragraph(f"<i>(Số: {escape(m['number'])})</i>", centre), Spacer(1, 6)]
    a = [x for x in _addr_lines(m) if x]
    if m["project"]:
        a.append(f"Dự án: {m['project']}")
    left = [P(a[0], sb)] + [P(x, sb if i == 0 else st) for i, x in enumerate(a[1:])]
    right = [P(f"Người gửi: {m['sender']}")]
    if m["sender_phone"]:
        right.append(P(f"Mobile: {m['sender_phone']}"))
    if m["sender_email"]:
        right.append(P(f"Email: {m['sender_email']}"))
    right.append(P(f"Ngày BG: {m['created']:%d/%m/%Y}", sb))
    hdr = Table([[left, right]], colWidths=[110 * mm, 72 * mm])
    hdr.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    e += [hdr, Spacer(1, 6), P(Q.get("intro", ""), sb), Spacer(1, 4)]
    data = [[P(h, ParagraphStyle("h", parent=sb, alignment=1)) for h in
             ["STT", "Tên thiết bị", "Order Code", "Hãng SX/ Xuất xứ", "SL", "Đơn giá (VNĐ)", "Thành tiền (VNĐ)"]]]
    for r in m["rows"]:
        data.append([str(r["stt"]), P(r["name"]), P(r["sku"]), P(r["maker"]), str(r["qty"]),
                     _vnd(r["unit"]), _vnd(r["amount"])])
    n_items = len(data) - 1
    sums = _summary(m)
    for label, val, bold in sums:
        data.append([P(label, sb), "", "", "", "", "", P(_vnd(val), ParagraphStyle("s", parent=sr, fontName=fb))])
    style = [("FONTNAME", (0, 0), (-1, -1), f), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
             ("GRID", (0, 0), (-1, -1), 0.4, colors.black), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#d9d9d9")),
             ("ALIGN", (0, 1), (0, n_items), "CENTER"), ("ALIGN", (4, 1), (-1, n_items), "RIGHT"),
             ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
    for i in range(len(sums)):
        row = n_items + 1 + i
        style.append(("SPAN", (0, row), (5, row)))
    t = Table(data, colWidths=[13 * mm, 40 * mm, 30 * mm, 30 * mm, 10 * mm, 27 * mm, 32 * mm], repeatRows=1)
    t.setStyle(TableStyle(style))
    e += [t, Spacer(1, 6), Paragraph(f"<i>Bằng chữ: {escape(m['words'])}</i>", st), Spacer(1, 6), P("Ghi chú:", sb)]
    for term in Q.get("terms", []):
        e.append(P("* " + term))
    e += [Spacer(1, 4), P(Q.get("issuer_name", ""), sb)]
    if Q.get("bank_account"):
        e.append(P(f"*   Tài khoản:         {Q['bank_account']}", sb))
    if Q.get("bank_name"):
        e.append(P(f"     Ngân hàng:       {Q['bank_name']}", sb))
    e += [P(f"* Hiệu lực của Báo giá: Trong vòng {m['valid_days']:02d} ngày"), P(Q.get("closing", ""), sb),
          Spacer(1, 12), P(Q.get("issuer_name", ""), ParagraphStyle("sg", parent=sb, alignment=2))]
    doc.build(e)
    return buf.getvalue()
