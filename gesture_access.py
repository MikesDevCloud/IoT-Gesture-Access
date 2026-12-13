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
# Mikail Vidal and Carlos Heras Pardo
#
# We open door locks with hand gestures. You show the number of a lock and then a 4-digit code with
# your fingers. The PYNQ-Z2 counts the fingers with OpenCV, sends the code to the lock over MQTT and
# shows the result on the OLED and the buzzer. The locks are simulated.
#
# **Before running:** start Mosquitto on the laptop (`mosquitto -c mosquitto.conf -v`) and set
# `BROKER_HOST` to the laptop's IP address.
#
# | Device            | Connected to                      |
# | ----------------- | --------------------------------- |
# | Grove OLED 128x64 | I2C                               |
# | Grove buzzer      | D2                                |
# | USB camera        | USB host                          |
# | SW0               | admin mode (change a lock's code) |
# | SW1               | lockdown of all locks             |
# | BTN3              | stop the main loop                |

# %% [markdown]
# ## Setup

# %%
import csv
import json
import os
import re
import threading
import time

import cv2
import numpy as np
import paho.mqtt.client as mqtt
from IPython.display import Image, display
from paho.mqtt.enums import CallbackAPIVersion
from pynq.overlays.base import BaseOverlay
from pynq_peripherals import ArduinoSEEEDGroveAdapter

base = BaseOverlay("base.bit")
adapter = ArduinoSEEEDGroveAdapter(base.ARDUINO, D2="grove_buzzer", I2C="grove_oled")

BROKER_HOST = "192.168.1.139"  # laptop running Mosquitto
BROKER_PORT = 1883

LOCK_CODES = {  # digits from 0 to 5
    "lab": "1234",
    "classroom": "5310",
    "cafeteria": "2024",
    "main_hall": "0505",
}

# %% [markdown]
# ## MQTT
#
# | Topic                               | Direction                  | Content                                              |
# | ----------------------------------- | -------------------------- | ---------------------------------------------------- |
# | `gestureaccess/locks/<lock>/cmd`    | controller or phone -> lock | `code 1234`, `unlock`, `lock`, `lockdown on`, `lockdown off`, `set_code 1234` |
# | `gestureaccess/locks/all/cmd`       | controller or phone -> locks | same commands for every lock                        |
# | `gestureaccess/locks/<lock>/state`  | lock -> all                | state, failed attempts, end of the lockout           |
# | `gestureaccess/locks/<lock>/event`  | lock -> all                | access granted or denied, lockout, remote override   |
# | `gestureaccess/controller/status`   | controller -> all          | state, chosen lock, result, duration, confidence     |
# | `gestureaccess/alerts`              | lock -> phone              | lockout started                                      |

# %%
TOPIC_ROOT = "gestureaccess"
ALERTS_TOPIC = f"{TOPIC_ROOT}/alerts"
STATUS_TOPIC = f"{TOPIC_ROOT}/controller/status"
OFFLINE = json.dumps({"state": "offline"})


def lock_topic(lock_id, kind):
    return f"{TOPIC_ROOT}/locks/{lock_id}/{kind}"


def connect(client_id, topics, on_message, offline_topic=None):
    """ Start an MQTT client that listens to the topics in the background. """
    client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=client_id)
    if offline_topic:
        client.will_set(offline_topic, OFFLINE, qos=1, retain=True)  # sent by the broker if we drop out
    client.on_connect = lambda c, *_: c.subscribe([(topic, 1) for topic in topics])
    client.on_message = on_message
    client.connect(BROKER_HOST, BROKER_PORT)
    client.loop_start()
    return client


def disconnect(client, offline_topic):
    client.publish(offline_topic, OFFLINE, qos=1, retain=True).wait_for_publish(2)
    client.disconnect()
    client.loop_stop()


# %% [markdown]
# ## Data logging
# Every message is saved to a CSV file, which we analyse at the end. Retained messages are marked
# because they only repeat an older state.

# %%
LOG_FILE = "data/mqtt_log.csv"


def save_message(client, userdata, msg):
    with open(LOG_FILE, "a", newline="") as f:
        csv.writer(f).writerow([time.time(), msg.topic, int(msg.retain), msg.payload.decode()])


if not os.path.exists(LOG_FILE):
    os.makedirs("data", exist_ok=True)
    with open(LOG_FILE, "w", newline="") as f:
        csv.writer(f).writerow(["received", "topic", "retained", "payload"])

