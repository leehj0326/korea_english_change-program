# -*- coding: utf-8 -*-
"""
선택한 글을 한/영 자판 기준으로 바꾸는 Windows 트레이 앱 (경량판).

- 표준 라이브러리는 ctypes/os/sys만 사용합니다. (tkinter, json, re, threading, queue, pathlib 제거)
- 스레드 1개 + 이벤트 기반입니다. 아무 입력이 없으면 CPU를 전혀 쓰지 않습니다. (상시 폴링 타이머 없음)
- 기본 단축키는 CapsLock입니다. CapsLock일 때만 저수준 키보드 훅을 쓰고,
  다른 단축키는 RegisterHotKey를 사용합니다. (일시 중단하면 둘 다 해제되어 부하가 0입니다)
- 변환은 선택 영역을 Ctrl+C로 복사 → 변환 → Ctrl+V로 붙여넣는 방식입니다.
  복사 완료는 클립보드 변경 알림(WM_CLIPBOARDUPDATE)으로 받습니다.
"""

import os
import sys

APP_NAME = "넌 한영키를 누르지 못했다"


# ---------------------------------------------------------------------------
# 한글/영문 자판 변환 (순수 파이썬)
# ---------------------------------------------------------------------------

ENG_TO_KOR = dict(zip(
    "rsefaqtdwczxvgkoijpuhynbml",
    "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎㅏㅐㅑㅓㅔㅕㅗㅛㅜㅠㅡㅣ",
))
SHIFTED_ENG_TO_KOR = dict(zip("REQTWOP", "ㄲㄸㅃㅆㅉㅒㅖ"))

CHO = tuple("ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ")
JUNG = tuple("ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ")
JONG = ("",) + tuple("ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ")
COMPLEX_VOWELS = {
    "ㅗㅏ": "ㅘ", "ㅗㅐ": "ㅙ", "ㅗㅣ": "ㅚ",
    "ㅜㅓ": "ㅝ", "ㅜㅔ": "ㅞ", "ㅜㅣ": "ㅟ", "ㅡㅣ": "ㅢ",
}
COMPLEX_FINALS = {
    "ㄱㅅ": "ㄳ", "ㄴㅈ": "ㄵ", "ㄴㅎ": "ㄶ", "ㄹㄱ": "ㄺ",
    "ㄹㅁ": "ㄻ", "ㄹㅂ": "ㄼ", "ㄹㅅ": "ㄽ", "ㄹㅌ": "ㄾ",
    "ㄹㅍ": "ㄿ", "ㄹㅎ": "ㅀ", "ㅂㅅ": "ㅄ",
}
CHO_INDEX = {c: i for i, c in enumerate(CHO)}
JUNG_INDEX = {c: i for i, c in enumerate(JUNG)}
JONG_INDEX = {c: i for i, c in enumerate(JONG)}
VOWELS = frozenset(JUNG)
FINALS = frozenset(JONG[1:])

KOR_TO_ENG = {v: k for k, v in {**ENG_TO_KOR, **SHIFTED_ENG_TO_KOR}.items()}
KOR_TO_ENG.update({
    combined: "".join(KOR_TO_ENG[ch] for ch in pair)
    for pair, combined in (COMPLEX_VOWELS | COMPLEX_FINALS).items()
})
# 완성형 글자 → 키 입력 변환용 표 (초성/중성/종성 인덱스로 바로 조회)
CHO_KEYS = tuple(KOR_TO_ENG[c] for c in CHO)
JUNG_KEYS = tuple(KOR_TO_ENG[c] for c in JUNG)
JONG_KEYS = tuple(KOR_TO_ENG.get(c, "") for c in JONG)

LATIN_TO_JAMO = str.maketrans({
    **ENG_TO_KOR,
    **{k.upper(): v for k, v in ENG_TO_KOR.items()},
    **SHIFTED_ENG_TO_KOR,
})
_LATIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _compose(jamos: str) -> str:
    """자모 문자열을 한글 음절로 조합합니다. 자모가 아닌 글자는 경계로 취급됩니다."""
    out = []
    append = out.append
    n = len(jamos)
    i = 0
    while i < n:
        c = jamos[i]
        ci = CHO_INDEX.get(c)
        if ci is not None and i + 1 < n and jamos[i + 1] in VOWELS:
            v = jamos[i + 1]
            i += 2
            if i < n:
                cv = COMPLEX_VOWELS.get(v + jamos[i])
                if cv:
                    v = cv
                    i += 1
            f = 0
            if i < n and jamos[i] in FINALS and not (i + 1 < n and jamos[i + 1] in VOWELS):
                fin = jamos[i]
                i += 1
                if i < n:
                    cl = COMPLEX_FINALS.get(fin + jamos[i])
                    if cl and not (i + 1 < n and jamos[i + 1] in VOWELS):
                        fin = cl
                        i += 1
                f = JONG_INDEX[fin]
            append(chr(0xAC00 + (ci * 21 + JUNG_INDEX[v]) * 28 + f))
        else:
            append(c)
            i += 1
    return "".join(out)


def convert_text(text: str) -> str:
    """영문 자판 문자열 ↔ 한글을 자판 규칙 그대로 상호 변환합니다."""
    if text.isascii():
        # 가장 흔한 경우(영문 → 한글): C 수준 translate 한 번 + 조합 한 번
        return _compose(text.translate(LATIN_TO_JAMO))

    out = []
    append = out.append
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in _LATIN:
            j = i + 1
            while j < n and text[j] in _LATIN:
                j += 1
            append(_compose(text[i:j].translate(LATIN_TO_JAMO)))
            i = j
            continue
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3:
            ci, rest = divmod(o - 0xAC00, 588)
            vi, fi = divmod(rest, 28)
            append(CHO_KEYS[ci] + JUNG_KEYS[vi] + JONG_KEYS[fi])
        else:
            append(KOR_TO_ENG.get(ch, ch))
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# 단축키 설정
# ---------------------------------------------------------------------------

