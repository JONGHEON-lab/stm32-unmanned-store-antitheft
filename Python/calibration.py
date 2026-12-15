"""Session-only CH1 zero/span calibration using an explicitly provisional mass."""

from dataclasses import dataclass, field
import math
from statistics import fmean
from uuid import uuid4

from hx711_monitor import RAW_MAX, RAW_MIN, RawSample

SAMPLE_COUNT = 5
SETTLE_SECONDS = 2.0
CAPTURE_TIMEOUT_SECONDS = 15.0
MAX_SAMPLE_AGE_SECONDS = 5.0
NOMINAL_IPHONE_12_PRO_G = 189.0  # Apple US/UK nominal spec; not a measured mass.


@dataclass(frozen=True)
class CalibrationOutcome:
    kind: str
    message: str
    details: dict = field(default_factory=dict)


@dataclass
class Capture:
    mode: str
    started_at: float
    reference_g: float = 0.0
    samples: list[tuple[float, int]] = field(default_factory=list)


class Calibration:
    def __init__(self) -> None:
        self.zero_raw: float | None = None
        self.zero_spread = 0.0
        self.span_raw: float | None = None
        self.counts_per_g: float | None = None
        self.reference_g: float | None = None
        self.calibration_id = ""
        self.capture: Capture | None = None
        self.completed_samples = 0
        self.last_message = "빈 판 영점 측정부터 진행하세요."

    @property
    def ready(self) -> bool:
        return self.zero_raw is not None and self.counts_per_g is not None

    def metadata(self) -> dict:
        return {"channel": 1, "zero_raw": self.zero_raw, "zero_spread": self.zero_spread,
                "span_raw": self.span_raw, "counts_per_g": self.counts_per_g,
                "reference_g": self.reference_g, "calibration_id": self.calibration_id,
                "quality": "provisional", "location": "PC", "samples": SAMPLE_COUNT}

    def reset(self, reason: str = "연결이 바뀌어 영점·임시 보정을 초기화했습니다.") -> CalibrationOutcome | None:
        had_data = self.zero_raw is not None or self.capture is not None or self.ready
        self.__init__()
        self.last_message = reason
        return CalibrationOutcome("CAL_RESET", reason) if had_data else None

    def begin_zero(self, now: float) -> CalibrationOutcome:
        self.reset()
        self.capture = Capture("zero", now)
        self.last_message = "빈 판을 유지하고 손을 떼세요. 2초 후 5회 측정합니다."
        return CalibrationOutcome("ZERO_START", self.last_message)

    def begin_span(self, reference_g: float, now: float) -> CalibrationOutcome:
        if self.zero_raw is None:
            raise ValueError("먼저 빈 판 영점을 측정하세요.")
        if not math.isfinite(reference_g) or not 0 < reference_g <= 5000:
            raise ValueError("기준 질량은 0보다 크고 5000g 이하의 유한한 숫자로 입력하세요.")
        self.counts_per_g = self.span_raw = self.reference_g = None
        self.calibration_id = ""
        self.capture = Capture("span", now, reference_g)
        self.completed_samples = 0
        self.last_message = "기준 물건을 올리고 손을 떼세요. 2초 후 5회 측정합니다."
        return CalibrationOutcome("SPAN_START", self.last_message, {"reference_g": reference_g, "quality": "provisional"})

    def cancel(self, reason: str, *, kind="CAL_ERROR") -> CalibrationOutcome | None:
        if self.capture is None:
            return None
        self.capture = None
        self.completed_samples = 0
        self.counts_per_g = self.span_raw = self.reference_g = None
        self.calibration_id = ""
        self.last_message = reason
        return CalibrationOutcome(kind, reason)

    def check_timeout(self, now: float) -> CalibrationOutcome | None:
        if self.capture is not None and now - self.capture.started_at >= CAPTURE_TIMEOUT_SECONDS:
            return self.cancel("측정 시간이 초과되었습니다. RAW 수신을 확인하고 다시 측정하세요.")
        return None

    def feed(self, sample: RawSample, captured_at: float, now: float) -> CalibrationOutcome | None:
        capture = self.capture
        if capture is None or sample.channel != 1 or captured_at < capture.started_at:
            return None
        timed_out = self.check_timeout(now)
        if timed_out:
            return timed_out
        if not sample.read_ok or sample.raw is None:
            return self.cancel("센서 읽기에 실패해 측정을 중지했습니다.")
        if now - captured_at >= MAX_SAMPLE_AGE_SECONDS or captured_at > now + 0.1:
            return self.cancel("오래되었거나 잘못된 시각의 RAW는 보정에 사용할 수 없습니다.")
        if sample.raw in (RAW_MIN, RAW_MAX):
            return self.cancel("ADC 한계값이 수신됐습니다. 배선·하중을 확인하세요.")
        if captured_at < capture.started_at + SETTLE_SECONDS:
            return None
        if capture.samples and captured_at <= capture.samples[-1][0]:
            return None
        capture.samples.append((captured_at, sample.raw))
        if len(capture.samples) < SAMPLE_COUNT:
            return None
        values = [raw for _, raw in capture.samples]
        average, spread = fmean(values), float(max(values) - min(values))
        if capture.mode == "zero":
            self.zero_raw, self.zero_spread = average, spread
            self.capture = None
            self.completed_samples = SAMPLE_COUNT
            self.last_message = f"영점 측정 완료 · RAW 평균 {average:.1f} · 범위 {spread:.0f} counts"
            return CalibrationOutcome("ZERO_READY", self.last_message, self.metadata())
        assert self.zero_raw is not None
        delta = average - self.zero_raw
        # Prototype signal/noise guard; this is not an accuracy specification.
        minimum_delta = max(32.0, 5.0 * max(self.zero_spread, spread))
        if abs(delta) <= minimum_delta:
            return self.cancel("영점과 기준 물건의 RAW 차이가 부족하거나 흔들림이 큽니다. 고정·하중 변화를 확인하세요.")
        scale = delta / capture.reference_g
        if not math.isfinite(scale) or scale == 0:
            return self.cancel("환산 계수를 계산할 수 없습니다. 기준 질량을 확인하세요.")
        self.span_raw, self.reference_g = average, capture.reference_g
        self.counts_per_g = scale
        self.calibration_id = uuid4().hex
        self.capture = None
        self.completed_samples = SAMPLE_COUNT
        self.last_message = "임시 보정 계산 완료 · 다른 기준 무게로 정확도를 검증해야 합니다."
        return CalibrationOutcome("CAL_READY", self.last_message, self.metadata())

    def estimated_g(self, raw: int | None) -> float | None:
        if raw is None or raw in (RAW_MIN, RAW_MAX) or not self.ready:
            return None
        assert self.zero_raw is not None and self.counts_per_g is not None
        return (raw - self.zero_raw) / self.counts_per_g

    def progress_text(self, now: float) -> str:
        if self.capture is None:
            return self.last_message
        remaining = self.capture.started_at + SETTLE_SECONDS - now
        if remaining > 0:
            return f"손을 떼고 기다리세요 · {math.ceil(remaining)}초 후 측정 시작"
        return f"측정 중 {len(self.capture.samples)}/{SAMPLE_COUNT}회 · 판을 건드리지 마세요"
