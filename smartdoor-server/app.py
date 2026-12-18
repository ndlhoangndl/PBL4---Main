"""SmartDoor AIoT FastAPI server."""
import asyncio, base64, time, os, json, binascii
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import cv2, numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, UploadFile, File, Form
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
import config, database
from ai_engine import AIEngine
from esp32_bridge import ESP32Bridge

engine=AIEngine(); bridge=None
clients=set(); state={"mode":"FACE_ONLY","locked":True,"unlock_until":0,"last_unlock":0,"voice_pending":None,"spoof_streak":0,"face_threshold":config.FACE_THRESHOLD,"spoof_threshold":config.ANTISPOOF_THRESHOLD,"voice_threshold":config.VOICE_THRESHOLD,"unlock_duration":config.UNLOCK_DURATION}
@asynccontextmanager
async def lifespan(app):
    global bridge
    database.init_db(); os.makedirs(config.CAPTURES_DIR,exist_ok=True)
    bridge=ESP32Bridge(config.ESP32_CAM_URL)
    try:
        settings=json.loads(config.CAMERA_SETTINGS_PATH.read_text(encoding="utf-8").lstrip("\ufeff"))
        bridge.set_source(settings.get("source","webcam"),settings.get("url",config.ESP32_CAM_URL))
    except (OSError,ValueError,TypeError): pass
    task=asyncio.create_task(camera_loop())
    yield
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
    x1,y1,x2,y2=map(int,max(found,key=lambda d:d["confidence"])["box"])
    h,w=frame.shape[:2]; mx=max(1,(x2-x1)//10); my=max(1,(y2-y1)//10)
    crop=frame[max(0,y1-my):min(h,y2+my),max(0,x1-mx):min(w,x2+mx)]
    if crop.size==0: raise HTTPException(422,"Vùng khuôn mặt không hợp lệ")
    return crop

async def unlock(user="remote"):
    now=time.monotonic()
    if now-state["last_unlock"] < config.UNLOCK_COOLDOWN: return False
    state["last_unlock"]=now; state["locked"]=False; state["unlock_until"]=now+state["unlock_duration"]
    await bridge.send_command({"event":"DOOR_COMMAND","action":"UNLOCK","user":user,"duration_sec":state["unlock_duration"]})
    await publish({"type":"lock","locked":False,"until":state["unlock_until"],"user":user})
    return True

async def camera_loop():
    previous_frame_time=time.monotonic()
    access_latched=False
    last_known_face=time.monotonic()
    while True:
        frame=bridge.frame()
        if frame is not None:
            detections=engine.detect(frame); boxes=[]
            known_this_frame=False
            for det in detections:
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
                    if state["mode"]=="FACE_AND_VOICE_2FA":
                        pending=state["voice_pending"]
                        if not pending or pending["user"]!=info["user"]:
                            state["voice_pending"]={"user":info["user"],"until":time.monotonic()+config.VOICE_TIMEOUT,"info":info}
                            await publish({"type":"voice_pending","user":info["user"],"seconds":config.VOICE_TIMEOUT})
                    elif not access_latched and await unlock(info["user"]):
                        await event("Mở cửa thành công",info,frame)
                        access_latched=True
            if not known_this_frame and time.monotonic()-last_known_face>1.2:
                access_latched=False
                state["voice_pending"]=None
            ok,jpg=cv2.imencode(".jpg",frame,[int(cv2.IMWRITE_JPEG_QUALITY),72])
            if ok:
                now=time.monotonic(); fps=round(1/max(.001,now-previous_frame_time),1); previous_frame_time=now
                payload={"type":"frame","image":"data:image/jpeg;base64,"+base64.b64encode(jpg).decode(),"boxes":boxes,"fps":fps,"telemetry":bridge.telemetry,"locked":state["locked"]}
                await publish(payload)
        now=time.monotonic()
        if not state["locked"] and now>=state["unlock_until"]:
            state["locked"]=True; await bridge.send_command({"event":"DOOR_COMMAND","action":"LOCK"}); await publish({"type":"lock","locked":True})
        pending=state["voice_pending"]
        if pending and now>pending["until"]: state["voice_pending"]=None; await publish({"type":"notice","message":"Hết thời gian xác thực giọng nói"})
        await asyncio.sleep(.04)

@app.get("/",response_class=HTMLResponse)
async def index():
    with open(config.STATIC_DIR/"index.html",encoding="utf-8") as f: return f.read()
@app.get("/api/status")
async def status(): return {"models":engine.status,"antispoof_enabled":engine.antispoof_enabled,"camera_source":bridge.source,"camera_url":bridge.url,"camera_has_frame":bridge.frame() is not None,"camera_frame_source":bridge.frame_source(),"mode":state["mode"],"locked":state["locked"],"telemetry":bridge.telemetry,"thresholds":{k:state[k] for k in ("face_threshold","spoof_threshold","voice_threshold","unlock_duration")}}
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
    if m not in ("FACE_ONLY","FACE_AND_VOICE_2FA"): raise HTTPException(400,"Chế độ không hợp lệ")
    state["mode"]=m; return {"mode":m}
@app.post("/api/thresholds")
async def thresholds(payload:dict):
    for key,lo,hi in (("face_threshold",.1,.99),("spoof_threshold",.1,.99),("voice_threshold",.1,.99),("unlock_duration",1,30)):
        if key in payload: state[key]=max(lo,min(hi,float(payload[key])))
    config.FACE_THRESHOLD=state["face_threshold"]; config.ANTISPOOF_THRESHOLD=state["spoof_threshold"]; config.VOICE_THRESHOLD=state["voice_threshold"]
    return {k:state[k] for k in ("face_threshold","spoof_threshold","voice_threshold","unlock_duration")}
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
    database.delete_member(user_id); engine.face_db.pop(user_id,None); engine.voice_db.pop(user_id,None)
    for path,db in ((config.FACE_DB_PATH,engine.face_db),(config.VOICE_DB_PATH,engine.voice_db)):
        try: np.save(path,db,allow_pickle=True)
        except OSError: pass
    return {"ok":True}
@app.post("/api/enroll/face")
async def enroll_face(user_id:str=Form(...),display_name:str=Form(""),image:UploadFile=File(...)):
    data=np.frombuffer(await image.read(),np.uint8); frame=cv2.imdecode(data,cv2.IMREAD_COLOR)
    if frame is None: raise HTTPException(400,"Ảnh không hợp lệ")
    crop=crop_detected_face(frame)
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
    try: count=engine.enroll_face(user_id,crop)
    except RuntimeError as e: raise HTTPException(503,str(e))
    database.upsert_member(user_id,display_name); return {"ok":True,"user_id":user_id,"samples":count}
@app.post("/api/enroll/face/video-frames")
async def enroll_face_video_frames(payload:dict):
    user_id=str(payload.get("user_id","")).strip(); display_name=str(payload.get("display_name","")).strip()
    frames=payload.get("frames",[])
    if not user_id: raise HTTPException(400,"Cần mã người dùng")
    if not isinstance(frames,list) or not 3<=len(frames)<=12:
        raise HTTPException(400,"Cần từ 3 đến 12 khung hình trong video")
    crops=[]; rejected=0
    for encoded in frames:
        try:
            if not isinstance(encoded,str): raise ValueError("frame không hợp lệ")
            raw=base64.b64decode(encoded.split(",",1)[-1],validate=True)
            frame=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
            if frame is None: raise ValueError("ảnh không hợp lệ")
            found=engine.detect(frame)
            if not found: rejected+=1; continue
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
    try: total,added=engine.enroll_face_batch(user_id,crops)
    except RuntimeError as e: raise HTTPException(503,str(e))
    database.upsert_member(user_id,display_name)
    return {"ok":True,"user_id":user_id,"samples":total,"added":added,"rejected":rejected}
@app.post("/api/verify-voice")
async def verify_voice(payload:dict):
    pending=state["voice_pending"]; user=payload.get("user_id") or (pending or {}).get("user")
    if not user: raise HTTPException(400,"Chưa có khuôn mặt chờ xác thực")
    res=engine.verify_voice(payload.get("samples",[]),int(payload.get("sample_rate",16000)),user)
    if res.get("ok"):
        state["voice_pending"]=None
        if await unlock(user): await event("Mở cửa thành công",{**(pending or {}).get("info",{}),"voice_score":res["score"]})
    else: await event("Từ chối giọng nói",{"user":user,"voice_score":res.get("score")})
    return res
@app.post("/api/enroll/voice")
async def enroll_voice(payload:dict):
    user=str(payload.get("user_id","")).strip(); samples=payload.get("samples",[])
    if not user or len(samples)<3: raise HTTPException(400,"Cần mã thành viên và đủ 3 mẫu")
    try: count=engine.enroll_voice(user,samples,int(payload.get("sample_rate",16000)))
    except ValueError as e: raise HTTPException(400,str(e))
    except RuntimeError as e: raise HTTPException(503,str(e))
    database.upsert_member(user,payload.get("display_name") or user)
    return {"ok":True,"user_id":user,"samples":count}
@app.websocket("/ws")
async def ws_ui(ws:WebSocket):
    await ws.accept(); clients.add(ws)
    try:
        await ws.send_json({"type":"status","models":engine.status,"locked":state["locked"]})
        while True:
            msg=await ws.receive_json()
            if msg.get("action")=="ping": await ws.send_json({"type":"pong"})
    except WebSocketDisconnect: clients.discard(ws)
@app.websocket("/ws/esp32")
async def ws_esp32(ws:WebSocket):
    await ws.accept(); bridge.esp_socket=ws; bridge.set_source("esp32"); bridge.telemetry["online"]=True; await publish({"type":"esp32","online":True}); await publish({"type":"camera_source","source":"esp32","url":bridge.url})
    try:
        while True:
            message=await ws.receive()
            if message.get("bytes") is not None:
                frame=cv2.imdecode(np.frombuffer(message["bytes"],np.uint8),cv2.IMREAD_COLOR)
                if frame is not None:
                    with bridge.lock: bridge.latest=frame; bridge.latest_source="esp32"; bridge.latest_at=time.monotonic()
                continue
            try: data=json.loads(message.get("text") or "{}")
            except json.JSONDecodeError: continue
            if data.get("event") in ("HEARTBEAT","TELEMETRY"):
                bridge.telemetry.update({"door":data.get("door",bridge.telemetry["door"]),"rssi":data.get("rssi",bridge.telemetry["rssi"]),"online":True})
                await publish({"type":"telemetry","telemetry":bridge.telemetry})
            elif data.get("event")=="FRAME" and data.get("image"):
                raw=base64.b64decode(data["image"]); frame=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
                if frame is not None:
                    with bridge.lock: bridge.latest=frame; bridge.latest_source="esp32"; bridge.latest_at=time.monotonic()
    except WebSocketDisconnect: pass
    finally:
        if bridge.esp_socket is ws: bridge.esp_socket=None
        bridge.telemetry["online"]=bool(bridge.esp_socket or bridge.controller_socket); await publish({"type":"esp32","online":bridge.telemetry["online"]})
@app.websocket("/ws/esp32-control")
async def ws_esp32_control(ws:WebSocket):
    await ws.accept(); bridge.controller_socket=ws; bridge.telemetry["online"]=True; await publish({"type":"esp32","online":True})
    try:
        while True:
            message=await ws.receive()
            if message.get("bytes") is not None: continue
            try: data=json.loads(message.get("text") or "{}")
            except json.JSONDecodeError: continue
            if data.get("event") in ("HEARTBEAT","TELEMETRY"):
                bridge.telemetry.update({"door":data.get("door",bridge.telemetry["door"]),"rssi":data.get("rssi",bridge.telemetry["rssi"]),"online":True})
                await publish({"type":"telemetry","telemetry":bridge.telemetry})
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
