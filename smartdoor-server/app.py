"""SmartDoor AIoT FastAPI server."""
import asyncio, base64, time, os, json, binascii, secrets, re, unicodedata
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import cv2, numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, UploadFile, File, Form, Request, BackgroundTasks
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import config, database
from ai_engine import AIEngine
from esp32_bridge import ESP32Bridge

engine=AIEngine(); bridge=None
clients=set(); state={"mode":"FACE_ONLY","locked":True,"unlock_until":0,"last_unlock":0,"voice_pending":None,"mic_last_poll":0,"spoof_streak":0,"face_threshold":config.FACE_THRESHOLD,"spoof_threshold":config.ANTISPOOF_THRESHOLD,"unlock_duration":config.UNLOCK_DURATION}

MIC_START_DELAY=2
MIC_RECORD_SECONDS=7
MIC_UPLOAD_TIMEOUT=12
DISCOVERY_PORT=42100
DISCOVERY_REQUEST=b"PBL4_SMARTDOOR_DISCOVER_V1"
logger=logging.getLogger("uvicorn.error")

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

async def unlock(user="remote", *, auth_method="remote"):
    now=time.monotonic()
    if now-state["last_unlock"] < config.UNLOCK_COOLDOWN: return False
    state["last_unlock"]=now; state["locked"]=False; state["unlock_until"]=now+state["unlock_duration"]
    await bridge.send_command({"event":"DOOR_COMMAND","action":"UNLOCK","user":user,
                               "auth_method":auth_method,"duration_sec":state["unlock_duration"]})
    await publish({"type":"lock","locked":False,"until":state["unlock_until"],"user":user})
    return True

async def set_auth_mode(mode, source="web"):
    if mode not in ("FACE_ONLY","VOICE_CODE"):
        raise HTTPException(400,"Chế độ phải là FACE_ONLY hoặc VOICE_CODE")
    state["mode"]=mode
    state["voice_pending"]=None
    response={"mode":mode,"source":source}
    if mode=="VOICE_CODE":
        code=f"{secrets.randbelow(900000)+100000:06d}"
        pending={"code":code,"until":time.monotonic()+config.VOICE_TIMEOUT,"user":"voice-code","info":{"user":"Xác thực mã giọng nói"}}
        state["voice_pending"]=pending
        response.update({"code":code,"seconds":config.VOICE_TIMEOUT})
        if source=="hardware":
            response["mic_state"]="preparing" if engine.speech_model is not None else "model_missing"
    await bridge.send_command({"event":"AUTH_MODE","mode":mode})
    await publish({"type":"mode",**response})
    if response.get("mic_state")=="preparing" and state["voice_pending"] is pending:
        pending["mic_capture_at"]=time.monotonic()+MIC_START_DELAY
    return response

async def camera_loop():
    previous_frame_time=time.monotonic()
    access_latched=False
    last_known_face=time.monotonic()
    last_presence=None
    last_presence_at=0
    while True:
        frame=bridge.frame()
        mode=state["mode"]
        detections=engine.detect(frame) if frame is not None and (mode=="FACE_ONLY" or bridge.esp_socket) else []
        present=bool(detections)
        now=time.monotonic()
        if bridge.esp_socket and (present!=last_presence or now-last_presence_at>=1):
            await bridge.send_command({"event":"CAMERA_PRESENCE","present":present})
            last_presence=present
            last_presence_at=now
        if frame is not None:
            boxes=[]
            known_this_frame=False
            for det in detections if mode=="FACE_ONLY" else ():
                info=engine.inspect_face(frame,det["box"]); info["box"]=det["box"]; info["detection_score"]=det["confidence"]
                info["label"]=info["user"] or ("Giả mạo" if info["spoof_score"] is not None and not info["real"] else "Người lạ")
                info["kind"]="known" if info["user"] and info["real"] else ("spoof" if not info["real"] else "unknown")
                boxes.append(info)
                if not info["real"] and engine.antispoof_enabled:
                    state["spoof_streak"]+=1
                    if state["spoof_streak"]==3:
                        await bridge.send_command({"event":"ALERT","type":"SPOOF_DETECTED"}); await event("Chặn giả mạo",info,frame)
                else: state["spoof_streak"]=0
                if info["user"] and info["real"]:
                    known_this_frame=True
                    last_known_face=time.monotonic()
                    if state["mode"]=="FACE_ONLY" and not access_latched and await unlock(info["user"],auth_method="face"):
                        await event("Mở cửa thành công",info,frame)
                        access_latched=True
            if not known_this_frame and time.monotonic()-last_known_face>1.2:
                access_latched=False
                if state["mode"]!="VOICE_CODE": state["voice_pending"]=None
            ok,jpg=cv2.imencode(".jpg",frame,[int(cv2.IMWRITE_JPEG_QUALITY),72])
            if ok:
                now=time.monotonic(); fps=round(1/max(.001,now-previous_frame_time),1); previous_frame_time=now
                payload={"type":"frame","image":"data:image/jpeg;base64,"+base64.b64encode(jpg).decode(),"boxes":boxes,"fps":fps,"telemetry":bridge.telemetry,"locked":state["locked"]}
                await publish(payload)
        now=time.monotonic()
        if not state["locked"] and now>=state["unlock_until"]:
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
    challenge={"code":pending["code"],"seconds":max(0,int(pending["until"]-time.monotonic()))} if pending and state["mode"]=="VOICE_CODE" else None
    return {"models":engine.status,"antispoof_enabled":engine.antispoof_enabled,"camera_source":bridge.source,"camera_url":bridge.url,"camera_has_frame":bridge.frame() is not None,"camera_frame_source":bridge.frame_source(),"mode":state["mode"],"voice_challenge":challenge,"mic_online":time.monotonic()-state["mic_last_poll"]<=5,"locked":state["locked"],"telemetry":bridge.telemetry,"thresholds":{k:state[k] for k in ("face_threshold","spoof_threshold","unlock_duration")}}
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
    return await set_auth_mode(payload.get("mode"),"web")
