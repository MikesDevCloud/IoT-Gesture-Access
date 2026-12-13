# ---
# jupyter:
#   jupytext:
#     text_representation:
#       extension: .py
#       format_name: percent
#       format_version: '1.3'
#       jupytext_version: 1.19.6
#   kernelspec:
#     display_name: Python 3
#     language: python
#     name: python3
# ---

# %% [markdown]
# # Finger counter: laptop and PYNQ-Z2
#
# Both devices run the same finger counter (`OpenCVCounter`) with the same settings. The only
# difference is where the video is shown, so what works on the laptop behaves the same on the board.
#
# 1. Run the three **Shared** cells (on either device).
# 2. Run the runner for the device you are on:
#
# | Runner  | Output                            | Stop with                         |
# | ------- | --------------------------------- | --------------------------------- |
# | Laptop  | OpenCV window                     | `q` in the window                 |
# | PYNQ-Z2 | frames streamed into the notebook | the kernel's interrupt button (■) |
#
# To tune the counter (box position `roi`, circle size `ring`), change the defaults of
# `OpenCVCounter` and check the result on the laptop. The board then uses the same values.
#
# MediaPipe isn't used because it can't be installed on the PYNQ-Z2's 32-bit ARM CPU.

# %% [markdown]
# ## Shared: camera and drawing helpers

# %%
import os
import time
from contextlib import closing

if os.path.basename(os.getcwd()) == "scripts":
    os.chdir("..")  # the photos go to data/ in the repo root

import cv2
import numpy as np

GREEN = (0, 255, 0)
RED = (0, 0, 255)
WHITE = (255, 255, 255)
YELLOW = (0, 255, 255)


class Resource:
    """Lets counters and displays be used in `with` blocks, so they are always closed."""

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def open_camera(index=0, width=640, height=480):
    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open camera {index}. On the PYNQ, check that it shows up in `ls /dev/video*`.")
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # process the newest frame, not one queued while we were busy
    return cap


def put_text_right(frame, text, y, size, color, thickness):
    """Draw text right-aligned at height y, 10 px from the right edge."""
    (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, size, thickness)
    cv2.putText(frame, text, (frame.shape[1] - tw - 10, y), cv2.FONT_HERSHEY_SIMPLEX, size, color, thickness)


def draw_hud(frame, fingers, fps=None):
    """Finger count and fps in the top-right corner, away from the counting box."""
    scale = frame.shape[1] / 640
    text = "No hand" if fingers is None else f"Fingers: {fingers}"
    put_text_right(frame, text, int(50 * scale), 1.5 * scale, GREEN, max(1, round(3 * scale)))
    if fps:
        put_text_right(frame, f"{fps:.1f} fps", int(80 * scale), 0.7 * scale, WHITE, max(1, round(2 * scale)))


# %% [markdown]
# ## Shared: finger counter

