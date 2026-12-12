/*
 * CRM bridge panel for noVNC.
 *
 * The CRM GUI runs inside the container, so it cannot open a browser tab on the
 * host and cannot write to the host clipboard. The VNC clipboard is not a
 * reliable transport either: x11vnc only forwards changes while a viewer is
 * attached, and browsers refuse clipboard writes without a user gesture.
 *
 * Instead the GUI publishes what it wants to hand over into a small JSON file
 * inside exports/, which websockify already serves next to this page under the
 * crm_bridge symlink (same origin, so no CORS involved). This script polls that
 * file, shows a panel with explicit "Открыть ссылку" / "Копировать" buttons and
 * keeps a small floating button so the last link is always reachable.
 */
(function () {
    "use strict";

    const PANEL_ID = "crm_clipboard_panel";
    const BUTTON_ID = "crm_clipboard_button";
    // Absolute path: the page may be opened as /vnc.html or /vnc_lite.html.
    // /crm_bridge is a symlink to exports/.crm_bridge inside the container.
    const FEED_URL = "/crm_bridge/last_clipboard.json";
    const POLL_MS = 1500;
    const FRESH_MS = 15 * 60 * 1000;
    const URL_RE = /^https?:\/\/[^\s]+$/i;

    let panel = null;
    let button = null;
    let titleNode = null;
    let textNode = null;
    let statusNode = null;
    let openLink = null;
    let currentText = "";
    let lastKey = null;
    let firstPoll = true;
    let statusTimer = null;

    function injectStyles() {
        const styleId = PANEL_ID + "_style";
        if (document.getElementById(styleId)) {
            return;
        }
        const style = document.createElement("style");
        style.id = styleId;
        style.textContent = `
#${BUTTON_ID} {
    position: fixed;
    right: 16px;
    bottom: 16px;
    z-index: 99999;
    padding: 8px 14px;
    border: 1px solid #1f5fbf;
    border-radius: 20px;
    background: #1f5fbf;
    color: #fff;
    font-family: system-ui, "Segoe UI", Arial, sans-serif;
    font-size: 13px;
    cursor: pointer;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.4);
}
#${BUTTON_ID}:hover { background: #2a72dc; }
#${BUTTON_ID}.crm-has-link { background: #1f8f4f; border-color: #1f8f4f; }
#${BUTTON_ID}.crm-has-link:hover { background: #26a95e; }
#${PANEL_ID} {
    position: fixed;
    top: 56px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 100000;
    box-sizing: border-box;
    max-width: min(780px, calc(100vw - 32px));
    padding: 10px 12px;
    border: 1px solid #4a4a4a;
    border-radius: 8px;
    background: #2b2b2b;
    color: #f0f0f0;
    box-shadow: 0 6px 24px rgba(0, 0, 0, 0.45);
    font-family: system-ui, "Segoe UI", Arial, sans-serif;
    font-size: 13px;
    display: none;
}
#${PANEL_ID}.crm-visible { display: block; }
#${PANEL_ID} .crm-title { font-weight: 600; margin-bottom: 6px; }
#${PANEL_ID} .crm-text {
    margin-bottom: 8px;
    padding: 6px 8px;
    border-radius: 4px;
    background: #1e1e1e;
    color: #9ad1ff;
    word-break: break-all;
    max-height: 72px;
    overflow-y: auto;
}
#${PANEL_ID} .crm-actions {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
}
#${PANEL_ID} button, #${PANEL_ID} a.crm-button {
    font: inherit;
    padding: 6px 12px;
    border: 1px solid #5b5b5b;
    border-radius: 4px;
    background: #3a3a3a;
    color: #f0f0f0;
    cursor: pointer;
    text-decoration: none;
}
#${PANEL_ID} button:hover { background: #4a4a4a; }
#${PANEL_ID} a.crm-button { background: #1f5fbf; border-color: #1f5fbf; }
#${PANEL_ID} a.crm-button:hover { background: #2a72dc; }
#${PANEL_ID} .crm-status { margin-left: auto; color: #8fd18f; }
`;
        document.head.appendChild(style);
    }

    function build() {
        if (panel) {
            return;
        }
        injectStyles();

        button = document.createElement("button");
        button.id = BUTTON_ID;
        button.type = "button";
        button.textContent = "CRM: ссылка на отчёт";
        button.title = "Показать последнюю ссылку, отправленную из CRM";
        button.addEventListener("click", function () {
            if (panel.classList.contains("crm-visible")) {
                hide();
                return;
            }
            refresh(true);
        });
        document.body.appendChild(button);

        panel = document.createElement("div");
        panel.id = PANEL_ID;

        titleNode = document.createElement("div");
        titleNode.className = "crm-title";
        titleNode.textContent = "Буфер обмена CRM";

        textNode = document.createElement("div");
        textNode.className = "crm-text";

        const actions = document.createElement("div");
        actions.className = "crm-actions";

        openLink = document.createElement("a");
        openLink.className = "crm-button";
        openLink.textContent = "Открыть ссылку";
        openLink.target = "_blank";
        openLink.rel = "noopener noreferrer";

        const copyButton = document.createElement("button");
        copyButton.type = "button";
        copyButton.textContent = "Копировать";
        copyButton.addEventListener("click", function () {
            copyText(currentText);
        });

        const closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.textContent = "Закрыть";
        closeButton.addEventListener("click", hide);

        statusNode = document.createElement("span");
        statusNode.className = "crm-status";

        actions.appendChild(openLink);
        actions.appendChild(copyButton);
        actions.appendChild(closeButton);
        actions.appendChild(statusNode);

        panel.appendChild(titleNode);
        panel.appendChild(textNode);
        panel.appendChild(actions);
        document.body.appendChild(panel);
    }

    function hide() {
        if (panel) {
            panel.classList.remove("crm-visible");
        }
    }

    function setStatus(message) {
        if (!statusNode) {
            return;
        }
        statusNode.textContent = message;
        if (statusTimer) {
            clearTimeout(statusTimer);
        }
        statusTimer = setTimeout(function () {
            if (statusNode && statusNode.textContent === message) {
                statusNode.textContent = "";
            }
        }, 5000);
    }

    function legacyCopy(text, done) {
        const area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.top = "-1000px";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        let copied = false;
        try {
            copied = document.execCommand("copy");
        } catch (err) {
            copied = false;
        }
        document.body.removeChild(area);
        if (copied) {
            done();
        } else {
            setStatus("Не удалось: скопируйте вручную");
        }
    }

    function copyText(text) {
        const done = function () {
            setStatus("Скопировано в буфер обмена");
        };
        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text).then(done).catch(function () {
                legacyCopy(text, done);
            });
            return;
        }
        legacyCopy(text, done);
    }

    function show(text, title) {
        text = String(text || "").trim();
        if (!text) {
            return;
        }
        build();
        currentText = text;
        titleNode.textContent = title ? "Буфер обмена CRM — " + title : "Буфер обмена CRM";
        textNode.textContent = text;
        textNode.title = text;

        if (URL_RE.test(text)) {
            openLink.href = text;
            openLink.style.display = "";
        } else {
            openLink.removeAttribute("href");
            openLink.style.display = "none";
        }

        button.classList.add("crm-has-link");
        panel.classList.add("crm-visible");
    }

    function showMessage(message) {
        build();
        currentText = "";
        titleNode.textContent = "Буфер обмена CRM";
        textNode.textContent = message;
        textNode.title = "";
        openLink.removeAttribute("href");
        openLink.style.display = "none";
        panel.classList.add("crm-visible");
    }

    async function fetchFeed() {
        const response = await fetch(FEED_URL + "?t=" + Date.now(), { cache: "no-store" });
        if (!response.ok) {
            return null;
        }
        return response.json();
    }

    // manual=true means the user pressed the floating button: always answer.
    async function refresh(manual) {
        build();
        let data = null;
        try {
            data = await fetchFeed();
        } catch (error) {
            data = null;
        }
        if (!data || !data.text) {
            if (manual) {
                showMessage("Ссылок пока нет. Выгрузите отчёт в Google и нажмите «Скопировать ссылку» в CRM.");
            }
            return;
        }
        const key = String(data.created_at || data.text || "");
        if (!manual && key === lastKey) {
            return;
        }
        lastKey = key;
        show(data.text, data.title || "");
    }

    async function poll() {
        try {
            const data = await fetchFeed();
            if (!data || !data.text) {
                return;
            }
            const key = String(data.created_at || data.text || "");
            if (key === lastKey) {
                return;
            }
            lastKey = key;
            // On page load only surface a recent hand-off; older entries would
            // pop the panel for no reason every time the page is opened.
            const created = Date.parse(data.created_at || "");
            const fresh = !isNaN(created) && (Date.now() - created) < FRESH_MS;
            if (firstPoll && !fresh) {
                build();
                button.classList.add("crm-has-link");
                return;
            }
            show(data.text, data.title || "");
        } catch (error) {
            // Bridge file is absent until the first export; that is normal.
        } finally {
            firstPoll = false;
        }
    }

    // Secondary source: text copied inside the VNC session (patched ui.js).
    document.addEventListener("novnc-clipboard", function (event) {
        if (event && event.detail) {
            show(event.detail.text, "");
        }
    });

    function start() {
        build();
        setInterval(poll, POLL_MS);
        poll();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
}());
