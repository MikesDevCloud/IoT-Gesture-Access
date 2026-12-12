# ---
# jupyter:
#   jupytext:
#     text_representation:
#       extension: .py
#       format_name: percent
#       format_version: '1.3'
#       jupytext_version: 1.19.6
#   kernelspec:
#     display_name: Python 3 (ipykernel)
#     language: python
#     name: python3
# ---

# %% [markdown]
# # Gesture Access Control with PYNQ-Z2
#
# Door locks controlled with hand gestures. The user shows the number of a lock and then a 4-digit
# code with their fingers. The PYNQ-Z2 counts the fingers with OpenCV, sends the code to the lock
# over MQTT and shows the result on the OLED and the buzzer. The locks are simulated MQTT clients
# and can also be controlled from a phone.
#
# **Before running:** start Mosquitto on the laptop (`mosquitto -c mosquitto.conf -v`) and set
# `BROKER_HOST` below to the laptop's IP address.
#
# | Device            | Port on the Grove Base Shield / board |
# | ----------------- | ------------------------------------- |
# | Grove OLED 128x64 | I2C                                   |
# | Grove buzzer      | D5                                    |
# | USB camera        | USB host                              |
# | SW0               | admin mode (change a lock's code)     |
# | SW1               | lockdown of all locks                 |
# | BTN3              | stop the main loop                    |

# %% [markdown]
# ## Setup

# %%
import csv
import json
import os
import queue
import re
import threading
import time
from collections import deque
from typing import List, Optional

import cv2
import numpy as np
import paho.mqtt.client as mqtt
from IPython.display import Image, display
from paho.mqtt.enums import CallbackAPIVersion
from pydantic import BaseModel, Field, PrivateAttr
from pynq.overlays.base import BaseOverlay
from pynq_peripherals import ArduinoSEEEDGroveAdapter

base = BaseOverlay("base.bit")
adapter = ArduinoSEEEDGroveAdapter(base.ARDUINO, D5="grove_buzzer", I2C="grove_oled")

BROKER_HOST = "192.168.1.179"  # laptop running Mosquitto
BROKER_PORT = 1883

LOCK_CODES = {
    "front_door": "1234",
    "server_room": "5310",
    "lab": "2024",
    "storage": "0505",
}

# %% [markdown]
# ## MQTT topics
#
# | Topic                                  | Direction                  | Content                                          |
# | -------------------------------------- | -------------------------- | ------------------------------------------------ |
# | `gestureaccess/locks/<lock_id>/cmd`    | controller / phone → lock  | `code 1234`, `unlock`, `lock`, `lockdown [on\|off]`, `set_code 1234` |
# | `gestureaccess/locks/all/cmd`          | controller / phone → locks | same commands, for every lock                    |
# | `gestureaccess/locks/<lock_id>/state`  | lock → all (retained)      | state, failed attempts, lockout end              |
# | `gestureaccess/locks/<lock_id>/event`  | lock → all                 | access granted/denied, lockout, remote override  |
# | `gestureaccess/controller/status`      | controller → all           | state, selected lock, result, duration, confidence |
# | `gestureaccess/alerts`                 | lock → phone               | lockout started                                  |
#
# Commands can be plain text (`set_code 1234`) or JSON (`{"cmd": "set_code", "value": "1234"}`).

# %%
TOPIC_ROOT = "gestureaccess"
ALERTS_TOPIC = f"{TOPIC_ROOT}/alerts"
CONTROLLER_STATUS_TOPIC = f"{TOPIC_ROOT}/controller/status"
ALL_LOCKS = "all"


def lock_topic(lock_id, kind):
    return f"{TOPIC_ROOT}/locks/{lock_id}/{kind}"


