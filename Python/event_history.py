"""Persist received shelf incidents and read them alongside existing payment records."""

from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import sqlite3


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class HistoryEvent:
    key: str
    kind: str
    channel: int | None = None
    product: str = ""
    quantity: int | None = None
    detail: str = ""
    reference: str = ""
    at: str = field(default_factory=utc_now)


@dataclass(frozen=True)
class HistoryRow:
    at: str
    kind: str
    channel: int | None
    product: str
    quantity: int | None
    detail: str
    reference: str
    amount: int | None
    key: str = ""


def has_table(db: sqlite3.Connection, name: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def save_events(db: sqlite3.Connection, events) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS event_history (
        event_key TEXT PRIMARY KEY, kind TEXT NOT NULL, channel INTEGER,
        product TEXT NOT NULL, quantity INTEGER, detail TEXT NOT NULL,
        reference TEXT NOT NULL, event_time TEXT NOT NULL
    ) STRICT""")
    db.executemany("""INSERT INTO event_history
        (event_key, kind, channel, product, quantity, detail, reference, event_time)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(event_key) DO NOTHING""",
        ((e.key, e.kind, e.channel, e.product, e.quantity, e.detail, e.reference, e.at) for e in events))


def save_alarm_clear_result(db: sqlite3.Connection, token: str, *, error: str = "") -> None:
    if not has_table(db, "event_history"):
        return
    request = db.execute("""SELECT channel, product, quantity, reference, kind FROM event_history
                            WHERE event_key=? AND kind IN
                            ('ALARM_CLEAR_REQUEST', 'REVIEW_CLEAR_REQUEST', 'RESTOCK_REQUEST')""",
                         (f"clear-request:{token}",)).fetchone()
    if request is not None:
        channel, product, quantity, reference, request_kind = request
        if request_kind == "RESTOCK_REQUEST":
            kind = "RESTOCK_FAILED" if error else "RESTOCK_DONE"
        else:
            prefix = "REVIEW" if request_kind == "REVIEW_CLEAR_REQUEST" else "ALARM"
            kind = prefix + ("_CLEAR_FAILED" if error else "_CLEARED")
        save_events(db, (HistoryEvent(f"clear-result:{token}", kind, channel,
                                      product, quantity, error or "새 진열 기준 저장", reference),))


class HistoryStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def save(self, events) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            save_events(db, events)

    def reset(self, pending_events: tuple[HistoryEvent, ...] = ()) -> tuple[int, int]:
        if not self.path.exists() and not pending_events:
            return 0, 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=0.25)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if pending_events:
                save_events(db, pending_events)
            db.execute("""CREATE TABLE IF NOT EXISTS history_hidden (
                source TEXT NOT NULL CHECK(source IN ('event', 'payment')),
                record_id TEXT NOT NULL, PRIMARY KEY(source, record_id)
            ) STRICT""")
            events, payments = 0, 0
            if has_table(db, "event_history"):
                events = db.execute("""INSERT INTO history_hidden(source, record_id)
                    SELECT 'event', event_key FROM event_history WHERE 1
                    ON CONFLICT(source, record_id) DO NOTHING""").rowcount
            if has_table(db, "payments"):
                payments = db.execute("""INSERT INTO history_hidden(source, record_id)
                    SELECT 'payment', tx_id FROM payments WHERE status != 'PENDING'
                    ON CONFLICT(source, record_id) DO NOTHING""").rowcount
            return events, payments

    def recent(self, *, channel: int | None = None, kinds: tuple[str, ...] = ()) -> list[HistoryRow]:
        if not self.path.exists():
            return []
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            db.execute("BEGIN")
            sources = []
            hidden = has_table(db, "history_hidden")
            if has_table(db, "event_history"):
                event_filter = (""" WHERE NOT EXISTS (SELECT 1 FROM history_hidden h
                    WHERE h.source='event' AND h.record_id=e.event_key)""" if hidden else "")
                sources.append("""SELECT event_time, kind, channel, product, quantity, detail,
                                         reference, NULL, event_key FROM event_history e""" + event_filter)
            if has_table(db, "payments"):
                checkout_join = ""
                reference = "p.event_id || ' / ' || p.tx_id"
                if has_table(db, "checkout_items"):
                    checkout_join = " LEFT JOIN checkout_items c ON c.tx_id=p.tx_id"
                    reference = "COALESCE(c.checkout_id || ' / ', '') || " + reference
                payment_filter = (""" WHERE NOT EXISTS (SELECT 1 FROM history_hidden h
                    WHERE h.source='payment' AND h.record_id=p.tx_id)""" if hidden else "")
                sources.append("""SELECT COALESCE(p.finished_at, p.created_at), 'PAY_' || p.status,
                    p.channel, p.name, p.quantity, COALESCE(p.result, ''), """ + reference + """,
                    p.unit_price * p.quantity, p.tx_id FROM payments p""" + checkout_join + payment_filter)
            if not sources:
                return []
            conditions, params = [], []
            if channel is not None:
                conditions.append("channel = ?")
                params.append(channel)
            if kinds:
                conditions.append("kind IN (" + ", ".join("?" for _ in kinds) + ")")
                params.extend(kinds)
            where = " WHERE " + " AND ".join(conditions) if conditions else ""
            query = """WITH history(event_time, kind, channel, product, quantity, detail, reference, amount, id) AS (
                """ + " UNION ALL ".join(sources) + """)
                SELECT event_time, kind, channel, product, quantity, detail, reference, amount, id
                FROM history""" + where + " ORDER BY julianday(event_time) DESC, id DESC LIMIT 200"
            return [HistoryRow(*row) for row in db.execute(query, params)]
