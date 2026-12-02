"""
Обработчики ошибок 400/404/500 с локализованными сообщениями.
"""
from __future__ import annotations

from flask import render_template

from .common import _


def register(app) -> None:
    @app.errorhandler(400)
    def bad_request(exc):
        message = _(getattr(exc, "description", None) or "Неверный запрос")
        return render_template("error.html", code=400, message=message), 400

    @app.errorhandler(404)
    def not_found(_exc):
        return render_template("error.html", code=404, message=_("Страница не найдена.")), 404

    @app.errorhandler(500)
    def server_error(_exc):
        return render_template("error.html", code=500,
                               message=_("Внутренняя ошибка страницы.")), 500