def parse_command(payload):
    """ Split a cmd payload into (cmd, value). Accepts JSON or plain text like "set_code 1234". """
    payload = payload.strip()
    try:
        data = json.loads(payload)
        if isinstance(data, dict):
            return data.get("cmd"), data.get("value")
    except ValueError:
        pass
    parts = payload.split(maxsplit=1)
    if not parts:
        return None, None
    return parts[0], parts[1] if len(parts) > 1 else None


def send_command(client, lock_id, cmd, value=None):
    payload = {"cmd": cmd} if value is None else {"cmd": cmd, "value": value}
    client.publish(lock_topic(lock_id, "cmd"), json.dumps(payload), qos=1)


# %% [markdown]
# ## Data logging
# Every message under `gestureaccess/` is appended raw to `logs/mqtt_log.csv` with the time it was
# received. Retained messages are marked, since they are replays of an older state. Runs are added
# to the same file and processed later in the analysis.

# %%
LOG_FILE = "logs/mqtt_log.csv"


class MqttLogger:
    def __init__(self, path=LOG_FILE):
        self.path = path
        self.client = None
        self._file = None
        self._writer = None

    def start(self, host=BROKER_HOST, port=BROKER_PORT):
        """ Open the CSV (header only for a new file) and subscribe to every topic. """
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        new_file = not os.path.exists(self.path)
        self._file = open(self.path, "a", newline="")
        self._writer = csv.writer(self._file)
        if new_file:
            self._writer.writerow(["received", "topic", "retained", "payload"])
        client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="logger")
        client.on_connect = lambda c, *_: c.subscribe(f"{TOPIC_ROOT}/#", qos=1)
        client.on_message = self._on_message
        client.connect(host, port, 60)
        client.loop_start()
        self.client = client

    def _on_message(self, client, userdata, msg):
        self._writer.writerow([time.time(), msg.topic, int(msg.retain), msg.payload.decode("utf-8", "replace")])
        self._file.flush()  # file stays complete if the kernel dies

    def stop(self):
        if self.client is not None:
            self.client.loop_stop()
            self.client.disconnect()
            self.client = None
        if self._file is not None:
            self._file.close()
            self._file = None


logger = MqttLogger()
logger.start()

# %% [markdown]
# ## Simulated locks
# Each lock is its own MQTT client, so to the broker it looks like a real device and could be
# replaced by one without changing the controller. A lock checks codes itself, relocks after 5 s
# and starts a 60 s lockout after 3 wrong codes. If it disconnects, its last will marks it `offline`.

# %%
CODE_PATTERN = r"^[0-5]{4}$"  # 4 digits, each shown with 0 to 5 fingers
UNLOCK_TIME = 5.0
MAX_ATTEMPTS = 3
LOCKOUT_TIME = 60.0


