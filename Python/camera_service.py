"""Explicitly enabled camera capture and bounded incident clips, independent of UART."""

from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Full, Queue
from secrets import token_hex
import shutil
import sqlite3
import threading
import time

from video_store import VideoClip, VideoStore

PRE_SECONDS = 10.0
POST_SECONDS = 10.0
MAX_SECONDS = 60.0
FPS = 10
RING_BYTES = 16 * 1024 * 1024
CLIP_BYTES = 64 * 1024 * 1024
STORAGE_BYTES = 2 * 1024 * 1024 * 1024
MIN_FREE_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class CameraDevice:
    index: int
    backend: int
    name: str
    path: str = ''


def camera_devices() -> tuple[CameraDevice, ...]:
    import cv2
    from cv2_enumerate_cameras import enumerate_cameras
    return tuple(CameraDevice(c.index, c.backend, c.name, c.path or '')
                 for c in enumerate_cameras(cv2.CAP_DSHOW))


def resolve_device(selected: CameraDevice, available: tuple[CameraDevice, ...]) -> CameraDevice:
    if selected.path:
        matches = [d for d in available if d.backend == selected.backend and d.path.casefold() == selected.path.casefold()]
    else:
        matches = [d for d in available if (d.index, d.backend, d.name) == (selected.index, selected.backend, selected.name)]
    if len(matches) != 1:
        raise OSError('선택한 카메라 연결이 바뀌었습니다. 목록을 새로고침하고 다시 선택하세요.')
    return matches[0]


@dataclass(frozen=True)
class Frame:
    at: float
    utc: str
    jpeg: bytes


class FrameRing:
    def __init__(self, seconds=PRE_SECONDS, byte_limit=RING_BYTES):
        self.seconds, self.byte_limit = seconds, byte_limit
        self.frames = deque()
        self.bytes = 0

    def add(self, frame: Frame) -> None:
        self.frames.append(frame)
        self.bytes += len(frame.jpeg)
        while self.frames and (self.bytes > self.byte_limit or self.frames[0].at < frame.at - self.seconds):
            self.bytes -= len(self.frames.popleft().jpeg)

    def since(self, at: float) -> list[Frame]:
        return [frame for frame in self.frames if frame.at >= at]


@dataclass
class ClipBatch:
    clip: VideoClip
    frames: list[Frame]
    event_at: float
    deadline: float
    maximum: float
    keys: list[str] = field(default_factory=list)
    bytes: int = 0
    reason: str = ''


class ClipAssembler:
    def __init__(self):
        self.ring = FrameRing()
        self.current: ClipBatch | None = None
        self.seen = deque(maxlen=1000)

    def trigger(self, key: str, at: float, camera: str) -> tuple[ClipBatch | None, bool]:
        if key in self.seen:
            return None, False
        self.seen.append(key)
        completed = None
        if self.current is not None and (at > self.current.deadline or at + POST_SECONDS > self.current.maximum):
            completed, self.current = self.current, None
        if self.current is None:
            frames = self.ring.since(at - PRE_SECONDS)
            now = datetime.now(timezone.utc)
            local = now.astimezone()
            clip_id = token_hex(16)
            relative = f'{local:%Y-%m-%d}/{local:%H%M%S}_{clip_id}.avi'
            clip = VideoClip(clip_id, relative, 'RECORDING', '', now.isoformat(timespec='milliseconds'), '', 0, camera)
            self.current = ClipBatch(clip, frames, at, at + POST_SECONDS,
                                     at - PRE_SECONDS + MAX_SECONDS, [], sum(len(f.jpeg) for f in frames))
        else:
            self.current.deadline = max(self.current.deadline, at + POST_SECONDS)
        self.current.keys.append(key)
        return completed, True

    def add(self, frame: Frame) -> ClipBatch | None:
        self.ring.add(frame)
        batch = self.current
        if batch is None:
            return None
        if frame.at <= batch.deadline and (not batch.frames or frame.at > batch.frames[-1].at):
            batch.frames.append(frame)
            batch.bytes += len(frame.jpeg)
        if batch.bytes > CLIP_BYTES:
            return self.finish('영상 메모리 한도에 도달해 일찍 종료했습니다.')
        if frame.at >= batch.deadline:
            return self.finish()
        return None

    def finish(self, reason='') -> ClipBatch | None:
        batch, self.current = self.current, None
        if batch is not None:
            batch.reason = reason
        return batch


