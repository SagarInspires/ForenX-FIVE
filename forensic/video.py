"""Bounded feature-based stabilization and WebM rendering."""
from pathlib import Path
import tempfile

import cv2 as cv
import numpy as np

from .processing import region

MAX_FRAMES = 240
MAX_VIDEO_PIXELS = 180_000_000


def motion(a, b, mask, model):
    corners = cv.goodFeaturesToTrack(a, 350, 0.012, 6, mask=mask)
    if corners is None or len(corners) < 8:
        raise ValueError("Too few trackable features in the selected area.")
    moved, good, _ = cv.calcOpticalFlowPyrLK(a, b, corners, None, winSize=(23, 23), maxLevel=3)
    if moved is None or good is None:
        raise ValueError("Optical flow could not track the selected frame.")
    returned, backwards, _ = cv.calcOpticalFlowPyrLK(b, a, moved, None, winSize=(23, 23), maxLevel=3)
    if returned is None or backwards is None:
        raise ValueError("Reverse optical flow could not verify the frame.")
    valid = good.ravel().astype(bool) & backwards.ravel().astype(bool)
    valid &= np.linalg.norm((returned - corners).reshape(-1, 2), axis=1) < 1.5
    if valid.sum() < 8:
        raise ValueError("Too few verified motion tracks between frames.")
    src, dst = corners[valid], moved[valid]
    if model == "homography":
        matrix, inliers = cv.findHomography(src, dst, cv.RANSAC, 2.5)
    else:
        estimate, inliers = cv.estimateAffinePartial2D(src, dst, method=cv.RANSAC, ransacReprojThreshold=2.5)
        matrix = np.vstack((estimate, [0, 0, 1])) if estimate is not None else None
    if matrix is None or inliers is None or np.count_nonzero(inliers) < max(7, len(src) * 0.45):
        raise ValueError("Motion tracks do not agree on a stable transform.")
    if not np.isfinite(matrix).all() or not 0.65 < np.linalg.det(matrix[:2, :2]) < 1.5:
        raise ValueError("Estimated transform is outside the supported range.")
    return matrix, int(np.count_nonzero(inliers))


def stabilize(capture, opts, roi, anchors):
    first, last = opts["start"], opts["end"]
    if last < first or not 8 <= last - first + 1 <= MAX_FRAMES:
        raise ValueError(f"Select a range of 8 to {MAX_FRAMES} frames.")
    if first and not capture.set(cv.CAP_PROP_POS_FRAMES, first):
        raise ValueError("The decoder could not seek to the first frame.")
    success, frame = capture.read()
    if not success:
        raise ValueError("The selected first frame is unavailable.")
    h, w = frame.shape[:2]
    count = last - first + 1
    if count * w * h > MAX_VIDEO_PIXELS:
        raise ValueError("Select a shorter frame range for this resolution.")
    fps = capture.get(cv.CAP_PROP_FPS)
    if not np.isfinite(fps) or not 0 < fps <= 240:
        raise ValueError("The decoder did not provide a usable frame rate.")
    local = opts["mode"] == "local"
    if local and roi is None:
        raise ValueError("Draw a rectangular tracking ROI for local stabilization.")
    if opts["model"] not in ("affine", "homography"):
        raise ValueError("Choose an affine or homography motion model.")
    if local and opts["model"] == "homography":
        raise ValueError("Local stabilization uses the affine model.")
    mask = None
    if local:
        x, y, rw, rh = region(roi, frame.shape)
        mask = np.zeros((h, w), np.uint8)
        if anchors:
            for ax, ay in anchors:
                if not x <= ax < x + rw or not y <= ay < y + rh:
                    raise ValueError("Tracking coordinates must lie in the active ROI.")
                cv.circle(mask, (round(ax), round(ay)), 16, 255, -1)
            mask[:y] = 0
            mask[y + rh:] = 0
            mask[:, :x] = 0
            mask[:, x + rw:] = 0
        else:
            mask[y:y + rh, x:x + rw] = 255
    crop_x = int(w * opts["crop"] / 2)
    crop_y = int(h * opts["crop"] / 2)
    width, height = (w - 2 * crop_x) & ~1, (h - 2 * crop_y) & ~1
    crop_matrix = np.float64([[1, 0, -crop_x], [0, 1, -crop_y], [0, 0, 1]])
    trajectory = [np.eye(3)]
    inliers = [None]
    previous = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
    for index in range(first + 1, last + 1):
        ok, next_frame = capture.read()
        if not ok or next_frame.shape[:2] != (h, w):
            raise ValueError(f"Frame {index} could not be decoded at the expected size.")
        current = cv.cvtColor(next_frame, cv.COLOR_BGR2GRAY)
        moved_mask = cv.warpPerspective(mask, trajectory[-1], (w, h), flags=cv.INTER_NEAREST) if local else None
        try:
            step, support = motion(previous, current, moved_mask, opts["model"])
        except ValueError as error:
            raise ValueError(f"Frame {index}: {error}") from error
        accumulated = step @ trajectory[-1]
        if abs(accumulated[2, 2]) < 1e-6:
            raise ValueError(f"Frame {index}: projective normalization failed.")
        trajectory.append(accumulated / accumulated[2, 2])
        inliers.append(support)
        previous = current
    radius = opts["smooth"]
    flattened = np.asarray(trajectory).reshape(count, 9)
    if local:
        target = np.repeat(np.eye(3)[None], count, axis=0)
    else:
        kernel = np.ones(2 * radius + 1) / (2 * radius + 1)
        padded = np.pad(flattened, ((radius, radius), (0, 0)), mode="edge")
        target = np.stack([np.convolve(axis, kernel, mode="valid") for axis in padded.T], axis=1).reshape(count, 3, 3)
    transforms = [crop_matrix @ desired @ np.linalg.inv(observed) for desired, observed in zip(target, trajectory)]
    if not capture.set(cv.CAP_PROP_POS_FRAMES, first):
        raise ValueError("The decoder could not rewind for rendering.")
    with tempfile.TemporaryDirectory(prefix="forenx-stabilize-") as folder:
        path = Path(folder) / "stabilized.webm"
        writer = cv.VideoWriter(str(path), cv.VideoWriter_fourcc(*"VP80"), fps, (width, height))
        if not writer.isOpened():
            writer.release()
            raise ValueError("A VP8/WebM encoder is unavailable in this OpenCV build.")
        try:
            preview = None
            for index, matrix in enumerate(transforms):
                ok, frame = capture.read()
                if not ok:
                    raise ValueError("The decoder could not repeat the selected frame range.")
                view = cv.warpPerspective(frame, matrix, (width, height), flags=cv.INTER_LINEAR)
                writer.write(view)
                if index == 0:
                    preview = view
        finally:
            writer.release()
        data = path.read_bytes()
    return preview, data, {"output_size": [width, height], "fps": fps, "frames": count,
                           "input_to_output": [matrix.tolist() for matrix in transforms],
                           "motion_inliers": inliers, "encoding": "VP8 in WebM; constant nominal frame rate; no audio"}