# %%
class OpenCVCounter(Resource):
    """Counts fingers with classic OpenCV, so it also runs on the PYNQ-Z2.

    1. Skin mask: pixels in the `roi` box (fractions of the frame: left, top, right, bottom) that
       have a larger share of red than anything in the empty box. That cut-off is measured
       during the first `calibration_frames` frames, so keep your hand AND your face out of the box
       until the "Keep the box empty" message disappears.
    2. The largest blob is the hand. The palm centre is the point deepest inside it, and the palm
       radius is its distance to the edge.
    3. Cut a circle of `ring` palm radii out around the palm centre and count the pieces left
       outside it, ignoring the wrist below the palm. Raised fingers stick out of the circle,
       folded fingers and a fist don't.

    The defaults were tuned on laptop captures (see `save_sample`).
    """

    def __init__(self, roi=(0.02, 0.02, 0.45, 0.98), calibration_frames=30, margin=5, floor=135,
                 min_area=0.01, ring=1.7, min_tip_area=0.15, max_tip_drop=0.8, show_mask=True):
        self.roi = roi
        self.calibration_frames = calibration_frames  # frames used to measure the empty box
        self.margin = margin  # how much redder than the empty box the hand has to be
        self.floor = floor  # lowest allowed cut-off, so a grey scene doesn't let everything through
        self.min_area = min_area  # smallest hand, as a fraction of the box
        self.ring = ring  # radius of the cut-out circle, in palm radii
        self.min_tip_area = min_tip_area  # smallest finger piece, in palm radii squared
        self.max_tip_drop = max_tip_drop  # pieces lower than this below the palm centre are the wrist (palm radii)
        self.show_mask = show_mask
        self._kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        self.reset()

    def reset(self):
        """Forget the calibration and measure the empty box again from the next frames."""
        self.cutoff = None
        self._scene_levels = []
        self._last = None  # (box, mask, fingers) of the latest frame, for save_sample

    @property
    def calibrating(self):
        return self.cutoff is None

    def skin_mask(self, red):
        """White where the box is redder than the calibrated cut-off."""
        mask = cv2.threshold(red, self.cutoff, 255, cv2.THRESH_BINARY)[1]
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._kernel)
        return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self._kernel, iterations=2)

    def process(self, frame, draw=True):
        """Return the finger count (0-5), or None if there is no hand. Draws the analysis on `frame`."""
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = (int(self.roi[0] * w), int(self.roi[1] * h),
                          int(self.roi[2] * w), int(self.roi[3] * h))
        box = frame[y0:y1, x0:x1].copy()  # before anything is drawn on the frame
        red = self._redness(box)
        fingers, hand, tips = None, None, []
        if self.calibrating:
            self._calibrate(red)
            mask = np.zeros_like(red)
        else:
            mask = self.skin_mask(red)
            hand = self._find_hand(mask)
            if hand is not None:
                tips = self._fingertips(*hand)
                fingers = min(len(tips), 5)
        self._last = (box, mask, fingers)

        if draw:
            scale = w / 640
            if self.show_mask:
                self._draw_mask(frame, mask)
            cv2.rectangle(frame, (x0, y0), (x1, y1), YELLOW, 2)
            status = "Keep the box empty" if self.calibrating else f"Cut-off {self.cutoff}"
            cv2.putText(frame, status, (x0 + int(8 * scale), y0 + int(30 * scale)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7 * scale, YELLOW, max(1, round(2 * scale)))
            if hand is not None:
                contour, _, center, radius = hand
                offset = np.array([x0, y0])
                cv2.drawContours(frame, [contour], -1, GREEN, 2, offset=(x0, y0))
                cv2.circle(frame, tuple(int(v) for v in center + offset), int(self.ring * radius), WHITE, 2)
                for p in tips:
                    cv2.circle(frame, tuple(int(v) for v in p + offset), 7, RED, -1)
        return fingers

    def save_sample(self, label, folder="data/captures"):
        """Save the latest box and hand mask as PNGs, named after the true finger count (`label`),
        the predicted one and the cut-off. Returns the file name prefix, or None while calibrating."""
        if self.calibrating or self._last is None:
            return None
        box, mask, fingers = self._last
        os.makedirs(folder, exist_ok=True)
        stem = os.path.join(folder, f"true{label}_pred{'none' if fingers is None else fingers}_"
                                    f"cut{self.cutoff}_{int(time.time() * 1000)}")
        cv2.imwrite(stem + "_box.png", box)
        cv2.imwrite(stem + "_mask.png", mask)
        return stem

    @staticmethod
    def _redness(box):
        """Share of red in red + green (0-255). Unlike Cr it ignores brightness, so a bright door
        doesn't look redder than a shaded hand."""
        _, g, r = cv2.split(cv2.GaussianBlur(box, (7, 7), 0).astype(np.float32))
        return (255 * r / (r + g + 8)).astype(np.uint8)  # +8 keeps dark noisy pixels low

    def _calibrate(self, red):
        """Measure how red the empty box gets; the hand has to be redder than that."""
        self._scene_levels.append(np.percentile(red, 99.9))
        if len(self._scene_levels) >= self.calibration_frames:
            level = int(np.median(self._scene_levels))
            self.cutoff = max(self.floor, level + self.margin)

    def _find_hand(self, mask):
        """Return (contour, filled hand mask, palm centre, palm radius) of the largest blob, or None."""
        contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]  # OpenCV 3 and 4+
        if not contours:
            return None
        contour = max(contours, key=cv2.contourArea)
        if cv2.contourArea(contour) < self.min_area * mask.size:
            return None
        # Palm centre = the point deepest inside the hand, palm radius = its distance to the edge
        filled = np.zeros_like(mask)
        cv2.drawContours(filled, [contour], -1, 255, -1)
        _, radius, _, center = cv2.minMaxLoc(cv2.distanceTransform(filled, cv2.DIST_L2, 5))
        return contour, filled, np.array(center), radius

    def _fingertips(self, contour, filled, center, radius):
        """Centres of the hand's pieces outside a circle of `ring` palm radii, without the wrist."""
        outside = filled.copy()
        cv2.circle(outside, tuple(int(v) for v in center), int(self.ring * radius), 0, -1)
        n, _, stats, centroids = cv2.connectedComponentsWithStats(outside)
        return [centroids[i] for i in range(1, n)
                if stats[i, cv2.CC_STAT_AREA] > self.min_tip_area * radius ** 2  # not a speck
                and centroids[i][1] < center[1] + self.max_tip_drop * radius]  # not the wrist

    @staticmethod
    def _draw_mask(frame, mask):
        """Paste a small copy of the hand mask in the bottom-right corner, for tuning."""
        h, w = frame.shape[:2]
        mw = w // 4
        mh = min(h, int(mask.shape[0] * mw / mask.shape[1]))
        frame[h - mh:h, w - mw:w] = cv2.cvtColor(cv2.resize(mask, (mw, mh)), cv2.COLOR_GRAY2BGR)


