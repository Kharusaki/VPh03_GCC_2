import os
found = []
for name in os.listdir("/proc"):
    if not name.isdigit():
        continue
    try:
        with open(f"/proc/{name}/cmdline", "rb") as f:
            cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        continue
    if "clipboard_helper" in cmd:
        found.append((name, cmd))
print("HELPERS:", found)
import tkinter as tk

r = tk.Tk()
r.withdraw()
try:
    print("CLIPBOARD:", repr(r.clipboard_get()))
except Exception as e:
    print("CLIPBOARD ERROR:", e)
r.destroy()
