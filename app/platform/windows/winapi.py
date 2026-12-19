"""The one door to the Win32 API for app/platform/windows.

Platform-specific (Windows): every ctypes, winreg and msvcrt call of the
Windows modules goes through here, built on first use, so the modules import
on Linux and their tests replace these few functions with fakes. The numbers
are defined here because `subprocess.CREATE_*` and friends exist only on
Windows. The ctypes code below runs only on Windows (tests_windows/).
"""

from __future__ import annotations

import ctypes
import functools
import struct
import uuid
from ctypes import wintypes

# process creation flags (CreateProcess)
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000

# errors (GetLastError)
ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5
ERROR_BROKEN_PIPE = 109
ERROR_SEM_TIMEOUT = 121
ERROR_ALREADY_EXISTS = 183
ERROR_PIPE_BUSY = 231
ERROR_NO_DATA = 232
ERROR_PIPE_NOT_CONNECTED = 233
ERROR_PIPE_CONNECTED = 535
ERROR_OPERATION_ABORTED = 995
ERROR_IO_PENDING = 997

# named pipes and files
PIPE_ACCESS_DUPLEX = 0x00000003
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
FILE_FLAG_OVERLAPPED = 0x40000000
PIPE_TYPE_BYTE = PIPE_READMODE_BYTE = PIPE_WAIT = 0
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
OPEN_EXISTING = 3
ATTACH_PARENT_PROCESS = 0xFFFFFFFF     # (DWORD)-1: the console of the program that started this one
SECURITY_SQOS_PRESENT, SECURITY_IDENTIFICATION = 0x00100000, 0x00010000
WAIT_OBJECT_0, WAIT_TIMEOUT, WAIT_FAILED, INFINITE = 0, 0x102, 0xFFFFFFFF, 0xFFFFFFFF
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

# Known Folder ids (shell32 SHGetKnownFolderPath)
FOLDERID = {
    "RoamingAppData": "3EB685DB-65F9-4CF6-A03A-E3EF65729F3D",
    "LocalAppData": "F1B32785-6FBA-4FCF-9D55-7B8E7F157091",
    "Downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "Videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "Music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "Documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
}

_H, _D, _B, _P = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, ctypes.c_void_p
_SIGNATURES = {     # name: (dll, restype, argtypes); handles must not be cut to 32 bits
    "CreateNamedPipeW": ("kernel32", _H, [wintypes.LPCWSTR, _D, _D, _D, _D, _D, _D, _P]),
    "ConnectNamedPipe": ("kernel32", _B, [_H, _P]),
    "CreateFileW": ("kernel32", _H, [wintypes.LPCWSTR, _D, _D, _P, _D, _D, _H]),
    "ReadFile": ("kernel32", _B, [_H, _P, _D, _P, _P]),
    "WriteFile": ("kernel32", _B, [_H, _P, _D, _P, _P]),
    "GetOverlappedResult": ("kernel32", _B, [_H, _P, _P, _B]),
    "CancelIoEx": ("kernel32", _B, [_H, _P]),
    "CloseHandle": ("kernel32", _B, [_H]),
    "CreateEventW": ("kernel32", _H, [_P, _B, _B, wintypes.LPCWSTR]),
    "WaitForSingleObject": ("kernel32", _D, [_H, _D]),
    "WaitNamedPipeW": ("kernel32", _B, [wintypes.LPCWSTR, _D]),
    "CreateMutexW": ("kernel32", _H, [_P, _B, wintypes.LPCWSTR]),
    "AttachConsole": ("kernel32", _B, [_D]),
    "GetCurrentProcess": ("kernel32", _H, []),
    "TerminateProcess": ("kernel32", _B, [_H, ctypes.c_uint]),
    "LocalFree": ("kernel32", _P, [_P]),
    "OpenProcessToken": ("advapi32", _B, [_H, _D, _P]),
    "GetTokenInformation": ("advapi32", _B, [_H, ctypes.c_int, _P, _D, _P]),
    "ConvertSidToStringSidW": ("advapi32", _B, [_P, _P]),
    "ConvertStringSecurityDescriptorToSecurityDescriptorW":
        ("advapi32", _B, [wintypes.LPCWSTR, _D, _P, _P]),
    "GetSecurityInfo": ("advapi32", _D, [_H, ctypes.c_int, _D, _P, _P, _P, _P, _P]),
    "LookupPrivilegeValueW": ("advapi32", _B, [wintypes.LPCWSTR, wintypes.LPCWSTR, _P]),
    "SHGetKnownFolderPath": ("shell32", ctypes.c_long, [_P, _D, _H, _P]),
    "CoTaskMemFree": ("ole32", None, [_P]),
    "DwmSetWindowAttribute": ("dwmapi", ctypes.c_long, [wintypes.HWND, _D, _P, _D]),
    "GetNamedPipeServerProcessId": ("kernel32", _B, [_H, _P]),
    "AllowSetForegroundWindow": ("user32", _B, [_D]),
    "GetForegroundWindow": ("user32", wintypes.HWND, []),
    "FlashWindowEx": ("user32", _B, [_P]),
}


