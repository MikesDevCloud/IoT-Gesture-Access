# Project Journal

**Authors:**
- Mikail Vidal
- Carlos Heras Pardo

This journal is used to track the progress of the project, including any problems encountered and decisions made. It is a living document that will be updated throughout the project.

## 09. November 2026 (Mikail Vidal)
**What was done:**
- Set up the development environment
- Created the basic structure for the IoT project
- Implemented the first version of the lock class
- Tested mqtt connection and basic message handling

**Result:**
- The development environment is ready for further development
- The lock class can be instantiated and basic methods can be called

**Problems / decisions:**
- We were looking into using `BaseModel` from Pydantic for the Lock class for simplicity, validation of the code and serialization for the many locks that we want to simulate, and we decided to use it. This will hopefully help us a lot in the future development of the project.

**Next Todos:**

<!--
## DD. MMMM YYYY (Name)
**What was done:**
**Result:**
**Problems / decisions:**
**Next Todos:**
-->

## 10. December 2026 (Carlos Heras Pardo)
**What was done:**
- Completed the `Lock` class in `gesture_access.py`
- Added admin mode (`admin_code`, `admin_mode`, `enter_admin_mode`, `exit_admin_mode`, `set_code`, and `set_admin_code`)
- Restricted `toggle_lockdown` and code changes to admin mode, with a `force` flag for physical switches (SW0/SW1) and remote overrides
- Implemented automatic relocking after 5 seconds using `threading.Timer`
- Added `status`, `get_state`, and `handle_command` methods to match the MQTT topics and commands defined in `README.md`
- Fixed `try_code` so access is properly blocked during lockdown and lockout states

**Result:**
- The `Lock` class now supports the full lock lifecycle (locked, unlocked, lockdown, 60-second lockout, 5-second auto-relock, and admin controls)
- Lock state and events are ready to be published and controlled over MQTT without adding external dependencies

**Problems / decisions:**
- Set a default `admin_code` (`"0000"`) so existing `Lock(code="...")` instantiations continue to work without breaking
- Used Python's standard `threading.Timer` and `re` modules to keep the implementation simple and compatible with both the laptop and the PYNQ-Z2 Python environments
