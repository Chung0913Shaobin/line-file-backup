"""Conservative LINE adapter; UIA and context-menu messages, never hardware input.

LINE does not publish a desktop automation contract. The diagnostic/mapping UI
is intentional: unknown layouts fail visibly instead of silently clicking.
"""
from __future__ import annotations

import hashlib
import ntpath
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from .config import Chat, Profile
from . import __version__
from .activity import interaction_permission, windows_activity
from .native_menu import menu_point, post_context_menu
from .core import Attachment, Cancelled, CompatibilityError, ObservationDeferred, safe_name, wait_until_complete


def text_of(control) -> str:
    return (control.element_info.name or "").strip()


def kind(control) -> str:
    return control.element_info.control_type


def runtime_key(control) -> tuple:
    return tuple(control.element_info.runtime_id)


def window_state(window) -> str:
    if window is None:
        return "unknown"
    try:
        if window.is_minimized():
            return "minimized"
        if not window.is_visible():
            return "hidden"
        return "normal"
    except AttributeError:
        return "unknown"
    except Exception:
        return "unavailable"


def has_pattern(control, name: str) -> bool:
    try:
        return getattr(control, "iface_" + name) is not None
    except Exception:
        return False


def legacy_interface(control):
    try:
        interface = getattr(control, "iface_legacy_iaccessible", None)
        if interface is not None:
            return interface
    except Exception:
        pass
    # Some pywinauto releases do not expose the wrapper property.
    element = getattr(control.element_info, "element", None)
    if element is None:
        return None
    try:
        from pywinauto.uia_defines import get_elem_interface
        return get_elem_interface(element, "LegacyIAccessible")
    except Exception:
        return None


def menu_action(control):
    """Only used on an exact permitted label inside a newly opened LINE menu."""
    if has_pattern(control, "invoke"):
        return "Invoke", control.iface_invoke.Invoke
    interface = legacy_interface(control)
    if interface is not None:
        return "LegacyIAccessible", interface.DoDefaultAction
    return None


def normalize_action(value: str) -> str:
    value = value.split("\t", 1)[0].strip().rstrip(".… ")
    value = re.sub(r"\s*[（(]&?[A-Za-z][）)]\s*$", "", value)
    return value.replace("&", "").strip().rstrip(".… ").casefold()


def parse_qt_file_message(text: str, profile: Profile, chat_name="") -> tuple[str, str, int | None] | None:
    """LINE Qt exposes files as 'sender, 檔案, filename, timestamp', without size."""
    if profile.outgoing_regex and re.search(profile.outgoing_regex, text):
        return None
    candidate = text[len(chat_name)+2:] if chat_name and text.startswith(chat_name+", ") else text
    match = re.search(
        r"(?:^|,\s*)(?:檔案|文件|File),\s*(?P<filename>.+?),\s*"
        r"(?:(?P<size>[\d.,]+\s*(?:[KMGT]?i?B|bytes?|位元組|字節)),\s*)?"
        r"(?P<time>(?:(?:上午|下午|AM|PM)\s*)?\d{1,2}[:：]\d{2}(?:\s*(?:AM|PM))?)"
        r"(?:,\s*(?:已讀|已傳送|Read|Delivered))?\s*$", candidate, re.IGNORECASE)
    if not match:
        return None
    filename = match.group("filename").strip()
    if re.fullmatch(profile.filename_regex, filename) is None:
        return None
    raw_size = match.group("size") or ""
    count = re.fullmatch(r"(?i)([\d,]+)\s*(?:bytes?|位元組|字節)", raw_size)
    metadata = re.sub(r",\s*(?:已讀|已傳送|Read|Delivered)\s*$","",text,flags=re.IGNORECASE)
    return filename, metadata, int(count.group(1).replace(",", "")) if count else None


def message_date_label(text: str) -> str | None:
    labels = {"今天":0, "Today":0, "昨天":1, "Yesterday":1}
    if text in labels:
        return (datetime.now().astimezone().date()-timedelta(days=labels[text])).isoformat()
    match = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日", text)
    if match:
        try:
            return datetime(*map(int, match.groups())).date().isoformat()
        except ValueError:
            return None
    return None


def class_of(control) -> str:
    return getattr(control.element_info, "class_name", "") or ""


def ancestor_with_class(control, class_name: str):
    current = control
    for _ in range(20):
        if class_of(current) == class_name:
            return current
        try:
            current = current.parent()
        except (AttributeError, RuntimeError):
            return None
        if current is None:
            return None
    return None


def line_role(control) -> str:
    """Identify roles by the observed LINE Qt structure, never by a row index."""
    if kind(control) == "List" and class_of(control) == "LcListView":
        if ancestor_with_class(control, "MainChatPanel") is not None:
            return "聊天室列表"
        if ancestor_with_class(control, "ChatMessageView") is not None:
            return "訊息區域"
    if kind(control) == "Button" and class_of(control) == "LcButton":
        try:
            toolbar = control.parent()
            if class_of(toolbar.parent()) == "ChatMessagePanel":
                children = toolbar.children()
                if children and runtime_key(children[0]) == runtime_key(control):
                    return "聊天標題"
        except (AttributeError, RuntimeError):
            pass
    return ""


