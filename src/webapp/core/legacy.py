"""
Корень «/» (открывает последний выбранный раздел из cookie) и совместимость
со старыми адресами обоих приложений: 302 на новые пути.

Старые адреса:
  /disks /snapshots /folders /network  → /nas/...
  /events /alerts                       → /hosts/...
  /hosts                                → /hosts/hosts
Пост-действия (/smart-test, /alerts/test, /alerts/telegram-find) — 307,
чтобы сохранить метод и тело формы.
"""
from __future__ import annotations

from flask import redirect, render_template, request, url_for

from . import section_state
from .common import _

LEGACY_GET = {
    "/disks": "nas.disks",
    "/snapshots": "nas.snapshots",
    "/folders": "nas.folders",
    "/network": "nas.network",
    "/events": "hosts.events",
    "/hosts": "hosts.hosts",
    "/alerts": "hosts.alerts",
}

LEGACY_POST = {
    "/smart-test": "nas.smart_test",
    "/alerts/test": "nas.alerts_test",
    "/alerts/telegram-find": "nas.alerts_tg_find",
}


def _redirect_view(endpoint: str):
    def view():
        return redirect(url_for(endpoint, **request.args))
    return view


def _redirect_post_view(endpoint: str):
    def view():
        return redirect(url_for(endpoint), code=307)
    return view


def register(app) -> None:
    @app.route("/")
    def index():
        keys = section_state.enabled_keys()
        if not keys:
            return render_template(
                "error.html", code=503,
                message=_("Ни один раздел не настроен. Укажите хосты или путь к "
                          "status.json NAS в config.json.")), 503
        saved = request.cookies.get("section")
        target = saved if saved in keys else keys[0]
        endpoint = "hosts.overview" if target == "hosts" else "nas.overview"
        return redirect(url_for(endpoint))

    for old, endpoint in LEGACY_GET.items():
        app.add_url_rule(old, endpoint="legacy_get_" + endpoint.replace(".", "_"),
                         view_func=_redirect_view(endpoint), methods=["GET"])

    for old, endpoint in LEGACY_POST.items():
        app.add_url_rule(old, endpoint="legacy_post_" + endpoint.replace(".", "_"),
                         view_func=_redirect_post_view(endpoint), methods=["POST"])
