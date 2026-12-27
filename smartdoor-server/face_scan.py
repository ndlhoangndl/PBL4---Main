"""Find the requested head turn with YuNet landmarks during enrollment."""

import cv2
import numpy as np


class FacePoseDetector:
    INPUT_SIZE = (320, 320)

    def __init__(self, model_path):
        self.detector = cv2.FaceDetectorYN.create(str(model_path), "", self.INPUT_SIZE, .75)

    def pose(self, frame):
        resized = cv2.resize(frame, self.INPUT_SIZE)
        _, faces = self.detector.detect(resized)
        if faces is None or len(faces) != 1:
            return None

        landmarks = faces[0, 4:10].reshape(3, 2).copy()
        height, width = frame.shape[:2]
        landmarks *= (width / self.INPUT_SIZE[0], height / self.INPUT_SIZE[1])
        eye_one, eye_two, nose = landmarks
        left_eye, right_eye = sorted((eye_one, eye_two), key=lambda point: point[0])
        eye_axis = right_eye - left_eye
        eye_distance_squared = float(eye_axis @ eye_axis)
        if eye_distance_squared < 1:
            return None
        offset = float((nose - (left_eye + right_eye) * .5) @ eye_axis) / eye_distance_squared
        # Camera preview is not mirrored. A nose shift to image right turns toward the person's left.
        if np.abs(offset) <= .15:
            return "front"
        if offset >= .20:
            return "left"
        if offset <= -.20:
            return "right"
        return None
