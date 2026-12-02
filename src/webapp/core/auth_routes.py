"""
Вход, первый вход (имя пользователя + пароль), смена пароля, выход,
переключение языка и /health. Одна учётная запись на всё приложение.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from flask import (flash, make_response, redirect, render_template,
                   request, session, url_for)

from . import audit, auth, config, formatting, i18n, secnotify
from .common import THEMES, _, client_key, get_lang


def _remaining_text(seconds: int) -> str:
    return formatting.fmt_duration(seconds, get_lang())


def safe_next(value: str | None) -> str:
    """Только свой путь: один «/» в начале, без «\\», без схемы и хоста; иначе «/»."""
    nxt = value or "/"
    if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:
        return "/"
    parts = urlsplit(nxt)
    if parts.scheme or parts.netloc:
        return "/"
    return nxt


def register(app) -> None:
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("user"):
            return redirect(url_for("index"))
        if not auth.has_credentials():
            return redirect(url_for("setup"))
        key = client_key()
        remaining = auth.lockout_remaining(key)
        if request.method == "POST":
            typed = request.form.get("username", "")[:64]
            if remaining > 0:
                audit.record("login_locked", typed, key, ok=False)
                flash(_("Слишком много неверных попыток. Подождите {d}.", d=_remaining_text(remaining)), "error")
            elif auth.verify(request.form.get("username", ""), request.form.get("password", "")):
                auth.clear_failures(key)
                new_ip = not audit.known_ip(key)
                audit.record("login", auth.username(), key, new_ip=new_ip)
                if new_ip:
                    secnotify.notify("login_new_ip", str(_("Вход пользователя {user} с нового адреса {ip}.",
                                                           user=auth.username(), ip=key)))
                session.clear()
                session["user"] = auth.username()
                session["sv"] = auth.session_version()
                session.permanent = True
                return redirect(url_for("index"))
            else:
                failures, remaining = auth.register_failure(
                    key, request.form.get("username", ""))
                audit.record("login_failed", typed, key, ok=False)
                if remaining > 0:
                    audit.record("login_locked", typed, key, ok=False, failures=failures)
                    secnotify.notify("login_locked", str(_("Вход заблокирован: {n} неверных паролей подряд с адреса {ip} (имя «{user}»).",
                                                           n=failures, ip=key, user=typed)))
                    flash(_("Неверный пароль. Вход заблокирован на {d}.", d=_remaining_text(remaining)), "error")
                else:
                    flash(_("Неверный пароль. Попыток до паузы: {n}.",
                            n=auth.MAX_LOGIN_ATTEMPTS - failures), "error")
        return render_template("login.html", locked=remaining > 0,
                               remaining=_remaining_text(remaining))

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if auth.has_credentials():
            return redirect(url_for("login"))
        error = None
        if request.method == "POST":
            user = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            code = request.form.get("setup_code", "")
            if not auth.setup_code_valid(code):
                error = _("Неверный или уже использованный код настройки. "
                          "Код печатает установщик (в демо — run.py --demo).")
            elif not user:
                error = _("Имя пользователя обязательно.")
            elif len(password) < auth.MIN_PASSWORD_LENGTH:
                error = _("Пароль должен быть не короче {n} символов.",
                          n=auth.MIN_PASSWORD_LENGTH)
            elif password != request.form.get("confirm", ""):
                error = _("Пароли не совпадают.")
            else:
                auth.set_credentials(user, password)
                auth.consume_setup_code()
                audit.record("setup", user, client_key())
                secnotify.notify("setup", str(_("Задан пароль первого входа, пользователь {user}, адрес {ip}.",
                                                user=user, ip=client_key())))
                flash(_("Пароль задан. Теперь войдите."), "success")
                return redirect(url_for("login"))
        return render_template("setup.html", min_length=auth.MIN_PASSWORD_LENGTH,
                               error=error), (403 if error and request.method == "POST" else 200)

    @app.route("/change-password", methods=["GET", "POST"])
    def change_password():
        if request.method == "POST":
            old = request.form.get("old_password", "")
            new = request.form.get("new_password", "")
            key = client_key()
            remaining = auth.lockout_remaining(key)
            if remaining > 0:
                audit.record("login_locked", session.get("user"), key, ok=False)
                flash(_("Слишком много неверных попыток. Подождите {d}.", d=_remaining_text(remaining)), "error")
            elif not auth.verify(auth.username(), old):
                failures, remaining = auth.register_failure(key, str(session.get("user") or ""))
                audit.record("password_change_failed", session.get("user"), key, ok=False)
                if remaining > 0:
                    audit.record("login_locked", session.get("user"), key, ok=False, failures=failures)
                    flash(_("Неверный пароль. Вход заблокирован на {d}.", d=_remaining_text(remaining)), "error")
                else:
                    flash(_("Текущий пароль неверный."), "error")
            elif len(new) < auth.MIN_PASSWORD_LENGTH:
                flash(_("Новый пароль должен быть не короче {n} символов.",
                        n=auth.MIN_PASSWORD_LENGTH), "error")
            elif new != request.form.get("confirm_password", ""):
                flash(_("Новые пароли не совпадают."), "error")
            else:
                auth.clear_failures(key)
                auth.change_password(new)
                audit.record("password_change", session.get("user"), client_key())
                secnotify.notify("password_change", str(_("Пароль изменён (адрес {ip}). Все сессии завершены.", ip=client_key())))
                session.clear()
                flash(_("Пароль изменён. Все сессии завершены, войдите заново."), "success")
                return redirect(url_for("login"))
        return render_template("change_password.html", min_length=auth.MIN_PASSWORD_LENGTH)

    @app.route("/logout", methods=["POST"])
    def logout():
        audit.record("logout", session.get("user"), client_key())
        auth.invalidate_sessions()  # все куки этого пользователя становятся недействительными
        session.clear()
        return redirect(url_for("login"))

    @app.route("/audit")
    def audit_log():
        return render_template("audit.html", entries=audit.read(300), check=audit.verify())

    @app.route("/lang/<code>")
    def set_lang(code: str):
        nxt = safe_next(request.args.get("next"))
        resp = make_response(redirect(nxt))
        if code in i18n.LANGS:
            resp.set_cookie("lang", code, max_age=365 * 24 * 3600,
                            httponly=True, samesite="Strict")
        return resp

    @app.route("/theme/<mode>")
    def set_theme(mode: str):
        # Тема — только вид страницы. Значение проверяется по списку, next — только свой путь.
        nxt = safe_next(request.args.get("next"))
        resp = make_response(redirect(nxt))
        if mode in THEMES:
            resp.set_cookie("theme", mode, max_age=365 * 24 * 3600,
                            httponly=True, samesite="Strict")
        return resp

    @app.route("/health")
    def health():
        from sections.hosts import data as hosts_data
        from sections.nas import data as nas_data

        hosts = hosts_data.load_all()
        nas_status = nas_data.load_status()
        return {
            "status": "ok",
            "sections": {"hosts": config.has_hosts(), "nas": config.nas_enabled()},
            "hosts": {"configured": len(hosts_data.host_configs()),
                      "with_data": sum(1 for v in hosts.values() if v)},
            "nas": {"status_file_present": nas_status is not None,
                    "status_age_seconds": nas_data.age_seconds(
                        (nas_status or {}).get("collected_at"))},
        }