logger = connect("logger", [f"{TOPIC_ROOT}/#"], save_message)

# %% [markdown]
# ## Simulated locks
# Each lock is its own MQTT client, like a real device would be. It checks the code itself, closes
# again after 5 s and blocks for 60 s after 3 wrong codes.

# %%
UNLOCK_TIME = 5
MAX_ATTEMPTS = 3
LOCKOUT_TIME = 60


class Lock:
    def __init__(self, lock_id, code):
        self.id = lock_id
        self.code = code
        self.locked = True
        self.lockdown = False
        self.failed_attempts = 0
        self.lockout_until = None
        self.timer = None
        self.client = connect(f"lock-{lock_id}", [lock_topic(lock_id, "cmd"), lock_topic("all", "cmd")],
                              self.on_message, offline_topic=lock_topic(lock_id, "state"))
        self.publish_state()

    def status(self):
        if self.lockdown:
            return "lockdown"
        return "locked" if self.locked else "unlocked"

    def publish_state(self):
        state = {"id": self.id, "state": self.status(), "failed_attempts": self.failed_attempts,
                 "lockout_until": self.lockout_until}
        self.client.publish(lock_topic(self.id, "state"), json.dumps(state), qos=1, retain=True)

    def publish_event(self, event, **details):
        message = json.dumps({"lock": self.id, "event": event, "time": time.time(), **details})
        self.client.publish(lock_topic(self.id, "event"), message, qos=1)
        if event == "lockout_started":
            self.client.publish(ALERTS_TOPIC, message, qos=1)
        self.publish_state()

    def close(self):
        self.locked = True
        self.publish_state()

    def open(self):
        """ Open the lock and close it again after 5 s. """
        self.locked = False
        self.publish_state()
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(UNLOCK_TIME, self.close)
        self.timer.start()

    def try_code(self, code):
        """ Check a code and count the wrong attempts. """
        if self.lockdown:
            self.publish_event("access_denied", reason="lockdown")
            return
        if self.lockout_until and time.time() < self.lockout_until:
            self.publish_event("access_denied", reason="lockout")
            return
        # lockout is over, start counting again
        if self.lockout_until:
            self.failed_attempts = 0
            self.lockout_until = None

        if code == self.code:
            self.failed_attempts = 0
            self.open()
            self.publish_event("access_granted")
        else:
            self.failed_attempts += 1
            self.publish_event("access_denied", reason="wrong_code", failed_attempts=self.failed_attempts)
            if self.failed_attempts >= MAX_ATTEMPTS:
                self.lockout_until = time.time() + LOCKOUT_TIME
                self.publish_event("lockout_started", until=self.lockout_until)

    def on_message(self, client, userdata, msg):
        """ Run a command like "unlock" or "set_code 1234". """
        command, _, value = msg.payload.decode().partition(" ")
        if command == "code":
            self.try_code(value)
        elif command == "unlock":
            self.open()
            self.publish_event("remote_override", action="unlock")
        elif command == "lock":
            self.close()
            self.publish_event("remote_override", action="lock")
        elif command == "lockdown":
            self.lockdown = value != "off"
            self.locked = True
            self.publish_event("lockdown_on" if self.lockdown else "lockdown_off")
        elif command == "set_code" and re.fullmatch("[0-5]{4}", value):
            self.code = value
            self.failed_attempts = 0
            self.lockout_until = None
            self.publish_event("code_changed")


locks = {lock_id: Lock(lock_id, code) for lock_id, code in LOCK_CODES.items()}

# %% [markdown]
# ## Gesture recognition
# We use classic OpenCV, because MediaPipe can't be installed on the board.
#
# 1. **Find the skin:** a pixel is skin if its share of red, R / (R + G), is higher than everywhere in
#    the empty box. This cut-off is measured at the start.
# 2. **Find the palm:** the biggest shape is the hand. The palm centre is the point furthest from its
#    edge, and that distance is the palm radius.
# 3. **Count the fingers:** we cut out a circle of 1.7 palm radii. Every piece left outside is a finger,
#    except the wrist below the palm.

# %%
LEFT, TOP, RIGHT, BOTTOM = 12, 9, 288, 470  # yellow box for the hand, in a 640x480 frame
GREEN, RED, WHITE, YELLOW = (0, 255, 0), (0, 0, 255), (255, 255, 255), (0, 255, 255)
KERNEL = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
RING = 1.7  # radius of the cut-out circle, in palm radii


