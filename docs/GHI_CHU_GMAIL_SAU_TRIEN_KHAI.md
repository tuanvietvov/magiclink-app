# Ghi chú: phần Gmail để bổ sung sau khi cài trên máy khách

Quyết định (16/11/2026): bộ nhận email tự động **chưa triển khai** ở bản này. Phần đã có sẵn và phần còn lại như sau.

## Đã có (không đổi)
- Nút “Cập nhật từ email” ở trang Nạp dữ liệu (`services/gmail.py`, worker kind `gmail`): đọc IMAP, lọc người gửi, lưu tệp PDF/Excel, loại trùng bằng SHA-256, đi qua bước duyệt.
- Cài đặt Gmail (địa chỉ, App Password, người gửi cho phép) ở trang Cài đặt.

## Chưa làm — cần bổ sung khi có tài khoản Gmail thật trên máy khách
1. **Quét Gmail tự động mỗi 2 phút**: thêm job `gmail_poll` vào `services/scheduler.py` (hiện chỉ có `inbox_scan`, `backup`, `stock_email`, `warranty_remind`) và nhánh tương ứng trong `worker._run_extra`.
2. **Bộ phân loại 4 lớp** (mục 3.2 phương án), đọc quy tắc từ `skills/email_routing_rules.yaml` (file đã được tạo, `status: deferred`):
   - Lớp 1: người gửi nằm trong danh sách tài khoản/whitelist **và** vai trò có quyền cập nhật loại dữ liệu đó (ví dụ Kỹ thuật không được gửi file ghi đè bảng giá). Dùng `auth.effective_roles`.
   - Lớp 2: tiền tố/từ khóa tiêu đề → luồng pricing / sales / customers / warranty.
   - Lớp 3: LLM (qwen2.5:7b qua `llm.chat_json`) trích ngày áp dụng, tên dự án, ghi chú và đối chiếu chéo với tiêu đề.
   - Lớp 4: kiểm tra tên file, cột bắt buộc theo skill tương ứng; sai cấu trúc thì từ chối nạp và **gửi email phản hồi lỗi** cho người gửi (dùng `services/mailer.send`).
3. **Chuyển tiếp** file đã qua kiểm duyệt vào đúng luồng có sẵn: pricing → `documents` (như `inbox._pricing`), sales → `inventory.stage`, warranty → `warranty.import_xlsx`. Các hàm này đã dùng chung với Watched Folder nên chỉ cần gọi lại.
4. Cần từ Magic Link: Gmail hệ thống + App Password, danh sách whitelist, quy ước từ khóa tiêu đề/tên file, danh sách email nhận báo cáo.
5. Kiểm thử: thêm test với IMAP giả (mẫu: `tests/test_zz_features.py::test_watched_folders` cho phần chuyển tiếp).

## Lưu ý bảo mật khi bật
- App Password đang lưu dạng chữ thường trong bảng `settings` (cùng cách với bản demo). Khi triển khai chính thức nên chuyển sang biến môi trường/`.env`.
- Không bao giờ ghi giá hoặc ghi đè bảng giá từ email mà bỏ qua bước duyệt (nguyên tắc 1 và 2 của phương án).
