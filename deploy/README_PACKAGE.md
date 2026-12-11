# MagicLink-Deploy

Gói mã nguồn để dựng lại hệ thống Magic Link (FastAPI + SQLite + Ollama) trên máy mới. Không chứa dữ liệu, khóa hay mật khẩu của máy phát triển.

## Cài trên Ubuntu (3 bước)
```bash
sudo ubuntu-drivers install && sudo reboot        # nếu có GPU NVIDIA; kiểm tra: nvidia-smi
sudo bash deploy/ubuntu/install.sh --lan-cidr 192.168.1.0/24   # đổi dải LAN cho đúng
# ghi lại mật khẩu admin tạm được in ra, rồi mở http://<IP máy chủ>:8765
```
Sau đó **chép `/opt/magiclink-ai/backup.key` ra nơi an toàn**.

Hướng dẫn đầy đủ (cấu hình, truy cập từ xa, sao lưu/khôi phục, nâng cấp, sự cố, nghiệm thu): `docs/HUONG_DAN_TRIEN_KHAI.md`.

## Kiểm tra gói
- `MANIFEST.txt` liệt kê từng tệp kèm SHA-256: `sha256sum -c <(awk '/^[0-9a-f]{64}  /' MANIFEST.txt)`.
- Chạy thử bộ kiểm thử (không cần Ollama): `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m pytest tests -q`.

## Tạo lại gói từ mã nguồn phát triển
`python scripts/make_deploy_package.py <thư mục đích> --force` (chạy trong thư mục MagicLink-Demo).
