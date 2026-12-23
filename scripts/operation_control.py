"""An owner-held Windows event: no panel, no game input permission."""

import hashlib
import os
import threading
from pathlib import Path
from uuid import uuid4

import pywintypes
import win32api
import win32con
import win32event

from scripts.app_paths import app_root

EVENT_NAME = 'Local\\DeltaAssistant-' + hashlib.sha256(
    str(app_root()).casefold().encode('utf-8')
).hexdigest()[:24]


class WorkMode(RuntimeError):
    """The user has not permitted further game operations."""


class PanelAlreadyRunning(RuntimeError):
    pass


def require_permission():
    session = os.environ.get('DELTA_ASSISTANT_SESSION')
    if not session:
        raise WorkMode('工作模式：实机入口必须由操作面板启动。')
    try:
        handle = win32event.OpenEvent(win32con.SYNCHRONIZE, False, EVENT_NAME + '-' + session)
    except pywintypes.error as exc:
        if exc.winerror == 2:
            raise WorkMode('工作模式：请在操作面板手动开启自动模式。') from exc
        raise
    try:
        if win32event.WaitForSingleObject(handle, 0) != win32event.WAIT_OBJECT_0:
            raise WorkMode('工作模式：已禁止后续游戏操作，需手动恢复。')
    finally:
        handle.Close()


class RunControl:
    def __init__(self):
        self.mutex = win32event.CreateMutex(None, False, EVENT_NAME + '-owner')
        if win32api.GetLastError() == 183:
            self.mutex.Close()
            raise PanelAlreadyRunning('助手已运行，请从托盘打开。')
        self.previous_session = os.environ.get('DELTA_ASSISTANT_SESSION')
        self.session = uuid4().hex
        os.environ['DELTA_ASSISTANT_SESSION'] = self.session
        self.handle = win32event.CreateEvent(None, True, False, EVENT_NAME + '-' + self.session)
        win32event.ResetEvent(self.handle)
        self.lock = threading.RLock()
        self.automatic = False
        self.reason = '已禁止自动启动游戏和操作鼠标键盘'

    def enable(self):
        with self.lock:
            self.automatic = True
            self.reason = '自动模式：等待空闲与行情机会'
            win32event.SetEvent(self.handle)

    def pause(self, reason='已手动进入工作模式'):
        with self.lock:
            win32event.ResetEvent(self.handle)
            self.automatic = False
            self.reason = reason

    def close(self):
        self.pause('助手已退出')
        self.handle.Close()
        self.mutex.Close()
        if self.previous_session is None:
            os.environ.pop('DELTA_ASSISTANT_SESSION', None)
        else:
            os.environ['DELTA_ASSISTANT_SESSION'] = self.previous_session

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
