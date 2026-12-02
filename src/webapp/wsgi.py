"""
WSGI-точка входа для gunicorn.

    PROXMOX_MONITOR_CONFIG=/etc/proxmox-monitor/config.json \
    gunicorn -w 2 -b 127.0.0.1:8090 wsgi:app

Конфиг читается при импорте; демо-запуск — через run.py --demo.
"""
from core.app import app  # noqa: F401
