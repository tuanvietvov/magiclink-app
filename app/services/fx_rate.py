"""Tỷ giá USD/VND: tự lấy từ Vietcombank (bán ra), cho phép sửa tay."""
import re
from datetime import datetime

import httpx

from .. import timeutil
from .. import db
from ..config import CFG

URL = "https://portal.vietcombank.com.vn/Usercontrols/TVPortal.TyGia/pXML.aspx"


def get_fx() -> tuple[float, str]:
    v = db.get_setting("fx_rate")
    note = db.get_setting("fx_note", "")
    if v:
        return float(v), note
    return float(CFG["pricing"]["default_usd_vnd"]), "mặc định trong config.toml"


def set_manual(rate: float):
    db.set_setting("fx_rate", str(rate))
    db.set_setting("fx_note", f"nhập tay lúc {timeutil.now():%d/%m/%Y %H:%M}")


def parse_vcb(xml: str) -> float | None:
    m = re.search(r'<Exrate[^>]*CurrencyCode="USD"[^>]*>', xml) or re.search(r'<Exrate[^>]*Code="USD"[^>]*>', xml)
    if not m:
        return None
    s = re.search(r'Sell="([\d.,]+)"', m.group(0))
    if not s:
        return None
    return float(s.group(1).replace(",", ""))


def refresh() -> tuple[bool, str]:
    """Trả (thành công, thông báo). Lỗi mạng không làm hỏng tỷ giá hiện có."""
    try:
        r = httpx.get(URL, timeout=10, follow_redirects=True)
        r.raise_for_status()
        rate = parse_vcb(r.text)
        if not rate or rate < 1000:
            return False, "Không đọc được tỷ giá từ nguồn công khai"
        db.set_setting("fx_rate", str(rate))
        db.set_setting("fx_note", f"Vietcombank bán ra, cập nhật {timeutil.now():%d/%m/%Y %H:%M}")
        return True, f"Đã cập nhật tỷ giá: {rate:,.0f}"
    except Exception as e:  # noqa: BLE001
        return False, f"Không lấy được tỷ giá ({type(e).__name__}); giữ tỷ giá hiện tại"
