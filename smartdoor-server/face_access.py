"""One face verification window per exterior sensor request."""
from dataclasses import dataclass, field
import time

ACCESS_SECONDS = 5.5
REQUIRED_FRAMES = 3
UNKNOWN_CONFIRM_SECONDS = 0.9


@dataclass
class FaceAttempt:
    controller: object
    id: str
    started: float = field(default_factory=time.monotonic)
    last_frame: float = 0
    last_image: object | None = None
    denied_image: object | None = None
    user: str | None = None
    matches: int = 0
    spoofs: int = 0
    unknown_frames: int = 0
    unknown_since: float = 0.0
    saw_denied_face: bool = False

    @property
    def expired(self):
        return time.monotonic() - self.started >= ACCESS_SECONDS

    def evaluate(self, boxes, frame=None):
        face = boxes[0] if len(boxes) == 1 else None
        checked = face is not None and face["spoof_score"] is not None
        spoof = checked and not face["real"]
        user = face["user"] if checked and face["real"] else None
        if len(boxes) > 1 or bool(face and face["real"] and not user):
            self.saw_denied_face = True
            self.denied_image = frame
        self.spoofs = self.spoofs + 1 if spoof else 0
        self.matches = self.matches + 1 if user and self.user == user else int(bool(user))
        self.user = user
        if checked and face["real"] and not user:
            if self.unknown_frames == 0:
                self.unknown_since = self.last_frame
            self.unknown_frames += 1
        else:
            self.unknown_frames = 0
        if self.spoofs >= REQUIRED_FRAMES:
            return "SPOOF", face
        if self.matches >= REQUIRED_FRAMES:
            return "GRANTED", face
        if (self.unknown_frames >= REQUIRED_FRAMES
                and self.last_frame - self.unknown_since >= UNKNOWN_CONFIRM_SECONDS):
            return "DENIED", face
        return None, None
