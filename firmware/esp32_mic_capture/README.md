# SmartDoor ESP32 mic

Copy `wifi_config.example.h` to `wifi_config.h` in this folder and fill in the Wi-Fi name/password and the computer's LAN IPv4 address. Keep `wifi_config.h` local; it is ignored by Git.

Select **ESP32S3 Dev Module**, verify the I2S pins in the sketch, upload, then open Serial Monitor at 115200 baud. In the dashboard choose **Read 6-digit code** and press **Mic door** to ask the board to record seven seconds. The serial command `r` remains available as a manual fallback.
