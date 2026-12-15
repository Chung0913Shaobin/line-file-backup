from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable


class Cancelled(Exception):
    pass


class CompatibilityError(RuntimeError):
    pass


class ObservationDeferred(RuntimeError):
    """A normal wait for an open chat or an appropriate moment for UI operations."""


def safe_name(value: str, limit: int = 110) -> str:
    value = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", value).strip(" .")
    value = value or "未命名"
    if re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", value):
        value = "_" + value
    # Preserve extensions while bounding UTF-16 filename length for Windows paths.
    if len(value.encode("utf-16-le")) // 2 > limit:
        suffix = Path(value).suffix[:20]
        base = value[:-len(suffix)] if suffix else value
        while base and len((base + suffix).encode("utf-16-le")) // 2 > limit:
            base = base[:-1]
        value = base.rstrip(" .") + suffix
    return value


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


@dataclass
class Attachment:
    key: str
    filename: str
    metadata: str = ""
    expected_size: int | None = None
    control: object = None
    button: object = None
    action_mode: str = "button"


@dataclass
class BackupResult:
    chat: str
    filename: str
    destination: str
    size: int
    sha256: str
    completed_at: str
    reused: bool = False


class BackupStore:
    """Durable job journal. Success is committed only after copy and verification."""

    def __init__(self, database: Path):
        database.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, timeout=20)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                chat_key TEXT NOT NULL, message_key TEXT NOT NULL, chat_name TEXT NOT NULL,
                filename TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                destination TEXT, size INTEGER, sha256 TEXT, completed_at TEXT,
                attempts INTEGER NOT NULL DEFAULT 0, retry_after REAL NOT NULL DEFAULT 0,
                error TEXT, updated_at TEXT NOT NULL,
                PRIMARY KEY(chat_key, message_key)
            );
        """)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def get(self, chat_key: str, message_key: str):
        return self.db.execute("SELECT * FROM jobs WHERE chat_key=? AND message_key=?",
                               (chat_key, message_key)).fetchone()

    def discover(self, chat_key: str, chat_name: str, item: Attachment, ignore=False) -> None:
        self.db.execute("""INSERT OR IGNORE INTO jobs
            (chat_key,message_key,chat_name,filename,status,updated_at) VALUES (?,?,?,?,?,?)""",
                        (chat_key, item.key, chat_name, item.filename,
                         "ignored" if ignore else "pending", datetime.now().astimezone().isoformat()))
        # Enabling history backup later must requeue previously ignored cards.
        if not ignore:
            self.db.execute("""UPDATE jobs SET status='pending' WHERE chat_key=? AND
                message_key=? AND status='ignored'""", (chat_key, item.key))
        self.db.commit()

    def retry_ready(self, chat_key: str, key: str) -> bool:
        row = self.get(chat_key, key)
        if row is None or row["status"] in ("ignored", "success"):
            return False
        return row["retry_after"] <= time.time()

    def destination_plan(self, chat_key: str, key: str, path: Path) -> None:
        self.db.execute("UPDATE jobs SET destination=?,status='downloading',updated_at=? "
                        "WHERE chat_key=? AND message_key=?",
                        (str(path), datetime.now().astimezone().isoformat(), chat_key, key))
        self.db.commit()

    def failed(self, chat_key: str, key: str, error: str) -> None:
        row = self.get(chat_key, key)
        attempts = (row["attempts"] if row else 0) + 1
        delay = min(300, 5 * (2 ** min(attempts - 1, 6)))
        self.db.execute("""UPDATE jobs SET status='failed',attempts=?,retry_after=?,error=?,
            updated_at=? WHERE chat_key=? AND message_key=?""",
                        (attempts, time.time() + delay, error[:2000],
                         datetime.now().astimezone().isoformat(), chat_key, key))
        self.db.commit()

    def defer(self, chat_key: str, key: str, reason: str) -> None:
        self.db.execute("""UPDATE jobs SET status='pending',retry_after=?,error=?,updated_at=?
            WHERE chat_key=? AND message_key=?""",
                        (time.time()+5, reason[:2000], datetime.now().astimezone().isoformat(), chat_key, key))
        self.db.commit()

    def success(self, chat_key: str, key: str, result: BackupResult) -> None:
        self.db.execute("""UPDATE jobs SET status='success',destination=?,size=?,sha256=?,
            completed_at=?,error=NULL,retry_after=0,updated_at=?
            WHERE chat_key=? AND message_key=?""",
                        (result.destination, result.size, result.sha256, result.completed_at,
                         result.completed_at, chat_key, key))
        self.db.commit()

    def recent(self, limit=200) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?", (limit,))]

    def pending_count(self) -> int:
        return self.db.execute("SELECT count(*) FROM jobs WHERE status IN "
                               "('pending','downloading','failed')").fetchone()[0]


class BackupWriter:
    def __init__(self, root: Path, store: BackupStore):
        self.root = root.expanduser().resolve()
        self.store = store

    def folder(self, chat_name: str, chat_key: str, now: datetime) -> Path:
        # Suffix distinguishes chats whose sanitized display names would collide.
        short = hashlib.sha256(chat_key.encode()).hexdigest()[:6]
        folder = self.root / now.strftime("%Y-%m-%d") / (safe_name(chat_name, 48) + "_" + short)
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def write(self, chat_key: str, chat_name: str, item: Attachment, source: Path,
              now: datetime | None = None, cancelled: Callable[[], bool] = lambda: False) -> BackupResult:
        if cancelled():
            raise Cancelled()
        if not source.is_file() or source.is_symlink():
            raise OSError("下載檔不存在或不是一般檔案。")
        before = source.stat()
        if item.expected_size is not None and before.st_size != item.expected_size:
            raise OSError(f"檔案大小不符：預期 {item.expected_size}，實際 {before.st_size} bytes。")
        now = now or datetime.now().astimezone()
        directory = self.folder(chat_name, chat_key, now)
        filename = safe_name(item.filename)
        fd, temporary = tempfile.mkstemp(prefix=".備份中_", suffix=".part", dir=directory)
        temp = Path(temporary)
        try:
            sha = hashlib.sha256()
            with source.open("rb") as original, os.fdopen(fd, "wb") as target:
                for block in iter(lambda: original.read(1024 * 1024), b""):
                    if cancelled():
                        raise Cancelled()
                    sha.update(block)
                    target.write(block)
                target.flush()
                os.fsync(target.fileno())
            after = source.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise OSError("下載來源仍在變動，稍後會重試。")
            checksum = sha.hexdigest()
            if digest_file(temp) != checksum:
                raise OSError("備份檔校驗失敗。")

            # A previous run may have finished the copy just before DB commit.
            previous = self.store.get(chat_key, item.key)
            planned = Path(previous["destination"]) if previous and previous["destination"] else None
            if (planned and planned.parent == directory and planned.is_file()
                    and planned.stat().st_size == before.st_size and digest_file(planned) == checksum):
                return BackupResult(chat_name, item.filename, str(planned), before.st_size,
                                    checksum, now.isoformat(), reused=True)

            stem, suffix = Path(filename).stem, Path(filename).suffix
            for n in range(10000):
                candidate = directory / (filename if n == 0 else f"{stem} ({n}){suffix}")
                # Save intent before publication so restart recovery is deterministic.
                if candidate.exists():
                    continue
                self.store.destination_plan(chat_key, item.key, candidate)
                try:
                    # Hard link publishes a fully written file without overwriting.
                    # On filesystems lacking hardlinks, use exclusive creation below.
                    os.link(temp, candidate)
                except FileExistsError:
                    continue
                except OSError:
                    if os.name == "nt":
                        try:
                            # Windows rename is atomic and refuses an existing target,
                            # also on volumes where hard links are unavailable.
                            os.rename(temp, candidate)
                        except FileExistsError:
                            continue
                        return BackupResult(chat_name, item.filename, str(candidate), before.st_size,
                                            checksum, now.isoformat())
                    try:
                        with candidate.open("xb") as output, temp.open("rb") as inp:
                            for block in iter(lambda: inp.read(1024 * 1024), b""):
                                if cancelled():
                                    raise Cancelled()
                                output.write(block)
                            output.flush()
                            os.fsync(output.fileno())
                        if digest_file(candidate) != checksum:
                            raise OSError("目的地寫入後校驗失敗。")
                    except FileExistsError:
                        continue
                    except BaseException:
                        candidate.unlink(missing_ok=True)
                        raise
                return BackupResult(chat_name, item.filename, str(candidate), before.st_size,
                                    checksum, now.isoformat())
            raise OSError("同名檔案過多，無法建立新的備份檔。")
        finally:
            temp.unlink(missing_ok=True)


def wait_until_complete(path: Path, timeout: float, cancelled: Callable[[], bool],
                        expected_size: int | None = None, stable_seconds: float = 2.0) -> Path:
    """Wait for completion, then copy/hash separately. Never use old download files."""
    deadline = time.monotonic() + timeout
    previous = None
    stable_since = None
    while time.monotonic() < deadline:
        if cancelled():
            raise Cancelled()
        try:
            stat = path.stat()
            state = (stat.st_size, stat.st_mtime_ns)
            valid_size = expected_size is None or stat.st_size == expected_size
            if state == previous and valid_size:
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since >= stable_seconds:
                    # On Windows, failure to open while exclusively locked retries here.
                    if os.name == "nt":
                        import ctypes
                        from ctypes import wintypes
                        api = ctypes.WinDLL("kernel32", use_last_error=True)
                        api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                                   ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                   wintypes.HANDLE]
                        api.CreateFileW.restype = wintypes.HANDLE
                        api.CloseHandle.argtypes = [wintypes.HANDLE]
                        handle = api.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
                        if handle == ctypes.c_void_p(-1).value:
                            raise OSError(ctypes.get_last_error(), "下載檔仍被占用")
                        api.CloseHandle(handle)
                    else:
                        with path.open("rb"):
                            pass
                    return path
            else:
                stable_since = None
            previous = state
        except (OSError, PermissionError):
            stable_since = None
        time.sleep(0.1)
    raise TimeoutError("LINE 下載未完成或無法確認完整性，沒有回報備份成功。")


def append_manifest(root: Path, result: BackupResult) -> None:
    """A convenient append-only human-readable mirror; SQLite remains authoritative."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / "備份紀錄.jsonl").open("a", encoding="utf-8") as out:
        from dataclasses import asdict
        out.write(json.dumps(asdict(result), ensure_ascii=False) + "\n")
