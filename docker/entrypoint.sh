#!/bin/sh
# All-in-one container: API + Tkinter GUI in a virtual X display + noVNC.
set -eu

export DISPLAY="${DISPLAY:-:99}"
export CRM_DISABLE_API_AUTOSTART="${CRM_DISABLE_API_AUTOSTART:-1}"
export CRM_IN_DOCKER="${CRM_IN_DOCKER:-1}"
export PYTHONUNBUFFERED="${PYTHONUNBUFFERED:-1}"

cd /app

# A fresh clone has settings.example.json only. Create a runtime settings file
# when the config directory is writable (it is a bind mount in docker-compose).
if [ ! -f /app/config/settings.json ] && [ -f /app/config/settings.example.json ]; then
    cp /app/config/settings.example.json /app/config/settings.json
fi

# Hand-off folder for links the GUI wants to open in the host browser. It lives
# inside the exports bind mount and is served by websockify as /crm_bridge.
mkdir -p /app/exports/.crm_bridge 2>/dev/null || true

# -------------------- virtual display --------------------
rm -f /tmp/.X99-lock "/tmp/.X11-unix/X${DISPLAY#:}" 2>/dev/null || true
mkdir -p /tmp/.X11-unix 2>/dev/null || true

Xvfb "$DISPLAY" \
    -screen 0 "${SCREEN_WIDTH:-1440}x${SCREEN_HEIGHT:-900}x24" \
    -nolisten tcp -ac \
    >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!

for _ in $(seq 1 50); do
    [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break
    sleep 0.1
done
sleep 0.5

openbox >/tmp/openbox.log 2>&1 &
OPENBOX_PID=$!

# Clipboard: x11vnc >= 0.9.17 polls the CLIPBOARD selection by default, so no
# extra flag is needed. The old "-clipboard" option was removed and makes
# x11vnc exit; keep this invocation plain.
x11vnc -display "$DISPLAY" -nopw -forever -shared -rfbport 5900 -localhost -debug_sel \
    >/tmp/x11vnc.log 2>&1 &
X11VNC_PID=$!

# noVNC web client -> local VNC server. Host port should stay bound to 127.0.0.1.
# /usr/share/novnc/crm_bridge is a symlink to /app/exports (see Dockerfile), so
# the noVNC page can fetch the hand-off file the GUI writes there, same origin.
websockify --web=/usr/share/novnc 0.0.0.0:6080 127.0.0.1:5900 \
    >/tmp/novnc.log 2>&1 &
NOVNC_PID=$!

# -------------------- API --------------------
python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 \
    >/tmp/backend.log 2>&1 &
BACKEND_PID=$!

for _ in $(seq 1 60); do
    if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=1)" >/dev/null 2>&1; then
        echo "[crm] API ready"
        break
    fi
    sleep 0.5
done

# -------------------- GUI --------------------
python -m gui.app >/tmp/gui.log 2>&1 &
GUI_PID=$!

# Useful for debugging: docker logs -f <container>
tail -n +1 -F /tmp/backend.log /tmp/gui.log /tmp/novnc.log /tmp/x11vnc.log /tmp/xvfb.log /tmp/openbox.log &
TAIL_PID=$!

cleanup() {
    trap - INT TERM
    kill "$TAIL_PID" "$GUI_PID" "$BACKEND_PID" "$NOVNC_PID" "$X11VNC_PID" "$OPENBOX_PID" "$XVFB_PID" 2>/dev/null || true
    wait 2>/dev/null || true
    exit 0
}
trap cleanup INT TERM

while true; do
    for entry in \
        "backend:$BACKEND_PID" \
        "gui:$GUI_PID" \
        "xvfb:$XVFB_PID" \
        "x11vnc:$X11VNC_PID" \
        "novnc:$NOVNC_PID"
    do
        name=${entry%%:*}
        pid=${entry#*:}
        if ! kill -0 "$pid" 2>/dev/null; then
            echo "[crm] $name exited; shutting down"
            cleanup
        fi
    done
    sleep 2
done
