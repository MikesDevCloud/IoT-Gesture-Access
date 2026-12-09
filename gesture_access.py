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
# # IoT Project: Gesture Access Control with PYNQ-Z2

# %%
import uuid

# Test paho-mqtt
import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

def on_connect(client, userdata, flags, rc, properties=None):
    print("Connected with result code "+str(rc))
    client.subscribe("gestureaccess/access")

def on_message(client, userdata, msg):
    print(msg.topic, " ", str(msg.payload.decode("utf-8")))

client = mqtt.Client(CallbackAPIVersion.VERSION2)
client.on_connect = on_connect
client.on_message = on_message

client.connect("localhost", 1883, 60)
client.loop_start()

# %%
import re
import threading
import time
from typing import Annotated, List, Optional
from pydantic import BaseModel, Field, PrivateAttr

CODE_PATTERN = r"^[0-5]{4}$"


class Lock(BaseModel):
    """ Lock class to manage the state of the lock/lockdown status as well as counting failed attempts.

    @param id: unique identifier for each lock (e.g. 'front_door', 'server_room')
    @param code: access code, 4 digits from 0 to 5 because every digit is shown with fingers
    @param admin_code: admin code (4 digits from 0 to 5) required to enter admin mode
    @param locked: boolean indicating if the lock is currently locked or unlocked
    @param lockdown: boolean indicating if the lock is in lockdown mode, blocking any access attempts
    @param admin_mode: boolean indicating if admin mode is active (allows lockdown control and code changes)
    @param failed_attempts: integer counting the number of failed access attempts
    @param lockout_until: Unix time until which the lock is locked out after too many failed attempts, or None
    @param last_change: Unix time of the last state change
    @param events: event log of the lock (access granted/denied, lockout, admin actions, remote override)
    """
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    code: Annotated[str, Field(pattern=CODE_PATTERN)]
    admin_code: Annotated[str, Field(pattern=CODE_PATTERN)] = "0000"
    locked: bool = True
    lockdown: bool = False
    admin_mode: bool = False
    failed_attempts: int = 0
    lockout_until: Optional[float] = None
    last_change: float = Field(default_factory=time.time)
    events: List[dict] = Field(default_factory=list)

    _relock_timer: Optional[threading.Timer] = PrivateAttr(default=None)

    @property
    def status(self) -> str:
        """ Return the current state name expected by MQTT: 'lockdown', 'locked', or 'unlocked'. """
        if self.lockdown:
            return "lockdown"
        return "locked" if self.locked else "unlocked"

    def get_state(self) -> dict:
        """ Return a summary dict ready to publish to gestureaccess/locks/<lock_id>/state. """
        return {
            "id": self.id,
            "state": self.status,
            "admin_mode": self.admin_mode,
            "last_change": self.last_change,
            "failed_attempts": self.failed_attempts,
        }

    def _cancel_relock(self):
        if self._relock_timer is not None:
            self._relock_timer.cancel()
            self._relock_timer = None

    def lock(self, remote: bool = False):
        """ Lock the door immediately and cancel any pending auto-relock timer. """
        self._cancel_relock()
        self.locked = True
        self.last_change = time.time()
        if remote:
            self.events.append({"event": "remote_override", "action": "lock", "time": self.last_change})
        print(f"Lock '{self.id}' is now locked.")

    def unlock(self, duration: float = 5.0, remote: bool = False) -> bool:
        """ Unlock the door and automatically relock after `duration` seconds (default 5s). """
        current_time = time.time()
        if self.lockdown and not remote:
            self.events.append({"event": "access_denied", "reason": "lockdown", "time": current_time})
            print("Access denied: Lock is in lockdown mode.")
            return False

        self._cancel_relock()
        self.locked = False
        self.last_change = current_time
        if remote:
            self.events.append({"event": "remote_override", "action": "unlock", "time": current_time})
        print(f"Lock '{self.id}' is now unlocked.")

        if duration and duration > 0:
            self._relock_timer = threading.Timer(duration, self.lock)
            self._relock_timer.daemon = True
            self._relock_timer.start()
        return True

    def toggle_lock(self):
        """ Toggle the lock, either opening or closing it based on its current state. """
        if self.locked:
            self.unlock(duration=0)
        else:
            self.lock()

    def enter_admin_mode(self, input_code: str) -> bool:
        """ Enable admin mode if the provided code matches `admin_code`. """
        current_time = time.time()
        if input_code == self.admin_code:
            self.admin_mode = True
            self.last_change = current_time
            self.events.append({"event": "admin_mode_on", "time": current_time})
            print(f"Admin mode enabled for lock '{self.id}'.")
            return True
        self.events.append({"event": "admin_denied", "reason": "wrong_code", "time": current_time})
        print("Admin access denied: Wrong admin code.")
        return False

    def exit_admin_mode(self):
        """ Disable admin mode. """
        self.admin_mode = False
        self.last_change = time.time()
        self.events.append({"event": "admin_mode_off", "time": self.last_change})
        print(f"Admin mode disabled for lock '{self.id}'.")

    def toggle_lockdown(self, force: bool = False) -> bool:
        """ Toggle lockdown mode. Requires admin mode unless `force=True` (e.g. SW1 or remote admin). """
        current_time = time.time()
        if not self.admin_mode and not force:
            self.events.append({"event": "lockdown_denied", "reason": "not_admin", "time": current_time})
            print("Action denied: Admin mode is required to toggle lockdown.")
            return False

        self.lockdown = not self.lockdown
        if self.lockdown:
            self._cancel_relock()
            self.locked = True
        self.last_change = current_time
        self.events.append({
            "event": "lockdown_on" if self.lockdown else "lockdown_off",
            "forced": force,
            "time": current_time,
        })
        print(f"Lock '{self.id}' lockdown is now {'ON' if self.lockdown else 'OFF'}.")
        return True

    def set_code(self, new_code: str, force: bool = False) -> bool:
        """ Change the access code. Requires admin mode (or `force=True` for SW0/MQTT override). """
        current_time = time.time()
        if not self.admin_mode and not force:
            self.events.append({"event": "code_change_denied", "reason": "not_admin", "time": current_time})
            print("Action denied: Admin mode is required to change the code.")
            return False
        if not re.fullmatch(CODE_PATTERN, new_code):
            print("Invalid code: Must be 4 digits from 0 to 5.")
            return False

        self.code = new_code
        self.failed_attempts = 0
        self.lockout_until = None
        self.last_change = current_time
        self.events.append({"event": "code_changed", "time": current_time})
        print(f"Access code updated for lock '{self.id}'.")
        return True

    def set_admin_code(self, new_code: str, force: bool = False) -> bool:
        """ Change the admin code. Requires admin mode unless `force=True`. """
        current_time = time.time()
        if not self.admin_mode and not force:
            self.events.append({"event": "admin_code_change_denied", "reason": "not_admin", "time": current_time})
            print("Action denied: Admin mode is required to change the admin code.")
            return False
        if not re.fullmatch(CODE_PATTERN, new_code):
            print("Invalid admin code: Must be 4 digits from 0 to 5.")
            return False

        self.admin_code = new_code
        self.last_change = current_time
        self.events.append({"event": "admin_code_changed", "time": current_time})
        print(f"Admin code updated for lock '{self.id}'.")
        return True

    def try_code(self, input_code: str) -> bool:
        """ Attempt to unlock the lock with the provided code. Controls state, failed attempts, and lockout timing. """
        current_time = time.time()
        if self.lockdown:
            self.events.append({"event": "access_denied", "reason": "lockdown", "time": current_time})
            print("Access denied: Lock is in lockdown mode.")
            return False
        if self.lockout_until and self.lockout_until >= current_time:
            self.events.append({"event": "access_denied", "reason": "lockout", "time": current_time})
            print(f"Access denied: Lock is in lockout mode until {time.ctime(self.lockout_until)}.")
            return False

        if input_code == self.code:
            self.failed_attempts = 0
            self.lockout_until = None
            self.unlock(duration=5.0)
            self.events.append({"event": "access_granted", "time": current_time})
            return True
        else:
            self.failed_attempts += 1
            self.events.append({"event": "access_denied", "reason": "wrong_code", "time": current_time})
            print(f"Access denied: Wrong code. Failed attempts: {self.failed_attempts}.")
            if self.failed_attempts >= 3:
                self.lockout_until = current_time + 60  # Lockout for 60 seconds
                self.events.append({"event": "lockout_started", "until": self.lockout_until, "time": current_time})
                print(f"Lock is now in lockout mode until {time.ctime(self.lockout_until)}.")
            return False

    def handle_command(self, cmd: str, value: Optional[str] = None) -> bool:
        """ Handle commands received over MQTT (`unlock`, `lock`, `lockdown`, `set_code`). """
        if cmd == "unlock":
            return self.unlock(duration=5.0, remote=True)
        elif cmd == "lock":
            self.lock(remote=True)
            return True
        elif cmd == "lockdown":
            return self.toggle_lockdown(force=True)
        elif cmd == "set_code" and value is not None:
            return self.set_code(value, force=True)
        print(f"Unknown command: {cmd}")
        return False
