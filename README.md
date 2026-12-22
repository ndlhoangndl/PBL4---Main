# SmartDoor AIoT

## Chạy Dashboard

1. Cài Python 3.12 (64-bit).
2. Chạy `start_server.bat` ở thư mục gốc hoặc `run.bat` trong `smartdoor-server`.
3. Mở `http://127.0.0.1:8000/`. Chọn camera và phương thức mở cửa trên thanh điều khiển.

Dashboard hỗ trợ nhận diện khuôn mặt và đọc mã sáu chữ số. Với mic ESP32-S3, nạp `firmware/esp32_mic_capture/esp32_mic_capture.ino`, tạo `wifi_config.h` từ file mẫu trong cùng thư mục, rồi chọn **Micro cửa** trên web. Có thể dùng micro máy tính thay thế.

## Model giọng nói

Whisper cần các file `config.json`, `tokenizer.json`, `vocabulary.txt` và `model.bin` trong `smartdoor-server/models/Model 4/`. File `model.bin` lớn nên không lưu trong Git; chép file này từ thư mục model cục bộ trước khi dùng xác thực bằng giọng nói. Các model khuôn mặt nằm trong `smartdoor-server/models/`.

## Cấu hình và firmware

`wifi_config.h` chứa thông tin Wi-Fi và IP LAN máy chủ; không đưa file có mật khẩu lên Git. Dùng `wifi_config.example.h` làm mẫu. Camera cửa và máy chủ cần cùng mạng có thể truy cập lẫn nhau. ESP32-S3 dùng mic I2S tại GPIO 41 (BCLK), GPIO 42 (WS), GPIO 40 (SD).
