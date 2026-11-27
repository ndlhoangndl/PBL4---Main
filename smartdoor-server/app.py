"""SmartDoor AIoT FastAPI server."""
import asyncio, base64, time, os, json, hmac, sqlite3, logging
from uuid import uuid4
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import cv2, numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, UploadFile, File, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
import config, database, server_discovery
from ai_engine import AIEngine
from esp32_bridge import ESP32Bridge
from face_access import FaceAttempt
from face_enrollment import (
    Enrollment, MAX_UPLOAD_BYTES, SAMPLE_COUNT, SESSION_TTL, detected_box, sample_embedding,
)
from pydantic import BaseModel

engine=AIEngine(); bridge=None
clients=set()
attempt = None
commands = {}
enrollments = {}
automatic_unlock_lock = asyncio.Lock()
verification_status_lock = asyncio.Lock()
enrollment_sync_lock = asyncio.Lock()
enrollment_generation = 0
published_enrollment_mode = False
LOCAL_DASHBOARD = {"127.0.0.1", "::1", "localhost"}
state={"mode":"FACE_ONLY","locked":None,"face_threshold":config.FACE_THRESHOLD,"spoof_threshold":config.ANTISPOOF_THRESHOLD,"voice_threshold":config.VOICE_THRESHOLD,"unlock_duration":config.UNLOCK_DURATION}
@asynccontextmanager
async def lifespan(app):
    global bridge
    database.init_db(); os.makedirs(config.CAPTURES_DIR,exist_ok=True)
    database.migrate_face_samples(config.FACE_DB_PATH)
    with database.connect() as db:
        engine.face_db = database.load_face_samples(db)
    bridge=ESP32Bridge(config.ESP32_CAM_URL)
    try:
        settings=json.loads(config.CAMERA_SETTINGS_PATH.read_text(encoding="utf-8").lstrip("\ufeff"))
        bridge.set_source(settings.get("source","esp32"),settings.get("url",config.ESP32_CAM_URL))
    except (OSError,ValueError,TypeError): pass
    tasks = [asyncio.create_task(camera_loop()), asyncio.create_task(server_discovery.advertise())]
    try:
        yield
    finally:
        bridge.running = False
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
app=FastAPI(title="SmartDoor AIoT",lifespan=lifespan)
app.mount("/static",StaticFiles(directory=config.STATIC_DIR),name="static")


@app.middleware("http")
async def local_dashboard(request, call_next):
    if request.method == "GET" and request.url.path == server_discovery.PROBE_PATH:
        return await call_next(request)
    origin = request.headers.get("origin")
    expected = f"{request.url.scheme}://{request.headers.get('host')}"
    if (not request.client or request.client.host not in LOCAL_DASHBOARD
            or request.url.hostname not in LOCAL_DASHBOARD
            or (request.method not in {"GET", "HEAD", "OPTIONS"} and origin and origin != expected)):
        return JSONResponse({"detail": "Mở dashboard trên máy chạy server"}, status_code=403)
    return await call_next(request)


@app.get(server_discovery.PROBE_PATH, include_in_schema=False)
async def device_discovery(request: Request, nonce: str):
    proof = server_discovery.discovery_proof(request.scope.get("server"), nonce, config.DEVICE_KEY)
    if proof is None:
        raise HTTPException(400, "Không xác thực được dịch vụ SmartDoor")
    return PlainTextResponse(proof, headers={"Cache-Control": "no-store"})


def device_authorized(ws):
    return bool(config.DEVICE_KEY) and hmac.compare_digest(
        ws.headers.get("x-smartdoor-key", "").encode(), config.DEVICE_KEY.encode()
    )


async def publish(data):
    for ws in list(clients):
        try: await asyncio.wait_for(ws.send_json(data), timeout=0.3)
        except Exception: clients.discard(ws)


def save_event_image(frame):
    name = f"{uuid4().hex}.jpg"
    try:
        if cv2.imwrite(str(config.CAPTURES_DIR / name), frame):
            return f"captures/{name}"
        logging.getLogger("uvicorn.error").warning("Cannot save SmartDoor event image")
    except (cv2.error, OSError):
        logging.getLogger("uvicorn.error").warning("Cannot save SmartDoor event image", exc_info=True)
    return None


