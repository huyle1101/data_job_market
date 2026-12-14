"""Decide whether the computer may be shut down: only when nobody is using it."""
import ctypes
import threading
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetTickCount.restype = ctypes.c_uint32
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.FindWindowW.restype = ctypes.c_void_p
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]

TITLE = "DataGuida pipeline - tắt máy"


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("dwTime", ctypes.c_uint32)]


def last_input() -> int:
    """Windows' clock (milliseconds since start, wraps after 49 days) at the last mouse or keyboard use."""
    info = _LastInputInfo(ctypes.sizeof(_LastInputInfo))
    if not user32.GetLastInputInfo(ctypes.byref(info)) or not info.dwTime:
        raise OSError("Windows did not report the last mouse or keyboard use")
    return info.dwTime


def idle_seconds() -> float:
    return ((kernel32.GetTickCount() - last_input()) & 0xFFFFFFFF) / 1000


def _show(text: str, seconds: float) -> threading.Thread:
    """Message box with an OK button that closes by itself. Does not block."""
    flags = 0x30 | 0x40000 | 0x10000  # warning icon, always on top, to the front
    box = threading.Thread(
        target=user32.MessageBoxTimeoutW, args=(None, text, TITLE, flags, 0, int(seconds * 1000)), daemon=True
    )
    box.start()
    return box


def nobody_answers(wait_seconds: float) -> bool:
    """Announce the shutdown and wait. False as soon as the mouse or keyboard is used."""
    before = last_input()
    end = time.monotonic() + wait_seconds
    box = _show(
        f"Pipeline đã chạy xong. Máy sẽ tắt sau {wait_seconds / 60:g} phút.\n\n"
        "Di chuột hoặc bấm phím bất kỳ để HỦY tắt máy.",
        wait_seconds,
    )
    while time.monotonic() < end:
        if last_input() != before:
            window = user32.FindWindowW(None, TITLE)
            if window:
                user32.PostMessageW(window, 0x0010, None, None)  # WM_CLOSE
            box.join(2)
            _show("Đã hủy tắt máy.", 5).join(6)
            return False
        time.sleep(0.2)
    return True
