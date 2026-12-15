"""Asynchronous inspection CSV recorder. Not a theft/payment event ledger."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING
from uuid import uuid4

from hx711_monitor import parse_raw_packet
from payment import AlarmNotice, PaymentCheck, PaymentState, parse_payment
from csv_weight import WeightEnricher, WEIGHT_FIELDS
from stock import StockMovement, parse_stock

if TYPE_CHECKING:
    from serial_worker import SerialEvent

KST = timezone(timedelta(hours=9), "KST")
FIELDS = ("pc_time", "event_type", "recording_id", "connection_id", "port",
          "channel", "raw", "read_ok", "message") + WEIGHT_FIELDS


def pc_time() -> str:
    return datetime.now(KST).isoformat(timespec="milliseconds")


def safe_message(message: str) -> str:
    # Quoting alone does not prevent spreadsheet formula interpretation.
    return "'" + message if message.lstrip().startswith(("=", "+", "-", "@")) else message


@dataclass(frozen=True)
class RecorderStatus:
    phase: str
    path: Path | None
    rows: int
    error: str
    accepting: bool
    alive: bool


class CsvRecorder:
    def __init__(self, *, queue_size: int = 4096) -> None:
        if queue_size < 1:
            raise ValueError("CSV queue size must be positive.")
        self._lock = Lock()
        self._queue_size = queue_size
        self._queue: Queue[dict] = Queue(maxsize=queue_size)
        self._stop = Event()
        self._thread: Thread | None = None
        self._phase = "idle"
        self._path: Path | None = None
        self._rows = 0
        self._error = ""
        self._accepting = False
        self._recording_id = ""
        self._stop_reason = "user_stop"
        self._weights = WeightEnricher()

    def status(self) -> RecorderStatus:
        with self._lock:
            return RecorderStatus(self._phase, self._path, self._rows, self._error,
                                  self._accepting, self._thread is not None and self._thread.is_alive())

    def _new_path(self, directory: Path) -> Path:
        stamp = datetime.now(KST).strftime("%Y%m%d_%H%M%S_%f")
        return directory / f"inspection_{stamp}_{self._recording_id[:6]}.csv"

    def start(self, directory: Path, *, connection_id: int = 0, port: str = "") -> Path:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("CSV recording is already active or still finishing.")
            self._recording_id = uuid4().hex
            self._path = self._new_path(Path(directory).resolve())
            self._queue = Queue(maxsize=self._queue_size)
            self._stop = Event()
            self._rows, self._error = 0, ""
            self._phase, self._accepting = "opening", True
            self._stop_reason = "user_stop"
            self._weights = WeightEnricher()
            self._queue.put_nowait(self._row("CSV_START", connection_id, port,
                                           message="검사 기록 시작"))
            self._thread = Thread(target=self._run, name="STM32-CSV", daemon=True)
            self._thread.start()
            return self._path

    def stop(self, reason: str = "user_stop") -> None:
        with self._lock:
            if self._accepting:
                self._accepting = False
                self._stop_reason = reason
                if not self._error:
                    self._phase = "stopping"
                self._stop.set()

    def _row(self, event_type: str, connection_id: int = 0, port: str = "", *,
             when: str = "", channel="", raw="", read_ok="", message: str = "") -> dict:
        return dict(zip(FIELDS, (when or pc_time(), event_type, self._recording_id,
                                connection_id or "", port, channel, raw, read_ok,
                                safe_message(message), "", "", "")))

    def _submit(self, row: dict) -> None:
        with self._lock:
            if not self._accepting:
                return
            if row["recording_id"] != self._recording_id:
                return
            try:
                self._queue.put_nowait(self._weights.enrich(row))
            except Full:
                self._accepting = False
                self._error = "CSV 저장 대기열이 가득 차 기록을 중지했습니다. 파일은 불완전할 수 있습니다."
                self._stop_reason = "queue_overflow_incomplete"
                self._phase = "error"
                self._stop.set()

    def note(self, event_type: str, message: str = "", *, connection_id: int = 0,
             port: str = "") -> None:
        with self._lock:
            if not self._accepting:
                return
            recording_id = self._recording_id
        row = self._row(event_type, connection_id, port, message=message)
        row["recording_id"] = recording_id
        self._submit(row)

    def capture(self, event: SerialEvent) -> None:
        """Called before the bounded display queue; no Tk or file I/O here."""
        with self._lock:
            if not self._accepting:
                return
            recording_id = self._recording_id
        event_type = {"opened": "PORT_OPEN", "closed": "PORT_CLOSED", "error": "SERIAL_ERROR",
                      "warning": "RX_WARNING", "ping_sent": "PING_SENT"}.get(event.kind, "RX_OTHER")
        values = {}
        if event.kind == "line":
            try:
                sample = parse_raw_packet(event.text)
            except ValueError:
                event_type = "INVALID_RAW"
            else:
                if sample is not None:
                    event_type = "RAW"
                    values = {"channel": sample.channel,
                              "raw": sample.raw if sample.read_ok else "",
                              "read_ok": int(sample.read_ok)}
                elif event.text == "PONG":
                    event_type = "PONG"
                elif event.text == "UART_TEST,STM32F103RB":
                    event_type = "UART_TEST"
                elif event.text.startswith("WEIGHT,"):
                    event_type = "WEIGHT"
                elif event.text.startswith("FILTER,"):
                    event_type = "FILTER"
                elif event.text.startswith(("STOCK,", "STOCK_EVT,")):
                    try:
                        stock = parse_stock(event.text)
                    except ValueError:
                        event_type = "INVALID_STOCK"
                    else:
                        event_type = stock.direction if isinstance(stock, StockMovement) else "STOCK_STATE"
                        values = {"channel": stock.channel}
                elif event.text.startswith("CAL,"):
                    event_type = "MCU_CAL"
                elif event.text.startswith(("STATE,", "ACK,", "PAY_ERR,", "ALARM,", "TX_STATUS,")):
                    try:
                        payment = parse_payment(event.text)
                    except ValueError:
                        event_type = "INVALID_PAYMENT"
                    else:
                        if isinstance(payment, PaymentState):
                            event_type = "PAY_STATE"
                            values = {"channel": payment.channel}
                        elif isinstance(payment, AlarmNotice):
                            event_type = "ALARM"
                            values = {"channel": payment.channel}
                        elif isinstance(payment, PaymentCheck):
                            event_type = "PAY_CHECK_STATUS"
                        else:
                            event_type = "PAY_REJECT" if payment.error else "PAY_ACK"
                elif event.text.startswith("ERR,"):
                    event_type = "MCU_ERROR"
        row = self._row(event_type, event.session_id, event.port,
                        when=event.pc_time, message=event.text, **values)
        row["recording_id"] = recording_id
        self._submit(row)

    def _open_file(self, path: Path):
        return path.open("x", encoding="utf-8-sig", newline="")

    def _run(self) -> None:
        path = self._path
        assert path is not None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._open_file(path) as stream:
                writer = csv.DictWriter(stream, fieldnames=FIELDS)
                writer.writeheader()
                stream.flush()
                with self._lock:
                    if self._accepting:
                        self._phase = "recording"
                while True:
                    try:
                        row = self._queue.get(timeout=0.1)
                    except Empty:
                        if self._stop.is_set():
                            break
                        continue
                    writer.writerow(row)
                    stream.flush()
                    with self._lock:
                        self._rows += 1
                writer.writerow(self._row("CSV_STOP", message=self._stop_reason))
                stream.flush()
                os.fsync(stream.fileno())
                with self._lock:
                    self._rows += 1
        except Exception as exc:
            with self._lock:
                self._error = f"CSV 저장 실패: {exc}"
                self._phase = "error"
                self._accepting = False
                self._stop.set()
        else:
            with self._lock:
                self._phase = "error" if self._error else "stopped"
                self._accepting = False
