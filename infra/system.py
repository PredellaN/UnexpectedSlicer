from subprocess import Popen
import queue
import threading
from typing import IO


class _PipeDrainer:
    def __init__(self, proc: Popen[str]) -> None:
        self.stdout_q: queue.Queue[str] = queue.Queue()
        self.stderr_q: queue.Queue[str] = queue.Queue()
        self._threads: list[threading.Thread] = []
        for stream, q in ((proc.stdout, self.stdout_q), (proc.stderr, self.stderr_q)):
            if stream is not None:
                t = threading.Thread(target=self._drain, args=(stream, q), daemon=True)
                t.start()
                self._threads.append(t)

    @staticmethod
    def _drain(stream: IO[str], q: queue.Queue[str]) -> None:
        try:
            for line in iter(stream.readline, ""):
                q.put(line)
        except ValueError:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def is_finished(self) -> bool:
        return not any(t.is_alive() for t in self._threads)

    def finish(self) -> None:
        for t in self._threads:
            t.join(timeout=1.0)

    @staticmethod
    def _pop_all(q: queue.Queue[str]) -> str:
        chunks: list[str] = []
        while True:
            try:
                chunks.append(q.get_nowait())
            except queue.Empty:
                break
        return "".join(chunks)

    def read_available(self) -> tuple[str, str]:
        return self._pop_all(self.stdout_q), self._pop_all(self.stderr_q)


class ProcessReader:
    _drainers: dict[int, _PipeDrainer] = {}

    @classmethod
    def read(cls, proc: Popen[str], wait: float = 0.2) -> tuple[str, str, float | None]:
        key = id(proc)
        drainer = cls._drainers.get(key)
        if drainer is None:
            drainer = _PipeDrainer(proc)
            cls._drainers[key] = drainer

        if proc.poll() is None or not drainer.is_finished():
            stdout, stderr = drainer.read_available()
            return stdout, stderr, wait

        drainer.finish()
        stdout, stderr = drainer.read_available()
        cls._drainers.pop(key, None)
        return stdout, stderr, None