MODIFIERS = {"ctrl": 2, "control": 2, "alt": 1, "shift": 4, "win": 8, "windows": 8}
MOD_NAMES = ((2, "Ctrl"), (1, "Alt"), (4, "Shift"), (8, "Win"))
KEY_LABELS = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x13: "Pause", 0x14: "CapsLock",
    0x15: "Hangul", 0x19: "Hanja", 0x1B: "Esc", 0x20: "Space",
    0x21: "PageUp", 0x22: "PageDown", 0x23: "End", 0x24: "Home",
    0x25: "Left", 0x26: "Up", 0x27: "Right", 0x28: "Down",
    0x2C: "PrintScreen", 0x2D: "Insert", 0x2E: "Delete", 0x5D: "Apps",
    0x6A: "NumMultiply", 0x6B: "NumAdd", 0x6D: "NumSubtract", 0x6E: "NumDecimal", 0x6F: "NumDivide",
    0x90: "NumLock", 0x91: "ScrollLock",
    0xBA: "Semicolon", 0xBB: "Plus", 0xBC: "Comma", 0xBD: "Minus", 0xBE: "Period",
    0xBF: "Slash", 0xC0: "Backtick", 0xDB: "LBracket", 0xDC: "Backslash",
    0xDD: "RBracket", 0xDE: "Quote",
    # 수정 키 (단독 지정 시 좌/우를 구분합니다)
    0xA0: "LShift", 0xA1: "RShift", 0xA2: "LCtrl", 0xA3: "RCtrl",
    0xA4: "LAlt", 0xA5: "RAlt", 0x5B: "LWin", 0x5C: "RWin",
    **{0x60 + n: f"Num{n}" for n in range(10)},
}
KEY_NAMES = {label.casefold(): vk for vk, label in KEY_LABELS.items()}
KEY_NAMES.update({"return": 0x0D, "escape": 0x1B, "caps": 0x14})
VK_CAPITAL = 0x14
# 수정 키 가상키 코드 → MOD 비트 (좌/우 구분 코드 포함)
MOD_VK = {
    0x10: 4, 0xA0: 4, 0xA1: 4,
    0x11: 2, 0xA2: 2, 0xA3: 2,
    0x12: 1, 0xA4: 1, 0xA5: 1,
    0x5B: 8, 0x5C: 8,
}


class Shortcut:
    __slots__ = ("text", "mods", "vk")

    def __init__(self, text, mods, vk):
        self.text = text
        self.mods = mods
        self.vk = vk


def _vk_label(vk):
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    return KEY_LABELS.get(vk) or f"VK{vk:02X}"  # 이름이 없는 키는 VK코드로 표기


def _uses_hook(vk: int) -> bool:
    """CapsLock과 수정 키 단독 단축키는 RegisterHotKey로 만들 수 없어 키보드 훅을 씁니다."""
    return vk == VK_CAPITAL or vk in MOD_VK


def make_shortcut(mods: int, vk: int) -> Shortcut:
    if not 8 <= vk <= 254 or vk in (0x10, 0x11, 0x12, 0xE5, 0xE7):
        raise ValueError("지원하지 않는 키입니다. 다른 키를 누르세요.")
    if vk in MOD_VK and mods:
        raise ValueError("Ctrl·Alt·Shift·Win 키는 단독으로만 지정할 수 있습니다.")
    names = [name for bit, name in MOD_NAMES if mods & bit]
    names.append(_vk_label(vk))
    return Shortcut("+".join(names), mods, vk)


def parse_shortcut(raw: str) -> Shortcut:
    mods = 0
    key = None
    for part in raw.split("+"):
        part = part.strip()
        bit = MODIFIERS.get(part.casefold())
        if bit:
            mods |= bit
        elif part and key is None:
            key = part
        else:
            raise ValueError("잘못된 단축키 형식입니다.")
    if key is None:
        raise ValueError("단축키가 비어 있습니다.")
    low = key.casefold()
    vk = KEY_NAMES.get(low)
    if vk is None:
        if len(key) == 1 and key.isascii() and key.isalnum():
            vk = ord(key.upper())
        elif low[0] == "f" and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
            vk = 0x6F + int(low[1:])
        elif low.startswith("vk") and len(low) > 2:
            try:
                vk = int(low[2:], 16)
            except ValueError:
                raise ValueError("지원하지 않는 키입니다.") from None
        else:
            raise ValueError("지원하지 않는 키입니다.")
    return make_shortcut(mods, vk)


def _cur_mods() -> int:
    """지금 눌려 있는 수정 키를 MOD 비트로 돌려줍니다. (CapsLock+수정 키 단축키 판정용)"""
    m = 0
    if GetAsyncKeyState(0x11) & 0x8000:
        m |= 2
    if GetAsyncKeyState(0x12) & 0x8000:
        m |= 1
    if GetAsyncKeyState(0x10) & 0x8000:
        m |= 4
    if (GetAsyncKeyState(0x5B) | GetAsyncKeyState(0x5C)) & 0x8000:
        m |= 8
    return m


def _settings_path() -> str:
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(base, "HangulSwitcher", "settings.json")


