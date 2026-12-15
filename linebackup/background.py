"""Network-only receiver. Does not import UIA, inspect input, or operate LINE windows."""
from __future__ import annotations

import copy
import json
import logging
import re
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .config import Chat
from . import __version__
from .core import Attachment, Cancelled, CompatibilityError, safe_name
from .identity import MID, IDENTITY_DIAGNOSTIC, canonical_mid, is_user_mid, mid_shape, profile_shape
from .vault import SESSION_FILE, Vault


class ServiceError(RuntimeError):
    pass


class LoginRequired(ServiceError):
    pass


def public_error(exc: Exception) -> str:
    """Never print third-party response bodies, tokens, QR URLs or exception reasons."""
    if isinstance(exc, (ServiceError, CompatibilityError, Cancelled)):
        return str(exc)
    if type(exc).__module__=='builtins' and isinstance(exc,OSError):
        return '本機檔案讀寫未完成，請檢查備份位置、磁碟空間與存取權限。'
    code = getattr(exc, 'code', None)
    status = getattr(exc, 'status', None)
    response = getattr(exc, 'response', None)
    if status is None and response is not None:
        status = response.status_code
    if type(exc).__name__ in ('LineAuthError', 'LineLoginRequired') or code in (1, 7, 8, 119, 10201):
        return '備份服務的登入已失效，請停止後重新掃碼登入。'
    detail = f'；代碼 {code}' if isinstance(code, int) else ''
    if isinstance(status, int):
        detail += f'；HTTP {status}'
    return f'背景連線未完成（{type(exc).__name__}{detail}），請檢查網路或登入狀態。'


def _records(value, field: str) -> list[dict]:
    if isinstance(value, dict):
        value = value.get(field)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ServiceError(f'LINE 傳回的 {field} 格式不符，目前無法安全處理；未把空結果當作同步成功。')
    return value


def _display_name(record: dict, *fields: str, fallback: str) -> str:
    for field in fields:
        value = record.get(field)
        if isinstance(value,str) and value.strip():
            return value.strip()
    return fallback


def created_ms(message: dict) -> int:
    try:
        return int(message.get('createdTime') or message.get('deliveredTime') or 0)
    except (TypeError, ValueError):
        return 0


def _message_id(message: dict) -> str:
    value = str(message.get('id') or '')
    if not value or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise ServiceError('訊息缺少有效的穩定 ID，這輪未前移檢查點。')
    return value


def is_incoming(message: dict, chat_id: str, own_mid: str) -> bool:
    sender, recipient = canonical_mid(message.get('from')), canonical_mid(message.get('to'))
    chat_id, own_mid = canonical_mid(chat_id),canonical_mid(own_mid)
    if not sender or not recipient or not chat_id or not own_mid or sender == own_mid:
        return False
    if is_user_mid(chat_id):
        return sender == chat_id and recipient == own_mid
    return recipient == chat_id


@dataclass
class Snapshot:
    messages: list[dict]
    newest_id: str | None
    complete: bool
    warning: str = ''


@dataclass
class DownloadRef:
    raw: dict
    plain: dict