async def event(result, info=None, frame=None, *, esp_only=False):
    info = info or {}
    if frame is None:
        sample = bridge.sample("esp32")
        if sample is None and not esp_only and bridge.source != "esp32":
            sample = bridge.sample(bridge.source)
        if sample is not None:
            frame = sample[0]
    image_path = await asyncio.to_thread(save_event_image, frame) if frame is not None else None
    user = info.get("user")
    face, spoof, voice = (info.get(key) for key in ("face_score", "spoof_score", "voice_score"))
    event_id = database.add_event(result, user, user, face, spoof, voice, image_path)
    await publish({
        "type": "event", "id": event_id, "result": result, "user": user,
        "face_score": face, "spoof_score": spoof, "voice_score": voice, "image_path": image_path,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })

async def send_controller(ws, data):
    if ws is None or ws is not bridge.controller_socket:
        return False
    try:
        await asyncio.wait_for(ws.send_json(data), timeout=1)
        return True
    except (RuntimeError, OSError, WebSocketDisconnect, asyncio.TimeoutError):
        return False


def enrollment_active():
    now = time.monotonic()
    return any(draft.result is None and draft.expires > now for draft in enrollments.values())


async def sync_enrollment_mode(controller=None, reported=None):
    global published_enrollment_mode
    async with enrollment_sync_lock:
        paused = enrollment_active()
        changed = paused != published_enrollment_mode
        if changed or (controller is not None and reported != paused):
            await send_controller(controller or bridge.controller_socket, {
                "event": "ENROLLMENT_STATE", "paused": paused,
            })
        if changed:
            published_enrollment_mode = paused
            await publish({"type": "enrollment", "active": paused})


async def door_command(action, current=None):
    ws = current.controller if current else bridge.controller_socket
    command_id = uuid4().hex
    reply = asyncio.get_running_loop().create_future()
    commands[command_id] = (ws, reply)
    msg = {"event": "DOOR_COMMAND", "action": action, "id": command_id,
           "duration_sec": int(state["unlock_duration"])}
    if current:
        msg["attempt_id"] = current.id
    try:
        if not await send_controller(ws, msg):
            raise HTTPException(503, "ESP32-S3 chưa kết nối")
        try:
            result = await asyncio.wait_for(reply, timeout=2.5)
        except asyncio.TimeoutError:
            raise HTTPException(504, "ESP32-S3 chưa xác nhận lệnh")
        if result is None:
            raise HTTPException(503, "ESP32-S3 đã mất kết nối")
        if not result.get("applied"):
            reasons = {
                "door_open": "MC-38 báo cửa đang mở",
                "busy": "Chốt đang di chuyển hoặc đang ở vị trí mở. Chờ rồi thử lại",
                "servo_unavailable": "ESP32-S3 chưa khởi tạo được PWM servo",
                "servo_pwm_failed": "ESP32-S3 không ghi được PWM servo trên GPIO 1",
                "inside_button": "Lệnh đã bị ngắt bởi nút mở bên trong",
                "expired_attempt": "Lượt xác thực đã hết hạn trên ESP32-S3",
            }
            raise HTTPException(409, reasons.get(result.get("reason"), "ESP32-S3 từ chối lệnh"))
    finally:
        commands.pop(command_id, None)


async def grant_face(current, info, frame, generation):
    async with automatic_unlock_lock:
        if generation != enrollment_generation or enrollment_active():
            await access_result(current, "ENROLLMENT_PAUSED")
            return
        if info["user"] not in engine.face_db:
            await access_result(current, "DENIED")
            return
        try:
            await door_command("UNLOCK", current)
        except HTTPException as error:
            await event(f"Chưa xác nhận mở khóa ({error.detail})", info, frame)
        else:
            await event("Mở khóa bằng khuôn mặt", info, frame)


def scan(frame):
    boxes = []
    with engine.lock:
        for detection in engine.detect(frame):
            info = engine.inspect_face(frame, detection["box"])
            info["box"] = detection["box"]
            info["label"] = (info["user"] or "Người lạ") if info["real"] else "Giả mạo"
            info["kind"] = ("known" if info["user"] else "unknown") if info["real"] else "spoof"
            boxes.append(info)
    return boxes


