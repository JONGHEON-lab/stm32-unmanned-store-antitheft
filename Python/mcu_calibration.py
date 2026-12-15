"""Per-channel calibration and weight packets. The STM32 owns the measurement."""

from dataclasses import dataclass
import re

from hx711_monitor import RAW_MIN, RAW_MAX

SAMPLE_COUNT = 5
MAX_REFERENCE_MG = 5_000_000
STALE_SECONDS = 5.0
CHANNELS = (1, 2, 3)

ERROR_TEXT = {
    "STORAGE": "STM32 사건 저장 오류로 보정을 중단했습니다. 재연결 후 기록을 확인하세요.",
    "PAY_OPEN": "미정산 또는 확인 중인 상품이 있어 보정을 시작할 수 없습니다.",
    "LINK": "STM32가 PC 연결 끊김을 감지했습니다.",
    "BUSY": "STM32에서 이미 측정 중입니다.",
    "NEED_ZERO": "빈 판 영점을 먼저 측정하세요.",
    "BAD_COMMAND": "STM32가 보정 명령을 거부했습니다.",
    "SENSOR": "센서 읽기에 실패했거나 RAW가 한계값입니다.",
    "TIMEOUT": "STM32 보정 측정 시간이 초과되었습니다.",
    "UNSTABLE": "영점과 기준값의 차이가 작거나 측정 중 흔들림이 컸습니다.",
    "FLASH": "STM32 저장 실패. 기준 보정을 다시 시도하세요.",
    "NO_RESTORE": "확인 대기 중인 저장 보정값이 없습니다.",
    "CHECK_UNSTABLE": "빈 판 값이 흔들립니다. 손을 떼고 확인을 다시 시작하세요.",
    "ZERO_DRIFT": "저장된 영점과 차이가 큽니다. 판이 비어 있으면 영점과 기준을 다시 보정하세요.",
}


def _number(field: str, minimum: int, maximum: int) -> int:
    if not re.fullmatch(r"-?[0-9]{1,10}", field):
        raise ValueError("잘못된 STM32 숫자 필드")
    value = int(field)
    if not minimum <= value <= maximum:
        raise ValueError("STM32 숫자 필드 범위 초과")
    return value


def reference_mg(text: str) -> int:
    grams = text.strip()
    if not re.fullmatch(r"[0-9]{1,4}(\.[0-9]{1,3})?", grams):
        raise ValueError("기준 질량은 g 단위 숫자로, 소수점 아래 3자리까지 입력하세요.")
    whole, _, fraction = grams.partition(".")
    mg = int(whole) * 1000 + int(fraction.ljust(3, "0"))
    if not 0 < mg <= MAX_REFERENCE_MG:
        raise ValueError("기준 질량은 0g 초과, 5000g 이하여야 합니다.")
    return mg


def packet_channel(line: str) -> int | None:
    """Return the channel of a CAL/WEIGHT/FILTER packet."""
    kind, separator, rest = line.partition(",")
    if kind not in ("CAL", "WEIGHT", "FILTER") or not separator:
        return None
    channel, separator, _ = rest.partition(",")
    if channel not in ("1", "2", "3") or not separator:
        raise ValueError("잘못된 STM32 보정 채널")
    return int(channel)


@dataclass(frozen=True)
class WeightFrame:
    raw: int
    mg: int
    revision: int


@dataclass(frozen=True)
class StabilityFrame:
    status: str
    mg: int | None = None


def parse_stability(line: str) -> StabilityFrame:
    parts = line.split(",")
    if len(parts) != 4 or parts[0] != "FILTER" or packet_channel(line) is None:
        raise ValueError("잘못된 FILTER 패킷")
    status, weight = parts[2:]
    if status == "STABLE":
        return StabilityFrame(status, _number(weight, -MAX_REFERENCE_MG, MAX_REFERENCE_MG))
    if status in ("WAIT", "MOVING", "UNCAL", "SENSOR", "RANGE") and weight == "NA":
        return StabilityFrame(status)
    raise ValueError("잘못된 FILTER 상태 또는 무게")


def parse_weight(line: str) -> WeightFrame | None:
    parts = line.split(",")
    if parts[0] != "WEIGHT" or packet_channel(line) is None:
        raise ValueError("잘못된 WEIGHT 패킷")
    if len(parts) == 3 and parts[2] == "NA":
        return None
    if len(parts) != 5:
        raise ValueError("잘못된 WEIGHT 패킷")
    return WeightFrame(_number(parts[2], RAW_MIN + 1, RAW_MAX - 1),
                       _number(parts[3], -(1 << 31), (1 << 31) - 1),
                       _number(parts[4], 1, (1 << 32) - 1))