def redness(box):
    """ Share of red in red + green, from 0 to 255. """
    _, g, r = cv2.split(cv2.GaussianBlur(box, (7, 7), 0).astype(np.float32))
    return (255 * r / (r + g + 8)).astype(np.uint8)  # +8 keeps dark noisy pixels low


def skin_mask(red, cutoff):
    mask = cv2.threshold(red, cutoff, 255, cv2.THRESH_BINARY)[1]
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, KERNEL)
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, KERNEL, iterations=2)


def find_palm(mask):
    """ Return the outline and shape of the hand, the palm centre and the palm radius, or None. """
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[-2]
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    if cv2.contourArea(contour) < 0.01 * mask.size:
        return None
    hand = np.zeros_like(mask)
    cv2.drawContours(hand, [contour], -1, 255, -1)
    _, radius, _, center = cv2.minMaxLoc(cv2.distanceTransform(hand, cv2.DIST_L2, 5))
    return contour, hand, center, radius


def find_fingers(hand, center, radius):
    """ Return the centre of every finger outside the circle. """
    outside = hand.copy()
    cv2.circle(outside, center, int(RING * radius), 0, -1)
    n, _, stats, centroids = cv2.connectedComponentsWithStats(outside)
    fingers = []
    for i in range(1, n):
        big_enough = stats[i, cv2.CC_STAT_AREA] > 0.15 * radius ** 2
        above_wrist = centroids[i][1] < center[1] + 0.8 * radius
        if big_enough and above_wrist:
            fingers.append(centroids[i])
    return fingers[:5]


def count_fingers(frame, cutoff):
    """ Return 0 to 5 fingers, or None without a hand. Also draws the result on the frame. """
    mask = skin_mask(redness(frame[TOP:BOTTOM, LEFT:RIGHT]), cutoff)
    palm = find_palm(mask)
    count = None
    if palm is not None:
        contour, hand, (x, y), radius = palm
        fingers = find_fingers(hand, (x, y), radius)
        count = len(fingers)
        cv2.drawContours(frame, [contour], -1, GREEN, 2, offset=(LEFT, TOP))
        cv2.circle(frame, (LEFT + x, TOP + y), int(RING * radius), WHITE, 2)
        for fx, fy in fingers:
            cv2.circle(frame, (LEFT + int(fx), TOP + int(fy)), 7, RED, -1)

    # small copy of the mask in the corner
    small = cv2.resize(mask, (160, 267))
    frame[213:480, 480:640] = cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    text = "No hand" if count is None else f"Fingers: {count}"
    cv2.putText(frame, text, (360, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.5, GREEN, 3)
    return count


# %% [markdown]
# ## Camera
# The board has no screen, so we show the video in the notebook.

# %%
def open_camera():
    cap = cv2.VideoCapture(0)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # always use the newest frame
    return cap


def read_frame(cap):
    ok, frame = cap.read()
    if not ok:
        raise RuntimeError("No picture from the camera.")
    return cv2.flip(frame, 1)  # mirror image


def show_frame(view, frame, text):
    cv2.rectangle(frame, (LEFT, TOP), (RIGHT, BOTTOM), YELLOW, 2)
    cv2.putText(frame, text, (LEFT + 8, TOP + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, YELLOW, 2)
    jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])[1]
    view.update(Image(data=jpeg.tobytes(), format="jpeg"))


def calibrate(cap, view):
    """ Measure the redness of the empty box over 30 frames. Skin has to be redder than that. """
    levels = []
    for i in range(60):
        frame = read_frame(cap)
        if i >= 30:  # the colours of the camera change during the first frames
            levels.append(np.percentile(redness(frame[TOP:BOTTOM, LEFT:RIGHT]), 99))  # ignores small red spots
        show_frame(view, frame, "Keep the box empty")
    return max(135, int(np.median(levels)) + 5)


# %% [markdown]
# ## OLED and buzzer

# %%
SOUNDS = {  # (frequency in Hz, duration in ms)
    "beep": [(1000, 80)],
    "success": [(1000, 100), (1500, 200)],
    "error": [(300, 400)],
    "alarm": [(2000, 150), (1000, 150)] * 3,
}

adapter.I2C.clear_display()
oled_rows = [" " * 16] * 8  # what the OLED shows now


