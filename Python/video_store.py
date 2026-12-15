"""Durable links from existing incident keys to local video files."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3


@dataclass(frozen=True)
class VideoClip:
    clip_id: str
    relative_path: str
    status: str
    detail: str
    started_at: str
    ended_at: str
    frame_count: int
    camera: str


class VideoStore:
    def __init__(self, database: Path, directory: Path) -> None:
        self.database = database
        self.directory = directory

    def _connect(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(self.database, timeout=0.25)

    @staticmethod
    def _schema(db) -> None:
        db.execute("""CREATE TABLE IF NOT EXISTS video_clips (
            clip_id TEXT PRIMARY KEY, relative_path TEXT NOT NULL, status TEXT NOT NULL,
            detail TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT NOT NULL,
            frame_count INTEGER NOT NULL, camera TEXT NOT NULL
        ) STRICT""")
        db.execute("""CREATE TABLE IF NOT EXISTS video_event_links (
            event_key TEXT NOT NULL, clip_id TEXT NOT NULL,
            PRIMARY KEY(event_key, clip_id)
        ) STRICT""")

    def reserve(self, clip: VideoClip, keys: tuple[str, ...]) -> None:
        with closing(self._connect()) as db, db:
            self._schema(db)
            db.execute("INSERT INTO video_clips VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(clip_id) DO NOTHING",
                       (clip.clip_id, clip.relative_path, clip.status, clip.detail, clip.started_at,
                        clip.ended_at, clip.frame_count, clip.camera))
            db.executemany("INSERT INTO video_event_links VALUES (?,?) ON CONFLICT DO NOTHING",
                           ((key, clip.clip_id) for key in keys))

    def finish(self, clip: VideoClip) -> None:
        with closing(self._connect()) as db, db:
            changed = db.execute("""UPDATE video_clips SET status=?, detail=?, started_at=?, ended_at=?, frame_count=?
                          WHERE clip_id=?""", (clip.status, clip.detail, clip.started_at,
                                               clip.ended_at, clip.frame_count, clip.clip_id))
            if changed.rowcount != 1:
                raise ValueError('연결할 영상 저장 요청이 없습니다.')

    def interrupted(self) -> None:
        if not self.database.exists():
            return
        with closing(self._connect()) as db, db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='video_clips'").fetchone():
                db.execute("""UPDATE video_clips SET status='FAILED', detail='이전 실행에서 저장 완료를 확인하지 못했습니다.'
                              WHERE status='RECORDING'""")

    def for_event(self, event_key: str) -> list[VideoClip]:
        if not event_key or not self.database.exists():
            return []
        with closing(sqlite3.connect(self.database.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.25)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='video_event_links'").fetchone():
                return []
            keys = [event_key]
            event = event_key[6:] if re.fullmatch(r'alarm:[0-9a-f]{24}', event_key) else ''
            if re.fullmatch(r'T[0-9]{3}[0-9a-f]{10}', event_key) and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='payments'").fetchone():
                row = db.execute('SELECT event_id FROM payments WHERE tx_id=?', (event_key,)).fetchone()
                event = row[0] if row is not None and re.fullmatch(r'[0-9a-f]{24}', row[0]) else ''
            if event:
                keys.append(f'alarm:{event}')
                keys.append(f'stock:{event[:16]}:{int(event[16:], 16)}')
            placeholders = ','.join('?' for _ in keys)
            return [VideoClip(*row) for row in db.execute(f"""
                SELECT DISTINCT c.* FROM video_clips c JOIN video_event_links l USING(clip_id)
                WHERE l.event_key IN ({placeholders}) ORDER BY c.started_at DESC, c.clip_id DESC""", keys)]

    def file_for(self, clip: VideoClip) -> Path:
        relative = Path(clip.relative_path)
        if relative.is_absolute() or relative.drive or relative.suffix.lower() != '.avi':
            raise ValueError('잘못된 영상 파일 경로입니다.')
        path = (self.directory / relative).resolve()
        if not path.is_relative_to(self.directory.resolve()):
            raise ValueError('영상 저장 폴더 밖의 파일입니다.')
        if clip.status not in ('READY', 'PARTIAL') or not path.is_file():
            raise ValueError('재생할 수 있는 저장 영상이 없습니다.')
        return path
