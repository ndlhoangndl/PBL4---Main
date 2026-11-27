# SmartDoor AIoT

Server chạy nhận diện khuôn mặt ở chế độ FACE_ONLY. Board ESP32-S3 WROOM CAM dùng chung Wi-Fi cho hai kênh WebSocket. Camera tích hợp gửi JPEG qua `/ws/esp32`, còn bộ điều khiển cửa giao tiếp qua `/ws/esp32-control`.

## Chạy dự án sau khi tải mã nguồn

1. Trên GitHub, chọn đúng nhánh của nhóm trước khi tải. Mã nguồn và các model ONNX đã có trong repo.
2. Cài Python và Arduino IDE. Cài gói board **esp32 by Espressif Systems** và các thư viện Arduino ở phần nạp firmware bên dưới.
3. Nếu dùng ESP đã nạp của nhóm, đặt bản sao khóa thiết bị hiện tại vào `smartdoor-server/.device-key` qua kênh riêng. ESP vẫn cần vào được mạng Wi-Fi đã lưu trên board.
4. Nếu nạp ESP với cấu hình mới, tạo khóa trong PowerShell tại thư mục dự án:

   ```powershell
   python -c "from pathlib import Path; import secrets; p = Path('smartdoor-server/.device-key'); p.write_text(secrets.token_hex(32), encoding='ascii') if not p.exists() else None"
   Get-Content .\smartdoor-server\.device-key
   ```

   Sao chép `wifi_config.example.h` thành `sketch_nov9a/wifi_config.h`. Điền Wi-Fi đang dùng và chép cùng khóa vào `SMARTDOOR_DEVICE_KEY`. Giữ hai file cấu hình thật trên máy.
5. Chạy `smartdoor-server/run.bat` để cài thư viện Python và mở dashboard. Máy mới tự nạp thành viên và mẫu nhận diện từ `smartdoor-server/face-members.seed.sqlite` ở lần chạy đầu. File này chỉ chứa hồ sơ thành viên và mẫu nhận diện. Dữ liệu đang dùng trên máy đã thiết lập sẽ được giữ nguyên.

## Nạp firmware cho board tích hợp camera

1. Tắt nguồn trước khi chuyển dây theo bảng GPIO bên dưới. Firmware dùng sơ đồ camera S3-EYE, xác định từ bố cục của board ESP32-S3 WROOM CAM.
2. Mở `sketch_nov9a/sketch_nov9a.ino` bằng Arduino IDE. Chọn **ESP32S3 Dev Module**, **Flash Size 16MB**, **OPI PSRAM**, **Huge APP (3MB)** và **Upload Speed 115200**. Dùng cổng USB–UART của board, được Windows nhận là CH343.
   Trên máy đã có Arduino CLI tại `.build/arduino-cli/arduino-cli.exe`, có thể dùng `nap_smartdoor.bat` để biên dịch và chọn cổng COM.
3. Sketch cần các thư viện **WebSockets**, **ArduinoJson 7** và **ESP8266Audio**. Đặt `wifi_config.h` cạnh file .ino. Dùng thông tin Wi-Fi 2,4 GHz và khóa thiết bị trùng với `smartdoor-server/.device-key` hoặc biến môi trường `SMARTDOOR_DEVICE_KEY`. ESP tự tìm server bằng mDNS, còn `SERVER_IP` và `SERVER_PORT` là địa chỉ dự phòng.
4. Chạy `smartdoor-server/run.bat` và mở http://127.0.0.1:8000/. Trên Windows, cho phép TCP 8000 từ `LocalSubnet` và UDP 5353 từ `LocalSubnet` vào Python chạy server. Quy tắc TCP không cần gắn với một IP cụ thể. Đặt ESP32-S3 và laptop trên cùng mạng nội bộ. Serial Monitor 115200 sẽ hiện `[Discovery] SmartDoor mDNS` khi tìm được server và `[Camera] First JPEG sent` khi đã gửi ảnh.
5. Đăng ký khuôn mặt trên dashboard. Khi tới trong phạm vi 50 cm, camera phải thấy một khuôn mặt hợp lệ trong ba khung hình mới liên tiếp để server cấp quyền.

## Đấu dây ngoài cho ESP32-S3 WROOM CAM

| Tín hiệu | GPIO mới |
| --- | --- |
| Servo Signal | 1 |
| HC-SR04 TRIG | 39 |
| HC-SR04 ECHO qua cầu phân áp | 14 |
| Nút trong / MC-38 | 19 / 20 |
| LED / buzzer | 21 / 38 |
| MAX98357A BCLK / LRC / DIN | 41 / 42 / 47 |

Tháo dây tín hiệu của INMP441 khỏi GPIO14, 15 và 16 trước khi cấp nguồn. GPIO15/16 thuộc camera, GPIO14 dùng cho ECHO. GPIO38/39 nối tới khe microSD, vì vậy để trống khe thẻ khi dùng firmware này. GPIO19/20 dùng cho nút/MC-38, nên cắm cổng USB–UART CH343 khi nạp và xem log. Giữ cầu phân áp ECHO và GND chung.

ESP32-S3 khóa lại sau 10 giây kể từ khi MC-38 báo cửa đã đóng. Nếu người dùng chưa đẩy cửa ra, board khóa lại theo thời gian chờ trên dashboard, mặc định 5 giây. Nút bên trong được xử lý tại board. Hai mẫu MP3 phát theo kết quả xác thực.