# %% [markdown]
# ## Shared: displays and the main loop

# %%
QUIT_KEYS = (ord("q"), 27)  # q or Esc


class WindowDisplay(Resource):
    """Laptop: show frames in an OpenCV window and report the keys pressed in it."""

    def __init__(self, title="Finger counter (q: quit, 0-5: save sample)"):
        self.title = title

    def show(self, frame):
        """Show the frame and return the key pressed, or -1."""
        cv2.imshow(self.title, frame)
        key = cv2.waitKey(1)
        return key & 0xFF if key != -1 else -1

    def close(self):
        cv2.destroyAllWindows()
        cv2.waitKey(1)  # lets macOS actually close the window


class NotebookDisplay(Resource):
    """PYNQ (or any remote Jupyter): stream frames into the cell output as JPEGs.

    The board has no desktop for cv2.imshow, so frames go to the browser instead, throttled to
    `max_fps` to keep the notebook responsive. There is no keyboard: interrupt the kernel to stop.
    """

    def __init__(self, max_fps=10, quality=70):
        from IPython.display import Image, display
        self._image, self._display = Image, display
        self.interval = 1 / max_fps
        self.params = [cv2.IMWRITE_JPEG_QUALITY, quality]
        self._handle = None
        self._last = 0.0

    def show(self, frame):
        now = time.monotonic()
        if now - self._last >= self.interval:
            self._last = now
            ok, jpeg = cv2.imencode(".jpg", frame, self.params)
            if ok:
                img = self._image(data=jpeg.tobytes(), format="jpeg")
                if self._handle is None:
                    self._handle = self._display(img, display_id=True)
                else:
                    self._handle.update(img)
        return -1


def finger_stream(counter, camera=0, width=640, height=480, mirror=True):
    """Yield (frame, fingers) for every camera frame. fingers is 0-5, or None if there is no hand.

    The frame already has the counter's drawings on it. The camera is released when the consumer
    stops iterating, so the controller state machine can reuse this as its input.
    """
    cap = open_camera(camera, width, height)
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError("The camera stopped delivering frames.")
            if mirror:
                frame = cv2.flip(frame, 1)  # so moving your hand right moves it right on screen
            yield frame, counter.process(frame)
    finally:
        cap.release()


def run(counter, view, camera=0, width=640, height=480, mirror=True, max_seconds=None, folder="data/captures"):
    """Live preview: count fingers on every frame and show it on `view` until q/Esc is pressed,
    `max_seconds` pass or the kernel is interrupted. Pressing 0-5 saves a sample labelled with
    that finger count (see `OpenCVCounter.save_sample`)."""
    start = last = time.monotonic()
    fps = 0.0
    try:
        with closing(finger_stream(counter, camera, width, height, mirror)) as stream:
            for frame, fingers in stream:
                now = time.monotonic()
                current = 1 / max(now - last, 1e-6)
                fps = 0.9 * fps + 0.1 * current if fps else current
                last = now
                draw_hud(frame, fingers, fps)
                key = view.show(frame)
                if key in QUIT_KEYS or (max_seconds and now - start > max_seconds):
                    break
                if ord("0") <= key <= ord("5"):
                    saved = counter.save_sample(key - ord("0"), folder)
                    print(f"Saved {saved}" if saved else "Not saved: still measuring the empty box")
    except KeyboardInterrupt:
        pass  # the notebook's stop button


# %% [markdown]
# ## Run on the laptop
#
# Video in an OpenCV window; press `q` in the window to stop.
#
# 1. Keep your hand **and your face** out of the yellow box until the "Keep the box empty" message
#    disappears. The counter measures how red the empty box is, and your hand has to be redder.
# 2. Hold your hand in the box, palm towards the camera, fingers up and slightly spread.
#
# The preview in the bottom-right corner shows what the counter sees as your hand: it should be a
# solid white hand shape on black. If parts of the background turn white as well, the lighting
# changed: re-run the cell to measure the empty box again.
#
# To collect tuning data, press `0`-`5` in the window while showing that many fingers. Each press
# saves the box and the hand mask to `data/captures/<LIGHT>/`, named with the true and the predicted count.

# %%
CAMERA = 0  # try 1 if the MacBook camera opens instead of the USB camera
LIGHT = "dim"  # "normal" or "dim"

with OpenCVCounter() as counter, WindowDisplay() as view:
    run(counter, view, camera=CAMERA, folder=f"data/captures/{LIGHT}")

# %% [markdown]
# ## Run on the PYNQ-Z2
#
# Same counter and same steps as on the laptop, with the frames streamed into this notebook because
# the board has no desktop for an OpenCV window. Stop with the interrupt button (■).

# %%
with OpenCVCounter() as counter, NotebookDisplay(max_fps=10) as view:
    run(counter, view, camera=0)