class BackgroundClient:
    def __init__(self, data: Path, cancelled=lambda: False, api=None, vault=None):
        self.data, self.cancelled = data, cancelled
        self.vault = vault or Vault(data / 'private')
        self.api = api
        self.own_mid = ''

    def check_stop(self):
        if self.cancelled():
            raise Cancelled()

    def _new_api(self, state=None):
        self.check_stop()
        if not shutil.which('node'):
            raise CompatibilityError('背景連線需要 Node.js 18 以上版本；請安裝 Node.js LTS 後重新開啟程式。')
        try:
            from importlib.metadata import version
            from okline import OkLine, LineConfig
            from okline.session import Session
        except ImportError:
            raise CompatibilityError('背景套件尚未安裝。請先執行新版 INSTALL_WINDOWS.cmd。') from None
        if version('okline')!='2.9.2':
            raise CompatibilityError('背景版需要隨附的 OkLine 2.9.2，請重新執行新版 INSTALL_WINDOWS.cmd。')
        logging.getLogger('okline').setLevel(logging.CRITICAL)
        logging.getLogger('okline').propagate = False
        state = state or {}
        api = OkLine(access_token=state.get('accessToken'), refresh_token=state.get('refreshToken'),
                     certificate=state.get('certificate'), mid=state.get('mid'),
                     config=LineConfig(timeout=20, max_retries=0), record=False)
        original_send = api.transport._send

        def send(method, url, **kwargs):
            self.check_stop()
            parsed = urlsplit(url)
            hostname = parsed.hostname or ''
            if parsed.scheme != 'https' or not any(hostname == domain or hostname.endswith('.'+domain)
                    for domain in ('line-apps.com', 'line-scdn.net')):
                raise ServiceError('背景連線目標不是支援的 LINE HTTPS 服務，已停止該請求。')
            kwargs['allow_redirects'] = False
            response = original_send(method, url, **kwargs)
            if 300 <= response.status_code < 400:
                response.close()
                raise ServiceError('LINE 傳回未支援的重新導向，這次沒有下載或回報成功。')
            self.check_stop()
            return response

        api.transport._send = send

        def save_session(path=None):
            payload = Session.from_tokens(api.tokens).to_dict()
            if api.e2ee.is_ready():
                payload['e2ee'] = api.e2ee.export_keys()
            elif state.get('e2ee'):
                payload['e2ee'] = state['e2ee']
            self.vault.save(SESSION_FILE, payload)

        api.save_tokens = save_session
        # Pinned SDK calls save_tokens after token refresh when this marker is set.
        api._session_path = 'windows-dpapi'
        self.api = api
        if state.get('e2ee') and not api.e2ee.load_from_export(state['e2ee']):
            self.close()
            raise LoginRequired('加密金鑰無法還原，請重新掃碼登入；沒有把加密內容當檔案保存。')
        return api

    def connect(self):
        self.check_stop()
        try:
            if self.api is None:
                path = self.vault.directory / SESSION_FILE
                if not path.exists():
                    raise LoginRequired('請先按「登入備份服務」，用手機掃碼完成首次登入。')
                try:
                    state = self.vault.load(SESSION_FILE)
                except Exception:
                    raise LoginRequired('原登入資料無法解開，請用目前的 Windows 使用者重新掃碼登入。') from None
                self._new_api(state)
            before_mid = self.api.tokens.mid
            profile = self.api.get_profile()
            after_mid = self.api.tokens.mid
            profile_mid = profile.get('mid') if isinstance(profile,dict) else None
            candidates = [('profile',profile_mid),('session',before_mid),('session_after_profile',after_mid)]
            users = [(source,raw,canonical_mid(raw)) for source,raw in candidates
                     if is_user_mid(raw)]
            # Compare canonical IDs, but preserve SDK token and wire-message spelling for E2EE.
            identities = {mid for _,_,mid in users}
            reason = ('conflicting_identity' if len(identities)>1 else
                      'unsupported_profile_type' if not isinstance(profile,dict) else
                      'no_valid_user_mid' if not users else 'ready')
            report = {'app_version':__version__,'captured_at':datetime.now().astimezone().isoformat(),
                      'result':reason,'profile_shape':profile_shape(profile),
                      'session_mid_before':mid_shape(before_mid),'session_mid_after':mid_shape(after_mid),
                      'selected_source':users[0][0] if reason=='ready' else None}
            target = self.data / IDENTITY_DIAGNOSTIC
            diagnostic_saved = False
            try:
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
                diagnostic_saved = True
            except OSError:
                pass
            if reason!='ready':
                self.own_mid = ''
                message = ('登入資料與個人資料的帳號 ID 不一致，已暫停處理。' if reason=='conflicting_identity'
                           else '尚未讀到可確認的個人帳號 ID，無法確認檔案發送方向。')
                if diagnostic_saved:
                    message += f' 不含完整 ID 或憑證的格式診斷：{target}'
                raise ServiceError(message)
            _,raw_mid,self.own_mid = users[0]
            self.api.tokens.mid = raw_mid.strip()
            self.api.save_tokens()
            display = profile.get('displayName')
            return {'mid':self.own_mid, 'display_name':display if isinstance(display,str) else 'LINE 使用者'}
        except Cancelled:
            raise
        except Exception as exc:
            raise ServiceError(public_error(exc)) from None

    def login(self, on_qr, on_pin):
        try:
            api = self._new_api()
            def qr(url):
                self.check_stop()
                on_qr(url)
            def pin(value):
                self.check_stop()
                on_pin(value)
            result = api.qr_login(on_qr=qr, on_pin=pin, wait_seconds=180)
            self.check_stop()
            if not result.success:
                raise LoginRequired('掃碼登入沒有完成，請確認手機上的登入通知後重試。')
            api.save_tokens()
            return self.connect()
        except Cancelled:
            raise
        except Exception as exc:
            raise ServiceError(public_error(exc)) from None

    def list_chats(self):
        self.connect()
        try:
            contacts = self.api.get_all_contact_ids()
            if not isinstance(contacts, list):
                raise ServiceError('聯絡人 ID 清單格式不符。')
            detail = self.api.get_contacts(contacts) if contacts else {'contacts':{}}
            values = detail.get('contacts') if isinstance(detail, dict) else None
            if not isinstance(values, (dict, list)):
                raise ServiceError('聯絡人清單格式不符。')
            chats = {}
            items = values.items() if isinstance(values, dict) else ((None,c) for c in values)
            for map_mid, wrapper in items:
                if not isinstance(wrapper,dict):
                    raise ServiceError('聯絡人資料格式不符，無法確認聊天室名稱。')
                # getContactsV2 returns {contacts: {mid: {contact: Contact}}}.
                # Keep support for bare Contact records used by older responses.
                contact = wrapper.get('contact',wrapper)
                if not isinstance(contact,dict):
                    raise ServiceError('聯絡人資料格式不符，無法確認聊天室名稱。')
                mid = (canonical_mid(contact.get('mid')) or canonical_mid(map_mid)
                       or canonical_mid(wrapper.get('mid')))
                if mid and mid != self.own_mid:
                    name = _display_name(contact,'displayNameOverridden','displayName',
                                         fallback='未提供名稱的好友')
                    chats[mid] = Chat(name,mid)
            result = self.api.get_all_chat_mids(with_invited_chats=False)
            if not isinstance(result, dict) or not isinstance(result.get('memberChatMids'), list):
                raise ServiceError('群組清單格式不符。')
            mids = result['memberChatMids']
            if mids:
                for group in _records(self.api.get_chats(mids,with_members=False,with_invitees=False),'chats'):
                    mid = canonical_mid(group.get('chatMid')) or canonical_mid(group.get('mid'))
                    if mid:
                        name = _display_name(group,'chatName','name',fallback='未提供名稱的群組')
                        chats[mid] = Chat(name,mid)
            return sorted(chats.values(),key=lambda chat:(chat.name,chat.key))
        except Cancelled:
            raise
        except Exception as exc:
            raise ServiceError(public_error(exc)) from None

    def snapshot(self, chat_id, anchor=None, count=100, max_pages=20):
        """Read recent server messages and page backward to the durable checkpoint."""
        try:
            self.check_stop()
            rows = _records(self.api.get_recent_messages(chat_id,count),'messages')
            if not rows:
                return Snapshot([],anchor,True)
            newest = _message_id(max(rows,key=lambda m:(created_ms(m),_message_id(m))))
            collected, seen = [],set()
            for page in range(max_pages):
                self.check_stop()
                reached = False
                for message in rows:
                    key = _message_id(message)
                    if key == anchor:
                        reached = True
                    if key not in seen:
                        seen.add(key)
                        collected.append(message)
                if not anchor or reached or len(rows)<count:
                    return Snapshot(collected,newest,True)
                oldest = min(rows,key=lambda m:(created_ms(m),_message_id(m)))
                timestamp = created_ms(oldest)
                if timestamp<=0:
                    raise ServiceError('歷史訊息沒有可用時間，無法安全回補；保留原檢查點。')
                rows = _records(self.api.get_previous_messages(chat_id,_message_id(oldest),timestamp,count),'messages')
                if not rows:
                    return Snapshot(collected,newest,True,'無法找到先前檢查點，已走到目前可取得的歷史末端；可能有無法回補的訊息。')
                if all(_message_id(row) in seen for row in rows):
                    break
            return Snapshot(collected,newest,False,'歷史回補尚未到達檢查點，本輪不前移檢查點；已找到的檔案仍會處理。')
        except Cancelled:
            raise
        except Exception as exc:
            raise ServiceError(public_error(exc)) from None

    def attachment(self, message, chat_id):
        if not is_incoming(message,chat_id,self.own_mid):
            return None
        if int(message.get('contentType') or 0) != 14:
            return None
        try:
            # Raw history is not automatically decrypted by the SDK.
            plain = self.api.decrypt_message(copy.deepcopy(message))
            if plain.get('chunks'):
                raise ServiceError('附件訊息仍是加密內容，尚未備份；請重新登入以取得金鑰。')
            meta = plain.get('contentMetadata') or {}
            filename = meta.get('FILE_NAME')
            if not isinstance(filename,str) or not filename.strip():
                raise ServiceError('讀到檔案訊息，但沒有可確認的原始檔名，尚未備份。')
            size = meta.get('FILE_SIZE')
            size = int(size) if size is not None else None
            if size is not None and size<0:
                raise ServiceError('附件大小無效。')
            return Attachment('id:'+_message_id(plain),filename,'',size,DownloadRef(message,plain),action_mode='network')
        except Cancelled:
            raise
        except Exception as exc:
            raise ServiceError(public_error(exc)) from None

    def download(self, attachment: Attachment, directory: Path):
        self.check_stop()
        try:
            message = attachment.control.plain
            metadata = message.get('contentMetadata') or {}
            if metadata.get('ENC_KM'):
                data = self.api.e2ee.download_sealed_media(attachment.control.raw)
            else:
                sid, oid = str(metadata.get('SID') or 'm'),str(metadata.get('OID') or message['id'])
                if not all(re.fullmatch(r'[A-Za-z0-9_-]{1,256}',v) for v in (sid,oid)):
                    raise ServiceError('附件的物件識別無效，沒有下載。')
                data = self.api.obs.download_object('talk',sid,oid,message_id=str(message['id']))
            self.check_stop()
            if not isinstance(data,bytes):
                raise ServiceError('附件下載沒有傳回完整位元組，尚未備份。')
            if attachment.expected_size is not None and len(data)!=attachment.expected_size:
                raise ServiceError('附件大小與原始訊息不符，沒有回報備份成功。')
            directory.mkdir(parents=True,exist_ok=True)
            destination = directory / safe_name(attachment.filename)
            with destination.open('xb') as stream:
                stream.write(data)
            return destination
        except Cancelled:
            raise
        except Exception as exc:
            raise ServiceError(public_error(exc)) from None

    def close(self):
        if self.api is not None:
            self.api.close()
            self.api = None
