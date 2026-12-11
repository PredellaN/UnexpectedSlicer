from __future__ import annotations
from _thread import LockType
from concurrent.futures import ThreadPoolExecutor, Future
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from typing import Callable, Any

from ..infra.printer_backends import CrealityBackend, MoonrakerBackend, PrinterHttpBackend, PrinterStatus, PrusaLinkBackend  # import your backends

@dataclass
class ManagedPrinter:
    name: str
    backend: PrinterHttpBackend
    status: PrinterStatus = field(default_factory=PrinterStatus)
    last_error: str | None = None
    last_command_time: datetime | None = None
    last_command_response: str = ""

class PrinterController:
    def __init__(self, poll_interval: float = 2.0, max_workers: int = 8) -> None:
        self._poll_interval = poll_interval
        self._exec: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=max_workers)
        self._lock: LockType = Lock()
        self._printers_last_poll: dict[str, float] = {}
        self._in_flight: set[str] = set()
        self._printers: dict[str, ManagedPrinter] = {}

    @property
    def printers(self) -> dict[str, ManagedPrinter]:
        return self._printers 

    def set_printers(self, printers: list[dict[str, Any]]) -> None:
        backend_map = {
            'prusalink': PrusaLinkBackend,
            'creality': CrealityBackend,
            'moonraker': MoonrakerBackend,
        }
        new_printers: dict[str, ManagedPrinter] = {}
        for printer in printers:
            backend_class = backend_map.get(printer.get('host_type', ''))
            if not backend_class:
                continue
            try:
                port = int(printer['port'])
            except (ValueError, TypeError, KeyError):
                continue

            mp = ManagedPrinter(
                name=printer['name'],
                backend=backend_class(
                    host=printer['ip'],
                    port=port,
                    prefix=printer['prefix'],
                    api_key=printer['password'],
                )
            )
            new_printers[mp.name] = mp

        with self._lock:
            self._printers = new_printers
            self._printers_last_poll = {
                k: v for k, v in self._printers_last_poll.items() if k in new_printers
            }

    def add_printer(self, printer: ManagedPrinter) -> None:
        with self._lock:
            self._printers[printer.name] = printer

    def remove_printer(self, name: str) -> None:
        with self._lock:
            self._printers.pop(name, None)
            self._printers_last_poll.pop(name, None)

    def list(self) -> dict[str, ManagedPrinter]:
        with self._lock:
            return dict(self._printers)
            
    def poll(self) -> None:
        now = monotonic()
        keys: list[str] = []
        with self._lock:
            for k, p in self._printers.items():
                if k in self._in_flight: continue
                if k not in self._printers_last_poll: self._printers_last_poll[k] = 0
                if p.status.state == 'OFFLINE':
                    if now - self._printers_last_poll[k] < 60: continue
                else:
                    if now - self._printers_last_poll[k] < self._poll_interval: continue
                keys += [k]
                self._printers_last_poll[k] = now
                self._in_flight.add(k)

        for k in keys:
            self._exec.submit(self._poll_one, k)

    def _poll_one(self, name: str) -> None:
        with self._lock:
            mp = self._printers.get(name)
            if not mp:
                return
            backend = mp.backend

        try:
            status = backend.query_status()
            with self._lock:
                mp = self._printers.get(name)
                if mp:
                    mp.status = status
                    mp.last_error = None
        except Exception as e:
            with self._lock:
                mp = self._printers.get(name)
                if mp:
                    mp.status = PrinterStatus(state="OFFLINE")
                    mp.last_error = str(e)
        finally:
            with self._lock:
                self._in_flight.discard(name)

    def run_command(self, name: str, fn: Callable[[], None]) -> Future[None]:
        mp = self.list().get(name)
        if not mp:
            raise KeyError(f"Unknown printer {name}")

        def _wrapped() -> None:
            try:
                fn()
                with self._lock:
                    mp.last_command_time = datetime.now(timezone.utc)
                    mp.last_command_response = "ok"
            except Exception as e:
                with self._lock:
                    mp.last_command_time = datetime.now(timezone.utc)
                    mp.last_command_response = str(e)
        return self._exec.submit(_wrapped)

    @staticmethod
    def _run_cmd(mp: ManagedPrinter, fn: Callable[[PrinterHttpBackend], None]) -> None:
        fn(mp.backend)

    def shutdown(self) -> None:
        self._exec.shutdown(wait=False)
