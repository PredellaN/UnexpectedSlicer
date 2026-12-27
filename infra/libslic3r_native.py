from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import ctypes
import os
import platform
import queue
import sys
import threading
from typing import Callable


US_OK = 0
US_ERR_INVALID_ARG = 1
US_ERR_FILE_NOT_FOUND = 2
US_ERR_LOAD_FAILED = 3
US_ERR_CONFIG_INVALID = 4
US_ERR_PRINT_EMPTY = 5
US_ERR_CANCELLED = 6
US_ERR_SLICE_FAILED = 7
US_ERR_UNSUPPORTED = 8

US_LOG_INFO = 0
US_LOG_WARNING = 1
US_LOG_ERROR = 2


class LibSlic3rError(RuntimeError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class LibSlic3rCancelled(LibSlic3rError):
    def __init__(self, message: str = "Slicing cancelled."):
        super().__init__(US_ERR_CANCELLED, message)


_PROGRESS_CB = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)
_LOG_CB = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)


class _SliceOptions(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_size_t),
        ("dont_arrange", ctypes.c_int),
        ("cancel_flag", ctypes.POINTER(ctypes.c_int)),
    ]


def _platform_subdir_and_libname() -> tuple[str, str]:
    machine = platform.machine().lower()
    if sys.platform.startswith("linux"):
        return "linux-x64", "libunexpectedslicer_slic3r.so"
    if sys.platform.startswith("darwin"):
        return ("macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"), "libunexpectedslicer_slic3r.dylib"
    if sys.platform.startswith("win"):
        return "windows-x64", "unexpectedslicer_slic3r.dll"
    raise LibSlic3rError(US_ERR_UNSUPPORTED, f"Unsupported platform: {sys.platform} ({machine})")


def find_library_path() -> Path | None:
    env_path = os.environ.get("UNEXPECTEDSLICER_LIBSLIC3R_PATH")
    if env_path:
        p = Path(env_path)
        return p if p.is_file() else None

    addon_root = Path(__file__).resolve().parent.parent
    plat_dir, lib_name = _platform_subdir_and_libname()
    candidates = [
        addon_root / "native" / "bin" / plat_dir / lib_name,
        addon_root / "native" / "bin" / lib_name,
        addon_root / "deps" / "build-bridge" / lib_name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


_lib_lock = threading.Lock()
_cached_lib: ctypes.CDLL | None = None
_cached_lib_path: Path | None = None


def _load_lib() -> ctypes.CDLL:
    global _cached_lib, _cached_lib_path
    with _lib_lock:
        path = find_library_path()
        if path is None:
            plat_dir, lib_name = _platform_subdir_and_libname()
            raise FileNotFoundError(
                f"libslic3r bridge library ({lib_name}) not found for platform '{plat_dir}'. "
                f"Build it with scripts/build_libslic3r.sh or set UNEXPECTEDSLICER_LIBSLIC3R_PATH."
            )
        if _cached_lib is not None and _cached_lib_path == path:
            return _cached_lib

        lib = ctypes.CDLL(str(path))
        lib.us_get_version.argtypes = []
        lib.us_get_version.restype = ctypes.c_char_p

        lib.us_slice_3mf.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.POINTER(_SliceOptions),
            _PROGRESS_CB,
            _LOG_CB,
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.us_slice_3mf.restype = ctypes.c_int

        _cached_lib = lib
        _cached_lib_path = path
        return lib


def is_available() -> bool:
    return find_library_path() is not None


def get_version() -> str | None:
    if not is_available():
        return None
    try:
        raw = _load_lib().us_get_version()
        return raw.decode("utf-8", errors="replace") if raw else None
    except Exception:
        return None


def slice_3mf(
    input_3mf: str | Path,
    output_gcode: str | Path,
    *,
    dont_arrange: bool = True,
    cancel_flag: ctypes.c_int | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
    log_cb: Callable[[int, str], None] | None = None,
) -> None:
    lib = _load_lib()

    c_cancel = ctypes.pointer(cancel_flag) if cancel_flag is not None else ctypes.POINTER(ctypes.c_int)()
    opts = _SliceOptions(
        struct_size=ctypes.sizeof(_SliceOptions),
        dont_arrange=1 if dont_arrange else 0,
        cancel_flag=c_cancel,
    )

    # Keep callback objects alive for the duration of the C call.
    def _on_progress(percent: int, message: bytes | None, _user_data: int | None) -> None:
        if progress_cb is not None:
            progress_cb(percent, message.decode("utf-8", errors="replace") if message else "")

    def _on_log(level: int, message: bytes | None, _user_data: int | None) -> None:
        if log_cb is not None:
            log_cb(level, message.decode("utf-8", errors="replace") if message else "")

    c_progress = _PROGRESS_CB(_on_progress)
    c_log = _LOG_CB(_on_log)
    err_buf = ctypes.create_string_buffer(4096)

    rc = lib.us_slice_3mf(
        os.fsencode(str(input_3mf)),
        os.fsencode(str(output_gcode)),
        ctypes.byref(opts),
        c_progress,
        c_log,
        None,
        err_buf,
        len(err_buf),
    )

    if rc != US_OK:
        msg = err_buf.value.decode("utf-8", errors="replace") or f"libslic3r failed with error code {rc}"
        if rc == US_ERR_CANCELLED:
            raise LibSlic3rCancelled(msg)
        raise LibSlic3rError(rc, msg)


@dataclass
class SliceJob:
    input_3mf: Path
    output_gcode: Path
    dont_arrange: bool = True
    _cancel_flag: ctypes.c_int = field(default_factory=lambda: ctypes.c_int(0))
    _progress_q: queue.Queue[tuple[int, str]] = field(default_factory=queue.Queue)
    _stdout_q: queue.Queue[str] = field(default_factory=queue.Queue)
    _stderr_q: queue.Queue[str] = field(default_factory=queue.Queue)
    _thread: threading.Thread | None = None
    _done: bool = False
    _error: str = ""
    _cancelled: bool = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="UnexpectedSlicer-libslic3r", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._cancel_flag.value = 1

    def _run(self) -> None:
        try:
            slice_3mf(
                self.input_3mf,
                self.output_gcode,
                dont_arrange=self.dont_arrange,
                cancel_flag=self._cancel_flag,
                progress_cb=lambda pct, msg: self._progress_q.put((pct, msg)),
                log_cb=self._on_log,
            )
        except LibSlic3rCancelled as ex:
            self._cancelled = True
            self._error = ex.message
        except Exception as ex:
            self._error = str(ex)
        finally:
            self._done = True

    def _on_log(self, level: int, message: str) -> None:
        line = message if message.endswith("\n") else message + "\n"
        if level >= US_LOG_WARNING:
            self._stderr_q.put(line)
        else:
            self._stdout_q.put(line)

    def poll(self) -> tuple[list[tuple[int, str]], str, str, bool, str, bool]:
        progress_updates: list[tuple[int, str]] = []
        while True:
            try:
                progress_updates.append(self._progress_q.get_nowait())
            except queue.Empty:
                break

        stdout_chunks: list[str] = []
        while True:
            try:
                stdout_chunks.append(self._stdout_q.get_nowait())
            except queue.Empty:
                break

        stderr_chunks: list[str] = []
        while True:
            try:
                stderr_chunks.append(self._stderr_q.get_nowait())
            except queue.Empty:
                break

        return (
            progress_updates,
            "".join(stdout_chunks),
            "".join(stderr_chunks),
            self._done,
            self._error,
            self._cancelled,
        )
