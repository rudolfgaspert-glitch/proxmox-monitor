"""
Форматирование значений для интерфейса и SVG-график CPU.
Общее для обоих разделов; единицы и даты зависят от языка.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from markupsafe import Markup

from . import i18n
from .common import get_lang
from .timeutil import age_seconds, parse_dt


def fmt_duration(seconds: Any, lang: str) -> str:
    u = i18n.UNITS[lang]
    s = max(0, int(seconds or 0))
    if s < 60:
        return f"{s} {u['s']}"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} {u['min']} {s} {u['s']}"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} {u['h']}" + (f" {m} {u['min']}" if m else "")
    d, h = divmod(h, 24)
    return f"{d} {i18n.days_word(d, lang)}" + (f" {h} {u['h']}" if h else "")


def fmt_age(seconds: Any, lang: str) -> str:
    if seconds is None:
        return str(i18n.translate("нет данных", lang))
    if seconds < 60:
        return str(i18n.translate("только что", lang))
    return str(i18n.translate("{d} назад", lang, d=fmt_duration(seconds, lang)))


def fmt_fresh(seconds: Any, lang: str) -> str:
    """Свежие данные в шапке: «Обновлено: N с назад»."""
    if seconds is None:
        return str(i18n.translate("нет данных", lang))
    return str(i18n.translate("Обновлено: {d} назад", lang, d=fmt_duration(seconds, lang)))


def fmt_size(value: Any, lang: str) -> str:
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return "—"
    u = i18n.UNITS[lang]
    sizes = u["sizes"]
    for unit in sizes:
        if abs(num) < 1024 or unit == sizes[-1]:
            if unit == sizes[0]:
                return f"{num:.0f} {unit}"
            return f"{num:.1f}".replace(".", u["dec"]) + f" {unit}"
        num /= 1024
    return "—"


def fmt_datetime(value: Any, lang: str) -> str:
    dt = parse_dt(value)
    if dt is None:
        return str(value) if value else "—"
    return dt.astimezone().strftime(i18n.UNITS[lang]["date"])


def fmt_hours(h: Any, lang: str) -> str:
    if not isinstance(h, int):
        return "—"
    u = i18n.UNITS[lang]
    text = u["hours"].format(h=f"{h:,}".replace(",", u["thou"]))
    if h >= 8766:
        text += u["years"].format(y=f"{h / 8766:.1f}".replace(".", u["dec"]))
    return text


def fmt_mb(mb: Any, lang: str) -> str:
    u = i18n.UNITS[lang]
    dec = u["dec"]
    try:
        v = float(mb or 0)
    except (TypeError, ValueError):
        return "—"
    if v >= 1024 * 1024:
        return f"{v / 1048576:.2f}".replace(".", dec) + " " + u["sizes"][4]
    if v >= 1024:
        s = f"{v / 1024:.1f}"
        if s.endswith(".0"):
            s = s[:-2]
        return s.replace(".", dec) + " " + u["sizes"][3]
    return f"{v:.0f} " + u["sizes"][2]


def fmt_pct(v: Any) -> str:
    try:
        return f"{float(v):.1f}%"
    except (TypeError, ValueError):
        return "—"


def fmt_uptime(seconds: Any, lang: str) -> str:
    try:
        s = int(seconds or 0)
    except (TypeError, ValueError):
        return "—"
    if s <= 0:
        return "—"
    d, rem = divmod(s, 86400)
    h = rem // 3600
    if d:
        return f"{d} {i18n.days_word(d, lang)}" + (
            f" {h} {i18n.UNITS[lang]['h']}" if h else "")
    return fmt_duration(s, lang)


def fmt_uptime_days(seconds: Any, lang: str) -> str:
    """Время работы только в днях: «0,02 дня», «7,5 дня», «300 дней».
    Меньше 10 дней — два знака после запятой, меньше 100 — один, дальше — целое."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        return "—"  # None, строка, Undefined из шаблона — без исключения
    s = float(seconds)
    if s < 0 or s != s:
        return "—"
    d = s / 86400
    if d < 10:
        text, whole = f"{d:.2f}", False
    elif d < 100:
        text, whole = f"{d:.1f}", False
    else:
        text, whole = f"{int(d)}", True
    if whole:
        word = i18n.days_word(int(d), lang)
    else:
        # дробное число: «дня» по-русски, «days» по-английски
        word = {"en": "days", "zh": "天"}.get(lang, "дня")
    if lang == "ru":
        text = text.replace(".", ",")
    return f"{text} {word}"


