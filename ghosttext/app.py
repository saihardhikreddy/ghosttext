"""GhostText entry point: tray icon on the main thread, hooks + overlay on a UI thread."""
import sys

sys.coinit_flags = 0  # COM multithreaded apartment everywhere (UI Automation prefers MTA)

import ctypes  # noqa: E402
import logging  # noqa: E402
import os  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import winreg  # noqa: E402
from ctypes import wintypes as wt  # noqa: E402

from PIL import Image, ImageDraw  # noqa: E402

from . import win32 as w  # noqa: E402
from .config import APP_DIR, FROZEN, ROOT, Config  # noqa: E402

log = logging.getLogger("ghosttext")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WM_HOTKEY = 0x312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
HOTKEY_ID = 1


def parse_hotkey(text):
    """'ctrl+alt+g' -> (modifiers, virtual key); vk 0 when `text` is not a usable shortcut.

    The key must be a letter, a digit, space or F1-F12, held with at least one of ctrl, alt,
    shift or win. A bare "g" used to register G itself as the toggle, so typing that letter
    anywhere switched GhostText on and off and never reached the app. Unknown parts
    ("ctrl+alt+;", "ctrl-alt-g") used to be dropped without a word: ";" was registered as the
    wrong key and the dashed one as no key at all, reported as "taken by another app".
    """
    mods, vk = MOD_NOREPEAT, 0
    for part in str(text or "").lower().replace(" ", "").split("+"):
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part == "win":
            mods |= MOD_WIN
        elif vk:
            return mods, 0  # two keys: "ctrl+g+h"
        elif len(part) == 1 and part.isascii() and part.isalnum():
            vk = ord(part.upper())  # VK codes of A-Z and 0-9 are their ASCII codes
        elif part == "space":
            vk = 0x20
        elif part[:1] == "f" and part[1:].isdigit() and 1 <= int(part[1:]) <= 12:
            vk = 0x70 + int(part[1:]) - 1  # VK_F1..VK_F12
        else:
            return mods, 0
    if mods == MOD_NOREPEAT:
        return mods, 0
    return mods, vk


def make_icon(size=64, paused=False):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 64
    body = (120, 120, 120, 255) if paused else (124, 92, 255, 255)
    # A little ghost: round head, wavy hem.
    d.rounded_rectangle((10 * s, 6 * s, 54 * s, 58 * s), radius=22 * s, fill=body)
    for i in range(4):
        cx = (15.5 + i * 11) * s
        d.ellipse((cx - 5.5 * s, 50 * s, cx + 5.5 * s, 62 * s), fill=(0, 0, 0, 0))
    d.ellipse((21 * s, 22 * s, 29 * s, 32 * s), fill="white")
    d.ellipse((35 * s, 22 * s, 43 * s, 32 * s), fill="white")
    d.ellipse((24 * s, 25 * s, 28 * s, 31 * s), fill=(30, 30, 40, 255))
    d.ellipse((38 * s, 25 * s, 42 * s, 31 * s), fill=(30, 30, 40, 255))
    return img


def autostart_command():
    if FROZEN:
        return f'"{sys.executable}"'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pyw}" "{ROOT / "GhostText.pyw"}"'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "GhostText")
            return True
    except OSError:
        return False


def set_autostart(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "GhostText", 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, "GhostText")
            except OSError:
                pass


