"""Small SQLite event and member store."""
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = Path(__file__).resolve().parent / "smartdoor.db"

def connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS members (user_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, user_id TEXT, display_name TEXT,
            result TEXT NOT NULL, face_score REAL, spoof_score REAL, voice_score REAL, image_path TEXT)""")

def upsert_member(user_id, display_name=None):
    with connect() as db:
        db.execute("INSERT INTO members VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name",
                   (user_id, display_name or user_id, datetime.now(timezone.utc).isoformat()))

def member_exists(user_id):
    with connect() as db:
        return db.execute("SELECT 1 FROM members WHERE user_id = ?", (user_id,)).fetchone() is not None

def delete_member(user_id):
    with connect() as db:
        db.execute("DELETE FROM members WHERE user_id=?", (user_id,))

def list_members():
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM members ORDER BY display_name")]

def add_event(result, user_id=None, display_name=None, face_score=None, spoof_score=None, voice_score=None, image_path=None):
    with connect() as db:
        cur = db.execute("INSERT INTO events(timestamp,user_id,display_name,result,face_score,spoof_score,voice_score,image_path) VALUES(?,?,?,?,?,?,?,?)",
                         (datetime.now(timezone.utc).isoformat(), user_id, display_name, result, face_score, spoof_score, voice_score, image_path))
        return cur.lastrowid

def recent_events(limit=100):
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (min(max(int(limit),1),500),))]
