# Gesture Access Control with PYNQ-Z2

**Members:**
- Mikail Vidal
- Carlos Heras Pardo

## The idea

Controlling a set of door locks with hand gestures instead of numbers entered on a keypad. The user shows a lock number and then a 4-digit code with their fingers to the camera, and the PYNQ-Z2 recognizes each gesture, checks the code and unlocks the chosen lock if the code is correct. The board gives feedback on the OLED screen and the buzzer, and every lock can be monitored and controlled remotely over MQTT.

The locks are **simulated**. Instead of wiring physical hardware, several virtual locks (for example `lab`, `classroom`, `cafeteria` and `main_hall`) run as independent MQTT clients, each with its own state, access code and event log. The board acts as the gesture-driven controller, and all communication with the locks goes through an MQTT broker.

## Hardware used

Only two peripherals are required on top of the board and the camera:

- **OLED screen:** shows instructions, the selected lock, entered digits (masked) and the result of each attempt.
- **Buzzer:** audio feedback for accepted digits, unlock, wrong codes and the lockout alarm.

The camera is the input device, and the onboard switches and buttons are used for modes. No other sensors or actuators are needed.

## How it works

1. **Idle:** the OLED shows a "show your hand" prompt. The system wakes up when the camera detects a hand in the frame.
2. **Select lock:** the user shows the number (1 to 4) of the lock they want. The OLED confirms the lock name.
3. **Input:** the camera reads finger counts (0 to 5). A digit is accepted once it is held stable for about one second, with a short beep and a masked digit on the OLED.
4. **Check:** the controller publishes an unlock request for the selected lock over MQTT. A correct code unlocks the simulated lock for 5 seconds and then relocks it. 3x wrong code on a lock triggers a 60-second lockout for that lock, with the buzzer alarm and a phone notification.
5. **Overrides:** remote unlock, lock and lockdown of any lock over MQTT, and an admin mode for changing a lock's code.

## Simulated locks and MQTT

Each simulated lock is a small Python client with the states `locked`, `unlocked` and `lockdown`. They run in the same notebook (or as separate processes) and are indistinguishable from real devices as far as the broker is concerned, so real locks could replace them later without changing the controller.

| Topic                                  | Direction                    | Content                                                         |
| -------------------------------------- | ---------------------------- | --------------------------------------------------------------- |
| `gestureaccess/locks/<lock_id>/cmd`    | controller / phone → lock    | `code 1234`, `unlock`, `lock`, `lockdown on`, `lockdown off`, `set_code 1234` |
| `gestureaccess/locks/all/cmd`          | controller / phone → all locks | same commands, received by every lock                         |
| `gestureaccess/locks/<lock_id>/state`  | lock → everyone (retained)   | current state, failed attempts and end of the lockout             |
| `gestureaccess/locks/<lock_id>/event`  | lock → everyone              | access granted, access denied, lockout started, remote override |
| `gestureaccess/controller/status`      | controller → everyone        | selected lock, recognition result, gesture confidence           |
| `gestureaccess/alerts`                 | controller / locks → phone   | brute-force and lockout notifications                           |

The phone (an MQTT dashboard app) subscribes to all lock states and can send commands to any individual lock or to all of them.

Commands are plain text, for example `set_code 1234`. Each lock sets a retained `offline` state as its last will, so the dashboard shows when a lock drops.

## How the project meets the requirements