async def access_result(current, result):
    await send_controller(current.controller, {
        "event": "ACCESS_RESULT", "attempt_id": current.id, "result": result,
    })


async def publish_verification_status(ws=None):
    async with verification_status_lock:
        message = {"type": "face_verification", "active": attempt is not None}
        if ws is None:
            await publish(message)
        else:
            await ws.send_json(message)


async def camera_loop():
    global attempt
    last_preview = 0
    while True:
        if published_enrollment_mode != enrollment_active():
            await sync_enrollment_mode()
        current = None if enrollment_active() else attempt
        camera_socket = bridge.esp_socket
        door = bridge.sample("esp32") if current and camera_socket else None
        boxes = None
        if current and current.expired:
            attempt = None
            result = "DENIED" if current.saw_denied_face else "TIMEOUT"
            await access_result(current, result)
            await publish_verification_status()
            snapshot = current.denied_image if current.denied_image is not None else current.last_image
            await event("Từ chối khuôn mặt" if result == "DENIED" else "Hết thời gian xác thực khuôn mặt",
                        frame=snapshot, esp_only=True)
        elif current and door and door[1] > max(current.started, current.last_frame):
            current.last_frame = door[1]
            current.last_image = door[0]
            boxes = await asyncio.to_thread(scan, door[0])
            if current is attempt and not current.expired and camera_socket is bridge.esp_socket:
                result, info = current.evaluate(boxes, door[0])
                if result:
                    attempt = None
                    if result == "GRANTED":
                        asyncio.create_task(grant_face(current, info, door[0], enrollment_generation))
                    else:
                        await access_result(current, result)
                    await publish_verification_status()
                    if result != "GRANTED":
                        label = "Chặn khuôn mặt giả mạo" if result == "SPOOF" else "Từ chối khuôn mặt"
                        await event(label, info, door[0])

        preview = bridge.sample(bridge.source) if clients else None
        if preview and preview[1] != last_preview:
            frame, captured_at = preview
            if enrollment_active():
                boxes = []
            elif boxes is None or preview is not door:
                boxes = await asyncio.to_thread(scan, frame)
            ok, jpg = await asyncio.to_thread(cv2.imencode, ".jpg", frame)
            if ok:
                fps = round(1 / max(.001, captured_at - last_preview), 1)
                last_preview = captured_at
                await publish({"type": "frame", "image": "data:image/jpeg;base64," + base64.b64encode(jpg).decode(),
                               "boxes": [] if enrollment_active() else boxes,
                               "fps": fps, "telemetry": bridge.telemetry})
        await asyncio.sleep(.04)


@app.get("/",response_class=HTMLResponse)
async def index():
    with open(config.STATIC_DIR/"index.html",encoding="utf-8") as f: return f.read()
@app.get("/api/status")
async def status(): return {"models":engine.status,"antispoof_enabled":engine.antispoof_enabled,"camera_source":bridge.source,"camera_url":bridge.url,"camera_has_frame":bridge.frame() is not None,"camera_frame_source":bridge.frame_source(),"mode":state["mode"],"locked":state["locked"],"telemetry":bridge.telemetry,"enrollment_active":enrollment_active(),"thresholds":{k:state[k] for k in ("face_threshold","spoof_threshold","voice_threshold","unlock_duration")}}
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
    m=payload.get("mode")
    if m != "FACE_ONLY": raise HTTPException(409,"Xác thực giọng nói đang được phát triển")
    state["mode"]=m; return {"mode":m}
@app.post("/api/thresholds")
async def thresholds(payload:dict):
    for key,lo,hi in (("face_threshold",.1,.99),("spoof_threshold",.1,.99),("voice_threshold",.1,.99),("unlock_duration",1,30)):
        if key in payload: state[key]=max(lo,min(hi,float(payload[key])))
    config.FACE_THRESHOLD=state["face_threshold"]; config.ANTISPOOF_THRESHOLD=state["spoof_threshold"]; config.VOICE_THRESHOLD=state["voice_threshold"]
    return {k:state[k] for k in ("face_threshold","spoof_threshold","voice_threshold","unlock_duration")}
@app.post("/api/unlock")
async def remote_unlock():
    await door_command("UNLOCK")
    await event("Mở khóa từ xa")
    return {"ok": True}


