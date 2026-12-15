"""Controls for calibrating one STM32 load-cell channel."""

import time
import tkinter as tk
from tkinter import ttk

from mcu_calibration import SAMPLE_COUNT


class CalibrationDialog:
    def __init__(self, owner, channel: int) -> None:
        self.owner = owner
        self.channel = channel
        title = f"STM32 CH{channel} 영점·기준 보정"
        self.window = tk.Toplevel(owner.root)
        self.window.title(title)
        self.window.geometry("640x700")
        self.window.minsize(620, 670)
        self.window.configure(bg="#F3F6FA")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        frame = tk.Frame(self.window, bg="white", padx=22, pady=18)
        frame.pack(fill="both", expand=True, padx=12, pady=12)
        frame.columnconfigure(0, weight=1)
        ttk.Label(frame, text=title, font=("맑은 고딕", 16, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        tk.Label(frame, text="저장 보정은 빈 판 확인 후 사용합니다. 1번 영점을 다시 측정하면 2번 기준 물건 보정까지 완료해야 합니다.", bg="white",
                 fg="#475467", wraplength=510, justify="left").grid(row=1, column=0, columnspan=2, sticky="w", pady=(10, 12))
        self.check_button = ttk.Button(frame, text="빈 판으로 저장 보정 확인",
                                       command=lambda: owner.check_saved_calibration(channel))
        self.check_button.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        self.zero_button = ttk.Button(frame, text="1. 빈 판 영점 측정", command=lambda: owner.begin_zero(channel))
        self.zero_button.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        tk.Label(frame, text="기준 질량 (g)", bg="white").grid(row=4, column=0, sticky="w")
        self.mass = tk.StringVar()
        self.mass_entry = ttk.Entry(frame, textvariable=self.mass, width=14)
        self.mass_entry.grid(row=4, column=1, sticky="e")
        tk.Label(frame, text="실제 무게를 알고 있는 물건의 g 값을 입력하세요.",
                 bg="white", fg="#B54708", wraplength=510, justify="left").grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 10))
        self.span_button = ttk.Button(frame, text="2. 기준 물건으로 보정", command=self.begin_span)
        self.span_button.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        self.progress = ttk.Progressbar(frame, maximum=SAMPLE_COUNT)
        self.progress.grid(row=7, column=0, columnspan=2, sticky="ew")
        self.status = tk.Label(frame, bg="white", fg="#1764D8", justify="left", anchor="w", wraplength=510)
        self.status.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(10, 8))
        self.details = tk.Label(frame, bg="white", fg="#475467", justify="left", anchor="w", wraplength=510)
        self.details.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        tk.Label(frame, text="각 단계: 2초 대기 후 STM32가 유효 RAW 5회 측정\n측정 중 판과 물건에서 손을 떼세요.\n새 기준 보정 완료 시 STM32에 자동 저장됩니다.", bg="white",
                 fg="#667085", justify="left", wraplength=510).grid(row=10, column=0, columnspan=2, sticky="w")
        self.cancel_button = ttk.Button(frame, text="측정 취소", command=lambda: owner.cancel_calibration(channel))
        self.cancel_button.grid(row=11, column=0, sticky="w", pady=(14, 0))
        ttk.Button(frame, text="닫기", command=self.close).grid(row=11, column=1, sticky="e", pady=(14, 0))
        self.refresh()

    def begin_span(self) -> None:
        self.owner.begin_span(self.channel, self.mass.get())

    def refresh(self) -> None:
        calibration = self.owner.calibrations[self.channel]
        now = time.monotonic()
        supported = calibration.supported(now)
        state = calibration.status
        busy = bool(calibration.pending) or calibration.capturing
        can_start = self.owner.can_calibrate(now, self.channel) and not busy
        self.check_button.configure(state="normal" if can_start and state.phase == "RESTORED" else "disabled")
        self.zero_button.configure(state="normal" if can_start else "disabled")
        self.span_button.configure(state="normal" if can_start and state.phase in ("ZERO_READY", "READY") else "disabled")
        self.mass_entry.configure(state="disabled" if busy else "normal")
        can_cancel = self.owner.state.phase == "connected" and calibration.can_cancel
        self.cancel_button.configure(state="normal" if can_cancel else "disabled")
        self.progress["value"] = state.count if supported else 0
        if calibration.pending:
            message = "STM32 보정 명령 응답 대기 중…"
        elif not supported:
            message = "STM32 보정 상태 수신 대기 · 연결과 펌웨어 버전을 확인하세요."
        elif calibration.capturing:
            step = {"ZERO": "영점", "SPAN": "기준", "CHECK": "빈 판 확인"}[state.phase]
            message = f"STM32 {step} 측정 중 · {state.count}/{SAMPLE_COUNT}회"
        else:
            message = calibration.notice or {
                "IDLE": "빈 판 영점부터 측정하세요.",
                "ZERO_READY": "영점 완료 · 기준 물건을 올리고 g 값을 입력하세요.",
                "READY": "STM32 환산 중 · 별도 하중으로 정확도를 확인하세요.",
                "RESTORED": "저장 보정을 불러왔습니다. 판을 비우고 빈 판 확인을 누르세요.",
            }[state.phase]
        self.status.configure(text=message)
        zero = "미측정" if state.zero_sum is None else f"{state.zero_sum / SAMPLE_COUNT:.2f} counts"
        ref = "미입력" if state.reference_mg is None else f"{state.reference_mg / 1000:g} g"
        self.details.configure(text=f"영점 RAW: {zero}\n기준 질량: {ref}\n환산 위치: STM32")

    def close(self) -> None:
        self.owner.cancel_calibration(self.channel)
        self.owner.calibration_dialog = None
        self.window.destroy()
