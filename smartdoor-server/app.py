"""SmartDoor AIoT FastAPI server."""
import asyncio, base64, time, os, json, binascii, secrets, re, unicodedata
import logging
import math
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import cv2, numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, UploadFile, File, Form, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import config, database
from ai_engine import AIEngine
from display_detection import has_display_border
from esp32_bridge import ESP32Bridge
from face_scan import FacePoseDetector

engine=AIEngine(); bridge=None
clients = set()
voice_verification_lock = asyncio.Lock()
state = {
    "mode": "FACE_ONLY",
    "locked": True,
    "unlock_until": 0,
    "last_unlock": 0,
    "voice_pending": None,
    "mic_last_poll": 0,
    "face_threshold": config.FACE_THRESHOLD,
    "spoof_threshold": config.ANTISPOOF_THRESHOLD,
    "unlock_duration": config.UNLOCK_DURATION,
    "face_enrolling": False,
    "face_recognition_resume_at": 0.0,
}

MIC_START_DELAY=2
MIC_RECORD_SECONDS=7
MIC_UPLOAD_TIMEOUT=12
DISCOVERY_PORT=42100
ESP32_UNLOCK_DURATION = 10
DISCOVERY_REQUEST=b"PBL4_SMARTDOOR_DISCOVER_V1"
FACE_UNKNOWN_EVENT_CONFIRM_FRAMES = 3
FACE_SPOOF_CONFIRM_FRAMES = 3
FACE_UNLOCK_CONFIRM_FRAMES = 1
FACE_ATTEMPT_GAP_SECONDS = 1.2
FACE_TRACK_MIN_IOU = 0.30
FACE_ENROLL_RECORD_SECONDS = 10
FACE_ENROLL_MIN_FRAMES = 3
FACE_ENROLL_MAX_FRAMES = 30
FACE_ENROLL_PHASE_ENDS = (4, 7, FACE_ENROLL_RECORD_SECONDS)
FACE_ENROLL_SAMPLES_PER_PHASE = 3
FACE_SCAN_POSES = ("front", "left", "right")
FACE_SCAN_SAMPLES_PER_POSE = 2
FACE_SCAN_TIMEOUT_SECONDS = 35
FACE_SCAN_SAMPLE_INTERVAL = .25
FACE_SCAN_INSTRUCTIONS = {
    "front": "Nhìn thẳng vào camera và giữ yên.",
    "left": "Xoay nhẹ sang trái rồi giữ yên.",
    "right": "Xoay nhẹ sang phải rồi giữ yên.",
}
logger=logging.getLogger("uvicorn.error")

class FaceUnlockTracker:
    def __init__(self):
        self.matches = {}
        self.previous_frame_at = None

    def observe(self, faces, captured_at):
        if self.previous_frame_at is not None:
            if captured_at <= self.previous_frame_at:
                return None
            if captured_at - self.previous_frame_at > FACE_ATTEMPT_GAP_SECONDS:
                self.matches.clear()
        self.previous_frame_at = captured_at

        matches = {}
        confirmed = None
        for face in faces:
            if face["kind"] != "known":
                continue
            user, box = face["user"], face["box"]
            previous = self.matches.get(user, [])
            frames = 1 + max(
                (count for old_box, count in previous if AIEngine._iou(old_box, box) >= FACE_TRACK_MIN_IOU),
                default=0,
            )
            matches.setdefault(user, []).append((box, frames))
            if confirmed is None and frames >= FACE_UNLOCK_CONFIRM_FRAMES:
                confirmed = face
        self.matches = matches
        return confirmed

class FaceEventTracker:
    def __init__(self):
        self.last_face_at = None
        self.unknown_frames = 0
        self.unknown_reported = False
        self.last_spoof_alert = None
        self.last_frame_at = None
        self.spoof_box = None
        self.spoof_frames = 0

    @staticmethod
    def _face_is_fully_visible(info, frame, *, edge_margin=1):
        x1, y1, x2, y2 = info["box"]
        height, width = frame.shape[:2]
        short_side = min(height, width)
        edge_clearance = min(x1, y1, width - 1 - x2, height - 1 - y2)
        return (
            info["detection_score"] >= 0.65
            and min(x2 - x1, y2 - y1) >= short_side / 10
            and edge_clearance >= edge_margin
        )

    @staticmethod
    def _has_enough_face_detail(info, frame):
        x1, y1, x2, y2 = map(int, info["box"])
        crop = frame[y1:y2, x1:x2]
        if not crop.size:
            return False
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        return cv2.Laplacian(gray, cv2.CV_32F).var() >= config.SPOOF_SCORE_MIN_SHARPNESS

    def _report_spoof(self, face, captured_at):
        face.update(kind="spoof", label="Chặn giả mạo")
        self.unknown_frames = 0
        previous = self.last_spoof_alert
        self.last_spoof_alert = (captured_at, face["box"])
        if previous is not None:
            last_at, last_box = previous
            if captured_at - last_at <= FACE_ATTEMPT_GAP_SECONDS and AIEngine._iou(last_box, face["box"]) >= FACE_TRACK_MIN_IOU:
                return None, None
        return "Chặn giả mạo", face

    def observe(self, boxes, frame, captured_at):
        if self.last_frame_at is not None:
            if captured_at <= self.last_frame_at:
                return None, None
            if captured_at - self.last_frame_at > FACE_ATTEMPT_GAP_SECONDS:
                self.spoof_box = None
                self.spoof_frames = 0
        self.last_frame_at = captured_at

        if self.last_face_at is not None and captured_at - self.last_face_at > FACE_ATTEMPT_GAP_SECONDS:
            self.unknown_frames = 0
            self.unknown_reported = False
        if boxes:
            self.last_face_at = captured_at

        immediate = None
        candidate = None
        consecutive_frames = 0
        repeated_score_limit = float(np.float32(config.SPOOF_REPEATED_MAX_REAL_SCORE))
        immediate_edge_margin = max(2, min(frame.shape[:2]) / 100)
        for info in boxes:
            score = info["spoof_score"]
            if info["real"] or score is None or not 0.0 <= score <= repeated_score_limit:
                continue
            if (not self._face_is_fully_visible(info, frame)
                    or not self._has_enough_face_detail(info, frame)):
                if immediate is None and has_display_border(frame, info["box"]):
                    immediate = info
                continue
            frames = 1
            if self.spoof_box is not None and AIEngine._iou(self.spoof_box, info["box"]) >= FACE_TRACK_MIN_IOU:
                frames += self.spoof_frames
            if frames > consecutive_frames:
                candidate = info
                consecutive_frames = frames
            if (immediate is None and score <= config.SPOOF_ALERT_MAX_REAL_SCORE
                    and self._face_is_fully_visible(info, frame, edge_margin=immediate_edge_margin)):
                immediate = info

        self.spoof_box = candidate["box"] if candidate is not None else None
        self.spoof_frames = consecutive_frames
        if immediate is not None:
            return self._report_spoof(immediate, captured_at)
        if consecutive_frames >= FACE_SPOOF_CONFIRM_FRAMES:
            return self._report_spoof(candidate, captured_at)

        if not boxes or any(info["kind"] == "known" for info in boxes):
            self.unknown_frames = 0
        else:
            self.unknown_frames += 1
            if self.unknown_frames >= FACE_UNKNOWN_EVENT_CONFIRM_FRAMES and not self.unknown_reported:
                self.unknown_reported = True
                return "Chưa nhận diện được", {**boxes[0], "user": None}
        return None, None

