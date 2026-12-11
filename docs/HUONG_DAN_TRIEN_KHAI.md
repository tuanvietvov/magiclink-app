# Hướng dẫn triển khai Magic Link trên máy chủ Ubuntu

Áp dụng cho Ubuntu 24.04 / 26.04 LTS, ứng dụng chạy một tiến trình FastAPI + SQLite, AI chạy bằng Ollama (`qwen2.5:7b` và `bge-m3`).

## 1. Yêu cầu máy chủ
| Mục | Tối thiểu | Khuyến nghị |
|---|---|---|
| CPU / RAM | 4 nhân / 16 GB | 8 nhân / 32 GB |
| GPU | NVIDIA 8 GB VRAM (chạy hai mô hình cùng lúc) | RTX 3060 12 GB trở lên |
| Ổ đĩa | 30 GB trống (mô hình ~7 GB, dữ liệu, sao lưu) | SSD 100 GB + ổ sao lưu riêng |
| Mạng | Internet khi cài (tải gói, mô hình) và khi tải Tech Specs | IP LAN cố định |
| Người dùng đồng thời | 4–5 | |

Không có GPU thì vẫn chạy được nhưng việc đọc bảng giá bằng AI rất chậm.

## 2. Cấu trúc gói `MagicLink-Deploy`
```
app/                    mã ứng dụng (FastAPI, giao diện, dịch vụ)
scripts/                bootstrap_customer.py, restore_backup.py, reconcile_retail_pdf.py
tests/                  bộ kiểm thử (pytest), không cần Ollama
deploy/ubuntu/          install.sh, magiclink.service, ollama-override.conf, healthcheck.sh, Caddyfile.example
config.toml             cấu hình mẫu cho máy khách
requirements.txt        thư viện đã chốt phiên bản
docs/                   tài liệu này và ghi chú Gmail
MANIFEST.txt            danh sách tệp và mã SHA-256 để kiểm tra gói không bị hỏng
```
Gói **không** chứa dữ liệu, khóa hay mật khẩu nào của máy phát triển.

## 3. Cài đặt (khoảng 20–40 phút, phần lớn là tải mô hình)
1. Cài Ubuntu, cập nhật, cài driver NVIDIA rồi khởi động lại:
   ```bash
   sudo apt update && sudo apt -y upgrade
   sudo ubuntu-drivers install && sudo reboot
   nvidia-smi          # phải thấy tên GPU
   ```
2. Chép thư mục `MagicLink-Deploy` lên máy chủ (USB hoặc `scp -r`), vào thư mục đó và chạy:
   ```bash
   sudo bash deploy/ubuntu/install.sh --lan-cidr 192.168.1.0/24
   ```
   Thay `192.168.1.0/24` bằng dải mạng LAN văn phòng. Tuỳ chọn khác xem đầu file `install.sh` (`--port`, `--with-libreoffice`, `--skip-models`, `--skip-ufw`...).
3. Cuối script in **mật khẩu tạm của `admin`** (cũng lưu ở `/root/magiclink-first-admin.txt`). Ghi lại rồi xoá file đó.
4. Mở `http://<IP máy chủ>:8765`, đăng nhập `admin` và đổi mật khẩu theo yêu cầu.
5. **Chép `/opt/magiclink-ai/backup.key` ra nơi an toàn** (USB, kho mật khẩu). Mất khóa thì không giải mã được bản sao lưu.

Script làm các việc: cài gói hệ thống, đặt múi giờ `Asia/Ho_Chi_Minh`, tạo tài khoản hệ thống `magiclink`, chép mã vào `/opt/magiclink-ai`, tạo môi trường Python, cài Ollama (script chính thức từ ollama.com) kèm cấu hình giữ cả hai mô hình trên GPU, tải mô hình, tạo tài khoản quản trị, tạo khóa sao lưu, đăng ký dịch vụ `magiclink` tự khởi động, bật UFW (chỉ SSH và LAN vào cổng 8765).

