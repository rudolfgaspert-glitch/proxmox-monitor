"""
Служебный HTTP-API для агентов на хостах. Сессия и CSRF здесь не используются:
доступ только из частных сетей, а операции подтверждаются одноразовым кодом
привязки или токеном хоста.

    POST /api/bind    {"code": "..."}  → {"ok": true, "host_key", "token"}
    POST /api/ingest  Authorization: Bearer <токен>, тело — status.json по SCHEMA.md

Ответы — только данные (ok/ошибка). Исключение: если хост сам заявил в
status.json caps=["snapshots"] (владелец поставил агента с --allow-snapshots),
в ответ кладутся до двух заданий снимков {task, action, type, vmid, name} из
очереди этого хоста. Это данные: хост проверяет их сам (hm_snapshot.py) и
собирает команду сам; удалить можно только снимок, который есть в конфиге гостя
(кроме vzdump), имя — допустимое имя снимка Proxmox.
"""
from __future__ import annotations

import json

from flask import Blueprint, jsonify, request

from . import config, hostreg, ingest, security

bp = Blueprint("api", __name__, url_prefix="/api")
MAX_BIND_BODY = 4096


def _error(message: str, status: int, **extra):
    payload = {"ok": False, "error": message}
    payload.update(extra)
    return jsonify(payload), status


def _bearer_token() -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return value.strip()


@bp.post("/bind")
def bind():
    if request.content_length and request.content_length > MAX_BIND_BODY:
        return _error("Слишком большой запрос.", 413)
    raw = request.get_data(cache=True)
    try:
        data = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _error("Тело должно быть JSON.", 400)
    if not isinstance(data, dict) or not isinstance(data.get("code"), str):
        return _error("Ожидается JSON {\"code\": \"...\"}.", 400)
    try:
        record = hostreg.bind(data["code"], request.remote_addr or "")
    except hostreg.BindError as exc:
        return _error(exc.message, exc.status)
    return jsonify({"ok": True, "host_key": record["key"],
                    "title": record["title"], "token": record["token"]})


@bp.post("/ingest")
def ingest_status():
    token = _bearer_token()
    if not token:
        return _error("Нужен заголовок Authorization: Bearer <токен>.", 401)
    key = hostreg.host_by_token(token)
    if not key or not hostreg.KEY_RE.match(key):
        return _error("Неизвестный токен хоста.", 401)

    raw = request.get_data(cache=False)
    if len(raw) > security.MAX_INGEST_BYTES:
        return _error("Файл больше 1 МБ.", 413)
    if not raw:
        return _error("Пустое тело запроса.", 400)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # JSONDecodeError — это ValueError
        return _error("Тело должно быть корректным JSON.", 400)
    try:
        problem = ingest.validate_status(data)
    except RecursionError:
        problem = "Слишком глубокая вложенность JSON."
    if problem:
        return _error(problem, 400)

    target = config.hosts_data_root() / key / "status.json"
    try:
        with hostreg.file_lock(f"status-{key}.lock"):
            hostreg.atomic_write(target, json.dumps(data, ensure_ascii=False))
    except (OSError, RecursionError):
        return _error("Не удалось сохранить данные.", 500)
    hostreg.update_seen(key, request.remote_addr or "")
    from sections.hosts import snaptasks  # noqa: E402  (раздел хостов подключается позже ядра)
    tasks = snaptasks.take_for_agent(key, data)
    return jsonify({"ok": True, "tasks": tasks} if tasks else {"ok": True})
