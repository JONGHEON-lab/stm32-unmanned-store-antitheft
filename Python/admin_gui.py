"""Tkinter administrator screen for connection state and three-channel RAW."""

from datetime import datetime
import math
import os
from pathlib import Path
from queue import Empty
from secrets import token_hex
import sqlite3
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from mcu_calibration import CHANNELS, CalibrationView, packet_channel, reference_mg
from csv_recorder import CsvRecorder
from checkout import Basket
from event_history import HistoryEvent, HistoryStore
from camera_service import CameraRecorder
from video_store import VideoStore
from monitor_state import MonitorState
from payment import (
    AlarmNotice, CHECK_RESULTS, CheckoutLine, CheckoutReceipt, PaymentCheck,
    PaymentRequest, PaymentState, PaymentStore, REJECTIONS, parse_payment,
)
from product_store import Product, ProductStore, grams_text
from serial_worker import SerialSession
from shelf_baseline import BASE_ERRORS, ShelfActive, ShelfError, ShelfRecord, ShelfRequest, parse_baseline
from stock import StockSnapshot, parse_stock
from recovery import RECOVERY_TEXT, parse_recovery
from board_health import CAUSE_TEXT, SystemStatus, parse_system
from uart_communication import available_ports

BG = "#F3F6FA"
INK = "#172B42"
MUTED = "#68788B"
LINE = "#DEE5EE"
COLORS = {"neutral": MUTED, "good": "#087F5B", "warning": "#B54708", "error": "#B42318"}
CHANNEL_COLORS = {1: "#1764D8", 2: "#007D73", 3: "#7253B3"}


def age_text(now: float, then: float | None) -> str:
    return "아직 없음" if then is None else f"{max(0.0, now - then):.1f}초 전"


