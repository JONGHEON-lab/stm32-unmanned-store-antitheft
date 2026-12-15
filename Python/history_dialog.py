"""Administrator history view with a persistent reset of the displayed records."""

from datetime import datetime, timezone
import sqlite3
import tkinter as tk
from tkinter import messagebox, ttk

from payment import REJECTIONS

LABELS = {
    "CAMERA_TEST": "수동 영상 기록",
    "REMOVE": "상품 반출",
    "RETURN": "상품 반환",
    "PAY_PENDING": "결제 승인 미확인",
    "PAY_APPROVED": "결제 승인",
    "PAY_REJECTED": "결제 거절",
    "ALARM": "미정산 경보",
    "ALARM_CLEAR_REQUEST": "경보 해제 요청",
    "ALARM_CLEARED": "경보 해제 완료",
    "ALARM_CLEAR_FAILED": "경보 해제 실패",
    "REVIEW_CLEAR_REQUEST": "반품 재계수 요청",
    "REVIEW_CLEARED": "반품 재계수 완료",
    "REVIEW_CLEAR_FAILED": "반품 재계수 실패",
    "RESTOCK_REQUEST": "재입고 요청",
    "RESTOCK_DONE": "재입고 완료",
    "RESTOCK_FAILED": "재입고 실패",
    "LINK_DELAY": "통신 응답 지연",
    "LINK_RECOVERED": "통신 복구",
    "LINK_ERROR": "포트 오류",
}
FILTERS = {
    "전체": (),
    "반출·반환": ("REMOVE", "RETURN"),
    "반품 확인": ("REVIEW_CLEAR_REQUEST", "REVIEW_CLEARED", "REVIEW_CLEAR_FAILED"),
    "재입고": ("RESTOCK_REQUEST", "RESTOCK_DONE", "RESTOCK_FAILED"),
    "결제": ("PAY_PENDING", "PAY_APPROVED", "PAY_REJECTED"),
    "경보": ("ALARM", "ALARM_CLEAR_REQUEST", "ALARM_CLEARED", "ALARM_CLEAR_FAILED"),
    "통신": ("LINK_DELAY", "LINK_RECOVERED", "LINK_ERROR"),
}


def local_time(value: str) -> str:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def detail_text(row) -> str:
    if row.kind == "CAMERA_TEST":
        return "수동 요청으로 저장한 영상입니다."
    if row.kind == "PAY_APPROVED":
        return f"승인 누계 {row.detail}개"
    if row.kind == "PAY_PENDING":
        return "STM32 승인 확인 대기"
    if row.kind == "PAY_REJECTED":
        return REJECTIONS.get(row.detail, row.detail)
    return row.detail


class HistoryDialog:
    def __init__(self, owner) -> None:
        self.owner = owner
        self.rows = {}
        self.window = tk.Toplevel(owner.root)
        self.window.title("사건 이력")
        self.window.geometry("870x490")
        self.window.minsize(740, 400)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)

        tools = ttk.Frame(panel)
        tools.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        ttk.Label(tools, text="유형").pack(side="left", padx=(0, 6))
        self.kind = ttk.Combobox(tools, state="readonly", values=tuple(FILTERS), width=13)
        self.kind.current(0)
        self.kind.pack(side="left", padx=(0, 14))
        self.kind.bind("<<ComboboxSelected>>", self.refresh)
        ttk.Label(tools, text="진열대").pack(side="left", padx=(0, 6))
        self.shelf = ttk.Combobox(tools, state="readonly", values=("전체", "CH1", "CH2", "CH3"), width=8)
        self.shelf.current(0)
        self.shelf.pack(side="left")
        self.shelf.bind("<<ComboboxSelected>>", self.refresh)
        ttk.Button(tools, text="새로고침", command=self.refresh).pack(side="right")
        self.reset_button = ttk.Button(tools, text="전체 이력 초기화", command=self.reset_history)
        self.reset_button.pack(side="right", padx=(0, 8))

        columns = ("time", "kind", "channel", "name", "quantity", "amount")
        self.table = ttk.Treeview(panel, columns=columns, show="headings", selectmode="browse")
        self.table.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=self.table.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scroll.set)
        labels = ("시각", "기록", "진열대", "상품", "수량", "금액")
        widths = (153, 142, 59, 146, 55, 84)
        for column, label, width in zip(columns, labels, widths):
            self.table.heading(column, text=label)
            self.table.column(column, width=width, minwidth=width, stretch=column == "name",
                              anchor="w" if column in ("time", "kind", "name") else "center")
        self.table.bind("<<TreeviewSelect>>", self.show_detail)
        self.status = ttk.Label(panel)
        self.status.grid(row=2, column=0, sticky="w", pady=(9, 1))
        self.detail = ttk.Label(panel, wraplength=675, justify="left")
        self.detail.grid(row=3, column=0, sticky="w", pady=(0, 3))
        self.video_button = ttk.Button(panel, text="선택 사건 영상 보기", command=self.open_video)
        self.video_button.grid(row=4, column=0, sticky="w", pady=(5, 0))
        self.refresh()

    def open_video(self):
        selected = self.table.selection()
        row = self.rows.get(selected[0]) if selected else None
        if row is not None:
            from video_dialog import VideoDialog
            VideoDialog(self.owner, row.key)

    def refresh(self, _event=None) -> None:
        channel = self.shelf.current() or None
        self.table.delete(*self.table.get_children())
        self.rows.clear()
        self.detail.configure(text="")
        try:
            records = self.owner.history_store.recent(channel=channel, kinds=FILTERS[self.kind.get()])
        except sqlite3.Error as exc:
            self.status.configure(text=f"사건 이력을 읽을 수 없습니다. {exc}")
            return
        for row in records:
            values = (local_time(row.at), LABELS.get(row.kind, row.kind),
                      f"CH{row.channel}" if row.channel else "—", row.product or "—",
                      f"{row.quantity}개" if row.quantity is not None else "—",
                      f"{row.amount:,}원" if row.amount is not None else "—")
            self.rows[self.table.insert("", "end", values=values)] = row
        self.status.configure(text=f"최근 {len(records)}건 표시 · 최대 200건" if records else "조건에 맞는 기록이 없습니다.")

    def show_detail(self, _event=None) -> None:
        selected = self.table.selection()
        row = self.rows.get(selected[0]) if selected else None
        if row is None:
            self.detail.configure(text="")
        else:
            self.detail.configure(text="\n".join(part for part in (detail_text(row), row.reference) if part))

    def reset_history(self) -> None:
        if self.owner.preview or self.owner.closing:
            return
        confirmed = messagebox.askyesno(
            "전체 이력 초기화",
            "모든 채널의 과거 기록을 이력 목록에서 비울까요?\n"
            "현재 필터와 관계없이 전체 채널에 적용됩니다.\n\n"
            "결제 처리용 기록은 보존하며, 승인 미확인 거래는 계속 표시합니다.\n"
            "현재 미정산 수량과 경보는 유지됩니다.",
            parent=self.window)
        if not confirmed:
            return
        pending = tuple(self.owner.history_pending.values())
        try:
            self.owner.history_store.reset(pending)
        except (OSError, sqlite3.Error) as exc:
            self.status.configure(text=f"초기화하지 못했습니다. {exc}")
            return
        for event in pending:
            self.owner.history_pending.pop(event.key, None)
        self.owner.history_retry_at = 0.0
        self.kind.current(0)
        self.shelf.current(0)
        self.refresh()
        self.status.configure(text="초기화 완료 · " + self.status.cget("text"))

    def close(self) -> None:
        self.owner.history_dialog = None
        self.window.destroy()
