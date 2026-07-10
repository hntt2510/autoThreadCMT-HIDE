# Threads Control Panel

Ứng dụng web desktop-local để điều phối nhiều pipeline tương tác Threads. Đây là app độc lập: không import crawler, JSONL, XLSX hay report của project khác.

## Cài đặt và chạy

Yêu cầu: Windows, Python 3.11+, `uv`, Google Chrome Stable.

```powershell
cd D:\HOCTAP\latvat\crawlInsight\autoCMT
uv sync
uv run python main.py
```

Mở [http://127.0.0.1:8765](http://127.0.0.1:8765). Database SQLite được tạo tại `instance/threads_control.db`.

## Tạo và login profile

1. Bấm **Phân quyền profiles**.
2. Thêm `DECOR`, `FITNESS`, `HUB`, `NANG` hoặc profile khác cùng username Threads dự kiến.
3. Bấm **Login**. App mở Chrome bằng persistent profile riêng.
4. Tự đăng nhập, tự xử lý OTP/checkpoint và mở đúng trang profile Threads.
5. Bấm **Xác nhận**, nhập username đang thấy trong browser.

Profile mặc định nằm tại:

```text
%LOCALAPPDATA%\ThreadsCommunityTool\profiles\<profile-name>
```

App không đọc Chrome `Default/Profile 1/...`, không đọc/export cookie, không tạo `storage_state` và không log session. Không chạy đồng thời hai pipeline dùng cùng profile; pipeline thứ hai chờ queue `account:<profile-name>`.

## Tạo và chạy pipeline

Trong tab **Giao diện**, bấm **Thêm bản ghi** rồi chọn profile, username, keyword/source URL, template, persona, số lượng và mode. Có thể chạy từng dòng, nhiều dòng đã chọn hoặc toàn bộ.

Các mode:

- `DISCOVER_ONLY`: đọc live trên browser và lưu candidate; không tạo/đăng nội dung.
- `DRAFT_ONLY`: phân tích structured output, tạo draft và đưa vào approval queue; không đăng.
- `APPROVAL_ASSISTED`: draft bài người khác luôn chờ duyệt. **Approve** chỉ khóa nội dung; **Đăng đã duyệt** là xác nhận thứ hai mới thực hiện write action.
- `OWN_POST_AUTOMATION`: chỉ cho phép auto-action khi ownership khớp, context có grounding, confidence cao và không có risk flag. Hide spam còn bắt buộc top-level reply, external domain ngoài allowlist và confidence ≥ 0.99. Thiếu tín hiệu sẽ chuyển approval. Auto-write mặc định tắt.

Discovery hỗ trợ Threads search theo keyword và URL Threads công khai (post/profile/activity/mention URL). Không dùng private API, JWT hay dữ liệu crawler cũ.

## AI structured output

Mặc định `ai_provider=rules`, chạy local để phân loại intent/risk và tạo structured `AIAnalysis`; fallback này luôn đưa write action qua approval. Muốn dùng OpenAI Responses API:

```powershell
$env:OPENAI_API_KEY = Read-Host -MaskInput "OPENAI_API_KEY"
uv run python main.py
```

Sau đó chọn `openai` tại tab **Cấu hình**. API key chỉ đọc từ biến môi trường, không lưu SQLite hoặc log. Model routing mặc định:

- light: `gpt-5.4-nano`
- medium/draft: `gpt-5.4-mini`
- reasoning/risk mơ hồ: `gpt-5.4`
- safety: `omni-moderation-latest`

Có thể override bằng `THREADS_AI_LIGHT_MODEL`, `THREADS_AI_MEDIUM_MODEL`, `THREADS_AI_REASONING_MODEL`.

## Approval, pause và log

- **Chờ duyệt** hiển thị bài gốc, context, draft, confidence, risk flags và reason.
- `Approve`, `Edit`, `Reject`, `Skip` không publish.
- Chỉ nút **Đăng đã duyệt** sau confirmation mới publish comment thật.
- `Pause/Resume/Stop/Retry` hoạt động theo pipeline.
- **Dừng tất cả** bật kill switch; lần chạy tiếp theo trong UI sẽ reset kill switch có chủ đích.
- Ba execution lỗi liên tiếp trên cùng account mở circuit breaker account.
- Tab **Luồng thao tác** và **Live log** hiển thị account, step, keyword, URL, decision, retry và lỗi đã redaction.

Nếu selector không detect được username, pipeline chuyển sang bước `manual_account_confirmation`; mở tab **Luồng thao tác** và bấm **Xác nhận account**. Sai username dừng cứng.

## Package và backup

- **Xuất package**: JSON versioned gồm pipeline, settings, profile mapping; không gồm browser/session.
- **Nhập package**: app bỏ qua đường dẫn profile từ file và resolve lại thư mục an toàn local.
- Endpoint `/api/package/backup` tạo backup SQLite trong `backups/`.
- **Xóa config** xóa database config/log, không xóa thư mục Chrome profile.

## Xử lý lỗi

- Session hết hạn: bấm **Login** lại trên đúng profile.
- Profile lock: đóng Chrome/pipeline đang dùng profile đó; không xóa Chrome lock và không kill process.
- Không tìm thấy Chrome: cài Google Chrome Stable.
- Username mismatch: login đúng account hoặc sửa profile mapping; pipeline không tiếp tục chỉ vì browser đã login.
- Muốn login sạch: đóng app/Chrome rồi chỉ xóa profile riêng dưới `ThreadsCommunityTool\profiles`, không xóa Chrome profile chính.

Không chia sẻ hoặc commit `instance/`, `backups/` hay thư mục profile; chúng chứa lịch sử vận hành hoặc session nhạy cảm.

## Kiểm thử

```powershell
uv run python -m pytest tests\test_control_panel.py -q
node --check static\app.js
```

Unit/API tests không truy cập Threads thật và không publish action.