@app.post("/api/lock")
async def emergency_lock():
    await door_command("LOCK")
    await event("Khóa từ dashboard")
    return {"ok": True}


@app.get("/api/events")
async def events(limit:int=100): return database.recent_events(limit)
@app.get("/api/members")
async def members(): return database.list_members()
@app.delete("/api/members/{user_id}")
async def delete_member(user_id:str):
    engine.face_db = database.delete_member(user_id)
    for key in [key for key, draft in enrollments.items() if draft.user_id == user_id]:
        del enrollments[key]
    await sync_enrollment_mode()
    with engine.lock:
        if user_id in engine.voice_db:
            updated = {key: value for key, value in engine.voice_db.items() if key != user_id}
            path = config.VOICE_DB_PATH.with_suffix(".tmp.npy")
            np.save(path, updated, allow_pickle=True)
            os.replace(path, config.VOICE_DB_PATH)
            engine.voice_db = updated
    return {"ok":True}


class EnrollmentRequest(BaseModel):
    user_id: str = ""
    display_name: str = ""
    create: bool


def get_enrollment(session_id):
    draft = enrollments.get(session_id)
    if draft is None or draft.expires <= time.monotonic():
        enrollments.pop(session_id, None)
        raise HTTPException(404, "Phiên đăng ký đã hết hạn. Hãy bắt đầu lại")
    return draft


def current_esp_frame():
    sample = bridge.sample("esp32")
    if bridge.esp_socket is None or sample is None:
        raise HTTPException(503, "Chưa có ảnh mới từ ESP32-S3")
    return sample[0]


@app.post("/api/enroll/face/sessions", status_code=201)
async def start_enrollment(payload: EnrollmentRequest):
    global attempt, enrollment_generation
    async with automatic_unlock_lock:
        session_id, draft = create_enrollment(payload)
        canceled, attempt = attempt, None
        enrollment_generation += 1
    await sync_enrollment_mode()
    if canceled:
        await publish_verification_status()
        await access_result(canceled, "ENROLLMENT_PAUSED")
    return {"session_id": session_id, "user_id": draft.user_id,
            "display_name": draft.display_name, "required": SAMPLE_COUNT}


def create_enrollment(payload):
    members = {member["user_id"]: member for member in database.list_members()}
    if payload.create:
        name = payload.display_name.strip()
        if not 1 <= len(name) <= 80:
            raise HTTPException(422, "Nhập tên hiển thị từ 1 đến 80 ký tự")
        reserved = members.keys() | {draft.user_id for draft in enrollments.values()}
        user_id = f"person-{uuid4().hex[:12]}"
        while user_id in reserved:
            user_id = f"person-{uuid4().hex[:12]}"
    else:
        user_id = payload.user_id.strip()
        existing = members.get(user_id)
        if existing is None:
            raise HTTPException(404, "Không tìm thấy thành viên")
        name = existing["display_name"]
    for key in [key for key, draft in enrollments.items() if draft.expires <= time.monotonic()]:
        del enrollments[key]
    if len(enrollments) >= 64:
        raise HTTPException(429, "Có quá nhiều phiên đăng ký. Hãy thử lại sau")
    session_id = uuid4().hex
    draft = enrollments[session_id] = Enrollment(user_id, name, payload.create)
    return session_id, draft


@app.put("/api/enroll/face/sessions/{session_id}/keepalive")
async def keep_enrollment(session_id: str):
    draft = get_enrollment(session_id)
    if draft.result is None:
        draft.expires = time.monotonic() + SESSION_TTL
    return {"ok": True}


def prepare_enrollment_sample(data, frame):
    if data is not None:
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
    if frame is None:
        raise HTTPException(422, "Ảnh tải lên không đọc được")
    with engine.lock:
        embedding, crop = sample_embedding(engine, frame)
    if embedding is None or not np.isfinite(embedding).all() or not np.any(embedding):
        raise HTTPException(503, "Model không tạo được mẫu khuôn mặt")
    scale = min(1, 160 / max(crop.shape[:2]))
    if scale < 1:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", crop)
    if not ok:
        raise HTTPException(422, "Không tạo được ảnh xem lại")
    return embedding, "data:image/jpeg;base64," + base64.b64encode(encoded).decode("ascii")


