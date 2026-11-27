"""Small SQLite event and member store."""
import sqlite3
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from datetime import datetime, timezone

import numpy as np

DB_PATH = Path(__file__).resolve().parent / "smartdoor.db"
FACE_SEED_PATH = Path(__file__).resolve().parent / "face-members.seed.sqlite"

@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def init_db():
    with connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS members (user_id TEXT PRIMARY KEY, display_name TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, user_id TEXT, display_name TEXT,
            result TEXT NOT NULL, face_score REAL, spoof_score REAL, voice_score REAL, image_path TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS face_samples (
            user_id TEXT NOT NULL REFERENCES members(user_id) ON DELETE CASCADE,
            digest TEXT NOT NULL, embedding BLOB NOT NULL, PRIMARY KEY(user_id, digest))""")
        db.execute("CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY)")

def insert_samples(db, user_id, samples):
    for sample in samples:
        data = np.asarray(sample, dtype="<f4").tobytes()
        db.execute("INSERT OR IGNORE INTO face_samples VALUES (?, ?, ?)",
                   (user_id, sha256(data).hexdigest(), data))

def migrate_face_samples(path, seed_path=FACE_SEED_PATH):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM migrations WHERE name = 'face_samples_v1'").fetchone():
            return
        if seed_path.is_file() and not db.execute("SELECT 1 FROM members LIMIT 1").fetchone():
            with closing(sqlite3.connect(seed_path.resolve().as_uri() + "?mode=ro", uri=True)) as seed:
                db.executemany("INSERT INTO members VALUES (?, ?, ?)",
                               seed.execute("SELECT user_id, display_name, created_at FROM members"))
                db.executemany("INSERT INTO face_samples VALUES (?, ?, ?)",
                               seed.execute("SELECT user_id, digest, embedding FROM face_samples"))
        elif path.exists():
            legacy = np.load(path, allow_pickle=True).item()
            for user_id, samples in legacy.items():
                samples = np.atleast_2d(np.asarray(samples, dtype="<f4"))
                if samples.ndim != 2 or not np.isfinite(samples).all() or np.any(np.linalg.norm(samples, axis=1) == 0):
                    raise ValueError(f"Mẫu khuôn mặt cũ không hợp lệ: {user_id}")
                db.execute("INSERT OR IGNORE INTO members VALUES (?, ?, ?)",
                           (user_id, user_id, datetime.now(timezone.utc).isoformat()))
                insert_samples(db, user_id, samples)
        db.execute("INSERT INTO migrations VALUES ('face_samples_v1')")

def load_face_samples(db):
    samples = {}
    for row in db.execute("SELECT user_id, embedding FROM face_samples"):
        samples.setdefault(row["user_id"], []).append(np.frombuffer(row["embedding"], dtype="<f4"))
    return {user_id: np.stack(vectors) for user_id, vectors in samples.items()}

def save_face_samples(user_id, display_name, create, samples):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        exists = db.execute("SELECT 1 FROM members WHERE user_id = ?", (user_id,)).fetchone()
        if bool(exists) == create:
            raise ValueError("Mã thành viên đã tồn tại" if create else "Thành viên không còn tồn tại")
        if create:
            db.execute("INSERT INTO members VALUES (?, ?, ?)",
                       (user_id, display_name, datetime.now(timezone.utc).isoformat()))
        insert_samples(db, user_id, samples)
        return load_face_samples(db)

def delete_member(user_id):
    with connect() as db:
        db.execute("DELETE FROM members WHERE user_id=?", (user_id,))
        return load_face_samples(db)

def list_members():
    with connect() as db:
        return [dict(r) for r in db.execute("""SELECT members.*, COUNT(face_samples.digest) AS samples
            FROM members LEFT JOIN face_samples USING (user_id) GROUP BY members.user_id ORDER BY display_name""")]

def add_event(result, user_id=None, display_name=None, face_score=None, spoof_score=None, voice_score=None, image_path=None):
    with connect() as db:
        cur = db.execute("INSERT INTO events(timestamp,user_id,display_name,result,face_score,spoof_score,voice_score,image_path) VALUES(?,?,?,?,?,?,?,?)",
                         (datetime.now(timezone.utc).isoformat(), user_id, display_name, result, face_score, spoof_score, voice_score, image_path))
        return cur.lastrowid

def recent_events(limit=100):
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?", (min(max(int(limit),1),500),))]