def show_text(*lines):
    """ Write up to 8 lines of 16 characters. The OLED is slow, so we only send changed rows. """
    for row in range(8):
        text = lines[row] if row < len(lines) else ""
        text = text[:16].ljust(16)
        if text != oled_rows[row]:
            adapter.I2C.set_position(row, 0)
            adapter.I2C.put_string(text)
            oled_rows[row] = text


def play(sound):
    for frequency, duration in SOUNDS[sound]:
        adapter.D2.play_tone(frequency, duration)


# %% [markdown]
# ## Controller
# The controller turns the finger counts into commands for the locks.
#
# | State    | OLED shows             | What happens next                                |
# | -------- | ---------------------- | ------------------------------------------------ |
# | idle     | "Show your hand"       | hand seen for 0.5 s -> select                    |
# | select   | list of locks          | 1 to 4 fingers -> code (or admin if SW0 is on)   |
# | code     | entered digits as `*`  | 4 digits -> send the code to the lock -> check   |
# | check    | "Checking..."          | the lock answers -> result                       |
# | result   | granted or denied      | after 3 s -> idle                                |
# | admin    | new code, then confirm | both codes match -> change the code -> result    |
# | lockdown | "LOCKDOWN"             | SW1 off -> idle                                  |
#
# A digit counts when at least 80% of the frames in about one second agree. To enter the same digit
# twice, lower the hand in between. After 10 s without a hand the controller goes back to idle.

# %%
DENIED_TEXT = {"wrong_code": "Wrong code", "lockout": "Locked out", "lockdown": "Lockdown"}


