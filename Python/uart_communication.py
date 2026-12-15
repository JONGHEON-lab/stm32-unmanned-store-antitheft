"""115200 8N1 receive and optional diagnostic PING/PONG heartbeat."""

from collections.abc import Callable
import re
import time
from queue import Empty, Queue
from threading import Event

import serial
from serial.tools import list_ports

from heartbeat import PingHeartbeat

BAUD_RATE = 115200
BYTESIZE = serial.EIGHTBITS
PARITY = serial.PARITY_NONE
STOPBITS = serial.STOPBITS_ONE
LINE_ENDING = b"\n"
MAX_PACKET_BYTES = 63  # Includes the terminating LF.
TEST_MESSAGE = "UART_TEST,STM32F103RB"


def available_ports() -> list[tuple[str, str]]:
    """List ports without opening a device."""
    return [(port.device, port.description) for port in list_ports.comports()]


def normalize_port(port_name: str) -> str:
    port_name = port_name.strip().upper()
    if not re.fullmatch(r"COM[1-9][0-9]*", port_name):
        raise ValueError("Enter a Windows port name such as COM3.")
    return port_name


class AsciiLineDecoder:
    """Retain partial lines across reads; discard a bad line until its LF."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._discarding = False

    def feed(self, data: bytes) -> tuple[list[str], list[str]]:
        lines: list[str] = []
        errors: list[str] = []
        for byte in data:
            if byte == 10:
                if self._discarding:
                    self._discarding = False
                elif self._buffer:
                    lines.append(self._buffer.decode("ascii"))
                else:
                    errors.append("Empty packet ignored.")
                self._buffer.clear()
                continue
            if self._discarding:
                continue
            if not 32 <= byte <= 126:
                self._buffer.clear()
                self._discarding = True
                errors.append("Non-ASCII/control byte: line discarded until LF.")
            elif len(self._buffer) >= MAX_PACKET_BYTES - 1:
                self._buffer.clear()
                self._discarding = True
                errors.append("Packet exceeds 63 bytes including LF: discarded.")
            else:
                self._buffer.append(byte)
        return lines, errors


def receive_lines(
    port_name: str,
    on_line: Callable[[str], None],
    on_error: Callable[[str], None],
    duration_seconds: float | None = None,
    *,
    send_ping: bool = False,
    stop_event: Event | None = None,
    on_open: Callable[[], None] | None = None,
    on_ping_sent: Callable[[], None] | None = None,
    outgoing: Queue[bytes] | None = None,
) -> int:
    """Receive lines and optionally service heartbeat and queued CH1 commands.

    Serial errors propagate to the caller; disconnects never silently reconnect.
    A read timeout does not terminate or flush an incomplete packet.
    """
    port_name = normalize_port(port_name)
    if duration_seconds is not None and duration_seconds <= 0:
        raise ValueError("Duration must be greater than zero.")
    decoder = AsciiLineDecoder()
    received = 0
    with serial.Serial(
        port=port_name,
        baudrate=BAUD_RATE,
        bytesize=BYTESIZE,
        parity=PARITY,
        stopbits=STOPBITS,
        timeout=0.2,
        write_timeout=0.2,
        xonxoff=False,
        rtscts=False,
        dsrdtr=False,
    ) as port:
        if on_open is not None:
            on_open()
        started = time.monotonic()
        heartbeat = PingHeartbeat(started) if send_ping else None
        while (stop_event is None or not stop_event.is_set()) and (
            duration_seconds is None or time.monotonic() - started < duration_seconds
        ):
            if heartbeat is not None:
                if heartbeat.send_if_due(port, time.monotonic()) and on_ping_sent is not None:
                    on_ping_sent()
            if outgoing is not None:
                try:
                    packet = outgoing.get_nowait()
                except Empty:
                    pass
                else:
                    if port.write(packet) != len(packet):
                        raise OSError("Incomplete calibration command write.")
            data = port.read(min(port.in_waiting or 1, 256))
            lines, errors = decoder.feed(data)
            for error in errors:
                on_error(error)
            for line in lines:
                if heartbeat is not None:
                    heartbeat.observe(line, time.monotonic())
                on_line(line)
                received += 1
            if heartbeat is not None:
                warning = heartbeat.check_timeout(time.monotonic())
                if warning is not None:
                    on_error(warning)
    return received


def check_software_loopback() -> None:
    """Exercise pyserial in software; this does not test STM32 or a USB cable."""
    packet = TEST_MESSAGE.encode("ascii") + LINE_ENDING
    with serial.serial_for_url(
        "loop://",
        baudrate=BAUD_RATE,
        bytesize=BYTESIZE,
        parity=PARITY,
        stopbits=STOPBITS,
        timeout=1,
        write_timeout=1,
    ) as port:
        written = port.write(packet)
        received = port.read_until(LINE_ENDING, size=MAX_PACKET_BYTES)
    if written != len(packet) or received != packet:
        raise RuntimeError("Software serial loopback returned unexpected data")
