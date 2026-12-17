# Mango Client 2.3.0 — Setup.exe

File cài đặt duy nhất cho máy Windows mới: copy 1 file
`MangoClient-Setup-2.3.0.exe` sang máy đó, nhập tài khoản + mật khẩu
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
| `MangoClientSetup.cs` | GUI cài đặt (bản chuẩn + bản CustomHost qua `#if CUSTOM_HOST`) |
| `build_client_setup.ps1` | Build exe trên Windows (có encoding guard + version guard) |
| `install_client.ps1` | Script cài thật (chạy trong exe): runtime, code, config, Task, Uninstall |
| `uninstall_client.ps1` | Gỡ bỏ |
| `app.manifest` | Yêu cầu quyền Admin cho exe |
| `INVESTIGATION-215-217.md` | Điều tra gốc lỗi cài 2.1.5/2.1.6/2.1.7 (báo mã lỗi 1) |

## Build (trên PC1)

Mở PowerShell tại thư mục `client-setup-2.0` của repo trên PC1:

```powershell
# Bản chuẩn — C# truyền Server host mặc định để cài zero-input
powershell -ExecutionPolicy Bypass -File .\build_client_setup.ps1

# Bản CustomHost — thêm ô nhập Server host/cổng lúc cài
powershell -ExecutionPolicy Bypass -File .\build_client_setup.ps1 -CustomHost
```

Kết quả:

| Lệnh | Exe ra |
|---|---|
| (không tham số) | `MangoClient-Setup-2.3.0.exe` |
| `-CustomHost` | `MangoClient-Setup-2.3.0-CustomHost.exe` |

Cả hai bản dùng **cùng code client 2.3.0** (cùng `MangoClient-2.3.0.zip`
nhúng trong exe); chỉ khác C# được biên dịch với `/define:CUSTOM_HOST`
để hiện thêm 2 ô nhập. Kèm theo mỗi exe là SHA-256 in ra lúc build —
ghi lại để đối chiếu.

## Encoding guard + version guard + CustomHost guard (từ 2.1.8, sau điều tra 2.1.5–2.1.7)

`build_client_setup.ps1` **dừng build ngay (throw)** nếu:

- `install_client.ps1` hoặc `uninstall_client.ps1` không phải
  **UTF-8 BOM + CRLF sạch** (thiếu BOM, có `\r\r\n`, có dòng LF đơn),
  hoặc `Parser::ParseFile()` báo lỗi. (Hồi quy 2.1.5: file nguồn trên
  PC1 bị ghi lại thành `\r\r\n`, CR=940/LF=470 — xem
  `INVESTIGATION-215-217.md`.)
- Version yêu cầu (`-Version`, mặc định `2.3.0`) không khớp ở mọi chỗ:
  `VERSION` trong `mangoclient/__init__.py` và
  `mangoengine/server_tools.py`, chuỗi `Mango Client 2.3.0` trong
  `MangoClientSetup.cs` và `install_client.ps1`, `$clientVersion`
  fallback trong `install_client.ps1`. (Lỗi 2.1.5: exe build-dir nhúng
  nhầm script 2.1.6.)
- File `.ps1` trong stage/zip khác byte-exact file nguồn (SHA-256), hoặc
  resource `MangoClient.zip` trong exe khác file zip vừa đóng gói.
- Bản CustomHost: exe không được chứa host/tên riêng cá nhân (guard quét chuỗi ASCII + UTF-16LE trong exe; có là build dừng ngay).

Guard chạy bằng PowerShell nên **chỉ kiểm chứng được thật khi build
trên PC1** (file `.ps1` phải là UTF-8 BOM + CRLF sạch lúc build).

## Bản CustomHost — cài vào Server khác mặc định

Dùng khi máy con cần enroll vào một Mango Server khác (vd Server test, Server mới, IP LAN).

- Lúc cài, **BẮT BUỘC nhập Server host** (để trống sẽ báo lỗi và dừng cài đặt) và **Cổng** (mặc định `8443`).
  Chỉ nhập host/IP trần — không `https://`, không `:cổng`, chưa hỗ trợ
  IPv6 ở ô này.
- Giá trị nhập được C# truyền sang `install_client.ps1` bằng tham số
  `-ServerHost` / `-ServerPort`; script ghi vào `server-client.json`
  (`server_host`, `server_port`, `use_tls=true`). Bản chuẩn truyền `-ServerHost` mặc định từ C# nên **hành vi không đổi** (cài zero-input).
- Chạy trực tiếp script cũng được:
  `.\install_client.ps1 -ServerHost "192.168.1.10" -ServerPort 8443 ...`

### Luồng enroll không cần mã (2.3.0) dùng đúng host đã nhập

- `client-2.0/client/mangoclient/config.py` — `server_enroll_url` dựng
  URL từ `server_host` / `server_port` / `use_tls` đọc từ
  `server-client.json`: `{scheme}://{server_host}:{server_port}/api/enroll`.
- `client-2.0/client/mangoclient/agent.py` — `enroll(config, token="",
  ...)` POST tới đúng URL đó; không có token thì payload **không chứa**
  field `enrollment_token` (enroll không cần mã, máy vào pending chờ
  duyệt). Token chỉ gửi kèm khi được truyền qua `--enroll-token` /
  `MANGO_ENROLL_TOKEN` (tương thích Server cũ).
- `client-2.0/client/run_client.py` — máy chưa có danh tính hợp lệ
  (thiếu `machine_id`/`machine_secret`, hoặc secret không giải mã
  được) thì xóa `enrollment_token` cũ con sót + danh tính dở dang rồi
  tự enroll; máy đã có danh tính thì giữ nguyên, không enroll lại.
  `ServerLink` sau đó nối WebSocket tới `server_ws_url`, cũng dựng từ
  cùng 3 trường host/port/tls.
- Vậy máy cài bằng bản CustomHost sẽ enroll (pending) lên đúng Server
  đã nhập, rồi Quản trị viên duyệt trên dashboard của Server đó.

## Cài trên máy mới (Quản trị viên / người cài)

1. Copy file exe (chuẩn hoặc CustomHost) sang máy mới, nhấp đúp (bấm Yes
   nếu hỏi quyền Admin).
2. Nhập **tên tài khoản + mật khẩu** dùng để điều khiển giao diện khi
   cần. (Bản CustomHost: nhập thêm Server host/cổng trước.)
3. Bấm **Cài đặt** (không cần mã đăng ký), đợi chạy xong. Mở dashboard
   của Server, tìm máy ở mục chờ duyệt, bấm Duyệt. (Cài đè lên máy đã
   duyệt thì máy nối tiếp luôn, không hiện pending mới.)

## Trạng thái

- Code 2.3.0 (chuẩn + CustomHost, enroll không cần mã; sửa gốc lỗi ACL: chỉ siết thư mục gốc, reset các mục con thừa kế từ gốc, kiểm chứng ACL file mẫu chứa SYSTEM, bước 7 thất bại báo cài chưa hoàn tất thay vì xong giả) trong repo; build trên PC1, test trên máy test trước khi phát hành (cả bản chuẩn và CustomHost đều có ô nhập Server hostname/cổng, để trống hoặc host ví dụ phải lỗi rõ ràng + để trống host phải lỗi rõ ràng; máy mới hiện pending không cần mã, cài đè máy đã duyệt giữ nguyên danh tính).