class Controller:
    def __init__(self):
        self.lock_ids = list(LOCK_CODES)
        self.switches = (False, False)
        self.events = []  # answers from the locks
        self.last_hand = 0
        self.client = connect("controller", [lock_topic("+", "event")], self.on_message,
                              offline_topic=STATUS_TOPIC)
        self.reset(0)

    def on_message(self, client, userdata, msg):
        self.events.append(json.loads(msg.payload))

    def send(self, lock_id, command):
        self.client.publish(lock_topic(lock_id, "cmd"), command, qos=1)

    def reset(self, now):
        self.lock_id = None
        self.digits = ""
        self.new_code = None
        self.result = []
        self.confidences = []
        self.hand_since = None
        self.started = now
        self.go("lockdown" if self.switches[1] else "idle", now)

    def go(self, state, now, **details):
        """ Change the state, update the OLED and publish the new status. """
        self.state = state
        self.state_since = now
        self.frames = []  # (time, fingers) of the last second
        self.blocked = None  # last digit, blocked until the hand changes
        self.show()
        self.publish_status(**details)

    def publish_status(self, **details):
        status = {"state": self.state, "lock": self.lock_id, "digits_entered": len(self.digits),
                  "admin": self.switches[0], "time": time.time(), **details}
        self.client.publish(STATUS_TOPIC, json.dumps(status), qos=1, retain=True)

    def show(self):
        stars = " ".join("*" * len(self.digits) + "_" * (4 - len(self.digits)))
        if self.state == "idle":
            show_text("Gesture Access", "", "Show your hand")
        elif self.state == "select":
            title = "ADMIN: lock?" if self.switches[0] else "Select lock:"
            show_text(title, *[f"{i + 1} {lock_id}" for i, lock_id in enumerate(self.lock_ids)])
        elif self.state == "code":
            show_text(self.lock_id, "Enter code:", stars)
        elif self.state == "admin":
            show_text(self.lock_id, "ADMIN", "Confirm code:" if self.new_code else "New code:", stars)
        elif self.state == "check":
            show_text(self.lock_id, "Checking...")
        elif self.state == "result":
            show_text(self.lock_id, *self.result)
        elif self.state == "lockdown":
            show_text("!! LOCKDOWN !!", "", "All locks", "closed")

    def finish(self, now, ok, result, **details):
        """ Show the result and publish it with the duration and the mean confidence. """
        self.result = result
        play("success" if ok else "error")
        confidence = round(np.mean(self.confidences), 2) if self.confidences else None
        self.go("result", now, ok=ok, duration=round(now - self.started, 2), mean_confidence=confidence, **details)

    def read_digit(self, fingers, now):
        """ Return (digit, confidence) once a finger count was held for about 1 s, otherwise None. """
        # the last digit only counts again after the hand changed for 0.3 s
        if self.blocked is not None:
            if fingers == self.blocked:
                self.blocked_at = now
            if now - self.blocked_at < 0.3:
                return None
            self.blocked = None

        self.frames = [f for f in self.frames if now - f[0] <= 1] + [(now, fingers)]
        counts = [f[1] for f in self.frames]
        digit = max(set(counts), key=counts.count)
        first = counts.index(digit)  # ignore the frames before this digit appeared
        confidence = counts[first:].count(digit) / len(counts[first:])
        if digit is None or now - self.frames[first][0] < 0.9 or confidence < 0.8:
            return None
        self.blocked = digit
        self.blocked_at = now
        self.frames = []
        return digit, round(confidence, 2)

    def handle_switches(self, switches, now):
        admin_changed = switches[0] != self.switches[0]
        lockdown_changed = switches[1] != self.switches[1]
        self.switches = switches
        if lockdown_changed:
            self.send("all", "lockdown on" if switches[1] else "lockdown off")
            play("alarm" if switches[1] else "beep")
            self.reset(now)
        elif admin_changed and self.state in ("idle", "select", "code", "admin"):
            self.reset(now)

    def handle_event(self, event, now):
        """ React to the answer of a lock. """
        my_lock = event["lock"] == self.lock_id
        if event["event"] == "lockout_started":
            play("alarm")
            if my_lock and self.state == "result":
                self.result = ["LOCKED OUT", "for 60 s"]
                self.show()
        elif my_lock and self.state == "check":
            if event["event"] == "access_granted":
                self.finish(now, True, ["ACCESS GRANTED", "Door open 5 s"])
            elif event["event"] == "access_denied":
                reason = event["reason"]
                self.finish(now, False, ["ACCESS DENIED", DENIED_TEXT[reason]], reason=reason)

    def handle_digit(self, digit, confidence, now):
        if self.state == "select":
            if 1 <= digit <= len(self.lock_ids):
                self.lock_id = self.lock_ids[digit - 1]
                play("beep")
                self.go("admin" if self.switches[0] else "code", now)
            else:
                play("error")
            return

        self.digits += str(digit)
        self.confidences.append(confidence)
        play("beep")
        self.show()
        self.publish_status(last_digit=digit, confidence=confidence)
        if len(self.digits) < 4:
            return

        code, self.digits = self.digits, ""
        if self.state == "code":
            self.send(self.lock_id, f"code {code}")
            self.go("check", now)
        elif self.new_code is None:
            self.new_code = code
            self.show()
        elif code == self.new_code:
            self.send(self.lock_id, f"set_code {code}")
            self.finish(now, True, ["CODE CHANGED"], admin_action="set_code")
        else:
            self.finish(now, False, ["Codes differ", "not changed"], admin_action="set_code")

    def update(self, fingers, now, switches):
        """ Runs once per camera frame. """
        if switches != self.switches:
            self.handle_switches(switches, now)
        while self.events:
            self.handle_event(self.events.pop(0), now)
        if fingers is not None:
            self.last_hand = now

        if self.state == "idle":
            if fingers is None:
                self.hand_since = None
            elif self.hand_since is None:
                self.hand_since = now
            elif now - self.hand_since >= 0.5:
                self.started = now
                self.go("select", now)
        elif self.state == "check":
            if now - self.state_since > 3:
                self.finish(now, False, ["No response", "from lock"], reason="timeout")
        elif self.state == "result":
            if now - self.state_since > 3:
                self.reset(now)
        elif self.state in ("select", "code", "admin"):
            if now - self.last_hand > 10:
                self.reset(now)
                return
            accepted = self.read_digit(fingers, now)
            if accepted:
                self.handle_digit(*accepted, now)


# %% [markdown]
# ## Run
# Keep the yellow box empty until "Keep the box empty" disappears, then show your hand.
# Press BTN3 to stop.

# %%
controller = Controller()
view = display("Starting the camera...", display_id=True)
cap = open_camera()
last_shown = 0

try:
    cutoff = calibrate(cap, view)
    while not base.buttons[3].read():
        frame = read_frame(cap)
        fingers = count_fingers(frame, cutoff)
        switches = bool(base.switches[0].read()), bool(base.switches[1].read())
        controller.update(fingers, time.monotonic(), switches)
        # max. 10 pictures per second, sending them to the browser is slow
        if time.time() - last_shown > 0.1:
            show_frame(view, frame, f"Cut-off {cutoff}")
            last_shown = time.time()
