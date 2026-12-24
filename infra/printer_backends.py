from __future__ import annotations
from functools import wraps
import io
import threading
import uuid
from typing import Any, BinaryIO, Callable, Optional, Protocol
from urllib.parse import quote

def with_api_state(api_state: str) -> Callable[..., Any]:
    def decorator(func: Callable[..., Any]) -> Any:
        @wraps(func)
        def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
            self._set_api_state(api_state, None)
            try:
                return func(self, *args, **kwargs)
            finally:
                self._set_api_state(None, None)
        return wrapped
    return decorator

class _ProgressReader:
    def __init__(self, file_obj: BinaryIO, total_size: int, on_progress: Callable[[int, int], None]):
        self._file = file_obj
        self._total = total_size
        self._read = 0
        self._on_progress = on_progress
        self._last_pct = -1

    def read(self, size: int = -1) -> bytes:
        chunk = self._file.read(size)
        if chunk:
            self._read += len(chunk)
            if self._total > 0:
                pct = min(100, int(self._read * 100 / self._total))
                if pct != self._last_pct:
                    self._last_pct = pct
                    self._on_progress(self._read, self._total)
        return chunk

    def __len__(self) -> int:
        return self._total

    def seek(self, offset: int, whence: int = 0) -> int:
        pos = self._file.seek(offset, whence)
        self._read = pos
        return pos

    def tell(self) -> int:
        return self._file.tell()

