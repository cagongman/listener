"""Native clipboard transactions for ordinary Windows text formats."""

import ctypes
import time
from contextlib import contextmanager
from ctypes import wintypes as win

CF_UNICODETEXT = 13
_TEXT_FORMATS = {1, 7, CF_UNICODETEXT, 16}  # ANSI, OEM, Unicode, locale
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

for _dll, _name, _result, _args in (
    (_user32, "CreateWindowExW", win.HWND,
     (win.DWORD, win.LPCWSTR, win.LPCWSTR, win.DWORD, ctypes.c_int, ctypes.c_int,
      ctypes.c_int, ctypes.c_int, win.HWND, win.HMENU, win.HINSTANCE, win.LPVOID)),
    (_user32, "DestroyWindow", win.BOOL, (win.HWND,)),
    (_user32, "OpenClipboard", win.BOOL, (win.HWND,)),
    (_user32, "CloseClipboard", win.BOOL, ()),
    (_user32, "EmptyClipboard", win.BOOL, ()),
    (_user32, "EnumClipboardFormats", win.UINT, (win.UINT,)),
    (_user32, "GetClipboardSequenceNumber", win.DWORD, ()),
    (_user32, "GetClipboardOwner", win.HWND, ()),
    (_user32, "GetClipboardData", win.HANDLE, (win.UINT,)),
    (_user32, "SetClipboardData", win.HANDLE, (win.UINT, win.HANDLE)),
    (_kernel32, "GlobalSize", ctypes.c_size_t, (win.HGLOBAL,)),
    (_kernel32, "GlobalAlloc", win.HGLOBAL, (win.UINT, ctypes.c_size_t)),
    (_kernel32, "GlobalLock", win.LPVOID, (win.HGLOBAL,)),
    (_kernel32, "GlobalUnlock", win.BOOL, (win.HGLOBAL,)),
    (_kernel32, "GlobalFree", win.HGLOBAL, (win.HGLOBAL,)),
):
    _api = getattr(_dll, _name)
    _api.restype = _result
    _api.argtypes = _args


def sequence() -> int:
    return _user32.GetClipboardSequenceNumber()


def owns_clipboard(hwnd) -> bool:
    return _user32.GetClipboardOwner() == hwnd


@contextmanager
def owner_window():
    hwnd = _user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield hwnd
    finally:
        _user32.DestroyWindow(hwnd)


@contextmanager
def locked(hwnd):
    deadline = time.monotonic() + 0.5
    while not _user32.OpenClipboard(hwnd):
        if time.monotonic() >= deadline:
            raise ctypes.WinError(ctypes.get_last_error())
        time.sleep(0.01)
    try:
        yield
    finally:
        _user32.CloseClipboard()


def snapshot_text() -> dict[int, bytes] | None:
    """Return None if the clipboard has an unfamiliar or unreadable format."""
    formats = []
    current = 0
    while True:
        ctypes.set_last_error(0)
        current = _user32.EnumClipboardFormats(current)
        if not current:
            if ctypes.get_last_error():
                return None
            break
        if current not in _TEXT_FORMATS:
            return None
        formats.append(current)

    contents = {}
    for format_id in formats:
        handle = _user32.GetClipboardData(format_id)
        if not handle:
            return None
        size = _kernel32.GlobalSize(handle)
        pointer = _kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            contents[format_id] = ctypes.string_at(pointer, size)
        finally:
            _kernel32.GlobalUnlock(handle)
    return contents


def replace(contents: dict[int, bytes]) -> None:
    handles = {}
    try:
        for format_id, data in contents.items():
            handle = _kernel32.GlobalAlloc(2, len(data))  # GMEM_MOVEABLE
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            handles[format_id] = handle
            pointer = _kernel32.GlobalLock(handle)
            if not pointer:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                ctypes.memmove(pointer, data, len(data))
            finally:
                _kernel32.GlobalUnlock(handle)

        if not _user32.EmptyClipboard():
            raise ctypes.WinError(ctypes.get_last_error())
        for format_id in contents:
            if not _user32.SetClipboardData(format_id, handles[format_id]):
                raise ctypes.WinError(ctypes.get_last_error())
            del handles[format_id]  # The OS owns memory for published formats.
    finally:
        for handle in handles.values():
            _kernel32.GlobalFree(handle)