finally:
    cap.release()

# %% [markdown]
# ## Shut down

# %%
disconnect(controller.client, STATUS_TOPIC)
for lock in locks.values():
    disconnect(lock.client, lock_topic(lock.id, "state"))
time.sleep(1)  # let the logger save the last messages
logger.disconnect()
logger.loop_stop()
adapter.I2C.clear_display()

# %% [markdown]
# ## Data analysis
# From here on the board isn't needed, so these cells also run on a laptop. `board_log.csv` is the log of
# our test on the PYNQ-Z2: we entered 17 codes, some of them wrong on purpose. New runs are saved
# in `mqtt_log.csv`, so they don't change these results.

# %%
import csv
import json

import matplotlib.pyplot as plt
import numpy as np

ANALYSIS_FILE = "data/board_log.csv"

BLUE, ORANGE = "#257de0", "#f47230"
COLORS = {"Granted": BLUE, "Wrong code": ORANGE, "Blocked": "#00b894"}
OUTCOMES = {"wrong_code": "Wrong code", "lockout": "Blocked", "lockdown": "Blocked"}

attempts = []  # one entry per code
lockouts = []
digit_times = []  # s between two digits of a code
answer_times = []  # ms from the last digit until the answer of the lock
result_times = []  # s from the last digit until the result is shown
last_digit = None  # time of the last digit

with open(ANALYSIS_FILE, newline="") as f:
    rows = [row for row in csv.DictReader(f) if row["retained"] == "0"]
start = float(rows[0]["received"])

for row in rows:
    kind = row["topic"].split("/")[-1]
    if kind not in ("event", "status"):
        continue
    data = json.loads(row["payload"])
    if kind == "event":
        if data["event"] in ("access_granted", "access_denied"):
            answer_times.append(1000 * (float(row["received"]) - last_digit))
        elif data["event"] == "lockout_started":
            lockouts.append(data)
    elif data["state"] == "code" and "last_digit" in data:
        if data["digits_entered"] > 1:
            digit_times.append(data["time"] - last_digit)
        last_digit = data["time"]
    elif data["state"] == "result" and "admin_action" not in data:
        outcome = "Granted" if data["ok"] else OUTCOMES.get(data["reason"])
        if outcome:  # skips attempts without an answer
            attempts.append({**data, "outcome": outcome, "minute": (data["time"] - start) / 60})
            result_times.append(data["time"] - last_digit)

lock_ids = sorted({a["lock"] for a in attempts})
print(len(attempts), "access attempts")

# %% [markdown]
# ### Access results per lock
# The wrong codes were either planned or our own mistakes. The blocked attempt was a test if
# the lockout works.

# %%
plt.figure(figsize=(7, 3))
for lock_id in lock_ids:
    results = [a["outcome"] for a in attempts if a["lock"] == lock_id]
    granted = results.count("Granted")
    print(f"{lock_id}: {granted} of {len(results)} granted")

left = np.zeros(len(lock_ids))
for outcome, color in COLORS.items():
    n = [sum(a["lock"] == lock_id and a["outcome"] == outcome for a in attempts) for lock_id in lock_ids]
    plt.barh(lock_ids, n, left=left, height=0.5, color=color, edgecolor="white", label=outcome)
    left += n
plt.xlabel("Attempts")
plt.title("Access attempts by result")
plt.legend()
plt.show()

# %% [markdown]
# ### How long does an entry take?
# The entry time starts when the hand wakes up the controller.

# %%
durations = [a["duration"] for a in attempts]
print(f"Median entry time: {np.median(durations):.1f} s ({min(durations):.1f} to {max(durations):.1f} s)")
print(f"Median time between two digits: {np.median(digit_times):.1f} s")

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 3.5))
for ax, times, title in ((ax1, durations, "Time to enter a code"), (ax2, digit_times, "Time between two digits")):
    ax.hist(times, bins=12, color=BLUE, edgecolor="white")
    ax.axvline(np.median(times), color="gray", linestyle="--", label="Median")
    ax.set_xlabel("Time (s)")
    ax.set_title(title)
    ax.legend()
ax1.set_ylabel("Attempts")
ax2.set_ylabel("Digits")
plt.tight_layout()
plt.show()

