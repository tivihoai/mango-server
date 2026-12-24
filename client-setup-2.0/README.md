# Mango Client 2.3.3 — Setup.exe

File cài đặt duy nhất cho máy Windows mới: copy 1 file
`MangoClient-Setup-2.3.3.exe` sang máy đó, nhập tài khoản + mật khẩu
(dùng để điều khiển giao diện khi cần), bấm **Cài đặt**. **Không cần
mã đăng ký** (2.2.3 — form cài không còn ô nhập mã): máy chưa có danh
tính tự enroll và hiện pending chờ duyệt; cài đè lên máy đã duyệt
(config còn `machine_id` + `machine_secret`) thì giữ nguyên danh tính,
nối tiếp không enroll lại. Config có nhưng danh tính thiếu/hỏng thì
installer xóa `enrollment_token` cũ + danh tính dở dang, client enroll
mới (pending). Tham số `-EnrollToken` của `install_client.ps1` vẫn
được nhận để tương thích lệnh cài cũ nhưng bị bỏ qua. Client chạy
bằng SYSTEM lúc Windows khởi động nên điều khiển được bằng lệnh
cmd/powershell ngay cả khi chưa ai đăng nhập. Máy sẽ hiện pending trên
dashboard cho Quản trị viên duyệt.

## File trong thư mục này

| File | Để làm gì |
|---|---|
| `MangoClientSetup.cs` | GUI cài đặt public duy nhất; luôn yêu cầu nhập Server host/cổng |
| `build_client_setup.ps1` | Build exe trên Windows (có encoding guard + version guard) |
| `install_client.ps1` | Script cài thật (chạy trong exe): runtime, code, config, Task, Uninstall |
| `uninstall_client.ps1` | Gỡ bỏ |
| `app.manifest` | Yêu cầu quyền Admin cho exe |
| `INVESTIGATION-215-217.md` | Điều tra gốc lỗi cài 2.1.5/2.1.6/2.1.7 (báo mã lỗi 1) |

## Build

```powershell
powershell -ExecutionPolicy Bypass -File .\build_client_setup.ps1 -RuntimeZip ..\build\runtime\MangoRuntime-win64.zip
```

Public release chỉ có một `MangoClient-Setup-2.3.3.exe`. Tên
`-CustomHost` cũ chỉ là alias tương thích lịch sử và không còn được
phát hành riêng. Installer public không nhúng host của operator: host
để trống, host ví dụ và host riêng đều bị guard từ chối. Bản
Preconfigured là bản nội bộ, không đưa vào repo/release public.

## Encoding guard + version guard + CustomHost guard (từ 2.1.8, sau điều tra 2.1.5–2.1.7)

`build_client_setup.ps1` **dừng build ngay (throw)** nếu:

- `install_client.ps1` hoặc `uninstall_client.ps1` không phải
  **UTF-8 BOM + CRLF sạch** (thiếu BOM, có `\r\r\n`, có dòng LF đơn),
  hoặc `Parser::ParseFile()` báo lỗi. (Hồi quy 2.1.5: file nguồn trên
  PC1 bị ghi lại thành `\r\r\n`, CR=940/LF=470 — xem
  `INVESTIGATION-215-217.md`.)
- Version yêu cầu (`-Version`, mặc định `2.3.3`) không khớp ở mọi chỗ:
  `VERSION` trong `mangoclient/__init__.py` và
  `mangoengine/server_tools.py`, chuỗi `Mango Client 2.3.3` trong
  `MangoClientSetup.cs` và `install_client.ps1`, `$clientVersion`
  fallback trong `install_client.ps1`. (Lỗi 2.1.5: exe build-dir nhúng
  nhầm script 2.1.6.)
- File `.ps1` trong stage/zip khác byte-exact file nguồn (SHA-256), hoặc
  resource `MangoClient.zip` trong exe khác file zip vừa đóng gói.
- Bản CustomHost: exe không được chứa host/tên riêng cá nhân (guard quét chuỗi ASCII + UTF-16LE trong exe; có là build dừng ngay).

Guard chạy bằng PowerShell nên **chỉ kiểm chứng được thật khi build
trên PC1** (file `.ps1` phải là UTF-8 BOM + CRLF sạch lúc build).

## Server host

- Lúc cài bắt buộc nhập Server host và cổng (mặc định `8443`).
- Chỉ nhập host/IP trần, không `https://` và không `:cổng`.
- Host đã nhập được ghi vào `server-client.json` và dùng cho enroll,
  WebSocket và heartbeat.

## Cài trên máy mới (Quản trị viên / người cài)

1. Copy file exe public sang máy mới, nhấp đúp (bấm Yes
   nếu hỏi quyền Admin).
2. Nhập **tên tài khoản + mật khẩu** dùng để điều khiển giao diện khi
   cần. (Nhập Server host/cổng trước.)
3. Bấm **Cài đặt** (không cần mã đăng ký), đợi chạy xong. Mở dashboard
   của Server, tìm máy ở mục chờ duyệt, bấm Duyệt. (Cài đè lên máy đã
   duyệt thì máy nối tiếp luôn, không hiện pending mới.)

## Trạng thái

- Code 2.3.3 (một bản public, enroll không cần mã; sửa gốc lỗi ACL: chỉ siết thư mục gốc, reset các mục con thừa kế từ gốc, kiểm chứng ACL file mẫu chứa SYSTEM, bước 7 thất bại báo cài chưa hoàn tất thay vì xong giả) trong repo; build trên PC1, test trên máy test trước khi phát hành (installer public có ô nhập Server hostname/cổng, để trống hoặc host ví dụ phải lỗi rõ ràng + để trống host phải lỗi rõ ràng; máy mới hiện pending không cần mã, cài đè máy đã duyệt giữ nguyên danh tính).