| Requirement                                              | How it is covered                                                                                                                                                                                                                                                 |
| -------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| a) Two digital sensors/actuators                         | __**Digital:**__ OLED (instructions and status messages), buzzer (feedback and alarm). The camera is the main input device. The locks are simulated actuators managed through MQTT.                                                                              |
| b) Switches                                              | SW0 enables admin mode for setting a new code, SW1 activates lockdown on all locks.                                                                                                                                                                              |
| c) Libraries, OpenCV mandatory                           | `OpenCV` and `numpy` for hand segmentation and finger counting, `paho-mqtt` for the controller and the simulated locks, `matplotlib` for results. |
| d) Central notebook                                      | One Jupyter notebook with setup, MQTT, data logging, simulated locks, gesture recognition, OLED and buzzer, controller, main loop and analysis. |
| e) Data analysis and modelling                           | Every MQTT message is logged to CSV. The notebook analyses the access attempts: success rate per lock with 95% intervals, entry time against detection confidence, MQTT response time, and attempts and lockouts over time. The finger counter is evaluated on labelled photos, and a logistic regression models when it fails as the light changes. |
| f) Remote interaction via MQTT                           | Multiple simulated locks are managed entirely through MQTT. Locks publish state and events and subscribe to commands (unlock, lock, lockdown, set code), and the controller publishes recognition status and alerts.                                              |
| Documentation                                            | Report with objectives, methodology, analysis, critical discussion and references.                                                                                                                                                                                |
| Demonstrable                                             | Live demo plus a backup video.                                                                                                                                                                                                                                    |

## Demo plan

1. Select the lab, enter the correct code and watch it unlock in the MQTT dashboard, then relock.
2. Select a different lock (for example the classroom) and unlock it with its own code, showing that the locks are independent.
3. Enter a wrong code three times on one lock, which triggers the buzzer alarm, a lockout on that lock only and a phone notification.
4. Unlock a lock remotely from the phone.
5. Flip SW1 to put every lock into lockdown and show all states change over MQTT.
6. Show the OLED prompts throughout and the access log analysis from the notebook.

## Getting started

### 1. Development environment

The project uses [uv](https://docs.astral.sh/uv/) for dependencies. The notebook is paired with a plain-text script through jupytext (`jupytext.toml`), so only `Notebook_Gesture_Access_Control_Vidal_Heras.py` is committed to git and `*.ipynb` is ignored.

```
uv sync
uv run jupyter lab
```

Always open and save the notebook through this Jupyter instance. Jupytext then keeps `Notebook_Gesture_Access_Control_Vidal_Heras.ipynb` and `Notebook_Gesture_Access_Control_Vidal_Heras.py` in sync on every save. If Jupyter complains that one file is more recent than the other, sync them with `uv run jupytext --sync Notebook_Gesture_Access_Control_Vidal_Heras.ipynb`. Commit the `.py` file, never the `.ipynb`.

> `pyproject.toml` pins a recent Python for the laptop environment. The PYNQ-Z2 image ships its own, older Python, so check that the code you write runs on both before relying on newer language features.

### 2. MQTT broker

Install Mosquitto on your laptop and start it with the project's config:

```
brew install mosquitto
mosquitto -c mosquitto.conf -v
```

Mosquitto 2.x only accepts local connections by default. `mosquitto.conf` opens port 1883 to the lab network so the board and the phone can connect. In the notebook's setup cell, set `BROKER_HOST` to the laptop's IP.

Check it works with two terminals:

```
mosquitto_sub -t "gestureaccess/#" -v
mosquitto_pub -t "gestureaccess/test" -m "hello"
```

Then install an MQTT dashboard app on your phone, point it at the broker's IP address and subscribe to `gestureaccess/#`.

### 3. Analysing a board run

The notebook saves every run in `data/mqtt_log.csv`. The analysis uses `data/board_log.csv`, the log of our test on the board. To analyse another run, change `ANALYSIS_FILE` in the notebook.

### 4. Evaluating the finger counter

`scripts/pin_lock.py` saves labelled hand photos to `data/captures/` (press 0 to 5 in the video window). `scripts/evaluate_counter.py` runs the counter of the central notebook on them and writes `data/recognition.csv`, which the last section of the notebook analyses.

```
uv run python scripts/evaluate_counter.py
```

## Project structure

```
Notebook_Gesture_Access_Control_Vidal_Heras.py
                     central notebook (paired with the .ipynb of the same name)
mosquitto.conf       broker settings
data/                MQTT logs and recognition results (CSV)
scripts/             pin_lock (collects labelled hand photos), evaluation of the finger counter
docs/                report (.md and .pdf), figures, presentation, course guide
```