## 4. Cấu hình sau cài đặt (đăng nhập bằng admin)
- **Cài đặt > Người dùng:** tạo tài khoản thật cho từng người, gán vai trò chính và vai trò phụ (Giám đốc, Kinh doanh, Kỹ thuật, Marketing). Các tài khoản demo đã bị vô hiệu hóa sẵn.
- **Cài đặt > Email gửi đi (SMTP):** máy chủ SMTP, tài khoản, người nhận báo cáo tồn kho Thứ Hai 08:00, thư mục xuất file tồn kho (nếu là thư mục mạng, xem mục 7). Bấm "Gửi thử báo cáo tồn kho".
- **`/opt/magiclink-ai/config.toml`:** thông tin công ty/tài khoản ngân hàng trong mục `[quote]`, ngưỡng chiết khấu cần duyệt, `[backup] copy_to` (ổ dự phòng). Sửa xong chạy `sudo systemctl restart magiclink`.
- **Nạp bảng giá:** trang Nạp dữ liệu, tải PDF/Excel bảng giá, duyệt từng dòng. Với PDF bảng giá bán lẻ nên đối chiếu thêm:
  ```bash
  cd /opt/magiclink-ai && sudo -u magiclink .venv/bin/python -m scripts.reconcile_retail_pdf <file.pdf>          # chạy thử
  cd /opt/magiclink-ai && sudo -u magiclink .venv/bin/python -m scripts.reconcile_retail_pdf <file.pdf> --apply  # ghi thật
  ```
- Nhập khách hàng, lịch sử mua hàng, tồn kho đầu kỳ từ file Excel mẫu (các trang tương ứng có file mẫu để tải).
- Thư mục giám sát `data/inbox/{pricing,sales,warranty}`: thả file vào là hệ thống tự xử lý (quét mỗi phút).

## 5. Truy cập từ xa (chọn một)
- **Tailscale (khuyến nghị cho 4–5 người):** cài Tailscale trên máy chủ và máy nhân viên, nhân viên vào `http://<tên-máy-trong-tailnet>:8765`. Mở UFW cho giao diện `tailscale0`: `sudo ufw allow in on tailscale0 to any port 8765 proto tcp`.
- **Cloudflare Tunnel + OTP email:** tên miền phụ qua Cloudflare, chạy `cloudflared` trỏ về `http://127.0.0.1:8765`, bật Cloudflare Access (OTP email công ty). Không cần mở cổng nào trên modem.
- Cả hai cách: không mở cổng trực tiếp trên modem/router. Khi dùng Cloudflare hoặc Caddy hãy đặt trong `config.toml`: `host = "127.0.0.1"` và `https_only = true`, rồi restart dịch vụ.
- HTTPS tự quản bằng tên miền: dùng `deploy/ubuntu/Caddyfile.example`.
- Không dùng ngrok cho môi trường chính thức.

## 6. Vận hành hằng ngày
| Việc | Lệnh |
|---|---|
| Xem trạng thái tổng thể | `bash /opt/magiclink-ai/deploy/ubuntu/healthcheck.sh` |
| Xem log ứng dụng | `journalctl -u magiclink -f` |
| Khởi động lại | `sudo systemctl restart magiclink` |
| Xem mô hình đang nằm trên GPU | `ollama ps` và `nvidia-smi` |
| Sao lưu tay | Cài đặt > Sao lưu & lịch tự động > Sao lưu ngay |

Việc tự động: sao lưu mã hóa **02:00** hằng ngày (giữ 14 bản trong `/opt/magiclink-ai/backups`), email tồn kho **08:00 Thứ Hai**, nhắc bảo hành **08:30** hằng ngày, quét thư mục giám sát mỗi phút. Giờ chạy theo múi giờ của máy chủ. Trang Cài đặt > Sao lưu hiển thị lần chạy gần nhất và lỗi nếu có.

### Khôi phục từ bản sao lưu
```bash
sudo systemctl stop magiclink
cd /opt/magiclink-ai
sudo -u magiclink .venv/bin/python -m scripts.restore_backup backups/magiclink_YYYYMMDD_HHMMSS.mlbak /tmp/khoiphuc
# /tmp/khoiphuc chứa magiclink.db, skills/ và data/... ; kiểm tra rồi chép đè vào /opt/magiclink-ai/data
sudo cp /tmp/khoiphuc/magiclink.db /opt/magiclink-ai/data/magiclink.db
sudo chown -R magiclink:magiclink /opt/magiclink-ai/data
sudo systemctl start magiclink
```
Cần đúng `backup.key` đã dùng khi sao lưu. Hãy thử khôi phục ít nhất một lần khi nghiệm thu.

### Nâng cấp phiên bản
Chép gói mới lên máy chủ rồi chạy lại `sudo bash deploy/ubuntu/install.sh` (cùng tham số). Script chỉ thay mã nguồn và thư viện, **không** đụng `data/`, `skills/`, `backups/`, `backup.key`, `config.toml`. Nếu có cấu hình mới, bản mẫu nằm ở `config.toml.new`. Nên bấm "Sao lưu ngay" trước khi nâng cấp.

