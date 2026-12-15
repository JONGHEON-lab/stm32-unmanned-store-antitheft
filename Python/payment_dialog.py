"""Administrator overview and counted actions for all three shelves."""

import sqlite3
import time
import tkinter as tk
from tkinter import ttk

from product_store import grams_text
from shelf_baseline import ShelfActive, ShelfRequest, parse_quantity

LABELS = {"NORMAL": "정상", "PENDING": "결제 대기", "REVIEW": "확인 필요", "ALARM": "미정산 경보"}


class PaymentDialog:
    def __init__(self, owner) -> None:
        self.owner = owner
        self.window = tk.Toplevel(owner.root)
        self.window.title("전체 정산·재고 관리")
        self.window.geometry("1020x740")
        self.window.minsize(960, 720)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.selected = {}
        self.quantities = {}
        self.summaries = {}
        self.counts = {}
        self.statuses = {}
        self.restock_buttons = {}
        self.clear_buttons = {}
        self.retry_buttons = {}
        self.submitted = {}
        panel = ttk.Frame(self.window, padding=18)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text="전체 정산·재고 관리", font=("맑은 고딕", 18, "bold")).grid(
            row=0, column=0, sticky="w")
        self.alarm_summary = ttk.Label(panel, wraplength=890)
        self.alarm_summary.grid(row=1, column=0, sticky="w", pady=(7, 10))
        for channel in (1, 2, 3):
            card = ttk.LabelFrame(panel, text=f"CH{channel}", padding=(12, 8))
            card.grid(row=channel + 1, column=0, sticky="nsew", pady=(0, 8))
            panel.rowconfigure(channel + 1, weight=1)
            card.columnconfigure(1, weight=1)
            selected = tk.BooleanVar(self.window, value=channel in owner.products)
            self.selected[channel] = selected
            ttk.Checkbutton(card, text="일괄 처리 선택", variable=selected, command=self.refresh).grid(
                row=0, column=0, sticky="w", padx=(0, 12))
            summary = ttk.Label(card, font=("맑은 고딕", 11, "bold"), wraplength=640)
            summary.grid(row=0, column=1, columnspan=2, sticky="w")
            self.summaries[channel] = summary
            counts = ttk.Label(card, wraplength=500, justify="left")
            counts.grid(row=1, column=0, columnspan=2, sticky="w", pady=(5, 2))
            self.counts[channel] = counts
            controls = ttk.Frame(card)
            controls.grid(row=1, column=2, rowspan=2, sticky="ne", padx=(12, 0))
            ttk.Label(controls, text="실제로 남은 전체 수량").grid(row=0, column=0, columnspan=3, sticky="w")
            quantity = tk.StringVar(self.window)
            self.quantities[channel] = quantity
            ttk.Entry(controls, textvariable=quantity, width=6).grid(row=1, column=0, sticky="w", pady=5)
            restock = ttk.Button(controls, text="재입고", command=lambda ch=channel: self.run_action("restock", (ch,)))
            restock.grid(row=1, column=1, padx=(6, 6))
            self.restock_buttons[channel] = restock
            clear = ttk.Button(controls, text="경보·반품 확인", command=lambda ch=channel: self.run_action("clear", (ch,)))
            clear.grid(row=1, column=2)
            self.clear_buttons[channel] = clear
            retry = ttk.Button(controls, text="미승인 거래 재전송", command=lambda ch=channel: self.retry(ch))
            retry.grid(row=2, column=0, columnspan=3, sticky="e")
            self.retry_buttons[channel] = retry
            status = ttk.Label(card, wraplength=510, justify="left")
            status.grid(row=2, column=0, columnspan=2, sticky="nw", pady=(3, 0))
            self.statuses[channel] = status

        ttk.Label(panel, text="처리할 채널을 선택하고 각 칸에 실제 전체 개수를 입력하세요. 경보·반품 확인은 해당 상태의 채널만 처리합니다.",
                  wraplength=890).grid(row=5, column=0, sticky="w", pady=(3, 8))
        buttons = ttk.Frame(panel)
        buttons.grid(row=6, column=0, sticky="ew")
        self.bulk_restock = ttk.Button(buttons, text="선택 채널 재입고", command=lambda: self.run_action("restock"))
        self.bulk_restock.pack(side="left", padx=(0, 8))
        self.bulk_clear = ttk.Button(buttons, text="선택 채널 경보·반품 확인", command=lambda: self.run_action("clear"))
        self.bulk_clear.pack(side="left")
        ttk.Button(buttons, text="고객 결제 화면 열기", command=owner.open_customer).pack(side="right")
        self.feedback = ttk.Label(panel, wraplength=890, justify="left")
        self.feedback.grid(row=7, column=0, sticky="w", pady=(10, 0))
        self.refresh()

    def _state(self, channel, now):
        return self.owner.current_payment_state(channel, now, allow_pending=True)

    def refresh(self) -> None:
        now = time.monotonic()
        alarms, reviews, waiting = [], [], []
        selected = tuple(ch for ch, value in self.selected.items() if value.get())
        clear_targets = []
        for channel in (1, 2, 3):
            state = self._state(channel, now)
            product = self.owner.products.get(channel)
            stable = self.owner.current_stable_mg(channel)
            summary = product.name if product else "상품 미등록"
            summary += " · " + (LABELS[state.state] if state is not None else "상태 확인 중")
            count_text = f"안정 무게 {grams_text(stable)}g" if stable is not None else "안정 무게 대기"
            if state is None:
                waiting.append(f"CH{channel}")
                status = self.owner.baseline_status(channel, now)[0]
                phase = self.owner.calibrations[channel].status.phase
                if phase == "RESTORED":
                    status = "판을 비우고 영점·보정 창에서 빈 판으로 저장 보정 확인을 누르세요."
                elif phase == "ZERO_READY":
                    status = "영점·보정 창에서 2. 기준 물건으로 보정까지 완료하세요."
            else:
                if state.state == "ALARM":
                    alarms.append(f"CH{channel}")
                elif state.state == "REVIEW":
                    reviews.append(f"CH{channel}")
                if state.state in ("ALARM", "REVIEW") and channel in selected:
                    clear_targets.append(channel)
                count_text += f" · 반출 {state.removed}개 · 결제 {state.paid}개 · 미정산 {state.due}개"
                if (seconds := self.owner.payment_seconds_left(channel, now)) is not None:
                    count_text += f" · {seconds}초"
                status = self.owner.payment_notices.get(channel, "고객 결제 화면에서 상품을 스캔하고 결제합니다.")
                if state.state == "ALARM":
                    status = "미정산 경보가 유지 중입니다. 실제 수량을 입력하고 경보·반품 확인을 누르세요."
                elif state.state == "REVIEW":
                    status = "무게와 수량을 확인하세요. 새 재고는 재입고, 결제 상품 반환은 경보·반품 확인을 사용하세요."
            recovery = self.owner.recovery_notice(channel, now)
            if recovery:
                status = recovery
            request = self.owner.pending_payments.get(channel)
            if request is not None:
                status = self.owner.payment_notices.get(channel, "결제 승인 확인 중입니다.") + f" · {request.quantity}개"
            if self.owner.accounting_mismatch(channel, now):
                status = "보드와 PC의 결제 기록이 다릅니다. 사건 이력을 확인하세요."
            if self.owner.payment_store_error:
                status = "결제 기록을 읽지 못했습니다."

            pending = self.owner.baselines.get((channel, "pending"))
            token = self.submitted.get(channel)
            saved = self.owner.baselines.get((channel, "confirmed"))
            if token is not None:
                if saved is not None and saved.request.token == token:
                    self.submitted.pop(channel)
                    self.quantities[channel].set("")
                    status = self.owner.payment_notices.get(channel, "관리자 확인 완료")
                elif pending is None or pending.request.token != token:
                    self.submitted.pop(channel)
                    status = self.owner.baseline_notices.get(channel, "요청 결과를 확인하세요.")
                else:
                    status = ("STM32 승인 응답을 기다리는 중입니다." if now < self.owner.baseline_wait_until.get(channel, 0.0)
                              else "응답 미확인 · 연결과 진열 기준 상태를 확인하세요.")
            if channel in self.owner.baseline_notices and token is None:
                status = self.owner.baseline_notices[channel]
            self.summaries[channel].configure(text=summary)
            self.counts[channel].configure(text=count_text)
            self.statuses[channel].configure(text=status)
            in_flight = channel in self.submitted
            self.restock_buttons[channel].configure(
                state="normal" if not in_flight and self.owner.can_restock(channel, now) else "disabled")
            self.clear_buttons[channel].configure(
                state="normal" if not in_flight and self.owner.can_clear_alarm(channel, now) else "disabled")
            self.retry_buttons[channel].configure(state="normal" if request is not None
                and self.owner.can_retry_payment(request, now) else "disabled")
        summary = "경보 남음  " + ", ".join(alarms) if alarms else "수신한 채널에 미정산 경보 없음"
        if reviews:
            summary += " · 확인 필요  " + ", ".join(reviews)
        if waiting:
            summary += " · 상태 확인 중  " + ", ".join(waiting)
        self.alarm_summary.configure(text=summary, foreground="#B42318" if alarms else "#475467")
        self.bulk_restock.configure(state="normal" if selected and not self.owner.closing else "disabled")
        self.bulk_clear.configure(state="normal" if clear_targets and not self.owner.closing else "disabled")

    def run_action(self, action: str, channels=None) -> None:
        now = time.monotonic()
        channels = channels if channels is not None else tuple(ch for ch, value in self.selected.items() if value.get())
        plans, errors = [], []
        for channel in channels:
            state = self._state(channel, now)
            if action == "clear" and state is not None and state.state not in ("ALARM", "REVIEW"):
                continue
            try:
                if channel in self.submitted:
                    raise ValueError("이전 요청의 승인 응답을 확인 중입니다.")
                ready = self.owner.can_clear_alarm(channel, now) if action == "clear" else self.owner.can_restock(channel, now)
                if not ready or state is None:
                    raise ValueError("안정 무게, 결제 승인 및 채널 상태를 먼저 확인하세요.")
                quantity = parse_quantity(self.quantities[channel].get())
                product = self.owner.products[channel]
                stable = self.owner.current_stable_mg(channel)
                if stable is None:
                    raise ValueError("안정 무게를 기다리세요.")
                ShelfActive(ShelfRequest(channel, "0" * 16, quantity, product.unit_mass_mg), stable)
                saved = self.owner._active_stock_baseline(channel, now, allow_pending=True)
                reference = state.event_id if action == "clear" else saved.request.token
                plans.append((channel, quantity, reference))
            except ValueError as exc:
                errors.append(f"CH{channel} · {exc}")
        if errors:
            self.feedback.configure(text="수량 또는 상태를 확인하세요.\n" + "\n".join(errors), foreground="#B42318")
            return
        if not plans:
            self.feedback.configure(text="처리할 채널을 선택하세요. 경보·반품 확인은 해당 상태의 채널에 적용합니다.", foreground="#475467")
            return

        sent, failed = [], []
        for channel, quantity, reference in plans:
            try:
                if action == "clear":
                    self.owner.clear_alarm(channel, reference, quantity)
                else:
                    self.owner.restock(channel, quantity, reference)
            except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
                failed.append(f"CH{channel} · {exc}")
            else:
                pending = self.owner.baselines.get((channel, "pending"))
                if pending is not None:
                    self.submitted[channel] = pending.request.token
                sent.append(f"CH{channel}")
        message = ("요청 전송  " + ", ".join(sent) + " · 각 채널의 승인 결과를 기다립니다.") if sent else ""
        if failed:
            message += "\n확인 필요\n" + "\n".join(failed)
        self.feedback.configure(text=message, foreground="#B42318" if failed else "#1764D8")
        self.refresh()

    def retry(self, channel: int) -> None:
        try:
            self.owner.retry_payment(channel)
        except (KeyError, ValueError, RuntimeError) as exc:
            self.feedback.configure(text=f"CH{channel} · {exc}", foreground="#B42318")
        self.refresh()

    def close(self) -> None:
        self.owner.payment_dialog = None
        self.window.destroy()