@app.post("/api/thresholds")
async def thresholds(payload:dict):
    for key,lo,hi in (("face_threshold",.1,.99),("spoof_threshold",.1,.99),("unlock_duration",1,30)):
        if key in payload: state[key]=max(lo,min(hi,float(payload[key])))
    config.FACE_THRESHOLD=state["face_threshold"]; config.ANTISPOOF_THRESHOLD=state["spoof_threshold"]
    return {k:state[k] for k in ("face_threshold","spoof_threshold","unlock_duration")}
@app.post("/api/unlock")
async def remote_unlock():
    if not await unlock(): raise HTTPException(429,"Đang trong thời gian chờ giữa các lần mở khóa")
    await event("Mở cửa từ xa"); return {"ok":True}
@app.post("/api/lock")
async def emergency_lock():
    state["locked"]=True; state["unlock_until"]=0; await bridge.send_command({"event":"DOOR_COMMAND","action":"LOCK"}); await publish({"type":"lock","locked":True}); return {"ok":True}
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
@app.post("/api/enroll/face")
async def enroll_face(user_id:str=Form(...),display_name:str=Form(""),allow_same_user:bool=Form(False),image:UploadFile=File(...)):
    data=np.frombuffer(await image.read(),np.uint8); frame=cv2.imdecode(data,cv2.IMREAD_COLOR)
    if frame is None: raise HTTPException(400,"Ảnh không hợp lệ")
    crop=crop_detected_face(frame)
    duplicate=engine.find_duplicate_face(user_id,[crop],allow_same_user)
    if duplicate: raise HTTPException(409,f"Khuôn mặt đã có trong dữ liệu với mã {duplicate['user_id']} (độ khớp {duplicate['score']:.2f}). Đăng ký mới đã bị dừng. Nếu đây là cùng người và bạn muốn thêm góc mặt, hãy bật tùy chọn bổ sung mẫu.")
    try: count=engine.enroll_face(user_id,crop)
    except RuntimeError as e: raise HTTPException(503,str(e))
    database.upsert_member(user_id,display_name); return {"ok":True,"user_id":user_id,"samples":count}