def qt_file_row_hint(text: str, profile: Profile) -> str | None:
    """Recognize a possible flattened file row for diagnosis, not for activation."""
    if not re.search(r"\d{1,2}[:：]\d{2}", text):
        return None
    if not re.search(r"(?i)(?<!\w)\d+(?:[.,]\d+)?\s*(?:[KMGT]?i?B|bytes?|位元組|字節)(?!\w)", text):
        return None
    candidates = []
    for token in re.split(r",\s+|\r?\n", text):
        match = re.fullmatch(profile.filename_regex, token.strip())
        if match:
            candidates.append(match.groupdict().get("name") or token.strip())
    return candidates[0] if len(candidates) == 1 else None


def parse_file_metadata(texts: list[str], profile: Profile,
                        filename_hint: str = "") -> tuple[str, str, int | None] | None:
    """Only match whole filename labels; never treat a URL in chat text as a file."""
    labels = list(dict.fromkeys(line.strip() for text in texts
                                for line in text.splitlines() if line.strip()))
    filenames = []
    if filename_hint:
        filenames = [filename_hint.strip()]
    else:
        for label in labels:
            for match in re.finditer(profile.filename_regex, label):
                filename = match.groupdict().get("name") or match.group(0).strip()
                if filename not in filenames:
                    filenames.append(filename)
    if len(filenames) != 1:
        return None
    actions = {normalize_action(v) for v in profile.download_names}
    metadata = "\n".join(v for v in labels if normalize_action(v) not in actions)
    if profile.outgoing_regex and re.search(profile.outgoing_regex, metadata):
        return None
    byte_count = re.search(r"(?i)(?<![\d.])([\d,]+)\s*(?:bytes?|位元組|字節)(?![a-z])", metadata)
    size = int(byte_count.group(1).replace(",", "")) if byte_count else None
    return filenames[0], metadata, size