def _load_shortcut() -> Shortcut:
    # 기존 settings.json({"shortcut": "..."})과 호환되도록 json 모듈 없이 값만 꺼냅니다.
    try:
        with open(_settings_path(), encoding="utf-8") as f:
            s = f.read()
        a = s.index('"', s.index(":", s.index('"shortcut"')) + 1) + 1
        return parse_shortcut(s[a:s.index('"', a)])
    except (OSError, ValueError):
        return parse_shortcut("CapsLock")


def _save_shortcut(sc: Shortcut) -> None:
    path = _settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write('{\n  "shortcut": "%s"\n}' % sc.text)


# ---------------------------------------------------------------------------
# Windows API
# ---------------------------------------------------------------------------

if os.name != "nt":
    raise SystemExit("이 프로그램은 Windows에서 실행해야 합니다.")

import ctypes  # noqa: E402  (변환 로직만 쓰는 환경에서는 불필요하므로 뒤에서 불러옵니다)
from ctypes import (  # noqa: E402
    POINTER, Structure, Union, byref, c_int16, c_int32, c_size_t, c_ssize_t,
    c_ubyte, c_uint16, c_uint32, c_uint64, c_void_p, c_wchar, c_wchar_p, sizeof,
)

V, U, I, W, L = c_void_p, c_uint32, c_int32, c_size_t, c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(L, V, U, W, L)
HOOKPROC = ctypes.WINFUNCTYPE(L, I, W, L)

WM_DESTROY, WM_CLOSE, WM_TIMER, WM_HOTKEY, WM_CLIPBOARDUPDATE = 0x0002, 0x0010, 0x0113, 0x0312, 0x031D
WM_TRAY, WM_KICK, WM_CAPTURED, WM_MENU_CLOSE = 0x8001, 0x8002, 0x8003, 0x8004
WH_KEYBOARD_LL = 13
KEYDOWN_EVENTS = (0x0100, 0x0104)   # WM_KEYDOWN, WM_SYSKEYDOWN
KEYUP_EVENTS = (0x0101, 0x0105)     # WM_KEYUP, WM_SYSKEYUP
T_MODS, T_COPY, T_RETRY, T_CAPTURE, T_TRAY, T_QUIT = 1, 2, 3, 4, 5, 6
CLASS_NAME = "HangulSwitcherWnd"
MENU_CLASS = "HangulSwitcherMenu"
MENU_W, MENU_H = 300, 228
CID_ENABLE, CID_CHANGE, CID_RESET, CID_QUIT, CID_AUTO, CID_SHORTCUT, CID_STATUS = 1, 2, 3, 4, 5, 20, 21
MAX_CHARS = 200_000  # 이보다 긴 선택은 변환하지 않습니다. (변환 중에는 키보드 훅이 멈추기 때문)


class POINT(Structure):
    _fields_ = [("x", I), ("y", I)]


class MSG(Structure):
    _fields_ = [("hwnd", V), ("message", U), ("wParam", W), ("lParam", L), ("time", U), ("pt", POINT)]


class WNDCLASSW(Structure):
    _fields_ = [
        ("style", U), ("lpfnWndProc", WNDPROC), ("cbClsExtra", I), ("cbWndExtra", I),
        ("hInstance", V), ("hIcon", V), ("hCursor", V), ("hbrBackground", V),
        ("lpszMenuName", c_wchar_p), ("lpszClassName", c_wchar_p),
    ]


class NOTIFYICONDATAW(Structure):
    _fields_ = [
        ("cbSize", U), ("hWnd", V), ("uID", U), ("uFlags", U), ("uCallbackMessage", U),
        ("hIcon", V), ("szTip", c_wchar * 128), ("dwState", U), ("dwStateMask", U),
        ("szInfo", c_wchar * 256), ("uVersion", U), ("szInfoTitle", c_wchar * 64),
        ("dwInfoFlags", U), ("guidItem", c_ubyte * 16), ("hBalloonIcon", V),
    ]


class _KEYBDINPUT(Structure):
    _fields_ = [("wVk", c_uint16), ("wScan", c_uint16), ("dwFlags", U), ("time", U), ("dwExtraInfo", W)]


class _MOUSEINPUT(Structure):  # 공용체 크기를 맞추기 위한 정의
    _fields_ = [("dx", I), ("dy", I), ("mouseData", U), ("dwFlags", U), ("time", U), ("dwExtraInfo", W)]


