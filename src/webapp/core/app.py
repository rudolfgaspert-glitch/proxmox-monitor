"""
Сборка единого Flask-приложения Proxmox Monitor.

Один вход, один static/, один base.html; разделы «Хосты» и «NAS» — blueprints
(/hosts/... и /nas/...). Раздел, которого нет в конфиге/данных, отвечает 404,
а его кнопка не показывается в шапке.
"""
from __future__ import annotations

import os
import secrets

from flask import Flask, abort, redirect, request, session, url_for

from . import (audit, auth, auth_routes, config, errors, formatting, legacy, secnotify,
               security, tls)
from .context import inject_globals
from .timeutil import age_seconds

# /theme/ — как /lang/: только cookie из фиксированного списка и переход на свой путь.
PUBLIC_PREFIXES = ("/login", "/setup", "/health", "/static", "/lang/", "/theme/", "/favicon.ico")
API_PREFIXES = ("/api/",)
SESSION_LIFETIME_SECONDS = 7 * 24 * 3600
MAX_BODY_BYTES = security.MAX_INGEST_BYTES + 64 * 1024


def _resolve_secret() -> str:
    env_secret = os.environ.get("PROXMOX_MONITOR_SECRET") or config.secret()
    if env_secret:
        return env_secret
    state_dir = config.state_dir()
    secret_path = state_dir / "session_secret"
    try:
        if secret_path.exists():
            existing = secret_path.read_text().strip()
            if existing:
                return existing
        state_dir.mkdir(parents=True, exist_ok=True)
        generated = secrets.token_hex(32)
        secret_path.write_text(generated + "\n")
        os.chmod(secret_path, 0o600)
        return generated
    except OSError:
        return secrets.token_hex(32)


def _audit_action(path: str, resp) -> None:
    """Записать действие из формы (и /api/bind) в журнал; опасные — ещё и в уведомления."""
    from .common import _, client_key
    event, label = audit.ACTIONS[path]
    flashes = session.get("_flashes") or []
    category, message = (flashes[-1] if flashes else ("", ""))
    ok = resp.status_code < 400 and category != "error"
    detail = audit.safe_form(request.form) if path != "/api/bind" else {}
    user = session.get("user") or ("host" if path == "/api/bind" else "")
    audit.record(event, user, client_key(), ok=ok, status=resp.status_code,
                 result=str(message)[:200], **detail)
    if not ok:
        return
    what = str(_(label))
    if event == "snapshot" and detail.get("action") == "delete":
        secnotify.notify("snapshot_delete", str(_("Удаление снимка {name} (хост {host}, гость {vmid}), адрес {ip}.",
                                                  name=detail.get("name", "?"), host=detail.get("host", "?"),
                                                  vmid=detail.get("vmid") or detail.get("guest", "?"),
                                                  ip=client_key())))
    elif event in ("nas_delete", "host_bind"):  # notify_settings шлёт сама страница — по старому каналу
        secnotify.notify(event, str(_("{what}: {detail}, адрес {ip}.", what=what,
                                      detail=", ".join(f"{k}={v}" for k, v in detail.items()) or "—",
                                      ip=client_key())))


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=str(config.APP_ROOT / "templates"),
        static_folder=str(config.APP_ROOT / "static"),
    )
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=config.secure_cookie() or tls.enabled(),
        PERMANENT_SESSION_LIFETIME=SESSION_LIFETIME_SECONDS,
        MAX_CONTENT_LENGTH=MAX_BODY_BYTES,
        TEMPLATES_AUTO_RELOAD=False,
    )
    auth.configure(config.auth_file(), config.state_dir())
    app.secret_key = _resolve_secret()

    formatting.register_filters(app)
    app.jinja_env.globals["age_of"] = age_seconds
    app.context_processor(inject_globals)

    @app.before_request
    def guard():
        if not security.client_allowed(request.remote_addr):
            abort(403, "Доступ только из частных сетей (10/8, 172.16/12, 192.168/16).")
        path = request.path
        if path.startswith(API_PREFIXES):
            # API аутентифицируется токеном хоста, а не сессией; CSRF не нужен.
            return None
        if request.method == "POST":
            token = request.form.get("csrf_token", "")
            expected = session.get("csrf_token", "")
            if not token or not expected or not secrets.compare_digest(token, expected):
                abort(400, "Форма устарела. Обновите страницу и попробуйте ещё раз.")
        if path.startswith(PUBLIC_PREFIXES):
            return None
        if "user" not in session:
            return redirect(url_for("login"))
        if not auth.session_matches(session.get("sv")):
            session.clear()
            return redirect(url_for("login"))
        if (path == "/hosts" or path.startswith("/hosts/")) and not config.has_hosts():
            abort(404)
        # «Внешние NAS» открыты и без ZFS: иначе первый NAS по SNMP некуда добавить.
        if (path == "/nas" or path.startswith("/nas/")) and not config.nas_enabled() \
                and not path.startswith("/nas/external"):
            abort(404)
        return None

    @app.after_request
    def finalize(resp):
        path = request.path
        if request.method == "POST" and path in audit.ACTIONS:
            _audit_action(path, resp)
        if path.startswith("/hosts/"):
            resp.set_cookie("section", "hosts", max_age=365 * 24 * 3600,
                            httponly=True, samesite="Strict")
        elif path.startswith("/nas/"):
            resp.set_cookie("section", "nas", max_age=365 * 24 * 3600,
                            httponly=True, samesite="Strict")
        return security.apply_headers(resp)

    # Шаблоны получают csrf_token через context processor; здесь — только
    # регистрация маршрутов и разделов.
    auth_routes.register(app)
    legacy.register(app)

    from . import api

    from sections.hosts import bp as hosts_bp
    from sections.nas import bp as nas_bp

    app.register_blueprint(hosts_bp)
    app.register_blueprint(nas_bp)
    app.register_blueprint(api.bp)

    @app.get("/favicon.ico")
    def favicon():
        # браузеры спрашивают /favicon.ico сами; отдаём SVG из static
        return redirect(url_for("static", filename="favicon.svg"), code=301)

    errors.register(app)
    return app


app = create_app()
