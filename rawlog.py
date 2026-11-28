"""Stores every client message, as the raw bytes that arrived, in its own file:

client_messages/message_1.bin
client_messages/message_2.bin
...

The folder is created in the current folder (wherever you start the server from). Numbering continues after the
highest existing file, so restarting the server never overwrites earlier messages.
"""
import os
import re
import threading

LOG_DIR = "client_messages"
_LOCK = threading.Lock()


def _last_number():
    try:
        nums = [int(m.group(1)) for f in os.listdir(LOG_DIR) if (m := re.fullmatch(r"message_(\d+)\.bin", f))]
    except FileNotFoundError:
        return 0
    return max(nums, default=0)


_count = _last_number()
print(f"Saving every client message to {os.path.abspath(LOG_DIR)}/message_N.bin (next: {_count + 1})")


def log_raw(source: str, data: bytes):
    global _count
    with _LOCK:
        _count += 1
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, f"message_{_count}.bin"), "wb") as f:
            f.write(data)
