#!/usr/bin/env python3
"""
Запуск объединённого Proxmox Monitor.

    python3 run.py --demo            # http://127.0.0.1:8090 на данных из ./demo
    python3 run.py --demo --fresh    # сбросить демо-состояние и учётную запись
    python3 run.py                   # обычный запуск (config.json рядом с run.py)
    python3 run.py --reset-password  # удалить учётную запись и выйти

Демо: оба раздела включены. status.json хостов и NAS обновляются по времени
запуска (если не указан --keep-time), чтобы точки были цветными.

Готового пароля нет: при первом запуске печатается одноразовый код настройки,
его нужно ввести на странице /setup вместе с именем пользователя и паролем
(не короче 12 символов).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEMO_DIR = HERE / "demo"


def _refresh_demo_times() -> None:
    """Поставить collected_at = сейчас во всех демо-файлах status.json."""
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    paths = list((DEMO_DIR / "hosts").glob("*/status.json"))
    paths.append(DEMO_DIR / "nas" / "status.json")
    for status_path in paths:
        if not status_path.exists():
            continue
        try:
            data = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            data["collected_at"] = now
            status_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                   encoding="utf-8")


def _prepare_demo(fresh: bool) -> Path:
    """Скопировать demo/config.example.json в demo/config.json и задать окружение."""
    if not DEMO_DIR.exists():
        print(f"Не найден каталог демо-данных: {DEMO_DIR}", file=sys.stderr)
        sys.exit(2)
    cfg = DEMO_DIR / "config.json"
    example = DEMO_DIR / "config.example.json"
    if not cfg.exists():
        if not example.exists():
            print(f"Не найден {example}", file=sys.stderr)
            sys.exit(2)
        shutil.copyfile(example, cfg)
    if fresh and (DEMO_DIR / ".state").exists():
        shutil.rmtree(DEMO_DIR / ".state")
    (DEMO_DIR / "nas" / "requests").mkdir(parents=True, exist_ok=True)
    os.environ["PROXMOX_MONITOR_CONFIG"] = str(cfg)
    return cfg


def _print_setup_code(config, auth) -> None:
    """Показать одноразовый код настройки, если учётной записи ещё нет."""
    auth.configure(config.auth_file(), config.state_dir())
    if auth.has_credentials():
        return
    code = auth.ensure_setup_code()
    print("=" * 64)
    print("Первый вход: откройте /setup и введите код настройки, имя и пароль.")
    print(f"  Код настройки: {code}")
    print("  Код одноразовый; задать пароль без него нельзя.")
    print("=" * 64)


def _reset_password(config) -> int:
    """Удалить учётную запись и старый код — при следующем входе снова /setup."""
    from core import auth  # noqa: E402

    auth.configure(config.auth_file(), config.state_dir())
    auth_file = config.auth_file()
    removed = False
    try:
        if auth_file.exists():
            auth_file.unlink()
            removed = True
    except OSError as exc:
        print(f"Не удалось удалить {auth_file}: {exc}", file=sys.stderr)
        return 1
    auth.consume_setup_code()
    for name in ("login_attempts.json", "login_failures.log"):
        try:
            (config.state_dir() / name).unlink()
        except OSError:
            pass
    print(f"Учётная запись {'удалена' if removed else 'не найдена'}: {auth_file}")
    code = auth.ensure_setup_code()
    print("=" * 64)
    print("Первый вход: откройте /setup и введите код настройки, имя и пароль.")
    print(f"  Код настройки: {code}")
    print("=" * 64)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Proxmox Monitor — объединённая страница")
    ap.add_argument("--demo", action="store_true", help="оба раздела на данных ./demo")
    ap.add_argument("--fresh", action="store_true", help="сбросить демо-состояние и пароль")
    ap.add_argument("--keep-time", action="store_true",
                    help="не обновлять collected_at в демо-данных")
    ap.add_argument("--reset-password", action="store_true",
                    help="удалить учётную запись (имя и пароль) и выйти")
    ap.add_argument("--config", help="путь к config.json (иначе рядом с run.py)")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    if args.demo:
        cfg_path = _prepare_demo(args.fresh)
        if not args.keep_time:
            _refresh_demo_times()
    elif args.config:
        cfg_path = Path(args.config).expanduser().resolve()
        os.environ["PROXMOX_MONITOR_CONFIG"] = str(cfg_path)
    else:
        cfg_path = HERE / "config.json"

    sys.path.insert(0, str(HERE))
    from core import config  # noqa: E402  (после установки PROXMOX_MONITOR_CONFIG)

    if args.reset_password:
        return _reset_password(config)

    from core import auth  # noqa: E402
    _print_setup_code(config, auth)

    from core.app import app  # noqa: E402  (создаёт Flask-приложение)

    if not config.has_hosts() and not config.nas_enabled():
        print(f"Внимание: ни один раздел не настроен ({cfg_path}).", file=sys.stderr)
        print("Скопируйте config.example.json в config.json и укажите данные.",
              file=sys.stderr)

    where = "demo/" if args.demo else str(config.hosts_data_root())
    nas = config.nas_status_path()
    print(f"Proxmox Monitor → http://{args.host}:{args.port}")
    print(f"  конфиг: {cfg_path}")
    print(f"  хосты:  {where}")
    print(f"  NAS:    {nas if config.nas_enabled() else 'выключен'}")
    app.run(host=args.host, port=args.port, debug=False)
    return 0


if __name__ == "__main__":
    # Background alert check for a systemd timer (every 5 minutes):
    #   python3 run.py check-alerts
    if len(sys.argv) > 1 and sys.argv[1] == "check-alerts":
        os.environ.setdefault("PROXMOX_MONITOR_CONFIG", str(HERE / "config.json"))
        sys.path.insert(0, str(HERE))
        from sections.hosts import extras  # noqa: E402
        from sections.hosts.notify import run_host_alert_check  # noqa: E402
        from sections.nas.notifications import run_alert_check  # noqa: E402

        try:
            extras.record_all()  # история для графиков (точка раз в 5 минут)
        except OSError as exc:
            print(f"history: {exc}", file=sys.stderr)
        rc_hosts = run_host_alert_check()
        rc_nas = run_alert_check()
        from core import heartbeat  # noqa: E402
        from sections.hosts import data as hosts_data, notify  # noqa: E402
        from sections.nas import alerts as channel  # noqa: E402

        statuses = hosts_data.load_all()
        fresh = any(s and not hosts_data.is_stale(s) for s in statuses.values())
        hb = heartbeat.ping(channel.load_config(notify.config_path()), fresh)
        if hb not in ("off", "sent"):
            print(f"heartbeat: {hb}", file=sys.stderr)
        sys.exit(rc_nas or rc_hosts)
    sys.exit(main())