def write_clip(batch: ClipBatch, directory: Path) -> VideoClip:
    import cv2
    if not batch.frames:
        raise ValueError('수신한 카메라 영상이 없습니다.')
    target = directory / batch.clip.relative_path
    if not target.resolve().is_relative_to(directory.resolve()):
        raise ValueError('잘못된 영상 저장 경로입니다.')
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.stem + '.part.avi')
    writer = cv2.VideoWriter(str(temporary), cv2.VideoWriter_fourcc(*'MJPG'), FPS, (640, 480))
    if not writer.isOpened():
        writer.release()
        raise OSError('영상 인코더를 열 수 없습니다.')
    count = 0
    gap = False
    frames = batch.frames
    try:
        duration = max(1 / FPS, frames[-1].at - frames[0].at)
        index = 0
        for number in range(int(duration * FPS) + 1):
            at = frames[0].at + number / FPS
            while index + 1 < len(frames) and frames[index + 1].at <= at:
                index += 1
            import numpy as np
            image = cv2.imdecode(np.frombuffer(frames[index].jpeg, np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError('영상 표본을 해석하지 못했습니다.')
            image = cv2.resize(image, (640, 480))
            if at - frames[index].at > 0.5:
                image[:] = 0
                cv2.putText(image, 'NO FRAME', (20, 220), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)
                gap = True
            cv2.putText(image, frames[index].utc, (8, 465), cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 255, 255), 1)
            writer.write(image)
            count += 1
    finally:
        writer.release()
    if not temporary.is_file() or temporary.stat().st_size == 0:
        raise OSError('영상 파일 저장을 확인하지 못했습니다.')
    verify = cv2.VideoCapture(str(temporary))
    try:
        valid, _ = verify.read()
        if not valid or int(verify.get(cv2.CAP_PROP_FRAME_COUNT)) < count:
            raise OSError('저장한 영상의 재생 검증에 실패했습니다.')
    finally:
        verify.release()
    temporary.replace(target)
    notes = [batch.reason] if batch.reason else []
    if frames[0].at > batch.event_at - PRE_SECONDS + 0.3:
        notes.append('반출 전 영상이 10초보다 짧습니다.')
    if frames[-1].at < batch.deadline - 0.3:
        notes.append('사건 이후 영상이 일부 부족합니다.')
    if gap:
        notes.append('영상 입력 공백이 있습니다.')
    return replace(batch.clip, status='PARTIAL' if notes else 'READY', detail=' '.join(notes),
                   started_at=frames[0].utc, ended_at=frames[-1].utc, frame_count=count)


class CameraRecorder:
    def __init__(self, store: VideoStore, *, clock=time.monotonic):
        self.store = store
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._shutdown = False
        self._capture_thread = None
        self._writer_thread = None
        self._triggers = Queue(maxsize=64)
        self._writes = Queue(maxsize=32)
        self._pending_files = 0
        self._preview = None
        self.phase, self.error = 'off', ''
        self.frame_at = None
        self.buffer_seconds = 0.0
        self.saved = 0
        self._lease = None
        self.device = None

    def snapshot(self) -> dict:
        with self._lock:
            return dict(phase=self.phase, error=self.error, frame_at=self.frame_at,
                        buffer_seconds=self.buffer_seconds, saved=self.saved, preview=self._preview,
                        pending=self._pending_files, alive=self.is_alive, device=self.device)

    @property
    def is_alive(self) -> bool:
        return bool((self._capture_thread and self._capture_thread.is_alive()) or
                    (self._writer_thread and self._writer_thread.is_alive()))

    def start(self, device: CameraDevice) -> None:
        if self._shutdown or (self._capture_thread and self._capture_thread.is_alive()):
            raise RuntimeError('카메라가 이미 실행 중이거나 종료를 기다리고 있습니다.')
        if self._lease is None:
            import msvcrt
            self.store.database.parent.mkdir(parents=True, exist_ok=True)
            lease = (self.store.database.parent / 'evidence.lock').open('a+b')
            try:
                lease.seek(0)
                if not lease.read(1):
                    lease.write(b'0')
                    lease.flush()
                lease.seek(0)
                msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                lease.close()
                raise RuntimeError('다른 관리자 앱이 영상을 사용 중입니다. 그 앱을 종료하세요.') from exc
            self._lease = lease
        while True:
            try:
                self._triggers.get_nowait()
            except Empty:
                break
        self._stop.clear()
        with self._lock:
            self.phase, self.error, self.frame_at, self._preview = 'opening', '', None, None
            self.buffer_seconds = 0.0
            self.device = device
        if not self._writer_thread or not self._writer_thread.is_alive():
            self._writer_thread = threading.Thread(target=self._writer, name='EvidenceWriter', daemon=True)
            self._writer_thread.start()
        self._capture_thread = threading.Thread(target=self._capture, args=(device,), name='EvidenceCamera', daemon=True)
        self._capture_thread.start()

    def stop(self, *, shutdown=False) -> None:
        self._shutdown |= shutdown
        self._stop.set()
        with self._lock:
            if self._capture_thread and self._capture_thread.is_alive():
                self.phase = 'stopping'

    def trigger(self, event_key: str, captured_at: float) -> bool:
        with self._lock:
            enabled = self.phase == 'ready' and self.frame_at is not None and 0 <= self._clock() - self.frame_at < 2.0
        if not enabled or self._stop.is_set():
            return False
        try:
            self._triggers.put_nowait((event_key, captured_at))
            return True
        except Full:
            self._set_error('영상 사건 대기열이 가득 찼습니다.')
            return False

    def _set_error(self, text: str) -> None:
        with self._lock:
            self.error = text

    def _enqueue(self, item) -> bool:
        try:
            self._writes.put_nowait(item)
            return True
        except Full:
            self._set_error('영상 저장 대기열이 가득 찼습니다.')
            return False

    def _finish_batch(self, batch) -> None:
        if batch is None:
            return
        with self._lock:
            full = self._pending_files >= 3
            if not full:
                self._pending_files += 1
        if full:
            self._enqueue(('failed', replace(batch.clip, status='FAILED', detail='영상 저장 대기 한도 초과')))
            self._set_error('영상 저장 대기 한도에 도달했습니다.')
        elif not self._enqueue(('write', batch)):
            with self._lock:
                self._pending_files -= 1

    def _capture(self, device: CameraDevice) -> None:
        assembler = ClipAssembler()
        cap = None
        reason = '사용자가 촬영을 중지했습니다.'
        try:
            import cv2
            device = resolve_device(device, camera_devices())
            with self._lock:
                self.device = device
            cap = cv2.VideoCapture(device.index, device.backend)
            if not cap.isOpened():
                raise OSError('카메라를 열 수 없습니다. Windows 카메라 앱을 닫고 다시 시작하세요.')
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_FPS, FPS)
            next_frame = 0.0
            while not self._stop.is_set():
                ok, image = cap.read()
                if not ok:
                    raise OSError('카메라 영상 수신이 끊겼습니다.')
                now = self._clock()
                while True:
                    try:
                        key, at = self._triggers.get_nowait()
                    except Empty:
                        break
                    if not 0 <= self._clock() - at <= 5.0:
                        self._set_error('늦게 도착한 사건의 영상을 연결하지 못했습니다.')
                        continue
                    completed, added = assembler.trigger(key, at, device.name)
                    self._finish_batch(completed)
                    if added:
                        self._enqueue(('reserve', (assembler.current.clip, (key,))))
                if now < next_frame:
                    continue
                next_frame = now + 1 / FPS
                image = cv2.resize(image, (640, 480))
                encoded_ok, jpeg = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 75])
                if not encoded_ok:
                    raise OSError('카메라 영상 변환에 실패했습니다.')
                frame = Frame(now, datetime.now(timezone.utc).isoformat(timespec='milliseconds'), jpeg.tobytes())
                self._finish_batch(assembler.add(frame))
                with self._lock:
                    self.phase, self.frame_at, self._preview = 'ready', now, frame.jpeg
                    self.buffer_seconds = min(PRE_SECONDS, now - assembler.ring.frames[0].at) if assembler.ring.frames else 0
        except Exception as exc:
            reason = str(exc)
            with self._lock:
                self.phase, self.error = 'error', reason
        finally:
            self._finish_batch(assembler.finish(reason))
            if cap is not None:
                cap.release()
            with self._lock:
                if self.phase != 'error':
                    self.phase = 'off'
                self.frame_at, self._preview = None, None

    def _writer(self) -> None:
        try:
            self._database(self.store.interrupted)
        except Exception as exc:
            self._set_error(f'영상 저장 상태 확인 실패: {exc}')
        while True:
            try:
                kind, data = self._writes.get(timeout=.2)
            except Empty:
                if self._shutdown and not (self._capture_thread and self._capture_thread.is_alive()):
                    if self._lease is not None:
                        self._lease.close()
                        self._lease = None
                    return
                continue
            try:
                if kind == 'reserve':
                    self._database(self.store.reserve, *data)
                elif kind == 'failed':
                    self._database(self.store.finish, data)
                else:
                    batch = data
                    try:
                        self._database(self.store.reserve, batch.clip, tuple(batch.keys))
                        self.store.directory.mkdir(parents=True, exist_ok=True)
                        size = sum(p.stat().st_size for p in self.store.directory.rglob('*.avi') if p.is_file())
                        if size >= STORAGE_BYTES or shutil.disk_usage(self.store.directory).free < MIN_FREE_BYTES:
                            raise OSError('영상 저장 한도 2GB 또는 남은 공간 256MB 기준에 도달했습니다.')
                        finished = write_clip(batch, self.store.directory)
                        self._database(self.store.finish, finished)
                        with self._lock:
                            self.saved += 1
                    except Exception as exc:
                        self._database(self.store.finish, replace(batch.clip, status='FAILED', detail=str(exc)))
                        raise
            except Exception as exc:
                self._set_error(f'영상 저장 실패: {exc}')
            finally:
                if kind == 'write':
                    with self._lock:
                        self._pending_files -= 1
                self._writes.task_done()

    @staticmethod
    def _database(method, *args):
        for attempt in range(3):
            try:
                return method(*args)
            except sqlite3.OperationalError as exc:
                if attempt == 2 or 'locked' not in str(exc).lower():
                    raise
                time.sleep(.1)
