"""Patch the noVNC UI in the image.

The GUI runs inside a container, so it cannot open a browser tab on the host and
cannot write to the host clipboard. The VNC clipboard is not a reliable
transport either, so the CRM hands values over through a JSON file that
websockify serves next to the noVNC page (see `novnc_crm_clipboard.js`).

This patch:
* makes the noVNC UI announce received clipboard updates via a DOM event, so the
  CRM panel can also react to plain VNC clipboard traffic;
* injects `novnc_crm_clipboard.js` into every noVNC page.
"""

from pathlib import Path

NOVNC_ROOT = Path("/usr/share/novnc")
UI_JS = NOVNC_ROOT / "app" / "ui.js"

OLD_HANDLER = """    clipboardReceive(e) {
        Log.Debug(">> UI.clipboardReceive: " + e.detail.text.substr(0, 40) + "...");
        document.getElementById('noVNC_clipboard_text').value = e.detail.text;
        Log.Debug("<< UI.clipboardReceive");
    },"""

NEW_HANDLER = """    clipboardReceive(e) {
        Log.Debug(">> UI.clipboardReceive: " + e.detail.text.substr(0, 40) + "...");
        const clipboardText = e.detail.text || "";
        document.getElementById('noVNC_clipboard_text').value = clipboardText;
        // Best-effort bridge: synchronise the remote clipboard to the host
        // browser. Browsers usually block this without a user gesture, so the
        // CRM panel (novnc_crm_clipboard.js) offers explicit buttons instead.
        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(clipboardText).catch(() => {});
        }
        document.dispatchEvent(new CustomEvent(
            "novnc-clipboard", { detail: { text: clipboardText } }));
        Log.Debug("<< UI.clipboardReceive");
    },"""

SCRIPT_TAG = (
    '    <script type="module" src="app/novnc_crm_clipboard.js?v=3"></script>\n'
)


def patch_ui_js() -> None:
    if not UI_JS.is_file():
        print(f"warning: {UI_JS} not found, skipping clipboard hook")
        return
    text = UI_JS.read_text(encoding="utf-8")
    if NEW_HANDLER in text:
        print("noVNC clipboard hook is already patched")
        return
    if OLD_HANDLER not in text:
        # A different noVNC version: the CRM panel still works through the
        # bridge file, so this is not fatal.
        print("warning: noVNC clipboard hook not found, skipping")
        return
    UI_JS.write_text(text.replace(OLD_HANDLER, NEW_HANDLER, 1), encoding="utf-8")
    print("patched noVNC clipboard hook")


def patch_pages() -> None:
    pages = sorted(NOVNC_ROOT.glob("*.html"))
    if not pages:
        raise SystemExit(f"no noVNC pages found in {NOVNC_ROOT}")
    for page in pages:
        text = page.read_text(encoding="utf-8")
        if "novnc_crm_clipboard.js" in text:
            print(f"{page.name}: CRM panel already included")
            continue
        if "</body>" not in text:
            print(f"{page.name}: no closing body tag, skipped")
            continue
        page.write_text(
            text.replace("</body>", SCRIPT_TAG + "</body>", 1), encoding="utf-8"
        )
        print(f"{page.name}: CRM panel injected")


def main() -> None:
    patch_ui_js()
    patch_pages()


if __name__ == "__main__":
    main()
