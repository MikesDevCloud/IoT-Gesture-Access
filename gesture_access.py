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
import time
from pydantic import BaseModel, Field
from typing import Annotated, List, Optional

class Lock(BaseModel):
    """ Lock class to manage the state of the lock/lockdown status as well as counting failed attempts.

    @param id: unique identifier for each lock
    @param code: access code, 4 digits from 0 to 5 because every digit is shown with fingers
    @param locked: boolean indicating if the lock is currently locked or unlocked
    @param lockdown: boolean indicating if the lock is in lockdown mode, blocking any access attempts.
    @param failed_attempts: integer counting the number of failed access attempts
    @param lockout_until: Unix time until which the lock is locked out after too many failed attempts, or None
    @param last_change: Unix time of the last state change
    @param events: event log of the lock (access granted/denied, lockout, remote override)
    """
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    code: Annotated[str, Field(pattern=r"^[0-5]{4}$")]
    locked: bool = True
    lockdown: bool = False
    failed_attempts: int = 0
    lockout_until: Optional[float] = None
    last_change: float = Field(default_factory=time.time)
    events: List[dict] = Field(default_factory=list)

    def toggle_lock(self):
        """ Toggle the lock, either opening or closing it based on its current state. """
        self.locked = not self.locked

    def toggle_lockdown(self):
        """ Toggle lockdown mode, blocking any access attempts """
        self.lockdown = not self.lockdown

    def try_code(self, input_code: str) -> bool:
        """ Attempt to unlock the lock with the provided code. Controls the lock state, failed attempts, and lockout timing. """
        current_time = time.time()
        if self.lockdown:
            self.events.append({"event": "access_denied", "reason": "lockdown", "time": current_time})
            print("Access denied: Lock is in lockdown mode.")
        if self.lockout_until and self.lockout_until >= current_time:
            self.events.append({"event": "access_denied", "reason": "lockout", "time": current_time})
            print(f"Access denied: Lock is in lockout mode until {time.ctime(self.lockout_until)}.")
        if input_code == self.code:
            self.toggle_lock()
            self.failed_attempts = 0
            self.lockout_until = None
            self.events.append({"event": "access_granted", "time": current_time})
            print(f"Access granted: Lock is now {'locked' if self.locked else 'unlocked'}.")
            return True
        else:
            self.failed_attempts += 1
            self.events.append({"event": "access_denied", "reason": "wrong_code", "time": current_time})
            print(f"Access denied: Wrong code. Failed attempts: {self.failed_attempts}.")
            if self.failed_attempts >= 3:
                self.lockout_until = current_time + 60  # Lockout for 60 seconds
                print(f"Lock is now in lockout mode until {time.ctime(self.lockout_until)}.")
        return False

    def set_admin_code(self):
        """"""
        return None
