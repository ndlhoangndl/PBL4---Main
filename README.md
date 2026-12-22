# SmartDoor AIoT

## Chạy Dashboard

1. Cài Python 3.12 (64-bit).
2. Chạy `start_server.bat` ở thư mục gốc hoặc `run.bat` trong `smartdoor-server`.
3. Mở `http://127.0.0.1:8000/`. Chọn camera và phương thức mở cửa trên thanh điều khiển.

Dashboard hỗ trợ nhận diện khuôn mặt và đọc mã sáu chữ số. Chọn **Micro cửa** để thu qua INMP441 hoặc dùng micro máy tính.

## Model giọng nói

Whisper cần các file `config.json`, `tokenizer.json`, `vocabulary.txt` và `model.bin` trong `smartdoor-server/models/Model 4/`. File `model.bin` lớn nên không lưu trong Git; chép file này từ thư mục model cục bộ trước khi dùng xác thực bằng giọng nói. Các model khuôn mặt nằm trong `smartdoor-server/models/`.

## Cấu hình và firmware

Dùng `wifi_config.example.h` làm mẫu cho `wifi_config.h` và giữ file chứa mật khẩu ở máy của bạn. ESP32-S3 chạy sketch tích hợp tự tìm SmartDoor qua UDP 42100 trên cùng mạng LAN. ESP32-S3 dùng mic I2S tại GPIO 41 (BCLK), GPIO 42 (WS), GPIO 40 (SD).

### Nạp một bo ESP32-S3 WROOM CAM theo sơ đồ Freenove FNK0085

1. Tạo hoặc chỉnh `wifi_config.h` ở thư mục gốc. Điền `WIFI_SSID` và `WIFI_PASSWORD`.
2. Mở `sketch_nov9a/sketch_nov9a.ino` trong Arduino IDE. Chọn **ESP32S3 Dev Module**, Arduino ESP32 core 3.x, bật **OPI PSRAM** và chọn **Flash Size** theo bo thực tế. Tắt **USB CDC On Boot** và nạp bằng cổng **USB–UART**. Sketch dùng ArduinoJson 7, WebSockets và ESP8266Audio.
3. Khởi động lại SmartDoor trên máy tính và mở dashboard. Khi tìm thấy server, Serial Monitor hiện `[LAN] Tim thay SmartDoor`. Nếu Windows Firewall chặn dò tìm, cho phép tiến trình Python nhận UDP 42100 trên mạng riêng. Bo gửi ảnh JPEG và báo trạng thái MC-38. Server dùng model phát hiện khuôn mặt để báo có khách.
4. Nhấn **GPIO2** để chuyển giữa khuôn mặt và đọc mã sáu số. Khi chuyển bằng nút GPIO2, mic INMP441 tự thu trong 7 giây sau khoảng 2 giây chuẩn bị. Đọc từng số khi dashboard báo **Đang thu**. Nếu chọn chế độ từ web, dùng nút **Micro cửa** để bắt đầu thu. GPIO1 mở cửa từ bên trong. Sau khi cửa đã mở rồi đóng lại, MC-38 kích hoạt đếm 5 giây để khóa chốt.

Sketch `firmware/esp32_mic_capture/esp32_mic_capture.ino` dành cho bo mic riêng. Với một ESP32-S3 chạy sketch tích hợp, chỉ nạp `sketch_nov9a/sketch_nov9a.ino`.
