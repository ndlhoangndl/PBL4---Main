# SmartDoor server

Chạy run.bat trên Windows và mở http://127.0.0.1:8000/. Xem cấu hình board và mạng trong [README dự án](../README.md).

Server nạp ONNX từ models/Model 1 đến models/Model 4. FACE_ONLY sử dụng Model 1 để phát hiện, Model 2 để nhận diện, Model 3 để chống giả mạo. Model 4 và dữ liệu huấn luyện giọng nói nằm lại trong dự án, các API giọng nói tạm dừng.

Dashboard chỉ nhận truy cập từ máy chạy server. Thiết bị gửi X-SmartDoor-Key qua WebSocket. Camera gửi JPEG nhị phân tới /ws/esp32. ESP32-S3 gửi yêu cầu xác thực và báo trạng thái tại /ws/esp32-control. Server chỉ báo lệnh đã thực thi khi nhận COMMAND_ACK từ ESP32-S3.

SMARTDOOR_MODEL_ROOT cho phép chỉ định vị trí các model. Dùng mạng LAN tin cậy vì kết nối thiết bị hiện sử dụng ws://.