class Lock(BaseModel):
    id: str
    code: str = Field(pattern=CODE_PATTERN)
    locked: bool = True
    lockdown: bool = False
    failed_attempts: int = 0
    lockout_until: Optional[float] = None
    last_change: float = Field(default_factory=time.time)
    events: List[dict] = Field(default_factory=list)

    _relock_timer: Optional[threading.Timer] = PrivateAttr(default=None)
    _client: Optional[mqtt.Client] = PrivateAttr(default=None)

    # MQTT

    def connect(self, host=BROKER_HOST, port=BROKER_PORT):
        client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=f"lock-{self.id}")
        offline = json.dumps({"id": self.id, "state": "offline"})
        client.will_set(lock_topic(self.id, "state"), offline, qos=1, retain=True)
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.connect(host, port, 60)
        client.loop_start()
        self._client = client

    def disconnect(self):
        if self._client is None:
            return
        offline = json.dumps({"id": self.id, "state": "offline"})
        self._client.publish(lock_topic(self.id, "state"), offline, qos=1, retain=True).wait_for_publish(2)
        self._client.loop_stop()
        self._client.disconnect()
        self._client = None

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        client.subscribe([(lock_topic(self.id, "cmd"), 1), (lock_topic(ALL_LOCKS, "cmd"), 1)])
        self._publish_state()

    def _on_message(self, client, userdata, msg):
        cmd, value = parse_command(msg.payload.decode("utf-8"))
        if cmd:
            self.handle_command(cmd, value)

    def _publish(self, topic, payload, retain=False):
        if self._client is not None:
            self._client.publish(topic, json.dumps(payload), qos=1, retain=retain)

    def _publish_state(self):
        self._publish(lock_topic(self.id, "state"), self.get_state(), retain=True)

    def _log(self, event, **data):
        """ Store an event, publish it and the new state. Lockouts also go to the alerts topic. """
        entry = {"lock": self.id, "event": event, "time": time.time(), **data}
        self.events.append(entry)
        self._publish(lock_topic(self.id, "event"), entry)
        if event == "lockout_started":
            self._publish(ALERTS_TOPIC, entry)
        self._publish_state()

    # State

    @property
    def status(self):
        if self.lockdown:
            return "lockdown"
        return "locked" if self.locked else "unlocked"

    def get_state(self):
        return {
            "id": self.id,
            "state": self.status,
            "last_change": self.last_change,
            "failed_attempts": self.failed_attempts,
            "lockout_until": self.lockout_until,
        }

    def _cancel_relock(self):
        if self._relock_timer is not None:
            self._relock_timer.cancel()
            self._relock_timer = None

    def lock(self, remote=False):
        self._cancel_relock()
        self.locked = True
        self.last_change = time.time()
        if remote:
            self._log("remote_override", action="lock")
        else:
            self._publish_state()

    def unlock(self, remote=False):
        """ Open the lock and relock it after UNLOCK_TIME. Only a remote unlock passes a lockdown. """
        if self.lockdown and not remote:
            self._log("access_denied", reason="lockdown")
            return False
        self._cancel_relock()
        self.locked = False
        self.last_change = time.time()
        if remote:
            self._log("remote_override", action="unlock")
        else:
            self._publish_state()
        self._relock_timer = threading.Timer(UNLOCK_TIME, self.lock)
        self._relock_timer.daemon = True
        self._relock_timer.start()
        return True

    def set_lockdown(self, on):
        self.lockdown = on
        if on:
            self._cancel_relock()
            self.locked = True
        self.last_change = time.time()
        self._log("lockdown_on" if on else "lockdown_off")

    def set_code(self, new_code):
        if not re.fullmatch(CODE_PATTERN, new_code):
            return False
        self.code = new_code
        self.failed_attempts = 0
        self.lockout_until = None
        self._log("code_changed")
        return True

    def try_code(self, code):
        """ Check a code entered with gestures. Handles lockdown, lockout and the failed attempt count. """
        now = time.time()
        if self.lockdown:
            self._log("access_denied", reason="lockdown")
            return False
        if self.lockout_until and self.lockout_until >= now:
            self._log("access_denied", reason="lockout")
            return False
        # lockout over: start counting again
        if self.lockout_until:
            self.failed_attempts = 0
            self.lockout_until = None

        if code == self.code:
            self.failed_attempts = 0
            self.unlock()
            self._log("access_granted")
            return True

        self.failed_attempts += 1
        self._log("access_denied", reason="wrong_code", failed_attempts=self.failed_attempts)
        if self.failed_attempts >= MAX_ATTEMPTS:
            self.lockout_until = now + LOCKOUT_TIME
            self._log("lockout_started", until=self.lockout_until)
        return False

    def handle_command(self, cmd, value=None):
        """ Run a command received on the cmd topic. `lockdown` without a value toggles. """
        if cmd == "code" and value is not None:
            return self.try_code(value)
        if cmd == "unlock":
            return self.unlock(remote=True)
        if cmd == "lock":
            self.lock(remote=True)
            return True
        if cmd == "lockdown":
            on = {"on": True, "off": False}.get((value or "").lower(), not self.lockdown)
            self.set_lockdown(on)
            return True
        if cmd == "set_code" and value is not None:
            return self.set_code(value)
        return False