class SmartDoorDiscovery(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport=transport
        self.reply=f"PBL4_SMARTDOOR_V1 {config.PORT}".encode("ascii")

    def datagram_received(self, data, addr):
        if data==DISCOVERY_REQUEST:
            self.transport.sendto(self.reply, addr)

@asynccontextmanager
async def lifespan(app):
    global bridge
    database.init_db(); os.makedirs(config.CAPTURES_DIR,exist_ok=True)
    bridge=ESP32Bridge(config.ESP32_CAM_URL)
    try:
        settings=json.loads(config.CAMERA_SETTINGS_PATH.read_text(encoding="utf-8").lstrip("\ufeff"))
        bridge.set_source(settings.get("source","webcam"),settings.get("url",config.ESP32_CAM_URL))
    except (OSError,ValueError,TypeError): pass
    discovery=None
    try:
        loop=asyncio.get_running_loop()
        discovery, _=await loop.create_datagram_endpoint(
            SmartDoorDiscovery, local_addr=(config.HOST, DISCOVERY_PORT)
        )
        logger.info("SmartDoor LAN discovery: UDP %d", DISCOVERY_PORT)
    except OSError as exc:
        logger.warning("SmartDoor LAN discovery could not bind UDP %d: %s", DISCOVERY_PORT, exc)

    task=asyncio.create_task(camera_loop())
    try:
        yield
    finally:
        if discovery is not None:
            discovery.close()
        task.cancel()
        bridge.running=False
app=FastAPI(title="SmartDoor AIoT",lifespan=lifespan)
app.mount("/static",StaticFiles(directory=config.STATIC_DIR),name="static")

async def publish(data):
    for ws in list(clients):
        try: await ws.send_json(data)
        except Exception: clients.discard(ws)
async def event(result, info=None, frame=None):
    info=info or {}; image_path=None
    if frame is not None:
        name=f"{int(time.time()*1000)}.jpg"; cv2.imwrite(str(config.CAPTURES_DIR/name),frame); image_path=f"captures/{name}"
    database.add_event(result,info.get("user"),info.get("user"),info.get("face_score"),info.get("spoof_score"),info.get("voice_score"),image_path)
    await publish({"type":"event","result":result,"user":info.get("user"),"face_score":info.get("face_score"),"spoof_score":info.get("spoof_score"),"voice_score":info.get("voice_score"),"image_path":image_path,"timestamp":datetime.now(timezone.utc).isoformat()})

def crop_detected_face(frame):
    found=engine.detect(frame)
    if not found: raise HTTPException(422,"Không phát hiện khuôn mặt trong ảnh")
    if len(found)!=1: raise HTTPException(422,"Ảnh đăng ký cần có đúng một khuôn mặt")
    x1,y1,x2,y2=map(int,max(found,key=lambda d:d["confidence"])["box"])
    h,w=frame.shape[:2]; mx=max(1,(x2-x1)//10); my=max(1,(y2-y1)//10)
    crop=frame[max(0,y1-my):min(h,y2+my),max(0,x1-mx):min(w,x2+mx)]
    if crop.size==0: raise HTTPException(422,"Vùng khuôn mặt không hợp lệ")
    return crop

def door_status():
    locked = state["locked"]
    if bridge.door_reports and (bridge.esp_socket is None or not bridge.door_state_received):
        locked = None
    return {"locked": locked, "door_reporting": bridge.door_reports,
            "lockout_remaining_ms": bridge.lockout_remaining_ms()}


def require_no_door_lockout():
    remaining = bridge.lockout_remaining_ms()
    if remaining:
        raise HTTPException(423, f"Khóa tạm còn {math.ceil(remaining / 1000)} giây.")


async def send_confirmed_door_command(payload):
    result = await bridge.request_door_command(payload)
    if result == "ok":
        return
    if result == "lockout":
        require_no_door_lockout()
        raise HTTPException(423, "Thiết bị đang khóa tạm.")
    errors = {
        "door_open": (409, "Cửa đang hé. Đóng cửa trước khi khóa chốt."),
        "already_unlocked": (409, "Chốt đang mở."),
        "servo_unavailable": (503, "Thiết bị không điều khiển được servo."),
        "busy": (409, "Thiết bị đang xử lý một lệnh cửa."),
        "timeout": (504, "Chưa nhận được xác nhận từ thiết bị cửa."),
    }
    status_code, detail = errors.get(result, (503, "Thiết bị cửa ngoại tuyến."))
    raise HTTPException(status_code, detail)


async def unlock(user="remote", *, auth_method="remote"):
    require_no_door_lockout()
    now = time.monotonic()
    if now - state["last_unlock"] < config.UNLOCK_COOLDOWN:
        return False
    duration = ESP32_UNLOCK_DURATION if bridge.door_reports else state["unlock_duration"]
    command = {"event": "DOOR_COMMAND", "action": "UNLOCK", "user": user,
               "auth_method": auth_method, "duration_sec": duration}
    if bridge.door_reports:
        await send_confirmed_door_command(command)
        state["last_unlock"] = time.monotonic()
        return True

    previous_unlock = state["last_unlock"]
    state["last_unlock"] = now
    if not await bridge.send_command(command):
        state["last_unlock"] = previous_unlock
        raise HTTPException(503, "Thiết bị cửa ngoại tuyến.")
    state["locked"] = False
    state["unlock_until"] = now + duration
    await publish({"type": "lock", "locked": False, "until": state["unlock_until"], "user": user})
    return True


def require_door_mic_available(now):
    if engine.speech_model is None:
        raise HTTPException(503, "Model Whisper chưa sẵn sàng.")
    if now - state["mic_last_poll"] > 5:
        raise HTTPException(503, "Micro cửa chưa kết nối. Kiểm tra ESP32 rồi thử lại.")


def door_mic_phase(pending, now):
    if pending.get("mic_checking"):
        return "checking"
    if pending.get("mic_upload_until", 0) > now:
        return "recording"
    if "mic_capture_at" in pending:
        return "preparing"
    return None


async def set_auth_mode(mode, source="web", *, create_code=True, auto_capture=False):
    if mode not in ("FACE_ONLY","VOICE_CODE"):
        raise HTTPException(400,"Chế độ phải là FACE_ONLY hoặc VOICE_CODE")
    if mode == "VOICE_CODE":
        require_no_door_lockout()
    state["mode"]=mode
    state["voice_pending"]=None
    response={"mode":mode,"source":source}
    if mode == "VOICE_CODE" and create_code:
        code=f"{secrets.randbelow(900000)+100000:06d}"
        pending={"code":code,"until":time.monotonic()+config.VOICE_TIMEOUT,"user":"voice-code","info":{"user":"Xác thực mã giọng nói"}}
        state["voice_pending"]=pending
        response.update({"code":code,"seconds":config.VOICE_TIMEOUT})
        if auto_capture:
            pending["door_mic_only"] = True
            response["mic_state"] = "preparing"
        elif source == "hardware":
            response["mic_state"] = "preparing" if engine.speech_model is not None else "model_missing"
    if response.get("mic_state") == "preparing":
        pending["mic_capture_at"] = time.monotonic() + MIC_START_DELAY
    await bridge.send_command({"event":"AUTH_MODE","mode":mode})
    await publish({"type":"mode",**response})
    return response

def camera_recognition_paused(captured_at):
    # Also skip an enrollment frame that is still cached as the latest camera image.
    return state["face_enrolling"] or (
        captured_at is not None and captured_at <= state["face_recognition_resume_at"]
    )

async def camera_loop():
    previous_frame_time=time.monotonic()
    access_latched=False
    last_known_face=time.monotonic()
    last_presence=None
    last_presence_at=0
    last_frame_at = None
    last_camera_context = None
    last_face_settings = None
    face_unlock = FaceUnlockTracker()
    face_events = FaceEventTracker()
    present = False
    while True:
        frame, captured_at, source = bridge.frame_snapshot()
        mode = state["mode"]
        paused = camera_recognition_paused(captured_at)
        face_mode = mode == "FACE_ONLY" and not paused
        camera_context = (source, mode, paused, bridge.esp_socket if source == "esp32" else None)
        if camera_context != last_camera_context:
            face_events = FaceEventTracker()
            face_unlock = FaceUnlockTracker()
            last_camera_context = camera_context
        fresh_frame = captured_at is not None and captured_at != last_frame_at
        if fresh_frame:
            last_frame_at = captured_at
            detections = engine.detect(frame) if not paused and (face_mode or bridge.esp_socket) else []
            present = bool(detections)
        elif frame is None or paused:
            present = False
        now=time.monotonic()
        if bridge.esp_socket and (present!=last_presence or now-last_presence_at>=1):
            await bridge.send_command({"event":"CAMERA_PRESENCE","present":present})
            last_presence=present
            last_presence_at=now
        if fresh_frame:
            if camera_recognition_paused(captured_at):
                face_mode = False
            face_settings = (engine.sessions, config.FACE_THRESHOLD, config.ANTISPOOF_THRESHOLD)
            if face_settings != last_face_settings:
                face_unlock = FaceUnlockTracker()
                face_events = FaceEventTracker()
                last_face_settings = face_settings
            boxes=[]
            for det in detections if face_mode else ():
                info = engine.inspect_face(frame, det["box"])
                recognized = bool(info["user"] and info["real"] and info["spoof_score"] is not None)
                info.update(box=det["box"], detection_score=det["confidence"],
                            kind="known" if recognized else "unknown",
                            label=info["user"] if recognized else "Chưa nhận diện được")
                boxes.append(info)
                if recognized:
                    last_known_face=time.monotonic()
            if face_mode and state["mode"] == "FACE_ONLY":
                confirmed = face_unlock.observe(boxes, captured_at)
                can_unlock = not bridge.door_reports or door_status()["locked"] is True
                if confirmed and not access_latched and can_unlock and not bridge.lockout_remaining_ms():
                    try:
                        opened = await unlock(confirmed["user"], auth_method="face")
                    except HTTPException as exc:
                        logger.info("Face unlock was not confirmed: %s", exc.detail)
                        access_latched = True
                    else:
                        if opened:
                            await event("Mở cửa thành công", confirmed, frame)
                            access_latched = True
                if not camera_recognition_paused(captured_at):
                    result, face = face_events.observe(boxes, frame, captured_at)
                    if result == "Chặn giả mạo":
                        await bridge.send_command({"event": "ALERT", "type": "SPOOF_DETECTED"})
                    if result:
                        await event(result, face, frame)
            if camera_recognition_paused(captured_at):
                boxes = []
                face_mode = False
            ok,jpg=cv2.imencode(".jpg",frame,[int(cv2.IMWRITE_JPEG_QUALITY),90])
            if ok:
                now=time.monotonic(); fps=round(1/max(.001,now-previous_frame_time),1); previous_frame_time=now
                payload={"type":"frame","image":"data:image/jpeg;base64,"+base64.b64encode(jpg).decode(),"boxes":boxes,"fps":fps,"telemetry":bridge.telemetry,"locked":state["locked"],"face_mode":face_mode}
                await publish(payload)
        if time.monotonic() - last_known_face > FACE_ATTEMPT_GAP_SECONDS:
            access_latched = False
            if frame is not None and state["mode"] != "VOICE_CODE":
                state["voice_pending"] = None
        now=time.monotonic()
        if not bridge.door_reports and not state["locked"] and now>=state["unlock_until"]:
            state["locked"]=True; await bridge.send_command({"event":"DOOR_COMMAND","action":"LOCK","reason":"timeout"}); await publish({"type":"lock","locked":True})
        pending=state["voice_pending"]
        if pending and now>pending["until"]:
            state["voice_pending"]=None
            await publish({"type":"voice_expired"})
        elif pending and pending.get("mic_upload_until",float("inf"))<=now:
            pending.pop("mic_upload_until")
            await publish({"type":"mic_capture","phase":"error",
                           "message":"Chưa nhận được âm thanh từ ESP32. Kiểm tra dây mic và Serial Monitor."})
        await asyncio.sleep(.04)

@app.get("/",response_class=HTMLResponse)
async def index():
    with open(config.STATIC_DIR/"index.html",encoding="utf-8") as f: return f.read()
@app.get("/api/status")
async def status():
    pending=state["voice_pending"]
    now = time.monotonic()
    challenge = None
    if pending and state["mode"] == "VOICE_CODE" and pending["until"] > now:
        challenge = {"code": pending["code"], "seconds": math.ceil(pending["until"] - now),
                     "mic_state": door_mic_phase(pending, now)}
    return {"models":engine.status,"antispoof_enabled":engine.antispoof_enabled,"camera_source":bridge.source,"camera_url":bridge.url,"camera_has_frame":bridge.frame() is not None,"camera_frame_source":bridge.frame_source(),"mode":state["mode"],"voice_challenge":challenge,"mic_online":time.monotonic()-state["mic_last_poll"]<=5,**door_status(),"telemetry":bridge.telemetry,"thresholds":current_thresholds()}
@app.post("/api/models/reload")
async def reload_models(): return {"models":engine.reload(),"antispoof_enabled":engine.antispoof_enabled}
@app.post("/api/camera")
async def camera(payload:dict):
    try: bridge.set_source(payload.get("source","webcam"),payload.get("url"))
    except ValueError as e: raise HTTPException(400,str(e))
    config.CAMERA_SETTINGS_PATH.write_text(json.dumps({"source":bridge.source,"url":bridge.url},ensure_ascii=False),encoding="utf-8")
    return {"source":bridge.source,"url":bridge.url}
@app.post("/api/mode")
async def mode(payload:dict):
    return await set_auth_mode(payload.get("mode"), "web", create_code=payload.get("defer_code") is not True)


@app.post("/api/voice/challenge")
async def start_voice_challenge():
    require_no_door_lockout()
    if state["mode"] != "VOICE_CODE":
        raise HTTPException(409, "Hãy chọn chế độ Đọc mã 6 số trước.")
    now = time.monotonic()
    pending = state["voice_pending"]
    if pending and pending["until"] > now and door_mic_phase(pending, now):
        raise HTTPException(409, "Micro cửa đang xử lý lượt đọc hiện tại.")
    require_door_mic_available(now)
    return await set_auth_mode("VOICE_CODE", auto_capture=True)
def current_thresholds():
    thresholds = {key: state[key] for key in ("face_threshold", "spoof_threshold", "unlock_duration")}
    if bridge.door_reports:
        thresholds["unlock_duration"] = ESP32_UNLOCK_DURATION
    return thresholds


@app.post("/api/thresholds")
async def thresholds(payload:dict):
    for key,lo,hi in (("face_threshold",.1,.99),("spoof_threshold",.1,.99),("unlock_duration",1,30)):
        if key == "unlock_duration" and bridge.door_reports:
            continue
        if key in payload: state[key]=max(lo,min(hi,float(payload[key])))
    config.FACE_THRESHOLD=state["face_threshold"]; config.ANTISPOOF_THRESHOLD=state["spoof_threshold"]
    return current_thresholds()


@app.post("/api/unlock")
async def remote_unlock():
    if not await unlock(): raise HTTPException(429,"Đang trong thời gian chờ giữa các lần mở khóa")
    await event("Mở cửa từ xa"); return {"ok":True}
@app.post("/api/lock")
async def emergency_lock():
    command = {"event": "DOOR_COMMAND", "action": "LOCK"}
    if bridge.door_reports:
        await send_confirmed_door_command(command)
    else:
        if not await bridge.send_command(command):
            raise HTTPException(503, "Thiết bị cửa ngoại tuyến.")
        state["locked"] = True
        state["unlock_until"] = 0
        await publish({"type": "lock", "locked": True})
    return {"ok": True}


@app.get("/api/events")
async def events(limit:int=100): return database.recent_events(limit)
@app.get("/api/members")
async def members(): return database.list_members()
@app.delete("/api/members/{user_id}")
async def delete_member(user_id:str):
    database.delete_member(user_id); engine.face_db.pop(user_id,None)
    for path,db in ((config.FACE_DB_PATH,engine.face_db),):
        try: np.save(path,db,allow_pickle=True)
        except OSError: pass
    return {"ok":True}
def require_enrollment_idle():
    if state["face_enrolling"]:
        raise HTTPException(409, "Đang quay hoặc lưu video đăng ký khuôn mặt.")

@app.post("/api/enroll/face")
async def enroll_face(user_id:str=Form(...),display_name:str=Form(""),allow_same_user:bool=Form(False),image:UploadFile=File(...)):
    raw = await image.read()
    require_enrollment_idle()
    data=np.frombuffer(raw,np.uint8); frame=cv2.imdecode(data,cv2.IMREAD_COLOR)
    if frame is None: raise HTTPException(400,"Ảnh không hợp lệ")
    crop=crop_detected_face(frame)
    duplicate=engine.find_duplicate_face(user_id,[crop],allow_same_user)
    if duplicate: raise HTTPException(409,f"Khuôn mặt đã có trong dữ liệu với mã {duplicate['user_id']} (độ khớp {duplicate['score']:.2f}). Đăng ký mới đã bị dừng. Nếu đây là cùng người và bạn muốn thêm góc mặt, hãy bật tùy chọn bổ sung mẫu.")
    try: count=engine.enroll_face(user_id,crop)
    except RuntimeError as e: raise HTTPException(503,str(e))
    database.upsert_member(user_id,display_name); return {"ok":True,"user_id":user_id,"samples":count}
@app.post("/api/enroll/face/current")
async def enroll_face_current(payload:dict):
    require_enrollment_idle()
    user_id=str(payload.get("user_id","")).strip(); display_name=str(payload.get("display_name","")).strip()
    if not user_id: raise HTTPException(400,"Cần mã người dùng")
    frame=bridge.frame()
    if frame is None: raise HTTPException(503,"Chưa nhận được frame từ camera")
    crop=crop_detected_face(frame)
    allow_same_user=bool(payload.get("allow_same_user",False))
    duplicate=engine.find_duplicate_face(user_id,[crop],allow_same_user)
    if duplicate: raise HTTPException(409,f"Khuôn mặt đã có trong dữ liệu với mã {duplicate['user_id']} (độ khớp {duplicate['score']:.2f}). Đăng ký mới đã bị dừng. Nếu đây là cùng người và bạn muốn thêm góc mặt, hãy bật tùy chọn bổ sung mẫu.")
    try: count=engine.enroll_face(user_id,crop)
    except RuntimeError as e: raise HTTPException(503,str(e))
    database.upsert_member(user_id,display_name); return {"ok":True,"user_id":user_id,"samples":count}
def decode_enrollment_frame(encoded):
    if not isinstance(encoded, str):
        return None
    try:
        raw = base64.b64decode(encoded.split(",", 1)[-1], validate=True)
        return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    except (ValueError, binascii.Error, cv2.error):
        return None

def face_enrollment_candidate(frame):
    if frame is None:
        return None, "Kiểm tra lại hình ảnh camera."
    found = engine.detect(frame)
    if len(found) != 1:
        return None, "Để một người đứng trước camera và nhìn vào khung hướng dẫn."

    detection = found[0]
    x1, y1, x2, y2 = map(int, detection["box"])
    height, width = frame.shape[:2]
    if min(x2 - x1, y2 - y1) < max(56, .13 * min(height, width)):
        return None, "Đứng gần camera hơn."
    if min(x1, y1, width - 1 - x2, height - 1 - y2) < max(2, .01 * min(height, width)):
        return None, "Đưa toàn bộ khuôn mặt vào khung hình."

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    face = gray[y1:y2, x1:x2]
    if not 38 <= face.mean() <= 225:
        return None, "Để ánh sáng chiếu đều từ phía trước mặt."
    mx, my = max(1, (x2 - x1) // 10), max(1, (y2 - y1) // 10)
    area = np.s_[max(0, y1 - my):min(height, y2 + my), max(0, x1 - mx):min(width, x2 + mx)]
    if cv2.Laplacian(gray[area], cv2.CV_64F).var() < 24:
        return None, "Giữ đầu yên để ảnh rõ hơn."

    sharpness = float(cv2.Laplacian(face, cv2.CV_64F).var())
    return (sharpness, detection["confidence"], frame[area].copy()), None


def save_face_enrollment(user_id, display_name, crops, allow_same_user, *, min_samples):
    duplicate = engine.find_duplicate_face(user_id, crops, allow_same_user)
    if duplicate:
        raise HTTPException(409, f"Khuôn mặt đã có với mã {duplicate['user_id']} (độ khớp {duplicate['score']:.2f}). "
                                 "Nếu đây là cùng người, hãy chọn thành viên trong mục Bổ sung khuôn mặt.")
    try:
        total, added = engine.enroll_face_batch(user_id, crops, min_samples=min_samples)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    database.upsert_member(user_id, display_name)
    return {"ok": True, "user_id": user_id, "samples": total, "added": added}


def enroll_from_video(user_id, display_name, frames, allow_same_user):
    candidates = [[] for _ in FACE_ENROLL_PHASE_ENDS]
    rejected = Counter()
    for elapsed, frame in frames:
        candidate, hint = face_enrollment_candidate(frame)
        if candidate is None:
            rejected[hint] += 1
            continue
        phase = next(i for i, end in enumerate(FACE_ENROLL_PHASE_ENDS) if elapsed < end)
        candidates[phase].append(candidate)

    usable = sum(map(len, candidates))
    if usable < FACE_ENROLL_MIN_FRAMES:
        hint = rejected.most_common(1)[0][0] if rejected else "Đợi camera có hình rồi thử lại."
        raise HTTPException(422, f"Có {usable}/{FACE_ENROLL_MIN_FRAMES} khung đạt để đăng ký. {hint}")

    crops = [crop for phase in candidates for _, _, crop in
             sorted(phase, key=lambda item: item[:2], reverse=True)[:FACE_ENROLL_SAMPLES_PER_PHASE]]
    result = save_face_enrollment(user_id, display_name, crops, allow_same_user, min_samples=FACE_ENROLL_MIN_FRAMES)
    return {**result, "usable": usable, "rejected": sum(rejected.values()),
            "phases_with_samples": sum(bool(phase) for phase in candidates)}


@app.post("/api/enroll/face/video-frames")
async def enroll_face_video_frames(payload: dict):
    require_enrollment_idle()
    user_id = str(payload.get("user_id", "")).strip()
    frames = payload.get("frames", [])
    if not user_id:
        raise HTTPException(400, "Cần mã người dùng")
    if not isinstance(frames, list) or not FACE_ENROLL_MIN_FRAMES <= len(frames) <= FACE_ENROLL_MAX_FRAMES:
        raise HTTPException(400, f"Cần từ {FACE_ENROLL_MIN_FRAMES} đến {FACE_ENROLL_MAX_FRAMES} khung hình trong video")
    timed_frames = ((index * FACE_ENROLL_RECORD_SECONDS / len(frames), decode_enrollment_frame(encoded))
                    for index, encoded in enumerate(frames))
    return enroll_from_video(user_id, str(payload.get("display_name", "")).strip(), timed_frames,
                             bool(payload.get("allow_same_user", False)))

@app.post("/api/enroll/face/recording")
async def record_face_enrollment(payload: dict, request: Request):
    require_enrollment_idle()
    user_id = str(payload.get("user_id", "")).strip()
    if not user_id:
        raise HTTPException(400, "Cần mã người dùng")
    camera_source = bridge.frame_source()
    if camera_source is None:
        raise HTTPException(503, "Camera chưa có hình trực tiếp")

    frames = []
    started_at = time.monotonic()
    deadline = started_at + FACE_ENROLL_RECORD_SECONDS
    sample_interval = FACE_ENROLL_RECORD_SECONDS / FACE_ENROLL_MAX_FRAMES
    last_collected_at = started_at - sample_interval
    state["face_enrolling"] = True
    try:
        while time.monotonic() < deadline:
            if await request.is_disconnected():
                raise HTTPException(499, "Đã hủy quay")
            frame, captured_at, source = bridge.frame_snapshot()
            if frame is not None and source != camera_source:
                raise HTTPException(409, "Nguồn camera đã đổi. Hãy quay lại.")
            if (frame is not None and started_at <= captured_at < deadline
                    and captured_at - last_collected_at >= sample_interval
                    and len(frames) < FACE_ENROLL_MAX_FRAMES):
                frames.append((captured_at - started_at, frame))
                last_collected_at = captured_at
            await asyncio.sleep(min(.08, max(0, deadline - time.monotonic())))

        if await request.is_disconnected():
            raise HTTPException(499, "Đã hủy quay")
        if len(frames) < FACE_ENROLL_MIN_FRAMES:
            raise HTTPException(422, "Camera gửi quá ít khung hình trong 10 giây. Hãy kiểm tra camera rồi quay lại.")
        return enroll_from_video(user_id, str(payload.get("display_name", "")).strip(),
                                 frames, bool(payload.get("allow_same_user", False)))
    finally:
        state["face_recognition_resume_at"] = time.monotonic()
        state["face_enrolling"] = False

def face_scan_event(event_type, **payload):
    return json.dumps({"type": event_type, **payload}, ensure_ascii=False) + "\n"


def require_new_face_member(user_id):
    if user_id in engine.face_db or database.member_exists(user_id):
        raise HTTPException(409, "Mã thành viên đã có. Hãy chọn Bổ sung khuôn mặt.")


async def scan_face_enrollment(user_id, display_name, camera_source, detector, request):
    def progress(pose, message):
        return face_scan_event("progress", pose=pose, accepted=len(samples), required=required, message=message)

    if state["face_enrolling"]:
        yield face_scan_event("error", message="Đang có một lượt đăng ký khuôn mặt. Hãy thử lại sau.")
        return

    samples = []
    required = len(FACE_SCAN_POSES) * FACE_SCAN_SAMPLES_PER_POSE
    started_at = time.monotonic()
    previous_frame_at = started_at - FACE_SCAN_SAMPLE_INTERVAL
    previous_progress_at = started_at
    update = progress(FACE_SCAN_POSES[0], FACE_SCAN_INSTRUCTIONS[FACE_SCAN_POSES[0]])
    state["face_enrolling"] = True
    try:
        yield update
        while time.monotonic() - started_at < FACE_SCAN_TIMEOUT_SECONDS:
            if await request.is_disconnected():
                return
            frame, captured_at, source = bridge.frame_snapshot()
            now = time.monotonic()
            if bridge.source != camera_source:
                raise HTTPException(409, "Nguồn camera đã đổi. Hãy quét lại.")
            if frame is None:
                if now - max(previous_frame_at, started_at) >= 3:
                    raise HTTPException(503, "Camera mất hình. Kiểm tra nguồn camera rồi quét lại.")
            elif source == camera_source and captured_at >= started_at and captured_at - previous_frame_at >= FACE_SCAN_SAMPLE_INTERVAL:
                previous_frame_at = captured_at
                pose = FACE_SCAN_POSES[len(samples) // FACE_SCAN_SAMPLES_PER_POSE]
                candidate, hint = face_enrollment_candidate(frame)
                if candidate is not None and detector.pose(frame) == pose:
                    samples.append(candidate[2])
                    if len(samples) == required:
                        if await request.is_disconnected():
                            return
                        require_new_face_member(user_id)
                        result = save_face_enrollment(user_id, display_name, samples, False, min_samples=required)
                        yield face_scan_event("complete", **result)
                        return
                    pose = FACE_SCAN_POSES[len(samples) // FACE_SCAN_SAMPLES_PER_POSE]
                next_update = progress(pose, hint or FACE_SCAN_INSTRUCTIONS[pose])
                if update != next_update:
                    update = next_update
                    yield update
                    previous_progress_at = now
            if now - previous_progress_at >= 1:
                yield update
                previous_progress_at = now
            await asyncio.sleep(.05)
        yield face_scan_event("error", message="Chưa đủ mẫu ở cả ba góc. Giữ đầu yên ở mỗi góc rồi thử lại.")
    except HTTPException as exc:
        yield face_scan_event("error", message=exc.detail)
    except cv2.error:
        logger.exception("Face scan could not process the camera frame")
        yield face_scan_event("error", message="Không xử lý được ảnh camera. Hãy quét lại.")
    finally:
        state["face_recognition_resume_at"] = time.monotonic()
        state["face_enrolling"] = False


@app.post("/api/enroll/face/scan")
async def start_face_scan(payload: dict, request: Request):
    require_enrollment_idle()
    user_id = str(payload.get("user_id", "")).strip()
    if not user_id:
        raise HTTPException(400, "Cần mã người dùng")
    require_new_face_member(user_id)
    camera_source = bridge.frame_source()
    if camera_source is None:
        raise HTTPException(503, "Camera chưa có hình trực tiếp")
    try:
        detector = FacePoseDetector(config.BASE_DIR / "models" / "Face Scan" / "face_detection_yunet_2023mar.onnx")
    except cv2.error as exc:
        logger.exception("Face scan could not load YuNet")
        raise HTTPException(503, "Không nạp được bộ phát hiện góc mặt.") from exc
    display_name = str(payload.get("display_name", "")).strip()
    return StreamingResponse(scan_face_enrollment(user_id, display_name, camera_source, detector, request),
                             media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store"})


def require_current_voice_code(pending):
    if state["mode"]!="VOICE_CODE" or state["voice_pending"] is not pending:
        raise HTTPException(409,"Mã đọc đã thay đổi. Hãy thu âm lại bằng mã hiện trên web")
    if time.monotonic()>pending["until"]:
        state["voice_pending"]=None
        raise HTTPException(408,"Mã đọc đã hết hạn. Hãy tạo mã mới")

async def reject_voice_code(pending):
    command = {"event": "VOICE_CODE_REJECTED"}
    if bridge.door_reports:
        await send_confirmed_door_command(command)
    else:
        await bridge.send_command(command)
    await event("Từ chối mã đọc", pending.get("info", {}))


async def unlock_with_voice_code(pending):
    state["voice_pending"] = None
    try:
        if not await unlock(pending["user"], auth_method="voice_code"):
            raise HTTPException(429, "Đang trong thời gian chờ giữa các lần mở khóa")
    except HTTPException:
        if (state["voice_pending"] is None and state["mode"] == "VOICE_CODE"
                and time.monotonic() < pending["until"] and not bridge.lockout_remaining_ms()):
            state["voice_pending"] = pending
        raise
    await event("Mở cửa thành công", pending.get("info", {}))


async def finish_voice_verification(pending, transcript):
    async with voice_verification_lock:
        require_no_door_lockout()
        require_current_voice_code(pending)
        if normalize_spoken_code(transcript) == pending["code"]:
            await unlock_with_voice_code(pending)
            return True
        await reject_voice_code(pending)
        require_no_door_lockout()
        return False


@app.post("/api/verify-voice")
async def verify_voice(payload:dict):
    require_no_door_lockout()
    pending=state["voice_pending"]
    if state["mode"]!="VOICE_CODE": raise HTTPException(409,"Hãy chuyển hệ thống sang chế độ đọc mã 6 số trước")
    if not pending: raise HTTPException(400,"Chưa có mã đọc; hãy tạo mã mới")
    if time.monotonic()>pending["until"]:
        state["voice_pending"]=None
        raise HTTPException(408,"Mã đọc đã hết hạn; hãy đứng trước camera để nhận mã mới")
    if pending.get("door_mic_only"):
        raise HTTPException(409, "Mã này sử dụng micro cửa.")
    samples=payload.get("samples",[])
    if not isinstance(samples,list) or not samples: raise HTTPException(400,"Chưa nhận được âm thanh từ microphone")
    try: transcript=await asyncio.to_thread(engine.transcribe_speech,samples,int(payload.get("sample_rate",16000)))
    except RuntimeError as e: raise HTTPException(503,str(e))
    except (ValueError,TypeError) as e: raise HTTPException(400,str(e))
    if not await finish_voice_verification(pending, transcript):
        raise HTTPException(401, f"Mã nghe được chưa khớp. Whisper nhận: {transcript or 'không nhận ra lời nói'}")
    return {"ok":True,"user":pending["user"],"transcript":transcript}

@app.post("/api/verify-voice-pcm")
async def verify_voice_pcm(request:Request, sample_rate:int=16000):
    """Verify raw little-endian signed 16-bit PCM sent by the ESP32 mic."""
    require_no_door_lockout()
    pending=state["voice_pending"]
    if state["mode"]!="VOICE_CODE": raise HTTPException(409,"Hãy chuyển sang chế độ đọc mã 6 số trước")
    if not pending: raise HTTPException(400,"Chưa có mã đọc; hãy tạo mã mới")
    if time.monotonic()>pending["until"]:
        state["voice_pending"]=None
        raise HTTPException(408,"Mã đọc đã hết hạn; hãy tạo mã mới")
    raw=await request.body()
    require_current_voice_code(pending)
    if pending.get("mic_checking") or (pending.get("door_mic_only") and pending.get("mic_upload_until", 0) <= time.monotonic()):
        raise HTTPException(409, "Không có lượt thu micro cửa đang chờ.")
    pending.pop("mic_upload_until",None)
    pending.pop("mic_capture_at",None)
    if not 8000<=sample_rate<=96000: raise HTTPException(400,"Tần số lấy mẫu không hợp lệ")
    if len(raw)<sample_rate*2 or len(raw)>20*sample_rate*2 or len(raw)%2:
        message="Âm thanh từ ESP32 quá ngắn hoặc sai định dạng."
        await publish({"type":"mic_capture","phase":"error","message":message})
        raise HTTPException(400,message)
    pcm=np.frombuffer(raw,dtype="<i2")
    if int(pcm.max())-int(pcm.min())<=2:
        message="Mic ESP32 gửi tín hiệu im lặng. Kiểm tra VDD 3,3 V, GND, L/R và dây SD vào GPIO40."
        await publish({"type":"mic_capture","phase":"error","message":message})
        raise HTTPException(422,message)
    samples=pcm.astype(np.float32)/32768.0
    pending["mic_checking"] = True
    try:
        await publish({"type":"mic_capture","phase":"checking"})
        try: transcript=await asyncio.to_thread(engine.transcribe_speech,samples,sample_rate)
        except RuntimeError as e:
            await publish({"type":"mic_capture","phase":"error","message":str(e)})
            raise HTTPException(503,str(e))
        except (ValueError,TypeError) as e:
            await publish({"type":"mic_capture","phase":"error","message":str(e)})
            raise HTTPException(400,str(e))
        try:
            success = await finish_voice_verification(pending, transcript)
        except HTTPException as exc:
            await publish({"type": "voice_result", "ok": False, "message": exc.detail})
            raise
        if not success:
            await publish({"type":"voice_result","ok":False,"message":f"Whisper nghe: {transcript or 'không nhận ra lời nói'}"})
            raise HTTPException(401, f"Mã nghe được chưa khớp. Whisper nhận: {transcript or 'không nhận ra lời nói'}")
        await publish({"type":"voice_result","ok":True,"message":f"Đọc đúng mã ({transcript}); đã gửi lệnh mở cửa."})
        return {"ok":True,"transcript":transcript}
    finally:
        pending.pop("mic_checking", None)


@app.post("/api/voice/capture")
async def request_mic_capture():
    require_no_door_lockout()
    pending=state["voice_pending"]
    if state["mode"]!="VOICE_CODE" or not pending:
        raise HTTPException(409,"Hãy chọn Đọc mã 6 số và tạo mã mới trước")
    require_current_voice_code(pending)
    now = time.monotonic()
    require_door_mic_available(now)
    if door_mic_phase(pending, now) in ("recording", "checking"):
        raise HTTPException(409, "Micro cửa đang xử lý lượt đọc hiện tại.")
    pending.setdefault("mic_capture_at",now)
    return {"ok":True,"message":"Đã yêu cầu ESP32 thu âm 7 giây"}

@app.get("/api/voice/capture/poll")
async def poll_mic_capture(background_tasks:BackgroundTasks):
    now=time.monotonic()
    state["mic_last_poll"]=now
    pending=state["voice_pending"]
    if (bridge.lockout_remaining_ms() or state["mode"]!="VOICE_CODE" or not pending or now>pending["until"]
            or now<pending.get("mic_capture_at",float("inf"))):
        return {"capture":False}
    pending.pop("mic_capture_at")
    pending["mic_upload_until"]=now+MIC_UPLOAD_TIMEOUT
    background_tasks.add_task(publish,{"type":"mic_capture","phase":"recording","seconds":MIC_RECORD_SECONDS})
    return {"capture":True}

def normalize_spoken_code(text):
    text=unicodedata.normalize("NFKD",str(text).casefold())
    text="".join(ch for ch in text if not unicodedata.combining(ch)).replace("đ","d")
    digit_words={"khong":"0","mot":"1","hai":"2","ba":"3","bon":"4","tu":"4","nam":"5","lam":"5","sau":"6","bay":"7","bai":"7","tam":"8","chin":"9","chinh":"9"}
    result=""
    for word in re.findall(r"[a-z]+|[0-9]+",text):
        if word.isdigit(): result+=word
        elif word in digit_words: result+=digit_words[word]
    return result if len(result)==6 else None
@app.websocket("/ws")
async def ws_ui(ws:WebSocket):
    await ws.accept(); clients.add(ws)
    try:
        await ws.send_json({"type":"status","models":engine.status,**door_status(),"telemetry":bridge.telemetry})
        while True:
            msg=await ws.receive_json()
            if msg.get("action")=="ping": await ws.send_json({"type":"pong"})
    except WebSocketDisconnect: clients.discard(ws)
async def toggle_hardware_auth_mode():
    next_mode="VOICE_CODE" if state["mode"]=="FACE_ONLY" else "FACE_ONLY"
    if next_mode == "VOICE_CODE" and bridge.lockout_remaining_ms():
        return
    await set_auth_mode(next_mode,"hardware")


async def publish_door_telemetry():
    await publish({"type": "telemetry", "telemetry": bridge.telemetry, **door_status()})


async def handle_esp_door_telemetry(ws, data):
    if ws is not bridge.esp_socket:
        return
    bridge.telemetry.update({"door": data.get("door", bridge.telemetry["door"]),
                             "rssi": data.get("rssi", bridge.telemetry["rssi"]), "online": True})
    entering_lockout = False
    if bridge.door_reports and "locked" in data:
        locked, remaining = data["locked"], data.get("lockout_remaining_ms")
        if (locked is None or type(locked) is bool) and type(remaining) is int and 0 <= remaining <= 30000:
            entering_lockout = remaining > 0 and not bridge.lockout_remaining_ms()
            bridge.lockout_until = time.monotonic() + remaining / 1000
            bridge.door_state_received = True
            state["locked"] = locked
            state["unlock_until"] = 0
            if entering_lockout:
                state["voice_pending"] = None
    if data.get("event") == "DOOR_COMMAND_RESULT":
        bridge.confirm_door_command(ws, data)
    if entering_lockout:
        await publish({"type":"voice_expired"})
    await publish_door_telemetry()


@app.websocket("/ws/esp32")
async def ws_esp32(ws:WebSocket):
    await ws.accept()
    bridge.bind_door_socket(ws, ws.query_params.get("door_state") == "1")
    bridge.set_source("esp32")
    bridge.telemetry["online"] = True
    await publish({"type":"esp32","online":True})
    await publish({"type":"camera_source","source":"esp32","url":bridge.url})
    await publish_door_telemetry()
    try:
        while True:
            message=await ws.receive()
            if message["type"]=="websocket.disconnect": break
            if message.get("bytes") is not None:
                if bridge.source!="esp32" or bridge.esp_socket is not ws: continue
                frame=cv2.imdecode(np.frombuffer(message["bytes"],np.uint8),cv2.IMREAD_COLOR)
                if frame is not None:
                    with bridge.lock: bridge.latest=frame; bridge.latest_source="esp32"; bridge.latest_at=time.monotonic()
                continue
            try: data=json.loads(message.get("text") or "{}")
            except json.JSONDecodeError: continue
            if data.get("event") in ("HEARTBEAT", "TELEMETRY", "DOOR_COMMAND_RESULT"):
                await handle_esp_door_telemetry(ws, data)
            elif data.get("event")=="AUTH_MODE_TOGGLE" and bridge.esp_socket is ws:
                await toggle_hardware_auth_mode()
            elif (data.get("event")=="FRAME" and data.get("image")
                  and bridge.source=="esp32" and bridge.esp_socket is ws):
                raw=base64.b64decode(data["image"]); frame=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
                if frame is not None:
                    with bridge.lock: bridge.latest=frame; bridge.latest_source="esp32"; bridge.latest_at=time.monotonic()
    except WebSocketDisconnect: pass
    finally:
        if bridge.esp_socket is ws:
            bridge.esp_socket = None
            bridge.door_state_received = False
            bridge.telemetry["door"] = "unknown"
        bridge.cancel_door_reply(ws)
        bridge.telemetry["online"] = bool(bridge.esp_socket or bridge.controller_socket)
        await publish({"type":"esp32","online":bridge.telemetry["online"]})
        await publish_door_telemetry()
@app.websocket("/ws/esp32-control")
async def ws_esp32_control(ws:WebSocket):
    await ws.accept(); bridge.controller_socket=ws; bridge.telemetry["online"]=True; await publish({"type":"esp32","online":True}); await ws.send_json({"event":"AUTH_MODE","mode":state["mode"]})
    try:
        while True:
            message=await ws.receive()
            if message.get("bytes") is not None: continue
            try: data=json.loads(message.get("text") or "{}")
            except json.JSONDecodeError: continue
            if data.get("event") in ("HEARTBEAT","TELEMETRY"):
                bridge.telemetry.update({"door":data.get("door",bridge.telemetry["door"]),"rssi":data.get("rssi",bridge.telemetry["rssi"]),"online":True})
                mode = data.get("mode")
                if mode in ("FACE_ONLY", "VOICE_CODE") and mode != state["mode"]:
                    if mode != "VOICE_CODE" or not bridge.lockout_remaining_ms():
                        await set_auth_mode(mode, "hardware")
                await publish({"type":"telemetry","telemetry":bridge.telemetry})
            elif data.get("event")=="AUTH_MODE_TOGGLE":
                await toggle_hardware_auth_mode()
    except WebSocketDisconnect: pass
    finally:
        if bridge.controller_socket is ws: bridge.controller_socket=None
        bridge.telemetry["online"]=bool(bridge.esp_socket or bridge.controller_socket); await publish({"type":"esp32","online":bridge.telemetry["online"]})
@app.websocket("/ws/esp32-cam")
async def ws_cam(ws:WebSocket):
    await ws.accept()
    try:
        while True:
            raw=await ws.receive_bytes(); frame=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
            if frame is not None:
                with bridge.lock: bridge.latest=frame; bridge.latest_source="esp32"; bridge.latest_at=time.monotonic()
    except WebSocketDisconnect: pass

if __name__=="__main__":
    import uvicorn
    uvicorn.run("app:app",host=config.HOST,port=config.PORT,reload=False)
