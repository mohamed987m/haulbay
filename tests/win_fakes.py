"""A fake `winreg` for the Windows module tests on Linux
(HKEY_CURRENT_USER, and HKEY_LOCAL_MACHINE read in its 32- or 64-bit view;
key names are case-insensitive, as on Windows)."""


class _Key:
    def __init__(self, reg, path):
        self.reg, self.path = reg, path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    HKEY_LOCAL_MACHINE = "HKLM"
    REG_SZ = 1
    KEY_SET_VALUE = 2
    KEY_READ = 0x20019
    KEY_WOW64_64KEY = 0x100
    KEY_WOW64_32KEY = 0x200

    def __init__(self):
        self.keys = {}          # HKCU: lower-case path -> {value name: data}
        self.machine = {}       # HKLM: (view 32 or 64, lower-case path) -> {value name: data}

    def CreateKey(self, root, path):
        if root == self.HKEY_LOCAL_MACHINE:
            raise PermissionError(5, "a standard user cannot write HKLM")
        self.keys.setdefault(path.lower(), {})
        return _Key(self, path.lower())

    def OpenKey(self, root, path, reserved=0, access=0):
        if root == self.HKEY_LOCAL_MACHINE:
            where = (32 if access & self.KEY_WOW64_32KEY else 64, path.lower())
            if where not in self.machine:
                raise FileNotFoundError(2, "no such key")
            return _Key(self, where)
        if path.lower() not in self.keys:
            raise FileNotFoundError(2, "no such key")
        return _Key(self, path.lower())

    def set_machine(self, path, data, view=64):
        """What an installer wrote under HKLM (the key's default value)."""
        self.machine[(view, path.lower())] = {"": data}

    def SetValueEx(self, key, name, reserved, kind, value):
        if isinstance(key.path, tuple):
            raise PermissionError(5, "a standard user cannot write HKLM")
        self.keys[key.path][name] = value

    def QueryValueEx(self, key, name):
        store = self.machine if isinstance(key.path, tuple) else self.keys
        try:
            return store[key.path][name], self.REG_SZ
        except KeyError:
            raise FileNotFoundError(2, "no such value") from None

    def DeleteValue(self, key, name):
        if name not in self.keys[key.path]:
            raise FileNotFoundError(2, "no such value")
        del self.keys[key.path][name]

    def DeleteKey(self, root, path):
        if root == self.HKEY_LOCAL_MACHINE:
            raise PermissionError(5, "a standard user cannot write HKLM")
        if path.lower() not in self.keys:
            raise FileNotFoundError(2, "no such key")
        del self.keys[path.lower()]

    def value(self, path, name=""):
        return self.keys.get(path.lower(), {}).get(name)
