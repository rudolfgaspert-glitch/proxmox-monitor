"""
HTTPS веба. Сертификат самоподписанный, его выпускает установщик в CT
(/etc/proxmox-monitor/tls/cert.pem, ключ 0640 root:pmmon). gunicorn отдаёт веб
только по https; агенты на хостах знают отпечаток сертификата (--fp при привязке)
и не отправят токен на подменённый сервер.

Служба сообщает о HTTPS переменными PROXMOX_MONITOR_TLS=1 и
PROXMOX_MONITOR_TLS_CERT=<путь к cert.pem>.
"""
from __future__ import annotations

import hashlib
import os
import ssl
from pathlib import Path

DEFAULT_CERT = "/etc/proxmox-monitor/tls/cert.pem"


def enabled() -> bool:
    return os.environ.get("PROXMOX_MONITOR_TLS") == "1"


def cert_path() -> Path:
    return Path(os.environ.get("PROXMOX_MONITOR_TLS_CERT") or DEFAULT_CERT)


def fingerprint(path: Path | None = None) -> str:
    """SHA-256 сертификата (DER), 64 hex-символа; '' если сертификата нет."""
    try:
        pem = (path or cert_path()).read_text(encoding="ascii")
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    except (OSError, ValueError, UnicodeError):
        return ""


def pretty(fp: str) -> str:
    """AB:CD:… для показа человеку (сверить с предупреждением браузера)."""
    return ":".join(fp[i:i + 2] for i in range(0, len(fp), 2)).upper()
