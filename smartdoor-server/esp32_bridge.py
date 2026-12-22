"""Camera sources and ESP32 websocket bridge."""
import asyncio, json, threading, time, urllib.request
from urllib.parse import urlsplit
import cv2
import numpy as np

class ESP32Bridge:
    def __init__(self, url):
        self.url=url; self.source="webcam"; self.latest=None; self.latest_source=None; self.latest_at=None; self.lock=threading.Lock()
        self.esp_socket=None; self.controller_socket=None; self.clients=set(); self.telemetry={"door":"unknown","rssi":None,"online":False}
        self.running=True; self.thread=threading.Thread(target=self._capture_loop,daemon=True); self.thread.start()
    def set_source(self, source, url=None):
        if source not in ("webcam","esp32"): raise ValueError("Nguồn camera không hợp lệ")
        self.source=source
        if url: self.url=url
        with self.lock:
            self.latest=None; self.latest_source=None; self.latest_at=None
    def _capture_loop(self):
        cap=None; active=None
        while self.running:
            source=self.source
            if source=="esp32" and self.esp_socket:
                if cap: cap.release()
                cap=None; active=None; time.sleep(.15)
                continue
            if source=="esp32" and self.url.rstrip("/").endswith(":81/stream"):
                # Some ESP32 camera webservers expose port 81 to browsers only.
                # Their /capture endpoint still returns a fresh JPEG per request.
                try:
                    parts=urlsplit(self.url)
                    capture_url=f"{parts.scheme}://{parts.hostname}/capture?_cb={int(time.time()*1000)}"
                    with urllib.request.urlopen(capture_url,timeout=3) as response:
                        data=response.read()
                    frame=cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_COLOR)
                    if frame is not None:
                        with self.lock:
                            if self.source=="esp32" and not self.esp_socket:
                                self.latest=frame; self.latest_source="esp32"; self.latest_at=time.monotonic()
                    time.sleep(.12)
                except Exception:
                    time.sleep(.5)
                continue
            if source!=active:
                if cap: cap.release()
                cap=cv2.VideoCapture(0 if source=="webcam" else self.url); active=source
            if cap and cap.isOpened():
                ok,frame=cap.read()
                if ok:
                    with self.lock:
                        if self.source==source and (source!="esp32" or not self.esp_socket):
                            self.latest=frame; self.latest_source=source; self.latest_at=time.monotonic()
                else:
                    cap.release(); cap=None; active=None; time.sleep(1.5)
            else:
                if cap: cap.release()
                cap=None; active=None; time.sleep(2.0)
        if cap: cap.release()
    def frame(self):
        with self.lock:
            if self.latest is None or self.latest_at is None or time.monotonic()-self.latest_at>3: return None
            frame, source = self.latest, self.latest_source

        # The door camera is mounted upside down. Normalize before inference and display.
        if source == "esp32":
            return cv2.rotate(frame, cv2.ROTATE_180)
        return frame.copy()
    def frame_source(self):
        with self.lock: return self.latest_source if self.latest_at is not None and time.monotonic()-self.latest_at<=3 else None
    async def add_client(self,ws): self.clients.add(ws)
    async def remove_client(self,ws): self.clients.discard(ws)
    async def broadcast(self,payload):
        for ws in list(self.clients):
            try: await ws.send_json(payload)
            except Exception: self.clients.discard(ws)
    async def send_command(self,payload):
        sent=False
        for name in ("esp_socket","controller_socket"):
            ws=getattr(self,name)
            if ws:
                try: await ws.send_text(json.dumps(payload)); sent=True
                except Exception: setattr(self,name,None)
        self.telemetry["online"]=bool(self.esp_socket or self.controller_socket)
        return sent
