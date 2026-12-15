"""Parse diagnostic HX711 RAW packets. No calibration or weight conversion."""

from dataclasses import dataclass
import re

RAW_MIN = -(1 << 23)
RAW_MAX = (1 << 23) - 1


@dataclass(frozen=True)
class RawSample:
    channel: int
    raw: int | None
    read_ok: bool


def parse_raw_packet(line: str) -> RawSample | None:
    """Return None for other messages; reject malformed RAW packets.

    Diagnostic wire format: RAW,channel,signed_raw,read_ok followed by LF.
    read_ok=0 requires a zero placeholder on the wire and yields raw=None.
    read_ok only indicates that the firmware's read function returned success.
    """
    fields = line.split(",")
    if fields[0] != "RAW":
        return None
    if len(fields) != 4:
        raise ValueError("RAW packet must contain exactly four fields.")
    _, channel_text, raw_text, ok_text = fields
    if channel_text not in ("1", "2", "3"):
        raise ValueError("RAW channel must be 1, 2 or 3.")
    if not re.fullmatch(r"-?[0-9]+", raw_text):
        raise ValueError("RAW value must be a signed decimal integer.")
    raw = int(raw_text)
    if not RAW_MIN <= raw <= RAW_MAX:
        raise ValueError("RAW value is outside signed 24-bit range.")
    if ok_text not in ("0", "1"):
        raise ValueError("RAW read_ok must be 0 or 1.")
    if ok_text == "0" and raw != 0:
        raise ValueError("Failed RAW reads must use a zero placeholder.")
    return RawSample(int(channel_text), raw if ok_text == "1" else None, ok_text == "1")