class AdminWindow:
    def __init__(self, root: tk.Tk, *, preview: bool = False, product_db: Path | None = None) -> None:
        self.root = root
        self.preview = preview
        self.state = MonitorState()
        self.session: SerialSession | None = None
        self.next_session_id = 0
        self.closing = False
        self.close_deadline = 0.0
        self.session_error = ""
        self.shown_drops = 0
        self.log_count = 0
        self.preview_ticks = 0
        self.last_plot_at = float("-inf")
        self._reset_board_views()
        self.calibration_dialog = None
        self.product_dialog = None
        self.baseline_dialog = None
        self.payment_dialog = None
        self.customer_dialog = None
        self.customer_basket = Basket()
        self.checkout_receipt: CheckoutReceipt | None = None
        self.checkout_refresh_at = 0.0
        self.checkout_error = ""
        self.history_dialog = None
        self.product_store = ProductStore(product_db or Path(__file__).resolve().parent / "data" / "store.sqlite3")
        self.payment_store = PaymentStore(self.product_store.path)
        self.history_store = HistoryStore(self.product_store.path)
        evidence_directory = Path(__file__).resolve().parent / "evidence" if product_db is None else product_db.parent / "evidence"
        self.video_store = VideoStore(self.product_store.path, evidence_directory)
        self.camera = CameraRecorder(self.video_store)
        self.camera_dialog = None
        self.camera_last_error = ""
        self.history_pending: dict[str, HistoryEvent] = {}
        self.history_retry_at = 0.0
        self.pending_payments: dict[int, PaymentRequest] = {}
        self.approved_totals: dict[tuple[int, str], int] = {}
        self.payment_notices: dict[int, str] = {}
        self.payment_store_error = False
        self.alarm_events: dict[int, str] = {}
        self.alarm_resets: dict[int, str] = {}
        self.products: dict[int, Product] = {}
        self.baselines: dict[tuple[int, str], ShelfRecord] = {}
        self.recorder = CsvRecorder()
        self.recording_directory = Path(__file__).resolve().parent / "logs"
        self.csv_last_error = ""
        self.csv_last_link = None
        self.csv_last_raw = None
        self.csv_stop_on_close = False
        self.port_entries: dict[str, str] = {}
        root.title("무인매장 관리자 | STM32 RAW 모니터")
        root.geometry("1120x840")
        root.minsize(980, 820)
        root.configure(bg=BG)
        root.option_add("*Font", ("맑은 고딕", 10))
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._styles()
        self._build()
        self.refresh_ports()
        if preview:
            self._preview_data()
        else:
            self._load_products()
            self._load_payments()
            self._log("연결할 COM 포트를 선택하고 [연결]을 누르세요.", "info")
        self._render()
        root.after(75, self._poll)

    def _styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TButton", font=("맑은 고딕", 10), padding=(12, 7))
        style.configure("Accent.TButton", background="#1764D8", foreground="white",
                        borderwidth=0, padding=(18, 8))
        style.map("Accent.TButton", background=[("disabled", "#CFD8E5"),
                                               ("active", "#1053BD")],
                  foreground=[("disabled", "#78889C")])
        style.configure("TCombobox", padding=7, fieldbackground="white")
        style.map("TCombobox", fieldbackground=[("readonly", "white")])

    def _card(self, parent: tk.Widget, **grid_options) -> tk.Frame:
        frame = tk.Frame(parent, bg="white", highlightbackground=LINE,
                         highlightthickness=1, padx=18, pady=10)
        frame.grid(**grid_options)
        return frame

    def _label(self, parent, text="", *, size=10, color=INK, bold=False, **kwargs):
        return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=color,
                        font=("맑은 고딕", size, "bold" if bold else "normal"), **kwargs)

    def _build(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(3, weight=1)
        header = tk.Frame(self.root, bg="#10263E", padx=24, pady=10)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        self._label(header, "무인매장 관리자", size=20, color="white", bold=True).grid(row=0, column=0, sticky="w")
        self._label(header, "STM32 연결 상태와 CH1~CH3 RAW 모니터링", color="#B9CADD").grid(row=1, column=0, sticky="w", pady=(3, 0))
        self.header_status = self._label(header, "● 미연결", color="#C5D2DF", bold=True)
        self.header_status.grid(row=0, column=1, rowspan=2, padx=(20, 0))
        self.product_button = ttk.Button(header, text="상품 등록", command=self.open_products)
        self.product_button.grid(row=0, column=2, rowspan=2, padx=(16, 0))
        self.baseline_button = ttk.Button(header, text="진열 기준", command=self.open_baselines)
        self.baseline_button.grid(row=0, column=3, rowspan=2, padx=(8, 0))
        self.payment_button = ttk.Button(header, text="정산·재고", command=self.open_payment)
        self.payment_button.grid(row=0, column=4, rowspan=2, padx=(8, 0))
        self.history_button = ttk.Button(header, text="사건 이력", command=self.open_history)
        self.history_button.grid(row=0, column=5, rowspan=2, padx=(8, 0))
        if self.preview:
            self.product_button.state(["disabled"])
            self.baseline_button.state(["disabled"])
            self.payment_button.state(["disabled"])
            self.history_button.state(["disabled"])

        controls = tk.Frame(self.root, bg=BG, padx=22, pady=8)
        controls.grid(row=1, column=0, sticky="ew")
        controls.columnconfigure(1, weight=1)
        self._label(controls, "COM 포트", bold=True).grid(row=0, column=0, padx=(0, 12))
        self.port_var = tk.StringVar()
        self.port_combo = ttk.Combobox(controls, textvariable=self.port_var, state="readonly", width=40)
        self.port_combo.grid(row=0, column=1, sticky="ew", padx=(0, 10))
        self.refresh_button = ttk.Button(controls, text="새로고침", command=self.refresh_ports)
        self.refresh_button.grid(row=0, column=2, padx=(0, 10))
        self.connect_button = ttk.Button(controls, text="연결", style="Accent.TButton", command=self.connect)
        self.connect_button.grid(row=0, column=3, padx=(0, 8))
        self.disconnect_button = ttk.Button(controls, text="연결 해제", command=self.disconnect)
        self.disconnect_button.grid(row=0, column=4)
        self.port_hint = self._label(controls, "115200 bps · 8N1", size=9, color=MUTED)
        self.port_hint.grid(row=1, column=1, columnspan=1, sticky="w", pady=(6, 0))
        self.camera_button = ttk.Button(controls, text="카메라·영상", command=self.open_camera)
        self.camera_button.grid(row=1, column=2, sticky="ew", padx=(0, 10), pady=(6, 0))
        if self.preview:
            self.camera_button.state(["disabled"])
        self.customer_button = ttk.Button(controls, text="고객 결제 화면 열기", command=self.open_customer)
        self.customer_button.grid(row=1, column=3, columnspan=2, sticky="e", pady=(6, 0))
        if self.preview:
            self.customer_button.state(["disabled"])

        body = tk.Frame(self.root, bg=BG, padx=17)
        body.grid(row=2, column=0, sticky="ew")
        self._build_sensor_cards(body)
        link_card = self._card(body, row=1, column=0, columnspan=3, sticky="ew", padx=5, pady=(10, 0))
        link_card.columnconfigure(2, weight=1)
        self._label(link_card, "통신 상태", size=11, bold=True).grid(row=0, column=0, sticky="w")
        self.link_value = self._label(link_card, "미연결", size=11, bold=True, color=MUTED)
        self.link_value.grid(row=0, column=1, sticky="w", padx=(12, 0))
        self.link_stats = self._label(link_card, size=9, color=MUTED)
        self.link_stats.grid(row=0, column=2, sticky="e", padx=(12, 0))
        self.detail = self._label(link_card, "보드를 연결해 주세요.", size=9, color=MUTED,
                                  justify="left", anchor="w")
        self.detail.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        self.system_label = self._label(link_card, "보드 자동 복구 상태 수신 대기", size=9, color=MUTED,
                                        justify="left", anchor="w", wraplength=880)
        self.system_label.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))

        log_card = self._card(self.root, row=3, column=0, sticky="nsew", padx=22, pady=(10, 0))
        log_card.columnconfigure(0, weight=1)
        log_card.rowconfigure(2, weight=1)
        self._label(log_card, "수신 로그", size=12, bold=True).grid(row=0, column=0, sticky="w")
        log_actions = tk.Frame(log_card, bg="white")
        log_actions.grid(row=0, column=1, sticky="e")
        self.csv_start_button = ttk.Button(log_actions, text="CSV 저장 시작", command=self.start_csv)
        self.csv_start_button.grid(row=0, column=0, padx=(0, 6))
        self.csv_stop_button = ttk.Button(log_actions, text="저장 중지", command=self.stop_csv)
        self.csv_stop_button.grid(row=0, column=1, padx=(0, 6))
        self.csv_folder_button = ttk.Button(log_actions, text="저장 폴더 열기", command=self.open_csv_folder)
        self.csv_folder_button.grid(row=0, column=2, padx=(0, 6))
        ttk.Button(log_actions, text="로그 지우기", command=self.clear_log).grid(row=0, column=3)
        self.csv_status_label = self._label(log_card, "CSV: 저장 중이 아닙니다", size=9,
                                             color=MUTED, justify="left", wraplength=880)
        self.csv_status_label.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.log_widget = ScrolledText(log_card, height=5, wrap="word", bg="#FAFCFE",
                                       fg=INK, relief="flat", font=("Consolas", 9), state="disabled")
        self.log_widget.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(9, 0))
        for tag, color in (("info", MUTED), ("raw", "#235C98"), ("pong", "#087F5B"),
                           ("warning", "#B54708"), ("error", "#B42318")):
            self.log_widget.tag_configure(tag, foreground=color)
        footer = self._label(self.root, "RAW는 ADC 값입니다 · 채널별 g는 STM32에서 계산합니다", size=9, color=MUTED)
        footer.grid(row=4, column=0, sticky="w", padx=24, pady=6)

    def _build_sensor_cards(self, parent: tk.Frame) -> None:
        self.raw_values: dict[int, tk.Label] = {}
        self.raw_status_labels: dict[int, tk.Label] = {}
        self.raw_times: dict[int, tk.Label] = {}
        self.product_labels: dict[int, tk.Label] = {}
        self.stock_labels: dict[int, tk.Label] = {}
        self.plots: dict[int, tk.Canvas] = {}
        self.weight_values: dict[int, tk.Label] = {}
        self.weight_notes: dict[int, tk.Label] = {}
        self.calibration_buttons: dict[int, ttk.Button] = {}
        for column, (channel, color) in enumerate(CHANNEL_COLORS.items()):
            parent.columnconfigure(column, weight=1, uniform="sensor_cards")
            card = self._card(parent, row=0, column=column, sticky="nsew", padx=5)
            card.columnconfigure(0, weight=1)
            self._label(card, f"CH{channel} · 로드셀", size=14, bold=True, color=color).grid(
                row=0, column=0, sticky="w")
            status = self._label(card, "연결 대기", size=9, color=MUTED)
            status.grid(row=0, column=1, sticky="e")
            self.raw_status_labels[channel] = status

            value = self._label(card, "—", size=36, bold=True)
            value.grid(row=1, column=0, columnspan=2, sticky="w", pady=(5, 0))
            self.raw_values[channel] = value
            product = self._label(card, "상품 미등록", size=9, color=MUTED, width=1, anchor="w")
            product.grid(row=2, column=0, columnspan=2, sticky="ew")
            self.product_labels[channel] = product
            raw_time = self._label(card, "마지막 RAW: 아직 없음", size=9, color=MUTED)
            raw_time.grid(row=3, column=0, columnspan=2, sticky="w", pady=(5, 8))
            self.raw_times[channel] = raw_time
            self._label(card, "RAW 이력 · 60초", size=9, color=MUTED).grid(
                row=4, column=0, sticky="w")
            stock = self._label(card, "재고 —", size=9, color=MUTED)
            stock.grid(row=4, column=1, sticky="e")
            self.stock_labels[channel] = stock
            plot = tk.Canvas(card, height=92, width=1, bg="white", highlightthickness=0)
            plot.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(4, 0))
            self.plots[channel] = plot
            plot.bind("<Configure>", lambda event, ch=channel: self._draw_plot(time.monotonic(), ch))

            # Reserve the same footer space in every card so all graphs line up.
            card.rowconfigure(6, minsize=58)
            weight = tk.Frame(card, bg="white")
            weight.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(7, 0))
            weight.columnconfigure(0, weight=1)
            value_g = self._label(weight, "— g", size=18, bold=True, color="#B54708")
            value_g.grid(row=0, column=0, sticky="w")
            self.weight_values[channel] = value_g
            button = ttk.Button(weight, text=f"CH{channel} 영점·보정",
                                command=lambda ch=channel: self.open_calibration(ch))
            button.grid(row=0, column=1, sticky="e")
            self.calibration_buttons[channel] = button
            note = self._label(weight, "영점·기준 측정 전", size=8, color=MUTED)
            note.grid(row=1, column=0, columnspan=2, sticky="w")
            self.weight_notes[channel] = note

    def refresh_ports(self) -> None:
        if self.preview:
            self.port_combo.configure(values=("미리보기 · 실제 장비 연결 없음",))
            self.port_var.set("미리보기 · 실제 장비 연결 없음")
            return
        previous = self.port_var.get()
        try:
            ports = available_ports()
            self.port_entries = {f"{device}  |  {description}": device for device, description in ports}
            choices = tuple(self.port_entries)
            self.port_combo.configure(values=choices)
            preferred = next((label for label in choices if "stlink" in label.lower().replace("-", "")), "")
            self.port_var.set(previous if previous in choices else preferred or (choices[0] if choices else ""))
            self.port_hint.configure(text="115200 bps · 8N1" if choices else "포트 없음 · ST-LINK USB 연결 후 새로고침하세요")
        except Exception as exc:
            self._log(f"포트 조회 실패: {exc}", "error")
        self._render()

    def connect(self) -> None:
        if self.preview or self.closing or (self.session is not None and self.session.is_alive):
            return
        port = self.port_entries.get(self.port_var.get())
        if not port:
            self._log("COM 포트를 먼저 선택하세요.", "warning")
            return
        self.next_session_id += 1
        self.session_error = ""
        self.shown_drops = 0
        self._reset_board_views()
        self._load_payments()
        self.state.begin(port)
        self.recorder.note("CONNECT_REQUEST", connection_id=self.next_session_id, port=port)
        self.session = SerialSession(self.next_session_id, port, event_sink=self.recorder.capture)
        self._log(f"{port} 연결 중...", "info")
        self.session.start()
        self._render()

    def disconnect(self) -> None:
        if self.session is not None and self.session.is_alive:
            self.recorder.note("DISCONNECT_REQUEST", connection_id=self.next_session_id, port=self.state.port_name)
            self._reset_board_views()
            self.state.phase = "disconnecting"
            self.session.stop()
            self._render()

    def open_calibration(self, channel: int) -> None:
        dialog = self.calibration_dialog
        if dialog is not None:
            active = self.calibrations[dialog.channel]
            if dialog.channel == channel or active.capturing or active.pending:
                dialog.window.lift()
                return
            dialog.close()
        from calibration_dialog import CalibrationDialog

        self.calibration_dialog = CalibrationDialog(self, channel)

    def can_calibrate(self, now: float, channel: int) -> bool:
        return (self.state.phase == "connected" and self.state.last_pong_at is not None
                and channel not in self.pending_payments
                and not self.accounting_mismatch(channel, now)
                and self.state.link_status(now)[1] == "good" and self.state.current_raw(now, channel) is not None
                and self.calibrations[channel].supported(now) and not self.preview and not self.closing
                and not any(ch != channel and (view.pending or (view.supported(now) and view.capturing))
                            for ch, view in self.calibrations.items()))

    def _send_calibration(self, channel: int, action: str, mg: int | None = None) -> None:
        now = time.monotonic()
        calibration = self.calibrations[channel]
        if self.session is None or self.state.phase != "connected":
            return
        if action == "CANCEL":
            if not calibration.can_cancel:
                return
        elif not self.can_calibrate(now, channel) or calibration.capturing or calibration.pending:
            return
        try:
            self.session.send_calibration(action, mg, channel=channel)
        except (ValueError, RuntimeError) as exc:
            calibration.notice = str(exc)
            self._log(str(exc), "warning")
        else:
            calibration.sent(action, now)
            command = f"CAL,{channel},{action}"
            self.recorder.note("CAL_REQUEST", command if mg is None else f"{command},{mg}",
                               connection_id=self.next_session_id, port=self.state.port_name)
        self._render()

    def begin_zero(self, channel: int) -> None:
        self._send_calibration(channel, "ZERO")

    def check_saved_calibration(self, channel: int) -> None:
        if self.calibrations[channel].status.phase == "RESTORED":
            self._send_calibration(channel, "CHECK")

    def begin_span(self, channel: int, text: str) -> None:
        calibration = self.calibrations[channel]
        if calibration.status.phase not in ("ZERO_READY", "READY"):
            return
        try:
            mg = reference_mg(text)
        except ValueError as exc:
            calibration.notice = str(exc)
            self._log(str(exc), "warning")
            self._render()
        else:
            self._send_calibration(channel, "SPAN", mg)

    def cancel_calibration(self, channel: int) -> None:
        self._send_calibration(channel, "CANCEL")

    def _reset_board_views(self) -> None:
        self.calibrations = {channel: CalibrationView(channel) for channel in CHANNELS}
        self.board_baselines: dict[int, tuple[float, ShelfActive | None]] = {}
        self.stock_updates: dict[int, tuple[float, StockSnapshot]] = {}
        self.stock_seen: dict[int, tuple[str, int]] = {}
        self.payment_states: dict[int, tuple[float, PaymentState]] = {}
        self.history_link_delayed = False
        self.recovery_states: dict[int, tuple[float, str]] = {}
        self.system_status: tuple[float, SystemStatus] | None = None
        self.payment_retry_at: dict[int, float] = {}
        self.payment_check_results: dict[int, str] = {}
        self.baseline_wait_until: dict[int, float] = {}
        self.baseline_retry_at: dict[int, float] = {}
        self.baseline_notices: dict[int, str] = {}

    def _load_payments(self) -> None:
        try:
            pending = self.payment_store.pending()
            totals = self.payment_store.approved_totals()
            if self.checkout_receipt is None:
                saved_checkout = self.payment_store.latest_pending_checkout()
                if saved_checkout is not None:
                    self.checkout_receipt = self.payment_store.checkout(saved_checkout)
        except sqlite3.Error as exc:
            self.payment_store_error = True
            self._log(f"결제 기록을 읽을 수 없습니다. {exc}", "error")
        else:
            self.pending_payments, self.approved_totals = pending, totals
            self.payment_store_error = False

    def _load_products(self) -> None:
        try:
            self.products = self.product_store.load_assignments()
        except (ValueError, OSError, sqlite3.Error) as exc:
            self._log(f"상품 정보를 불러오지 못했습니다. {exc}", "error")
        else:
            self._render_products()
            self._load_baselines()

    def _load_baselines(self) -> None:
        try:
            self.baselines = self.product_store.load_baselines()
        except (ValueError, OSError, sqlite3.Error) as exc:
            self._log(f"저장된 진열 기준을 불러오지 못했습니다. {exc}", "error")

    def _render_products(self) -> None:
        font = tkfont.Font(root=self.root, font=self.product_labels[1].cget("font"))
        for channel, label in self.product_labels.items():
            product = self.products.get(channel)
            if product is None:
                label.configure(text="상품 미등록", fg=MUTED)
                continue
            name = product.name
            suffix = f" · {grams_text(product.unit_mass_mg)} g/개"
            if font.measure(name + suffix) > 245:
                while name and font.measure(name + "…" + suffix) > 245:
                    name = name[:-1]
                name += "…"
            label.configure(text=name + suffix, fg=INK)

    def open_products(self) -> None:
        if self.preview or self.closing:
            return
        if self.product_dialog is not None:
            self.product_dialog.window.lift()
            return
        from product_dialog import ProductDialog

        self._load_products()
        self.product_dialog = ProductDialog(self)

    def current_stable_mg(self, channel: int) -> int | None:
        now = time.monotonic()
        if (self.preview or self.closing or self.state.link_status(now)[1] != "good"
                or self.state.current_raw(now, channel) is None):
            return None
        stability = self.calibrations[channel].current_stability(now)
        return stability.mg if stability is not None else None

    def stable_product_mass(self, channel: int) -> int | None:
        mass = self.current_stable_mg(channel)
        return mass if mass is not None and mass > 0 else None

    def save_product(self, channel: int, product: Product) -> None:
        if self.preview or self.closing:
            raise ValueError("상품 등록을 사용할 수 없는 상태입니다.")
        if channel in self.pending_payments or self.accounting_mismatch(channel, time.monotonic()):
            raise ValueError("해당 채널의 결제 승인을 먼저 확인하세요.")
        previous = self.products.get(channel)
        if (previous is not None and (previous.barcode, previous.unit_mass_mg) !=
                (product.barcode, product.unit_mass_mg) and (channel, "confirmed") in self.baselines):
            now = time.monotonic()
            board = self.board_baselines.get(channel)
            state = self.current_payment_state(channel, now)
            if (self.state.phase != "connected" or board is None or now - board[0] >= 5.0
                    or (board[1] is not None and (state is None or state.state != "NORMAL"))):
                raise ValueError("STM32에 연결하고 해당 채널의 정산 상태를 확인한 뒤 상품을 변경하세요.")
        self.products = self.product_store.save_assignment(channel, product)
        self._render_products()
        self._load_baselines()
        self._log(f"CH{channel} 상품 저장 · {product.name}", "info")

    def open_baselines(self) -> None:
        if self.preview or self.closing:
            return
        if self.baseline_dialog is not None:
            self.baseline_dialog.window.lift()
            return
        from baseline_dialog import BaselineDialog

        self._load_products()
        self.baseline_dialog = BaselineDialog(self)

    def can_save_baseline(self, channel: int, now: float, stable: int | None) -> bool:
        board = self.board_baselines.get(channel)
        return (self.session is not None and not self.closing and channel in self.products
                and channel not in self.pending_payments
                and not self.accounting_mismatch(channel, now)
                and stable is not None and board is not None and now - board[0] < 5.0
                and now >= self.baseline_wait_until.get(channel, 0.0))

    def request_baseline(self, channel: int, quantity: int) -> None:
        now = time.monotonic()
        if self.calibrations[channel].status.phase == "ZERO_READY":
            raise ValueError("영점 측정만 완료됐습니다. 영점·보정 창에서 2. 기준 물건으로 보정까지 완료하세요.")
        if not self.can_save_baseline(channel, now, self.current_stable_mg(channel)):
            raise ValueError("상품 등록, 보드 연결, 해당 채널의 안정값을 먼저 확인하세요.")
        self._send_baseline_request(channel, quantity, now)

    def _send_baseline_request(self, channel: int, quantity: int, now: float, alarm_event: str = "",
                               restock_basis: str = "") -> None:
        product = self.products[channel]
        request = ShelfRequest(channel, token_hex(8), quantity, product.unit_mass_mg)
        stable = self.current_stable_mg(channel)
        if stable is None:
            raise ValueError("기준 물건 보정을 완료하고 안정 무게가 뜰 때까지 기다리세요.")
        ShelfActive(request, stable)
        state = self.current_payment_state(channel, now, allow_pending=True) if alarm_event else None
        review_clear = state is not None and state.state == "REVIEW"
        pending = self.product_store.queue_baseline(request, product, alarm_event=alarm_event,
                                                     review_clear=review_clear, restock_basis=restock_basis)
        self.baselines[(channel, "pending")] = pending
        try:
            if restock_basis:
                self.session.restock(restock_basis, request)
            elif alarm_event:
                self.session.clear_alarm(alarm_event, request)
            else:
                self.session.send_baseline(request)
        except RuntimeError as exc:
            self.product_store.discard_baseline_request(request, error=str(exc))
            self.baselines.pop((channel, "pending"), None)
            raise
        self.baseline_notices.pop(channel, None)
        self.baseline_retry_at.pop(channel, None)
        self.baseline_wait_until[channel] = now + 4.0
        if alarm_event or restock_basis:
            self.alarm_resets[channel] = request.token
            self.payment_notices[channel] = "STM32 관리자 재계수 응답을 기다리는 중입니다."
            kind = "RESTOCK_REQUEST" if restock_basis else (
                "REVIEW_CLEAR_REQUEST" if review_clear else "ALARM_CLEAR_REQUEST")
            self.recorder.note(kind, f"CH{channel},{restock_basis or alarm_event},{quantity}",
                               connection_id=self.next_session_id, port=self.state.port_name)

    def _observe_system(self, line: str, captured_at: float, wall_time: str) -> None:
        status = parse_system(line)
        if not 0.0 <= time.monotonic() - captured_at < 5.0:
            return
        previous = self.system_status
        restarted = previous is not None and status.restarted_after(previous[1])
        if restarted:
            self._reset_board_views()
            self._log("보드 재시작 감지 · 저장된 진열·정산 상태를 다시 확인합니다.", "warning", wall_time)
        self.system_status = (captured_at, status)
        if previous is None or restarted:
            self._log("보드 시작 원인 · " + CAUSE_TEXT[status.cause],
                      "warning" if status.cause in ("WATCHDOG", "WINDOW") else "info", wall_time)

    def _render_system(self, now: float) -> None:
        text, tone = "보드 자동 복구 상태 수신 대기", "neutral"
        if self.state.phase == "connected" and self.system_status is not None:
            captured_at, status = self.system_status
            if now - captured_at < 5.0:
                text = "Watchdog 감시 중 · 마지막 시작: " + CAUSE_TEXT[status.cause]
                tone = "warning" if status.cause in ("WATCHDOG", "WINDOW") else "good"
            else:
                text, tone = "보드 자동 복구 상태 수신 지연", "warning"
        self.system_label.configure(text=text, fg=COLORS[tone])

    def recovery_notice(self, channel: int, now: float) -> str:
        received = self.recovery_states.get(channel)
        return RECOVERY_TEXT[received[1]] if received is not None and now - received[0] < 5.0 else ""

    def recovery_blocked(self, channel: int, now: float) -> bool:
        received = self.recovery_states.get(channel)
        return received is not None and now - received[0] < 5.0 and received[1] == "STORAGE"

    def _observe_recovery(self, line: str, captured_at: float, wall_time: str) -> None:
        channel, status = parse_recovery(line)
        if time.monotonic() - captured_at >= 5.0:
            return
        previous = self.recovery_states.get(channel)
        self.recovery_states[channel] = (captured_at, status)
        if status == "RECOUNT" and (previous is None or previous[1] != status):
            self.payment_check_results.pop(channel, None)
            self.payment_retry_at.pop(channel, None)
        if status != "READY" and (previous is None or previous[1] != status):
            self._log(f"CH{channel} {RECOVERY_TEXT[status]}", "warning", wall_time)

    def baseline_status(self, channel: int, now: float) -> tuple[str, bool]:
        if channel not in self.products:
            return "상품 등록에서 해당 진열대에 상품을 먼저 배정하세요.", False
        if self.state.phase != "connected":
            return "STM32에 연결하면 현재 적용 상태를 확인할 수 있습니다.", False
        board = self.board_baselines.get(channel)
        if board is None or now - board[0] >= 5.0:
            return "STM32 진열 기준 상태 수신 대기", False
        if now < self.baseline_wait_until.get(channel, 0.0):
            return "STM32 승인 응답 대기 중…", False
        recovery = self.recovery_notice(channel, now)
        if recovery:
            return recovery, True
        notice = self.baseline_notices.get(channel)
        if notice:
            return notice, True
        saved = self.baselines.get((channel, "confirmed"))
        if board[1] is not None and saved is not None and saved.matches(board[1]):
            return "진열 기준 저장 완료 · STM32 적용 중", False
        if (channel, "pending") in self.baselines:
            return "이전 요청을 확인하지 못했습니다. 실제 수량을 확인하고 다시 저장하세요.", True
        if board[1] is not None or saved is not None:
            return "저장 기록과 보드 상태가 다릅니다. 실제 수량을 확인하고 다시 저장하세요.", True
        return "아직 저장한 기준이 없습니다.", False

    def _observe_baseline(self, line: str, captured_at: float) -> None:
        channel, frame = parse_baseline(line)
        now = time.monotonic()
        if now - captured_at >= 5.0:
            return
        pending_key = (channel, "pending")
        pending = self.baselines.get(pending_key)
        if isinstance(frame, ShelfError):
            if pending is not None and pending.request.token == frame.token:
                self.baseline_wait_until.pop(channel, None)
                self.baseline_notices[channel] = BASE_ERRORS[frame.reason]
                if frame.reason == "STORAGE":
                    # Keep the request so a committed-but-unconfirmed BASE can be reconciled after reset.
                    return
                self.product_store.discard_baseline_request(pending.request, error=BASE_ERRORS[frame.reason])
                self.baselines.pop(pending_key, None)
                if self.alarm_resets.get(channel) == frame.token:
                    self.alarm_resets.pop(channel, None)
                    self.payment_notices[channel] = BASE_ERRORS[frame.reason]
            return
        self.board_baselines[channel] = (captured_at, frame)
        if (frame is None or pending is None or not pending.matches(frame)
                or now < self.baseline_retry_at.get(channel, 0.0)):
            return
        try:
            saved = self.product_store.confirm_baseline(frame)
        except (OSError, sqlite3.Error):
            self.baseline_wait_until.pop(channel, None)
            self.baseline_retry_at[channel] = now + 2.0
            self.baseline_notices[channel] = "STM32는 승인했지만 PC 저장을 다시 시도 중입니다."
            return
        self.baseline_wait_until.pop(channel, None)
        self.baseline_retry_at.pop(channel, None)
        self.baseline_notices.pop(channel, None)
        if saved is None:
            self._load_baselines()
            return
        self.baselines.pop(pending_key, None)
        self.baselines[(channel, "confirmed")] = saved
        self._log(f"CH{channel} 진열 기준 저장 · {frame.request.quantity}개 · {grams_text(frame.total_mg)}g", "info")
        if self.alarm_resets.get(channel) == frame.request.token:
            self.alarm_resets.pop(channel, None)
            text = f"관리자 확인 완료 · 새 진열 기준 {frame.request.quantity}개"
            self.payment_notices[channel] = text
            self._log(f"CH{channel} {text}", "info")
            self.recorder.note("INVENTORY_CONFIRMED", f"CH{channel},{frame.request.token},{frame.request.quantity}",
                               connection_id=self.next_session_id, port=self.state.port_name)

    def _active_stock_baseline(self, channel: int, now: float, *, allow_pending: bool = False) -> ShelfRecord | None:
        board = self.board_baselines.get(channel)
        saved = self.baselines.get((channel, "confirmed"))
        if (self.state.phase == "connected" and (allow_pending or (channel, "pending") not in self.baselines)
                and board is not None and now - board[0] < 5.0 and board[1] is not None
                and saved is not None and saved.matches(board[1])):
            return saved
        return None

    def open_payment(self) -> None:
        if self.preview or self.closing:
            return
        if self.payment_dialog is not None:
            self.payment_dialog.window.lift()
            return
        from payment_dialog import PaymentDialog

        self.payment_dialog = PaymentDialog(self)

    def open_customer(self) -> None:
        if self.preview or self.closing:
            return
        if self.customer_dialog is not None:
            self.customer_dialog.window.lift()
            self.customer_dialog.barcode.focus_set()
            return
        from customer_window import CustomerWindow

        self.customer_dialog = CustomerWindow(self)

    def checkout_states(self) -> dict[int, PaymentState]:
        now = time.monotonic()
        return {channel: state for channel in self.products
                if (state := self.current_payment_state(channel, now)) is not None
                and not self.accounting_mismatch(channel, now)}

    def submit_checkout(self) -> None:
        if (self.preview or self.closing or self.payment_store_error or self.checkout_error
                or self.checkout_receipt is not None or self.pending_payments):
            raise ValueError("진행 중인 결제를 먼저 확인하세요. 도움이 필요하면 관리자에게 문의하세요.")
        requests = self.customer_basket.requests(self.products, self.checkout_states())
        checkout_id = self.payment_store.record_checkout(requests)
        self.pending_payments.update({request.channel: request for request in requests})
        self.checkout_receipt = CheckoutReceipt(
            checkout_id, self.customer_basket.total,
            tuple(CheckoutLine(request, "PENDING", "") for request in requests))
        self.customer_basket.lines.clear()
        self.checkout_refresh_at = 0.0
        for request in requests:
            try:
                self._send_payment(request)
            except RuntimeError as exc:
                self._log(f"통합 결제 승인 확인 필요 · {exc}", "warning")

    def retry_checkout(self) -> None:
        receipt = self.checkout_receipt
        if receipt is None or self.checkout_error:
            raise ValueError("결제 기록을 먼저 확인하세요.")
        now = time.monotonic()
        requests = [request for channel, request in self.pending_payments.items()
                    if any(line.request.tx_id == request.tx_id for line in receipt.lines)
                    and self.can_retry_payment(request, now)]
        if not requests:
            raise ValueError("아직 승인 기록을 확인 중입니다. 잠시 기다려 주세요.")
        for request in requests:
            self._send_payment(request)

    def _refresh_checkout(self, now: float) -> None:
        if self.checkout_receipt is None or now < self.checkout_refresh_at:
            return
        self.checkout_refresh_at = now + 1.0
        try:
            self.checkout_receipt = self.payment_store.checkout(self.checkout_receipt.checkout_id)
        except (sqlite3.Error, ValueError) as exc:
            self.checkout_error = str(exc)
        else:
            self.checkout_error = ""

    def current_payment_state(self, channel: int, now: float, *, allow_pending: bool = False) -> PaymentState | None:
        saved = self._active_stock_baseline(channel, now, allow_pending=allow_pending)
        update = self.payment_states.get(channel)
        if saved is None or update is None or self.state.link_status(now)[1] != "good":
            return None
        captured_at, state = update
        if (now - captured_at >= 3.0
                or (state.event_id != "0" and not state.event_id.startswith(saved.request.token))):
            return None
        return state

    def basis_mismatch(self, channel: int, now: float) -> bool:
        if self.state.phase != "connected" or self.state.link_status(now)[1] != "good":
            return False
        board = self.board_baselines.get(channel)
        if board is None or now - board[0] >= 5.0:
            return False
        active = board[1]
        saved = self.baselines.get((channel, "confirmed"))
        pending = self.baselines.get((channel, "pending"))
        if active is None:
            return saved is not None
        return not any(record is not None and record.matches(active) for record in (saved, pending))

    def accounting_mismatch(self, channel: int, now: float) -> bool:
        state = self.current_payment_state(channel, now, allow_pending=True)
        basis = self.baselines.get((channel, "confirmed"))
        return (not self.payment_store_error and state is not None and basis is not None
                and channel not in self.pending_payments
                and state.paid != self.approved_totals.get((channel, basis.request.token), 0))

    def can_clear_alarm(self, channel: int, now: float) -> bool:
        state = self.current_payment_state(channel, now, allow_pending=True)
        return (not self.recovery_blocked(channel, now)
                and state is not None and state.state in ("ALARM", "REVIEW") and state.event_id != "0"
                and self.session is not None
                and channel not in self.pending_payments and not self.payment_store_error
                and not self.accounting_mismatch(channel, now)
                and channel in self.products and not self.closing
                and self.current_stable_mg(channel) is not None
                and now >= self.baseline_wait_until.get(channel, 0.0))

    def can_restock(self, channel: int, now: float) -> bool:
        state = self.current_payment_state(channel, now, allow_pending=True)
        return (not self.recovery_blocked(channel, now)
                and state is not None and state.state != "ALARM" and state.due == 0
                and self.session is not None and channel in self.products
                and channel not in self.pending_payments and not self.payment_store_error
                and not self.accounting_mismatch(channel, now)
                and self.current_stable_mg(channel) is not None and not self.closing
                and now >= self.baseline_wait_until.get(channel, 0.0))

    def restock(self, channel: int, quantity: int, previous_token: str) -> None:
        now = time.monotonic()
        saved = self._active_stock_baseline(channel, now, allow_pending=True)
        if not self.can_restock(channel, now) or saved is None or saved.request.token != previous_token:
            raise ValueError("안정 무게와 기존 결제 완료를 확인하세요. 미정산이나 경보는 먼저 처리하세요.")
        self._send_baseline_request(channel, quantity, now, restock_basis=previous_token)

    def payment_seconds_left(self, channel: int, now: float) -> int | None:
        state = self.current_payment_state(channel, now)
        if state is None or state.state != "PENDING" or state.remaining_ms is None:
            return None
        captured_at = self.payment_states[channel][0]
        return max(0, math.ceil((state.remaining_ms / 1000) - (now - captured_at)))

    def clear_alarm(self, channel: int, event_id: str, quantity: int) -> None:
        now = time.monotonic()
        state = self.current_payment_state(channel, now, allow_pending=True)
        if not self.can_clear_alarm(channel, now) or state is None or state.event_id != event_id:
            raise ValueError("같은 경보·반품 사건과 현재 안정값을 확인하세요.")
        self._send_baseline_request(channel, quantity, now, alarm_event=event_id)

    def _log_alarm(self, channel: int, event_id: str, due: int, wall_time: str, captured_at: float | None = None) -> None:
        product = self.products.get(channel)
        event = HistoryEvent(f"alarm:{event_id}", "ALARM", channel,
                             product.name if product else "", due or None,
                             "제한시간 초과 또는 재부팅 후 미정산 복구" if due else "연결 후 경보 상태 확인", event_id)
        if self.alarm_events.get(channel) == event_id:
            return
        self.alarm_events[channel] = event_id
        detail = f" · 미정산 {due}개" if due else ""
        self._log(f"CH{channel} 미정산 경보 · 관리자 확인 필요{detail}", "error", wall_time)
        self._queue_history(event, captured_at=captured_at)

    def _payment_link_ready(self, request: PaymentRequest, now: float) -> bool:
        saved = self._active_stock_baseline(request.channel, now)
        return (not self.closing and not self.payment_store_error and self.session is not None and saved is not None
                and request.event_id.startswith(saved.request.token)
                and self.state.link_status(now)[1] == "good")

    def can_retry_payment(self, request: PaymentRequest, now: float) -> bool:
        return (self._payment_link_ready(request, now)
                and self.payment_check_results.get(request.channel) == "NOT_APPLIED")

    def _check_pending_payments(self, now: float) -> None:
        for channel, request in self.pending_payments.items():
            if (channel in self.payment_check_results or now < self.payment_retry_at.get(channel, 0.0)
                    or not self._payment_link_ready(request, now)):
                continue
            self.payment_retry_at[channel] = now + 3.0
            try:
                self.session.check_payment(request)
            except RuntimeError:
                continue
            self.payment_notices[channel] = "보드에 이 거래의 승인 기록을 조회하는 중입니다."
            self.recorder.note("PAY_CHECK_REQUEST", request.command(check=True), connection_id=self.next_session_id,
                               port=self.state.port_name)

    def submit_payment(self, channel: int, event_id: str, barcode: str, quantity: int) -> None:
        now = time.monotonic()
        state = self.current_payment_state(channel, now)
        product = self.products.get(channel)
        if (self.preview or self.closing or self.payment_store_error or channel in self.pending_payments
                or self.accounting_mismatch(channel, now)
                or state is None or state.event_id != event_id or product is None or product.barcode != barcode):
            raise ValueError("연결, 등록 바코드 및 기존 승인 요청을 먼저 확인하세요.")
        request = PaymentRequest.for_product(state, product, quantity)
        self.payment_store.record(request)
        self.pending_payments[channel] = request
        self._send_payment(request)

    def retry_payment(self, channel: int) -> None:
        request = self.pending_payments[channel]
        now = time.monotonic()
        if not self.can_retry_payment(request, now):
            raise ValueError("STM32에서 승인 기록을 먼저 확인하세요.")
        self._send_payment(request)

    def _send_payment(self, request: PaymentRequest) -> None:
        channel = request.channel
        try:
            self.session.send_payment(request)
        except RuntimeError:
            self.payment_notices[channel] = "전송을 시작하지 못했습니다. 보드 승인 기록을 확인합니다."
            raise
        self.payment_check_results.pop(channel, None)
        self.payment_retry_at[channel] = time.monotonic() + 3.0
        self.payment_notices[channel] = "STM32 승인 응답을 기다리는 중입니다."
        self.recorder.note("PAY_REQUEST", request.command(), connection_id=self.next_session_id,
                           port=self.state.port_name)

    def _observe_payment(self, line: str, captured_at: float, wall_time: str) -> None:
        frame = parse_payment(line)
        if isinstance(frame, (PaymentState, AlarmNotice)):
            now = time.monotonic()
            saved = self._active_stock_baseline(frame.channel, now, allow_pending=True)
            if (saved is None or now - captured_at >= 3.0
                    or (frame.event_id != "0" and not frame.event_id.startswith(saved.request.token))):
                return
            if isinstance(frame, AlarmNotice):
                if frame.due <= saved.request.quantity:
                    self._log_alarm(frame.channel, frame.event_id, frame.due, wall_time, captured_at)
            elif max(frame.removed, frame.paid) <= saved.request.quantity:
                self.payment_states[frame.channel] = (captured_at, frame)
                if frame.state == "ALARM":
                    self._log_alarm(frame.channel, frame.event_id, frame.due, wall_time, captured_at)
            return

        request = next((request for request in self.pending_payments.values()
                        if (request.event_id, request.tx_id) == (frame.event_id, frame.tx_id)), None)
        if request is None:
            return
        channel = request.channel
        if isinstance(frame, PaymentCheck):
            self.payment_check_results[channel] = frame.status
            self.payment_notices[channel] = CHECK_RESULTS[frame.status]
            self._log(f"CH{channel} {CHECK_RESULTS[frame.status]} · {request.tx_id}", "info", wall_time)
            return
        if self.payment_store.finish(request, frame):
            self.pending_payments.pop(channel)
            self.payment_retry_at.pop(channel, None)
            self.payment_check_results.pop(channel, None)
            self.payment_states.pop(channel, None)
            self.checkout_refresh_at = 0.0
            if frame.paid is not None:
                key = (channel, request.event_id[:16])
                self.approved_totals[key] = self.approved_totals.get(key, 0) + request.quantity
            text = (f"결제 완료 · {request.name} {request.quantity}개 · {request.unit_price * request.quantity:,}원"
                    if frame.paid is not None else REJECTIONS[frame.error])
        else:
            text = REJECTIONS.get(frame.error, "승인 응답의 수량이 달라 다시 확인이 필요합니다.")
        self.payment_notices[channel] = text
        self._log(f"CH{channel} {text} · {request.tx_id}", "info" if frame.paid is not None else "warning", wall_time)

    def _observe_stock(self, line: str, captured_at: float, wall_time: str) -> None:
        frame = parse_stock(line)
        now = time.monotonic()
        saved = self._active_stock_baseline(frame.channel, now)
        if (now - captured_at >= 5.0 or saved is None or frame.token != saved.request.token
                or frame.quantity > saved.request.quantity):
            return
        token, sequence = self.stock_seen.get(frame.channel, ("", 0))
        if token == frame.token and frame.sequence < sequence:
            return
        if isinstance(frame, StockSnapshot):
            self.stock_updates[frame.channel] = (captured_at, frame)
            self.stock_seen[frame.channel] = (frame.token, frame.sequence)
            return

        previous = frame.quantity + (frame.count if frame.direction == "REMOVE" else -frame.count)
        if not 0 <= previous <= saved.request.quantity:
            return
        if token == frame.token and frame.sequence == sequence:
            return
        self.stock_seen[frame.channel] = (frame.token, frame.sequence)
        direction = "제거" if frame.direction == "REMOVE" else "반환"
        self._log(f"CH{frame.channel} 상품 {frame.count}개 {direction} · 현재 {frame.quantity}개",
                  "info", wall_time)
        product = self.products.get(frame.channel)
        reference = f"{frame.token} / {frame.sequence}"
        self._queue_history(HistoryEvent(f"stock:{frame.token}:{frame.sequence}", frame.direction,
                                         frame.channel, product.name if product else "", frame.count,
                                         f"반영 후 재고 {frame.quantity}개", reference), captured_at=captured_at)

    def open_history(self) -> None:
        if self.preview or self.closing:
            return
        if self.history_dialog is not None:
            self.history_dialog.window.lift()
            self.history_dialog.refresh()
            return
        from history_dialog import HistoryDialog

        self.history_dialog = HistoryDialog(self)

    def open_camera(self):
        if self.preview or self.closing:
            return
        if self.camera_dialog is not None:
            self.camera_dialog.window.lift()
            return
        from camera_dialog import CameraDialog
        self.camera_dialog = CameraDialog(self)

    def open_video_folder(self):
        try:
            self.video_store.directory.mkdir(parents=True, exist_ok=True)
            os.startfile(self.video_store.directory)
        except OSError as exc:
            self._log(f"영상 폴더 열기 실패: {exc}", "warning")

    def _queue_history(self, event: HistoryEvent, *, captured_at: float | None = None) -> None:
        fresh = event.key not in self.history_pending
        self.history_pending.setdefault(event.key, event)
        if fresh and event.kind in ("REMOVE", "ALARM") and not self.preview and not self.closing:
            try:
                self.camera.trigger(event.key, time.monotonic() if captured_at is None else captured_at)
            except Exception as exc:
                self._log(f"사건 영상 요청 실패: {exc}", "warning")

    def _flush_history(self, now: float) -> None:
        if not self.history_pending or now < self.history_retry_at:
            return
        try:
            self.history_store.save(self.history_pending.values())
        except (OSError, sqlite3.Error) as exc:
            if self.history_retry_at == 0.0:
                self._log(f"사건 이력 저장을 다시 시도합니다. {exc}", "warning")
            self.history_retry_at = now + 2.0
        else:
            self.history_pending.clear()
            self.history_retry_at = 0.0

    def _record_history_link(self, now: float) -> None:
        if self.state.phase != "connected":
            return
        text, tone = self.state.link_status(now)
        if tone in ("good", "warning") and (tone == "warning") != self.history_link_delayed:
            self.history_link_delayed = tone == "warning"
            kind = "LINK_DELAY" if self.history_link_delayed else "LINK_RECOVERED"
            self._queue_history(HistoryEvent(token_hex(16), kind, detail=text, reference=self.state.port_name))

    def _render_stock(self, channel: int, now: float, link_tone: str) -> None:
        saved = self._active_stock_baseline(channel, now)
        update = self.stock_updates.get(channel)
        text, tone = "재고 —", "neutral"
        if saved is not None and link_tone == "good":
            text = "재고 수신 대기"
            if update is not None and now - update[0] < 5.0 and update[1].token == saved.request.token:
                frame = update[1]
                if frame.status == "OK":
                    text, tone = f"재고 {frame.quantity}/{saved.request.quantity}개", "good"
                elif frame.status == "WAIT":
                    text = "재고 안정 대기"
                else:
                    text, tone = "수량 확인 필요", "warning"
        state = self.current_payment_state(channel, now, allow_pending=True)
        if state is not None and state.state == "ALARM":
            text, tone = "미정산 경보", "error"
        elif self.basis_mismatch(channel, now):
            text, tone = "진열 기준 불일치", "warning"
        elif self.accounting_mismatch(channel, now):
            text, tone = "결제 기록 불일치", "warning"
        elif (seconds := self.payment_seconds_left(channel, now)) is not None:
            text, tone = f"{text} · {seconds}초", "warning"
        self.stock_labels[channel].configure(text=text, fg=COLORS[tone])

    def _render_calibration(self, now: float, channel: int, raw: int | None) -> None:
        calibration = self.calibrations[channel]
        enabled = (self.state.phase == "connected" and raw is not None and
                   not self.preview and not self.closing)
        self.calibration_buttons[channel].configure(state="normal" if enabled else "disabled")
        weight = calibration.current_g(now) if enabled else None
        out_of_range = weight is not None and abs(weight) > 5000
        stability = calibration.current_stability(now) if self.state.phase == "connected" else None
        self.weight_values[channel].configure(
            text=("범위 확인" if out_of_range else f"{weight:,.1f} g" if weight is not None else "— g"))
        tone = "neutral"
        if out_of_range or (stability is not None and stability.status == "RANGE"):
            note = "추정값이 ±5000g 초과"
            tone = "warning"
        elif not calibration.supported(now):
            note = "STM32 보정 상태 수신 대기"
        elif calibration.status.phase == "RESTORED":
            note = "저장 보정 · 빈 판 확인 필요"
        elif calibration.status.phase == "CHECK":
            note = "저장 보정 · 빈 판 확인 중"
        elif stability is not None and stability.status == "SENSOR":
            note = "센서 신호 확인 필요"
            tone = "warning"
        elif weight is None:
            note = "유효한 g 수신 대기"
        elif stability is not None and stability.mg is not None:
            note = f"안정값 {stability.mg / 1000:,.1f} g"
            tone = "good"
        elif stability is not None and stability.status == "MOVING":
            note = "안정 대기 · 무게 변동"
            tone = "warning"
        elif stability is not None and stability.status == "WAIT":
            note = "안정값 수집 중"
        else:
            note = f"기준 {calibration.status.reference_mg / 1000:g}g"
        if self.recovery_blocked(channel, now):
            note, tone = "사건 저장 오류 · 정산 중지", "warning"
        elif self.recovery_notice(channel, now):
            note, tone = "재부팅 복구 · 정산·재고에서 수량 확인", "warning"
        self.weight_notes[channel].configure(text=note, fg=COLORS[tone])


    def start_csv(self) -> None:
        if self.preview or self.closing:
            return
        try:
            path = self.recorder.start(self.recording_directory,
                                       connection_id=self.next_session_id,
                                       port=self.state.port_name)
        except Exception as exc:
            self._log(f"CSV 시작 실패: {exc}", "error")
            return
        self.csv_last_error = ""
        self.csv_last_link = None
        self.csv_last_raw = None
        self._record_status_changes()
        now = time.monotonic()
        for calibration in self.calibrations.values():
            if calibration.supported(now) and calibration.status_line:
                self.recorder.note("MCU_CAL_SNAPSHOT", calibration.status_line,
                                   connection_id=self.next_session_id, port=self.state.port_name)
        self._log(f"CSV 검사 기록 시작: {path.name}", "info")
        self._render()

    def stop_csv(self) -> None:
        self.recorder.stop()
        self._render()

    def open_csv_folder(self) -> None:
        try:
            self.recording_directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(self.recording_directory))
        except OSError as exc:
            self._log(f"저장 폴더 열기 실패: {exc}", "error")

    def _record_status_changes(self) -> None:
        if not self.recorder.status().accepting:
            return
        now = time.monotonic()
        link = self.state.link_status(now)[0]
        raw = self.state.raw_status(now)[0]
        for kind, current, old in (("LINK_STATE", link, self.csv_last_link),
                                    ("RAW_STATE", raw, self.csv_last_raw)):
            if current != old:
                self.recorder.note(kind, current, connection_id=self.next_session_id,
                                   port=self.state.port_name)
        self.csv_last_link, self.csv_last_raw = link, raw

    def _render_csv(self) -> None:
        status = self.recorder.status()
        self.csv_start_button.configure(state="disabled" if status.alive or self.preview or self.closing else "normal")
        self.csv_stop_button.configure(state="normal" if status.accepting and not self.closing else "disabled")
        self.csv_folder_button.configure(state="disabled" if self.preview or self.closing else "normal")
        color = MUTED
        if self.preview:
            text = "CSV: 미리보기 데이터는 검사 기록으로 저장하지 않습니다"
        elif status.phase == "error":
            text, color = "CSV 저장 오류 · " + status.error, "#B42318"
        elif status.phase == "opening":
            text = "CSV 파일 준비 중..."
        elif status.phase == "recording":
            text, color = f"● CSV 저장 중 · {status.rows:,}행 · {status.path.name}", COLORS["good"]
        elif status.phase == "stopping":
            text = f"CSV 파일 마무리 중 · {status.rows:,}행"
        elif status.phase == "stopped":
            text = f"CSV 저장 완료 · {status.rows:,}행 · {status.path.name}"
        else:
            text = "CSV: 저장 중이 아닙니다 · [CSV 저장 시작]을 누르면 새 파일에 기록합니다"
        self.csv_status_label.configure(text=text, fg=color)
        if status.error and status.error != self.csv_last_error:
            self.csv_last_error = status.error
            self._log(status.error, "error")


    def clear_log(self) -> None:
        self.log_widget.configure(state="normal")
        self.log_widget.delete("1.0", "end")
        self.log_widget.configure(state="disabled")
        self.log_count = 0

    def _log(self, text: str, category="info", wall="") -> None:
        wall = wall or datetime.now().strftime("%H:%M:%S")
        self.log_widget.configure(state="normal")
        self.log_widget.insert("end", f"[{wall}] {text}\n", category)
        self.log_count += 1
        if self.log_count > 500:
            self.log_widget.delete("1.0", "2.0")
            self.log_count = 500
        self.log_widget.see("end")
        self.log_widget.configure(state="disabled")

    def _poll(self) -> None:
        session = self.session
        if session is not None:
            while True:
                try:
                    event = session.control.get_nowait()
                except Empty:
                    break
                if event.session_id != self.next_session_id:
                    continue
                if event.kind == "opened" and self.state.phase == "connecting":
                    self.state.opened(event.captured_at)
                    self._log(f"{event.text} 포트 연결 완료 · PING/PONG 확인 중", "info", event.wall_time)
                elif event.kind == "error":
                    self.session_error = event.text
                    self._reset_board_views()
                    self.state.closed(event.text)
                    self._log(f"통신 오류: {event.text}", "error", event.wall_time)
                    self._queue_history(HistoryEvent(token_hex(16), "LINK_ERROR", detail=event.text,
                                                     reference=event.port or self.state.port_name))
                    self._log("다른 콘솔이 같은 포트를 사용 중인지, USB 연결 상태를 확인하세요.", "info")
                elif event.kind == "closed":
                    self._reset_board_views()
                    self.state.closed(self.session_error)
                    self._log("포트 연결이 종료되었습니다.", "info", event.wall_time)
            for _ in range(200):
                try:
                    event = session.data.get_nowait()
                except Empty:
                    break
                if event.session_id != self.next_session_id or self.state.phase != "connected":
                    continue
                if event.kind == "line":
                    category = self.state.handle_line(event.text, event.captured_at, event.wall_time)
                    if event.text.startswith("SYSTEM,"):
                        try:
                            self._observe_system(event.text, event.captured_at, event.wall_time)
                        except ValueError:
                            self._log(event.text, "warning", event.wall_time)
                        continue
                    if event.text.startswith("RECOVERY,"):
                        try:
                            self._observe_recovery(event.text, event.captured_at, event.wall_time)
                        except ValueError:
                            self._log(event.text, "warning", event.wall_time)
                        continue
                    if event.text.startswith(("STATE,", "ACK,", "PAY_ERR,", "ALARM,", "TX_STATUS,")):
                        try:
                            self._observe_payment(event.text, event.captured_at, event.wall_time)
                        except (sqlite3.Error, ValueError) as exc:
                            self._log(f"결제 응답 처리 실패 · {exc}", "warning", event.wall_time)
                        continue
                    if event.text.startswith(("STOCK,", "STOCK_EVT,")):
                        try:
                            self._observe_stock(event.text, event.captured_at, event.wall_time)
                        except ValueError:
                            self._log(event.text, "warning", event.wall_time)
                        continue
                    channel = None
                    try:
                        if event.text.startswith("BASE,"):
                            self._observe_baseline(event.text, event.captured_at)
                        else:
                            channel = packet_channel(event.text)
                            if channel is not None:
                                self.calibrations[channel].observe(event.text, event.captured_at)
                    except (OSError, sqlite3.Error) as exc:
                        self._log(f"진열 기준 저장 처리 실패 · {exc}", "warning")
                    except ValueError:
                        if channel is not None:
                            calibration = self.calibrations[channel]
                            calibration.stability = None
                            if not event.text.startswith("FILTER,"):
                                calibration.weight = None
                        category = "warning"
                    self._log(event.text, category, event.wall_time)
                else:
                    self._log(event.text, "warning", event.wall_time)
            if session.dropped_events > self.shown_drops:
                self._log(f"화면 처리량 초과로 이전 표시 {session.dropped_events - self.shown_drops}개를 생략했습니다.", "warning")
                self.shown_drops = session.dropped_events
        now = time.monotonic()
        for calibration in self.calibrations.values():
            calibration.check_timeout(now)
        self._check_pending_payments(now)
        self._refresh_checkout(now)
        self._record_history_link(now)
        self._flush_history(now)
        self._record_status_changes()
        camera_status = self.camera.snapshot()
        if camera_status["error"] and camera_status["error"] != self.camera_last_error:
            self.camera_last_error = camera_status["error"]
            self._log(camera_status["error"], "warning")
        self._render()
        if self.closing and (session is None or not session.is_alive or time.monotonic() >= self.close_deadline):
            if not self.csv_stop_on_close:
                self.recorder.stop("window_close")
                self.csv_stop_on_close = True
            if (not self.recorder.status().alive
                    and (not self.camera.is_alive or time.monotonic() >= self.close_deadline + 10.0)):
                self.root.destroy()
                return
        self.root.after(75, self._poll)

    def _render(self) -> None:
        now = time.monotonic()
        camera_status = self.camera.snapshot()
        camera_phase = camera_status["phase"]
        self.camera_button.configure(text="카메라·영상 오류" if camera_status["error"] else
                                     "카메라·영상 ●" if camera_phase == "ready" else "카메라·영상")
        phase = self.state.phase
        phases = {"disconnected": "미연결", "connecting": "연결 중", "connected": "포트 연결됨",
                  "disconnecting": "연결 해제 중", "error": "통신 오류"}
        self.header_status.configure(text="● " + ("미리보기 · 장비 데이터 아님" if self.preview else phases[phase]))
        active = phase in ("connecting", "connected", "disconnecting")
        locked = active or self.closing or self.preview
        self.port_combo.configure(state="disabled" if locked else "readonly")
        self.refresh_button.configure(state="disabled" if locked else "normal")
        self.connect_button.configure(state="disabled" if locked or not self.port_entries else "normal")
        self.disconnect_button.configure(state="normal" if active and phase != "disconnecting" and not self.preview else "disabled")
        for channel, label in self.raw_values.items():
            status, tone = self.state.raw_status(now, channel)
            raw = self.state.current_raw(now, channel)
            label.configure(text=f"{raw:,}" if raw is not None else "—",
                            fg=INK if raw is not None else MUTED)
            self.raw_status_labels[channel].configure(text=status, fg=COLORS[tone])
            frame = self.state.raw_frames.get(channel)
            time_text = f"{frame[2]}  ·  {age_text(now, frame[1])}" if frame else "아직 없음"
            self.raw_times[channel].configure(text=f"마지막 RAW: {time_text}")
            self._render_calibration(now, channel, raw)
        link_label, link_tone = self.state.link_status(now)
        for channel in self.stock_labels:
            self._render_stock(channel, now, link_tone)
        self.link_value.configure(text=link_label, fg=COLORS[link_tone])
        self.link_stats.configure(
            text=f"TEST {self.state.test_count}  ·  PONG {self.state.pong_count}  ·  "
                 f"마지막 PONG {age_text(now, self.state.last_pong_at)}  ·  "
                 f"마지막 패킷 {age_text(now, self.state.last_line_at)}"
        )
        if self.preview:
            detail = "미리보기 데이터입니다. 실제 COM 포트를 열지 않았습니다."
        elif self.state.error_message:
            detail = "연결 실패 또는 끊김 · 포트와 USB 연결을 확인한 뒤 다시 연결하세요."
        elif phase == "connected":
            detail = f"{self.state.port_name} · 전체 수신 {self.state.frame_count}건  ·  PING 2초 / 응답 지연 기준 5초"
        elif phase == "connecting":
            detail = "포트를 여는 중입니다."
        else:
            detail = "포트를 연결하면 RAW 값과 왕복 응답을 표시합니다."
        self.detail.configure(text=detail)
        self._render_system(now)
        if self.camera_dialog is not None:
            self.camera_dialog.refresh()
        if self.calibration_dialog is not None:
            self.calibration_dialog.refresh()
        if self.baseline_dialog is not None:
            self.baseline_dialog.refresh()
        if self.payment_dialog is not None:
            self.payment_dialog.refresh()
        if self.customer_dialog is not None:
            self.customer_dialog.refresh()
        self._render_csv()
        if now - self.last_plot_at >= 0.25:
            self.last_plot_at = now
            for channel in self.plots:
                self._draw_plot(now, channel)

    def _draw_plot(self, now: float, channel: int) -> None:
        canvas = self.plots[channel]
        color = CHANNEL_COLORS[channel]
        canvas.delete("all")
        width, height = max(canvas.winfo_width(), 120), max(canvas.winfo_height(), 80)
        left, right, top, bottom = 65, width - 8, 10, height - 18
        points = [(stamp, value) for stamp, value in self.state.histories[channel] if now - 60 <= stamp <= now]
        valid = [value for _, value in points if value is not None]
        if not valid:
            canvas.create_text(width / 2, height / 2, text="RAW 데이터 수신 후 표시됩니다", fill=MUTED, font=("맑은 고딕", 9))
            return
        low, high = min(valid), max(valid)
        span = max(high - low, 20)
        low, high = low - span * 0.15, high + span * 0.15
        for fraction in (0.0, 0.5, 1.0):
            y = bottom - fraction * (bottom - top)
            canvas.create_line(left, y, right, y, fill="#E8EDF4")
            canvas.create_text(left - 7, y, text=f"{low + fraction * (high - low):.0f}", anchor="e", fill=MUTED, font=("Consolas", 8))
        previous = None
        for stamp, value in points:
            if value is None:
                previous = None
                continue
            x = left + (stamp - (now - 60)) / 60 * (right - left)
            y = bottom - (value - low) / (high - low) * (bottom - top)
            if previous is not None and stamp - previous[2] <= 2.5:
                canvas.create_line(previous[0], previous[1], x, y, fill=color, width=2)
            canvas.create_oval(x - 1.5, y - 1.5, x + 1.5, y + 1.5, fill=color, outline="")
            previous = (x, y, stamp)
        canvas.create_text(left, height - 4, text="60초 전", anchor="w", fill=MUTED, font=("맑은 고딕", 8))
        canvas.create_text(right, height - 4, text="현재", anchor="e", fill=MUTED, font=("맑은 고딕", 8))

    def _preview_data(self) -> None:
        now = time.monotonic()
        self.state.begin("미리보기")
        self.state.opened(now - 60)
        for seconds in range(59, -1, -1):
            self._preview_raw(now - seconds, -seconds)
            self.state.handle_line("UART_TEST,STM32F103RB", now - seconds, "미리보기")
            if seconds % 2 == 0:
                self.state.handle_line("PONG", now - seconds, "미리보기")
        self._log("미리보기 · 실제 보드 데이터가 아닙니다.", "warning")
        self._log("RAW,1,208650,1", "raw")
        self._log("PONG", "pong")
        self.root.after(1000, self._preview_tick)

    def _preview_tick(self) -> None:
        if self.closing:
            return
        now = time.monotonic()
        self.preview_ticks += 1
        self._preview_raw(now, self.preview_ticks)
        self.state.handle_line("UART_TEST,STM32F103RB", now, "미리보기")
        if self.preview_ticks % 2 == 0:
            self.state.handle_line("PONG", now, "미리보기")
        self.root.after(1000, self._preview_tick)

    def _preview_raw(self, now: float, offset: int) -> None:
        for channel, (base, amplitude, period) in enumerate(
            ((208650, 24, 5), (127345, 68, 8), (-89620, 44, 4)), start=1
        ):
            raw = base + round(amplitude * math.sin(offset / period))
            self.state.handle_line(f"RAW,{channel},{raw},1", now, "미리보기")

    def on_close(self) -> None:
        if self.closing:
            return
        self.recorder.note("APP_CLOSE", connection_id=self.next_session_id, port=self.state.port_name)
        self.closing = True
        self.camera.stop(shutdown=True)
        self.close_deadline = time.monotonic() + 3.0
        if self.session is not None:
            self.session.stop()
        self._render()


def launch_gui(*, preview: bool = False) -> int:
    root = tk.Tk()
    AdminWindow(root, preview=preview)
    root.mainloop()
    return 0