@dataclass(frozen=True)
class CalibrationStatus:
    phase: str
    count: int = 0
    revision: int = 0
    zero_sum: int | None = None
    span_sum: int | None = None
    reference_mg: int | None = None


def parse_status(line: str) -> CalibrationStatus:
    parts = line.split(",")
    if parts[0] != "CAL" or packet_channel(line) is None:
        raise ValueError("잘못된 CAL 패킷")
    phase = parts[2]
    if phase in ("IDLE", "CANCELLED") and len(parts) == 3:
        return CalibrationStatus(phase)
    if phase in ("ZERO", "SPAN", "CHECK") and len(parts) == 4:
        return CalibrationStatus(phase, _number(parts[3], 0, SAMPLE_COUNT - 1))
    low, high = (RAW_MIN + 1) * SAMPLE_COUNT, (RAW_MAX - 1) * SAMPLE_COUNT
    if phase == "ZERO_READY" and len(parts) == 4:
        return CalibrationStatus(phase, SAMPLE_COUNT, zero_sum=_number(parts[3], low, high))
    if phase in ("READY", "RESTORED") and len(parts) == 7:
        revision = _number(parts[3], 1, (1 << 32) - 1)
        zero = _number(parts[4], low, high)
        span = _number(parts[5], low, high)
        if span == zero:
            raise ValueError("영점과 기준값이 같은 CAL 패킷")
        return CalibrationStatus(phase, SAMPLE_COUNT, revision, zero, span,
                                 _number(parts[6], 1, MAX_REFERENCE_MG))
    if phase == "ERROR" and len(parts) == 4 and parts[3] in ERROR_TEXT:
        return CalibrationStatus("ERROR")
    raise ValueError("잘못된 CAL 상태")


class CalibrationView:
    def __init__(self, channel: int = 1) -> None:
        self.channel = channel
        self.status = CalibrationStatus("IDLE")
        self.status_line = ""
        self.status_at: float | None = None
        self.weight: WeightFrame | None = None
        self.weight_at = 0.0
        self.stability: StabilityFrame | None = None
        self.stability_at = 0.0
        self.pending = ""
        self.deadline = 0.0
        self.notice = ""

    def supported(self, now: float) -> bool:
        return self.status_at is not None and now - self.status_at < STALE_SECONDS

    @property
    def capturing(self) -> bool:
        return self.status.phase in ("ZERO", "SPAN", "CHECK")

    @property
    def can_cancel(self) -> bool:
        return self.pending != "CANCEL" and (self.capturing or self.pending in ("ZERO", "SPAN", "CHECK"))

    def sent(self, action: str, now: float) -> None:
        self.pending, self.deadline = action, now + 3.0
        self.notice = ""
        self.weight = None
        self.stability = None

    def check_timeout(self, now: float) -> None:
        if self.pending and now >= self.deadline:
            self.pending = ""
            self.notice = "STM32 보정 명령 응답을 받지 못했습니다. 현재 상태를 확인하세요."

    def observe(self, line: str, now: float) -> None:
        if packet_channel(line) != self.channel:
            return
        if line.startswith("CAL,"):
            status = parse_status(line)
            if status.phase in ("ERROR", "CANCELLED"):
                self.pending = ""
                self.weight = None
                self.stability = None
                self.notice = ("STM32 보정 측정을 취소했습니다." if status.phase == "CANCELLED"
                               else ERROR_TEXT[line.rsplit(",", 1)[1]])
                return
            if status.phase == self.pending:
                self.pending = ""
            if status.phase != "READY" or status != self.status:
                self.weight = None
                self.stability = None
            self.status, self.status_line, self.status_at = status, line, now
        elif line.startswith("WEIGHT,"):
            self.weight = parse_weight(line)
            self.weight_at = now
            if self.weight is None:
                self.stability = None
        elif line.startswith("FILTER,"):
            self.stability = parse_stability(line)
            self.stability_at = now

    def current_stability(self, now: float) -> StabilityFrame | None:
        if self.pending or self.stability is None or now - self.stability_at >= STALE_SECONDS:
            return None
        if self.stability.mg is not None and self.current_g(now) is None:
            return None
        return self.stability

    def current_g(self, now: float) -> float | None:
        if (not self.pending and self.supported(now) and self.weight is not None
                and self.status.phase == "READY" and self.status.revision == self.weight.revision
                and now - self.weight_at < STALE_SECONDS):
            return self.weight.mg / 1000
        return None
