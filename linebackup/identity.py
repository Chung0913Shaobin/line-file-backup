"""Opaque service identifiers; never rewrite encrypted wire messages."""
from __future__ import annotations

import json
import re
from pathlib import Path


# The service also returns 44-character IDs. Do not infer their encoding or
# case rules from the older 33-character hex format. Accept bounded printable
# ASCII tokens, not whitespace/control characters; IDs are always RPC data.
MID = re.compile(r'[ucr][!-~]{1,255}', re.IGNORECASE | re.ASCII)
LEGACY_HEX_MID = re.compile(r'[ucr][0-9a-f]{32}', re.IGNORECASE | re.ASCII)
IDENTITY_DIAGNOSTIC = 'LINE帳號辨識診斷.json'


def canonical_mid(value) -> str:
    if not isinstance(value,str):
        return ''
    candidate = value.strip()
    if not MID.fullmatch(candidate):
        return ''
    # Retain comparison compatibility for the documented legacy hex IDs only.
    # Unknown opaque IDs may contain case-sensitive characters, including base64.
    return candidate.lower() if LEGACY_HEX_MID.fullmatch(candidate) else candidate


def is_user_mid(value) -> bool:
    mid = canonical_mid(value)
    return bool(mid) and mid[:1].lower() == 'u'


def mid_shape(value) -> dict:
    result = {'type':type(value).__name__}
    if isinstance(value,str):
        trimmed = value.strip()
        prefix = trimmed[:1]
        valid = bool(canonical_mid(value))
        result.update(length=len(value),trimmed_length=len(trimmed),
                      prefix=prefix if prefix.lower() in ('u','c','r','s') else 'other',
                      surrounding_whitespace=(value!=trimmed),
                      valid_mid=valid,user_mid=is_user_mid(value),
                      format=('legacy_hex' if LEGACY_HEX_MID.fullmatch(trimmed)
                              else 'opaque_ascii' if valid else 'unsupported'))
    return result


def profile_shape(value,depth=0) -> dict:
    """Only known field names, types and lengths; never serialize field values."""
    result = {'type':type(value).__name__}
    if isinstance(value,dict) and depth<3:
        known = ('mid','displayName','data','profile','result','userId','uid','id')
        fields = {}
        for key in known:
            if key in value:
                if key in ('mid','userId','uid','id'):
                    fields[key] = mid_shape(value[key])
                elif key in ('data','profile','result'):
                    fields[key] = profile_shape(value[key],depth+1)
                else:
                    fields[key] = {'type':type(value[key]).__name__}
        result.update(fields=fields,other_field_count=len(value)-len(fields))
    elif isinstance(value,(str,list,tuple)):
        result['length'] = len(value)
    return result


def read_identity_diagnostic(directory: Path):
    path = directory / IDENTITY_DIAGNOSTIC
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value,dict) else None
    except (OSError,ValueError):
        return None
