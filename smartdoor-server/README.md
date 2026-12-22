# SmartDoor AIoT Server

The FastAPI backend serves the SmartDoor dashboard and handles face recognition, anti-spoofing, six-digit voice-code verification, camera frames, events, and ESP32 door commands. Start it with `run.bat` (Windows) or `python -m uvicorn app:app --host 0.0.0.0 --port 8000`.

Voice verification uses faster-whisper. Place the local Whisper `model.bin` and its tokenizer/config files in `models/Model 4/`; the large weight file is intentionally not tracked in Git. The dashboard supports a computer microphone and an ESP32-S3 I2S microphone.
