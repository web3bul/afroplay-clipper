#!/usr/bin/env python3
"""AfroPlay Clipper: the app. Starts the local server and opens it in your browser.

Everything runs on this PC (127.0.0.1); nothing is sent anywhere. Double-click
start_clipper.bat, or run:  .venv\\Scripts\\python.exe app.py
"""
import socket
import sys
import threading
import webbrowser

import uvicorn

from src import edition

edition.use_bundled_tools()
from ui.server import app, cfg  # noqa: E402

OPEN_BROWSER = "--no-browser" not in sys.argv  # the desktop program opens its own window instead

if __name__ == "__main__":
    port = int(cfg().get("ui", {}).get("port", 8765))
    url = f"http://127.0.0.1:{port}"
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:  # already running: just open it
            print(f"The app is already running. Opening {url}")
            if OPEN_BROWSER:
                webbrowser.open(url)
            raise SystemExit
    print(f"AfroPlay Clipper is running at {url}\nKeep this window open. Close it to stop the app.")
    if OPEN_BROWSER:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