@app.post("/api/enroll/face/current")
async def enroll_face_current(payload:dict):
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
@app.post("/api/enroll/face/video-frames")
async def enroll_face_video_frames(payload:dict):
    user_id=str(payload.get("user_id","")).strip(); display_name=str(payload.get("display_name","")).strip()
    frames=payload.get("frames",[])
    if not user_id: raise HTTPException(400,"Cần mã người dùng")
    if not isinstance(frames,list) or not 3<=len(frames)<=30:
        raise HTTPException(400,"Cần từ 3 đến 30 khung hình trong video")
    crops=[]; rejected=0
    for encoded in frames:
        try:
            if not isinstance(encoded,str): raise ValueError("frame không hợp lệ")
            raw=base64.b64decode(encoded.split(",",1)[-1],validate=True)
            frame=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
            if frame is None: raise ValueError("ảnh không hợp lệ")
            found=engine.detect(frame)
            if len(found)!=1: rejected+=1; continue
            det=max(found,key=lambda d:d["confidence"]); x1,y1,x2,y2=map(int,det["box"])
            if min(x2-x1,y2-y1)<56: rejected+=1; continue
            h,w=frame.shape[:2]; mx=max(1,(x2-x1)//10); my=max(1,(y2-y1)//10)
            crop=frame[max(0,y1-my):min(h,y2+my),max(0,x1-mx):min(w,x2+mx)]
            if crop.size==0 or cv2.Laplacian(cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY),cv2.CV_64F).var()<24:
                rejected+=1; continue
            crops.append(crop)
        except (ValueError,binascii.Error,cv2.error):
            rejected+=1
    if not crops: raise HTTPException(422,"Video chưa có khung hình khuôn mặt đủ rõ; hãy nhìn camera và thử quay lại")
    allow_same_user=bool(payload.get("allow_same_user",False))
    duplicate=engine.find_duplicate_face(user_id,crops,allow_same_user)
    if duplicate: raise HTTPException(409,f"Khuôn mặt đã có trong dữ liệu với mã {duplicate['user_id']} (độ khớp {duplicate['score']:.2f}). Đăng ký mới đã bị dừng. Nếu đây là cùng người và bạn muốn thêm góc mặt, hãy bật tùy chọn bổ sung mẫu.")
    try: total,added=engine.enroll_face_batch(user_id,crops)
    except RuntimeError as e: raise HTTPException(503,str(e))
    database.upsert_member(user_id,display_name)
    return {"ok":True,"user_id":user_id,"samples":total,"added":added,"rejected":rejected}
def require_current_voice_code(pending):
    if state["mode"]!="VOICE_CODE" or state["voice_pending"] is not pending:
        raise HTTPException(409,"Mã đọc đã thay đổi. Hãy thu âm lại bằng mã hiện trên web")
    if time.monotonic()>pending["until"]:
        state["voice_pending"]=None
        raise HTTPException(408,"Mã đọc đã hết hạn. Hãy tạo mã mới")

async def reject_voice_code(pending):
    await bridge.send_command({"event":"VOICE_CODE_REJECTED"})
    await event("Từ chối mã đọc",pending.get("info",{}))

async def unlock_with_voice_code(pending):
    # Consume this challenge before the first await that may send an unlock.
    state["voice_pending"]=None
    if not await unlock(pending["user"],auth_method="voice_code"):
        state["voice_pending"]=pending
        raise HTTPException(429,"Đang trong thời gian chờ giữa các lần mở khóa")
    await event("Mở cửa thành công",pending.get("info",{}))

@app.post("/api/verify-voice")
async def verify_voice(payload:dict):
    pending=state["voice_pending"]
    if state["mode"]!="VOICE_CODE": raise HTTPException(409,"Hãy chuyển hệ thống sang chế độ đọc mã 6 số trước")
    if not pending: raise HTTPException(400,"Chưa có mã đọc; hãy tạo mã mới")
    if time.monotonic()>pending["until"]:
        state["voice_pending"]=None
        raise HTTPException(408,"Mã đọc đã hết hạn; hãy đứng trước camera để nhận mã mới")
    samples=payload.get("samples",[])
    if not isinstance(samples,list) or not samples: raise HTTPException(400,"Chưa nhận được âm thanh từ microphone")
    try: transcript=await asyncio.to_thread(engine.transcribe_speech,samples,int(payload.get("sample_rate",16000)))
    except RuntimeError as e: raise HTTPException(503,str(e))
    except (ValueError,TypeError) as e: raise HTTPException(400,str(e))
    require_current_voice_code(pending)
    if normalize_spoken_code(transcript)!=pending["code"]:
        await reject_voice_code(pending)
        raise HTTPException(401,f"Mã nghe được chưa khớp. Whisper nhận: {transcript or 'không nhận ra lời nói'}")
    await unlock_with_voice_code(pending)
    return {"ok":True,"user":pending["user"],"transcript":transcript}

