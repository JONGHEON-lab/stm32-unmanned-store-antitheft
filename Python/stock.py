"""Decode STM32 shelf quantity and movement frames."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class StockSnapshot:
    channel: int
    token: str
    quantity: int
    status: str
    sequence: int


@dataclass(frozen=True)
class StockMovement:
    channel: int
    token: str
    sequence: int
    direction: str
    count: int
    quantity: int


def _number(value: str, maximum: int) -> int:
    if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > maximum:
        raise ValueError("Invalid stock number")
    return int(value)


def parse_stock(line: str) -> StockSnapshot | StockMovement:
    fields = line.split(",")
    if (len(fields) < 3 or fields[1] not in ("1", "2", "3")
            or not re.fullmatch(r"[0-9a-f]{16}", fields[2])):
        raise ValueError("Invalid stock channel or token")
    channel, token = int(fields[1]), fields[2]
    if len(fields) == 6 and fields[0] == "STOCK" and fields[4] in ("OK", "WAIT", "REVIEW"):
        return StockSnapshot(channel, token, _number(fields[3], 999), fields[4],
                             _number(fields[5], 0xFFFFFFFF))
    if len(fields) == 7 and fields[0] == "STOCK_EVT" and fields[4] in ("REMOVE", "RETURN"):
        sequence = _number(fields[3], 0xFFFFFFFF)
        count, quantity = _number(fields[5], 999), _number(fields[6], 999)
        if sequence and count:
            return StockMovement(channel, token, sequence, fields[4], count, quantity)
    raise ValueError("Invalid stock packet")
