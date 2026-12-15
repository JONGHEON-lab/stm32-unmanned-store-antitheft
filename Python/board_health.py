"""STM32 reset diagnostics. These packets do not approve payments."""

from dataclasses import dataclass
import re

RESET_BITS = ((0x20000000, "WATCHDOG"), (0x40000000, "WINDOW"), (0x80000000, "LOWPOWER"),
              (0x10000000, "SOFTWARE"), (0x08000000, "POWER"), (0x04000000, "PIN"))
RESET_MASK = sum(bit for bit, _ in RESET_BITS)
CAUSE_TEXT = {"WATCHDOG": "Watchdog 자동 재시작", "WINDOW": "윈도 Watchdog 재시작",
              "LOWPOWER": "저전력 관련 재시작", "SOFTWARE": "소프트웨어 재시작",
              "POWER": "전원 인가", "PIN": "리셋 핀", "OTHER": "원인 미확인"}


@dataclass(frozen=True)
class SystemStatus:
    cause: str
    uptime_ms: int
    reset_flags: int

    def restarted_after(self, previous: "SystemStatus") -> bool:
        # A normal 32-bit tick wrap advances by a small positive serial distance.
        return (self.reset_flags != previous.reset_flags
                or ((self.uptime_ms - previous.uptime_ms) & 0xFFFFFFFF) >= 0x80000000)


def parse_system(line: str) -> SystemStatus:
    fields = line.split(",")
    if (len(fields) != 4 or fields[0] != "SYSTEM" or fields[1] not in CAUSE_TEXT
            or re.fullmatch(r"[0-9]{1,10}", fields[2]) is None
            or re.fullmatch(r"[0-9a-f]{8}", fields[3]) is None):
        raise ValueError("Invalid MCU system frame")
    uptime, flags = int(fields[2]), int(fields[3], 16)
    cause = next((cause for bit, cause in RESET_BITS if flags & bit), "OTHER")
    if uptime > 0xFFFFFFFF or flags & ~RESET_MASK or cause != fields[1]:
        raise ValueError("Invalid MCU reset flags or uptime")
    return SystemStatus(cause, uptime, flags)