def history_points(rows: list[dict]) -> list[tuple[Any, float]]:
    out = []
    for p in rows:
        v = p.get("cpu_pct", p.get("cpu"))
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        out.append((parse_dt(p.get("t") or p.get("collected_at")), v))
    return out


def cpu_svg(rows: list[dict], lang: str, width: int = 640, height: int = 120,
            window: int = 3600, unit: str = "%", floor: float = 5.0) -> Markup | str:
    pts = history_points(rows)
    if len(pts) < 2:
        return ""
    timed_all = [p for p in pts if p[0] is not None]
    if timed_all:
        newest = max(t for t, _ in timed_all)
        cutoff = newest - timedelta(seconds=int(window))
        within = [p for p in pts if p[0] is None or p[0] >= cutoff]
        if len(within) >= 2:
            pts = within
    timed = [p for p in pts if p[0] is not None]
    if len(timed) >= 2:
        t0 = min(t for t, _ in timed)
        t1 = max(t for t, _ in timed)
        span = max((t1 - t0).total_seconds(), 1)
        xs = [((t - t0).total_seconds() / span) if t else 0.0 for t, _ in pts]
    else:
        xs = [i / (len(pts) - 1) for i in range(len(pts))]
    vals = [v for _, v in pts]
    vmax = max(max(vals) or 1.0, float(floor))
    pad = 6
    plot_w = width - 2 * pad
    plot_h = height - 2 * pad
    coords = []
    for x, v in zip(xs, vals):
        px = pad + x * plot_w
        py = pad + plot_h - (v / vmax) * plot_h
        coords.append(f"{px:.1f},{py:.1f}")
    poly = " ".join(coords)
    area = f"{pad:.1f},{pad + plot_h:.1f} " + poly + f" {pad + plot_w:.1f},{pad + plot_h:.1f}"
    label = str(i18n.translate("последний час", lang))
    svg = (
        f'<svg class="cpu-spark" viewBox="0 0 {width} {height}" '
        f'preserveAspectRatio="none" role="img" aria-label="CPU {label}">'
        f'<line x1="{pad}" y1="{pad + plot_h}" x2="{pad + plot_w}" y2="{pad + plot_h}" '
        f'stroke="#334155" stroke-width="1"/>'
        f'<polygon points="{area}" fill="rgba(139,92,246,0.18)"/>'
        f'<polyline points="{poly}" fill="none" stroke="#8b5cf6" stroke-width="2" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        f'<text x="{pad}" y="{pad + 10}" fill="#94a3b8" font-size="11">{vmax:.0f}{"%" if unit == "%" else " MB"}</text>'
        f'</svg>'
    )
    # SVG собран только из чисел и статического перевода; пользовательских
    # строк здесь нет, поэтому разметка безопасна.
    return Markup(svg)  # nosec B704


def register_filters(app) -> None:
    app.add_template_filter(lambda s: fmt_age(s, get_lang()), "age")
    app.add_template_filter(lambda s: fmt_fresh(s, get_lang()), "fresh")
    app.add_template_filter(lambda s: fmt_duration(s, get_lang()), "duration")
    app.add_template_filter(lambda v: fmt_mb(v, get_lang()), "mb")
    app.add_template_filter(fmt_pct, "pct")
    app.add_template_filter(lambda s: fmt_uptime(s, get_lang()), "uptime")
    app.add_template_filter(lambda s: fmt_uptime_days(s, get_lang()), "uptime_days")
    app.add_template_filter(lambda v: fmt_size(v, get_lang()), "size")
    app.add_template_filter(lambda v: fmt_datetime(v, get_lang()), "dt")
    app.add_template_filter(lambda v: fmt_hours(v, get_lang()), "hours")
    app.add_template_filter(fmt_epoch_hm, "epoch_hm")
    app.add_template_filter(lambda v: fmt_age(age_seconds(v), get_lang()), "ago")


def fmt_epoch_hm(value: Any) -> str:
    """Секунды эпохи → «28.11 18:40» (локальное время веба)."""
    from datetime import datetime
    try:
        return datetime.fromtimestamp(float(value)).strftime("%d.%m %H:%M")
    except (TypeError, ValueError, OSError):
        return "—"