## 7. Thư mục mạng cho file tồn kho
Dịch vụ chạy trong hộp bảo vệ nên chỉ ghi được vào `/opt/magiclink-ai`. Để xuất ra thư mục khác (ví dụ ổ chia sẻ Samba đã mount ở `/mnt/chia-se`):
```bash
sudo systemctl edit magiclink     # thêm 2 dòng sau rồi lưu
#   [Service]
#   ReadWritePaths=/mnt/chia-se
sudo systemctl restart magiclink
```
Rồi nhập `/mnt/chia-se` vào ô "Thư mục xuất file tồn kho" ở Cài đặt. Tài khoản `magiclink` phải có quyền ghi vào thư mục đó.

## 8. Chuyển dữ liệu từ máy cũ (tuỳ chọn)
Trên máy cũ, dừng ứng dụng rồi chép `data/magiclink.db`, `data/files/`, `data/images/` sang `/opt/magiclink-ai/data/` của máy mới (dừng dịch vụ `magiclink` trước, chép xong chạy `chown -R magiclink:magiclink` và khởi động lại). Tài khoản demo trong CSDL cũ có thể còn hoạt động: kiểm tra ở Cài đặt > Người dùng và vô hiệu hóa hoặc đổi mật khẩu.

## 9. Xử lý sự cố
| Hiện tượng | Kiểm tra |
|---|---|
| Không vào được trang | `healthcheck.sh`; `sudo ufw status` (có dòng cho dải LAN và cổng 8765); `journalctl -u magiclink -n 50` |
| Đọc bảng giá lỗi/chậm | `ollama ps` (mô hình có nằm trên GPU), `nvidia-smi`; `ollama list` có đủ `qwen2.5:7b` và `bge-m3` |
| Gợi ý sản phẩm không có điểm ngữ nghĩa | Cài đặt > "Tính embedding cho N sản phẩm còn thiếu" |
| Không gửi được email | Cài đặt > Email, "Gửi thử báo cáo"; nếu chưa cấu hình, thư lưu dạng `.eml` trong `data/outbox/mail` |
| Không tải được Tech Specs | Máy chủ cần ra được blackmagicdesign.com; có thể tải PDF tay ở trang Tech Specs |
| Quên mật khẩu admin | `cd /opt/magiclink-ai && sudo -u magiclink .venv/bin/python -c "from app import auth, db; print(auth.reset_password(db.one(\"SELECT id FROM users WHERE username='admin'\")['id']))"` (in mật khẩu tạm, buộc đổi lại) |
| Đăng nhập báo bị khóa | Sai quá 5 lần sẽ khóa IP 30 phút; chờ hoặc `sudo systemctl restart magiclink` không mở khóa, cần xóa bảng `login_attempts` (`sqlite3 data/magiclink.db "DELETE FROM login_attempts"`) |

## 10. Checklist nghiệm thu
- [ ] `healthcheck.sh` báo "TẤT CẢ ỔN"; khởi động lại máy chủ, dịch vụ tự chạy lại.
- [ ] Đăng nhập từng vai trò: Marketing/Kỹ thuật không thấy giá; Kinh doanh chỉ thấy khách của mình.
- [ ] Tạo một báo giá thật: mã đúng `<STT>-<MM>-<YYYY>-<TênKH>-MagicLink`, giá khớp bảng giá, tổng đúng, xuất Excel/Word/PDF.
- [ ] Gõ tên sản phẩm chưa chính xác ở "Thêm nhanh theo danh sách": hệ thống bắt chọn mã.
- [ ] Tổng hợp Tech Specs cho báo giá: tải được zip có mục lục.
- [ ] Nhập file bán hàng ngày: tồn kho trừ đúng; file tồn kho xuất ra thư mục chỉ định; "Gửi thử báo cáo tồn kho" thành công.
- [ ] Thêm ca bảo hành, đặt lịch hẹn, nhận thông báo nhắc.
- [ ] Sao lưu ngay, rồi **khôi phục thử** vào thư mục khác thành công; `backup.key` đã được chép ra ngoài.
- [ ] Mật khẩu mặc định không còn; ngrok không chạy; cổng 8765 không mở ra Internet.

## 11. Bảo mật tóm tắt
- UFW chặn mọi kết nối vào trừ SSH và dải LAN; Ollama chỉ nghe ở `127.0.0.1`.
- Mật khẩu băm Argon2id; khóa IP 30 phút sau 5 lần sai; Audit Log mọi thao tác nhạy cảm (Giám sát > Nhật ký).
- Sao lưu mã hóa AES-256-GCM; khóa nằm ngoài thư mục dữ liệu.
- Mật khẩu SMTP lưu trong CSDL ở dạng chữ thường (như bản demo): giữ quyền thư mục `data/` là 700 và dùng tài khoản SMTP riêng, quyền hạn chế.
- Gmail tự động (bộ lọc 4 lớp) chưa có: xem `docs/GHI_CHU_GMAIL_SAU_TRIEN_KHAI.md`.
