"""Collect and validate face samples before committing a member."""
from dataclasses import dataclass, field
from time import monotonic

import cv2
import numpy as np
from fastapi import HTTPException

SAMPLE_COUNT = 3
SESSION_TTL = 90
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
APPEND_REVIEW_SIMILARITY = 0.50


@dataclass
class Enrollment:
    user_id: str
    display_name: str
    create: bool
    expires: float = field(default_factory=lambda: monotonic() + SESSION_TTL)
    samples: dict = field(default_factory=dict)
    result: dict | None = None

    def check_sample(self, slot, embedding, existing):
        if any(np.array_equal(sample, embedding) for index, sample in self.samples.items() if index != slot):
            raise HTTPException(422, "Ảnh này đã được dùng ở góc khác. Hãy chụp ảnh mới")
        if not self.create and existing is not None and len(existing):
            if any(np.array_equal(sample, embedding) for sample in existing):
                raise HTTPException(422, "Ảnh này đã được lưu cho thành viên. Hãy chụp ảnh mới")
            best = float(np.max(existing @ embedding / np.linalg.norm(existing, axis=1)))
            if best < APPEND_REVIEW_SIMILARITY:
                return "Mẫu khác nhiều so với mẫu cũ. Hãy kiểm tra lại người trong ảnh"
        return None


def detected_box(engine, frame):
    if engine.sessions.get("face") is None or engine.sessions.get("recognition") is None:
        raise HTTPException(503, "Model phát hiện hoặc nhận diện chưa sẵn sàng")
    found = engine.detect(frame)
    if not found:
        raise HTTPException(422, "Chưa thấy khuôn mặt. Hãy nhìn vào camera")
    if len(found) != 1:
        raise HTTPException(422, "Chỉ để một khuôn mặt trong khung hình")
    return found[0]["box"]


def sample_embedding(engine, frame):
    box = detected_box(engine, frame)
    x1, y1, x2, y2 = map(int, box)
    height, width = frame.shape[:2]
    face = frame[max(0, y1):min(height, y2), max(0, x1):min(width, x2)]
    if min(face.shape[:2]) < 48:
        raise HTTPException(422, "Khuôn mặt quá nhỏ. Hãy đến gần camera hơn")
    gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
    if not 45 <= float(gray.mean()) <= 225:
        raise HTTPException(422, "Khuôn mặt quá tối hoặc quá sáng. Hãy chỉnh ánh sáng")
    gray = cv2.resize(gray, (96, 96))
    if cv2.Laplacian(gray, cv2.CV_64F).var() < 25:
        raise HTTPException(422, "Ảnh bị mờ. Hãy giữ yên rồi chụp lại")
    crop = engine.crop_face(frame, box)
    return engine.face_embedding(crop), crop
