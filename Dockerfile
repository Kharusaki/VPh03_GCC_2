FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DISPLAY=:99 \
    CRM_IN_DOCKER=1 \
    CRM_DISABLE_API_AUTOSTART=1 \
    GOOGLE_OAUTH_TIMEOUT=15

WORKDIR /app

# Runtime libraries for Tkinter, a virtual X server and the browser-based noVNC desktop.
# `tk` supplies libtk/libttk for the Python 3.12 interpreter in this image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        tk \
        xvfb \
        x11vnc \
        x11-utils \
        novnc \
        websockify \
        openbox \
        xauth \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt

# Run as a non-root user.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /tmp/.X11-unix \
    && chmod 1777 /tmp/.X11-unix

COPY --chown=appuser:appuser backend /app/backend
COPY --chown=appuser:appuser gui /app/gui
COPY --chown=appuser:appuser google_integration /app/google_integration
COPY --chown=appuser:appuser config/settings.example.json /app/config/settings.example.json
COPY --chown=appuser:appuser seed_data.py /app/seed_data.py
COPY --chown=appuser:appuser docker /app/docker

RUN chmod +x /app/docker/entrypoint.sh \
    && cp /app/docker/novnc_crm_clipboard.js /usr/share/novnc/app/novnc_crm_clipboard.js \
    && ln -sfn /app/exports/.crm_bridge /usr/share/novnc/crm_bridge \
    && python /app/docker/patch_novnc.py \
    && rm /app/docker/patch_novnc.py \
    && mkdir -p /app/config /app/db /app/exports \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000 6080

HEALTHCHECK --interval=30s --timeout=10s --start-period=45s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3); urllib.request.urlopen('http://127.0.0.1:6080/vnc.html', timeout=3)"

CMD ["/app/docker/entrypoint.sh"]
