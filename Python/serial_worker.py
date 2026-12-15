"""Serial I/O worker; all Tk widget updates stay on the GUI thread."""

from dataclasses import dataclass
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from queue import Empty, Full, Queue, SimpleQueue
from threading import Event, Thread
import time

from uart_communication import normalize_port, receive_lines
from mcu_calibration import CHANNELS, MAX_REFERENCE_MG
from payment import EVENT_ID, PaymentRequest
from shelf_baseline import ShelfRequest, _valid_token


@dataclass(frozen=True)
class SerialEvent:
    session_id: int
    kind: str
    text: str
    captured_at: float
    wall_time: str
    pc_time: str = ""
    port: str = ""


class SerialSession:
    def __init__(self, session_id: int, port_name: str, *,
                 event_sink: Callable[[SerialEvent], None] | None = None) -> None:
        self.session_id = session_id
        self.event_sink = event_sink
        self.port_name = normalize_port(port_name)
        self.stop_event = Event()
        self.control: SimpleQueue[SerialEvent] = SimpleQueue()
        self.data: Queue[SerialEvent] = Queue(maxsize=512)
        self.outgoing: Queue[bytes] = Queue(maxsize=4)
        self.dropped_events = 0
        self.thread: Thread | None = None

    def _event(self, kind: str, text: str) -> SerialEvent:
        now = datetime.now(timezone(timedelta(hours=9), "KST"))
        return SerialEvent(self.session_id, kind, text, time.monotonic(),
                           now.strftime("%H:%M:%S.%f")[:-3],
                           now.isoformat(timespec="milliseconds"), self.port_name)

    def _capture(self, event: SerialEvent) -> None:
        if self.event_sink is not None:
            self.event_sink(event)

    def _publish_control(self, kind: str, text: str) -> None:
        event = self._event(kind, text)
        self._capture(event)
        self.control.put(event)

    def _publish(self, kind: str, text: str) -> None:
        event = self._event(kind, text)
        self._capture(event)
        try:
            self.data.put_nowait(event)
        except Full:
            # Preserve recent readings; do not block serial I/O behind the screen.
            try:
                self.data.get_nowait()
            except Empty:
                pass
            self.dropped_events += 1
            self.data.put_nowait(event)

    @property
    def is_alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self) -> None:
        if self.thread is not None:
            raise RuntimeError("Create a new SerialSession to reconnect.")
        self.thread = Thread(target=self._run, name=f"STM32-{self.port_name}", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def send_calibration(self, action: str, mg: int | None = None, *, channel: int = 1) -> None:
        if type(channel) is not int or channel not in CHANNELS:
            raise ValueError("잘못된 보정 채널입니다.")
        if action == "SPAN" and type(mg) is int and 0 < mg <= MAX_REFERENCE_MG:
            packet = f"CAL,{channel},SPAN,{mg}\n"
        elif action in ("ZERO", "CHECK", "CANCEL") and mg is None:
            packet = f"CAL,{channel},{action}\n"
        else:
            raise ValueError("잘못된 보정 명령입니다.")
        self._queue_packet(packet)

    def send_baseline(self, request: ShelfRequest) -> None:
        self._queue_packet(request.command() + "\n")

    def send_payment(self, request: PaymentRequest) -> None:
        self._queue_packet(request.command() + "\n")

    def check_payment(self, request: PaymentRequest) -> None:
        self._queue_packet(request.command(check=True) + "\n")

    def clear_alarm(self, event_id: str, request: ShelfRequest) -> None:
        if not EVENT_ID.fullmatch(event_id):
            raise ValueError("경보 사건 번호가 잘못됐습니다.")
        self._queue_packet(f"CLEAR,{request.channel},{event_id},{request.token},{request.quantity}\n")

    def restock(self, previous_token: str, request: ShelfRequest) -> None:
        if not _valid_token(previous_token):
            raise ValueError("이전 진열 기준 식별자가 잘못됐습니다.")
        self._queue_packet(f"RESTOCK,{request.channel},{previous_token},{request.token},{request.quantity}\n")

    def _queue_packet(self, packet: str) -> None:
        if not self.is_alive or self.stop_event.is_set():
            raise RuntimeError("COM 포트가 열려 있지 않습니다.")
        try:
            self.outgoing.put_nowait(packet.encode("ascii"))
        except Full as exc:
            raise RuntimeError("전송 대기열이 가득 찼습니다.") from exc

    def _run(self) -> None:
        try:
            receive_lines(
                self.port_name,
                lambda line: self._publish("line", line),
                lambda message: self._publish("warning", message),
                send_ping=True,
                stop_event=self.stop_event,
                on_open=lambda: self._publish_control("opened", self.port_name),
                on_ping_sent=lambda: self._capture(self._event("ping_sent", "PING")),
                outgoing=self.outgoing,
            )
        except Exception as exc:
            self._publish_control("error", str(exc))
        finally:
            self._publish_control("closed", "")
