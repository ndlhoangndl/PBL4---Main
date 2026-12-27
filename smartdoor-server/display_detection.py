import cv2
import numpy as np


def _has_bright_bezel(gray, segment, inward, radius):
    """Check for a bright strip separating the screen from its surroundings."""
    positions = np.linspace(.18, .82, 7)[:, None]
    samples = segment[0] + positions * (segment[1] - segment[0])
    offsets = np.r_[np.arange(-radius, radius + 1), -radius - 7, radius + 7]
    pixels = np.rint(samples[:, None, :] + offsets[None, :, None] * inward).astype(int)
    x, y = pixels[:, :, 0], pixels[:, :, 1]
    valid = np.all((x >= 0) & (x < gray.shape[1]) & (y >= 0) & (y < gray.shape[0]), axis=1)
    if valid.sum() < 4:
        return False
    values = gray[y[valid], x[valid]].astype(float)
    bezel = values[:, :-2].max(axis=1)
    outside, inside = values[:, -2], values[:, -1]
    return np.count_nonzero((bezel >= 140) & (bezel - outside >= 14) & (bezel - inside >= 22)) >= 4


def _has_clipped_display_border(gray, segments, directions, center, half):
    """Recognize an upper bezel and side when the other edges leave the camera frame."""
    height, width = gray.shape
    radius = int(np.clip(.2 * min(half), 6, 12))
    # A blurred or compressed bezel can lose its final segment near the image edge.
    edge_margin = max(12, .9 * min(half))
    image_points = segments + center
    for index, tangent in enumerate(directions):
        normal = np.array([-tangent[1], tangent[0]])
        along, across = segments @ tangent, segments @ normal
        cap = across[index].mean()
        face_along = np.abs(tangent) @ half
        face_across = np.abs(normal) @ half
        if not face_across <= abs(cap) <= 6 * face_across:
            continue
        ends = np.sort(along[index])
        if ends[0] > .35 * face_along or ends[1] < -.35 * face_along:
            continue

        inward = -np.sign(cap)
        depth = (across - cap) * inward
        side_positions = along.mean(axis=1)
        side_near_end = np.min(np.abs(side_positions[:, None] - ends), axis=1) <= face_along
        sides = np.flatnonzero(
            (np.abs(directions @ tangent) <= .28) &
            (np.abs(side_positions) >= face_along) &
            (np.abs(side_positions) <= 5 * face_along) &
            side_near_end &
            (depth.min(axis=1) <= abs(cap) - .20 * face_across) &
            (depth.max(axis=1) >= abs(cap) + .35 * face_across)
        )
        if not sides.size or not _has_bright_bezel(gray, image_points[index], normal * inward, radius):
            continue
        for side in sides:
            x, y = image_points[side, depth[side].argmax()]
            if min(x, y, width - 1 - x, height - 1 - y) > edge_margin:
                continue
            toward_face = -np.sign(side_positions[side]) * tangent
            if _has_bright_bezel(gray, image_points[side], toward_face, radius):
                return True
    return False


def has_display_border(frame, box):
    """Check for a display around the face, including phones cut off by the frame."""
    left, top, right, bottom = box
    center = np.array([(left + right) / 2, (top + bottom) / 2])
    half = np.array([(right - left) / 2, (bottom - top) / 2])
    if min(half) < 16:
        return False

    gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.Canny(gray, 25, 70)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, 45,
                            minLineLength=max(45, int(min(half) * 1.3)), maxLineGap=29)
    if lines is None:
        return False

    segments = lines.reshape(-1, 2, 2).astype(float) - center
    vectors = segments[:, 1] - segments[:, 0]
    lengths = np.linalg.norm(vectors, axis=1)
    longest = np.argsort(lengths)[-28:]
    segments = segments[longest]
    directions = vectors[longest] / lengths[longest, None]
    for index, tangent in enumerate(directions):
        normal = np.array([-tangent[1], tangent[0]])
        along, across = segments @ tangent, segments @ normal
        offsets = across.mean(axis=1)
        face_along = np.abs(tangent) @ half
        face_across = np.abs(normal) @ half
        if abs(offsets[index]) < .7 * face_across:
            continue

        parallels = np.flatnonzero((np.abs(directions @ tangent) >= .975) &
                                   (offsets * np.sign(offsets[index]) <= -.7 * face_across))
        for other in parallels[parallels > index]:
            borders = sorted((index, other), key=lambda i: offsets[i])
            low, high = offsets[borders]
            gap = high - low
            if not 1.75 * face_across <= gap <= 6 * face_across:
                continue

            ends = np.sort(along[borders], axis=1)
            start = max(ends[0, 0], ends[1, 0], -face_along)
            end = min(ends[0, 1], ends[1, 1], face_along)
            if end - start < .30 * face_along:
                continue

            side_positions = along.mean(axis=1)
            side_overlap = np.minimum(across.max(axis=1), high) - np.maximum(across.min(axis=1), low)
            side_near_end = np.min(np.abs(side_positions[:, None] - ends.ravel()), axis=1) <= .65 * face_along
            if not np.any((np.abs(directions @ tangent) <= .25) &
                          (np.abs(side_positions) >= face_along) &
                          (np.abs(side_positions) <= 4 * face_along) &
                          (side_overlap >= .63 * gap) & side_near_end):
                continue

            positions = np.linspace(start, end, 7)
            step = np.clip(.18 * face_across, 5, 13)
            contrast = []
            for border, inward in zip(borders, (1, -1)):
                slope = (across[border, 1] - across[border, 0]) / (along[border, 1] - along[border, 0])
                edge_at = across[border, 0] + (positions - along[border, 0]) * slope
                points = center + positions[:, None] * tangent + edge_at[:, None] * normal
                inside = points + inward * step * normal
                outside = points - inward * step * normal
                pixels = np.rint(np.vstack((inside, outside))).astype(int)
                x, y = pixels.T
                if (np.any(x < 0) or np.any(x >= gray.shape[1]) or
                        np.any(y < 0) or np.any(y >= gray.shape[0])):
                    break
                light, dark = np.split(gray[y, x].astype(float), 2)
                contrast.append(np.median(light - dark))
            if len(contrast) == 2 and min(contrast) >= 18:
                return True
    return _has_clipped_display_border(gray, segments, directions, center, half)
