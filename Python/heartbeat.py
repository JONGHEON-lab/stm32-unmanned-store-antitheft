"""Diagnostic PING/PONG heartbeat; never sends payment commands."""

from typing import Protocol

PING_PACKET = b"PING\n"
PING_PERIOD_SECONDS = 2.0
PONG_TIMEOUT_SECONDS = 5.0


class ByteWriter(Protocol):
    def write(self, data: bytes) -> int: ...


class PingHeartbeat:
    def __init__(self, started: float) -> None:
        self.next_ping = started
        self.last_pong = started
        self.timeout_reported = False

    def send_if_due(self, writer: ByteWriter, now: float) -> bool:
        if now >= self.next_ping:
            written = writer.write(PING_PACKET)
            if written != len(PING_PACKET):
                raise OSError("Incomplete PING write; connection is not reliable.")
            # Do not send a catch-up burst after pausing the debugger.
            self.next_ping = now + PING_PERIOD_SECONDS
            return True
        return False

    def observe(self, line: str, now: float) -> None:
        if line == "PONG":
            self.last_pong = now
            self.timeout_reported = False

    def check_timeout(self, now: float) -> str | None:
        if now - self.last_pong >= PONG_TIMEOUT_SECONDS and not self.timeout_reported:
            self.timeout_reported = True
            return "No PONG for 5 seconds. Check the new firmware and Debug Resume."
        return None
