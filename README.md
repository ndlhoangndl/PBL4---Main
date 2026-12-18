# SmartDoor AIoT

## Cài đặt và chạy

1. Cài Python 3.12 (64-bit), giải nén/mở thư mục dự án rồi chạy `start_server.bat` hoặc `smartdoor-server\run.bat`.
2. Script tự tạo/kích hoạt `smartdoor-server\.venv`, cài `requirements.txt`, in các IPv4 LAN và chạy backend ổn định tại cổng 8000 (không dùng `--reload`).
3. Mở `http://127.0.0.1:8000/`. Model ONNX và database nằm trong `smartdoor-server\models\Model 1` tới `Model 4`. Model 3 có thể được nạp lại bằng nút **Nạp lại Model** sau khi chép file vào thư mục tương ứng.

## Nạp firmware ESP32-CAM

1. Mở `firmware\esp32_cam_smartdoor\esp32_cam_smartdoor.ino` trong Arduino IDE 2.
2. Chọn board **AI Thinker ESP32-CAM**, dùng ESP32 Arduino core 3.x, rồi cài thư viện **WebSockets** của Markus Sattler và **ArduinoJson 7**.
3. Điền `WIFI_SSID`, `WIFI_PASSWORD` và `SERVER_IP` (IPv4 LAN được in bởi launcher) ở đầu sketch. Máy tính và ESP32 cần ở cùng mạng LAN.
4. Chọn cổng COM của bộ nạp USB-to-Serial, giữ IO0 nối GND khi nạp; sau khi nạp, tháo IO0 khỏi GND và reset board.
5. Backend nhận JPEG QVGA dạng binary qua `ws://SERVER_IP:8000/ws/esp32`; giao diện hiển thị frame và telemetry. ESP32 tự kết nối lại Wi-Fi/WebSocket.

## Relay và khóa điện 12 V

- ESP32-CAM GPIO13 → IN relay; GND ESP32 → GND logic relay. Cấp nguồn relay theo đúng điện áp ghi trên module.
- Nguồn 12 V (+) → COM relay; NO relay → cực (+) solenoid; cực (−) solenoid → nguồn 12 V (−). Mắc diode dập xung ngược song song cuộn solenoid nếu bộ khóa chưa tích hợp bảo vệ (vạch diode về cực dương).
- Không cấp solenoid từ chân 5 V/3.3 V của ESP32. Dùng relay/driver đúng dòng tải; kiểm tra module active-high/active-low và chỉnh `RELAY_ON` nếu cần.
- GPIO15 TX (`Serial1`) → RX Arduino Uno (tùy chọn), nối GND chung. Firmware gửi `OPEN\n` và `ALARM\n`; không nối TX 5 V của Uno trực tiếp về ESP32.
- LED flash tích hợp GPIO4 nháy khi có cảnh báo giả mạo. GPIO13/15 dùng chung các chân SD; không dùng khe microSD khi dùng relay/Serial1.

## Vận hành

Chọn webcam laptop hoặc **ESP32-CAM** trong nguồn camera, rồi chọn chế độ FACE_ONLY hoặc FACE_AND_VOICE_2FA. Tab **Đăng ký mới** cho phép quét luồng camera 5 giây để lấy nhiều khung hình rõ; các embedding đạt chất lượng được nối vào ID hiện có. Có thể tải ảnh tĩnh để đăng ký dự phòng. Nút khóa khẩn cấp gửi lệnh LOCK xuống ESP32.

Lưu ý: relay điều khiển tải vật lý 12 V. Thử hệ thống trước với tải an toàn, không chạm dây nguồn khi đang cấp điện.