@app.put("/api/enroll/face/sessions/{session_id}/samples/{slot}")
async def collect_face_sample(session_id: str, slot: int, image: UploadFile | None = File(None)):
    draft = get_enrollment(session_id)
    if draft.result:
        raise HTTPException(409, "Phiên này đã lưu")
    if not 0 <= slot < SAMPLE_COUNT:
        raise HTTPException(422, "Vị trí mẫu không hợp lệ")
    data = await image.read(MAX_UPLOAD_BYTES + 1) if image else None
    if data is not None and len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Ảnh tối đa 5 MB")
    frame = current_esp_frame() if data is None else None
    embedding, preview = await asyncio.to_thread(prepare_enrollment_sample, data, frame)
    draft = get_enrollment(session_id)
    if draft.result:
        raise HTTPException(409, "Phiên này đã lưu")
    warning = draft.check_sample(slot, embedding, engine.face_db.get(draft.user_id))
    draft.samples[slot] = embedding
    draft.expires = time.monotonic() + SESSION_TTL
    return {"slots": sorted(draft.samples), "preview": preview, "warning": warning}


@app.post("/api/enroll/face/sessions/{session_id}/save")
async def save_enrollment(session_id: str):
    draft = get_enrollment(session_id)
    if draft.result:
        return draft.result
    if len(draft.samples) != SAMPLE_COUNT:
        raise HTTPException(422, "Cần đủ ba mẫu đạt yêu cầu")
    existing = engine.face_db.get(draft.user_id)
    for slot, sample in draft.samples.items():
        draft.check_sample(slot, sample, existing)
    try:
        engine.face_db = database.save_face_samples(
            draft.user_id, draft.display_name, draft.create, draft.samples.values(),
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    except sqlite3.Error as error:
        raise HTTPException(503, "Chưa lưu được mẫu. Hãy thử lưu lại") from error
    draft.result = {"user_id": draft.user_id, "samples": len(engine.face_db[draft.user_id])}
    draft.samples.clear()
    draft.expires = time.monotonic() + SESSION_TTL
    await sync_enrollment_mode()
    return draft.result


@app.delete("/api/enroll/face/sessions/{session_id}")
async def cancel_enrollment(session_id: str):
    enrollments.pop(session_id, None)
    await sync_enrollment_mode()
    return {"ok": True}


def verify_face_frame(frame):
    with engine.lock:
        if not engine.antispoof_enabled:
            raise HTTPException(503, "Model chống giả mạo chưa sẵn sàng")
        return engine.inspect_face(frame, detected_box(engine, frame))


@app.post("/api/members/{user_id}/verify-face")
async def test_member_face(user_id: str):
    if enrollment_active():
        raise HTTPException(409, "Hãy lưu hoặc hủy đăng ký trước khi kiểm tra nhận diện")
    if user_id not in engine.face_db:
        raise HTTPException(404, "Thành viên chưa có mẫu khuôn mặt")
    result = await asyncio.to_thread(verify_face_frame, current_esp_frame())
    return {
        "matched": result["real"] and result["user"] == user_id and user_id in engine.face_db,
        "real": result["real"],
        "score": result["face_score"],
    }


@app.post("/api/verify-voice")
@app.post("/api/enroll/voice")
async def voice_paused():
    raise HTTPException(409, "Xác thực giọng nói đang được phát triển")


@app.websocket("/ws")
async def ws_ui(ws:WebSocket):
    origin = ws.headers.get("origin")
    if (not ws.client or ws.client.host not in LOCAL_DASHBOARD or ws.url.hostname not in LOCAL_DASHBOARD
            or (origin and origin != f"http://{ws.headers.get('host')}")):
        await ws.close(code=1008)
        return
    await ws.accept(); clients.add(ws)
    try:
        await ws.send_json({"type":"status","models":engine.status,"locked":state["locked"]})
        await ws.send_json({"type": "enrollment", "active": enrollment_active()})
        await publish_verification_status(ws)
        while True:
            msg=await ws.receive_json()
            if msg.get("action")=="ping": await ws.send_json({"type":"pong"})
    except (WebSocketDisconnect, ValueError): pass
    finally: clients.discard(ws)
@app.websocket("/ws/esp32-cam")
@app.websocket("/ws/esp32")
async def ws_esp32(ws: WebSocket):
    if not device_authorized(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    old = bridge.esp_socket
    bridge.esp_socket = ws
    bridge.clear_frame("esp32")
    bridge.telemetry["camera_online"] = True
    try:
        if old:
            await old.close(code=1000)
        await publish({"type": "telemetry", "telemetry": bridge.telemetry})
        while ws is bridge.esp_socket:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            image = msg.get("bytes")
            if not image or len(image) > 256_000 or not image.startswith(b"\xff\xd8"):
                continue
            received_at = time.monotonic()
            frame = await asyncio.to_thread(cv2.imdecode, np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
            if frame is not None and ws is bridge.esp_socket:
                frame = cv2.rotate(frame, cv2.ROTATE_180)
                bridge.put_frame("esp32", frame, received_at)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if bridge.esp_socket is ws:
            bridge.esp_socket = None
            bridge.clear_frame("esp32")
            bridge.telemetry["camera_online"] = False
            await publish({"type": "telemetry", "telemetry": bridge.telemetry})


async def report_controller(data):
    for key, choices in (("door", ("open", "closed")), ("latch", ("locked", "releasing", "released", "locking", "unknown"))):
        if data.get(key) in choices:
            bridge.telemetry[key] = data[key]
    if isinstance(data.get("rssi"), int):
        bridge.telemetry["rssi"] = data["rssi"]
    state["locked"] = {"locked": True, "released": False}.get(bridge.telemetry["latch"])
    await publish({"type": "lock", "locked": state["locked"]})
    await publish({"type": "telemetry", "telemetry": bridge.telemetry})


@app.websocket("/ws/esp32-control")
async def ws_esp32_control(ws: WebSocket):
    global attempt
    if not device_authorized(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    old = bridge.controller_socket
    bridge.controller_socket = ws
    bridge.telemetry.update(online=True, door="unknown", latch="unknown", rssi=None)
    try:
        if old:
            await old.close(code=1000)
        await sync_enrollment_mode(ws)
        await publish({"type": "esp32", "online": True})
        await report_controller({})
        while ws is bridge.controller_socket:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            try:
                data = json.loads(msg.get("text") or "")
            except ValueError:
                continue
            if not isinstance(data, dict) or ws is not bridge.controller_socket:
                continue
            kind = data.get("event")
            if kind in ("HEARTBEAT", "TELEMETRY", "COMMAND_ACK"):
                reported = data.get("enrollment_paused")
                if isinstance(reported, bool) and reported != enrollment_active():
                    await sync_enrollment_mode(ws, reported)
                command_id = data.get("id")
                if kind == "COMMAND_ACK" and isinstance(command_id, str):
                    sender, reply = commands.get(command_id, (None, None))
                    if sender is ws and not reply.done():
                        reply.set_result(data)
                await report_controller(data)
            elif kind == "ACCESS_REQUEST":
                attempt_id = data.get("attempt_id")
                if not isinstance(attempt_id, str) or not 1 <= len(attempt_id) <= 64:
                    continue
                if enrollment_active():
                    await access_result(FaceAttempt(ws, attempt_id), "ENROLLMENT_PAUSED")
                    continue
                if attempt and attempt.controller is ws:
                    continue
                current = FaceAttempt(ws, attempt_id)
                if not engine.antispoof_enabled or any(engine.sessions.get(key) is None for key in ("face", "recognition")):
                    await access_result(current, "MODEL_UNAVAILABLE")
                else:
                    attempt = current
                    await publish_verification_status()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        if attempt and attempt.controller is ws:
            attempt = None
            await publish_verification_status()
        for sender, reply in list(commands.values()):
            if sender is ws and not reply.done():
                reply.set_result(None)
        if bridge.controller_socket is ws:
            bridge.controller_socket = None
            bridge.telemetry.update(online=False, door="unknown", latch="unknown", rssi=None)
            await publish({"type": "esp32", "online": False})
            await report_controller({})


if __name__=="__main__":
    import uvicorn
    uvicorn.run("app:app",host=config.HOST,port=config.PORT,reload=False,proxy_headers=False)