# %% [markdown]
# ### Response time
# The answer goes from the board to the broker on the laptop and back, twice. The result is shown later,
# because the buzzer plays its sound first.

# %%
print(f"Answer of the lock: median {np.median(answer_times):.0f} ms, slowest {max(answer_times):.0f} ms")
print(f"Result shown: median {np.median(result_times):.1f} s after the last digit")

plt.figure(figsize=(7, 3))
plt.hist(answer_times, bins=12, color=BLUE, edgecolor="white")
plt.xlabel("Response time (ms)")
plt.ylabel("Answers")
plt.title("Time until the lock answers")
plt.show()

# %% [markdown]
# ### Attempts over time
# The grey areas are lockouts. Three wrong codes right before one look like someone guessing the code.

# %%
plt.figure(figsize=(10, 3))
for lockout in lockouts:
    plt.barh(lockout["lock"], 1, left=(lockout["time"] - start) / 60, height=0.7, color="lightgray")  # 1 min
for outcome, marker in (("Granted", "o"), ("Wrong code", "X"), ("Blocked", "s")):
    points = [a for a in attempts if a["outcome"] == outcome]
    plt.scatter([a["minute"] for a in points], [a["lock"] for a in points], marker=marker, s=50,
                color=COLORS[outcome], label=outcome, zorder=2)
plt.xlabel("Minutes since start")
plt.title("Attempts and lockouts")
plt.legend(loc="upper left", bbox_to_anchor=(1, 1))
plt.show()

# %% [markdown]
# ## How good is the finger counter?
# We took 49 photos of a hand with the USB camera (`pin_lock.py`) and wrote down how many fingers it
# really shows. `scripts/evaluate_counter.py` runs our finger counter on these photos.

# %%
with open("data/recognition.csv", newline="") as f:
    recognition = list(csv.DictReader(f))
for row in recognition:
    row["correct"] = row["fingers"] == row["predicted"]


def accuracy_by(experiment, column):
    """ Return all values of a column and the accuracy in % for each of them. """
    rows = [row for row in recognition if row["experiment"] == experiment]
    values = sorted({float(row[column]) for row in rows})
    return values, [100 * np.mean([row["correct"] for row in rows if float(row[column]) == v]) for v in values]


def wilson(successes, n):
    """ 95% confidence interval of a rate. """
    z, p = 1.96, successes / n
    middle = p + z ** 2 / (2 * n)
    spread = z * np.sqrt(p * (1 - p) / n + z ** 2 / (4 * n ** 2))
    return (middle - spread) / (1 + z ** 2 / n), (middle + spread) / (1 + z ** 2 / n)


photos = [row for row in recognition if row["experiment"] == "photo"]
correct = sum(row["correct"] for row in photos)
low, high = wilson(correct, len(photos))
print(f"{correct} of {len(photos)} photos correct = {correct / len(photos):.0%} ({low:.0%} to {high:.0%})")

confusion = np.zeros((6, 6), int)
for row in photos:
    confusion[int(row["fingers"]), int(row["predicted"])] += 1

plt.figure(figsize=(4, 4))
plt.imshow(confusion, cmap="Blues", vmax=11)
for i in range(6):
    for j in range(6):
        if confusion[i, j] > 0:
            plt.text(j, i, confusion[i, j], ha="center", va="center", color="white" if confusion[i, j] > 5 else "black")
plt.xlabel("Counted fingers")
plt.ylabel("Shown fingers")
plt.title("Confusion matrix, 49 photos")
plt.show()

# %% [markdown]
# ### Which colour measure is better?
# First we used the Cr channel to find the skin. Here we compare it with the share of red on the same
# photos. We tried many cut-offs and show the best result of each.

# %%
best = []
for experiment in ("cutoff_cr", "cutoff_rg"):
    cutoffs, accuracy = accuracy_by(experiment, "cutoff")
    best.append(max(accuracy))

plt.figure(figsize=(4, 3.5))
bars = plt.bar(["Cr", "Share of red"], best, width=0.5, color=[ORANGE, BLUE])
plt.bar_label(bars, fmt="%.0f%%")
plt.ylim(0, 110)
plt.ylabel("Correct photos (%)")
plt.title("Best accuracy of both colour measures")
plt.show()

# %% [markdown]
# ### What if the light changes?
# The cut-off is only measured at the start. We simulated other light on our photos and compare the old
# cut-off with the best possible new one.

