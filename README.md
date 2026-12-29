# SmartDoor AIoT

## Chạy Dashboard

1. Cài Python 3.12 (64-bit).
2. Chạy `start_server.bat` ở thư mục gốc hoặc `run.bat` trong `smartdoor-server`.
3. Mở `http://127.0.0.1:8000/`. Chọn camera và phương thức mở cửa trên thanh điều khiển.

Dashboard hỗ trợ nhận diện khuôn mặt và đọc mã sáu chữ số qua micro cửa INMP441.

Trong **Thêm thành viên**, chọn **Quay 10 giây** để lấy mẫu từ camera trực tiếp. SmartDoor tạm dừng phát hiện mặt, đối chiếu danh tính và cảnh báo giả mạo trong khi quay, rồi lọc khung hình rõ để lưu sau khi quay xong.

## Model 3 chống giả mạo

SmartDoor nạp `smartdoor-server/models/Model 3/model3_antispoof.onnx` trên máy tính khi server khởi động. Với ESP32-S3 WROOM CAM tích hợp, chỉ nạp `sketch_nov9a/sketch_nov9a.ino` lên bo. Sketch này gửi khung hình JPEG VGA 640×480 khi có PSRAM.

Khởi động lại server sau khi cập nhật code. Mở `http://127.0.0.1:8000/api/status` và kiểm tra `models["Model 3"]` hiển thị `Sẵn sàng · model3_antispoof.onnx` và `antispoof_enabled` là `true`. Trên dashboard, chọn **Camera cửa** và **Nhận diện khuôn mặt**.

Trong chế độ mở cửa bằng khuôn mặt, Model 1 tìm mặt, Model 3 kiểm tra mặt thật rồi Model 2 mới đối chiếu danh tính nếu mặt thật đạt ngưỡng. Một khung hình đạt cả hai bước đủ để mở cửa. Ngưỡng mặc định của Model 3 là `0.75` theo cấu hình nghiêm ngặt của model, còn ngưỡng khớp danh tính của Model 2 là `0.58`.

Với khuôn mặt đủ rõ và nằm trọn trong ảnh, Model 3 có thể kích hoạt **Chặn giả mạo** bằng một khung đạt `0.15` trở xuống và cách mép ảnh đủ xa, hoặc ba khung liên tiếp đạt `0.55` trở xuống. Với ảnh mờ hoặc mặt bị cắt sát mép, cảnh báo cần thêm dấu hiệu viền màn hình và điểm từ `0.55` trở xuống. Ảnh chưa đủ bằng chứng và khuôn mặt thật chưa khớp thành viên hiện **Chưa nhận diện được**.

## Model giọng nói

Whisper cần các file `config.json`, `tokenizer.json`, `vocabulary.txt` và `model.bin` trong `smartdoor-server/models/Model 4/`. File `model.bin` lớn nên không lưu trong Git; chép file này từ thư mục model cục bộ trước khi dùng xác thực bằng giọng nói. Các model khuôn mặt nằm trong `smartdoor-server/models/`.

## Cấu hình và firmware

Với **ESP32-S3 WROOM CAM tích hợp**, tạo **`wifi_config.h`** ở thư mục gốc, cùng cấp với `start_server.bat`. Nếu đã có tệp, mở và sửa trực tiếp. Giữ đúng phần mở rộng `.h`.

```cpp
#pragma once

#define WIFI_SSID "TEN_WIFI"
#define WIFI_PASSWORD "MAT_KHAU_WIFI"
```

Thay tên và mật khẩu Wi-Fi bằng thông tin mạng của bạn. Git đã bỏ qua `wifi_config.h`. ESP32-S3 tự tìm SmartDoor qua UDP `42100` khi bo và máy tính ở cùng mạng LAN. Nếu đã có `sketch_nov9a/wifi_config.h`, tệp đó được ưu tiên, nên hãy chỉnh Wi-Fi trong tệp cạnh sketch.

Nếu dùng **bo AI Thinker ESP32-CAM riêng** với firmware trong `firmware/esp32_cam_smartdoor/`, thêm hai dòng sau vào `wifi_config.h` ở thư mục gốc. Thay IP ví dụ bằng IPv4 LAN của máy tính chạy SmartDoor, giữ cổng `8000` nếu bạn dùng launcher mặc định.

```cpp
#define SERVER_IP "192.168.1.10"
#define SERVER_PORT 8000
```

### Nạp ESP32-S3 WROOM CAM khi camera cắm cáp dẹt trực tiếp

