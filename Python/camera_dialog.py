"""Explicit camera selection, preview and recording controls."""

from io import BytesIO
from queue import Empty, SimpleQueue
import threading
import time
import tkinter as tk
from tkinter import ttk

from camera_service import camera_devices


class CameraDialog:
    def __init__(self, owner):
        self.owner = owner
        self.window = tk.Toplevel(owner.root)
        self.window.title('카메라 · 사건 영상')
        self.window.geometry('820x700')
        self.window.minsize(780, 660)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.devices = ()
        self.discovery = SimpleQueue()
        self.discovering = False
        self.last_preview = None
        self.preview_at = 0.0
        self.photo = None
        panel = ttk.Frame(self.window, padding=16)
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(0, weight=1)
        ttk.Label(panel, text='카메라 · 사건 영상', font=('맑은 고딕', 16, 'bold')).grid(row=0, column=0, columnspan=3, sticky='w')
        ttk.Label(panel, text='진열대가 보이는 카메라를 직접 선택하고 시작하세요. 최근 10초를 임시 보관하고,\n'
                  '상품 반출·경보 전후 영상을 파일로 저장합니다. 기본 상태는 촬영 중지입니다.',
                  justify='left').grid(row=1, column=0, columnspan=3, sticky='w', pady=(10, 14))
        self.choice = ttk.Combobox(panel, state='readonly', width=40)
        self.choice.grid(row=2, column=0, sticky='ew', padx=(0, 8))
        self.refresh_button = ttk.Button(panel, text='카메라 새로고침', command=self.discover)
        self.refresh_button.grid(row=2, column=1, columnspan=2, sticky='ew')
        actions = ttk.Frame(panel)
        actions.grid(row=3, column=0, columnspan=3, sticky='ew', pady=(10, 10))
        self.start_button = ttk.Button(actions, text='카메라 시작', command=self.start)
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(actions, text='촬영 중지', command=owner.camera.stop)
        self.stop_button.pack(side='left', padx=8)
        ttk.Button(actions, text='영상 폴더 열기', command=owner.open_video_folder).pack(side='right')
        self.image = tk.Label(panel, text='카메라를 선택한 뒤 시작하세요.', bg='#10263E', fg='white', width=80, height=21)
        self.image.grid(row=4, column=0, columnspan=3, sticky='ew')
        self.status = ttk.Label(panel, wraplength=745, justify='left')
        self.status.grid(row=5, column=0, columnspan=3, sticky='w', pady=(10, 8))
        ttk.Label(panel, text='기본 640×480 · 10fps · 영상 저장 한도 2GB · 음성 녹음 없음\n'
                  '창을 닫아도 촬영은 계속됩니다. 중지하려면 [촬영 중지]를 누르세요.', justify='left').grid(
            row=6, column=0, columnspan=2, sticky='w')
        ttk.Button(panel, text='닫기', command=self.close).grid(row=6, column=2, sticky='e')
        self.notice = ''
        self.discover()
        self.refresh()

    def discover(self):
        if self.discovering:
            return
        self.discovering = True
        self.notice = '카메라 목록을 확인하는 중입니다.'
        def load():
            try:
                self.discovery.put((camera_devices(), ''))
            except Exception as exc:
                self.discovery.put(((), f'카메라 목록 확인 실패: {exc}'))
        threading.Thread(target=load, name='CameraDevices', daemon=True).start()

    def start(self):
        index = self.choice.current()
        if not 0 <= index < len(self.devices):
            self.notice = '사용할 카메라를 선택하세요.'
            return
        try:
            self.owner.camera.start(self.devices[index])
            self.notice = ''
        except (RuntimeError, OSError, ImportError) as exc:
            self.notice = str(exc)

    def refresh(self):
        try:
            devices, error = self.discovery.get_nowait()
        except Empty:
            pass
        else:
            self.devices = devices
            self.choice.configure(values=tuple(f'{d.name} · 카메라 {d.index}' for d in devices))
            self.choice.set('')
            self.discovering = False
            self.notice = error or '카메라를 선택하세요. 내장·외장 카메라를 구분해 확인하세요.'
        status = self.owner.camera.snapshot()
        running = status['phase'] in ('opening', 'ready', 'stopping')
        if running and self.choice.current() < 0 and status['device'] in self.devices:
            self.choice.current(self.devices.index(status['device']))
        self.choice.configure(state='disabled' if running else 'readonly')
        self.refresh_button.configure(state='disabled' if running or self.discovering else 'normal')
        self.start_button.configure(state='normal' if not running and self.choice.current() >= 0 and not self.owner.closing else 'disabled')
        self.stop_button.configure(state='normal' if running and status['phase'] != 'stopping' else 'disabled')
        now = time.monotonic()
        fresh = status['phase'] == 'ready' and status['frame_at'] is not None and now - status['frame_at'] < 2
        labels = {'off': '촬영 중지', 'opening': '카메라 연결 중', 'ready': '카메라 동작 중',
                  'stopping': '카메라 종료 중', 'error': '카메라 오류'}
        text = f"{labels[status['phase']]} · 이전 영상 준비 {status['buffer_seconds']:.1f}/10초 · 저장 완료 {status['saved']}개 · 저장 대기 {status['pending']}개"
        if status['phase'] == 'ready' and not fresh:
            text = '카메라 입력 지연 · 영상 연결 상태를 확인하세요.'
        self.status.configure(text=text + ('\n' + status['error'] if status['error'] else '') + ('\n' + self.notice if self.notice else ''))
        if status['preview'] is not None and status['preview'] is not self.last_preview and now - self.preview_at >= .2:
            try:
                from PIL import Image, ImageTk
                image = Image.open(BytesIO(status['preview']))
                image.thumbnail((640, 360))
                self.photo = ImageTk.PhotoImage(image, master=self.window)
                self.image.configure(image=self.photo, text='', width=640, height=360)
                self.last_preview, self.preview_at = status['preview'], now
            except Exception as exc:
                self.notice = f'미리보기 표시 실패: {exc}'
        elif status['preview'] is None:
            self.image.configure(image='', text='카메라를 선택한 뒤 시작하세요.', width=80, height=21)
            self.photo, self.last_preview = None, None

    def close(self):
        self.owner.camera_dialog = None
        self.window.destroy()