class _MultipartUploadStream:
    """Streaming multipart/form-data body with Content-Length and upload progress."""

    def __init__(
        self,
        fields: dict[str, str],
        field_name: str,
        filename: str,
        file_path: Path,
        content_type: str,
        on_progress: Callable[[int, int], None],
    ):
        self.boundary = uuid.uuid4().hex
        self._file_size = file_path.stat().st_size
        self._file = open(file_path, "rb")
        self._on_progress = on_progress
        self._sent = 0
        self._last_pct = -1

        safe_name = filename.replace('"', '\\"')
        header_parts: list[bytes] = []
        for key, value in fields.items():
            header_parts.append(
                f"--{self.boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{value}\r\n".encode("utf-8")
            )
        header_parts.append(
            f"--{self.boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        self._header = io.BytesIO(b"".join(header_parts))
        self._trailer = io.BytesIO(f"\r\n--{self.boundary}--\r\n".encode("utf-8"))
        self._total_len = len(self._header.getvalue()) + self._file_size + len(self._trailer.getvalue())
        self._stage = 0

    @property
    def content_type(self) -> str:
        return f"multipart/form-data; boundary={self.boundary}"

    def __len__(self) -> int:
        return self._total_len

    def read(self, size: int | None = -1) -> bytes:
        if size == 0:
            return b""
        read_all = size is None or size < 0
        remaining = -1 if read_all else size
        out = bytearray()

        while read_all or remaining > 0:
            if self._stage == 0:
                chunk = self._header.read(remaining)
                if not chunk:
                    self._stage = 1
                    continue
            elif self._stage == 1:
                chunk = self._file.read(remaining)
                if chunk:
                    self._sent += len(chunk)
                    if self._file_size > 0:
                        pct = min(100, int(self._sent * 100 / self._file_size))
                        if pct != self._last_pct:
                            self._last_pct = pct
                            self._on_progress(self._sent, self._file_size)
                else:
                    self._stage = 2
                    continue
            elif self._stage == 2:
                chunk = self._trailer.read(remaining)
                if not chunk:
                    self._stage = 3
                    break
            else:
                break

            out.extend(chunk)
            if not read_all:
                remaining -= len(chunk)

        return bytes(out)

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> _MultipartUploadStream:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

from dataclasses import dataclass, field
from pathlib import Path
import requests
import time
import json

@dataclass(frozen=True)
class PrinterStatus:
    progress: float = 0.0
    state: str = "OFFLINE"
    job_name: str = ""
    job_id: str = ""
    nozzle_temperature: float = 0.0
    bed_temperature: float = 0.0
    nozzle_diameter: float = 0.0
    time_elapsed: float | None = None
    time_remaining: float | None = None
    current_layer: int | None = None
    total_layers: int | None = None

class PrinterBackend(Protocol):
    def query_status(self) -> PrinterStatus: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def stop(self) -> None: ...
    def start_print(self, gcode: Path, name: str) -> None: ...

class HttpBackend:
    def __init__(self, host: str, port: int, prefix: str, api_key: Optional[str] = None, timeout: float = 30.0):
        self.host = host
        self.port = port
        self.base = f"http://{host}:{port}{prefix}"
        self.timeout = timeout
        self._thread_local = threading.local()
        self.headers = {}
        self.api_state: str | None = None
        self.api_progress: float | None = None
        if api_key:
            self.headers["X-Api-Key"] = api_key

    def _set_api_state(self, state: str | None, progress: float | None = None) -> None:
        self.api_state = state
        self.api_progress = progress

    def _report_upload_progress(self, sent: int, total: int) -> None:
        pct = min(100, int(sent * 100 / total)) if total > 0 else 0
        self._set_api_state(f"UPLOADING {pct}%", float(pct))

    @property
    def session(self) -> requests.Session:
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._thread_local.session = sess
        return sess

    def _get(self, path: str, **kw) -> requests.Response:
        headers = {**self.headers, **kw.pop('headers', {})}
        return self.session.get(self.base + path, headers=headers, timeout=self.timeout, **kw)

    def _post(self, path: str, **kw) -> requests.Response:
        headers = {**self.headers, **kw.pop('headers', {})}
        return self.session.post(self.base + path, headers=headers, timeout=self.timeout, **kw)

    def _put(self, path: str, **kw) -> requests.Response:
        headers = {**self.headers, **kw.pop('headers', {})}
        return self.session.put(self.base + path, headers=headers, timeout=self.timeout, **kw)

    def _delete(self, path: str, **kw) -> requests.Response:
        headers = {**self.headers, **kw.pop('headers', {})}
        return self.session.delete(self.base + path, headers=headers, timeout=self.timeout, **kw)

    def _json(self, resp, default: dict | None = None, ok=(200, 201, 202, 204)) -> dict:
        if default is None:
            default = {}
        if resp.status_code not in ok:
            resp.raise_for_status()
        if resp.status_code == 204 or not resp.content:
            return default
        return resp.json()

class PrinterHttpBackend(HttpBackend, PrinterBackend):
    pass

class PrusaLinkBackend(PrinterHttpBackend):
    def query_status(self) -> PrinterStatus:
        s = self._get("/api/v1/status").json() or {}
        info = self._get("/api/v1/info").json() or {}
        job = self._json(self._get("/api/v1/job")) or {}
        printer_info = s.get("printer") or {}
        job_info = s.get("job") or {}
        file_info = job.get("file") or {}
        raw_elapsed = job.get("time_printing")
        if raw_elapsed is None:
            raw_elapsed = job_info.get("time_printing")
        raw_remaining = job.get("time_remaining")
        if raw_remaining is None:
            raw_remaining = job_info.get("time_remaining")

        return PrinterStatus(
            progress=float(job.get("progress", 0.0) or 0.0),
            state=str(printer_info.get("state", "OFFLINE")),
            job_name=str(file_info.get("display_name", "")),
            job_id=str(job_info.get("id", "")),
            nozzle_temperature=float(printer_info.get("temp_nozzle", 0) or 0),
            bed_temperature=float(printer_info.get("temp_bed", 0) or 0),
            nozzle_diameter=float(info.get('nozzle_diameter', 0.0) or 0.0),
            time_elapsed=float(raw_elapsed) if raw_elapsed is not None else None,
            time_remaining=float(raw_remaining) if raw_remaining is not None else None,
        )

    @with_api_state('PAUSING')
    def pause(self) -> None:
        jid = self.query_status().job_id
        if not jid: raise RuntimeError("No job to pause")
        self._put(f"/api/v1/job/{jid}/pause").raise_for_status()

    @with_api_state('RESUMING')
    def resume(self) -> None:
        jid = self.query_status().job_id
        if not jid: raise RuntimeError("No job to resume")
        self._put(f"/api/v1/job/{jid}/resume").raise_for_status()

    @with_api_state('STOPPING')
    def stop(self) -> None:
        jid = self.query_status().job_id
        if not jid: raise RuntimeError("No job to stop")
        self._delete(f"/api/v1/job/{jid}").raise_for_status()

    @with_api_state("PREPARING")
    def start_print(self, gcode: Path, name: str) -> None:
        self._set_api_state("PREPARING")
        storage = self._get("/api/v1/storage").json()
        writables = [s for s in storage.get("storage_list", []) if s.get("available") and not s.get("read_only")]
        if not writables:
            raise RuntimeError("No writable storage")

        path = writables[0]["path"].lstrip("/")
        file_size = gcode.stat().st_size

        encoded_name = quote(name, safe="")
        self._set_api_state("UPLOADING 0%", 0.0)
        with open(gcode, "rb") as f:
            reader = _ProgressReader(f, file_size, self._report_upload_progress)
            self._put(
                f"/api/v1/files/{path}/{encoded_name}",
                headers={
                    "Overwrite": "?1",
                    "Print-After-Upload": "?1",
                    "Content-Type": "text/x.gcode" if Path(name).suffix == ".gcode" else "application/octet-stream",
                    "Content-Length": str(file_size),
                },
                data=reader,
            ).raise_for_status()

        # This block will ensure a start on mk3s printers, which don't seem to respond to Print-After-Upload
        # wait until /transfer is gone (204)
        self._set_api_state("VERIFYING")
        for _ in range(int(self.timeout)):
            r = self._get("/api/v1/transfer")
            if r.status_code == 204: break
            time.sleep(1)
        else: raise TimeoutError("Transfer timed out")

        # verify remote metadata size matches
        for _ in range(int(self.timeout)):
            r = self._get(f"/api/v1/files/{path}/{encoded_name}", headers={"Accept": "application/json"})
            if r.status_code == 200 and (r.json().get("size") == file_size): break
            time.sleep(1)
        else: raise TimeoutError("Remote file size did not match expected size")

        self._set_api_state("STARTING")
        self._post(f"/api/v1/files/{path}/{encoded_name}").raise_for_status()

class CrealityBackend(PrinterHttpBackend):
    STATUS_EP = "/protocal.csp?fname=Info&opt=main&function=get"
    STORAGE_PATH = "/mmcblk0p1/creality/gztemp/"
    STORAGE_PATH_PRINT = "/media/mmcblk0p1/creality/gztemp/"

    def query_status(self) -> PrinterStatus:
        r = self._get(self.STATUS_EP)
        r.raise_for_status()
        d = r.json()

        # Map numeric state to string
        state_id = str(d.get("state", "-1"))
        state: str = (
            "OFFLINE" if state_id == "-1" else
            "PAUSED"  if state_id == "5"  else
            "IDLE"    if state_id in {"0", "3", "4"} else
            "PRINTING" if state_id == "1" else
            "FINISHED" if state_id == "2" else
            "UNKNOWN"
        )

        # Defensive casting
        def f(x, default=0.0):
            try:
                return float(x)
            except Exception:
                return default

        def s(x, default=""):
            return str(x) if x is not None else default

        def f_opt(x) -> float | None:
            if x is None or x == "":
                return None
            try:
                return float(x)
            except Exception:
                return None

        def i_opt(x) -> int | None:
            if x is None or x == "":
                return None
            try:
                return int(x)
            except Exception:
                return None

        return PrinterStatus(
            progress=round(f(d.get("printProgress"), 0.0), 1),
            state=state,
            job_name=s(d.get("print")),
            job_id="",  # Not exposed by this API
            nozzle_temperature=f(d.get("nozzleTemp"), 0.0),
            bed_temperature=f(d.get("bedTemp"), 0.0),
            time_elapsed=f_opt(d.get("printJobTime")),
            time_remaining=f_opt(d.get("printLeftTime")),
            current_layer=i_opt(d.get("curLayer") if "curLayer" in d else d.get("layer")),
            total_layers=i_opt(d.get("totalLayer")),
        )

    @with_api_state('PAUSING')
    def pause(self) -> None:
        r = self._get("/protocal.csp?fname=net&opt=iot_conf&function=set&pause=1")
        r.raise_for_status()

    @with_api_state('RESUMING')
    def resume(self) -> None:
        r = self._get("/protocal.csp?fname=net&opt=iot_conf&function=set&pause=0")
        r.raise_for_status()

    @with_api_state('STOPPING')
    def stop(self) -> None:
        r = self._get("/protocal.csp?fname=net&opt=iot_conf&function=set&stop=1")
        r.raise_for_status()

    @with_api_state('PREPARING')
    def start_print(self, gcode: Path, name: str) -> None:
        from ..infra.ftp import ftp_upload, ftp_wipe, ftp_get_filesize

        file_size = gcode.stat().st_size

        # Clean target dir and upload
        self._set_api_state("PREPARING")
        ftp_wipe(self.host, self.STORAGE_PATH, timeout=int(self.timeout))
        self._set_api_state("UPLOADING 0%", 0.0)
        ftp_upload(
            self.host,
            gcode,
            self.STORAGE_PATH,
            filename=name,
            overwrite=True,
            timeout=self.timeout,
            on_progress=self._report_upload_progress,
        )

        self._set_api_state("VERIFYING")
        for _ in range(10):
            print(_)
            uploaded_size = ftp_get_filesize(self.host, storage_path=self.STORAGE_PATH, filename=name, timeout=self.timeout)
            if uploaded_size == file_size:
                break
            time.sleep(2)
        else:
            raise TimeoutError("Uploaded file did not reach expected size on printer")
        
        # Trigger print
        self._set_api_state("STARTING")
        ep = (
            "/protocal.csp?fname=net&opt=iot_conf&function=set"
            f"&print={self.STORAGE_PATH_PRINT}{quote(name, safe='')}"
        )
        r = self._get(ep)
        r.raise_for_status()

class MoonrakerBackend(PrinterHttpBackend):
    def query_status(self) -> PrinterStatus:
        url = f"{self.base}/printer/objects/query?webhooks&virtual_sdcard&print_stats"
        r = self.session.get(url, headers=self.headers, timeout=self.timeout)
        r.raise_for_status()
        data = r.json().get("result", {}).get("status", {})

        sd = data.get("virtual_sdcard", {}) or {}
        ps = data.get("print_stats", {}) or {}

        state = str(ps.get("state", "OFFLINE")).upper()
        if state == "STANDBY":
            state = "IDLE"

        progress = 0.0
        try:
            progress = float(sd.get("progress", 0.0)) * 100.0
        except Exception:
            pass

        file_path = sd.get("file_path", "") or ps.get("filename", "") or ""
        print_duration = ps.get("print_duration")
        time_elapsed: float | None = float(print_duration) if print_duration is not None else None
        time_remaining: float | None = None
        if time_elapsed is not None and time_elapsed > 0 and 0.0 < progress < 100.0 and state in ("PRINTING", "PAUSED"):
            time_remaining = time_elapsed * (100.0 - progress) / progress

        info = ps.get("info") or {}
        current_layer = info.get("current_layer")
        total_layers = info.get("total_layer")

        return PrinterStatus(
            progress=round(progress, 1),
            state=state,
            job_name=str(file_path),
            job_id="",
            nozzle_temperature=0.0,
            bed_temperature=0.0,
            time_elapsed=time_elapsed,
            time_remaining=time_remaining,
            current_layer=int(current_layer) if current_layer is not None else None,
            total_layers=int(total_layers) if total_layers is not None else None,
        )

    @with_api_state('PAUSING')
    def pause(self) -> None:
        url = f"{self.base}/printer/print/pause"
        r = self.session.post(url, headers=self.headers, timeout=self.timeout)
        r.raise_for_status()

    @with_api_state('RESUMING')
    def resume(self) -> None:
        url = f"{self.base}/printer/print/resume"
        r = self.session.post(url, headers=self.headers, timeout=self.timeout)
        r.raise_for_status()

    @with_api_state('STOPPING')
    def stop(self) -> None:
        url = f"{self.base}/printer/print/cancel"
        r = self.session.post(url, headers=self.headers, timeout=self.timeout)
        r.raise_for_status()

    @with_api_state('PREPARING')
    def start_print(self, gcode: Path, name: str) -> None:
        import hashlib

        self._set_api_state("PREPARING")
        expected_size = gcode.stat().st_size
        h = hashlib.sha256()
        with open(gcode, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        checksum = h.hexdigest()

        upload_url = f"{self.base}/server/files/upload"
        upload_timeout = max(3600.0, (expected_size / 20000.0))

        for _ in range(3):
            self._set_api_state("UPLOADING 0%", 0.0)
            with _MultipartUploadStream(
                fields={"print": "False", "checksum": checksum},
                field_name="file",
                filename=name,
                file_path=gcode,
                content_type="application/octet-stream",
                on_progress=self._report_upload_progress,
            ) as stream:
                headers = {
                    **self.headers,
                    "Content-Type": stream.content_type,
                    "Content-Length": str(len(stream)),
                }
                r = self.session.post(upload_url, headers=headers, data=stream, timeout=upload_timeout)

            if r.status_code == 422:
                continue
            r.raise_for_status()

            self._set_api_state("VERIFYING")
            file_info_url = f'{self.base}/server/files/metadata?filename={quote(name, safe="")}'
            r2 = self.session.get(file_info_url, headers=self.headers, timeout=60.0)
            r2.raise_for_status()
            uploaded_size = r2.json()['result']['size']
            if uploaded_size != expected_size:
                continue

            break
        else:
            raise RuntimeError("Upload verification failed")

        self._set_api_state("STARTING")
        start_url = f"{self.base}/printer/print/start"
        payload = {"filename": name}
        r2 = self.session.post(start_url, headers=self.headers, json=payload, timeout=self.timeout)
        r2.raise_for_status()

@dataclass
class ManagedPrinter:
    name: str
    backend: PrinterHttpBackend
    status: PrinterStatus = field(default_factory=PrinterStatus)
    last_error: str | None = None
    last_command_time: str | None = None
    last_command_response: str = ""

    def query_status(self):
        self.status = self.backend.query_status()