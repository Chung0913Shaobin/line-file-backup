from __future__ import annotations

import ctypes
import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .identity import canonical_mid


def documents_directory() -> Path:
    """Resolve Documents, including Windows/OneDrive folder redirection."""
    if os.name == "nt":
        class GUID(ctypes.Structure):
            _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                        ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]
        guid = GUID.from_buffer_copy(uuid.UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le)
        result = ctypes.c_void_p()
        shell = ctypes.windll.shell32
        shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), ctypes.c_uint32,
                                               ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        shell.SHGetKnownFolderPath.restype = ctypes.c_long
        if shell.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(result)) == 0:
            try:
                return Path(ctypes.wstring_at(result))
            finally:
                ctypes.windll.ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
                ctypes.windll.ole32.CoTaskMemFree(result)
    return Path.home() / "Documents"


def data_directory() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "share")))
    path = base / "LineAutoBackup"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Chat:
    name: str
    automation_id: str = ""

    @property
    def key(self) -> str:
        # Display names alone are allowed only when unique in the discovered list.
        return canonical_mid(self.automation_id) or self.automation_id or self.name


@dataclass
class Profile:
    # None means conservative automatic discovery; selectors can be chosen in GUI.
    chat_list: dict | None = None
    messages: dict | None = None
    header: dict | None = None
    chat_name_regex: str = r"^(?P<name>[^\r\n]+)"
    filename_regex: str = r"(?im)^\s*(?P<name>[^\\/:*?\"<>|\r\n]+\.[a-z0-9_-]{1,20})\s*$"
    filename_auto_id: str = ""
    # Empty by default: never assume a generic UI control ID is a message ID.
    message_id_regex: str = ""
    download_names: list[str] = field(default_factory=lambda: [
        "另存新檔", "另存新檔…", "另存新檔...", "另存為", "Save as", "Save As",
        "下載", "下载", "Download", "儲存", "保存", "Save",
    ])
    card_types: list[str] = field(default_factory=lambda: ["ListItem", "Group", "Custom"])
    # Optional regex when the local LINE version exposes its outgoing-message marker.
    outgoing_regex: str = ""


@dataclass
class Settings:
    backup_root: str = field(default_factory=lambda: str(documents_directory() / "LINE自動備份"))
    chats: list[Chat] = field(default_factory=list)
    poll_seconds: float = 15.0
    download_timeout: float = 180.0
    include_existing: bool = False
    notify: bool = True
    allow_chat_switching: bool = False
    interaction_idle_seconds: float = 10.0
    profile: Profile = field(default_factory=Profile)
    recent_count: int = 100
    max_history_pages: int = 20
    account_mid: str = ''
    auto_start: bool = True

    @classmethod
    def load(cls, path: Path) -> "Settings":
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        allowed = cls.__dataclass_fields__
        values = {k: v for k, v in raw.items() if k in allowed and k not in ("chats", "profile")}
        values["chats"] = [Chat(**c) for c in raw.get("chats", [])]
        profile = raw.get("profile", {})
        values["profile"] = Profile(**{k: v for k, v in profile.items() if k in Profile.__dataclass_fields__})
        if values.get('account_mid'):
            values['account_mid'] = canonical_mid(values['account_mid']) or values['account_mid']
        return cls(**values)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)

    def validate(self, background=False) -> None:
        import re
        if not self.chats:
            raise ValueError("請至少勾選一個聊天室。")
        if len({c.key for c in self.chats}) != len(self.chats):
            raise ValueError("聊天室識別重複，請重新偵測。")
        if not Path(self.backup_root).expanduser().is_absolute():
            raise ValueError("備份位置必須是完整路徑。")
        if not 2 <= self.poll_seconds <= 300:
            raise ValueError("輪詢間隔需介於 2 至 300 秒。")
        if not 10 <= self.download_timeout <= 3600:
            raise ValueError("下載逾時需介於 10 至 3600 秒。")
        if not 10 <= self.recent_count <= 100 or not 1 <= self.max_history_pages <= 100:
            raise ValueError('每頁訊息數需為 10 至 100，回補頁數需為 1 至 100。')
        if background:
            return
        if not 5 <= self.interaction_idle_seconds <= 300:
            raise ValueError("操作等待時間需介於 5 至 300 秒。")
        for pattern in (self.profile.chat_name_regex, self.profile.filename_regex,
                        self.profile.message_id_regex, self.profile.outgoing_regex):
            if pattern:
                re.compile(pattern)
