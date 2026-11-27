"""Application settings for SmartDoor AIoT."""
from pathlib import Path
import os

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CAPTURES_DIR = STATIC_DIR / "captures"
CAMERA_SETTINGS_PATH = BASE_DIR / "camera_settings.json"
MODEL_ROOT = Path(os.getenv("SMARTDOOR_MODEL_ROOT", str(BASE_DIR / "models")))
MODEL1_PATH = MODEL_ROOT / "Model 1" / "best.onnx"
MODEL2_PATH = MODEL_ROOT / "Model 2" / "rec_arcface.onnx"
FACE_DB_PATH = MODEL_ROOT / "Model 2" / "face_db.npy"
MODEL3_PATH = MODEL_ROOT / "Model 3" / "antispoof.onnx"
MODEL4_PATH = MODEL_ROOT / "Model 4" / "speaker_arcface.onnx"
VOICE_DB_PATH = MODEL_ROOT / "Model 4" / "voice_db.npy"
HOST = os.getenv("SMARTDOOR_HOST", "0.0.0.0")
PORT = int(os.getenv("SMARTDOOR_PORT", "8000"))
ESP32_CAM_URL = os.getenv("ESP32_CAM_URL", "http://192.168.1.100:81/stream")
FACE_THRESHOLD = 0.58
ANTISPOOF_THRESHOLD = 0.55
VOICE_THRESHOLD = 0.38
DETECTION_THRESHOLD = 0.50
NMS_THRESHOLD = 0.45
UNLOCK_DURATION = 5
UNLOCK_COOLDOWN = 6
VOICE_TIMEOUT = 8

DEVICE_KEY_PATH = BASE_DIR / ".device-key"
try:
    DEVICE_KEY = os.getenv("SMARTDOOR_DEVICE_KEY") or DEVICE_KEY_PATH.read_text(encoding="ascii").strip()
except FileNotFoundError:
    DEVICE_KEY = ""
