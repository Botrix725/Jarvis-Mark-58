"""Local hand landmarks from the bundled Apache-2.0 OpenCV Zoo models.

The palm decoding and upright hand crop follow the geometry documented by
OpenCV Zoo's MediaPipe palm/handpose examples. See models/hands/NOTICE.md.
"""

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

_MODELS = Path(__file__).resolve().parent.parent / "models" / "hands"
_PALM_SIZE = 192
_HAND_SIZE = 224
_PALM_POINTS = [0, 5, 9, 13, 17, 1, 2]
HAND_EDGES = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8), (5, 9),
    (9, 10), (10, 11), (11, 12), (9, 13),
    (13, 14), (14, 15), (15, 16), (13, 17),
    (0, 17), (17, 18), (18, 19), (19, 20),
)


def _anchors() -> np.ndarray:
    grids = []
    for side, count in ((24, 2), (12, 6)):
        axis = (np.arange(side, dtype=np.float32) + 0.5) / side
        grid = np.stack(np.meshgrid(axis, axis), axis=-1).reshape(-1, 2)
        grids.append(np.repeat(grid, count, axis=0))
    return np.concatenate(grids)


def _forward(net, names, image):
    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB).astype(np.float32) / 255
    net.setInput(rgb[np.newaxis])
    return net.forward(names)


@dataclass(frozen=True)
class TrackedHand:
    id: int
    points: np.ndarray
    right_score: float

    @property
    def side(self) -> str:
        return "Right" if self.right_score >= 0.5 else "Left"


def _palm_distance(first, second) -> float:
    indices = [0, 5, 9, 13, 17]
    center_a = first[indices].mean(axis=0)
    center_b = second[indices].mean(axis=0)
    scale = max(12, np.linalg.norm(first[0] - first[9]), np.linalg.norm(second[0] - second[9]))
    return float(np.linalg.norm(center_a - center_b) / scale)


class HandTracker:
    """Track up to two palms. Geometry keeps IDs stable across frames."""

    def __init__(self):
        self._palm = cv2.dnn.readNet(str(_MODELS / "palm_detection_mediapipe_2023feb.onnx"))
        self._hand = cv2.dnn.readNet(str(_MODELS / "handpose_estimation_mediapipe_2023feb.onnx"))
        self._palm_outputs = self._palm.getUnconnectedOutLayersNames()
        self._hand_outputs = self._hand.getUnconnectedOutLayersNames()
        self._anchors = _anchors()
        self._tracks = {}
        self._next_id = 0
        self._frame = 0

    def _find_palms(self, frame):
        height, width = frame.shape[:2]
        scale = _PALM_SIZE / max(height, width)
        scaled = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))))
        new_h, new_w = scaled.shape[:2]
        x, y = (_PALM_SIZE - new_w) // 2, (_PALM_SIZE - new_h) // 2
        padded = cv2.copyMakeBorder(scaled, y, _PALM_SIZE - new_h - y,
                                    x, _PALM_SIZE - new_w - x, cv2.BORDER_CONSTANT)
        regressions, logits = _forward(self._palm, self._palm_outputs, padded)
        scores = 1 / (1 + np.exp(-np.clip(logits.reshape(-1), -60, 60)))
        indices = np.flatnonzero(scores >= 0.53)
        if not len(indices):
            return []
        indices = indices[np.argsort(scores[indices])[-64:][::-1]]
        offsets = regressions[0, indices]
        centers = offsets[:, :2] + self._anchors[indices] * _PALM_SIZE
        sizes = np.maximum(offsets[:, 2:4], 0)
        boxes = np.column_stack((centers - sizes / 2, sizes))
        keep = cv2.dnn.NMSBoxes(boxes.tolist(), scores[indices].tolist(), 0.52, 0.30)
        landmarks = offsets[:, 4:].reshape(-1, 7, 2)
        landmarks += self._anchors[indices, None] * _PALM_SIZE
        return [(landmarks[k] - (x, y)) / scale for k in np.asarray(keep).reshape(-1)[:4]]

    def _estimate(self, frame, palm):
        direction = palm[2] - palm[0]
        if np.linalg.norm(direction) < 5:
            return None
        angle = 90 - np.degrees(np.arctan2(-direction[1], direction[0]))
        upright = cv2.getRotationMatrix2D(tuple(palm.mean(axis=0)), float(angle), 1)
        oriented = cv2.transform(np.asarray([palm], dtype=np.float32), upright)[0]
        low, high = oriented.min(axis=0), oriented.max(axis=0)
        span = high - low
        size = float(max(span) * 3)
        if size < 24:
            return None
        center = (high + low) / 2
        center[1] -= span[1] * 0.4
        factor = _HAND_SIZE / size
        crop = upright * factor
        crop[:, 2] += _HAND_SIZE / 2 - center * factor
        image = cv2.warpAffine(frame, crop, (_HAND_SIZE, _HAND_SIZE))
        locations, confidence, handedness, _ = _forward(self._hand, self._hand_outputs, image)
        if float(confidence.reshape(-1)[0]) < 0.78:
            return None
        xy = locations.reshape(21, 3)[:, :2]
        points = cv2.transform(xy[np.newaxis], cv2.invertAffineTransform(crop))[0]
        if not np.isfinite(points).all():
            return None
        return points, float(handedness.reshape(-1)[0])

    def _connect(self, points, right_score, previous=None):
        if previous is not None:
            # Keep pointers steady while preserving enough movement for throws.
            return TrackedHand(previous.id, points * 0.75 + previous.points * 0.25,
                               right_score * 0.18 + previous.right_score * 0.82)
        self._next_id += 1
        return TrackedHand(self._next_id, points, right_score)

    def estimate(self, frame) -> tuple[TrackedHand, ...]:
        self._frame += 1
        found = {}
        for hand, missed in self._tracks.values():
            if missed >= 2:
                continue
            estimated = self._estimate(frame, hand.points[_PALM_POINTS])
            if estimated is None:
                continue
            points, score = estimated
            if (_palm_distance(points, hand.points) < 0.95
                    and all(_palm_distance(points, other.points) >= 0.42 for other in found.values())):
                found[hand.id] = self._connect(points, score, hand)

        # Even a well-tracked first hand cannot tell us that a second one
        # entered the frame. Re-run the detector regularly, and on total loss.
        if not found or (len(found) < 2 and self._frame % 4 == 0):
            for palm in self._find_palms(frame):
                if len(found) >= 2:
                    break
                if any(np.linalg.norm(palm[0] - hand.points[0])
                       < max(10, np.linalg.norm(hand.points[0] - hand.points[9]) * 0.38)
                       for hand in found.values()):
                    continue
                estimated = self._estimate(frame, palm)
                if estimated is None:
                    continue
                points, score = estimated
                if any(_palm_distance(points, hand.points) < 0.42 for hand in found.values()):
                    continue
                unmatched = [hand for hand, _ in self._tracks.values() if hand.id not in found]
                nearest = min(unmatched, key=lambda hand: _palm_distance(points, hand.points), default=None)
                if nearest is not None and _palm_distance(points, nearest.points) > 1.0:
                    nearest = None
                hand = self._connect(points, score, nearest)
                found[hand.id] = hand

        self._tracks = {key: (hand, missed + 1) for key, (hand, missed) in self._tracks.items()
                        if key not in found and missed < 5}
        self._tracks.update({key: (hand, 0) for key, hand in found.items()})
        return tuple(found.values())
