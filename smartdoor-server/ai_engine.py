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
try:
    from faster_whisper import WhisperModel
except ImportError:
    WhisperModel = None

class AIEngine:
    def __init__(self):
        self.lock = threading.RLock()
        self.sessions = {}
        self.face_db = {}
        self.speech_model = None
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
            antispoof_path = config.MODEL3_PATH
            if not config.USE_MINIFASNET_V2 and not antispoof_path.is_file() and config.MODEL3_LEGACY_PATH.is_file():
                antispoof_path = config.MODEL3_LEGACY_PATH
            self.sessions = {
                "face": self._session("Model 1", config.MODEL1_PATH, True),
                "recognition": self._session("Model 2", config.MODEL2_PATH, True),
                "antispoof": self._session("Model 3", antispoof_path, required=True),
            }
            self.antispoof_enabled = self.sessions["antispoof"] is not None
            if self.antispoof_enabled:
                self.status["Model 3"] = f"Sẵn sàng · {antispoof_path.name}"
            self.face_db = self._load_db(config.FACE_DB_PATH)
            self.speech_model = None
            if not os.path.exists(config.MODEL4_PATH):
                self.status["Model 4"] = "Thiếu model Whisper (model.bin)"
            elif WhisperModel is None:
                self.status["Model 4"] = "Cần cài faster-whisper"
            else:
                try:
                    self.speech_model = WhisperModel(str(config.MODEL4_PATH.parent), device="cpu", compute_type="int8", cpu_threads=max(1,min(6,os.cpu_count() or 2)))
                    self.status["Model 4"] = "Whisper · nhận dạng tiếng Việt"
                except Exception as exc:
                    self.status["Model 4"] = f"Lỗi nạp Whisper: {exc}"
            return self.status.copy()

    def transcribe_speech(self, samples, sample_rate):
        if self.speech_model is None:
            raise RuntimeError("Model 4 Whisper chưa sẵn sàng; kiểm tra model.bin và faster-whisper")
        audio=np.asarray(samples,dtype=np.float32).reshape(-1)
        sample_rate=int(sample_rate)
        if not sample_rate <= len(audio) <= 20*sample_rate or not np.isfinite(audio).all():
            raise ValueError("Âm thanh cần dài 1–20 giây và có dữ liệu hợp lệ")
        if not 8000 <= sample_rate <= 96000:
            raise ValueError("Tần số lấy mẫu không hợp lệ")
        if sample_rate!=16000:
            from scipy.signal import resample_poly
            from math import gcd
            divisor=gcd(sample_rate,16000)
            audio=resample_poly(audio,16000//divisor,int(sample_rate)//divisor).astype(np.float32)
        segments,_info=self.speech_model.transcribe(audio,language="vi",beam_size=5,temperature=0.0,vad_filter=False,initial_prompt="Chỉ nghe và chép các chữ số tiếng Việt: không, một, hai, ba, bốn, năm, sáu, bảy, tám, chín. Người nói đọc từng chữ số riêng lẻ.")
        return " ".join(segment.text.strip() for segment in segments).strip()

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

    def find_duplicate_face(self, user_id, images, allow_same_user=False):
        """Return a stored match, optionally allowing more samples for the same ID."""
        with self.lock:
            known_faces={key:value for key,value in self.face_db.items() if not allow_same_user or key!=user_id}
        if not known_faces: return None
        best_user=None; best_score=0.0
        for image in images:
            embedding=self._embedding("recognition",image,(112,112),[.5,.5,.5],[.5,.5,.5])
            user,score=self._match(embedding,known_faces)
            if user is not None and score>best_score: best_user,best_score=user,score
        if best_user is not None and best_score>=config.FACE_THRESHOLD:
            return {"user_id":best_user,"score":float(best_score)}
        return None

    @staticmethod
    def _minifasnet_probability(session, frame, box):
        # The 2.7x MiniFASNet V2 checkpoint expects raw 80x80 BGR pixels.
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = box
        face_width, face_height = x2 - x1 + 1, y2 - y1 + 1
        scale = min(2.7, (width - 1) / face_width, (height - 1) / face_height)
        crop_width, crop_height = face_width * scale, face_height * scale
        left = min(max(0, x1 + (face_width - crop_width) / 2), width - 1 - crop_width)
        top = min(max(0, y1 + (face_height - crop_height) / 2), height - 1 - crop_height)
        patch = frame[int(top):int(top + crop_height) + 1, int(left):int(left + crop_width) + 1]
        blob = cv2.resize(patch, (80, 80)).transpose(2, 0, 1)[None].astype(np.float32)
        logits = session.run(None, {session.get_inputs()[0].name: blob})[0].reshape(-1)
        if logits.size != 3 or not np.isfinite(logits).all():
            raise ValueError("Đầu ra MiniFASNet V2 không hợp lệ")
        weights = np.exp(logits - logits.max())
        return float(weights[1] / weights.sum())  # Class 1 is a live face.

    def inspect_face(self, frame, box):
        h,w=frame.shape[:2]; x1,y1,x2,y2=[int(v) for v in box]
        mx,my=max(1,(x2-x1)//10),max(1,(y2-y1)//10)
        crop=frame[max(0,y1-my):min(h,y2+my),max(0,x1-mx):min(w,x2+mx)]
        if crop.size == 0:
            return {"user": None, "face_score": None, "spoof_score": None, "real": False}
        spoof = None
        sess = self.sessions.get("antispoof")
        if sess is not None:
            try:
                if config.USE_MINIFASNET_V2:
                    probability = self._minifasnet_probability(sess, frame, (x1, y1, x2, y2))
                else:
                    # Model 3 expects 224x224 RGB with the normalization in model3_meta.json.
                    blob = self._blob(crop, (224, 224), [.485, .456, .406], [.229, .224, .225])
                    output_name = sess.get_outputs()[0].name
                    scores = sess.run([output_name], {sess.get_inputs()[0].name: blob})[0].reshape(-1)
                    if output_name == "prob_real" and scores.size == 1:
                        probability = float(scores[0])
                    elif output_name == "probs" and scores.size == 2:
                        probability = float(scores[1])
                    else:
                        raise ValueError("Đầu ra Model 3 không hợp lệ")
                if 0.0 <= probability <= 1.0:
                    spoof = probability
            except Exception:
                spoof = None

        if spoof is None or spoof < config.ANTISPOOF_THRESHOLD:
            return {"user": None, "face_score": None, "spoof_score": spoof, "real": False}

        embedding = self._embedding("recognition", crop, (112, 112), [.5, .5, .5], [.5, .5, .5])
        user, score = self._match(embedding, self.face_db)
        return {"user": user if score >= config.FACE_THRESHOLD else None,
                "face_score": score, "spoof_score": spoof, "real": True}

    def enroll_face(self,user_id,image):
        total,_=self.enroll_face_batch(user_id,[image])
        return total

    def enroll_face_batch(self,user_id,images,*,min_samples=1):
        embeddings=[]
        for image in images:
            emb=self._embedding("recognition",image,(112,112),[.5]*3,[.5]*3)
            if emb is not None and np.isfinite(emb).all() and np.any(emb): embeddings.append(emb)
        if len(embeddings) < min_samples:
            raise RuntimeError("Không trích được đủ mẫu khuôn mặt. Hãy quay lại khi camera có hình rõ.")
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
            os.makedirs(os.path.dirname(config.FACE_DB_PATH),exist_ok=True)
            temp_path=str(config.FACE_DB_PATH)+".tmp.npy"
            np.save(temp_path,{**self.face_db,user_id:updated},allow_pickle=True)
            os.replace(temp_path,config.FACE_DB_PATH)
            self.face_db[user_id]=updated
            return int(updated.shape[0]),int(new.shape[0])