# %%
locks = {lock_id: Lock(id=lock_id, code=code) for lock_id, code in LOCK_CODES.items()}
for lock in locks.values():
    lock.connect()

# %% [markdown]
# ## Gesture recognition
# Classic OpenCV, since MediaPipe can't be installed on the board's 32-bit ARM CPU. The defaults
# were tuned in `pin_lock.py`.
#
# 1. **Skin mask:** pixels in the yellow box that are redder (Cr channel of YCrCb) than anything in
#    the empty box. The cut-off is measured from the first 30 frames, so keep the box empty at start.
# 2. **Hand:** the largest blob. The palm centre is the point deepest inside it, the palm radius is
#    its distance to the edge.
# 3. **Fingers:** cut a circle of 1.7 palm radii around the palm centre and count the pieces left
#    outside it, ignoring the wrist. Raised fingers stick out of the circle, folded ones don't.

# %%
GREEN = (0, 255, 0)
RED = (0, 0, 255)
WHITE = (255, 255, 255)
YELLOW = (0, 255, 255)


class OpenCVCounter:
    def __init__(self, roi=(0.02, 0.02, 0.45, 0.98), calibration_frames=30, cr_margin=2, cr_floor=140,
                 min_area=0.01, ring=1.7, min_tip_area=0.15, max_tip_drop=0.8):
        self.roi = roi  # box as fractions of the frame: left, top, right, bottom
        self.calibration_frames = calibration_frames
        self.cr_margin = cr_margin  # how much redder than the empty box the hand must be
        self.cr_floor = cr_floor  # lowest cut-off, so a grey scene doesn't pass as skin
        self.min_area = min_area  # smallest hand, fraction of the box
        self.ring = ring  # cut-out circle radius, in palm radii
        self.min_tip_area = min_tip_area  # smallest finger piece, in palm radii squared
        self.max_tip_drop = max_tip_drop  # pieces lower than this below the palm are the wrist
        self._kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        self.cr_cutoff = None
        self._scene_levels = []

    @property
    def calibrating(self):
        return self.cr_cutoff is None

    def process(self, frame):
        """ Return the finger count (0 to 5), or None without a hand. Draws the analysis on `frame`. """
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = (int(self.roi[0] * w), int(self.roi[1] * h),
                          int(self.roi[2] * w), int(self.roi[3] * h))
        box = frame[y0:y1, x0:x1].copy()
        cr = cv2.cvtColor(cv2.GaussianBlur(box, (7, 7), 0), cv2.COLOR_BGR2YCrCb)[:, :, 1]
        fingers, hand, tips = None, None, []
        if self.calibrating:
            self._calibrate(cr)
            mask = np.zeros_like(cr)
        else:
            mask = self._skin_mask(cr)
            hand = self._find_hand(mask)
            if hand is not None:
                tips = self._fingertips(*hand)
                fingers = min(len(tips), 5)

        self._draw_mask(frame, mask)
        cv2.rectangle(frame, (x0, y0), (x1, y1), YELLOW, 2)
        status = "Keep the box empty" if self.calibrating else f"Cr cut-off {self.cr_cutoff}"
        cv2.putText(frame, status, (x0 + 8, y0 + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, YELLOW, 2)
        if hand is not None:
            contour, _, center, radius = hand
            offset = np.array([x0, y0])
            cv2.drawContours(frame, [contour], -1, GREEN, 2, offset=(x0, y0))
            cv2.circle(frame, tuple(int(v) for v in center + offset), int(self.ring * radius), WHITE, 2)
            for p in tips:
                cv2.circle(frame, tuple(int(v) for v in p + offset), 7, RED, -1)
        return fingers

    def _calibrate(self, cr):
        self._scene_levels.append(np.percentile(cr, 99.9))
        if len(self._scene_levels) >= self.calibration_frames:
            level = int(np.median(self._scene_levels))
            self.cr_cutoff = max(self.cr_floor, level + self.cr_margin)

    def _skin_mask(self, cr):
        mask = cv2.threshold(cr, self.cr_cutoff, 255, cv2.THRESH_BINARY)[1]
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self._kernel)
        return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, self._kernel, iterations=2)

    def _find_hand(self, mask):
        """ Return (contour, filled mask, palm centre, palm radius) of the largest blob, or None. """
        contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]  # OpenCV 3 and 4
        if not contours:
            return None
        contour = max(contours, key=cv2.contourArea)
        if cv2.contourArea(contour) < self.min_area * mask.size:
            return None
        filled = np.zeros_like(mask)
        cv2.drawContours(filled, [contour], -1, 255, -1)
        _, radius, _, center = cv2.minMaxLoc(cv2.distanceTransform(filled, cv2.DIST_L2, 5))
        return contour, filled, np.array(center), radius

    def _fingertips(self, contour, filled, center, radius):
        outside = filled.copy()
        cv2.circle(outside, tuple(int(v) for v in center), int(self.ring * radius), 0, -1)
        n, _, stats, centroids = cv2.connectedComponentsWithStats(outside)
        return [centroids[i] for i in range(1, n)
                if stats[i, cv2.CC_STAT_AREA] > self.min_tip_area * radius ** 2  # not a speck
                and centroids[i][1] < center[1] + self.max_tip_drop * radius]  # not the wrist

    @staticmethod
    def _draw_mask(frame, mask):
        """ Small copy of the skin mask in the bottom right corner: what the counter sees as the hand. """
        h, w = frame.shape[:2]
        mw = w // 4
        mh = min(h, int(mask.shape[0] * mw / mask.shape[1]))
        frame[h - mh:h, w - mw:w] = cv2.cvtColor(cv2.resize(mask, (mw, mh)), cv2.COLOR_GRAY2BGR)


