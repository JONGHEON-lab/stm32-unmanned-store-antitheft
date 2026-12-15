"""MCU journal recovery status; independent from payment approval."""

RECOVERY_TEXT = {
    "READY": "",
    "RECOUNT": "재부팅 기록 복구 · 현재 수량 확인 필요. 정산·재고에서 실제 수량을 입력하세요. 미정산 경보는 경보·반품 확인, 미정산이 없으면 재입고를 사용하세요.",
    "STORAGE": "STM32 사건 저장 오류 · 신규 결제와 재고 변경이 중단됐습니다. 기록을 보존하고 재연결하세요. 반복되면 Flash 점검이 필요합니다.",
}


def parse_recovery(line: str) -> tuple[int, str]:
    fields = line.split(",")
    if (len(fields) != 3 or fields[0] != "RECOVERY" or fields[1] not in ("1", "2", "3")
            or fields[2] not in RECOVERY_TEXT):
        raise ValueError("Invalid MCU recovery frame")
    return int(fields[1]), fields[2]
