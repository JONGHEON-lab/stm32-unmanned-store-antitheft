"""Product entry for a single selected shelf. Scanning fills the barcode field."""

import sqlite3
import tkinter as tk
from tkinter import ttk

from mcu_calibration import CHANNELS
from product_store import Product, grams_text


class ProductDialog:
    def __init__(self, owner) -> None:
        self.owner = owner
        self.window = tk.Toplevel(owner.root)
        self.window.title("진열대 상품 등록")
        self.window.minsize(560, 430)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(self.window, padding=22)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="진열대 상품 등록", font=("맑은 고딕", 16, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
        ttk.Label(frame, text="진열대").grid(row=1, column=0, sticky="w", padx=(0, 14))
        self.shelf = ttk.Combobox(frame, state="readonly", width=12,
                                  values=tuple(f"CH{ch}" for ch in CHANNELS))
        self.shelf.current(0)
        self.shelf.grid(row=1, column=1, sticky="w", pady=4)
        self.shelf.bind("<<ComboboxSelected>>", self.load_shelf)

        self.name = tk.StringVar(self.window)
        self.barcode = tk.StringVar(self.window)
        self.price = tk.StringVar(self.window)
        self.mass = tk.StringVar(self.window)
        entries = []
        for row, (label, field) in enumerate(
            (("상품명", self.name), ("바코드", self.barcode),
             ("가격 (원)", self.price), ("개당 무게 (g)", self.mass)), start=2
        ):
            ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14))
            entry = ttk.Entry(frame, textvariable=field, width=30)
            entry.grid(row=row, column=1, columnspan=1 if row == 5 else 2, sticky="ew", pady=5)
            entries.append(entry)
        entries[1].bind("<Return>", lambda _: self._after_scan(entries[2]))
        ttk.Button(frame, text="안정값 가져오기", command=self.use_stable_mass).grid(
            row=5, column=2, sticky="e", padx=(8, 0))
        ttk.Label(frame,
                  text="바코드 칸에서 스캔하거나 직접 입력하세요. 안정값을 쓰려면 "
                       "선택한 진열대를 비우고 상품 한 개만 올리세요.",
                  wraplength=485, justify="left").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(12, 4))
        self.status = tk.StringVar(self.window)
        self.status_label = ttk.Label(frame, textvariable=self.status, wraplength=485, justify="left")
        self.status_label.grid(row=7, column=0, columnspan=3, sticky="w", pady=(4, 12))

        buttons = ttk.Frame(frame)
        buttons.grid(row=8, column=0, columnspan=3, sticky="e")
        ttk.Button(buttons, text="상품 저장", style="Accent.TButton", command=self.save).pack(
            side="left", padx=(0, 8))
        ttk.Button(buttons, text="닫기", command=self.close).pack(side="left")
        self.load_shelf()
        entries[0].focus_set()

    @property
    def channel(self) -> int:
        return int(self.shelf.get()[-1])

    def _after_scan(self, next_field: ttk.Entry) -> str:
        next_field.focus_set()
        return "break"

    def show_status(self, message: str, *, error: bool = False) -> None:
        self.status.set(message)
        self.status_label.configure(foreground="#B42318" if error else "#087F5B")

    def load_shelf(self, _event=None) -> None:
        product = self.owner.products.get(self.channel)
        self.name.set(product.name if product else "")
        self.barcode.set(product.barcode if product else "")
        self.price.set(str(product.price_won) if product else "")
        self.mass.set(grams_text(product.unit_mass_mg) if product else "")
        self.show_status(f"CH{self.channel}에 저장된 상품입니다." if product else
                         f"CH{self.channel}에 등록할 상품 정보를 입력하세요.")

    def use_stable_mass(self) -> None:
        mass = self.owner.stable_product_mass(self.channel)
        if mass is None:
            self.show_status("해당 채널에 0g보다 큰 안정값이 필요합니다. 상품 한 개를 올려 기다리거나 직접 입력하세요.",
                             error=True)
            return
        grams = grams_text(mass)
        self.mass.set(grams)
        self.show_status(f"CH{self.channel} 안정값 {grams}g을 입력했습니다. 상품 저장을 눌러 적용하세요.")

    def save(self) -> None:
        try:
            product = Product.from_fields(self.barcode.get(), self.name.get(),
                                          self.price.get(), self.mass.get())
            self.owner.save_product(self.channel, product)
        except ValueError as exc:
            self.show_status(str(exc), error=True)
        except (OSError, sqlite3.Error) as exc:
            self.show_status(f"상품을 저장하지 못했습니다. {exc}", error=True)
        else:
            self.load_shelf()
            self.show_status(f"CH{self.channel} 상품을 저장했습니다.")

    def close(self) -> None:
        self.owner.product_dialog = None
        self.window.destroy()
