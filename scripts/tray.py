"""Native Windows notification icon, pumped on the Tk UI thread."""

import ctypes
from ctypes import wintypes as w
import os
import logging

import pywintypes
import win32api
import win32con
import win32gui


class NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [('cbSize', w.DWORD), ('hWnd', w.HWND), ('uID', w.UINT), ('guidItem', ctypes.c_byte * 16)]


class TrayIcon:
    def __init__(self, callback):
        self.callback = callback
        self.message = win32con.WM_USER + 20
        self.taskbar_created = win32gui.RegisterWindowMessage('TaskbarCreated')
        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = f'DeltaAssistantTray-{os.getpid()}'
        wc.lpfnWndProc = self.window_proc
        self.atom = win32gui.RegisterClass(wc)
        self.hwnd = win32gui.CreateWindow(self.atom, '特勤处助手托盘', 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
        self.icon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)
        self.tip = '特勤处助手：工作模式'
        self.available = False
        self.add()

    def add(self):
        self.available = False
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, (self.hwnd, 1,
                win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
                self.message, self.icon, self.tip))
            self.available = True
        except pywintypes.error as exc:
            logging.getLogger(__name__).warning('托盘添加失败：%s', exc)

    def update(self, tip):
        if self.available and tip != self.tip:
            self.tip = tip[:127]
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, (self.hwnd, 1, win32gui.NIF_TIP, 0, 0, self.tip))
            except pywintypes.error as exc:
                self.available = False
                logging.getLogger(__name__).warning('托盘更新失败：%s', exc)

    def notify(self, message):
        if not self.available:
            return
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, (self.hwnd, 1, win32gui.NIF_INFO,
                0, 0, self.tip, message, 10000, '特勤处助手', win32gui.NIIF_INFO))
        except pywintypes.error as exc:
            self.available = False
            logging.getLogger(__name__).warning('托盘通知失败：%s', exc)

    def contains(self, point):
        identifier = NOTIFYICONIDENTIFIER(ctypes.sizeof(NOTIFYICONIDENTIFIER), self.hwnd, 1)
        rect = w.RECT()
        result = ctypes.windll.shell32.Shell_NotifyIconGetRect(ctypes.byref(identifier), ctypes.byref(rect))
        if result != 0:
            return False  # Hidden/overflow icon has no visible hit rectangle.
        return rect.left <= point[0] < rect.right and rect.top <= point[1] < rect.bottom

    def window_proc(self, hwnd, message, wparam, lparam):
        if message == self.taskbar_created:
            self.add()
        elif message == self.message:
            if lparam == win32con.WM_LBUTTONDBLCLK:
                self.callback('show')
            elif lparam == win32con.WM_RBUTTONUP:
                menu = win32gui.CreatePopupMenu()
                commands = ('show', 'pause', 'enable', 'quit')
                for index, title in enumerate(('打开面板', '立即进入工作模式', '开启自动模式', '退出助手'), 1):
                    win32gui.AppendMenu(menu, win32con.MF_STRING, index, title)
                win32gui.SetForegroundWindow(hwnd)
                x, y = win32gui.GetCursorPos()
                selected = win32gui.TrackPopupMenu(menu, win32con.TPM_RETURNCMD | win32con.TPM_RIGHTBUTTON,
                                                  x, y, 0, hwnd, None)
                win32gui.DestroyMenu(menu)
                if selected:
                    self.callback(commands[selected - 1])
                win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
        return win32gui.DefWindowProc(hwnd, message, wparam, lparam)

    def close(self):
        self.available = False
        for operation, args in ((win32gui.Shell_NotifyIcon, (win32gui.NIM_DELETE, (self.hwnd, 1))),
                                (win32gui.DestroyWindow, (self.hwnd,)),
                                (win32gui.UnregisterClass, (self.atom, win32api.GetModuleHandle(None)))):
            try:
                operation(*args)
            except pywintypes.error as exc:
                logging.getLogger(__name__).warning('托盘关闭失败：%s', exc)
