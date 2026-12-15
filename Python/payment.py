"""Payment protocol and durable PC approval records."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import re
from secrets import token_hex
import sqlite3

from product_store import Product

EVENT_ID = re.compile(r"[0-9a-f]{24}")
TX_ID = re.compile(r"T[0-9]{3}[0-9a-f]{10}")
REJECTIONS = {
    "STORAGE": "STM32 승인 저장 결과를 확인하지 못했습니다. 재연결 후 같은 거래번호로 승인 기록을 확인합니다.",
    "ALARM": "시간이 초과됐습니다. 경보를 확인하세요.",
    "BASIS": "보드의 진열 기준이 달라 승인을 확인할 수 없습니다.",
    "STALE": "보드의 결제 수량이 달라 승인을 확인할 수 없습니다.",
    "TXID": "거래번호의 응답이 요청과 일치하지 않습니다.",
    "CLOSED": "상품이 반환되었거나 제거 사건이 종료됐습니다.",
    "WAIT": "무게 확인 후 같은 거래번호로 다시 확인하세요.",
    "LINK": "통신 연결을 확인한 후 다시 시도하세요.",
    "QTY": "결제 수량이 남은 미정산 수량을 초과합니다.",
    "SKU": "상품의 진열대가 결제 요청과 일치하지 않습니다.",
}
FINAL_REJECTIONS = {"ALARM", "CLOSED", "QTY", "SKU"}
CHECK_RESULTS = {
    "NOT_APPLIED": "보드에 승인 기록이 없습니다. 같은 결제를 다시 전송할 수 있습니다.",
    "UNKNOWN": "보드의 누적 수량이 달라 이 거래의 승인을 확인할 수 없습니다.",
    "BASIS": REJECTIONS["BASIS"],
    "TXID": REJECTIONS["TXID"],
    "SKU": REJECTIONS["SKU"],
}


def _quantity(field: str) -> int:
    if not re.fullmatch(r"[0-9]{1,3}", field):
        raise ValueError("Invalid payment quantity")
    return int(field)


@dataclass(frozen=True)
class PaymentState:
    event_id: str
    channel: int
    state: str
    removed: int
    paid: int
    remaining_ms: int | None = None

    @property
    def due(self) -> int:
        return max(0, self.removed - self.paid)


@dataclass(frozen=True)
class PaymentReply:
    event_id: str
    tx_id: str
    paid: int | None
    error: str = ""


@dataclass(frozen=True)
class PaymentCheck:
    event_id: str
    tx_id: str
    status: str


@dataclass(frozen=True)
class AlarmNotice:
    event_id: str
    channel: int
    due: int


@dataclass(frozen=True)
class PaymentRequest:
    event_id: str
    channel: int
    tx_id: str
    quantity: int
    barcode: str
    name: str
    unit_price: int

    @classmethod
    def for_product(cls, state: PaymentState, product: Product, quantity: int) -> "PaymentRequest":
        if state.state != "PENDING" or not 1 <= quantity <= state.due:
            raise ValueError("수량은 미정산 수량 이내로 입력하세요.")
        return cls(state.event_id, state.channel, f"T{state.paid:03d}{token_hex(5)}",
                   quantity, product.barcode, product.name, product.price_won)

    @property
    def expected_paid(self) -> int:
        return int(self.tx_id[1:4]) + self.quantity

    def command(self, *, check: bool = False) -> str:
        sku = "ABC"[self.channel - 1]
        action = "PAY_CHECK" if check else "PAY"
        return f"{action},{self.event_id},{self.channel},{sku},{self.quantity},{self.tx_id}"


@dataclass(frozen=True)
class CheckoutLine:
    request: PaymentRequest
    status: str
    result: str


@dataclass(frozen=True)
class CheckoutReceipt:
    checkout_id: str
    total: int
    lines: tuple[CheckoutLine, ...]

    @property
    def pending(self) -> bool:
        return any(line.status == "PENDING" for line in self.lines)

    @property
    def approved(self) -> bool:
        return bool(self.lines) and all(line.status == "APPROVED" for line in self.lines)

    @property
    def approved_amount(self) -> int:
        return sum(line.request.unit_price * line.request.quantity for line in self.lines if line.status == "APPROVED")


def parse_payment(line: str) -> PaymentState | PaymentReply | PaymentCheck | AlarmNotice:
    fields = line.split(",")
    if len(fields) in (6, 7) and fields[0] == "STATE":
        _, event, channel, state, removed, paid = fields[:6]
        remaining = None
        if len(fields) == 7:
            if not re.fullmatch(r"[0-9]{1,6}", fields[6]):
                raise ValueError("Invalid alarm countdown")
            remaining = int(fields[6])
            if remaining > 600000 or (state != "PENDING" and remaining != 0):
                raise ValueError("Invalid alarm countdown")
        if (channel in ("1", "2", "3") and state in ("NORMAL", "PENDING", "REVIEW", "ALARM")
                and (EVENT_ID.fullmatch(event) or event == "0")):
            removed, paid = _quantity(removed), _quantity(paid)
            if ((state == "NORMAL" and removed == paid)
                    or (state == "PENDING" and event != "0" and removed > paid)
                    or state == "REVIEW" or (state == "ALARM" and event != "0")):
                return PaymentState(event, int(channel), state, removed, paid, remaining)
    if (len(fields) == 4 and fields[0] == "ALARM" and EVENT_ID.fullmatch(fields[1])
            and fields[2] in ("1", "2", "3") and (due := _quantity(fields[3]))):
        return AlarmNotice(fields[1], int(fields[2]), due)
    if len(fields) == 4 and EVENT_ID.fullmatch(fields[1]) and TX_ID.fullmatch(fields[2]):
        kind, event, tx, result = fields
        if kind == "ACK":
            return PaymentReply(event, tx, _quantity(result))
        if kind == "PAY_ERR" and result in REJECTIONS:
            return PaymentReply(event, tx, None, result)
        if kind == "TX_STATUS" and result in CHECK_RESULTS:
            return PaymentCheck(event, tx, result)
    raise ValueError("Invalid payment frame")


class PaymentStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def pending(self) -> dict[int, PaymentRequest]:
        if not self.path.exists():
            return {}
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='payments'").fetchone() is None:
                return {}
            rows = db.execute("""SELECT event_id, channel, tx_id, quantity, barcode, name, unit_price
                                 FROM payments WHERE status='PENDING'""")
            return {row[1]: PaymentRequest(*row) for row in rows}

    def approved_totals(self) -> dict[tuple[int, str], int]:
        if not self.path.exists():
            return {}
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='payments'").fetchone() is None:
                return {}
            rows = db.execute("""SELECT channel, substr(event_id, 1, 16) AS basis, SUM(quantity)
                                 FROM payments WHERE status='APPROVED'
                                 GROUP BY channel, basis""")
            return {(channel, basis): total for channel, basis, total in rows}

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection) -> None:
        db.execute("""CREATE TABLE IF NOT EXISTS payments (
                event_id TEXT NOT NULL, channel INTEGER NOT NULL, tx_id TEXT PRIMARY KEY,
                quantity INTEGER NOT NULL, barcode TEXT NOT NULL, name TEXT NOT NULL,
                unit_price INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT,
                result TEXT
            )""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS payments_pending_channel
                          ON payments(channel) WHERE status='PENDING'""")

    @staticmethod
    def _insert(db: sqlite3.Connection, request: PaymentRequest) -> None:
        db.execute("""INSERT INTO payments(event_id, channel, tx_id, quantity, barcode, name, unit_price)
                          VALUES (?, ?, ?, ?, ?, ?, ?)""",
                       (request.event_id, request.channel, request.tx_id, request.quantity,
                        request.barcode, request.name, request.unit_price))

    def record(self, request: PaymentRequest) -> None:
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            self._ensure_schema(db)
            self._insert(db, request)

    def record_checkout(self, requests: tuple[PaymentRequest, ...]) -> str:
        if not 1 <= len(requests) <= 3 or len({r.channel for r in requests}) != len(requests):
            raise ValueError("장바구니의 상품 구성을 확인하세요.")
        checkout_id = "C" + token_hex(12)
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._ensure_schema(db)
            db.execute("""CREATE TABLE IF NOT EXISTS checkouts (
                checkout_id TEXT PRIMARY KEY, total INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS checkout_items (
                checkout_id TEXT NOT NULL, tx_id TEXT NOT NULL UNIQUE,
                PRIMARY KEY(checkout_id, tx_id)
            )""")
            db.execute("INSERT INTO checkouts(checkout_id, total) VALUES (?, ?)",
                       (checkout_id, sum(r.unit_price * r.quantity for r in requests)))
            for request in requests:
                current = db.execute("""SELECT p.barcode, p.name, p.price_won FROM shelf_products s
                    JOIN products p USING(barcode) JOIN shelf_baselines b
                    ON b.channel=s.channel AND b.status='confirmed' AND b.barcode=p.barcode
                    AND b.unit_mg=p.unit_mass_mg
                    WHERE s.channel=? AND b.token=?""", (request.channel, request.event_id[:16])).fetchone()
                if current != (request.barcode, request.name, request.unit_price):
                    raise ValueError("상품 등록이나 진열 기준이 변경됐습니다. 상품을 다시 확인하세요.")
                self._insert(db, request)
                db.execute("INSERT INTO checkout_items(checkout_id, tx_id) VALUES (?, ?)", (checkout_id, request.tx_id))
        return checkout_id

    def latest_pending_checkout(self) -> str | None:
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='checkout_items'").fetchone() is None:
                return None
            row = db.execute("""SELECT c.checkout_id FROM checkouts c JOIN checkout_items i USING(checkout_id)
                JOIN payments p USING(tx_id) WHERE p.status='PENDING' ORDER BY c.rowid DESC LIMIT 1""").fetchone()
            return row[0] if row else None

    def checkout(self, checkout_id: str) -> CheckoutReceipt:
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            row = db.execute("SELECT total FROM checkouts WHERE checkout_id=?", (checkout_id,)).fetchone()
            if row is None:
                raise ValueError("결제 기록을 찾을 수 없습니다.")
            lines = db.execute("""SELECT p.event_id, p.channel, p.tx_id, p.quantity, p.barcode, p.name,
                p.unit_price, p.status, COALESCE(p.result, '') FROM checkout_items i
                JOIN payments p USING(tx_id) WHERE i.checkout_id=? ORDER BY p.channel""", (checkout_id,))
            return CheckoutReceipt(checkout_id, row[0],
                                   tuple(CheckoutLine(PaymentRequest(*line[:7]), *line[7:]) for line in lines))

    def finish(self, request: PaymentRequest, reply: PaymentReply) -> bool:
        if (request.event_id, request.tx_id) != (reply.event_id, reply.tx_id):
            return False
        if reply.paid == request.expected_paid:
            status, result = "APPROVED", str(reply.paid)
        elif reply.paid is None and reply.error in FINAL_REJECTIONS:
            status, result = "REJECTED", reply.error
        else:
            return False
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            updated = db.execute("""UPDATE payments SET status=?, result=?, finished_at=CURRENT_TIMESTAMP
                                    WHERE tx_id=? AND status='PENDING'""", (status, result, reply.tx_id))
            return updated.rowcount == 1
