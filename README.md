# STM32 무인매장 도난방지 시스템

STM32F103RB 보드와 HX711 로드셀 3채널로 진열대 상품 무게를 감시하고,
PC 관리자 프로그램(Python/Tkinter)에서 결제·재고·경보·사건 이력을 관리하는 무인매장 도난방지 프로젝트입니다.

## 시연영상

[![시연영상 보기](https://img.youtube.com/vi/rpaCVQjjGZE/hqdefault.jpg)](https://youtu.be/rpaCVQjjGZE)

▶ [YouTube에서 시연영상 보기](https://youtu.be/rpaCVQjjGZE)

## 구성

| 폴더 | 내용 |
| --- | --- |
| `Firmware/` | STM32CubeIDE 프로젝트 (`Final_1`): 무게 측정, 채널별 보정, 미정산 타이머, LED·부저 경보, UART 통신 |
| `Python/` | PC 관리자·고객 결제 GUI, UART 통신, 상품·결제·사건 이력 저장(SQLite), USB 카메라 사건 영상 |

## 실행 (PC 프로그램)

```bat
cd Python
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python main.py --gui
```

장비 없이 화면만 보려면 `python main.py --gui --preview`로 실행합니다.
자세한 사용법은 [Python/README.md](Python/README.md)를 참고하세요.

## 펌웨어

`Firmware/Final_1`을 STM32CubeIDE에서 Import → Existing Projects로 열어 빌드·다운로드합니다.
