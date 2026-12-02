"""
Страница «Уведомления» раздела NAS. Сама логика общая с разделом «Хосты» —
core/notify_page.py (один канал на весь монитор).
"""
from __future__ import annotations

from flask import flash, redirect, url_for

from core import config, notify_page
from core.common import _

from .blueprint import bp


def _nas_ready() -> bool:
    if config.nas_alerts_file() is None:
        flash(_("Раздел NAS не настроен."), "error")
        return False
    return True


@bp.route("/alerts", methods=["GET", "POST"])
def alerts_page():
    if not _nas_ready():
        return redirect(url_for("index"))
    return notify_page.page("nas")


@bp.route("/alerts/test", methods=["POST"])
def alerts_test():
    if not _nas_ready():
        return redirect(url_for("index"))
    return notify_page.test("nas")


@bp.route("/alerts/telegram-find", methods=["POST"])
def alerts_tg_find():
    if not _nas_ready():
        return redirect(url_for("index"))
    return notify_page.tg_find("nas")