@app.post("/api/verify-voice-pcm")
async def verify_voice_pcm(request:Request, sample_rate:int=16000):
    """Verify raw little-endian signed 16-bit PCM sent by the ESP32 mic."""
    pending=state["voice_pending"]
    if state["mode"]!="VOICE_CODE": raise HTTPException(409,"Hãy chuyển sang chế độ đọc mã 6 số trước")
    if not pending: raise HTTPException(400,"Chưa có mã đọc; hãy tạo mã mới")
    if time.monotonic()>pending["until"]:
        state["voice_pending"]=None
        raise HTTPException(408,"Mã đọc đã hết hạn; hãy tạo mã mới")
    raw=await request.body()
    require_current_voice_code(pending)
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
    await publish({"type":"mic_capture","phase":"checking"})
    try: transcript=await asyncio.to_thread(engine.transcribe_speech,samples,sample_rate)
    except RuntimeError as e:
        await publish({"type":"mic_capture","phase":"error","message":str(e)})
        raise HTTPException(503,str(e))
    except (ValueError,TypeError) as e:
        await publish({"type":"mic_capture","phase":"error","message":str(e)})
        raise HTTPException(400,str(e))
    require_current_voice_code(pending)
    if normalize_spoken_code(transcript)!=pending["code"]:
        await reject_voice_code(pending)
        await publish({"type":"voice_result","ok":False,"message":f"Whisper nghe: {transcript or 'không nhận ra lời nói'}"})
        raise HTTPException(401,f"Mã nghe được chưa khớp: {transcript or 'không nhận ra lời nói'}")
    await unlock_with_voice_code(pending)
    await publish({"type":"voice_result","ok":True,"message":f"Đọc đúng mã ({transcript}); đã gửi lệnh mở cửa."})
    return {"ok":True,"transcript":transcript}

@app.post("/api/voice/capture")
async def request_mic_capture():
    pending=state["voice_pending"]
    if state["mode"]!="VOICE_CODE" or not pending:
        raise HTTPException(409,"Hãy chọn Đọc mã 6 số và tạo mã mới trước")
    require_current_voice_code(pending)
    if engine.speech_model is None:
        raise HTTPException(503,"Model Whisper chưa sẵn sàng.")
    now=time.monotonic()
    if now-state["mic_last_poll"]>5:
        raise HTTPException(503,"Chưa thấy ESP32 mic trên Wi-Fi. Kiểm tra Serial Monitor và Wi-Fi của board.")
    if pending.get("mic_upload_until",0)>now:
        raise HTTPException(409,"Micro cửa đang thu âm.")
    pending.setdefault("mic_capture_at",now)
    return {"ok":True,"message":"Đã yêu cầu ESP32 thu âm 7 giây"}

@app.get("/api/voice/capture/poll")
async def poll_mic_capture(background_tasks:BackgroundTasks):
    now=time.monotonic()
    state["mic_last_poll"]=now
    pending=state["voice_pending"]
    if (state["mode"]!="VOICE_CODE" or not pending or now>pending["until"]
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
        await ws.send_json({"type":"status","models":engine.status,"locked":state["locked"]})
        while True:
            msg=await ws.receive_json()
            if msg.get("action")=="ping": await ws.send_json({"type":"pong"})
    except WebSocketDisconnect: clients.discard(ws)
async def toggle_hardware_auth_mode():
    next_mode="VOICE_CODE" if state["mode"]=="FACE_ONLY" else "FACE_ONLY"
    await set_auth_mode(next_mode,"hardware")

@app.websocket("/ws/esp32")
async def ws_esp32(ws:WebSocket):
    await ws.accept(); bridge.esp_socket=ws; bridge.set_source("esp32"); bridge.telemetry["online"]=True; await publish({"type":"esp32","online":True}); await publish({"type":"camera_source","source":"esp32","url":bridge.url})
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
            if data.get("event") in ("HEARTBEAT","TELEMETRY"):
                bridge.telemetry.update({"door":data.get("door",bridge.telemetry["door"]),"rssi":data.get("rssi",bridge.telemetry["rssi"]),"online":True})
                await publish({"type":"telemetry","telemetry":bridge.telemetry})
            elif data.get("event")=="AUTH_MODE_TOGGLE" and bridge.esp_socket is ws:
                await toggle_hardware_auth_mode()
            elif (data.get("event")=="FRAME" and data.get("image")
                  and bridge.source=="esp32" and bridge.esp_socket is ws):
                raw=base64.b64decode(data["image"]); frame=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
                if frame is not None:
                    with bridge.lock: bridge.latest=frame; bridge.latest_source="esp32"; bridge.latest_at=time.monotonic()
    except WebSocketDisconnect: pass
    finally:
        if bridge.esp_socket is ws: bridge.esp_socket=None
        bridge.telemetry["online"]=bool(bridge.esp_socket or bridge.controller_socket); await publish({"type":"esp32","online":bridge.telemetry["online"]})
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
                if data.get("mode") in ("FACE_ONLY","VOICE_CODE") and data.get("mode")!=state["mode"]:
                    await set_auth_mode(data["mode"],"hardware")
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
