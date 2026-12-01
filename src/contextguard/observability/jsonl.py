"""Append and validate UTF-8 JSON Lines events."""

from collections.abc import Iterator
from pathlib import Path
from threading import Lock

from contextguard.contracts import BackendError, TraceEvent


class JSONLTraceRecorder:
    """Share one instance for threads writing to the same run file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = Lock()

    def record(self, event: TraceEvent) -> None:
        line = event.model_dump_json() + "\n"
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(line)
        except (OSError, UnicodeError):
            raise BackendError("unable to append trace event") from None

    def read(self) -> Iterator[TraceEvent]:
        """Read stored events. Missing files are empty; corrupt lines raise BackendError."""
        try:
            stream = self.path.open("rb")
        except FileNotFoundError:
            return
        except OSError:
            raise BackendError("unable to open trace") from None
        try:
            with stream:
                for number, line in enumerate(stream, start=1):
                    try:
                        if not line.endswith(b"\n"):
                            raise ValueError("incomplete line")
                        yield TraceEvent.model_validate_json(line)
                    except ValueError:
                        raise BackendError(f"invalid trace event at line {number}") from None
        except OSError:
            raise BackendError("unable to read trace") from None
