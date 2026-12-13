import sys
import time

if sys.platform == "darwin":
    import Quartz
    from AppKit import NSPasteboard, NSPasteboardItem, NSPasteboardTypeString, NSWorkspace
    from ApplicationServices import AXUIElementCopyAttributeValue, AXUIElementCreateApplication, kAXFocusedWindowAttribute
    from CoreFoundation import CFEqual
    from pynput.keyboard import Controller, Key, KeyCode

    _MOD_MASK = (Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskControl
                 | Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskShift)
    _kb = Controller()
else:
    import ctypes
    from ctypes import wintypes as win

    import keyboard

    from . import _win_clipboard

    _user32 = ctypes.WinDLL("user32")
    _user32.GetForegroundWindow.restype = win.HWND
    _user32.GetWindowThreadProcessId.argtypes = (win.HWND, ctypes.POINTER(win.DWORD))
    _user32.GetWindowThreadProcessId.restype = win.DWORD
    _user32.GetClassNameW.argtypes = (win.HWND, win.LPWSTR, ctypes.c_int)

MODIFIERS = ("ctrl", "alt", "shift", "windows")
TERMINAL_WINDOW_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"}


def capture_paste_target() -> tuple | None:
    if sys.platform == "darwin":
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None
        pid = app.processIdentifier()
        error, window = AXUIElementCopyAttributeValue(
            AXUIElementCreateApplication(pid), kAXFocusedWindowAttribute, None,
        )
        return (pid, window) if error == 0 and window is not None else None

    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = win.DWORD()
    thread_id = _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return (hwnd, pid.value, thread_id) if thread_id else None


def _target_is_active(target: tuple | None) -> bool:
    if target is None:
        return False
    current = capture_paste_target()
    if sys.platform == "darwin":
        return current is not None and current[0] == target[0] and bool(CFEqual(current[1], target[1]))
    return current == target


def _modifiers_down() -> bool:
    if sys.platform == "darwin":
        return bool(Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateCombinedSessionState) & _MOD_MASK)
    return any(keyboard.is_pressed(m) for m in MODIFIERS)


def _wait_modifiers_released(timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while _modifiers_down():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    return True


def _send_paste() -> None:
    if sys.platform == "darwin":
        with _kb.pressed(Key.cmd):
            _kb.tap(KeyCode.from_vk(9))  # physical V key, independent of input source
    else:
        keyboard.send("ctrl+v")


def _type_text(text: str, target: tuple) -> bool:
    if not _target_is_active(target) or _modifiers_down():
        return False
    if sys.platform == "darwin":
        _kb.type(text)
    else:
        keyboard.write(text)
    return True


def _paste_if_unchanged(target: tuple, sequence, expected: int) -> bool:
    time.sleep(0.05)
    if not _target_is_active(target) or sequence() != expected or _modifiers_down():
        return False
    _send_paste()
    time.sleep(0.15)
    return True


def _paste_windows(text: str, target: tuple) -> bool:
    clipboard = _win_clipboard
    with clipboard.owner_window() as hwnd:
        with clipboard.locked(hwnd):
            previous = clipboard.snapshot_text()
            if previous is not None:
                before = clipboard.sequence()
                try:
                    clipboard.replace({clipboard.CF_UNICODETEXT: text.encode("utf-16-le") + b"\0\0"})
                except OSError:
                    if clipboard.sequence() != before:
                        clipboard.replace(previous)
                    raise
        if previous is None:
            return _type_text(text, target)

        def owned_sequence() -> int | None:
            sequence = clipboard.sequence()
            return sequence if clipboard.owns_clipboard(hwnd) else None

        # Closing can synthesize the ANSI/OEM formats, so read the sequence after close.
        sequence = owned_sequence()
        if sequence is None:
            return False
        try:
            return _paste_if_unchanged(target, owned_sequence, sequence)
        finally:
            with clipboard.locked(hwnd):
                if owned_sequence() == sequence:
                    clipboard.replace(previous)


def _paste_macos(text: str, target: tuple) -> bool:
    board = NSPasteboard.generalPasteboard()
    before = board.changeCount()
    previous = []
    for item in board.pasteboardItems() or ():
        copy = NSPasteboardItem.alloc().init()
        for kind in item.types():
            # Some formats (e.g. promised files) depend on the original owner.
            if kind not in (NSPasteboardTypeString, "NSStringPboardType"):
                return _type_text(text, target)
            data = item.dataForType_(kind)
            if data is None or not copy.setData_forType_(data, kind):
                return _type_text(text, target)
        previous.append(copy)

    if board.changeCount() != before:
        return False
    sequence = board.declareTypes_owner_([NSPasteboardTypeString], None)
    try:
        if not board.setString_forType_(text, NSPasteboardTypeString):
            raise RuntimeError("Could not write temporary clipboard text")
        return _paste_if_unchanged(target, board.changeCount, sequence)
    finally:
        if board.changeCount() == sequence:
            board.clearContents()
            if previous and not board.writeObjects_(previous):
                raise RuntimeError("Could not restore clipboard text")


def paste_text(text: str, target: tuple | None) -> bool:
    if not text or not _wait_modifiers_released() or not _target_is_active(target):
        return False
    if sys.platform == "darwin":
        return _paste_macos(text, target)

    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(target[0], buf, len(buf))
    # Windows console hosts read raw input rather than the normal clipboard shortcut.
    if buf.value in TERMINAL_WINDOW_CLASSES:
        return _type_text(text, target)
    return _paste_windows(text, target)