class LineUIA:
    def __init__(self, profile: Profile, cancelled: Callable[[], bool] = lambda: False,
                 allow_chat_switching=False, interaction_idle_seconds=10.0):
        if os.name != "nt":
            raise CompatibilityError("LINE 直接偵測功能需在 Windows 10/11 執行。")
        import psutil
        from pywinauto import Desktop
        self.psutil = psutil
        self.desktop = Desktop(backend="uia")
        self.profile = profile
        self.cancelled = cancelled
        self.main = None
        self.pid = None
        self.warnings: list[str] = []
        self.allow_chat_switching = allow_chat_switching
        self.interaction_idle_seconds = interaction_idle_seconds
        self._windows = []
        self.last_observation = {}
        self._message_signatures = {}
        self._minimized_changes_seen = set()

    def check_stop(self) -> None:
        if self.cancelled():
            raise Cancelled()

    def delay(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.check_stop()
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))

    def connect(self):
        self.check_stop()
        candidates = []
        for process in self.psutil.process_iter(["pid", "name"]):
            if (process.info["name"] or "").casefold() != "line.exe":
                continue
            try:
                for window in self.desktop.windows(process=process.info["pid"], visible_only=False, enabled_only=False):
                    state = window_state(window)
                    cls = class_of(window)
                    if cls == "#32770":
                        continue
                    if state not in ("normal", "minimized") and cls != "AllInOneWindow":
                        continue
                    try:
                        rect = window.rectangle()
                        area = max(0, rect.width()) * max(0, rect.height())
                    except Exception:
                        area = 0
                    # A minimized Qt main window can have a zero/offscreen rectangle.
                    candidates.append((int(cls == "AllInOneWindow"), area, window))
            except Exception:
                continue
        if not candidates:
            raise CompatibilityError("找不到 LINE 電腦版視窗。請先啟動 LINE、登入並開啟聊天列表。")
        ranked = sorted(candidates, key=lambda v: (v[0], v[1]), reverse=True)
        self._windows = [window for _, _, window in ranked]
        for window in self._windows:
            self.main, self.pid = window, window.element_info.process_id
            try:
                if len(window.descendants()) >= 5:
                    return window
            except Exception:
                continue
        self.main = self._windows[0]
        self.pid = self.main.element_info.process_id
        if window_state(self.main) != "normal":
            raise ObservationDeferred("LINE 最小化或隱藏後沒有提供足夠的可讀控制項，這輪暫緩；程式不會自動還原視窗。")
        raise CompatibilityError("此 LINE 版本沒有提供足夠的 UI Automation 控制項；目前無法無滑鼠鍵盤操作。")

    def resolve(self, selector: dict):
        if selector.get("path") is not None:
            control = self.main
            try:
                for index in selector["path"]:
                    control = control.children()[index]
            except (IndexError, AttributeError) as exc:
                raise CompatibilityError("已設定的控制項位置改變，請重新執行介面配對。") from exc
            for key in ("control_type", "class_name", "automation_id"):
                if selector.get(key) and getattr(control.element_info, key) != selector[key]:
                    raise CompatibilityError("介面配對不符，請重新配對；程式已停止操作此控制項。")
            return control
        matches = []
        for control in self.main.descendants():
            if all(not selector.get(key) or getattr(control.element_info, key) == selector[key]
                   for key in ("control_type", "class_name", "automation_id", "name")):
                matches.append(control)
        if len(matches) != 1:
            raise CompatibilityError(f"控制項配對需要唯一結果，目前有 {len(matches)} 個。請重新配對。")
        return matches[0]

    def selector_for(self, control) -> dict:
        selector = {k: getattr(control.element_info, k) for k in
                    ("control_type", "class_name", "automation_id")}
        if selector["automation_id"]:
            matches = [c for c in self.main.descendants()
                       if all(getattr(c.element_info, k) == v for k, v in selector.items())]
            if len(matches) == 1:
                return selector
        path = []
        current = control
        for _ in range(30):
            if runtime_key(current) == runtime_key(self.main):
                selector["path"] = list(reversed(path))
                return selector
            parent = current.parent()
            path.append(next(i for i, c in enumerate(parent.children())
                             if runtime_key(c) == runtime_key(current)))
            current = parent
        raise CompatibilityError("控制項層級過深，無法建立可靠配對。")

    def inspect(self, current_chat_only=False) -> dict:
        self.connect()
        root = self.main
        root_path = []
        roles = {}
        if current_chat_only:
            chats, messages = self.chat_list(), self.message_list()
            root = ancestor_with_class(messages, "ChatMessagePanel") or messages
            root_selector = self.selector_for(root)
            root_path = root_selector.get("path", [])
            roles = {"chat_list": self.selector_for(chats), "messages": self.selector_for(messages)}
            header = self.header_control()
            if header is not None:
                roles["header"] = self.selector_for(header)
        controls = []
        nodes = [(root, root_path)]
        depth_truncated = False
        while nodes and len(controls) < 2500:
            self.check_stop()
            control, path = nodes.pop()
            try:
                # Export only the chosen chat's loaded content, never message drafts.
                if current_chat_only and class_of(control) in ("MessageInputPanel", "AutoSuggestTextArea"):
                    continue
                rect = control.rectangle()
                controls.append({"name": text_of(control)[:500], "control_type": kind(control),
                                 "class_name": control.element_info.class_name,
                                 "automation_id": control.element_info.automation_id,
                                 "path": path, "role_hint": line_role(control),
                                 "rect": [rect.left, rect.top, rect.right, rect.bottom],
                                 "patterns": [p for p in ("invoke", "selection_item", "value", "scroll")
                                              if has_pattern(control, p)]})
                children = control.children()
                if len(path) - len(root_path) < 20:
                    nodes.extend((c, path + [i]) for i, c in reversed(list(enumerate(children))))
                elif children:
                    depth_truncated = True
            except Exception:
                continue
        menu_reports = self._describe_menus(self._visible_context_menus())
        return {"app_version": __version__, "pid": self.pid, "window": text_of(self.main),
                "window_handle":getattr(self.main,"handle",None) or getattr(self.main.element_info,"handle",None),
                "window_state": window_state(self.main), "controls": controls, "context_menus":menu_reports,
                "scope": "current_chat" if current_chat_only else "full_window", "roles": roles,
                "truncated": bool(nodes) or depth_truncated,
                "note": "包含目前聊天室已載入的訊息，不限於畫面上可見部分；不匯出輸入草稿。"
                if current_chat_only else "完整視窗控制項清單，可能包含其他聊天室預覽及已載入訊息。"}

    def chat_list(self):
        if self.profile.chat_list:
            return self.resolve(self.profile.chat_list)
        rect = self.main.rectangle()
        candidates = []
        qt_candidates = []
        for control in self.main.descendants():
            if kind(control) not in ("List", "Tree"):
                continue
            r = control.rectangle()
            items = self._items(control)
            if line_role(control) == "聊天室列表" and items:
                qt_candidates.append(control)
            if items and r.left < rect.left + rect.width() * .48 and r.width() < rect.width() * .65:
                candidates.append(control)
        if len(qt_candidates) == 1:
            return qt_candidates[0]
        if len(candidates) != 1:
            raise CompatibilityError("無法唯一辨識聊天室列表。請在「介面配對」指定聊天室列表。")
        return candidates[0]

    def message_list(self):
        if self.profile.messages:
            return self.resolve(self.profile.messages)
        controls = [c for c in self.main.descendants() if kind(c) in ("List", "Document")]
        qt_candidates = [c for c in controls if line_role(c) == "訊息區域"]
        if len(qt_candidates) == 1:
            return qt_candidates[0]
        chats = self.chat_list().rectangle()
        candidates = []
        for control in controls:
            r = control.rectangle()
            if r.left >= chats.right - 20 and r.height() > 150 and r.width() > 150:
                candidates.append(control)
        if len(candidates) != 1:
            raise CompatibilityError("無法唯一辨識訊息區域。請在「介面配對」指定訊息區域。")
        return candidates[0]

    def _chat_name(self, item) -> str:
        text = text_of(item)
        if not text:
            texts = [text_of(c) for c in item.descendants(control_type="Text") if text_of(c)]
            text = texts[0] if texts else ""
        if (kind(item) == "Button" and
                class_of(item.parent()) == "LcListView" and
                self.profile.chat_name_regex == Profile().chat_name_regex):
            # Qt concatenates name, unread count, preview and date with comma-space.
            # Full names containing that separator remain usable via manual entry.
            return text.splitlines()[0].partition(", ")[0].strip() if text else ""
        match = re.search(self.profile.chat_name_regex, text)
        return (match.groupdict().get("name") or match.group(0)).strip() if match else ""

    def _items(self, container):
        direct = [c for c in container.children() if kind(c) in ("ListItem", "TreeItem")]
        if not direct and kind(container) == "List" and class_of(container) == "LcListView":
            direct = [c for c in container.children() if kind(c) == "Button" and text_of(c)]
        return direct or [c for c in container.descendants() if kind(c) in ("ListItem", "TreeItem")]

    def _chat_item_matches(self, item, chat: Chat) -> bool:
        if kind(item) == "Button" and class_of(item.parent()) == "LcListView":
            raw = text_of(item)
            return raw == chat.name or raw.startswith(chat.name + ", ")
        return self._chat_name(item) == chat.name

    def _walk_chats(self, restore=False):
        container = self.chat_list()
        scroll = (container.iface_scroll if window_state(self.main) == "normal"
                  and has_pattern(container, "scroll") else None)
        original = scroll.CurrentVerticalScrollPercent if scroll else None
        try:
            if not scroll or not scroll.CurrentVerticallyScrollable:
                yield self._items(container)
                return
            # Half a viewport per step avoids skipping virtualized list rows.
            step = max(.25, float(scroll.CurrentVerticalViewSize) * .5)
            if 100 / step > 400:
                raise CompatibilityError("聊天室列表過長，請先在 LINE 內釘選需要的聊天室或縮小列表。")
            percentage = 0.0
            while True:
                self.check_stop()
                scroll.SetScrollPercent(-1, min(100, percentage))
                self.delay(.12)
                yield self._items(container)
                if percentage >= 100:
                    break
                percentage = min(100, percentage + step)
        finally:
            if restore and scroll and original is not None and original >= 0:
                scroll.SetScrollPercent(-1, original)

    def list_chats(self) -> list[Chat]:
        self.connect()
        seen = {}
        for items in self._walk_chats(restore=True):
            for item in items:
                name = self._chat_name(item)
                if name:
                    seen[(runtime_key(item), name)] = Chat(name, "")
        # Runtime IDs are only used during enumeration, never persisted as chat IDs.
        counts = Counter(c.name for c in seen.values())
        duplicates = sorted(name for name, count in counts.items() if count > 1)
        if duplicates:
            self.warnings.append(f"有 {len(duplicates)} 組聊天室名稱重複或摘要無法區分，已略過；可手動輸入完整名稱，再由聊天標題驗證。")
        if not seen:
            raise CompatibilityError("沒有讀到聊天室名稱，請檢查 LINE 是否登入或執行介面配對。")
        result = [c for c in seen.values() if counts[c.name] == 1]
        if not result:
            raise CompatibilityError("讀到的聊天室名稱均無法唯一區分，請手動輸入完整聊天室名稱。")
        return sorted(result, key=lambda c: c.name.casefold())

    def header_control(self):
        if self.profile.header:
            return self.resolve(self.profile.header)
        candidates = [c for c in self.main.descendants() if line_role(c) == "聊天標題"]
        return candidates[0] if len(candidates) == 1 else None

    def _header_matches(self, chat: Chat) -> bool:
        header = self.header_control()
        if header is not None:
            return text_of(header).splitlines()[0:1] == [chat.name]
        chats = self.chat_list().rectangle()
        messages = self.message_list().rectangle()
        for control in self.main.descendants():
            if kind(control) not in ("Text", "Header", "TitleBar"):
                continue
            r = control.rectangle()
            if (text_of(control) == chat.name and r.left >= chats.right - 12
                    and r.top <= messages.top + 45 and r.bottom >= self.main.rectangle().top):
                return True
        return False

    def assert_chat(self, chat: Chat) -> None:
        self.check_stop()
        if not self._header_matches(chat):
            raise CompatibilityError(f"目前聊天標題不是「{chat.name}」，已停止本次下載以免備份到錯誤聊天室。")

    def interaction_allowed(self) -> tuple[bool, str]:
        if window_state(self.main) != "normal":
            return False, "LINE 已最小化、隱藏或狀態不明；只背景讀取，下載與切換等待視窗還原"
        try:
            pids = {w.element_info.process_id for w in getattr(self, "_windows", [])}
            if self.pid is not None:
                pids.add(self.pid)
            return interaction_permission(windows_activity(), pids, self.interaction_idle_seconds)
        except OSError:
            return False, "無法確認目前輸入狀態，已暫緩 LINE 視窗操作"

    def require_interaction_permission(self) -> None:
        if window_state(self.main) != "normal":
            raise ObservationDeferred("LINE 已最小化或隱藏；下載與切換暫緩，程式不會自動還原視窗")
        allowed, reason = self.interaction_allowed()
        if not allowed:
            raise ObservationDeferred(reason)

    def prepare_chat(self, chat: Chat) -> None:
        self.connect()
        original, original_pid = self.main, self.pid
        # Changing the automation target is a read operation; no window is activated.
        for window in [original] + [w for w in getattr(self, "_windows", []) if w is not original]:
            try:
                self.main, self.pid = window, window.element_info.process_id
                if self._header_matches(chat):
                    return
            except (CompatibilityError, AttributeError, RuntimeError):
                continue
        self.main, self.pid = original, original_pid
        if window_state(original) != "normal":
            raise ObservationDeferred(f"LINE 最小化／隱藏時，讀不到「{chat.name}」的已開啟訊息；不還原、不切換，這輪暫緩")
        if not self.allow_chat_switching:
            raise ObservationDeferred(f"安靜模式：等待你開啟「{chat.name}」；目前不會切換聊天室")
        self.require_interaction_permission()
        self.open_chat(chat, require_idle=True)

    def open_chat(self, chat: Chat, require_idle=False) -> None:
        self.connect()
        # Reselecting an already-open Qt chat can reset the input caret/focus.
        if self._header_matches(chat):
            return
        if window_state(self.main) != "normal":
            raise ObservationDeferred("LINE 已最小化或隱藏，不會還原視窗來切換聊天室")
        found = None
        for items in self._walk_chats():
            matches = [item for item in items if self._chat_item_matches(item, chat)]
            if len(matches) > 1:
                raise CompatibilityError("聊天室名稱不唯一，請手動輸入更完整的名稱；同名聊天室需先更名。")
            if matches:
                found = matches[0]
                break
        if found is None:
            raise CompatibilityError(f"找不到指定聊天室「{chat.name}」，請重新偵測列表。")
        if require_idle:
            self.require_interaction_permission()
        # Never call wrapper select/click helpers, some contain input fallbacks.
        if has_pattern(found, "selection_item"):
            found.iface_selection_item.Select()
        elif has_pattern(found, "invoke"):
            found.iface_invoke.Invoke()
        else:
            raise CompatibilityError(f"「{chat.name}」沒有提供 Select/Invoke，無法無滑鼠鍵盤切換聊天室。")
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.delay(.2)
            if self._header_matches(chat):
                self.delay(.7)
                return
        raise CompatibilityError("切換後無法驗證聊天標題；請在「介面配對」指定聊天標題。")

    def scan(self, chat: Chat) -> list[Attachment]:
        self.prepare_chat(chat)
        try:
            container = self.message_list()
            self._record_observation(chat, container)
        except (Cancelled, ObservationDeferred):
            raise
        except Exception as exc:
            if window_state(getattr(self, "main", None)) in ("minimized", "hidden"):
                raise ObservationDeferred("LINE 最小化後無法讀取訊息區域，這輪暫緩；不使用舊畫面代替。") from exc
            raise
        can_scroll = self.allow_chat_switching and window_state(getattr(self, "main", None)) == "normal"
        if can_scroll and has_pattern(container, "scroll"):
            scroll = container.iface_scroll
            if scroll.CurrentVerticallyScrollable and scroll.CurrentVerticalScrollPercent < 99.9:
                self.require_interaction_permission()
                scroll.SetScrollPercent(-1, 100)
                self.delay(.5)
        elif can_scroll:
            warning = "訊息區域沒有 Scroll Pattern，目前只能偵測 LINE 已載入的訊息。"
            if warning not in self.warnings:
                self.warnings.append(warning)
        self.assert_chat(chat)
        actions = {normalize_action(v) for v in self.profile.download_names}
        cards = {}
        # Rich cards are anchored to an explicit download button.
        for button in container.descendants(control_type="Button"):
            if normalize_action(text_of(button)) not in actions or not has_pattern(button, "invoke"):
                continue
            current = button.parent()
            for _ in range(7):
                if runtime_key(current) == runtime_key(container):
                    break
                if kind(current) in self.profile.card_types:
                    nodes = [current] + current.descendants()
                    hint = ""
                    if self.profile.filename_auto_id:
                        hints = [text_of(c) for c in nodes if c.element_info.automation_id == self.profile.filename_auto_id]
                        hint = hints[0] if len(hints) == 1 else ""
                    parsed = parse_file_metadata([text_of(c) for c in nodes if kind(c) != "Button"], self.profile, hint)
                    # Button metadata is excluded so downloaded/undownloaded UI labels don't change identity.
                    if parsed:
                        filename, metadata, size = parsed
                        identity = current.element_info.automation_id or ""
                        if self.profile.message_id_regex and re.fullmatch(self.profile.message_id_regex, identity):
                            key = "id:" + identity
                        else:
                            # A time/date label is required for meaningful repeat detection.
                            if not re.search(r"\d{1,2}[:：]\d{2}", metadata):
                                raise CompatibilityError(f"已看到檔案「{filename}」，但讀不到訊息時間或可用的訊息 ID，無法可靠去重；請配對正確的訊息卡片範圍。")
                            key = "meta:" + hashlib.sha256(metadata.encode()).hexdigest()
                            warning = "LINE 沒有公開訊息 ID；暫以檔名、時間及可讀卡片文字識別。同樣文字的不同訊息可能無法區分。"
                            if warning not in self.warnings:
                                self.warnings.append(warning)
                        cards[runtime_key(current)] = Attachment(key, filename, metadata, size, current, button)
                        break
                current = current.parent()
        if class_of(container) == "LcListView":
            date_context = ""
            for row in container.children():
                if kind(row) != "Text":
                    continue
                raw = text_of(row)
                date_label = message_date_label(raw)
                if date_label:
                    date_context = date_label
                    continue
                parsed = parse_qt_file_message(raw, self.profile, chat.name)
                if parsed and runtime_key(row) not in cards:
                    filename, metadata, size = parsed
                    identity = row.element_info.automation_id or ""
                    key = ("id:"+identity if self.profile.message_id_regex and
                           re.fullmatch(self.profile.message_id_regex,identity) else
                           "qt:"+hashlib.sha256((date_context+"\n"+metadata).encode()).hexdigest())
                    cards[runtime_key(row)] = Attachment(key,filename,metadata,size,row,None,"context_menu")
                    continue
                filename = qt_file_row_hint(text_of(row), self.profile)
                if filename and runtime_key(row) not in cards:
                    raise CompatibilityError(
                        f"讀到疑似檔案卡片「{filename}」，但尚未找到明確的下載／另存操作。"
                        "目前沒有備份此檔案；請在含測試檔案的聊天室匯出診斷，以確認下載控制項。")
        values = list(cards.values())
        counts = Counter(a.key for a in values)
        if any(n > 1 for n in counts.values()):
            raise CompatibilityError("多個檔案訊息的識別文字完全相同，已暫停本聊天室下載；需要配對可區分訊息的時間或 ID。")
        return values

    def _record_observation(self, chat: Chat, container) -> None:
        state = window_state(getattr(self, "main", None))
        if getattr(self, "main", None) is not None and state in ("unknown", "unavailable"):
            raise ObservationDeferred("無法確認 LINE 視窗狀態，這輪暫緩；不以快取訊息代替。")
        rows = container.children()
        if state in ("minimized", "hidden") and not rows:
            raise ObservationDeferred("LINE 最小化／隱藏後目前沒有可讀訊息，這輪未完成；不會重用先前訊息或還原視窗。")
        signature = hashlib.sha256("\x1e".join(kind(row)+":"+text_of(row) for row in rows).encode()).hexdigest()
        signatures = getattr(self, "_message_signatures", {})
        changes = getattr(self, "_minimized_changes_seen", set())
        previous = signatures.get(chat.key)
        if state in ("minimized", "hidden") and previous is not None and previous != signature:
            changes.add(chat.key)
        signatures[chat.key] = signature
        self._message_signatures, self._minimized_changes_seen = signatures, changes
        self.last_observation = {"window_state": state, "loaded_rows": len(rows),
                                 "background_change_observed": chat.key in changes}

    def _save_dialogs(self):
        result = []
        for window in self.desktop.windows(process=self.pid):
            if (window.element_info.class_name == "#32770" and
                    re.search(r"(?i)save|儲存|另存|保存", text_of(window))):
                result.append(window)
        return result

    def _native_popup_roots(self):
        if os.name != "nt":
            return []
        from pywinauto import Desktop
        roots = []
        for window in Desktop(backend="win32").windows(process=self.pid, enabled_only=False):
            if any(token in window.class_name().casefold() for token in ("menu", "popup", "#32768")):
                roots.append(self.desktop.window(handle=window.handle).wrapper_object())
        return roots

    def _visible_context_menus(self):
        if getattr(self, "desktop", None) is None:
            return []
        found = {}
        roots = list(self.desktop.windows(process=self.pid, enabled_only=False))
        self._popup_enumeration_error = None
        try:
            roots.extend(self._native_popup_roots())
        except Exception as exc:
            self._popup_enumeration_error = f"{type(exc).__name__}: {exc}"
        for root in roots:
            if getattr(root.element_info,"process_id",self.pid) != self.pid:
                continue
            candidates = root.descendants(control_type="Menu")
            is_other_popup = (runtime_key(root)!=runtime_key(self.main) and
                              bool(root.descendants(control_type="MenuItem")))
            popup_class = any(token in class_of(root).casefold() for token in ("menu", "popup", "#32768"))
            if kind(root) == "Menu" or (popup_class and kind(root) != "MenuBar") or is_other_popup:
                candidates = [root]+candidates
            for menu in candidates:
                try:
                    if menu.is_visible():
                        found[runtime_key(menu)] = menu
                except Exception:
                    continue
        return list(found.values())

    def _describe_menus(self, menus):
        reports = []
        for menu in menus:
            items = []
            for item in menu.descendants()[:100]:
                try:
                    action = menu_action(item)
                    items.append({"name":text_of(item)[:200], "control_type":kind(item),
                                  "class_name":class_of(item), "can_invoke":has_pattern(item,"invoke"),
                                  "action":action[0] if action else None,
                                  "visible":item.is_visible(),
                                  "enabled":getattr(item,"is_enabled",lambda:True)()})
                except Exception as exc:
                    items.append({"error":f"{type(exc).__name__}: {exc}"})
            reports.append({"class_name":class_of(menu),"control_type":kind(menu),"items":items})
        return reports

    def _trace_menu(self, method, result):
        report = getattr(self, "last_download_diagnostic", None)
        if report is None:
            report = self.last_download_diagnostic = {"attempts":[], "menus":[]}
        report["attempts"].append({"method":method,"result":result})

    def _show_file_context_menu(self, control):
        # Never Invoke the attachment row: its default action may open the document.
        self.require_interaction_permission()
        try:
            from comtypes.client import GetModule
            client = GetModule("UIAutomationCore.dll")
            element = control.element_info.element.QueryInterface(client.IUIAutomationElement3)
            element.ShowContextMenu()
            self._trace_menu("ShowContextMenu","returned; waiting for visible menu")
            return "uia"
        except Exception as exc:
            self._trace_menu("ShowContextMenu",f"{type(exc).__name__}: {exc}")
            if self._visible_context_menus():
                return "uia"
            try:
                self._post_file_context_menu(control)
                self._trace_menu("WM_CONTEXTMENU","posted; waiting for visible menu")
                return "native"
            except ObservationDeferred:
                raise
            except Exception as native_error:
                self._trace_menu("WM_CONTEXTMENU",f"{type(native_error).__name__}: {native_error}")
                raise CompatibilityError(
                    "已辨識檔案，但無法開啟另存選單；未開啟文件、尚未備份。"
                    f" UIA：{type(exc).__name__}: {exc}；Windows 選單：{type(native_error).__name__}: {native_error}") from native_error

    def _post_file_context_menu(self, control):
        self.require_interaction_permission()
        raw = text_of(control)
        if parse_qt_file_message(raw,self.profile) is None:
            raise CompatibilityError("目前控制項不是可確認的檔案訊息，已停止選單操作")
        outgoing = bool(re.match(r"^(?:檔案|文件|File),",raw,re.IGNORECASE))
        point = menu_point(control.rectangle(),self.message_list().rectangle(),outgoing)
        handle = getattr(self.main,"handle",None) or getattr(self.main.element_info,"handle",None)
        if not handle:
            from pywinauto import Desktop
            windows = Desktop(backend="win32").windows(process=self.pid,title=text_of(self.main),visible_only=False)
            if len(windows)!=1:
                raise CompatibilityError("無法唯一確認 LINE 的 Windows 視窗，沒有發送選單訊息")
            handle = windows[0].handle
        self.require_interaction_permission()
        report = getattr(self,"last_download_diagnostic",None)
        if report is not None:
            report["native_target"] = {"handle":int(handle),"pid":int(self.pid),"point":list(point)}
        post_context_menu(int(handle),int(self.pid),point)

    def _invoke_context_save(self, attachment: Attachment):
        self.last_download_diagnostic = {"attempts":[],"menus":[],"filename":attachment.filename,
                                         "window_state":window_state(self.main)}
        if self._visible_context_menus():
            raise ObservationDeferred("LINE 已有選單開啟，先暫緩下載，避免操作到其他選單")
        if not attachment.control.is_visible():
            raise ObservationDeferred("檔案卡片目前不在可見範圍；請顯示該訊息，程式不會自動捲動")
        current = parse_qt_file_message(text_of(attachment.control),self.profile)
        if current is None or current[0]!=attachment.filename or current[1]!=attachment.metadata:
            raise ObservationDeferred("檔案卡片已變動，等待重新掃描；沒有開啟文件或選單")
        method = self._show_file_context_menu(attachment.control)
        preferred = list(dict.fromkeys(normalize_action(name) for name in self.profile.download_names))
        started = time.monotonic()
        deadline = started+5
        native_tried = method=="native"
        saw_menu = False
        while (now := time.monotonic())<deadline:
            self.check_stop()
            actions = {}
            menus = self._visible_context_menus()
            if menus:
                saw_menu = True
                self.last_download_diagnostic["menus"] = self._describe_menus(menus)
            for menu in menus:
                for item in menu.descendants():
                    label = normalize_action(text_of(item))
                    if label not in preferred:
                        continue
                    action = menu_action(item)
                    if action and item.is_visible() and getattr(item,"is_enabled",lambda:True)():
                        actions[runtime_key(item)] = (preferred.index(label),item,action)
            if actions:
                ordered = sorted(actions.values(),key=lambda entry:entry[0])
                best = [(item,action) for priority,item,action in ordered if priority==ordered[0][0]]
                if len(best)!=1:
                    raise CompatibilityError("檔案選單中有多個同名另存操作，已暫停，沒有開啟文件或儲存檔案。")
                self.require_interaction_permission()
                item,action = best[0]
                # Recheck the exact label immediately before the only permitted action.
                if normalize_action(text_of(item)) not in preferred:
                    raise ObservationDeferred("另存選項已變動，等待重新偵測")
                action[1]()
                self._trace_menu(action[0],f"invoked: {text_of(item)}")
                return
            if not saw_menu and not native_tried and now-started>=1.5:
                native_tried = True
                try:
                    self._post_file_context_menu(attachment.control)
                    self._trace_menu("WM_CONTEXTMENU","posted after UIA returned without a readable menu")
                except ObservationDeferred:
                    raise
                except Exception as exc:
                    self._trace_menu("WM_CONTEXTMENU",f"{type(exc).__name__}: {exc}")
            self.delay(.15)
        self.last_download_diagnostic["popup_enumeration_error"] = getattr(self,"_popup_enumeration_error",None)
        if not saw_menu:
            raise CompatibilityError("已辨識檔案，但尚未讀到檔案選單，未執行另存；已保留開啟選單的嘗試資訊。")
        labels = list(dict.fromkeys(item.get("name","") for menu in self.last_download_diagnostic["menus"]
                                    for item in menu["items"] if item.get("name")))
        raise CompatibilityError("已讀到選單，但沒有可操作的另存／下載項目，尚未備份。可讀選項："+"、".join(labels)[:300])

    def _cancel_owned_save_dialog(self, dialog):
        allowed, _ = self.interaction_allowed()
        if not allowed or window_state(self.main)!="normal":
            return
        for button in dialog.descendants(control_type="Button"):
            if (button.element_info.automation_id=="2" and
                    normalize_action(text_of(button)) in ("取消","cancel") and has_pattern(button,"invoke")):
                button.iface_invoke.Invoke()
                return

    def download(self, chat: Chat, attachment: Attachment, target_dir: Path, timeout: float) -> Path:
        self.last_download_diagnostic = None
        self.assert_chat(chat)
        # A save dialog may activate LINE. Defer it while the user is working.
        self.require_interaction_permission()
        if self._save_dialogs():
            raise CompatibilityError("LINE 已有儲存對話框；請先關閉既有視窗，再重試。")
        target_dir.mkdir(parents=True, exist_ok=True)
        destination = target_dir / safe_name(attachment.filename)
        if destination.exists():
            raise FileExistsError("下載暫存目錄不應有同名舊檔。")
        if attachment.action_mode=="context_menu":
            self._invoke_context_save(attachment)
        elif attachment.action_mode=="button" and attachment.button is not None:
            if not attachment.button.is_enabled():
                raise CompatibilityError("檔案下載按鈕目前無法使用，檔案可能已過期或仍在處理。")
            attachment.button.iface_invoke.Invoke()
        else:
            raise CompatibilityError("已辨識檔案，但尚未取得可用的下載操作；沒有開啟附件。")
        dialog = None
        deadline = time.monotonic() + min(15, timeout)
        while time.monotonic() < deadline:
            self.check_stop()
            windows = self._save_dialogs()
            if len(windows) == 1:
                dialog = windows[0]
                break
            if len(windows) > 1:
                raise CompatibilityError("出現多個 LINE 儲存視窗，無法安全判定目標。")
            self.delay(.15)
        if dialog is None:
            raise CompatibilityError("LINE 沒有提供可操作的「另存新檔」視窗。若它直接下載到固定位置，此模式不會猜測檔案來源；請配對「另存新檔」按鈕或調整 LINE 的儲存設定。")
        edits = [c for c in dialog.descendants(control_type="Edit")
                 if c.element_info.automation_id == "1001" and has_pattern(c, "value")]
        saves = [c for c in dialog.descendants(control_type="Button")
                 if c.element_info.automation_id == "1" and has_pattern(c, "invoke")
                 and re.search(r"(?i)save|儲存|保存", text_of(c))]
        if len(edits) != 1 or len(saves) != 1:
            raise CompatibilityError("LINE 的儲存視窗不支援標準 Value/Invoke Pattern；請保留視窗並執行相容性診斷。")
        if attachment.action_mode=="context_menu":
            original = ntpath.basename(edits[0].iface_value.CurrentValue.strip().strip('"'))
            if original.casefold()!=attachment.filename.casefold():
                self._cancel_owned_save_dialog(dialog)
                raise CompatibilityError("另存視窗的原始檔名與指定附件不一致，這次沒有儲存；避免將其他內容當成該檔案備份。")
        self.require_interaction_permission()
        edits[0].iface_value.SetValue(str(destination))
        if edits[0].iface_value.CurrentValue != str(destination):
            raise CompatibilityError("儲存路徑設定未成功，已停止下載。")
        self.require_interaction_permission()
        saves[0].iface_invoke.Invoke()
        # No overwrite/permission prompts are accepted automatically.
        self.delay(.3)
        return wait_until_complete(destination, timeout, self.cancelled, attachment.expected_size)

    def probe(self) -> dict:
        self.connect()
        chats = self.chat_list()
        messages = self.message_list()
        header = self.header_control()
        return {"app_version": __version__, "window": text_of(self.main), "pid": self.pid,
                "window_state": window_state(self.main),
                "chat_list": self.selector_for(chats), "messages": self.selector_for(messages),
                "readable_chat_rows": len(self._items(chats)),
                "chat_row_types": sorted({kind(c) for c in self._items(chats)}),
                "header_found": header is not None,
                "header_type": kind(header) if header is not None else "需手動配對或驗證",
                "message_scroll": has_pattern(messages, "scroll"),
                "status": "已讀到聊天室與訊息區域；最小化時僅讀取快照，是否持續更新及下載能力仍需實機驗證。"}
