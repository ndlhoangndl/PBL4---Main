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
USE_MINIFASNET_V2 = os.getenv("SMARTDOOR_MODEL3", "minifasnet_v2").strip().lower() == "minifasnet_v2"
MODEL3_PATH = MODEL_ROOT / "Model 3" / ("minifasnet_v2.onnx" if USE_MINIFASNET_V2 else "model3_antispoof.onnx")
MODEL3_LEGACY_PATH = MODEL3_PATH.with_name("antispoof.onnx")
MODEL4_PATH = MODEL_ROOT / "Model 4" / "model.bin"
HOST = os.getenv("SMARTDOOR_HOST", "0.0.0.0")
PORT = int(os.getenv("SMARTDOOR_PORT", "8000"))
ESP32_CAM_URL = os.getenv("ESP32_CAM_URL", "http://192.168.1.100:81/stream")
FACE_THRESHOLD = 0.58
# Minimum live-face score for the selected Model 3; 0.75 is the current test threshold.
ANTISPOOF_THRESHOLD = 0.75
SPOOF_ALERT_MAX_REAL_SCORE = 0.15
SPOOF_REPEATED_MAX_REAL_SCORE = 0.35
# Minimum face-crop Laplacian variance for an alert based on score alone.
SPOOF_SCORE_MIN_SHARPNESS = 35.0
DETECTION_THRESHOLD = 0.50
NMS_THRESHOLD = 0.45
UNLOCK_DURATION = 10
UNLOCK_COOLDOWN = 6
VOICE_TIMEOUT = 5 * 60
