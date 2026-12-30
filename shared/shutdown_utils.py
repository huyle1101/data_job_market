"""Shut down the computer after the pipeline, but only when nobody is using it.

start_watcher() starts this file as a separate process, because it may wait for hours: Windows
would skip the next scheduled run if the pipeline itself were still running. The watcher

  1. waits until the mouse and keyboard were not used for SHUTDOWN_IDLE_SECONDS,
  2. announces the shutdown for SHUTDOWN_WAIT_SECONDS; using the computer goes back to 1,
  3. shuts down.

It gives up SHUTDOWN_STOP_BEFORE_SECONDS before the next scheduled run, or when a newer pipeline
run has started (that one has its own watcher), and it does not shut down while a newer resume
run is busy. Setting AUTO_SHUTDOWN = False also stops a watcher that is already waiting.

Log: orchestration/shutdown.txt in the folder of the run. Not a .log, so that the waiting time
is not counted by shared/run_report.py.
"""
import ctypes
import importlib
import logging
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from shared import config

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetTickCount.restype = ctypes.c_uint32
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.FindWindowW.restype = ctypes.c_void_p
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]

TITLE = "DataGuida pipeline - tắt máy"
# Seconds Windows waits before shutting down
SHUTDOWN_DELAY_SECONDS = 60
# A newer run counts as busy if one of its logs was written this recently
BUSY_SECONDS = 15 * 60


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


def stop_time(now: datetime) -> datetime:
    """SHUTDOWN_STOP_BEFORE_SECONDS before the next scheduled run."""
    starts = []
    for text in config.PIPELINE_START_TIMES:
        hour, minute = map(int, text.split(":"))
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        starts.append(start if start > now else start + timedelta(days=1))
    return min(starts) - timedelta(seconds=config.SHUTDOWN_STOP_BEFORE_SECONDS)


def newer_run(run_dir: Path) -> str:
    """"pipeline" if a full pipeline run started after run_dir, "busy" if another newer run
    (resume.py) is still writing logs, otherwise ""."""
    busy = ""
    for other in run_dir.parent.parent.glob("20??-??-??/??-??-??"):
        if (other.parent.name, other.name) <= (run_dir.parent.name, run_dir.name):
            continue
        log_file = other / "orchestration" / "orchestration.log"
        if log_file.exists() and "ENTERED MAIN ORCHESTRATOR" in log_file.read_text(encoding="utf-8", errors="replace"):
            return "pipeline"
        written = [f.stat().st_mtime for f in other.rglob("*") if f.is_file()]
        if written and time.time() - max(written) < BUSY_SECONDS:
            busy = "busy"
    return busy


def wait_until_free(run_dir: Path, log) -> str:
    """Wait until the computer may be shut down. Returns "" then, or the reason why it must stay on."""
    stop_at = stop_time(datetime.now())
    last_note = ""
    while True:
        importlib.reload(config)
        if not config.AUTO_SHUTDOWN:
            return "AUTO_SHUTDOWN is False"
        newer = newer_run(run_dir)
        if newer == "pipeline":
            return "a newer pipeline run has started"

        idle = idle_seconds()
        missing = max(config.SHUTDOWN_IDLE_SECONDS - idle, 0)
        if not newer and not missing:
            # also true right after the computer was asleep past the next scheduled run
            if last_note and datetime.now() > stop_at:
                return "too close to the next scheduled run"
            log.info(f"Computer not used for {idle / 60:.0f} minutes, announcing the shutdown")
            if nobody_answers(config.SHUTDOWN_WAIT_SECONDS):
                if not newer_run(run_dir):
                    return ""
            else:
                log.info("Shutdown cancelled by the user")
            last_note = "announced"
            continue

        if datetime.now() + timedelta(seconds=missing + config.SHUTDOWN_WAIT_SECONDS) > stop_at:
            return "still in use, too close to the next scheduled run"
        note = "Another run is still busy" if newer else "Computer in use"
        if note != last_note:
            log.info(f"{note} (last used {idle:.0f}s ago), waiting until it is free, at most until {stop_at:%H:%M}")
            last_note = note
        time.sleep(min(max(missing, 5), 60))


def shut_down() -> None:
    """Schedule the Windows shutdown."""
    # /s: shut down, /t: after this many seconds, /f: force running applications to close, /c: message
    command = ["shutdown.exe", "/s", "/t", str(SHUTDOWN_DELAY_SECONDS), "/f",
               "/c", "Data job market flow completed. To cancel: shutdown /a"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"Failed to schedule shutdown: {result.stderr.strip()}")


def watch(run_dir: Path) -> None:
    log = logging.getLogger("shutdown")
    log.setLevel(logging.INFO)
    handler = logging.FileHandler(run_dir / "orchestration" / "shutdown.txt", encoding="utf-8")
    handler.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] -> %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)
    try:
        reason = wait_until_free(run_dir, log)
        if reason:
            log.info(f"No shutdown: {reason}")
        else:
            shut_down()
            log.info(f"Computer will shut down in {SHUTDOWN_DELAY_SECONDS} seconds")
    except Exception as e:
        # never shut down without knowing that nobody is there
        log.error(f"No shutdown. Error: {e}")


def start_watcher(run_dir: Path) -> int:
    """Start watch() in a process of its own that outlives the pipeline. Returns its process id."""
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), str(run_dir)],
        cwd=ROOT, creationflags=flags, close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).pid


if __name__ == "__main__":
    watch(Path(sys.argv[1]))