class _Api:
    """The Win32 functions with their signatures, looked up by attribute."""

    def __init__(self):
        self._dlls = {}

    def __getattr__(self, name):
        if name not in _SIGNATURES:
            raise AttributeError(name)
        dll_name, restype, argtypes = _SIGNATURES[name]
        dll = self._dlls.get(dll_name)
        if dll is None:
            dll = self._dlls[dll_name] = ctypes.WinDLL(dll_name, use_last_error=True)
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = restype, argtypes
        setattr(self, name, fn)
        return fn


@functools.lru_cache(maxsize=None)
def api() -> _Api:
    return _Api()


def set_window_attribute(hwnd: int, attribute: int, value: int) -> bool:
    """DwmSetWindowAttribute with a 4-byte value (a BOOL); True when Windows took it."""
    data = ctypes.c_int32(value)
    result = api().DwmSetWindowAttribute(hwnd, attribute, ctypes.pointer(data),
                                         ctypes.sizeof(data))
    return result == 0


def last_error() -> int:
    return ctypes.get_last_error()


def error(code: int) -> OSError:
    """The OSError for a Win32 error code (FileNotFoundError for 2,
    PermissionError for 5, ...), with `winerror` set. ctypes.WinError on
    Windows; the same kinds where it does not exist (the Linux tests)."""
    maker = getattr(ctypes, "WinError", None)
    if maker is not None:
        return maker(code)
    kind = {ERROR_FILE_NOT_FOUND: FileNotFoundError,
            ERROR_ACCESS_DENIED: PermissionError}.get(code, OSError)
    exc = kind(code, f"Windows error {code}")
    exc.winerror = code
    return exc


def winreg():
    import winreg as module     # Windows only
    return module


def msvcrt():
    import msvcrt as module     # Windows only
    return module


def valid(handle) -> bool:
    return handle not in (None, 0, INVALID_HANDLE_VALUE)


def close_handle(handle) -> None:
    if valid(handle):
        api().CloseHandle(handle)


class GUID(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]


def known_folder(folder_id: str) -> str | None:
    """The folder's path (flags 0: never created, redirection followed), or
    None when Windows has none."""
    guid = GUID.from_buffer_copy(uuid.UUID(folder_id).bytes_le)
    out = ctypes.c_wchar_p()
    failed = api().SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0
    try:
        return None if failed else out.value
    finally:
        api().CoTaskMemFree(out)        # freed on failure too, as documented


def _sid_string(psid) -> str | None:
    out = ctypes.c_wchar_p()
    if not api().ConvertSidToStringSidW(psid, ctypes.pointer(out)):
        return None
    try:
        return out.value
    finally:
        api().LocalFree(out)


def _token_info(info_class: int):
    """The filled buffer itself: pointers inside it (TOKEN_USER's SID) point
    into it, so the caller keeps it alive while it reads them."""
    token = _H()
    if not api().OpenProcessToken(api().GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise error(last_error())
    try:
        size = _D()
        api().GetTokenInformation(token, info_class, None, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        if not api().GetTokenInformation(token, info_class, buf, size, ctypes.byref(size)):
            raise error(last_error())
        return buf
    finally:
        close_handle(token.value)


@functools.lru_cache(maxsize=None)
def user_sid() -> str:
    """The current user's SID as a string (TOKEN_USER: the SID pointer first)."""
    buf = _token_info(1)                                    # TokenUser
    sid = _sid_string(ctypes.c_void_p.from_buffer(buf).value)   # buf still alive
    if not sid:
        raise error(last_error())
    return sid


def has_privilege(name: str) -> bool:
    """True when the token holds the privilege at all (enabled or not:
    `shutdown.exe` enables SeShutdownPrivilege itself)."""
    luid = ctypes.c_ulonglong()
    if not api().LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
        return False
    raw = _token_info(3)                                    # TokenPrivileges
    (count,) = struct.unpack_from("<I", raw, 0)
    for i in range(count):      # LUID_AND_ATTRIBUTES: LowPart, HighPart, Attributes
        low, high, _ = struct.unpack_from("<IiI", raw, 4 + 12 * i)
        if (high << 32) | low == luid.value:
            return True
    return False


def owner_sid(handle) -> str | None:
    """The owning SID of a kernel object (a pipe), or None."""
    owner, sd = ctypes.c_void_p(), ctypes.c_void_p()
    # SE_KERNEL_OBJECT = 6, OWNER_SECURITY_INFORMATION = 1
    if api().GetSecurityInfo(handle, 6, 1, ctypes.byref(owner), None, None, None,
                             ctypes.byref(sd)) != 0:
        return None
    try:
        return _sid_string(owner)
    finally:
        api().LocalFree(sd)


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", _D), ("lpSecurityDescriptor", _P), ("bInheritHandle", _B)]


def security_attributes(sddl: str) -> SECURITY_ATTRIBUTES:
    """Attributes holding the descriptor made from `sddl` (kept for the
    process lifetime: the listener lives as long as the app)."""
    sd = ctypes.c_void_p()
    if not api().ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(sd), None):
        raise error(last_error())
    return SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)


def create_mutex(name: str):
    """(handle, already_existed). A failed create gives (None, False)."""
    handle = api().CreateMutexW(None, False, name)
    already = last_error() == ERROR_ALREADY_EXISTS
    return (handle if valid(handle) else None), already
