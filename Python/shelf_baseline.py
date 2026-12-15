"""UART protocol and records for setting a shelf's initial inventory."""

from dataclasses import dataclass
import re

from mcu_calibration import CHANNELS, MAX_REFERENCE_MG

MAX_QUANTITY = 999
BASE_ERRORS = {
    "STORAGE": "STM32 기준 저장 결과를 확인하지 못했습니다. 재연결 후 보드 기록을 확인하세요.",
    "BASIS": "재입고 중 진열 기준이 바뀌었습니다. 보드의 최신 상태를 확인하세요.",
    "NO_ALARM": "해제할 경보·결제 상품 반환 상태가 없거나 확인 사건이 바뀌었습니다.",
    "PAY_OPEN": "미정산 또는 확인 중인 상품이 있어 진열 기준을 바꿀 수 없습니다.",
    "FORMAT": "보드가 수량 또는 개당 무게 형식을 거부했습니다.",
    "LINK": "STM32와의 양방향 연결을 먼저 확인하세요.",
    "TOKEN": "요청이 중복됐습니다. 다시 저장하세요.",
    "NO_STABLE": "해당 판의 안정값이 잡힌 뒤 다시 저장하세요.",
    "RANGE": "수량과 개당 무게로 계산한 총무게가 5000g을 초과합니다.",
    "COUNT": "실제 안정 무게가 입력 수량과 맞지 않습니다. 상품 개수와 개당 무게를 확인하세요.",
}


def parse_quantity(text: str) -> int:
    text = text.strip()
    if not re.fullmatch(r"[0-9]{1,3}", text):
        raise ValueError("초기 수량은 0~999 사이의 정수로 입력하세요.")
    return int(text)


def _valid_token(token: str) -> bool:
    return re.fullmatch(r"[0-9a-f]{16}", token) is not None


@dataclass(frozen=True)
class ShelfRequest:
    channel: int
    token: str
    quantity: int
    unit_mg: int

    def __post_init__(self) -> None:
        if (type(self.channel) is not int or self.channel not in CHANNELS
                or not _valid_token(self.token)
                or type(self.quantity) is not int or not 0 <= self.quantity <= MAX_QUANTITY
                or type(self.unit_mg) is not int or not 0 < self.unit_mg <= MAX_REFERENCE_MG):
            raise ValueError("진열 기준 요청의 값이 잘못됐습니다.")
        if self.quantity * self.unit_mg > MAX_REFERENCE_MG:
            raise ValueError(BASE_ERRORS["RANGE"])

    def command(self) -> str:
        return f"BASE,{self.channel},SET,{self.token},{self.quantity},{self.unit_mg}"

    @property
    def expected_mg(self) -> int:
        return self.quantity * self.unit_mg

    @property
    def tolerance_mg(self) -> int:
        return min(max(5000, self.expected_mg // 10), (self.unit_mg - 1) // 2)


@dataclass(frozen=True)
class ShelfActive:
    request: ShelfRequest
    total_mg: int

    def __post_init__(self) -> None:
        expected = self.request.expected_mg
        tolerance = self.request.tolerance_mg
        if not -MAX_REFERENCE_MG <= self.total_mg <= MAX_REFERENCE_MG or abs(self.total_mg - expected) > tolerance:
            raise ValueError(
                f"등록 개당 {self.request.unit_mg / 1000:.3f}g × {self.request.quantity}개 = "
                f"예상 {expected / 1000:.3f}g, 현재 안정값 {self.total_mg / 1000:.3f}g입니다. "
                f"허용 오차는 ±{tolerance / 1000:.3f}g입니다. "
                "한 개만 올려 상품의 개당 무게를 확인하세요.")


@dataclass(frozen=True)
class ShelfError:
    token: str
    reason: str


@dataclass(frozen=True)
class ShelfRecord:
    request: ShelfRequest
    barcode: str
    total_mg: int | None = None

    def matches(self, active: ShelfActive) -> bool:
        return self.request == active.request and (self.total_mg is None or self.total_mg == active.total_mg)


def parse_baseline(line: str) -> tuple[int, ShelfActive | ShelfError | None]:
    fields = line.split(",")
    if len(fields) < 3 or fields[0] != "BASE" or fields[1] not in ("1", "2", "3"):
        raise ValueError("잘못된 BASE 패킷입니다.")
    channel = int(fields[1])
    kind = fields[2]
    if kind == "NONE" and len(fields) == 3:
        return channel, None
    if kind == "ERR" and len(fields) == 5 and _valid_token(fields[3]) and fields[4] in BASE_ERRORS:
        return channel, ShelfError(fields[3], fields[4])
    if (kind == "ACTIVE" and len(fields) == 7 and re.fullmatch(r"[0-9]{1,3}", fields[4])
            and re.fullmatch(r"[0-9]{1,7}", fields[5]) and re.fullmatch(r"-?[0-9]{1,7}", fields[6])):
        request = ShelfRequest(channel, fields[3], int(fields[4]), int(fields[5]))
        return channel, ShelfActive(request, int(fields[6]))
    raise ValueError("잘못된 BASE 상태 또는 값입니다.")
