"""Display state for the PC monitor; not the store theft/payment state machine."""

from collections import deque
from dataclasses import dataclass, field

from hx711_monitor import RawSample, parse_raw_packet
from uart_communication import TEST_MESSAGE

STALE_SECONDS = 5.0


@dataclass
class MonitorState:
    phase: str = "disconnected"
    port_name: str = ""
    opened_at: float | None = None
    last_line_at: float | None = None
    raw_frames: dict[int, tuple[RawSample, float, str]] = field(default_factory=dict)
    last_pong_at: float | None = None
    frame_count: int = 0
    test_count: int = 0
    pong_count: int = 0
    invalid_count: int = 0
    error_message: str = ""
    histories: dict[int, deque[tuple[float, int | None]]] = field(
        default_factory=lambda: {channel: deque(maxlen=120) for channel in (1, 2, 3)}
    )

    @property
    def history(self) -> deque[tuple[float, int | None]]:
        return self.histories[1]

    @property
    def last_raw_at(self) -> float | None:
        frame = self.raw_frames.get(1)
        return frame[1] if frame else None

    @property
    def last_raw_wall(self) -> str:
        frame = self.raw_frames.get(1)
        return frame[2] if frame else ""

    def begin(self, port_name: str) -> None:
        fresh = MonitorState(phase="connecting", port_name=port_name)
        self.__dict__.update(fresh.__dict__)

    def opened(self, now: float) -> None:
        self.phase = "connected"
        self.opened_at = now

    def closed(self, error: str = "") -> None:
        self.phase = "error" if error else "disconnected"
        self.error_message = error
        # Keep counts/history for review; current values require a live connection.

    def handle_line(self, line: str, now: float, wall: str) -> str:
        """Return a log category; an invalid packet never refreshes RAW freshness."""
        self.frame_count += 1
        self.last_line_at = now
        try:
            sample = parse_raw_packet(line)
        except ValueError:
            self.invalid_count += 1
            return "warning"
        if sample is not None:
            self.raw_frames[sample.channel] = (sample, now, wall)
            self.histories[sample.channel].append((now, sample.raw))
            return "raw" if sample.read_ok else "warning"
        if line == "PONG":
            self.pong_count += 1
            self.last_pong_at = now
            return "pong"
        if line == TEST_MESSAGE:
            self.test_count += 1
            return "test"
        return "warning" if line.startswith("ERR,") else "other"

    def link_status(self, now: float) -> tuple[str, str]:
        if self.phase != "connected":
            return "미연결", "neutral"
        since = self.last_pong_at if self.last_pong_at is not None else self.opened_at
        if since is None or now - since >= STALE_SECONDS:
            return "응답 지연", "warning"
        if self.last_pong_at is None:
            return "PONG 응답 대기", "neutral"
        return "양방향 통신 정상", "good"

    def raw_status(self, now: float, channel: int = 1) -> tuple[str, str]:
        if self.phase != "connected":
            return "연결 대기", "neutral"
        frame = self.raw_frames.get(channel)
        if frame is None:
            return "RAW 수신 대기", "neutral"
        sample, captured_at, _ = frame
        if now - captured_at >= STALE_SECONDS:
            return "RAW 수신 지연", "warning"
        if not sample.read_ok:
            return "센서 읽기 실패", "warning"
        return "RAW 읽기 완료", "good"

    def current_raw(self, now: float, channel: int = 1) -> int | None:
        if self.raw_status(now, channel)[1] != "good":
            return None
        return self.raw_frames[channel][0].raw
