"""Record STM32 weights and support enrichment of older PC-calibrated logs.

Shared by the live recorder and historical CSV conversion. No sensor, Tk, or file I/O.
The caller serializes enrich() calls (CsvRecorder uses its submission lock).
"""

from dataclasses import dataclass
import json
import math

from hx711_monitor import RAW_MAX, RAW_MIN
from mcu_calibration import packet_channel, parse_stability, parse_weight

WEIGHT_FIELDS = ("estimated_g", "calibration_id", "calibration_quality")
RESET_EVENTS = frozenset({"PORT_OPEN", "PORT_CLOSED", "SERIAL_ERROR",
                          "CONNECT_REQUEST", "DISCONNECT_REQUEST", "APP_CLOSE",
                          "ZERO_START", "SPAN_START", "CAL_RESET", "CAL_CANCEL", "CAL_ERROR"})


@dataclass(frozen=True)
class WeightCalibration:
    zero: float
    counts_per_g: float
    calibration_id: str
    quality: str


class WeightEnricher:
    def __init__(self) -> None:
        self._contexts: dict[tuple[str, str, int], WeightCalibration] = {}

    def enrich(self, row: dict) -> dict:
        result = dict(row)
        result.update(dict.fromkeys(WEIGHT_FIELDS, ""))
        recording = str(row.get("recording_id", ""))
        connection = str(row.get("connection_id", ""))
        kind = row.get("event_type", "")
        if kind == "CSV_START":
            self._contexts.clear()
        elif kind in RESET_EVENTS:
            self._contexts = {key: value for key, value in self._contexts.items()
                              if key[:2] != (recording, connection)}
        elif kind in ("CAL_READY", "CAL_SNAPSHOT"):
            # Drop the previous calibration even when replacement metadata is invalid.
            self._contexts = {key: value for key, value in self._contexts.items()
                              if key[:2] != (recording, connection)}
            try:
                message = row.get("message", "")
                metadata = json.loads(message[message.index("{"):])
                channel = int(metadata["channel"])
                zero = float(metadata["zero_raw"])
                scale = float(metadata["counts_per_g"])
                calibration_id = metadata["calibration_id"]
                quality = metadata.get("quality", "unspecified")
                if (channel not in (1, 2, 3) or not math.isfinite(zero)
                        or not RAW_MIN < zero < RAW_MAX
                        or not math.isfinite(scale) or scale == 0
                        or not isinstance(calibration_id, str) or not calibration_id
                        or not isinstance(quality, str) or not quality):
                    return result
                self._contexts[(recording, connection, channel)] = WeightCalibration(
                    zero, scale, calibration_id, quality)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                pass
        elif kind in ("MCU_CAL", "MCU_CAL_SNAPSHOT", "CAL_REQUEST"):
            try:
                channel = packet_channel(row["message"])
            except (KeyError, ValueError):
                pass
            else:
                if channel is not None:
                    result["channel"] = channel
        elif kind == "FILTER":
            try:
                parse_stability(row["message"])
                result["channel"] = packet_channel(row["message"])
            except (KeyError, ValueError):
                result["event_type"] = "INVALID_FILTER"
        elif kind == "WEIGHT":
            try:
                weight = parse_weight(row["message"])
                channel = packet_channel(row["message"])
            except (KeyError, ValueError):
                result["event_type"] = "INVALID_WEIGHT"
            else:
                result["channel"] = channel
                if weight is not None:
                    id_prefix = "STM32" if channel == 1 else f"STM32-CH{channel}"
                    result.update(raw=weight.raw, read_ok=1,
                                  estimated_g=f"{weight.mg / 1000:.3f}",
                                  calibration_id=f"{id_prefix}-{weight.revision}",
                                  calibration_quality="provisional")
        elif kind == "RAW" and str(row.get("read_ok", "")) == "1":
            try:
                channel = int(row["channel"])
                raw = int(row["raw"])
                calibration = self._contexts[(recording, connection, channel)]
                if not RAW_MIN < raw < RAW_MAX:
                    return result
                weight = (raw - calibration.zero) / calibration.counts_per_g
                if math.isfinite(weight):
                    result.update(estimated_g=format(0.0 if round(weight, 3) == 0 else weight, ".3f"),
                                  calibration_id=calibration.calibration_id,
                                  calibration_quality=calibration.quality)
            except (ValueError, TypeError, KeyError, OverflowError, ZeroDivisionError):
                pass
        return result
