"""Integrated customer checkout window sharing the administrator's serial session."""

import sqlite3
import time
import tkinter as tk
from tkinter import ttk


class CustomerWindow:
    def __init__(self, owner) -> None:
        self.owner = owner
        self.window = tk.Toplevel(owner.root)
        self.window.title("고객 결제")
        self.window.geometry("840x650")
        self.window.minsize(740, 600)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.last_rows = None
        self.row_barcodes = {}
        self.message = ""
        panel = ttk.Frame(self.window, padding=24)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(3, weight=1)
        ttk.Label(panel, text="상품 결제", font=("맑은 고딕", 26, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(panel, text="상품을 꺼낸 뒤 바코드를 스캔해 주세요.").grid(
            row=1, column=0, sticky="w", pady=(4, 18))
        entry_row = ttk.Frame(panel)
        entry_row.grid(row=2, column=0, sticky="ew", pady=(0, 16))
        entry_row.columnconfigure(0, weight=1)
        self.barcode = ttk.Entry(entry_row, font=("Consolas", 18))
        self.barcode.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        for key in ("<Return>", "<KP_Enter>", "<Tab>"):
            self.barcode.bind(key, self.scan)
        self.scan_button = ttk.Button(entry_row, text="상품 추가", command=self.scan)
        self.scan_button.grid(row=0, column=1)

        columns = ("name", "quantity", "price", "subtotal", "result")
        self.table = ttk.Treeview(panel, columns=columns, show="headings", selectmode="browse", height=7)
        self.table.grid(row=3, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=self.table.yview)
        scroll.grid(row=3, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scroll.set)
        for column, title, width in zip(columns, ("상품", "수량", "개당 가격", "금액", "결과"),
                                        (200, 60, 95, 105, 150)):
            self.table.heading(column, text=title)
            self.table.column(column, width=width, minwidth=width,
                              stretch=column == "name", anchor="w" if column == "name" else "center")
        actions = ttk.Frame(panel)
        actions.grid(row=4, column=0, sticky="ew", pady=(10, 6))
        self.remove_button = ttk.Button(actions, text="선택 상품 1개 빼기", command=self.remove_one)
        self.remove_button.pack(side="left")
        self.new_button = ttk.Button(actions, text="새 장바구니", command=self.new_basket)
        self.new_button.pack(side="left", padx=8)
        self.total_label = ttk.Label(panel, font=("맑은 고딕", 23, "bold"))
        self.total_label.grid(row=5, column=0, sticky="e", pady=(10, 5))
        self.status = ttk.Label(panel, wraplength=665, justify="left")
        self.status.grid(row=6, column=0, sticky="w", pady=(6, 10))
        buttons = ttk.Frame(panel)
        buttons.grid(row=7, column=0, sticky="e")
        self.retry_button = ttk.Button(buttons, text="미승인 항목 다시 전송", command=self.retry)
        self.retry_button.pack(side="left", padx=(0, 10))
        self.pay_button = ttk.Button(buttons, text="결제 완료", style="Accent.TButton", command=self.pay)
        self.pay_button.pack(side="left")
        self.refresh()
        self.window.after_idle(self.barcode.focus_set)

    def scan(self, event=None):
        code = self.barcode.get().strip()
        if event is not None and event.keysym == "Tab" and not code:
            return None
        try:
            if not code:
                raise ValueError("바코드 칸을 클릭하고 스캔하세요. 번호가 남으면 Enter 또는 상품 추가를 누르세요.")
            if self.owner.checkout_receipt is not None or self.owner.pending_payments:
                raise ValueError("진행 중인 결제를 먼저 확인해 주세요.")
            if self.owner.payment_store_error or self.owner.checkout_error or self.owner.closing:
                raise ValueError("결제 준비 상태를 관리자에게 확인해 주세요.")
            self.owner.customer_basket.add(code, self.owner.products, self.owner.checkout_states())
        except ValueError as exc:
            self.message = str(exc)
            self.barcode.selection_range(0, "end")
        else:
            self.barcode.delete(0, "end")
            self.message = "상품을 추가했습니다. 수량과 합계 금액을 확인해 주세요."
        self.refresh()
        self.barcode.focus_set()
        return "break"

    def remove_one(self) -> None:
        if self.owner.checkout_receipt is not None:
            return
        selected = self.table.selection()
        barcode = self.row_barcodes.get(selected[0]) if selected else None
        if barcode is not None:
            self.owner.customer_basket.remove_one(barcode)
            self.message = "장바구니 수량을 줄였습니다. 결제하지 않을 상품은 원래 자리에 돌려놓아 주세요."
        self.refresh()
        self.barcode.focus_set()

    def new_basket(self) -> None:
        receipt = self.owner.checkout_receipt
        if receipt is not None and (receipt.pending or self.owner.checkout_error):
            return
        self.owner.checkout_receipt = None
        self.owner.customer_basket.lines.clear()
        self.barcode.delete(0, "end")
        self.message = "새 장바구니입니다. 미승인 상품은 무게 상태를 확인한 뒤 다시 스캔하세요."
        self.refresh()
        self.barcode.focus_set()

    def pay(self) -> None:
        if not self.pay_button.instate(["!disabled"]):
            return
        try:
            self.owner.submit_checkout()
        except (ValueError, RuntimeError, sqlite3.Error) as exc:
            self.message = str(exc)
        else:
            self.message = ""
        self.refresh()

    def retry(self) -> None:
        try:
            self.owner.retry_checkout()
        except (ValueError, RuntimeError, sqlite3.Error) as exc:
            self.message = str(exc)
        self.refresh()

    def refresh(self) -> None:
        receipt = self.owner.checkout_receipt
        basket = self.owner.customer_basket
        now = time.monotonic()
        error = ""
        if basket.lines and receipt is None:
            try:
                basket.validate(self.owner.products, self.owner.checkout_states())
            except ValueError as exc:
                error = str(exc)
        rows, barcodes = [], {}
        if receipt is not None:
            for line in receipt.lines:
                request = line.request
                label = {"PENDING": "승인 확인 중", "APPROVED": "승인 완료", "REJECTED": "미승인 · 관리자 확인"}[line.status]
                if (line.status == "PENDING"
                        and self.owner.payment_check_results.get(request.channel) == "NOT_APPLIED"):
                    label = "미승인 · 재전송 가능"
                rows.append((request.name, f"{request.quantity}개", f"{request.unit_price:,}원",
                             f"{request.unit_price * request.quantity:,}원", label))
            total = receipt.total
            if receipt.approved:
                status = f"결제 완료 · {total:,}원 승인됐습니다. 상품을 가져가세요."
            elif receipt.pending:
                status = f"결제 확인 중 · 승인된 금액 {receipt.approved_amount:,}원 / 전체 {total:,}원"
            else:
                status = (f"일부 상품이 승인되지 않았습니다. 승인된 금액 {receipt.approved_amount:,}원입니다. "
                          "관리자에게 문의하거나 미승인 상품을 새 장바구니에 담아 주세요.")
        else:
            grouped = {}
            for line in basket.lines.values():
                product, quantity = grouped.get(line.product.barcode, (line.product, 0))
                grouped[line.product.barcode] = (product, quantity + line.quantity)
            for barcode, (product, quantity) in grouped.items():
                barcodes[str(len(rows))] = barcode
                rows.append((product.name, f"{quantity}개", f"{product.price_won:,}원",
                             f"{product.price_won * quantity:,}원", "장바구니"))
            total = basket.total
            status = self.message or "상품을 꺼내고 무게가 안정되면 바코드를 스캔해 주세요."
            if error:
                status = error
            elif self.owner.pending_payments:
                status = "이전 결제를 확인 중입니다. 잠시 기다리거나 관리자에게 문의하세요."
            elif self.owner.state.link_status(now)[1] != "good":
                status = "매장 연결을 확인 중입니다. 관리자에게 문의해 주세요."
        if self.owner.checkout_error or self.owner.payment_store_error:
            status = "결제 기록 확인이 필요합니다. 관리자에게 문의하세요."
        row_values = tuple(rows)
        if row_values != self.last_rows:
            self.table.delete(*self.table.get_children())
            for index, values in enumerate(row_values):
                self.table.insert("", "end", iid=str(index), values=values)
            self.last_rows = row_values
        self.row_barcodes = barcodes
        self.total_label.configure(text=f"합계  {total:,}원")
        self.status.configure(text=status)
        healthy = not (self.owner.closing or self.owner.payment_store_error or self.owner.checkout_error)
        editing = healthy and receipt is None and not self.owner.pending_payments
        self.barcode.configure(state="normal" if editing else "disabled")
        self.scan_button.configure(state="normal" if editing else "disabled")
        self.remove_button.configure(state="normal" if editing and basket.lines else "disabled")
        self.pay_button.configure(state="normal" if editing and basket.lines and not error else "disabled")
        self.new_button.configure(state="normal" if healthy and (receipt is None or not receipt.pending) else "disabled")
        can_retry = receipt is not None and any(
            request.tx_id in {line.request.tx_id for line in receipt.lines}
            and self.owner.can_retry_payment(request, now) for request in self.owner.pending_payments.values())
        self.retry_button.configure(state="normal" if healthy and can_retry else "disabled")

    def close(self) -> None:
        self.owner.customer_dialog = None
        self.window.destroy()
