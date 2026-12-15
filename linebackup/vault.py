"""Per-user Windows DPAPI storage; credentials never enter settings or exports."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .core import CompatibilityError


class Vault:
    def __init__(self, directory: Path, codec=None):
        self.directory = directory
        self.codec = codec

    def seal(self, payload: dict) -> bytes:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        if self.codec is not None:
            return self.codec.seal(data)
        if os.name != 'nt':
            raise CompatibilityError('正式登入資料使用 Windows DPAPI；請在 Windows 執行。')
        import win32crypt
        return win32crypt.CryptProtectData(data, 'LINE Background Backup', None, None, None, 1)

    def open(self, data: bytes) -> dict:
        if self.codec is not None:
            raw = self.codec.open(data)
        else:
            if os.name != 'nt':
                raise CompatibilityError('此登入資料只能由原本的 Windows 使用者開啟。')
            import win32crypt
            raw = win32crypt.CryptUnprotectData(data, None, None, None, 1)[1]
        result = json.loads(raw.decode('utf-8'))
        if not isinstance(result, dict):
            raise ValueError('無效的登入或待處理資料')
        return result

    def save(self, name: str, payload: dict) -> None:
        data = self.seal(payload)
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.登入資料_', dir=self.directory)
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.directory / name)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def load(self, name: str) -> dict:
        return self.open((self.directory / name).read_bytes())


SESSION_FILE = '登入資料.dpapi'
