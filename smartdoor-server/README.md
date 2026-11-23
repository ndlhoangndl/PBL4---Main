# SmartDoor AIoT

Chạy trên Windows: nhấp đúp `run.bat` hoặc chạy `run.bat` trong PowerShell. Launcher tạo `.venv` bằng Python 3.12 nếu có, cài `requirements.txt`, mở Uvicorn trong cửa sổ riêng và tự mở http://127.0.0.1:8000. Không nhập `0.0.0.0` vào trình duyệt; đó là địa chỉ bind của server.

Model, checkpoint và face/voice database nằm trong thư mục `models/Model 1` ... `Model 4` bên cạnh mã nguồn. Bản gốc trong `D:\Model` được giữ nguyên. Có thể đổi thư mục model bằng biến môi trường `SMARTDOOR_MODEL_ROOT`.

## Ghi chú tích hợp model

- Thiếu Model 1/2/4 thì server vẫn chạy và báo trạng thái chưa sẵn sàng; chỉ Model 3 được bypass an toàn.
- Output Model 1 được diễn giải theo YOLO dạng center-x/center-y/width/height. Cần đối chiếu metadata của file ONNX thực tế nếu exporter dùng định dạng khác.
- Đăng ký khuôn mặt nhận ảnh upload và trích embedding, có thể gửi nhiều ảnh với cùng `user_id`. Việc đăng ký giọng nói đang trả HTTP 501 do chữ ký embedding của model cần được xác nhận; không lưu nhầm embedding xác thực.
- Pipeline âm thanh dùng scipy/STFT và filterbank Mel tương đương; số khung phụ thuộc padding của STFT. Model có thể yêu cầu đúng 301 frame và layout khác, cần xác nhận input metadata để bật Model 4.
- ESP32 protocol dùng JSON heartbeat/telemetry và `FRAME` base64; camera MJPEG được đọc bằng OpenCV.

`SMARTDOOR_HOST`, `SMARTDOOR_PORT`, `SMARTDOOR_MODEL_ROOT`, `ESP32_CAM_URL` là các biến cấu hình tùy chọn.