class App:
    def __init__(self):
        from .completer import LocalModel
        from .engine import Engine
        from .overlay import Overlay

        self.config = Config()
        self.overlay = Overlay(self.config["ghost_color"])
        self.model = LocalModel(self.config)
        self.engine = Engine(self.config, self.overlay, self.model)
        self.ui_thread_id = None
        self.icon = None
        self._ui_ready = threading.Event()
        self.hotkey = None
        self._stopping = False

    # ------------------------------------------------------------ threads
    def _ui_loop(self):
        self.ui_thread_id = w.GetCurrentThreadId()
        self.engine.ui_thread = self.ui_thread_id
        from .engine import WM_REINSTALL_HOOKS
        try:
            self.overlay.create()
            for attempt in range(10):  # right after login the desktop may not be ready yet
                try:
                    self.engine.install()
                    break
                except OSError:
                    log.exception("installing input hooks failed (attempt %d)", attempt + 1)
                    time.sleep(2)
            # Use the configured shortcut, or the first free fallback if another app owns it.
            for hk in [self.config["hotkey"], "ctrl+shift+g", "ctrl+alt+h", "ctrl+shift+h"]:
                mods, vk = parse_hotkey(hk)
                if not vk:
                    log.warning("hotkey %r is not a valid shortcut (e.g. ctrl+alt+g)", hk)
                    continue
                if ctypes.windll.user32.RegisterHotKey(None, HOTKEY_ID, mods, vk):
                    self.hotkey = hk
                    break
                log.warning("hotkey %s is taken by another app", hk)
        except Exception:
            log.exception("input thread setup failed")
        finally:
            self._ui_ready.set()
        msg = wt.MSG()
        # This thread owns the keyboard hook: if it ever stops pumping messages GhostText
        # silently stops seeing keys. So it only exits when we quit on purpose.
        while True:
            r = w.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r == 0:
                if self._stopping:
                    break
                log.warning("input thread got an unexpected quit message; keeping it alive")
                continue
            if r == -1:
                log.error("GetMessage failed (%s)", ctypes.get_last_error())
                time.sleep(0.2)
                continue
            try:
                if msg.message == WM_REINSTALL_HOOKS and not msg.hWnd:
                    self.engine.reinstall()
                    continue
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self.set_enabled(not self.config["enabled"], announce=True)
                    continue
                w.TranslateMessage(ctypes.byref(msg))
                w.DispatchMessageW(ctypes.byref(msg))
            except Exception:
                log.exception("input thread: message handling failed")
        self.engine.uninstall()

    def set_enabled(self, on, announce=False):
        self.config["enabled"] = on
        self.engine.refresh_exclusion()
        if self.icon:
            self.icon.icon = make_icon(paused=not on)
            if announce:
                self.notify("GhostText is on" if on else "GhostText is paused",
                            f"Press {self.hotkey_label()} to "
                            + ("pause." if on else "turn it back on."))

    def hotkey_label(self):
        return (self.hotkey or "no shortcut").title().replace("+", " + ")

    def notify(self, title, text):
        try:
            self.icon.notify(text, title)
        except Exception:
            log.debug("notification failed", exc_info=True)

    def _first_run(self):
        """Like any background helper: start with Windows from now on (installed app only)."""
        if self.config["first_run_done"]:
            return
        self.config["first_run_done"] = True
        if FROZEN and not autostart_enabled():
            try:
                set_autostart(True)
            except OSError:
                log.exception("couldn't enable start with Windows")
        hk = self.hotkey_label()
        self.notify("GhostText is running",
                    f"Pause for a grey suggestion, Tab to accept. {hk} turns it on/off. "
                    "Settings are in the tray icon.")

    def _load_dictionary(self):
        from .autocorrect import AutoCorrect
        try:
            self.engine.autocorrect = AutoCorrect(self.config["ignored_words"])
            log.info("autocorrect dictionary loaded")
        except Exception:
            log.exception("autocorrect unavailable")

    def run(self):
        import pystray
        from pystray import Menu, MenuItem as Item

        threading.Thread(target=self._ui_loop, name="ui", daemon=True).start()
        threading.Thread(target=self._load_dictionary, name="dict", daemon=True).start()
        self.model.start()
        self._ui_ready.wait(5)

        cfg = self.config

        def toggle(key):
            def f(icon, item):
                if key == "enabled":
                    self.set_enabled(not cfg["enabled"])
                    return
                cfg[key] = not cfg[key]
                self.engine.refresh_exclusion()
            return f

        def last_app():
            return self.engine.exe or "this app"

        def toggle_app(icon, item):
            exe = self.engine.exe
            if not exe:
                return
            apps = list(cfg["excluded_apps"])
            if cfg.is_excluded(exe):
                apps = [a for a in apps if a.lower() != exe.lower()]
            else:
                apps.append(exe)
            cfg["excluded_apps"] = apps
            self.engine.refresh_exclusion()

        def status_text(item):
            s = self.engine.stats
            return f"Model: {self.model.status}  ·  {s['accepted']} accepted, {s['fixed']} fixed"

        def open_settings(icon, item):
            os.startfile(str(APP_DIR / "config.json"))

        def reload_settings(icon, item):
            cfg.load()
            self.overlay.color = cfg["ghost_color"]
            if self.engine.autocorrect:
                self.engine.autocorrect.ignored = {x.lower() for x in cfg["ignored_words"]}
            self.engine.refresh_exclusion()

        def quit_(icon, item):
            icon.stop()

        menu = Menu(
            Item(status_text, None, enabled=False),
            Menu.SEPARATOR,
            Item(lambda i: f"Enabled ({self.hotkey_label()})", toggle("enabled"), checked=lambda i: cfg["enabled"], default=True),
            Item("Autocomplete (Tab to accept)", toggle("autocomplete"), checked=lambda i: cfg["autocomplete"]),
            Item("Autocorrect typos", toggle("autocorrect"), checked=lambda i: cfg["autocorrect"]),
            Item(lambda i: f"Turn off in {last_app()}", toggle_app,
                 checked=lambda i: cfg.is_excluded(self.engine.exe)),
            Menu.SEPARATOR,
            Item("Start with Windows", lambda i, it: set_autostart(not autostart_enabled()),
                 checked=lambda i: autostart_enabled()),
            Item("Open settings file", open_settings),
            Item("Reload settings", reload_settings),
            Item("Quit GhostText", quit_),
        )
        self.icon = pystray.Icon("GhostText", make_icon(paused=not cfg["enabled"]),
                                 "GhostText: offline autocomplete", menu)
        try:
            self.icon.run(setup=self._on_tray_ready)
        finally:
            self.shutdown()

    def _on_tray_ready(self, icon):
        icon.visible = True
        threading.Timer(1.5, self._first_run).start()

    def shutdown(self):
        self._stopping = True
        if self.ui_thread_id:
            w.PostThreadMessageW(self.ui_thread_id, w.WM_QUIT, 0, 0)
        self.model.stop()


def main():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=APP_DIR / "ghosttext.log", level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("comtypes").setLevel(logging.WARNING)
    if "--debug" in sys.argv:
        logging.getLogger().addHandler(logging.StreamHandler())
        logging.getLogger().setLevel(logging.DEBUG)
        logging.getLogger("comtypes").setLevel(logging.WARNING)
    if "--trace" in sys.argv:
        from . import engine
        engine.TRACE = True
    # No console in the packaged app: make sure crashes in any thread reach the log.
    threading.excepthook = lambda a: log.error("thread %s crashed", a.thread and a.thread.name,
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    sys.excepthook = lambda *exc: log.error("crash", exc_info=exc)
    w.set_dpi_aware()
    mutex = w.single_instance()
    if mutex is None:
        ctypes.windll.user32.MessageBoxW(None, "GhostText is already running (see the tray).",
                                         "GhostText", 0x40)
        return
    App().run()


if __name__ == "__main__":
    main()