Các bước dưới đây áp dụng cho **ESP32-S3 WROOM CAM theo sơ đồ Freenove FNK0085**. Cáp dẹt mang tín hiệu giữa cảm biến và bo ESP32-S3. Bạn nạp firmware vào **chính bo ESP32-S3** qua USB và có thể giữ nguyên cáp camera đang gắn.

1. Tạo hoặc mở `wifi_config.h` ở thư mục gốc rồi điền `WIFI_SSID` và `WIFI_PASSWORD`. Nếu đã có `sketch_nov9a/wifi_config.h`, firmware ưu tiên bản nằm cạnh sketch, nên hãy kiểm tra thông tin trong tệp đó. Firmware tích hợp tự tìm server qua LAN, chỉ cần hai giá trị Wi-Fi.
2. Cắm cáp USB có truyền dữ liệu vào cổng **USB–UART** của bo. Nếu bo có hai cổng USB, chọn cổng ghi **UART**. Mở `sketch_nov9a/sketch_nov9a.ino` trong Arduino IDE, dùng gói **esp32 by Espressif Systems** (core 3.x) và cài **ArduinoJson 7**, **WebSockets** và **ESP8266Audio**. [Tài liệu cổng USB và bo Freenove](https://docs.freenove.com/projects/fnk0085/en/latest/fnk0085/codes/C/Preface.html)
3. Trong **Tools**, chọn **ESP32S3 Dev Module**, đúng cổng COM, **PSRAM → OPI PSRAM** và **USB CDC On Boot → Disabled** khi dùng USB–UART. Chọn **Flash Size** theo mã trên bo, chẳng hạn **8 MB** cho N8R8 hoặc **16 MB** cho N16R8. Chọn **Partition Scheme → Huge APP** để đủ chỗ cho firmware. [Thông số phần cứng Freenove](https://store.freenove.com/products/fnk0085)
4. Bấm **Upload**. Nếu IDE kẹt ở `Connecting...`, giữ **BOOT**, nhấn rồi thả **EN/RESET**, sau đó thả **BOOT** và thử nạp lại. Khi nạp xong, reset bo nếu cần. [Hướng dẫn vào chế độ nạp của Espressif](https://docs.espressif.com/projects/esptool/en/latest/esp32s3/advanced-topics/boot-mode-selection.html#manual-bootloader)
5. Chạy SmartDoor trên máy tính cùng mạng LAN. Mở Serial Monitor ở `115200` baud, chờ dòng `[LAN] Tim thay SmartDoor`, rồi chọn **Nguồn hình ảnh → Camera cửa** trên dashboard. Nếu bo tìm mãi, kiểm tra Wi-Fi và quyền nhận UDP `42100` của tiến trình Python trên mạng riêng. Nếu Serial Monitor báo `[CAM] Khoi tao that bai`, ngắt nguồn trước khi kiểm tra lại cáp dẹt và chốt đầu nối.

Firmware tích hợp trong `sketch_nov9a/sketch_nov9a.ino` xử lý cả camera và cửa. Với mô hình một bo này, chỉ nạp sketch tích hợp. Nếu bo có đầu cáp dẹt nhưng khác sơ đồ FNK0085, hãy đối chiếu sơ đồ chân camera của bo với hàm `initCamera()` trước khi nạp.

### Vận hành bộ ESP32-S3 tích hợp

ESP32-S3 dùng mic I2S tại GPIO 41 (BCLK), GPIO 42 (WS) và GPIO 40 (SD).

Bấm rồi thả **GPIO2** để chuyển giữa khuôn mặt và đọc mã sáu số. Mã luôn hiện trên web, tự đổi sau 5 phút hoặc ngay khi đọc đúng. Khi bấm GPIO2 để chuyển sang đọc mã, micro cửa tự thu lượt đầu trong 7 giây sau khoảng 2 giây chuẩn bị. Để thu lại mã đang hiện, giữ **GPIO2** rồi bấm **GPIO1**, hoặc chọn **Thu lại** trên web. Nút **Tạo mã mới** đổi mã ngay. GPIO1 mở cửa từ bên trong. Sau khi cửa đã mở rồi đóng lại, MC-38 kích hoạt đếm 5 giây để khóa chốt.

Sketch `firmware/esp32_mic_capture/esp32_mic_capture.ino` dành cho bo mic riêng. Với một ESP32-S3 chạy sketch tích hợp, chỉ nạp `sketch_nov9a/sketch_nov9a.ino`.
