"""ONNX inference pipeline with optional anti-spoof model hot reload."""
import os
import threading
import numpy as np
import cv2
import config

try:
    import onnxruntime as ort
except ImportError:
    ort = None

class AIEngine:
    def __init__(self):
        self.lock = threading.RLock()
        self.sessions = {}
        self.face_db = {}
        self.voice_db = {}
        self.status = {}
        self.reload()

    def _session(self, name, path, required=False):
        if not ort or not os.path.exists(path):
            if required:
                self.status[name] = "Thiếu model hoặc onnxruntime"
            else:
                self.status[name] = "Chưa nạp (Bypass)"
            return None
        try:
            s = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
            self.status[name] = "Sẵn sàng"
            return s
        except Exception as exc:
            self.status[name] = f"Lỗi nạp: {exc}"
            return None

    def reload(self):
        with self.lock:
            self.sessions = {
                "face": self._session("Model 1", config.MODEL1_PATH, True),
                "recognition": self._session("Model 2", config.MODEL2_PATH, True),
                "antispoof": self._session("Model 3", config.MODEL3_PATH),
                "voice": self._session("Model 4", config.MODEL4_PATH),
            }
            self.antispoof_enabled = self.sessions["antispoof"] is not None
            self.face_db = self._load_db(config.FACE_DB_PATH)
            self.voice_db = self._load_db(config.VOICE_DB_PATH, create=True)
            return self.status.copy()

    def _load_db(self, path, create=False):
        try:
            if os.path.exists(path):
                value = np.load(path, allow_pickle=True).item()
                return value if isinstance(value, dict) else {}
        except Exception:
            pass
        if create:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                np.save(path, {}, allow_pickle=True)
            except OSError:
                pass
        return {}

    @staticmethod
    def _blob(img, size, mean=None, std=None):
        img = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2RGB), size).astype(np.float32) / 255.0
        if mean is not None:
            img = (img - np.asarray(mean, np.float32)) / np.asarray(std, np.float32)
        return np.transpose(img, (2,0,1))[None,...].astype(np.float32)

    @staticmethod
    def _iou(a, b):
        x1,y1=max(a[0],b[0]),max(a[1],b[1]); x2,y2=min(a[2],b[2]),min(a[3],b[3])
        inter=max(0,x2-x1)*max(0,y2-y1)
        return inter/(max(1,(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-inter))

    def detect(self, frame):
        s=self.sessions.get("face")
        if s is None: return []
        h,w=frame.shape[:2]
        x=self._blob(frame,(320,320))
        try: out=s.run(None,{s.get_inputs()[0].name:x})[0]
        except Exception: return []
        arr=np.asarray(out)
        if arr.ndim==3: arr=arr[0]
        # YOLOv8 raw (channels,N) and exported (N,features) layouts.
        if arr.ndim!=2: return []
        if arr.shape[0] <= 128 and arr.shape[1] > arr.shape[0]: arr=arr.T
        candidates=[]
        for row in arr:
            if len(row)<5: continue
            if len(row)==6:
                cx,cy,bw,bh,score,_=row[:6]
            else:
                cx,cy,bw,bh=row[:4]; score=np.max(row[4:])
            if score < config.DETECTION_THRESHOLD: continue
            # Exporters may emit normalized coordinates; scale consistently.
            if max(abs(cx),abs(cy),abs(bw),abs(bh)) <= 2:
                cx*=320; cy*=320; bw*=320; bh*=320
            box=[(cx-bw/2)*w/320,(cy-bh/2)*h/320,(cx+bw/2)*w/320,(cy+bh/2)*h/320]
            box=[max(0,min(w-1,float(box[0]))),max(0,min(h-1,float(box[1]))),max(0,min(w-1,float(box[2]))),max(0,min(h-1,float(box[3])))]
            candidates.append((box,float(score)))
        kept=[]
        for box,score in sorted(candidates,key=lambda z:z[1],reverse=True):
            if all(self._iou(box,b)<config.NMS_THRESHOLD for b,_ in kept): kept.append((box,score))
        return [{"box":b,"confidence":s} for b,s in kept]

    def _embedding(self, name, image, size, mean=None, std=None):
        s=self.sessions.get(name)
        if not s: return None
        try:
            inp=s.get_inputs()[0].name
            result=s.run(None,{inp:self._blob(image,size,mean,std)})[0].reshape(-1).astype(np.float32)
            norm=np.linalg.norm(result)
            return result/norm if norm else result
        except Exception: return None

    @staticmethod
    def _match(embedding, db):
        if embedding is None: return None,0.0
        if not db: return None,0.0
        best,best_score=None,-1.0
        for user, samples in db.items():
            try:
                matrix=np.asarray(samples,dtype=np.float32).reshape(-1,embedding.size)
                norms=np.linalg.norm(matrix,axis=1,keepdims=True); matrix=matrix/np.maximum(norms,1e-9)
                score=float(np.max(matrix@embedding))
                if score>best_score: best,best_score=user,score
            except Exception: continue
        return best,best_score

    def inspect_face(self, frame, box):
        h,w=frame.shape[:2]; x1,y1,x2,y2=[int(v) for v in box]
        mx,my=max(1,(x2-x1)//10),max(1,(y2-y1)//10)
        crop=frame[max(0,y1-my):min(h,y2+my),max(0,x1-mx):min(w,x2+mx)]
        if crop.size==0: return {"user":None,"face_score":0,"spoof_score":None,"real":True}
        spoof=None; real=True
        if self.antispoof_enabled:
            sess=self.sessions["antispoof"]
            try:
                z=sess.run(None,{sess.get_inputs()[0].name:self._blob(crop,(224,224),[.485,.456,.406],[.229,.224,.225])})[0].reshape(-1)
                spoof=float(z[1]); real=spoof>=config.ANTISPOOF_THRESHOLD
            except Exception: real=False
        emb=self._embedding("recognition",crop,(112,112),[.5,.5,.5],[.5,.5,.5])
        user,score=self._match(emb,self.face_db)
        return {"user":user if score>=config.FACE_THRESHOLD else None,"face_score":score,"spoof_score":spoof,"real":real}

    def _voice_embedding(self, samples, sample_rate):
        if not self.sessions.get("voice"): raise RuntimeError("Model 4 chưa sẵn sàng")
        from scipy.signal import resample_poly
        from scipy.signal.windows import hann
        from scipy.fft import rfft
        audio=np.asarray(samples,dtype=np.float32).reshape(-1)
        if not audio.size: raise ValueError("Mẫu âm thanh trống")
        if sample_rate!=16000: audio=resample_poly(audio,16000,int(sample_rate)).astype(np.float32)
        peak=float(np.max(np.abs(audio))); audio=audio*(.9/peak) if peak>0 else audio
        if len(audio)<48000: audio=np.pad(audio,(0,48000-len(audio)))
        elif len(audio)>48000:
            start=(len(audio)-48000)//2; audio=audio[start:start+48000]
        padded=np.pad(audio,(256,256)); frames=np.lib.stride_tricks.sliding_window_view(padded,512)[::160]
        spec=np.abs(rfft(frames*hann(512,sym=False),axis=1))**2
        hz=np.linspace(0,8000,257); mel=lambda f:2595*np.log10(1+f/700)
        edges=mel(np.linspace(0,8000,66)); banks=np.zeros((64,257),np.float32)
        for m in range(64):
            l,c,r=edges[m:m+3]
            banks[m]=np.maximum(0,np.minimum((hz-l)/(c-l),(r-hz)/(r-c)))
        feat=np.log(spec@banks.T+1e-6).T
        feat=(feat-feat.mean())/(feat.std()+1e-6)
        if feat.shape!=(64,301): raise ValueError(f"Log-Mel sai shape {feat.shape}; cần (64, 301)")
        sess=self.sessions["voice"]; inp=next((i.name for i in sess.get_inputs() if i.name=="mel_input"),sess.get_inputs()[0].name)
        emb=sess.run(None,{inp:feat[None,None].astype(np.float32)})[0].reshape(-1).astype(np.float32)
        return emb/max(float(np.linalg.norm(emb)),1e-9)

    def verify_voice(self, samples, sample_rate, user_id):
        try:
            emb=self._voice_embedding(samples,sample_rate)
            _,score=self._match(emb,{user_id:self.voice_db[user_id]} if user_id in self.voice_db else {})
            return {"ok":score>=config.VOICE_THRESHOLD,"score":score}
        except Exception as exc: return {"ok":False,"score":0,"error":str(exc)}

    def enroll_face(self,user_id,image):
        total,_=self.enroll_face_batch(user_id,[image])
        return total

    def enroll_face_batch(self,user_id,images):
        embeddings=[]
        for image in images:
            emb=self._embedding("recognition",image,(112,112),[.5]*3,[.5]*3)
            if emb is not None: embeddings.append(emb)
        if not embeddings: raise RuntimeError("Không trích được embedding khuôn mặt")
        new=np.stack(embeddings).astype(np.float32)
        with self.lock:
            previous=self.face_db.get(user_id)
            if previous is None:
                updated=new
            else:
                old=np.asarray(previous,dtype=np.float32)
                if old.size==0: old=np.empty((0,new.shape[1]),dtype=np.float32)
                elif old.ndim==1: old=old.reshape(1,-1)
                if old.shape[1]!=new.shape[1]:
                    raise RuntimeError(f"Embedding cũ của {user_id} có chiều {old.shape[1]}, model trả {new.shape[1]}")
                updated=np.concatenate((old,new),axis=0)
            self.face_db[user_id]=updated
            os.makedirs(os.path.dirname(config.FACE_DB_PATH),exist_ok=True)
            temp_path=str(config.FACE_DB_PATH)+".tmp.npy"
            np.save(temp_path,self.face_db,allow_pickle=True)
            os.replace(temp_path,config.FACE_DB_PATH)
            return int(updated.shape[0]),int(new.shape[0])

    def enroll_voice(self,user_id,samples,sample_rate):
        if len(samples)<3: raise ValueError("Cần đủ 3 mẫu giọng nói")
        embeddings=np.stack([self._voice_embedding(sample,sample_rate) for sample in samples])
        new=np.mean(embeddings,axis=0); new/=max(float(np.linalg.norm(new)),1e-9)
        with self.lock:
            old=self.voice_db.get(user_id)
            updated=new.reshape(1,-1) if old is None else np.concatenate((np.asarray(old,dtype=np.float32).reshape(-1,new.size),new.reshape(1,-1)),axis=0)
            self.voice_db[user_id]=updated
            os.makedirs(os.path.dirname(config.VOICE_DB_PATH),exist_ok=True)
            temp_path=str(config.VOICE_DB_PATH)+".tmp.npy"
            np.save(temp_path,self.voice_db,allow_pickle=True)
            os.replace(temp_path,config.VOICE_DB_PATH)
            return int(updated.shape[0])
