"""Inspect linked clip status and open completed files with the Windows player."""

from datetime import datetime
import os
import sqlite3
import tkinter as tk
from tkinter import ttk

STATUS_TEXT = {'RECORDING': '저장 준비·진행 중', 'READY': '저장 완료', 'PARTIAL': '일부 영상', 'FAILED': '저장 실패'}


class VideoDialog:
    def __init__(self, owner, event_key):
        self.owner, self.event_key = owner, event_key
        self.window = tk.Toplevel(owner.root)
        self.window.title('사건 연결 영상')
        self.window.geometry('850x440')
        self.window.minsize(740, 380)
        frame = ttk.Frame(self.window, padding=16)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        ttk.Label(frame, text='사건 영상 · 경보에는 최초 반출 영상도 함께 표시합니다.').grid(row=0, column=0, sticky='w', pady=(0, 10))
        self.table = ttk.Treeview(frame, columns=('time', 'camera', 'status'), show='headings', selectmode='browse')
        self.table.grid(row=1, column=0, sticky='nsew')
        for key, label, width in (('time', '촬영 시각', 175), ('camera', '카메라', 240), ('status', '상태', 130)):
            self.table.heading(key, text=label)
            self.table.column(key, width=width, minwidth=100)
        self.table.bind('<<TreeviewSelect>>', self.detail)
        self.table.bind('<Double-1>', self.play)
        self.message = ttk.Label(frame, wraplength=700, justify='left')
        self.message.grid(row=2, column=0, sticky='w', pady=10)
        actions = ttk.Frame(frame)
        actions.grid(row=3, column=0, sticky='ew')
        self.play_button = ttk.Button(actions, text='선택 영상 재생', command=self.play)
        self.play_button.pack(side='left')
        ttk.Button(actions, text='새로고침', command=self.refresh).pack(side='left', padx=8)
        ttk.Button(actions, text='영상 폴더 열기', command=owner.open_video_folder).pack(side='left')
        ttk.Button(actions, text='닫기', command=self.window.destroy).pack(side='right')
        self.rows = {}
        self.refresh()

    def refresh(self):
        self.table.delete(*self.table.get_children())
        self.rows.clear()
        try:
            clips = self.owner.video_store.for_event(self.event_key)
        except (sqlite3.Error, OSError) as exc:
            self.message.configure(text=f'영상 기록을 읽지 못했습니다: {exc}')
            return
        for clip in clips:
            stamp = datetime.fromisoformat(clip.started_at).astimezone().strftime('%Y-%m-%d %H:%M:%S')
            item = self.table.insert('', 'end', values=(stamp, clip.camera, STATUS_TEXT.get(clip.status, clip.status)))
            self.rows[item] = clip
        self.play_button.configure(state='disabled')
        self.message.configure(text='영상을 선택하세요.' if clips else '연결된 영상이 없습니다. 촬영 시작 전 사건은 소급 촬영할 수 없습니다.')

    def detail(self, _event=None):
        selected = self.table.selection()
        clip = self.rows.get(selected[0]) if selected else None
        self.play_button.configure(state='normal' if clip and clip.status in ('READY', 'PARTIAL') else 'disabled')
        if clip:
            self.message.configure(text=f'{STATUS_TEXT.get(clip.status, clip.status)} · {clip.frame_count}프레임\n{clip.detail}\n{clip.relative_path}')

    def play(self, _event=None):
        selected = self.table.selection()
        clip = self.rows.get(selected[0]) if selected else None
        if clip is None:
            return
        try:
            os.startfile(self.owner.video_store.file_for(clip))
        except (OSError, ValueError) as exc:
            self.message.configure(text=f'영상 재생 실패: {exc}')
