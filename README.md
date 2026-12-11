# Magic Link Demo

Chạy: bấm đúp `start_demo.bat` (lần đầu tự tạo môi trường, cài thư viện, và tải mô hình AI trong `config.toml` nếu máy chưa có; mặc định `qwen2.5:7b` và `bge-m3`), rồi mở http://localhost:8765 (đổi cổng tại mục `[server] port` trong `config.toml`).

Đăng nhập mẫu: `admin / admin123` (bắt buộc đổi), `giamdoc`, `sales1`, `sales2`, `marketing` (mật khẩu `demo123`).

- Truy cập từ điện thoại/máy khác: `http://<IP-máy>:8765`, mở cổng 8765 trong Windows Firewall.
- Cấu hình (mô hình, VAT, ngưỡng chiết khấu 17%, mẫu báo giá): `config.toml`.
- Dữ liệu (CSDL, file gốc, ảnh, bản xuất): thư mục `data/`; sao lưu bằng cách chép thư mục này.
- Danh mục sản phẩm đồng bộ từ magiclink.vn: mục Cài đặt, hoặc `.venv\Scripts\python -m app.services.magiclink_import`.
- Phông chữ nằm sẵn trong `app/static/fonts/` nên giao diện chạy được khi không có Internet.
- Kiểm thử tự động (LLM giả, không cần Ollama): `.venv\Scripts\python -m pytest tests`.

Tính năng theo phương án chính thức (bổ sung, không đổi tính năng gốc): mã báo giá `<STT>-<MM>-<YYYY>-<TênKH>-MagicLink` và hộp thoại xác nhận sản phẩm, Tech Specs đóng gói theo báo giá, Tồn kho (nhập bán hàng ngày, xuất Excel, email 08:00 thứ Hai), Bảo hành chủ động + nhắc lịch, thư mục giám sát `data/inbox/`, đa vai trò (thêm vai trò Kỹ thuật), Audit Log, Snapshot/Rollback, Skill YAML, sao lưu mã hóa 02:00, khóa IP sau 5 lần đăng nhập sai. Cấu hình SMTP/người nhận ở mục Cài đặt. Gmail tự động (bộ lọc 4 lớp) để làm sau: xem `docs/GHI_CHU_GMAIL_SAU_TRIEN_KHAI.md`. Sau khi cập nhật code cần `pip install -r requirements.txt` rồi khởi động lại.

Kịch bản trình diễn: Nạp dữ liệu → Duyệt → Kho sản phẩm → Cập nhật giá → Khách hàng → Báo giá → Gợi ý → Marketing → Phân quyền.