# %% [markdown]
# ## Camera and video output
# The board has no desktop, so frames are streamed into the cell output as JPEGs, limited to
# 10 fps to keep Jupyter responsive.

# %%
def open_camera(index=0, width=640, height=480):
    cap = cv2.VideoCapture(index)
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open camera {index}. Check `ls /dev/video*`.")
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # always process the newest frame
    return cap


class NotebookDisplay:
    def __init__(self, max_fps=10, quality=70):
        self.interval = 1 / max_fps
        self.params = [cv2.IMWRITE_JPEG_QUALITY, quality]
        self._handle = None
        self._last = 0.0

    def show(self, frame):
        now = time.monotonic()
        if now - self._last < self.interval:
            return
        self._last = now
        ok, jpeg = cv2.imencode(".jpg", frame, self.params)
        if not ok:
            return
        img = Image(data=jpeg.tobytes(), format="jpeg")
        if self._handle is None:
            self._handle = display(img, display_id=True)
        else:
            self._handle.update(img)


def draw_fingers(frame, fingers):
    text = "No hand" if fingers is None else f"Fingers: {fingers}"
    (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 1.5, 3)
    cv2.putText(frame, text, (frame.shape[1] - tw - 10, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.5, GREEN, 3)


# %% [markdown]
# ## OLED and buzzer

# %%
class OLED:
    """ Grove OLED 128x64: 8 rows of 16 characters. """
    ROWS = 8
    WIDTH = 16

    def __init__(self, device):
        self.device = device
        self.lines = None

    def show(self, *lines):
        lines = [str(line)[:self.WIDTH] for line in lines[:self.ROWS]]
        # I2C writes are slow, only redraw on change
        if lines == self.lines:
            return
        self.lines = lines
        self.device.clear()
        for row, line in enumerate(lines):
            self.device.set_position(row, 0)
            self.device.put_string(line)


class Buzzer:
    """ Grove buzzer. Each sound is a list of (frequency Hz, duration ms) tones. """
    SOUNDS = {
        "beep": [(1000, 80)],
        "success": [(1000, 100), (1500, 200)],
        "error": [(300, 400)],
        "alarm": [(2000, 150), (1000, 150)] * 3,
    }

    def __init__(self, device):
        self.device = device

    def _play(self, sound):
        for freq, ms in self.SOUNDS[sound]:
            self.device.play_tone(freq, ms)

    def beep(self):
        self._play("beep")

    def success(self):
        self._play("success")

    def error(self):
        self._play("error")

    def alarm(self):
        self._play("alarm")


# %% [markdown]
# ## Controller
# Turns finger counts into lock commands. A digit counts once the same finger count fills 80% of
# the frames over about one second. To repeat a digit (e.g. `1111`), drop the hand or change the
# count in between.
#
# | State    | OLED shows              | Next                                                     |
# | -------- | ----------------------- | -------------------------------------------------------- |
# | idle     | "Show your hand"        | hand seen for 0.5 s → select                             |
# | select   | list of locks           | 1 to 4 fingers picks a lock → code (SW0 on: admin)       |
# | code     | masked digits `* * _ _` | 4 digits → `code XXXX` sent to the lock → check          |
# | check    | "Checking..."           | lock's `access_granted` / `access_denied` event → result |
# | result   | granted / denied        | after 3 s → idle                                         |
# | admin    | new code, then confirm  | both match → `set_code` sent → result                    |
# | lockdown | "LOCKDOWN"              | SW1 off → idle                                           |
#
# Without a hand for 10 s the controller goes back to idle. Every state change is published to
# `gestureaccess/controller/status`.

# %%
class Debouncer:
    """ Accepts a finger count once it fills `min_ratio` of the frames over the last `hold` seconds.
    The accepted count is then blocked until the hand shows something else for `release` seconds. """

    def __init__(self, hold=1.0, min_ratio=0.8, release=0.3):
        self.hold = hold
        self.min_ratio = min_ratio
        self.release = release
        self.reset()

    def reset(self):
        self._history = deque()
        self._blocked = None
        self._release_since = None

    def update(self, fingers, now):
        """ Feed one frame. Returns (digit, confidence) when a digit is accepted, else None. """
        # wait for the hand to change before the same digit can count again
        if self._blocked is not None:
            if fingers == self._blocked:
                self._release_since = None
                return None
            if self._release_since is None:
                self._release_since = now
            if now - self._release_since < self.release:
                return None
            self._blocked = None
            self._history.clear()

        self._history.append((now, fingers))
        while now - self._history[0][0] > self.hold:
            self._history.popleft()
        if now - self._history[0][0] < 0.9 * self.hold:
            return None

        values = [f for _, f in self._history]
        best = max(set(values), key=values.count)
        confidence = values.count(best) / len(values)
        if best is None or confidence < self.min_ratio:
            return None
        self._blocked = best
        self._release_since = None
        self._history.clear()
        return best, round(confidence, 2)


class Controller:
    """ Gesture driven state machine. Call `update(fingers, now, switches)` once per camera frame. """

    def __init__(self, lock_ids, oled, buzzer, wake_time=0.5, idle_timeout=10.0,
                 check_timeout=3.0, result_time=3.0):
        self.lock_ids = list(lock_ids)
        self.oled = oled
        self.buzzer = buzzer
        self.debouncer = Debouncer()
        self.wake_time = wake_time
        self.idle_timeout = idle_timeout
        self.check_timeout = check_timeout
        self.result_time = result_time

        self.client = None
        self.inbox = queue.Queue()  # lock events from the MQTT thread
        self.switches = (False, False)
        self.state = "idle"
        self.lock_id = None
        self.digits = []
        self.new_code = None
        self.result = None
        self.confidences = []
        self._state_since = 0.0
        self._hand_since = None
        self._last_hand = 0.0
        self._started = None  # wall time the attempt started, for its duration
        self._show()

    # MQTT

    def connect(self, host=BROKER_HOST, port=BROKER_PORT):
        client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="controller")
        client.will_set(CONTROLLER_STATUS_TOPIC, json.dumps({"state": "offline"}), qos=1, retain=True)
        client.on_connect = lambda c, *_: c.subscribe(lock_topic("+", "event"), qos=1)
        client.on_message = self._on_message
        client.connect(host, port, 60)
        client.loop_start()
        self.client = client

    def disconnect(self):
        if self.client is None:
            return
        offline = json.dumps({"state": "offline"})
        self.client.publish(CONTROLLER_STATUS_TOPIC, offline, qos=1, retain=True).wait_for_publish(2)
        self.client.loop_stop()
        self.client.disconnect()
        self.client = None

    def _on_message(self, client, userdata, msg):
        try:
            self.inbox.put(json.loads(msg.payload))
        except ValueError:
            pass

    def _send(self, lock_id, cmd, value=None):
        if self.client is not None:
            send_command(self.client, lock_id, cmd, value)

    def _publish_status(self, **extra):
        status = {
            "state": self.state,
            "lock": self.lock_id,
            "digits_entered": len(self.digits),
            "admin": self.switches[0],
            "time": time.time(),
            **extra,
        }
        if self.client is not None:
            self.client.publish(CONTROLLER_STATUS_TOPIC, json.dumps(status), qos=1, retain=True)

    # State machine

    def _go(self, state, now, **extra):
        self.state = state
        self._state_since = now
        self.debouncer.reset()
        self._show()
        self._publish_status(**extra)

    def _reset(self, now):
        self.lock_id = None
        self.digits = []
        self.new_code = None
        self.result = None
        self.confidences = []
        self._started = None
        self._hand_since = None
        self._go("lockdown" if self.switches[1] else "idle", now)

    def _show(self):
        masked = " ".join(["*"] * len(self.digits) + ["_"] * (4 - len(self.digits)))
        name = self.lock_id or ""
        if self.state == "idle":
            self.oled.show("Gesture Access", "", "Show your hand")
        elif self.state == "select":
            title = "ADMIN: lock?" if self.switches[0] else "Select lock:"
            self.oled.show(title, *[f"{i + 1} {lid}" for i, lid in enumerate(self.lock_ids)])
        elif self.state == "code":
            self.oled.show(name, "Enter code:", masked)
        elif self.state == "admin":
            step = "Confirm code:" if self.new_code else "New code:"
            self.oled.show(name, "ADMIN", step, masked)
        elif self.state == "check":
            self.oled.show(name, "Checking...")
        elif self.state == "result":
            self.oled.show(name, *self.result)
        elif self.state == "lockdown":
            self.oled.show("!! LOCKDOWN !!", "", "All locks", "closed")

    def _finish(self, now, ok, lines, **extra):
        """ Show a result, play its sound and publish it with the attempt's duration and confidence. """
        self.result = lines
        if ok:
            self.buzzer.success()
        else:
            self.buzzer.error()
        duration = round(time.time() - self._started, 2) if self._started else None
        conf = round(sum(self.confidences) / len(self.confidences), 2) if self.confidences else None
        self._go("result", now, ok=ok, duration=duration, mean_confidence=conf, **extra)

    def _handle_switches(self, switches, now):
        sw0, sw1 = switches
        old0, old1 = self.switches
        self.switches = switches
        if sw1 != old1:
            self._send(ALL_LOCKS, "lockdown", "on" if sw1 else "off")
            if sw1:
                self.buzzer.alarm()
            else:
                self.buzzer.beep()
            self._reset(now)
        elif sw0 != old0 and self.state not in ("check", "result", "lockdown"):
            self._reset(now)

    def _handle_event(self, event, now):
        name, lock = event.get("event"), event.get("lock")
        if name == "lockout_started":
            self.buzzer.alarm()
            if lock == self.lock_id and self.state == "result":
                self.result = ["LOCKED OUT", "for 60 s"]
                self._show()
        if self.state != "check" or lock != self.lock_id:
            return
        if name == "access_granted":
            self._finish(now, True, ["ACCESS GRANTED", "Door open 5 s"])
        elif name == "access_denied":
            reason = event.get("reason", "")
            text = {"wrong_code": "Wrong code", "lockout": "Locked out", "lockdown": "Lockdown"}.get(reason, reason)
            self._finish(now, False, ["ACCESS DENIED", text], reason=reason)

    def _handle_digit(self, digit, confidence, now):
        if self.state == "select":
            if 1 <= digit <= len(self.lock_ids):
                self.lock_id = self.lock_ids[digit - 1]
                self.buzzer.beep()
                self._go("admin" if self.switches[0] else "code", now, last_digit=digit, confidence=confidence)
            else:
                self.buzzer.error()
            return

        self.digits.append(str(digit))
        self.confidences.append(confidence)
        self.buzzer.beep()
        if len(self.digits) < 4:
            self._show()
            self._publish_status(last_digit=digit, confidence=confidence)
            return

        code = "".join(self.digits)
        self.digits = []
        if self.state == "code":
            self._send(self.lock_id, "code", code)
            self._go("check", now)
        elif self.new_code is None:
            self.new_code = code
            self._show()
        elif code == self.new_code:
            self._send(self.lock_id, "set_code", code)
            self._finish(now, True, ["CODE CHANGED"], admin_action="set_code")
        else:
            self._finish(now, False, ["Codes differ", "not changed"], admin_action="set_code")

    def update(self, fingers, now, switches=(False, False)):
        """ Advance the state machine by one frame. `fingers` is 0 to 5, or None without a hand. """
        if switches != self.switches:
            self._handle_switches(switches, now)
        while not self.inbox.empty():
            self._handle_event(self.inbox.get(), now)
        if fingers is not None:
            self._last_hand = now

        if self.state == "lockdown":
            return
        if self.state == "idle":
            # wake once a hand stays in view
            if fingers is None:
                self._hand_since = None
            elif self._hand_since is None:
                self._hand_since = now
            elif now - self._hand_since >= self.wake_time:
                self._started = time.time()
                self._go("select", now)
            return
        if self.state == "check":
            if now - self._state_since > self.check_timeout:
                self._finish(now, False, ["No response", "from lock"], reason="timeout")
            return
        if self.state == "result":
            if now - self._state_since > self.result_time:
                self._reset(now)
            return

        # select, code, admin
        if now - self._last_hand > self.idle_timeout:
            self._reset(now)
            return
        accepted = self.debouncer.update(fingers, now)
        if accepted is not None:
            self._handle_digit(*accepted, now)


# %% [markdown]
# ## Run
# Keep the yellow box empty until "Keep the box empty" disappears, then show a hand to start.
# Press BTN3 to stop.

# %%
def read_switches():
    return bool(base.switches[0].read()), bool(base.switches[1].read())


controller = Controller(LOCK_CODES, OLED(adapter.I2C), Buzzer(adapter.D5))
controller.connect()
counter = OpenCVCounter()
view = NotebookDisplay()
cap = open_camera()

try:
    while not base.buttons[3].read():
        ok, frame = cap.read()
        if not ok:
            raise RuntimeError("The camera stopped delivering frames.")
        frame = cv2.flip(frame, 1)  # mirror, so the hand moves like in a mirror
        fingers = counter.process(frame)
        controller.update(fingers, time.monotonic(), read_switches())
        draw_fingers(frame, fingers)
        view.show(frame)
finally:
    cap.release()

# %% [markdown]
# ## Shut down

# %%
controller.disconnect()
for lock in locks.values():
    lock.disconnect()
time.sleep(1)  # let the logger receive the offline states
logger.stop()
adapter.I2C.clear()
