# iKeyDesktop — Xem màn hình iPhone lên Windows & Gán phím HUD (iOS 26.5.2)

Ứng dụng Windows 11 mã nguồn mở giúp hiển thị màn hình iPhone qua cáp USB (tương thích 3uTools / iTunes) và gán bàn phím, chuột vào các nút cảm ứng trên màn hình game (WASD joystick, lia camera bằng chuột có chỉnh riêng độ nhạy X/Y, lưu hồ sơ `.cfg`).

> **Lưu ý:** Kiểm tra quy định của trò chơi trước khi sử dụng công cụ điều khiển bên ngoài.

---

## Tính năng chính (v0.2.0 — Pro 60 FPS H.264 & Giữ phím liên tục)

* **Hình ảnh 60 FPS H.264 phần cứng qua cáp USB (`iKeyStream` + `PyAV`):** Tận dụng bộ mã hóa VideoToolbox H.264 trên chip Apple A15/A16/A17 gửi qua cổng USB `9200` (ReplayKit Broadcast Extension), giải mã không trễ khung hình (`SLICE`), tự tắt MJPEG trên WDA để giải phóng CPU cho cảm ứng! (Vẫn giữ WDA MJPEG `9100` làm dự phòng tự động).
* **Cảm ứng đa điểm nhị phân tốc độ cao (`IKTouchSocketServer` cổng `8200`):** Nhúng máy chủ socket nhị phân trực tiếp trong `WebDriverAgentRunner-iOS.ipa` hỗ trợ giữ phím WASD / nút bắn **liên tục không nhấp nhả** (stateful `DOWN`/`MOVE`/`UP` tách riêng từng ngón tay) và tự động fallback sang chế độ Batch nếu phiên bản iOS yêu cầu.
* **Kết nối USB tương thích iOS 17–26.5.2 (`pymobiledevice3`):** Tự động quét iPhone, nạp Developer Disk Image (`mounter auto-mount`), mở RemoteXPC tunnel (`remote tunneld`), tự nhận diện Bundle ID cài từ Sideloadly, khởi chạy WDA và chuyển tiếp cả 4 cổng USB (`8100`, `8200`, `9100`, `9200`) mà không đụng driver 3uTools/iTunes.
* **Trình chỉnh sửa HUD trực quan (`F2`):** Kéo thả nút trực tiếp lên màn hình iPhone, chuột phải để thêm nhanh nút phím / cụm WASD / tâm chuột camera, nút **Xoay 90°** và tự động xoay theo hướng game.
* **Di chuyển WASD & Lia camera bằng chuột (FPS Aim Lock):** Khóa con trỏ trong khung game bằng Win32 `ClipCursor`, bật/tắt nhanh bằng phím `` ` `` (hoặc `Esc`), chỉnh riêng **Độ nhạy ngang (X)** và **Độ nhạy dọc (Y)**, lưu/nạp hồ sơ **`.cfg`**.

---

## Hướng dẫn cài đặt v0.2.0 (2 file `.ipa` — vừa khít 3 App ID của Sideloadly miễn phí!)

1. **Push mã nguồn mới lên GitHub (Repo Public)** -> vào tab **Actions** chạy 2 workflow macOS:
   * **`Build WebDriverAgent Pro IPA (with Low-Latency Touch Socket 8200)`** -> tải **`WebDriverAgentRunner-iOS.ipa`** *(1 App ID)*.
   * **`Build iKeyStream 60FPS H.264 IPA (for Sideloadly)`** -> tải **`iKeyStream-iOS.ipa`** *(2 App ID — gồm app chính + Broadcast Extension)*.
2. **Cài cả 2 file `.ipa` bằng Sideloadly** vào iPhone 14 *(tổng 3/3 App ID miễn phí)* -> vào *Cài đặt -> Cài đặt chung -> Quản lý VPN & Thiết bị* bấm **Tin cậy**.
3. **Trên Windows 11:** chạy lại `setup_windows.bat` (để cài thêm `av` giải mã H.264), sau đó mở `run_windows.bat` -> bấm **Kết nối & Điều khiển**.
4. **Bật hình ảnh 60 FPS:** Mở app **iKeyStream** trên iPhone -> bấm nút tròn xanh -> chọn **Bắt đầu phát sóng** -> mở Free Fire. iKeyDesktop sẽ tự chuyển thanh trạng thái sang **`Video: H.264 60FPS (USB)`** và **`Touch: Socket 8200 (Giữ liên tục)`**!

---

## Hướng dẫn cài đặt từ A–Z (Windows 11 + iPhone 14 iOS 26.5.2 + GitHub)

### Bước 1: Đưa mã nguồn lên GitHub (Repo Public) và tải file `.ipa`

1. Tạo một repository **Public** mới trên tài khoản GitHub của bạn (ví dụ `ikey-desktop`).
2. Push toàn bộ thư mục dự án này lên nhánh `main`:
   ```powershell
   git init
   git add .
   git commit -m "Initial iKeyDesktop"
   git branch -M main
   git remote add origin https://github.com/<TEN_GITHUB_CUA_BAN>/ikey-desktop.git
   git push -u origin main
   ```
3. Mở repo trên GitHub -> tab **Actions** -> chọn workflow **"Build WebDriverAgent IPA (for Sideloadly)"** -> bấm **Run workflow** (chạy trên máy ảo macOS miễn phí của GitHub, mất ~3–5 phút).
4. Khi chạy xong, tải Artifact **`WebDriverAgentRunner-iOS-IPA`** về máy Windows và giải nén để lấy file **`WebDriverAgentRunner-iOS.ipa`**.

*(Tùy chọn: Bạn cũng có thể chạy workflow **"Build Windows x64 App (iKeyDesktop)"** trong tab Actions để tải bản `.exe` đóng gói sẵn mà không cần chạy bằng Python).*

---

### Bước 2: Cài file `.ipa` lên iPhone 14 bằng Sideloadly (Apple ID miễn phí)

1. Đảm bảo máy Windows đã cài **3uTools** (hoặc iTunes bản web Apple) và **Sideloadly**.
2. Cắm iPhone 14 vào máy tính bằng cáp Lightning tốt, mở khóa máy và bấm **Tin cậy máy tính này (Trust)**.
3. Kiểm tra đã bật **Chế độ nhà phát triển (Developer Mode)** trong *Cài đặt -> Quyền riêng tư & Bảo mật*.
4. Mở **Sideloadly**, kéo thả file **`WebDriverAgentRunner-iOS.ipa`** vào, đăng nhập Apple ID của bạn và bấm **Start**.
5. Sau khi cài xong trên iPhone, vào **Cài đặt -> Cài đặt chung -> Quản lý VPN & Thiết bị** -> chọn email Apple ID của bạn -> bấm **Tin cậy (Trust)**.

*(Lưu ý: Với Apple ID miễn phí, cần cắm máy ký lại qua Sideloadly mỗi 7 ngày).*

---

### Bước 3: Chạy iKeyDesktop trên Windows 11

#### Cách A — Chạy trực tiếp bằng Python (Khuyên dùng để dễ test & chỉnh nhanh)
1. Bấm đúp file **`setup_windows.bat`** (chỉ cần chạy 1 lần đầu để tạo `.venv` và cài `PySide6`, `pymobiledevice3`, `requests`).
2. Bấm đúp file **`run_windows.bat`** — bấm **Yes** khi Windows hỏi quyền **Administrator** *(bắt buộc để mở RemoteXPC tunnel cho iOS 26.5.2)*.

#### Cách B — Chạy file `.exe` build từ GitHub Actions
1. Giải nén **`iKeyDesktop-Windows-x64.zip`**.
2. Bấm đúp **`Run_iKeyDesktop_Admin.bat`**.

---

### Bước 4: Kết nối và chơi game

1. Mở ứng dụng **iKeyDesktop** -> bấm **Quét USB** để chọn iPhone 14.
2. Để trống ô *Bundle ID WDA* (phần mềm sẽ tự tìm app WebDriverAgent cài bằng Sideloadly) -> bấm **Kết nối & Điều khiển**.
3. Khi màn hình iPhone hiện lên máy tính:
   * Mở game (ví dụ Free Fire) trên iPhone và xoay ngang máy. Nếu tọa độ chưa khớp chiều ngang, bấm **Đồng bộ xoay màn hình**.
   * Ở chế độ **Chỉnh HUD (`F2`)**: kéo thả từng nút (`LMB`, `RMB`, `WASD`, `Space`, `C`, `G`...) đúng vào nút HUD trong game, sau đó bấm **Lưu .cfg**.
   * Bấm **`F2`** chuyển sang **Chế độ Chơi game**.
   * Nhấn phím **`` ` ``** (nút dưới phím `Esc`) để **khóa chuột và lia camera**. Nhấn **`` ` ``** hoặc **`Esc`** lần nữa để mở khóa chuột.

---

## Xử lý nhanh lỗi thường gặp trên iOS 26.5.2

* **Báo lỗi Tunnel / Permission Denied trên Windows:** Đảm bảo bạn chạy app bằng **`run_windows.bat`** với quyền **Administrator** (góc trên bên phải hiện nhãn xanh **`Admin OK`**).
* **WDA dừng sớm (`xcuitest` exit ngay):** Kiểm tra đã vào *Cài đặt -> Cài đặt chung -> Quản lý VPN & Thiết bị* bấm **Tin cậy** app WebDriverAgent chưa, hoặc chứng chỉ 7 ngày Sideloadly đã hết hạn.
* **Lần đầu nạp Developer Disk Image hơi lâu:** `pymobiledevice3 mounter auto-mount` cần kết nối Internet lần đầu để tải Developer Disk Image khớp với iOS 26.5.2.
* **Khởi chạy thử không cần iPhone:** Chạy `run_windows.bat --demo` hoặc bấm nút **Chế độ Demo** trong app.

---

## Lộ trình Giai đoạn 2 (Nâng cấp tối ưu FPS)

Kiến trúc điều khiển cảm ứng đã được tách riêng qua lớp trừu tượng `TouchBackend` (`src/ikey_desktop/core/touch_backend.py`). Ở giai đoạn 2, sau khi bản WDA chuẩn chạy ổn định trên iPhone 14 (iOS 26.5.2) của bạn, ta có thể bổ sung thêm một backend socket nhị phân độ trễ thấp trong `.ipa` (giữ ngón tay chạm liên tục không nhấc giữa các nhịp) mà không cần viết lại giao diện hay file `.cfg`.