class _INPUT_UNION(Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class INPUT(Structure):
    _fields_ = [("type", U), ("u", _INPUT_UNION)]


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


def _api(dll, name, restype, *argtypes):
    fn = getattr(dll, name)
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


DefWindowProc = _api(user32, "DefWindowProcW", L, V, U, W, L)
RegisterClass = _api(user32, "RegisterClassW", c_uint16, POINTER(WNDCLASSW))
RegisterWindowMessage = _api(user32, "RegisterWindowMessageW", U, c_wchar_p)
CreateWindowEx = _api(user32, "CreateWindowExW", V, U, c_wchar_p, c_wchar_p, U, I, I, I, I, V, V, V, V)
DestroyWindow = _api(user32, "DestroyWindow", I, V)
PostMessage = _api(user32, "PostMessageW", I, V, U, W, L)
SendMessage = _api(user32, "SendMessageW", L, V, U, W, L)
GetMessage = _api(user32, "GetMessageW", I, POINTER(MSG), V, U, U)
DispatchMessage = _api(user32, "DispatchMessageW", L, POINTER(MSG))
PostQuitMessage = _api(user32, "PostQuitMessage", None, I)
RegisterHotKey = _api(user32, "RegisterHotKey", I, V, I, U, U)
UnregisterHotKey = _api(user32, "UnregisterHotKey", I, V, I)
SetWindowsHookEx = _api(user32, "SetWindowsHookExW", V, I, HOOKPROC, V, U)
UnhookWindowsHookEx = _api(user32, "UnhookWindowsHookEx", I, V)
CallNextHookEx = _api(user32, "CallNextHookEx", L, V, I, W, L)
GetForegroundWindow = _api(user32, "GetForegroundWindow", V)
SetForegroundWindow = _api(user32, "SetForegroundWindow", I, V)
GetAsyncKeyState = _api(user32, "GetAsyncKeyState", c_int16, I)
SendInput = _api(user32, "SendInput", U, U, POINTER(INPUT), I)
LoadImage = _api(user32, "LoadImageW", V, V, c_wchar_p, U, I, I, U)
LoadIcon = _api(user32, "LoadIconW", V, V, V)
SetTimer = _api(user32, "SetTimer", W, V, W, U, V)
KillTimer = _api(user32, "KillTimer", I, V, W)
ShowWindow = _api(user32, "ShowWindow", I, V, I)
EnableWindow = _api(user32, "EnableWindow", I, V, I)
SetWindowText = _api(user32, "SetWindowTextW", I, V, c_wchar_p)
LoadCursor = _api(user32, "LoadCursorW", V, V, V)
GetCursorPos = _api(user32, "GetCursorPos", I, POINTER(POINT))
GetSystemMetrics = _api(user32, "GetSystemMetrics", I, I)
MessageBox = _api(user32, "MessageBoxW", I, V, c_wchar_p, c_wchar_p, U)
OpenClipboard = _api(user32, "OpenClipboard", I, V)
CloseClipboard = _api(user32, "CloseClipboard", I)
EmptyClipboard = _api(user32, "EmptyClipboard", I)
GetClipboardData = _api(user32, "GetClipboardData", V, U)
SetClipboardData = _api(user32, "SetClipboardData", V, U, V)
GetClipboardSequenceNumber = _api(user32, "GetClipboardSequenceNumber", U)
AddClipboardFormatListener = _api(user32, "AddClipboardFormatListener", I, V)
RemoveClipboardFormatListener = _api(user32, "RemoveClipboardFormatListener", I, V)
GetStockObject = _api(gdi32, "GetStockObject", V, I)
GetModuleHandle = _api(kernel32, "GetModuleHandleW", V, c_wchar_p)
GetTickCount64 = _api(kernel32, "GetTickCount64", c_uint64)
CreateMutex = _api(kernel32, "CreateMutexW", V, V, I, c_wchar_p)
GlobalAlloc = _api(kernel32, "GlobalAlloc", V, U, W)
GlobalLock = _api(kernel32, "GlobalLock", V, V)
GlobalUnlock = _api(kernel32, "GlobalUnlock", I, V)
GlobalFree = _api(kernel32, "GlobalFree", V, V)
Shell_NotifyIcon = _api(shell32, "Shell_NotifyIconW", I, U, POINTER(NOTIFYICONDATAW))

_vk_at = c_uint32.from_address  # KBDLLHOOKSTRUCT의 첫 필드(vkCode)를 바로 읽습니다.


def _chord(vk: int):
    """Ctrl+vk 누름/뗌 4개 입력을 미리 만들어 둡니다. 한 번의 SendInput으로 끼어들기 없이 전송됩니다."""
    arr = (INPUT * 4)()
    for n, (code, flags) in enumerate(((0x11, 0), (vk, 0), (vk, 2), (0x11, 2))):
        arr[n].type = 1
        arr[n].u.ki.wVk = code
        arr[n].u.ki.dwFlags = flags
    return arr


_COPY_KEYS = _chord(0x43)
_PASTE_KEYS = _chord(0x56)
_INPUT_SIZE = sizeof(INPUT)


def _err() -> str:
    code = ctypes.get_last_error()
    return ctypes.FormatError(code).strip() if code else "알 수 없는 오류"


def _modifiers_down() -> bool:
    for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C):
        if GetAsyncKeyState(vk) & 0x8000:
            return True
    return False


def _read_clipboard_text(owner):
    """None: 클립보드를 열 수 없음(재시도), '': 텍스트 없음."""
    if not OpenClipboard(owner):
        return None
    try:
        handle = GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return ""
        ptr = GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            GlobalUnlock(handle)
    finally:
        CloseClipboard()


def _write_clipboard_text(owner, text: str) -> bool:
    if not OpenClipboard(owner):
        return False
    memory = None
    try:
        if not EmptyClipboard():
            return False
        data = (text + "\0").encode("utf-16-le")
        memory = GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
        if not memory:
            return False
        ptr = GlobalLock(memory)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            GlobalUnlock(memory)
        if not SetClipboardData(13, memory):
            return False
        memory = None  # 성공하면 소유권은 클립보드로 넘어갑니다.
        return True
    finally:
        if memory:
            GlobalFree(memory)
        CloseClipboard()


# ---------------------------------------------------------------------------
# 컴퓨터를 켤 때 자동 실행 (현재 사용자 Run 레지스트리, 관리자 권한 불필요)
# ---------------------------------------------------------------------------

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
_RUN_NAME = "HangulSwitcher"


def _autostart_command() -> str:
    if getattr(sys, "frozen", False) or "__compiled__" in globals():  # PyInstaller / Nuitka로 만든 exe
        exe = os.path.abspath(sys.argv[0])
        if not (exe.lower().endswith(".exe") and os.path.isfile(exe)):
            exe = sys.executable
        return f'"{exe}"'
    py = sys.executable  # 스크립트로 실행 중이면 콘솔 창이 뜨지 않는 pythonw로 등록
    pythonw = os.path.join(os.path.dirname(py), "pythonw.exe")
    if os.path.isfile(pythonw):
        py = pythonw
    return f'"{py}" "{os.path.abspath(__file__)}"'


