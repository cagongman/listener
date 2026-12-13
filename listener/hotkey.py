import sys
import threading
from typing import Callable

if sys.platform == "darwin":
    from pynput import keyboard
    from pynput._util.darwin_vks import SYMBOLS  # static vk -> US-layout char table
else:
    import keyboard


def to_pynput(combo: str) -> str:
    """'ctrl+alt+m' (keyboard lib notation) -> '<ctrl>+<alt>+m'."""
    names = {"windows": "cmd", "command": "cmd", "option": "alt"}
    parts = [names.get(p.strip().lower(), p.strip().lower()) for p in combo.split("+")]
    return "+".join(p if len(p) == 1 else f"<{p}>" for p in parts)


class Hotkey:
    def __init__(self, combo: str, on_toggle: Callable[[], None]):
        self.combo = combo
        self._on_toggle = on_toggle
        self._dispatch_lock = threading.Lock()
        if sys.platform == "darwin":
            self._hotkey = keyboard.HotKey(keyboard.HotKey.parse(to_pynput(combo)), self._dispatch)
            self._listener = keyboard.Listener(on_press=self._press, on_release=self._release)
            self._listener.start()
        else:
            # The Windows hook reports repeated key-down events while a key is held.
            final_step = keyboard.parse_hotkey(combo)[-1]
            self._windows_keys = {scan_code for key in final_step for scan_code in key}
            self._windows_held = False
            # Keep the hotkey non-suppressing so it doesn't intercept normal typing.
            self._handle = keyboard.add_hotkey(combo, self._windows_press, suppress=False)
            self._release_handle = keyboard.on_release(self._windows_release)

    def _windows_press(self) -> None:
        if not self._windows_held:
            self._windows_held = True
            self._dispatch()

    def _windows_release(self, event) -> None:
        if event.scan_code in self._windows_keys:
            self._windows_held = False

    def _canonical(self, key):
        # Match letters by physical key: Option and the Korean IME change the typed char (m -> µ, ㅡ).
        vk = getattr(key, "vk", None)
        if isinstance(key, keyboard.KeyCode) and vk in SYMBOLS:
            return keyboard.KeyCode.from_char(SYMBOLS[vk])
        return self._listener.canonical(key)

    def _press(self, key) -> None:
        self._hotkey.press(self._canonical(key))

    def _release(self, key) -> None:
        self._hotkey.release(self._canonical(key))

    def _dispatch(self) -> None:
        if not self._dispatch_lock.acquire(blocking=False):
            return
        try:
            threading.Thread(target=self._run_toggle, daemon=True).start()
        except Exception:
            self._dispatch_lock.release()
            raise

    def _run_toggle(self) -> None:
        try:
            self._on_toggle()
        finally:
            self._dispatch_lock.release()

    def remove(self) -> None:
        if sys.platform == "darwin":
            self._listener.stop()
        else:
            try:
                keyboard.remove_hotkey(self._handle)
            finally:
                keyboard.unhook(self._release_handle)


if __name__ == "__main__":
    assert to_pynput("ctrl+alt+m") == "<ctrl>+<alt>+m"
    assert to_pynput("Windows+Shift+F9") == "<cmd>+<shift>+<f9>"
    print("ok")
