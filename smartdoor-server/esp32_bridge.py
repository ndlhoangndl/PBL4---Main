"""Camera preview and WebSocket state for the SmartDoor boards."""
import threading
import time

import cv2


class ESP32Bridge:
    def __init__(self, url):
        self.source = "esp32"
        self.url = url
        self.lock = threading.Lock()
        self.samples = {"esp32": None, "webcam": None}
        self.esp_socket = None
        self.controller_socket = None
        self.telemetry = {"door": "unknown", "latch": "unknown", "rssi": None,
                          "online": False, "camera_online": False}
        self.running = True
        threading.Thread(target=self._capture_webcam, daemon=True).start()

    def set_source(self, source, url=None):
        if source not in self.samples:
            raise ValueError("Nguồn camera không hợp lệ")
        self.source = source

    def put_frame(self, source, frame, received_at=None):
        with self.lock:
            self.samples[source] = (frame, time.monotonic() if received_at is None else received_at)

    def clear_frame(self, source):
        with self.lock:
            self.samples[source] = None

    def sample(self, source):
        with self.lock:
            value = self.samples[source]
        return value if value and time.monotonic() - value[1] <= 1.5 else None

    def frame(self):
        sample = self.sample(self.source)
        return sample[0].copy() if sample else None

    def frame_source(self):
        return self.source if self.sample(self.source) else None

    def _capture_webcam(self):
        cap = None
        try:
            while self.running:
                if self.source != "webcam":
                    if cap is not None:
                        cap.release()
                        cap = None
                        self.clear_frame("webcam")
                    time.sleep(0.15)
                    continue
                if cap is None:
                    cap = cv2.VideoCapture(0)
                ok, frame = cap.read()
                if ok:
                    self.put_frame("webcam", frame)
                    time.sleep(0.025)
                else:
                    cap.release()
                    cap = None
                    time.sleep(1)
        finally:
            if cap is not None:
                cap.release()
