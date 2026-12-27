"""Cache of validated model answers.

An entry holds the model's validated answer, never the final verdict: the
rules in :mod:`refchecker.claims.judge` run again on every hit. A contradiction
is stored with its second reading. Errors, empty answers and invalid output are
never stored.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from collections import OrderedDict
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

SHARED = 'shared'
_MEMORY_LIMIT = 2000


def make_key(kind: str, fields: Dict[str, Any]) -> str:
    """Key over named fields, so no two different inputs can run together."""
    payload = json.dumps([kind, fields], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode('utf-8', 'replace')).hexdigest()


class AnswerCache:
    """Files under ``<cache_dir>/claim_support``; in memory without a directory."""

    def __init__(self, cache_dir: Optional[str] = None):
        self._directory = os.path.join(cache_dir, 'claim_support') if cache_dir else None
        self._memory: 'OrderedDict[str, Dict[str, Any]]' = OrderedDict()
        self._lock = threading.Lock()

    def _path(self, key: str) -> str:
        return os.path.join(self._directory or '', key[:2], f'{key}.json')

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        if not self._directory:
            with self._lock:
                value = self._memory.get(key)
                if value is not None:
                    self._memory.move_to_end(key)
                return value
        try:
            with open(self._path(key), 'r', encoding='utf-8') as handle:
                value = json.load(handle)
            return value if isinstance(value, dict) and 'answer' in value else None
        except (OSError, ValueError):
            return None

    def put(self, key: str, value: Dict[str, Any]) -> None:
        if not self._directory:
            with self._lock:
                self._memory[key] = value
                while len(self._memory) > _MEMORY_LIMIT:
                    self._memory.popitem(last=False)
            return
        path = self._path(key)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            temporary = f'{path}.{uuid.uuid4().hex[:8]}.tmp'
            with open(temporary, 'w', encoding='utf-8') as handle:
                json.dump(value, handle, ensure_ascii=False)
            os.replace(temporary, path)
        except (OSError, ValueError) as exc:
            logger.warning('citation check: could not write the cache (%s)', type(exc).__name__)
