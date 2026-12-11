"""Skill Profiles: cấu hình ánh xạ/quy tắc nằm trong skills/*.yaml, tách khỏi mã nguồn lõi.

Chưa có file thì tự sinh file mặc định (giá trị mặc định tái hiện đúng hành vi hiện tại). File YAML sai cú pháp
không làm hỏng ứng dụng: hệ thống dùng lại giá trị mặc định và báo lỗi ở trang Skill.
"""
import copy
from datetime import datetime

import yaml

from .. import timeutil
from ..config import SKILLS_DIR

HEADER = "# Skill Profile Magic Link. Sửa trên trang Cài đặt > Skill (có lưu phiên bản) hoặc sửa tay rồi tải lại trang.\n"

DEFAULTS: dict[str, dict] = {
    "inventory_skill": {
        "columns": {  # cụm từ (không dấu) nhận diện cột tiêu đề trong file Excel
            "sku": ["sku", "order code", "ma sp", "ma hang", "ma san pham", "part", "model", "code"],
            "name": ["ten", "name", "san pham", "thiet bi", "hang hoa"],
            "qty": ["sl", "qty", "quantity", "so luong", "ton kho", "ton"],
            "date": ["ngay", "date"],
            "note": ["ghi chu", "note"],
        },
        "export": {"sheet": "Ton kho", "filename": "ton_kho_moi_nhat.xlsx", "directory": ""},
        "weekly_email": {
            "subject": "Báo cáo tồn kho tuần {week} - Magic Link",
            "body": "Kính gửi các bộ phận,\n\nĐính kèm là file tồn kho chốt cuối tuần {week}.\n\nHệ thống Magic Link (tự động)",
        },
        "auto_apply_folder": True,  # file bán hàng thả vào inbox/sales: tự trừ tồn nếu mọi dòng khớp đúng SKU
    },
    "warranty_skill": {
        "statuses": ["Mới tiếp nhận", "Đang kiểm tra", "Gửi hãng", "Hoàn tất / Trả thiết bị"],
        "remind_every_days": 7,  # nhắc định kỳ khi chưa đặt lịch hẹn
        "columns": {
            "sku": ["sku", "order code", "ma sp", "ma hang", "model"],
            "name": ["ten", "name", "thiet bi", "san pham"],
            "serial": ["serial", "s n", "sn", "so seri"],
            "customer": ["khach hang", "customer", "don vi"],
            "issue": ["loi", "tinh trang", "mo ta", "issue", "van de"],
            "date": ["ngay", "date", "tiep nhan"],
        },
    },
    "techspec_skill": {
        "allowed_hosts": ["blackmagicdesign.com"],  # chỉ tải từ các tên miền này (chống SSRF)
        "page_templates": ["https://www.blackmagicdesign.com/products/{family}/techspecs"],
        "max_pdf_mb": 40,
        "timeout_seconds": 20,
    },
    "email_routing_rules": {  # CHƯA DÙNG: dành cho bộ lọc Gmail 4 lớp, triển khai sau khi cài trên máy khách
        "status": "deferred",
        "sender_whitelist": [],
        "subject_patterns": {"pricing": ["gia", "bang gia"], "sales": ["ban hang"], "warranty": ["bao hanh"]},
        "attachment_required_columns": {"sales": ["sku", "qty"], "pricing": ["sku"]},
    },
}


def _path(name: str):
    if name not in DEFAULTS:
        raise KeyError(name)
    return SKILLS_DIR / f"{name}.yaml"


def ensure_files():
    for name, d in DEFAULTS.items():
        p = _path(name)
        if not p.exists():
            p.write_text(HEADER + yaml.safe_dump(d, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load(name: str) -> dict:
    ensure_files()
    try:
        data = yaml.safe_load(_path(name).read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError("gốc YAML phải là một mapping")
    except (yaml.YAMLError, ValueError, OSError):
        return copy.deepcopy(DEFAULTS[name])
    return _merge(DEFAULTS[name], data)


def read_text(name: str) -> str:
    ensure_files()
    return _path(name).read_text(encoding="utf-8")


def validate(text: str) -> str | None:
    try:
        d = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return f"YAML sai cú pháp: {e}"
    return None if isinstance(d, dict) else "Nội dung phải là một mapping (khóa: giá trị)"


def save_text(name: str, text: str) -> str | None:
    """Lưu skill. Trả thông báo lỗi nếu không hợp lệ; luôn giữ bản cũ trong skills/_versions/."""
    err = validate(text)
    if err:
        return err
    p = _path(name)
    ver = SKILLS_DIR / "_versions"
    ver.mkdir(exist_ok=True)
    if p.exists():
        (ver / f"{name}.{timeutil.now():%Y%m%d_%H%M%S_%f}.yaml").write_text(p.read_text(encoding="utf-8"),
                                                                           encoding="utf-8")
    p.write_text(text, encoding="utf-8")
    return None


def versions(name: str) -> list[str]:
    ver = SKILLS_DIR / "_versions"
    return sorted((f.name for f in ver.glob(f"{name}.*.yaml")), reverse=True) if ver.exists() else []


def restore(name: str, filename: str) -> str | None:
    f = SKILLS_DIR / "_versions" / filename
    if filename not in versions(name) or not f.is_file():
        return "Không tìm thấy phiên bản"
    return save_text(name, f.read_text(encoding="utf-8"))
