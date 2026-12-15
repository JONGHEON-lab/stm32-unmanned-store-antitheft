"""SQLite product catalog and one product assignment per shelf channel."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3

from event_history import HistoryEvent, save_alarm_clear_result, save_events
from mcu_calibration import CHANNELS, MAX_REFERENCE_MG, reference_mg
from shelf_baseline import ShelfActive, ShelfRecord, ShelfRequest


@dataclass(frozen=True)
class Product:
    barcode: str
    name: str
    price_won: int
    unit_mass_mg: int

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[!-~]{1,64}", self.barcode):
            raise ValueError("바코드는 공백 없이 영문·숫자·기호를 64자까지 입력하세요.")
        if not 1 <= len(self.name) <= 60 or not self.name.isprintable():
            raise ValueError("상품명을 1~60자로 입력하세요.")
        if type(self.price_won) is not int or not 0 <= self.price_won <= 999_999_999:
            raise ValueError("가격은 0원 이상의 정수로 입력하세요.")
        if type(self.unit_mass_mg) is not int or not 0 < self.unit_mass_mg <= MAX_REFERENCE_MG:
            raise ValueError("개당 무게는 0g 초과 5000g 이하여야 합니다.")

    @classmethod
    def from_fields(cls, barcode: str, name: str, price: str, grams: str) -> "Product":
        price = price.strip()
        if not re.fullmatch(r"(?:[0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2})", price):
            raise ValueError("가격은 0원 이상의 정수로 입력하세요.")
        try:
            mass_mg = reference_mg(grams)
        except ValueError as exc:
            raise ValueError("개당 무게를 g 단위로 입력하세요. 0g 초과 5000g 이하, 소수점 3자리까지 가능합니다.") from exc
        return cls(barcode.strip(), name.strip(), int(price.replace(",", "")), mass_mg)


def grams_text(mg: int) -> str:
    """Format an integer mg value for editing in a g input field."""
    return f"{mg / 1000:.3f}".rstrip("0").rstrip(".")


class ProductStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    @staticmethod
    def _select_assignments(db: sqlite3.Connection) -> dict[int, Product]:
        rows = db.execute("""
            SELECT s.channel, p.barcode, p.name, p.price_won, p.unit_mass_mg
            FROM shelf_products AS s JOIN products AS p USING (barcode)
            ORDER BY s.channel
        """)
        return {channel: Product(barcode, name, price, mass) for channel, barcode, name, price, mass in rows}

    def load_assignments(self) -> dict[int, Product]:
        if not self.path.exists():
            return {}
        # A read should not create or replace an existing catalog.
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            return self._select_assignments(db)

    @staticmethod
    def _has_baseline_table(db: sqlite3.Connection) -> bool:
        return db.execute("""
            SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'shelf_baselines'
        """).fetchone() is not None

    def load_baselines(self) -> dict[tuple[int, str], ShelfRecord]:
        if not self.path.exists():
            return {}
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            if not self._has_baseline_table(db):
                return {}
            rows = db.execute("""
                SELECT b.channel, b.status, b.token, b.barcode, b.quantity, b.unit_mg, b.total_mg
                FROM shelf_baselines AS b
                JOIN shelf_products AS s ON s.channel = b.channel AND s.barcode = b.barcode
                JOIN products AS p ON p.barcode = s.barcode AND p.unit_mass_mg = b.unit_mg
            """)
            return {
                (ch, status): ShelfRecord(ShelfRequest(ch, token, qty, unit), barcode, total)
                for ch, status, token, barcode, qty, unit, total in rows
            }

    def queue_baseline(self, request: ShelfRequest, product: Product, *,
                       alarm_event: str = "", review_clear: bool = False, restock_basis: str = "") -> ShelfRecord:
        record = ShelfRecord(request, product.barcode)
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = self._select_assignments(db).get(request.channel)
            if (current is None or current.barcode != product.barcode
                    or current.unit_mass_mg != request.unit_mg):
                raise ValueError("진열대 상품 정보가 변경됐습니다. 상품과 개당 무게를 다시 확인하세요.")
            db.execute("""
                CREATE TABLE IF NOT EXISTS shelf_baselines (
                    channel INTEGER NOT NULL CHECK(channel BETWEEN 1 AND 3),
                    status TEXT NOT NULL CHECK(status IN ('pending', 'confirmed')),
                    token TEXT UNIQUE NOT NULL CHECK(length(token) = 16),
                    barcode TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK(quantity BETWEEN 0 AND 999),
                    unit_mg INTEGER NOT NULL CHECK(unit_mg BETWEEN 1 AND 5000000),
                    total_mg INTEGER CHECK(total_mg BETWEEN -5000000 AND 5000000),
                    PRIMARY KEY(channel, status),
                    CHECK((status = 'pending' AND total_mg IS NULL)
                          OR (status = 'confirmed' AND total_mg IS NOT NULL))
                ) STRICT
            """)
            db.execute("""
                INSERT INTO shelf_baselines (channel, status, token, barcode, quantity, unit_mg, total_mg)
                VALUES (?, 'pending', ?, ?, ?, ?, NULL)
                ON CONFLICT(channel, status) DO UPDATE SET token = excluded.token,
                    barcode = excluded.barcode, quantity = excluded.quantity, unit_mg = excluded.unit_mg
            """, (request.channel, request.token, record.barcode, request.quantity, request.unit_mg))
            if alarm_event or restock_basis:
                kind = "RESTOCK_REQUEST" if restock_basis else (
                    "REVIEW_CLEAR_REQUEST" if review_clear else "ALARM_CLEAR_REQUEST")
                save_events(db, (HistoryEvent(f"clear-request:{request.token}", kind,
                                              request.channel, current.name, request.quantity,
                                              "관리자가 실제 수량을 입력", restock_basis or alarm_event),))
        return record

    def confirm_baseline(self, active: ShelfActive) -> ShelfRecord | None:
        request = active.request
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            pending = db.execute("""
                SELECT b.barcode FROM shelf_baselines AS b
                JOIN shelf_products AS s ON s.channel = b.channel AND s.barcode = b.barcode
                JOIN products AS p ON p.barcode = s.barcode AND p.unit_mass_mg = b.unit_mg
                WHERE b.channel = ? AND b.status = 'pending' AND b.token = ?
                  AND b.quantity = ? AND b.unit_mg = ?
            """, (request.channel, request.token, request.quantity, request.unit_mg)).fetchone()
            if pending is None:
                return None
            db.execute("DELETE FROM shelf_baselines WHERE channel = ? AND status = 'confirmed'",
                       (request.channel,))
            db.execute("""
                UPDATE shelf_baselines SET status = 'confirmed', total_mg = ?
                WHERE channel = ? AND status = 'pending' AND token = ?
            """, (active.total_mg, request.channel, request.token))
            save_alarm_clear_result(db, request.token)
            return ShelfRecord(request, pending[0], active.total_mg)

    def discard_baseline_request(self, request: ShelfRequest, *, error: str = "") -> None:
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            deleted = db.execute("DELETE FROM shelf_baselines WHERE channel = ? AND status = 'pending' AND token = ?",
                                 (request.channel, request.token))
            if deleted.rowcount and error:
                save_alarm_clear_result(db, request.token, error=error)

    def save_assignment(self, channel: int, product: Product) -> dict[int, Product]:
        if type(channel) is not int or channel not in CHANNELS:
            raise ValueError("진열대 CH1, CH2, CH3 중 하나를 선택하세요.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    barcode TEXT PRIMARY KEY NOT NULL,
                    name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 60),
                    price_won INTEGER NOT NULL CHECK(price_won BETWEEN 0 AND 999999999),
                    unit_mass_mg INTEGER NOT NULL CHECK(unit_mass_mg BETWEEN 1 AND 5000000)
                ) STRICT
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS shelf_products (
                    channel INTEGER PRIMARY KEY CHECK(channel BETWEEN 1 AND 3),
                    barcode TEXT NOT NULL REFERENCES products(barcode)
                ) STRICT
            """)
            shared = db.execute("""
                SELECT s.channel, p.name, p.price_won, p.unit_mass_mg
                FROM shelf_products AS s JOIN products AS p USING (barcode)
                WHERE s.barcode = ? AND s.channel <> ? ORDER BY s.channel LIMIT 1
            """, (product.barcode, channel)).fetchone()
            details = (product.name, product.price_won, product.unit_mass_mg)
            if shared is not None and shared[1:] != details:
                raise ValueError(f"같은 바코드가 CH{shared[0]}에 다른 정보로 등록돼 있습니다. "
                                 "기존 상품의 이름·가격·개당 무게와 맞춰 주세요.")
            db.execute("""
                INSERT INTO products (barcode, name, price_won, unit_mass_mg)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(barcode) DO UPDATE SET name = excluded.name,
                    price_won = excluded.price_won, unit_mass_mg = excluded.unit_mass_mg
            """, (product.barcode, *details))
            db.execute("""
                INSERT INTO shelf_products (channel, barcode) VALUES (?, ?)
                ON CONFLICT(channel) DO UPDATE SET barcode = excluded.barcode
            """, (channel, product.barcode))
            if self._has_baseline_table(db):
                db.execute("""
                    DELETE FROM shelf_baselines WHERE channel = ? AND (barcode <> ? OR unit_mg <> ?)
                """, (channel, product.barcode, product.unit_mass_mg))
            return self._select_assignments(db)
