# iKeyDesktop — Xem màn hình iPhone lên Windows & Gán phím HUD (iOS 26.5.2)

Ứng dụng Windows 11 mã nguồn mở giúp hiển thị màn hình iPhone qua cáp USB (tương thích 3uTools / iTunes) và gán bàn phím, chuột vào các nút cảm ứng trên màn hình game (WASD joystick, lia camera bằng chuột có chỉnh riêng độ nhạy X/Y, lưu hồ sơ `.cfg`).

> **Lưu ý:** Kiểm tra quy định của trò chơi trước khi sử dụng công cụ điều khiển bên ngoài.

---

## Tính năng chính (Giai đoạn 1 — Bản chạy thực tế)

* **Kết nối USB tương thích iOS 17–26.5.2 (`pymobiledevice3`):** Tự động quét iPhone, nạp Developer Disk Image (`mounter auto-mount`), mở RemoteXPC tunnel (`remote tunneld`), tự nhận diện Bundle ID cài từ Sideloadly, khởi chạy WebDriverAgent và chuyển tiếp cổng USB `8100` / `9100` (không đụng driver 3uTools/iTunes).
* **Hiển thị màn hình qua cáp USB:** Nhận luồng MJPEG trực tiếp từ WDA cổng `9100`, chỉnh được FPS (tối đa 60), chất lượng JPEG và tỉ lệ thu phóng ngay trong app.
* **Trình chỉnh sửa HUD trực quan (`F2`):** Kéo thả nút trực tiếp lên màn hình iPhone, chuột phải để thêm nhanh nút phím / cụm WASD / tâm chuột camera.
* **Di chuyển WASD & Chạy nhanh:** Hỗ trợ 8 hướng chuẩn hóa vector chéo, tùy chỉnh bán kính vòng joystick và phím Shift chạy nhanh.
* **Lia camera bằng chuột (FPS Aim Lock):** Khóa con trỏ trong khung game bằng Win32 `ClipCursor`, bật/tắt nhanh bằng phím `` ` `` (hoặc `Esc`), chỉnh riêng **Độ nhạy ngang (X)** và **Độ nhạy dọc (Y)**, tự reset biên vùng lia để xoay 360° không bị kẹt mép.
* **Hồ sơ phím `.cfg`:** Lưu / nạp / chia sẻ bố cục phím, tích hợp sẵn hồ sơ **Free Fire mặc định cho iPhone 14** (`profiles/free_fire_default.cfg`).
* **Chế độ Demo:** Cho phép mở phần mềm và thử chỉnh HUD / WASD / lia chuột ngay cả khi chưa cắm iPhone.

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
