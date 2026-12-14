#!/usr/bin/env python3
"""AfroPlay Clipper: the app. Starts the local server and opens it in your browser.

Everything runs on this PC (127.0.0.1); nothing is sent anywhere. Double-click
start_clipper.bat, or run:  .venv\\Scripts\\python.exe app.py
"""
import socket
import threading
import webbrowser

import uvicorn

from ui.server import app, cfg

if __name__ == "__main__":
    port = int(cfg().get("ui", {}).get("port", 8765))
    url = f"http://127.0.0.1:{port}"
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:  # already running: just open it
            print(f"The app is already running. Opening {url}")
            webbrowser.open(url)
            raise SystemExit
    print(f"AfroPlay Clipper is running at {url}\nKeep this window open. Close it to stop the app.")
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
