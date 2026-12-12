import tkinter as tk
from pathlib import Path

url = "https://docs.google.com/spreadsheets/d/CLIPBOARD_TEST_789"
r = tk.Tk()
r.withdraw()

def publish():
    try:
        r.clipboard_clear()
        r.clipboard_append(url)
        r.update()
    except tk.TclError as e:
        print("clipboard error:", e)
    r.after(2000, publish)

publish()
r.after(90000, r.destroy)
r.mainloop()
