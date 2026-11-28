"""Asynchronous, bounded prediction logging.

Requests put rows on a bounded in-memory queue; one background thread writes them in
batches. If the database is slow or down, the queue fills and further rows are dropped
(counted in modelhub_prediction_logs_dropped_total) instead of tying up request threads
or growing memory without bound. Logging is best-effort by design.
"""

from __future__ import annotations

import logging
import queue
import threading

from modelhub.db import Database, PredictionLog
from modelhub.serving import metrics as M

log = logging.getLogger(__name__)
_STOP = object()


class PredictionLogWriter:
    def __init__(self, db: Database, maxsize: int = 1000, batch_size: int = 100) -> None:
        self.db = db
        self.batch_size = batch_size
        self._q: queue.Queue[object] = queue.Queue(maxsize=maxsize)
        self._thread: threading.Thread | None = None

    def write_now(self, row: PredictionLog) -> None:
        """Serverless mode: no background thread survives the response, so write inline.
        Still best-effort: a failed write is counted and dropped, never surfaced."""
        try:
            with self.db.session() as s:
                s.add(row)
        except Exception:
            M.PREDICTION_LOGS_DROPPED.labels("write_failed").inc()
            log.exception("dropped a prediction log row")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="prediction-log", daemon=True)
        self._thread.start()

    def submit(self, row: PredictionLog) -> None:
        try:
            self._q.put_nowait(row)
        except queue.Full:
            M.PREDICTION_LOGS_DROPPED.labels("queue_full").inc()

    def flush(self, timeout: float = 5.0) -> None:
        """Block until everything queued so far is written (used by tests and shutdown)."""
        done = threading.Event()
        self._q.put(done, timeout=timeout)
        done.wait(timeout)

    def stop(self, timeout: float = 5.0) -> None:
        if self._thread is None:
            return
        self._q.put(_STOP, timeout=timeout)
        self._thread.join(timeout)
        self._thread = None

    def _run(self) -> None:
        while True:
            item = self._q.get()
            batch: list[PredictionLog] = []
            markers: list[threading.Event] = []
            stop = False
            while True:
                if item is _STOP:
                    stop = True
                elif isinstance(item, threading.Event):
                    markers.append(item)
                elif isinstance(item, PredictionLog):
                    batch.append(item)
                if stop or len(batch) >= self.batch_size:
                    break
                try:
                    item = self._q.get_nowait()
                except queue.Empty:
                    break
            if batch:
                try:
                    with self.db.session() as s:
                        s.add_all(batch)
                except Exception:
                    M.PREDICTION_LOGS_DROPPED.labels("write_failed").inc(len(batch))
                    log.exception("dropped %d prediction log rows", len(batch))
            for m in markers:
                m.set()
            if stop:
                return
