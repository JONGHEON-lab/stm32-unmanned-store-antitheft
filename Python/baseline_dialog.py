"""Set and inspect the initial shelf quantity and its actual baseline weight."""

import sqlite3
import time
import tkinter as tk
from tkinter import ttk

from mcu_calibration import CHANNELS
from product_store import grams_text
from shelf_baseline import ShelfRequest, parse_quantity


class BaselineDialog:
    def __init__(self, owner) -> None:
        self.owner = owner
        self.window = tk.Toplevel(owner.root)
        self.window.title("진열 기준 설정")
        self.window.minsize(560, 390)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(self.window, padding=22)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text="진열 기준 설정", font=("맑은 고딕", 16, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        ttk.Label(frame, text="진열대").grid(row=1, column=0, sticky="w", padx=(0, 14))
        self.shelf = ttk.Combobox(frame, state="readonly", width=12,
                                  values=tuple(f"CH{ch}" for ch in CHANNELS))
        self.shelf.current(0)
        self.shelf.grid(row=1, column=1, sticky="w", pady=4)
        self.shelf.bind("<<ComboboxSelected>>", self.load_shelf)
        self.product = ttk.Label(frame, wraplength=475, justify="left")
        self.product.grid(row=2, column=0, columnspan=2, sticky="w", pady=6)
        ttk.Label(frame, text="초기 수량 (개)").grid(row=3, column=0, sticky="w", padx=(0, 14))
        self.quantity = tk.StringVar(self.window)
        ttk.Entry(frame, textvariable=self.quantity, width=12).grid(row=3, column=1, sticky="w", pady=5)
        self.measured = ttk.Label(frame)
        self.measured.grid(row=4, column=0, columnspan=2, sticky="w", pady=(7, 3))
        self.comparison = ttk.Label(frame, wraplength=475, justify="left")
        self.comparison.grid(row=5, column=0, columnspan=2, sticky="w", pady=(0, 5))
        self.saved = ttk.Label(frame)
        self.saved.grid(row=6, column=0, columnspan=2, sticky="w", pady=3)
        self.status = ttk.Label(frame, wraplength=475, justify="left")
        self.status.grid(row=7, column=0, columnspan=2, sticky="w", pady=3)
        self.feedback = ttk.Label(frame, wraplength=475, justify="left", foreground="#B42318")
        self.feedback.grid(row=8, column=0, columnspan=2, sticky="w")
        ttk.Label(frame, text="등록한 상품을 입력한 개수만큼 올리고, 안정값이 뜨면 저장하세요.",
                  wraplength=475, justify="left").grid(
                      row=9, column=0, columnspan=2, sticky="w", pady=(10, 12))
        buttons = ttk.Frame(frame)
        buttons.grid(row=10, column=0, columnspan=2, sticky="e")
        self.save_button = ttk.Button(buttons, text="진열 기준 저장", style="Accent.TButton", command=self.save)
        self.save_button.pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="닫기", command=self.close).pack(side="left")
        self.load_shelf()

    @property
    def channel(self) -> int:
        return int(self.shelf.get()[-1])

    def load_shelf(self, _event=None) -> None:
        channel = self.channel
        record = (self.owner.baselines.get((channel, "confirmed"))
                  or self.owner.baselines.get((channel, "pending")))
        self.quantity.set(str(record.request.quantity) if record is not None else "")
        self.feedback.configure(text="")
        self.refresh()

    def refresh(self) -> None:
        now = time.monotonic()
        channel = self.channel
        product = self.owner.products.get(channel)
        product_text = f"{product.name} · {grams_text(product.unit_mass_mg)} g/개" if product else "상품 미등록"
        self.product.configure(text=product_text)
        stable = self.owner.current_stable_mg(channel)
        self.measured.configure(text=f"현재 안정 무게  {grams_text(stable)} g" if stable is not None else "현재 안정 무게  —")
        comparison, color = "", "#475467"
        if product is not None:
            try:
                request = ShelfRequest(channel, "0" * 16, parse_quantity(self.quantity.get()), product.unit_mass_mg)
            except ValueError as exc:
                comparison = str(exc)
            else:
                comparison = (f"등록 개당 {grams_text(request.unit_mg)} g × {request.quantity}개"
                              f" = 예상 {grams_text(request.expected_mg)} g"
                              f" · 허용 오차 ±{grams_text(request.tolerance_mg)} g")
                if stable is not None and abs(stable - request.expected_mg) > request.tolerance_mg:
                    comparison += "\n무게가 맞지 않습니다. 개당 무게에 여러 개의 총무게를 저장했는지 확인하세요."
                    color = "#B42318"
        self.comparison.configure(text=comparison, foreground=color)
        saved = self.owner.baselines.get((channel, "confirmed"))
        self.saved.configure(text=(f"저장 기준  {saved.request.quantity}개 · {grams_text(saved.total_mg)} g"
                                   if saved is not None and saved.total_mg is not None else "저장 기준  —"))
        status, error = self.owner.baseline_status(channel, now)
        phase = self.owner.calibrations[channel].status.phase
        if phase == "ZERO_READY":
            status, error = "영점 완료 · 영점·보정 창에서 2. 기준 물건으로 보정까지 완료하세요.", True
        elif phase == "RESTORED":
            status, error = "판을 비우고 영점·보정 창에서 빈 판으로 저장 보정 확인을 누르세요.", True
        self.status.configure(text=status, foreground="#B42318" if error else "#087F5B")
        enabled = self.owner.can_save_baseline(channel, now, stable)
        self.save_button.configure(state="normal" if enabled else "disabled")

    def save(self) -> None:
        self.feedback.configure(text="")
        try:
            self.owner.request_baseline(self.channel, parse_quantity(self.quantity.get()))
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            self.feedback.configure(text=str(exc))
        self.refresh()

    def close(self) -> None:
        self.owner.baseline_dialog = None
        self.window.destroy()
