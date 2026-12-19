"""The Win32 door's token reads, on Linux with a fake
that behaves like Windows: TOKEN_USER's SID pointer points INTO the buffer
Windows filled, so that buffer must still be alive when the SID is turned
into text (it was read from a freed buffer before)."""

import ctypes
import struct
import unittest
import weakref
from unittest import mock

from app.platform.windows import winapi

SID_BYTES = b"\x01\x05\x00\x00\x00\x00\x00\x05"     # stands in for a binary SID


class FakeTokenApi:
    def __init__(self):
        self.filled = None          # weak reference to the buffer Windows filled

    def GetCurrentProcess(self):
        return 1

    def OpenProcessToken(self, process, access, token_ref):
        return True

    def CloseHandle(self, handle):
        return True

    def LocalFree(self, ptr):
        return None

    def GetTokenInformation(self, token, info_class, buf, size, size_ref):
        if buf is None:
            ctypes.memmove(size_ref, struct.pack("<I", 64), 4)
            return False
        address = ctypes.addressof(buf)
        ctypes.memmove(buf, struct.pack("<Q", address + 16), 8)   # Sid -> inside buf
        ctypes.memmove(address + 16, SID_BYTES, len(SID_BYTES))
        self.filled = weakref.ref(buf)
        return True

    def ConvertSidToStringSidW(self, psid, out_ptr):
        buf = self.filled() if self.filled else None
        if buf is None:
            raise AssertionError("the SID was read after its buffer was freed")
        start = ctypes.addressof(buf)
        if not start <= psid < start + len(buf):
            raise AssertionError("the SID pointer is outside the filled buffer")
        if ctypes.string_at(psid, len(SID_BYTES)) != SID_BYTES:
            raise AssertionError("the SID bytes are not the ones Windows wrote")
        self.text = ctypes.create_unicode_buffer("S-1-5-21-7-8-9-1001")   # "LocalAlloc"
        ctypes.memmove(out_ptr, struct.pack("<Q", ctypes.addressof(self.text)), 8)
        return True


class UserSidTest(unittest.TestCase):
    def setUp(self):
        winapi.user_sid.cache_clear()
        self.addCleanup(winapi.user_sid.cache_clear)

    def test_sid_is_read_while_the_token_buffer_is_alive(self):
        with mock.patch.object(winapi, "api", return_value=FakeTokenApi()):
            self.assertEqual(winapi.user_sid(), "S-1-5-21-7-8-9-1001")


class ApiDoorTest(unittest.TestCase):
    def test_an_unknown_function_is_an_attribute_error(self):
        """Review fix: hasattr and mock work on the door (it raised KeyError)."""
        self.assertFalse(hasattr(winapi.api(), "NoSuchFunction"))


if __name__ == "__main__":
    unittest.main()