def autostart_enabled() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, _RUN_NAME)
    except OSError:
        return False
    try:  # 작업 관리자의 '시작 앱'에서 사용 안 함으로 바꿔 둔 경우(첫 바이트가 홀수)는 꺼짐으로 봅니다.
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _APPROVED_KEY) as key:
            data = winreg.QueryValueEx(key, _RUN_NAME)[0]
            if data and data[0] & 1:
                return False
    except OSError:
        pass
    return True


def set_autostart(on: bool) -> None:
    import winreg
    root = winreg.HKEY_CURRENT_USER
    if on:
        with winreg.CreateKeyEx(root, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _RUN_NAME, 0, winreg.REG_SZ, _autostart_command())
        try:  # 이전에 '사용 안 함'으로 바꿨던 표시가 남아 있으면 지웁니다.
            with winreg.OpenKey(root, _APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _RUN_NAME)
        except OSError:
            pass
    else:
        try:
            with winreg.OpenKey(root, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _RUN_NAME)
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------------------
# 앱 (숨김 창 하나 + 메시지 루프 하나)
# ---------------------------------------------------------------------------

class App:
    def __init__(self, diagnostics=False):
        self.diag = diagnostics
        self.shortcut = _load_shortcut()
        self.active = None          # 실제로 등록된 단축키
        self.enabled = True
        self.hwnd = None
        self.hinst = GetModuleHandle(None)
        self.hook = None            # CapsLock 훅
        self.cap_hook = None        # 단축키 지정용 임시 훅
        self.hook_vk = 0            # 훅이 감시 중인 키 (0이면 훅 없음)
        self.hook_tap = False       # True: 수정 키 단독(탭) 단축키
        self.hook_mods = 0          # CapsLock 단축키에 필요한 수정 키
        self.tgt_down = False
        self.tap_armed = False
        self.cap_down = set()       # 단축키 지정 중 눌려 있는 수정 키
        self.cap_tap = 0            # 수정 키 하나만 눌렀다 뗀 경우 후보
        self.state = 0              # 0 대기, 1 수정키 떼기 대기, 2 복사 완료 대기
        self.target = None
        self.seq = 0
        self.t0 = 0
        self.menu = None            # 설정 창(트레이 메뉴) 핸들
        self.ctl = {}               # 컨트롤 id -> 핸들
        self.in_menu = False
        self.menu_class_ok = False
        self.menu_closed_at = 0
        self.status = ""            # 설정 창 아래쪽 안내 줄에 표시할 마지막 메시지
        self.auto = False
        self.tray_ok = False
        self.tray_tries = 0
        self.nid = None
        self._wndproc = WNDPROC(self._wnd_proc)
        self._ll_cb = HOOKPROC(self._ll_proc)
        self._cap_cb = HOOKPROC(self._cap_proc)
        self._menu_wndproc = WNDPROC(self._menu_proc)
        self._taskbar_msg = RegisterWindowMessage("TaskbarCreated")
        self._handlers = {
            WM_TRAY: self._on_tray, WM_HOTKEY: self._on_hotkey, WM_KICK: self._on_hotkey,
            WM_CLIPBOARDUPDATE: self._on_clip, WM_TIMER: self._on_timer,
            WM_CAPTURED: self._on_captured, WM_CLOSE: self._on_close, WM_DESTROY: self._on_destroy,
            WM_MENU_CLOSE: self._on_menu_close,
            self._taskbar_msg: self._on_taskbar,
        }

    # -- 시작/종료 ----------------------------------------------------------

    def start(self):
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = self.hinst
        wc.lpszClassName = CLASS_NAME
        if not RegisterClass(byref(wc)):
            raise OSError(_err())
        self.hwnd = CreateWindowEx(0, CLASS_NAME, APP_NAME, 0, 0, 0, 0, 0, None, None, self.hinst, None)
        if not self.hwnd:
            raise OSError(_err())

        self._add_tray()
        err = self._register(self.shortcut)
        if err and self.shortcut.text != "CapsLock":
            bad = self.shortcut.text
            self.shortcut = parse_shortcut("CapsLock")
            err = self._register(self.shortcut)
            self._say(f"{bad} 등록 실패 → CapsLock으로 시작했습니다.")
        if err:
            self._say("단축키 등록 실패: " + err)
        AddClipboardFormatListener(self.hwnd)
        if self.diag:
            SetTimer(self.hwnd, T_QUIT, 5000, None)

    def run(self):
        msg = MSG()
        pmsg = byref(msg)
        while GetMessage(pmsg, None, 0, 0) > 0:
            DispatchMessage(pmsg)

    def _quit(self):
        self._end_capture()
        self._unregister()
        self._close_menu()
        self._cancel()
        RemoveClipboardFormatListener(self.hwnd)
        if self.tray_ok:
            Shell_NotifyIcon(2, byref(self.nid))  # NIM_DELETE
            self.tray_ok = False
        DestroyWindow(self.hwnd)

    # -- 창 프로시저 ----------------------------------------------------------

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        handler = self._handlers.get(msg)
        if handler is None:
            return DefWindowProc(hwnd, msg, wparam, lparam)
        return handler(wparam, lparam) or 0

    def _on_close(self, w, l):
        DestroyWindow(self.hwnd)

    def _on_destroy(self, w, l):
        PostQuitMessage(0)

    def _on_taskbar(self, w, l):
        # Explorer가 다시 시작되면 알림 영역 아이콘이 사라지므로 다시 등록합니다.
        self.tray_ok = False
        self.tray_tries = 0
        self._add_tray()

    # -- 단축키 등록 ----------------------------------------------------------

    def _register(self, sc):
        if self.diag:
            self.active = sc
            return None
        if _uses_hook(sc.vk):
            self.tgt_down = False
            self.tap_armed = False
            self.hook_vk = sc.vk
            self.hook_tap = sc.vk != VK_CAPITAL
            self.hook_mods = sc.mods
            self.hook = SetWindowsHookEx(WH_KEYBOARD_LL, self._ll_cb, self.hinst, 0)
            if not self.hook:
                self.hook_vk = 0
                return _err()
        elif not RegisterHotKey(self.hwnd, 1, sc.mods | 0x4000, sc.vk):  # MOD_NOREPEAT
            return _err()
        self.active = sc
        return None

    def _unregister(self):
        sc = self.active
        if sc is None:
            return
        if _uses_hook(sc.vk):
            if self.hook:
                UnhookWindowsHookEx(self.hook)
                self.hook = None
            self.hook_vk = 0
            self.tap_armed = False
        else:
            UnregisterHotKey(self.hwnd, 1)
        self.active = None

    def _apply(self, sc):
        prev = self.active
        self._unregister()
        err = self._register(sc)
        if err and prev is not None:
            self._register(prev)
        return err

    def _set_shortcut(self, sc):
        if self.enabled:
            err = self._apply(sc)
            if err:
                self._say(("등록 실패: " + err)[:80])
                return
        self.shortcut = sc
        try:
            _save_shortcut(sc)
        except OSError:
            self._say("단축키는 적용됐지만 설정 파일을 저장하지 못했습니다.")
            return
        self._say("")

    def _toggle_enabled(self):
        if self.enabled:
            self._cancel()
            self._unregister()
            self.enabled = False
        else:
            err = self._register(self.shortcut)
            if err:
                self._say(("다시 시작하지 못했습니다: " + err)[:80])
                return
            self.enabled = True
        self._update_tip()
        self._say("")

    # -- 키보드 훅 (모든 키 입력마다 호출되므로 최대한 짧게) ----------------------

    def _ll_proc(self, code, wparam, lparam):
        if code == 0:
            vk = _vk_at(lparam).value
            if vk == self.hook_vk:
                down = wparam in KEYDOWN_EVENTS
                if self.hook_tap:
                    # 수정 키 단독: 다른 키 없이 눌렀다 떼면 실행합니다. (키 입력은 그대로 통과)
                    if down:
                        if not self.tgt_down:
                            self.tgt_down = True
                            self.tap_armed = True
                    else:
                        self.tgt_down = False
                        if self.tap_armed:
                            self.tap_armed = False
                            PostMessage(self.hwnd, WM_KICK, 0, 0)
                elif down:
                    if self.tgt_down:
                        return 1
                    mods = self.hook_mods
                    if not mods or _cur_mods() == mods:
                        self.tgt_down = True
                        PostMessage(self.hwnd, WM_KICK, 0, 0)
                        return 1
                elif self.tgt_down:
                    self.tgt_down = False
                    return 1
            elif self.tap_armed and wparam in KEYDOWN_EVENTS:
                self.tap_armed = False
        return CallNextHookEx(None, code, wparam, lparam)

    # -- 변환 흐름 (전부 이벤트 기반) ---------------------------------------------

    def _on_hotkey(self, w, l):
        if self.state or not self.enabled or self.in_menu or self.cap_hook:
            return
        self.target = GetForegroundWindow()
        if not self.target:
            return
        self.t0 = GetTickCount64()
        self.state = 1
        self._begin_copy()

    def _begin_copy(self):
        if GetTickCount64() - self.t0 > 1000 or GetForegroundWindow() != self.target:
            self._cancel()
            return
        if _modifiers_down():  # 단축키의 수정 키를 뗄 때까지 잠깐 대기 (CapsLock 단축키는 해당 없음)
            SetTimer(self.hwnd, T_MODS, 15, None)
            return
        self.state = 2
        self.seq = GetClipboardSequenceNumber()
        SetTimer(self.hwnd, T_COPY, 750, None)  # 복사 응답이 없을 때의 전체 제한 시간
        SendInput(4, _COPY_KEYS, _INPUT_SIZE)

    def _on_clip(self, w, l):
        if self.state == 2 and GetClipboardSequenceNumber() != self.seq:
            self._read_and_convert()

    def _read_and_convert(self):
        if GetForegroundWindow() != self.target:
            self._cancel()
            return
        seq = GetClipboardSequenceNumber()
        text = _read_clipboard_text(self.hwnd)
        if text is None:  # 복사한 프로그램이 아직 클립보드를 쥐고 있음 → 잠깐 뒤 재시도
            SetTimer(self.hwnd, T_RETRY, 10, None)
            return
        if not text:
            self._cancel()
            return
        if len(text) > MAX_CHARS:
            self._cancel()
            self._say(f"선택한 글이 너무 깁니다. (최대 {MAX_CHARS // 10000}만 자)")
            return
        converted = convert_text(text)
        if converted == text or GetClipboardSequenceNumber() != seq or _modifiers_down():
            self._cancel()
            return
        self._cancel()
        if _write_clipboard_text(self.hwnd, converted):
            SendInput(4, _PASTE_KEYS, _INPUT_SIZE)
        else:
            self._say("클립보드에 접근하지 못해 변환하지 못했습니다.")

    def _cancel(self):
        if self.state:
            KillTimer(self.hwnd, T_MODS)
            KillTimer(self.hwnd, T_COPY)
            KillTimer(self.hwnd, T_RETRY)
            self.state = 0

    # -- 타이머 ------------------------------------------------------------------

    def _on_timer(self, tid, l):
        KillTimer(self.hwnd, tid)  # 모든 타이머는 1회용입니다.
        if tid == T_MODS:
            if self.state == 1:
                self._begin_copy()
        elif tid == T_COPY:
            self._cancel()
        elif tid == T_RETRY:
            if self.state == 2:
                self._read_and_convert()
        elif tid == T_CAPTURE:
            self._end_capture()
            self._say("시간이 지나 취소했습니다.")
            self._menu_refresh()
        elif tid == T_TRAY:
            self._add_tray()
        elif tid == T_QUIT:
            self._quit()

    # -- 트레이 아이콘/메뉴 ---------------------------------------------------------

    def _tip(self):
        return APP_NAME if self.enabled else APP_NAME + " (일시 중단됨)"

    def _add_tray(self):
        if self.diag or self.tray_ok:
            return
        if self.nid is None:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hangul_switcher.ico")
            icon = LoadImage(None, path, 1, 0, 0, 0x0010 | 0x0040)  # LR_LOADFROMFILE | LR_DEFAULTSIZE
            if not icon:
                icon = LoadIcon(None, 32512)  # 아이콘 파일이 없으면 기본 아이콘
            nid = NOTIFYICONDATAW()
            nid.cbSize = sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = 0x7  # NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = icon
            self.nid = nid
        self.nid.szTip = self._tip()
        if Shell_NotifyIcon(0, byref(self.nid)):  # NIM_ADD
            self.tray_ok = True
        elif self.tray_tries < 10:  # 부팅 직후 작업 표시줄이 준비되기 전일 수 있어 몇 번 다시 시도
            self.tray_tries += 1
            SetTimer(self.hwnd, T_TRAY, 3000, None)
        else:
            MessageBox(None, "트레이 아이콘을 등록하지 못해 프로그램을 종료합니다.", APP_NAME, 0x10)
            self._quit()

    def _update_tip(self):
        if self.tray_ok:
            self.nid.szTip = self._tip()
            Shell_NotifyIcon(1, byref(self.nid))  # NIM_MODIFY

    def _on_tray(self, w, l):
        if (l & 0xFFFF) in (0x0202, 0x0205):  # 왼쪽/오른쪽 버튼 뗌
            if self.menu:
                self._close_menu()
            elif GetTickCount64() - self.menu_closed_at > 400:
                # 방금 이 클릭 때문에 닫힌 직후라면 다시 열지 않습니다. (아이콘을 눌러 닫는 동작)
                self._open_menu()

    # -- 설정 창: 바깥을 클릭해 창이 비활성화될 때까지 계속 열려 있습니다 ------------------------

    def _say(self, text):
        self.status = text
        st = self.ctl.get(CID_STATUS)
        if st:
            SetWindowText(st, text)

    def _open_menu(self):
        if not self.menu_class_ok:
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._menu_wndproc
            wc.hInstance = self.hinst
            wc.hCursor = LoadCursor(None, 32512)  # IDC_ARROW
            wc.hbrBackground = 16                 # COLOR_BTNFACE + 1
            wc.lpszClassName = MENU_CLASS
            if not RegisterClass(byref(wc)):
                self._say("설정 창을 만들지 못했습니다: " + _err())
                return
            self.menu_class_ok = True
        try:
            self.auto = autostart_enabled()
        except OSError:
            self.auto = False
        pt = POINT()
        GetCursorPos(byref(pt))
        sw, sh = GetSystemMetrics(0), GetSystemMetrics(1)
        x = max(0, min(pt.x - MENU_W // 2, sw - MENU_W))
        y = pt.y - MENU_H - 8 if pt.y > sh // 2 else pt.y + 8
        y = max(0, min(y, sh - MENU_H))
        # WS_EX_TOOLWINDOW|TOPMOST, WS_POPUP|WS_BORDER
        hw = CreateWindowEx(0x88, MENU_CLASS, APP_NAME, 0x80800000, x, y, MENU_W, MENU_H, None, None, self.hinst, None)
        if not hw:
            self._say("설정 창을 만들지 못했습니다: " + _err())
            return
        self.menu = hw
        self.in_menu = True
        font = GetStockObject(17) or 0  # DEFAULT_GUI_FONT

        def make(cid, cls, text, style, cx, cy, cw, ch):
            h = CreateWindowEx(0, cls, text, style | 0x50000000, cx, cy, cw, ch, hw, cid, self.hinst, None)  # CHILD|VISIBLE
            SendMessage(h, 0x0030, font, 1)  # WM_SETFONT
            self.ctl[cid] = h

        tab = 0x10000
        make(10, "STATIC", APP_NAME, 0, 12, 10, 274, 18)
        make(CID_ENABLE, "BUTTON", "변환 사용", 0x3 | tab, 12, 34, 274, 22)             # BS_AUTOCHECKBOX
        make(CID_AUTO, "BUTTON", "컴퓨터 켤 때 자동 실행", 0x3 | tab, 12, 60, 274, 22)
        make(CID_SHORTCUT, "STATIC", "", 0x200, 12, 92, 180, 22)                       # SS_CENTERIMAGE
        make(CID_CHANGE, "BUTTON", "변경", tab, 196, 90, 90, 26)
        make(CID_RESET, "BUTTON", "CapsLock으로 초기화", tab, 12, 124, 274, 26)
        make(CID_STATUS, "STATIC", "", 0, 12, 158, 274, 30)
        make(CID_QUIT, "BUTTON", "프로그램 종료", tab, 12, 192, 274, 26)
        self._menu_refresh()
        ShowWindow(hw, 5)  # SW_SHOW
        SetForegroundWindow(hw)

    def _menu_refresh(self):
        c = self.ctl
        if not self.menu or not c:
            return
        SendMessage(c[CID_ENABLE], 0x00F1, 1 if self.enabled else 0, 0)  # BM_SETCHECK
        SendMessage(c[CID_AUTO], 0x00F1, 1 if self.auto else 0, 0)
        SetWindowText(c[CID_SHORTCUT], "단축키:  " + ("키를 누르세요…" if self.cap_hook else self.shortcut.text))
        SetWindowText(c[CID_CHANGE], "취소" if self.cap_hook else "변경")
        EnableWindow(c[CID_RESET], 0 if self.shortcut.text == "CapsLock" else 1)
        SetWindowText(c[CID_STATUS], self.status)

    def _close_menu(self):
        self._end_capture()
        hw = self.menu
        if hw:
            self.menu = None
            self.ctl = {}
            self.in_menu = False
            DestroyWindow(hw)  # 자식 컨트롤도 함께 사라집니다.
        self.menu_closed_at = GetTickCount64()

    def _on_menu_close(self, w, l):
        self._close_menu()

    def _menu_proc(self, hwnd, msg, wparam, lparam):
        if msg == 0x0111:  # WM_COMMAND
            if (wparam >> 16) == 0:  # BN_CLICKED
                self._on_menu_cmd(wparam & 0xFFFF)
            return 0
        if msg == 0x0006 and (wparam & 0xFFFF) == 0:  # WM_ACTIVATE / WA_INACTIVE: 창 밖을 클릭함
            PostMessage(self.hwnd, WM_MENU_CLOSE, 0, 0)
            return 0
        return DefWindowProc(hwnd, msg, wparam, lparam)

    def _on_menu_cmd(self, cid):
        if cid == CID_QUIT:
            self._quit()
            return
        if cid == CID_ENABLE:
            self._toggle_enabled()
        elif cid == CID_AUTO:
            try:
                set_autostart(not self.auto)
            except OSError as exc:
                self._say(("자동 실행 설정 실패: " + str(exc))[:80])
            else:
                self.auto = not self.auto
                self._say("")
        elif cid == CID_CHANGE:
            if self.cap_hook:
                self._end_capture()
                self._say("")
            else:
                self._start_capture()
        elif cid == CID_RESET:
            self._set_shortcut(parse_shortcut("CapsLock"))
        self._menu_refresh()

    # -- 단축키 지정 (키 눌러 지정) ---------------------------------------------------

    def _start_capture(self):
        if self.cap_hook:
            return
        self.cap_down.clear()
        self.cap_tap = 0
        self.cap_hook = SetWindowsHookEx(WH_KEYBOARD_LL, self._cap_cb, self.hinst, 0)
        if not self.cap_hook:
            self._say(("키 입력을 감시하지 못했습니다: " + _err())[:80])
            return
        self._say("새 단축키를 누르세요.  (Esc: 취소)")
        SetTimer(self.hwnd, T_CAPTURE, 10000, None)  # 안전장치: 10초 뒤 자동 취소

    def _end_capture(self):
        if self.cap_hook:
            UnhookWindowsHookEx(self.cap_hook)
            self.cap_hook = None
            KillTimer(self.hwnd, T_CAPTURE)

    def _cap_proc(self, code, wparam, lparam):
        if code == 0:
            vk = _vk_at(lparam).value
            down = wparam in KEYDOWN_EVENTS
            if vk in MOD_VK:  # 수정 키는 통과시키고 상태만 기록
                held = self.cap_down
                if down:
                    if vk not in held:
                        held.add(vk)
                        self.cap_tap = vk if len(held) == 1 else 0
                else:
                    held.discard(vk)
                    if self.cap_tap == vk:  # 수정 키 하나만 눌렀다 뗌 → 단독 단축키 후보
                        self.cap_tap = 0
                        PostMessage(self.hwnd, WM_CAPTURED, vk, 0)
            elif down:
                self.cap_tap = 0
                mods = 0
                for k in self.cap_down:
                    mods |= MOD_VK[k]
                PostMessage(self.hwnd, WM_CAPTURED, vk, mods)
                return 1  # 지정 중 누른 키는 다른 프로그램에 전달하지 않습니다.
        return CallNextHookEx(None, code, wparam, lparam)

    def _on_captured(self, vk, mods):
        if not self.cap_hook:
            return
        if vk == 0x1B and not mods:
            self._end_capture()
            self._say("취소했습니다.")
            self._menu_refresh()
            return
        try:
            sc = make_shortcut(mods, vk)
        except ValueError as exc:
            self._say(str(exc))  # 지정 모드는 유지: 다른 키를 다시 누르면 됩니다.
            return
        self._end_capture()
        self._set_shortcut(sc)
        self._menu_refresh()


_instance_mutex = None


def main():
    global _instance_mutex
    diag = "--self-test" in sys.argv
    _instance_mutex = CreateMutex(None, 0, "Local\\HangulSwitcher.SingleInstance")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: 두 개가 동시에 돌면 변환이 두 번 일어납니다.
        MessageBox(None, "이미 실행 중입니다. 트레이 아이콘을 확인해 주세요.", APP_NAME, 0x40)
        return
    try:
        app = App(diag)
        app.start()
    except Exception as exc:
        MessageBox(None, str(exc), APP_NAME, 0x10)
        return
    app.run()


if __name__ == "__main__":
    main()