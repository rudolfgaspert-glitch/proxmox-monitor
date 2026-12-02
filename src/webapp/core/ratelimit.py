"""
Лимит запросов по скользящему окну, в памяти процесса.

Счётчики живут только в оперативной памяти одного процесса: при перезапуске
сбрасываются, а при нескольких gunicorn-воркерах каждый воркер считает сам,
поэтому эффективный лимит ×число воркеров. Этого достаточно для защиты от
перебора токенов и флуда; постоянного хранилища не нужно.

  hit(bucket, key, limit, window)     — записать попытку; True, если попыток > limit
  blocked(bucket, key, limit, window) — проверить без записи; True, если попыток >= limit
  reset()                             — очистить всё (для тестов)
"""
from __future__ import annotations

import threading
import time
from collections import deque

MAX_KEYS = 10_000

_lock = threading.Lock()
_hits: dict[tuple[str, str], deque[float]] = {}


def _prune(stamps: deque[float], now: float, window: float) -> None:
    while stamps and now - stamps[0] > window:
        stamps.popleft()


def hit(bucket: str, key: str, limit: int, window: float) -> bool:
    """Записывает попытку и возвращает True, если за окно их стало больше limit."""
    now = time.monotonic()
    ident = (bucket, key)
    with _lock:
        stamps = _hits.get(ident)
        if stamps is None:
            if len(_hits) >= MAX_KEYS:
                del _hits[next(iter(_hits))]  # самый старый ключ
            stamps = _hits[ident] = deque()
        _prune(stamps, now, window)
        stamps.append(now)
        return len(stamps) > limit


def blocked(bucket: str, key: str, limit: int, window: float) -> bool:
    """True, если за окно попыток уже limit или больше. Ничего не записывает."""
    now = time.monotonic()
    with _lock:
        stamps = _hits.get((bucket, key))
        if stamps is None:
            return False
        _prune(stamps, now, window)
        if not stamps:
            del _hits[(bucket, key)]
            return False
        return len(stamps) >= limit


def reset() -> None:
    with _lock:
        _hits.clear()
