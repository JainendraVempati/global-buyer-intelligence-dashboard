"""Thread-safe and file-based mutex lock for Windows MS Word COM operations."""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
SCRATCH_DIR = PROJECT_ROOT / "data" / "scratch"
LOCK_FILE = SCRATCH_DIR / ".word_com.lock"

_THREAD_LOCK = threading.Lock()


@contextmanager
def word_com_lock(timeout_seconds: float = 120.0) -> Iterator[None]:
    """Serialize MS Word COM (docx2pdf) calls across threads and processes."""
    with _THREAD_LOCK:
        SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout_seconds
        fd: int | None = None

        while True:
            try:
                fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()}:{time.time()}".encode("ascii"))
                break
            except FileExistsError:
                # Clear stale lock older than timeout_seconds + 30s
                try:
                    age = time.time() - LOCK_FILE.stat().st_mtime
                    if age > timeout_seconds + 30.0:
                        LOCK_FILE.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for MS Word COM lock.")
                time.sleep(0.25)

        com_initialized = False
        try:
            try:
                import pythoncom  # type: ignore[import-not-found]

                pythoncom.CoInitialize()
                com_initialized = True
            except Exception:
                pass
            yield
        finally:
            if com_initialized:
                try:
                    import pythoncom  # type: ignore[import-not-found]

                    pythoncom.CoUninitialize()
                except Exception:
                    pass
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                LOCK_FILE.unlink(missing_ok=True)
            except OSError:
                pass
