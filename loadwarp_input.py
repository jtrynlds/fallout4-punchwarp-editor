"""Send the configured quickload key only to the foreground Fallout 4 window."""
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
from time import sleep


class KeyInput(ct.Structure):
    _fields_ = [("vk", wt.WORD), ("scan", wt.WORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("extra", ct.c_size_t)]


class InputData(ct.Union):
    _fields_ = [("keyboard", KeyInput), ("padding", ct.c_char * 32)]


class Input(ct.Structure):
    _fields_ = [("type", wt.DWORD), ("data", InputData)]


@dataclass(frozen=True)
class QuickloadKey:
    # Low byte is the physical scan code. Bit 8 identifies an E0-prefixed key.
    code: int = 0x3A  # Caps Lock

    def __post_init__(self):
        if not isinstance(self.code, int) or (self.code != 0xE11D and
                not (0 < self.code < 0x200 and 0 < (self.code & 0xFF) < 0x80)):
            raise ValueError("Invalid quickload scan code.")

    @classmethod
    def from_press(cls, event):
        vk = event.keycode
        if not 0x08 <= vk <= 0xFE or vk in (0xE5, 0xE7):  # IME processing or Unicode text
            raise ValueError("Press a keyboard key that Fallout 4 can bind.")
        if vk == 0x13:  # Pause uses a special E1 sequence.
            return cls(0xE11D)
        if vk == 0x2C:  # Print Screen
            return cls(0x137)
        if vk == 0x10:
            vk = 0xA1 if event.keysym == "Shift_R" else 0xA0
        scan = ct.windll.user32.MapVirtualKeyW(vk, 4) & 0xFF
        if not 0 < scan < 0x80:
            raise ValueError("Windows could not identify that key. Try another key.")
        # Tk for Windows exposes the original key message's extended-key bit.
        # This distinguishes keypad Enter and navigation with Num Lock off.
        extended = bool(event.state & 0x40000)
        return cls(scan | (0x100 if extended else 0))

    def __str__(self):
        if self.code == 0xE11D:
            return "Pause"
        name = ct.create_unicode_buffer(64)
        if ct.windll.user32.GetKeyNameTextW(self.code << 16, name, len(name)):
            return name.value
        return f"Scan {self.code:03X}"


class GameKeyboard:
    def __init__(self, process):
        self.user = ct.WinDLL("user32", use_last_error=True)
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        pid_for = kernel.GetProcessId
        pid_for.argtypes, pid_for.restype = [wt.HANDLE], wt.DWORD
        self.pid = pid_for(process)
        u = self.user
        u.GetForegroundWindow.restype = wt.HWND
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.SendInput.argtypes, u.SendInput.restype = [wt.UINT, ct.POINTER(Input), ct.c_int], wt.UINT
        enum = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        u.EnumWindows.argtypes = [enum, wt.LPARAM]
        windows = []

        @enum
        def collect(hwnd, _):
            pid = wt.DWORD()
            u.GetWindowThreadProcessId(hwnd, ct.byref(pid))
            if pid.value == self.pid and u.IsWindowVisible(hwnd):
                name = ct.create_unicode_buffer(128)
                u.GetClassNameW(hwnd, name, len(name))
                if name.value.casefold() == "fallout4":
                    windows.append(hwnd)
            return True

        u.EnumWindows(collect, 0)
        if len(windows) != 1:
            raise ValueError("Could not identify the active Fallout 4 game window.")
        self.hwnd, = windows

    def focused(self):
        pid = wt.DWORD()
        self.user.GetWindowThreadProcessId(self.hwnd, ct.byref(pid))
        return self.user.GetForegroundWindow() == self.hwnd and pid.value == self.pid

    def key(self, binding, up=False):
        if not up and not self.focused():
            raise ValueError("Fallout 4 lost focus. Loadwarp input stopped.")
        event = Input(type=1)
        flags = 0x02 if up else 0
        if binding.code == 0xE11D:
            event.data.keyboard = KeyInput(0x13, 0, flags, 0, 0)
        else:
            flags |= 0x08  # KEYEVENTF_SCANCODE
            if binding.code & 0x100:
                flags |= 0x01  # KEYEVENTF_EXTENDEDKEY
            event.data.keyboard = KeyInput(0, binding.code & 0xFF, flags, 0, 0)
        if self.user.SendInput(1, ct.byref(event), ct.sizeof(event)) != 1:
            raise OSError("Windows did not deliver the key to Fallout 4.")

    def quickload(self, binding):
        self.key(binding)
        try:
            sleep(0.055)
        finally:
            self.key(binding, up=True)
