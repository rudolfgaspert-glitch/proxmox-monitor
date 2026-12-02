"""
Структура навигации: разделы верхней строки и вкладки каждого раздела.
Метки — русские ключи i18n (переводятся в шаблоне через _()).
"""
from __future__ import annotations

SECTIONS = [
    {"key": "hosts", "label": "Хосты", "url": "/hosts/"},
    {"key": "nas", "label": "NAS", "url": "/nas/"},
]

TABS = {
    "hosts": [
        {"label": "Обзор", "url": "/hosts/"},
        {"label": "Тревоги", "url": "/hosts/alerts"},
        {"label": "События", "url": "/hosts/events"},
        {"label": "Хосты", "url": "/hosts/hosts"},
        {"label": "Сеть", "url": "/hosts/network"},
        {"label": "Уведомления", "url": "/hosts/notify"},
    ],
    "nas": [
        {"label": "Обзор", "url": "/nas/"},
        {"label": "Внешние NAS", "url": "/nas/external"},
        {"label": "Диски", "url": "/nas/disks"},
        {"label": "Снимки", "url": "/nas/snapshots"},
        {"label": "Папки", "url": "/nas/folders"},
        {"label": "Сеть", "url": "/nas/network"},
        {"label": "Уведомления", "url": "/nas/alerts"},
    ],
}
