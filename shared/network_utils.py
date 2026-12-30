"""Wait for the database, MinIO or the internet to come back instead of failing at once.

A short network failure used to break every step after it. Each step now waits first, up to
NETWORK_WAIT_SECONDS (shared/config.py). Once a wait has run out, the next steps only check
once until something answers again, so a long failure delays a run by one wait, not one per step.

Nothing here raises: if the wait runs out, the step runs anyway and reports the real error.
"""
import os
import smtplib
import socket
import time

import requests

from shared.config import NETWORK_WAIT_SECONDS

CHECK_EVERY_SECONDS = 15
SEND_ATTEMPTS = 3

_gave_up = False


def wait_for(name: str, check, log) -> bool:
    """Call check() until it no longer raises. False if it still does after NETWORK_WAIT_SECONDS."""
    global _gave_up
    start = time.monotonic()
    warned = False
    while True:
        try:
            check()
        except Exception as e:
            waited = time.monotonic() - start
            if _gave_up or waited >= NETWORK_WAIT_SECONDS:
                _gave_up = True
                log.warning(f"{name} cannot be reached, going on without waiting. Error: {e}")
                return False
            if not warned:
                log.warning(f"{name} cannot be reached, waiting up to {NETWORK_WAIT_SECONDS / 60:g} minutes. Error: {e}")
                warned = True
            time.sleep(CHECK_EVERY_SECONDS)
        else:
            _gave_up = False
            if warned:
                log.info(f"{name} can be reached again after {time.monotonic() - start:.0f}s")
            return True


def _check_port(host: str, port: int) -> None:
    socket.create_connection((host, port), timeout=10).close()


def _check_db() -> None:
    from shared.dedup_utils import connect

    connect().close()


def _check_minio() -> None:
    # a real answer is needed: the local port can be open while the server is not reachable
    requests.get(f"http://{os.environ['MINIO_ENDPOINT']}/minio/health/live", timeout=10)


def wait_for_db(log) -> bool:
    return wait_for("The database", _check_db, log)


def wait_for_minio(log) -> bool:
    return wait_for("MinIO", _check_minio, log)


def is_network_error(error: Exception) -> bool:
    """True if trying again may help: no connection, no DNS answer, a timeout."""
    from google.auth.exceptions import TransportError

    if isinstance(error, TransportError):
        return True
    # these are OSErrors too, but the other side answered, or a local file is missing
    answered = (requests.HTTPError, smtplib.SMTPResponseException, FileNotFoundError, PermissionError)
    return isinstance(error, OSError) and not isinstance(error, answered)


def send(func, name: str, host: str, port: int, log):
    """Run func(), which sends something to host, and try again after a network error."""
    for attempt in range(1, SEND_ATTEMPTS + 1):
        wait_for(name, lambda: _check_port(host, port), log)
        try:
            return func()
        except Exception as e:
            if attempt == SEND_ATTEMPTS or not is_network_error(e):
                raise
            log.warning(f"{name}: network error, trying again in {CHECK_EVERY_SECONDS}s. Error: {e}")
            time.sleep(CHECK_EVERY_SECONDS)