# %%
changes = [("same light", "red", 1), ("half as bright", "brightness", 0.5), ("a third as bright", "brightness", 0.35),
           ("20% more red", "red", 1.2), ("35% more red", "red", 1.35)]
old, new = [], []
for name, experiment, value in changes:
    values, accuracy = accuracy_by(experiment, experiment)
    old.append(accuracy[values.index(value)])
    values, accuracy = accuracy_by(experiment + "_best", experiment)
    new.append(accuracy[values.index(value)])

position = np.arange(len(changes))
plt.figure(figsize=(8, 3.8))
plt.bar_label(plt.bar(position - 0.2, old, width=0.38, color=BLUE, label="Cut-off from the start"), fmt="%.0f")
plt.bar_label(plt.bar(position + 0.2, new, width=0.38, color=ORANGE, label="Best new cut-off"), fmt="%.0f")
plt.xticks(position, [name for name, _, _ in changes])
plt.ylim(0, 110)
plt.ylabel("Correct photos (%)")
plt.title("Accuracy after the light changes (simulated)")
plt.legend(loc="upper left", bbox_to_anchor=(1, 1))
plt.show()

# %% [markdown]
# ### Model: when is the finger count correct?
# We trained a logistic regression that predicts from the light if the count is correct. The data are
# 20 random light conditions per photo. For the cross-validation, all rows of one photo stay together,
# because they show the same hand.

# %%
rows = [row for row in recognition if row["experiment"] == "random"]
b = np.log2([float(row["brightness"]) for row in rows])  # log2: half and double are equally far from 1
r = np.log2([float(row["red"]) for row in rows])
y = np.array([row["correct"] for row in rows], float)


def predict(x, w):
    return 1 / (1 + np.exp(-x @ w))


def train(x, y):
    """ Logistic regression with Newton's method. """
    w = np.zeros(x.shape[1])
    for _ in range(20):
        p = predict(x, w)
        hessian = x.T @ (x * (p * (1 - p))[:, None]) + 0.1 * np.eye(len(w))  # 0.1 = small regularisation
        w += np.linalg.solve(hessian, x.T @ (y - p) - 0.1 * w)
    return w


# split the photos into 7 groups
names = sorted({row["photo"] for row in rows})
groups = np.random.default_rng(7).permutation(len(names)) % 7
group = np.array([groups[names.index(row["photo"])] for row in rows])


def cross_validate(x):
    p = np.zeros(len(y))
    for k in range(7):
        test = group == k
        p[test] = predict(x[test], train(x[~test], y[~test]))
    return p


def auc(p):
    """ Chance that a correct count gets a higher score than a wrong one. """
    return np.mean(p[y == 1][:, None] > p[y == 0])


def inputs(b, r):
    """ The squares allow a drop on both sides, the product combines both changes. """
    return np.column_stack([np.ones(len(b)), b, r, b ** 2, r ** 2, b * r])


x = inputs(b, r)
for name, columns in (("Simple model", x[:, :3]), ("With squares and product", x)):
    p = cross_validate(columns)
    print(f"{name}: {np.mean((p > 0.5) == y):.0%} predicted correctly, AUC {auc(p):.2f}")
print(f"Share of correct counts in the data: {y.mean():.0%}")

# %% [markdown]
# The second model is clearly better. The line shows its prediction if only one thing changes, the dots
# show the accuracy we measured.

# %%
w = train(x, y)

fig, axes = plt.subplots(1, 2, figsize=(9, 3.5), sharey=True)
for ax, experiment, label in zip(axes, ("brightness", "red"), ("Brightness", "Red light")):
    values, accuracy = accuracy_by(experiment, experiment)
    line = np.linspace(min(values), max(values), 100)
    change, same = np.log2(line), np.zeros(100)
    x_line = inputs(change, same) if experiment == "brightness" else inputs(same, change)
    ax.plot(line, 100 * predict(x_line, w), color=BLUE, label="Model")
    ax.plot(values, accuracy, "o", color=ORANGE, label="Measured")
    ax.set_xlabel(f"{label} (1 = like at the start)")
    ax.set_ylim(0, 105)
axes[0].set_ylabel("Correct counts (%)")
axes[0].legend(loc="lower right")
fig.suptitle("When is the finger count correct? (simulated light)")
plt.tight_layout()
plt.show()
