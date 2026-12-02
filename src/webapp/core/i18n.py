"""
Единые переводы объединённого приложения Proxmox Monitor.

Ключ — русская строка, как она написана в шаблоне или коде; значение — (en, zh).
Каталоги разделов лежат рядом (i18n_hosts / i18n_nas / i18n_nas_alerts) и
сливаются здесь в один CATALOG без дублей: одинаковые ключи просто совпадают
по значению (проверено при слиянии).

Подстановки — в фигурных скобках: _("Хост {name}", name=...).
"""
from __future__ import annotations

from markupsafe import Markup, escape

from .i18n_hosts import CATALOG as HOSTS_CATALOG
from .i18n_nas import CATALOG as NAS_CATALOG
from .i18n_nas_alerts import CATALOG as NAS_ALERTS_CATALOG
from .i18n_security import CATALOG as SECURITY_CATALOG
from .i18n_tips import CATALOG as TIPS_CATALOG

LANGS = {"ru": "RU", "en": "EN", "zh": "中文"}
DEFAULT_LANG = "ru"

# Строки самого объединённого приложения (шапка, вход, переключатель разделов).
UI_CATALOG: dict[str, tuple[str, str]] = {
    "Proxmox Monitor": ("Proxmox Monitor", "Proxmox Monitor"),
    "Proxmox Monitor — только просмотр": ("Proxmox Monitor — read-only", "Proxmox Monitor — 只读"),
    "NAS": ("NAS", "NAS"),
    "Разделы": ("Sections", "分区"),
    "Имя пользователя": ("Username", "用户名"),
    "Имя пользователя обязательно.": ("Username is required.", "用户名不能为空。"),
    "Неверное имя пользователя или пароль.": (
        "Wrong username or password.", "用户名或密码错误。"),
    "Задайте имя пользователя и пароль (пароль не короче {n} символов)": (
        "Set a username and password (password at least {n} characters)",
        "设置用户名和密码（密码至少 {n} 个字符）"),
    "Ни один раздел не настроен. Укажите хосты или путь к status.json NAS в config.json.": (
        "No section is configured. Set hosts or the NAS status.json path in config.json.",
        "未配置任何分区。请在 config.json 中设置主机或 NAS 的 status.json 路径。"),
    "Первый вход": ("First sign-in", "首次登录"),
    "Задать и войти": ("Set and sign in", "设置并登录"),
    "Подтвердите пароль": ("Confirm password", "确认密码"),
    "Подтвердите новый пароль": ("Confirm new password", "确认新密码"),
    "Состояние раздела": ("Section status", "分区状态"),
    "Имя пользователя не зашито в код, задаётся сейчас": (
        "The username is not hardcoded; set it now", "用户名未写死在代码中，现在设置"),
    "Ошибка": ("Error", "错误"),
    "Нет данных (хост не отвечает)": ("No data (host is not responding)", "无数据（主机无响应）"),
    "Раздел NAS не настроен.": ("NAS section is not configured.", "NAS 分区未配置。"),
    "NAS Monitor: {host}": ("NAS Monitor: {host}", "NAS Monitor: {host}"),
}


def _merge() -> dict[str, tuple[str, str]]:
    out: dict[str, tuple[str, str]] = {}
    for part in (HOSTS_CATALOG, NAS_CATALOG, NAS_ALERTS_CATALOG,
                 SECURITY_CATALOG, UI_CATALOG, TIPS_CATALOG):
        for key, value in part.items():
            # Одинаковые ключи в разных каталогах совпадают по переводу (проверено);
            # первый каталог выигрывает, дубликатов в итоговом словаре нет.
            out.setdefault(key, value)
    return out


CATALOG: dict[str, tuple[str, str]] = _merge()

UNITS = {
    "ru": {"s": "с", "min": "мин", "h": "ч", "d": "д",
           "sizes": ("Б", "КиБ", "МиБ", "ГиБ", "ТиБ", "ПиБ"),
           "dec": ",", "thou": " ", "date": "%d.%m.%Y %H:%M",
           "hours": "{h} ч", "years": " (≈{y} г.)"},
    "en": {"s": "s", "min": "min", "h": "h", "d": "d",
           "sizes": ("B", "KiB", "MiB", "GiB", "TiB", "PiB"),
           "dec": ".", "thou": ",", "date": "%Y-%m-%d %H:%M",
           "hours": "{h} h", "years": " (≈{y} yr)"},
    "zh": {"s": "秒", "min": "分钟", "h": "小时", "d": "天",
           "sizes": ("B", "KiB", "MiB", "GiB", "TiB", "PiB"),
           "dec": ".", "thou": ",", "date": "%Y-%m-%d %H:%M",
           "hours": "{h} 小时", "years": "（≈{y} 年）"},
}


def days_word(n: int, lang: str) -> str:
    if lang == "en":
        return "day" if n == 1 else "days"
    if lang == "zh":
        return "天"
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return "день"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "дня"
    return "дней"


def translate(text: str, lang: str, /, **kw) -> Markup:
    """Перевод с подстановкой. Подставляемые значения экранируются (кроме Markup)."""
    if lang != "ru":
        pair = CATALOG.get(text)
        if pair:
            text = pair[0] if lang == "en" else pair[1]
    tpl = escape(text)
    return tpl.format(**kw) if kw else tpl
