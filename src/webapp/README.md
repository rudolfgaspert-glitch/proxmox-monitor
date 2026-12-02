# Proxmox Monitor — объединённая страница

Одно Flask-приложение вместо двух: **Host Monitor** и **NAS Monitor** под одним
входом, одним портом **8090**, одной тёмной темой и одним `base.html`.
Разделы переключаются в шапке: «Хосты | NAS», у каждой кнопки — точка состояния
(зелёная / жёлтая / красная / серая), поэтому проблема в другом разделе видна
без переключения.

Веб — только витрина. У него **нет ключей и SSH к хостам**, он ничего не
запускает на хостах. Свой хост читается из `status.json` через read-only mount,
остальные хосты сами присылают данные на `/api/ingest` с токеном. Подробности —
в разделе «Безопасность» ниже и в [`SECURITY.md`](../../SECURITY.md) этого репозитория
(модель угроз и как сообщить об уязвимости).

## Быстрый старт (демо)

```bash
cd src/webapp
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements.txt
python3 run.py --demo
```

`run.py --demo` напечатает в консоль **одноразовый код настройки**:

```
Первый вход: откройте /setup и введите код настройки, имя и пароль.
  Код настройки: XXXXXXXXXXXX
```

Откройте <http://127.0.0.1:8090/setup>, введите код, имя пользователя и пароль
(не короче 12 символов). Готового пароля в коде нет; без кода настройки задать
пароль нельзя.

`--demo` при первом запуске копирует `demo/config.example.json` в
`demo/config.json`, обновляет `collected_at` в демо-`status.json` (чтобы точки
были цветными). Данные: `demo/hosts/` (три хоста) и `demo/nas/status.json`
(пул `tank` ONLINE; у `/dev/sdb` 2 переназначенных сектора — из-за этого у NAS
жёлтая точка). Демо-состояние и учётная запись лежат в `demo/.state/`.

Полезные ключи:

```bash
python3 run.py --demo --keep-time     # не трогать время в демо-данных
python3 run.py --demo --port 8099     # другой порт
python3 run.py --demo --fresh         # сбросить демо-данные и учётку, новый код
python3 run.py --reset-password       # удалить учётку и напечатать новый код
python3 run.py --config /path/config.json
```

### Демо на Windows

Сам монитор работает на Proxmox (Linux); Windows подходит только для демо и
разработки. В PowerShell из корня репозитория:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r src/webapp/requirements.txt
python -X utf8 src/webapp/run.py --demo
```

Адрес и код настройки те же: <http://127.0.0.1:8090/setup>.

## Установка (рабочий режим)

1. Скопируйте пример конфига и поправьте пути:

   ```bash
   cp config.example.json config.json
   ```

2. Установите зависимости в отдельное окружение (фиксированные версии и хеши):

   ```bash
   python3 -m venv /opt/proxmox-monitor/venv
   /opt/proxmox-monitor/venv/bin/pip install --require-hashes -r requirements.txt
   ```

3. Задайте первый пароль **из консоли хоста** (код печатает только установщик
   или эта команда):

   ```bash
   sudo -u proxmox-monitor PROXMOX_MONITOR_CONFIG=/etc/proxmox-monitor/config.json \
     /opt/proxmox-monitor/venv/bin/python run.py --reset-password
   ```

   Команда напечатает одноразовый код настройки. Затем откройте `/setup`,
   введите код, имя пользователя и пароль (≥ 12 символов). Сброс пароля — только
   этой командой из консоли; из веба сбросить пароль нельзя.

4. Запуск под gunicorn (2 воркера достаточно, приложение только читает файлы):

   ```bash
   export PROXMOX_MONITOR_CONFIG=/etc/proxmox-monitor/config.json
   /opt/proxmox-monitor/venv/bin/gunicorn -w 2 -b 127.0.0.1:8090 wsgi:app
   ```

   gunicorn слушает loopback; снаружи — только через обратный прокси в частной
   сети или VPN. **Не пробрасывайте порт в интернет.** Для удалённого доступа —
   VPN.

Секрет сессии: `app.secret` из конфига, иначе `PROXMOX_MONITOR_SECRET`, иначе
генерируется в `app.state_dir/session_secret` (0600). Смена пароля меняет
`session_version` в `auth.json` и завершает **все** сессии.

## Конфиг

Путь по умолчанию — `config.json` рядом с `run.py`; переопределяется
`PROXMOX_MONITOR_CONFIG` или `--config`. Пути в JSON могут быть абсолютными или
относительными к каталогу самого конфига. Недостающие ключи берутся из значений
по умолчанию.

```jsonc
{
  "app": {
    "state_dir": "/var/lib/proxmox-monitor",     // сессия, реестр хостов, коды
    "auth_file": "/etc/proxmox-monitor/auth.json",
    "secret": null,                              // или строка / env
    "secure_cookie": false,                      // true — только HTTPS
    "reset_hint": "sudo python3 run.py --reset-password",
    "page_url": "http://10.0.0.11:8090",           // ссылка в уведомлениях
    "allowed_networks": [                         // частные сети + loopback
      "127.0.0.0/8", "::1/128",
      "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
      "fc00::/7", "fe80::/10"
    ]
  },
  "hosts": {
    "data_root": "/var/lib/host-monitor-web",    // сюда пишутся присланные status.json
    "stale_seconds": 180,
    "items": [
      {"key": "pve", "ip": "10.0.0.11", "title": "pve"}  // свой хост, read-only
    ]
  },
  "nas": {
    "status_json": "/var/lib/nas-monitor/status.json",
    "smart_state": "/var/lib/nas-monitor/smart_test.json",
    "requests_dir": "/var/lib/nas-monitor-requests", // rw: только запросы SMART
    "shares_root": "/mnt/shares",                   // read-only: вкладка «Папки»
    "alerts_file": "/etc/nas-monitor/alerts.json",  // 600: ntfy/Telegram
    "stale_seconds": 900
  }
}
```

**Условные разделы.** «Хосты» показываются, если в `hosts.items` есть хост или
есть хотя бы один хост, привязанный через `/api/bind`. «NAS» показывается,
только если задан `nas.status_json` **и файл существует**. Если NAS выключен —
кнопки «NAS» нет вообще, `/nas/...` отвечает 404, приложение работает как чистый
Host Monitor. Если хостов нет — наоборот, остаётся только NAS. Если не
настроено ничего, `/` показывает ошибку 503. Наличие/отсутствие файла NAS
проверяется на каждом запросе; изменения `config.json` (пути, список хостов)
требуют перезапуска процесса.

## Адреса

Новые:

- Хосты: `/hosts/`, `/hosts/alerts`, `/hosts/events`, `/hosts/hosts`,
  `/hosts/add`
- NAS: `/nas/`, `/nas/disks`, `/nas/snapshots`, `/nas/folders`, `/nas/network`,
  `/nas/alerts`
- Служебные: `POST /api/bind`, `POST /api/ingest`, `GET /health`

Корень `/` открывает последний выбранный раздел (cookie `section`), иначе первый
доступный. Старые адреса отвечают 302 на новые:

| Старый | Новый |
|---|---|
| `/disks` | `/nas/disks` |
| `/snapshots` | `/nas/snapshots` |
| `/folders` | `/nas/folders` |
| `/network` | `/nas/network` |
| `/events` | `/hosts/events` |
| `/hosts` | `/hosts/hosts` |
| `/alerts` | `/hosts/alerts` |

`/alerts` раньше означал разное в двух приложениях; в объединённом это тревоги
хостов, уведомления NAS — на `/nas/alerts`. Пост-действия (`/smart-test`,
`/alerts/test`, `/alerts/telegram-find`) перенаправляются с кодом 307, чтобы
сохранить метод и тело формы.

## Как подключить хост (хост → веб)

Веб не ходит на хосты. Агент на хосте сам отправляет `status.json`.

1. На странице **«Хосты → Добавить хост»** (`/hosts/add`) введите название.
   Веб покажет **одноразовый код привязки** (10 минут, одно использование) и
   готовые команды `curl`. Код хранится только как хеш и больше не показывается.
2. На хосте (root) обменяйте код на токен:

   ```bash
   curl -sS -X POST http://ВЕБ:8090/api/bind \
     -H 'Content-Type: application/json' \
     -d '{"code": "КОД"}'
   # → {"ok": true, "host_key": "...", "token": "..."}
   ```

   Сохраните `token` в файл `600 root` (например,
   `/etc/proxmox-monitor/ingest-token`). Токен показывается один раз; веб хранит
   только его SHA-256.
3. Отправляйте `status.json` со `schema=1` (не больше 1 МБ):

   ```bash
   curl -sS -X POST http://ВЕБ:8090/api/ingest \
     -H "Authorization: Bearer $(cat /etc/proxmox-monitor/ingest-token)" \
     --data-binary @/var/lib/host-monitor/status.json
   # → {"ok": true}  или  {"ok": false, "error": "..."}
   ```

   Ответ содержит только `ok`/ошибку. **Агент не должен исполнять команды из
   ответа** — их там нет и быть не должно.

`/api/ingest` принимает только JSON, проверяет `schema=1`, типы и диапазоны
полей, лимит 1 МБ. Неизвестный/отозванный токен → 401, кривой JSON или данные
не по схеме → 400, больше 1 МБ → 413. Файл пишется в
`hosts.data_root/<host_key>/status.json` атомарно.

Необязательное поле `cluster` = `{"name": "<имя>"}` (имя кластера Proxmox из
`/etc/pve/corosync.conf`, `totem.cluster_name`): имя — как у `host`, до 64 символов
(`A-Za-z0-9._-`). Нет поля — хост одиночный. Другая форма → 400.

### Поля `network` (status.json → `/api/ingest`)

Элемент списка `network` — сетевой интерфейс или мост. Уже есть: `name` (строка, формат имени), `kind` (`"nic"` | `"bond"`), `up` (bool), `speed_mbps` (int или null), `slaves` (только для bond: список `{name, up}`).

Новые необязательные поля:
- `kind` дополнительно допускает `"bridge"` (мосты — отдельными элементами того же списка).
- Счётчики ядра (накопительные, как есть): `rx_errors`, `tx_errors`, `rx_dropped`, `tx_dropped`, `carrier_changes` — целое ≥ 0 до 10¹⁵ (не bool).
- `mtu` — целое 68…65535.
- `ipv4` — строка ≤ 18 символов вида `a.b.c.d` или `a.b.c.d/nn` (только для мостов, но допускается и для nic/bond).

Старый `status.json` без новых полей остаётся рабочим. Любое нарушение типов/диапазонов → 400.

## SMART-тест NAS

Запрос из веба — **только** `{"disk": "<серийник>", "test": "short|long"}`.
Серийник берётся из белого списка дисков в `status.json`; пути, аргументы и
команды из формы не принимаются. Один запрос на диск не чаще раза в 6 часов.
Файл пишется в `nas.requests_dir` с именем `smart-<хеш>.json` и правами 600.
Обработчик на NAS должен сам построить команду по серийнику, без shell, и
игнорировать всё, что не соответствует этой схеме. (Обработчик на хосте — `src/nas/nas_smart_test.py`.)

## Безопасность

Кратко; полные требования, модель угроз и порядок сообщения об уязвимости —
в [`SECURITY.md`](../../SECURITY.md) этого репозитория.

- **Направление данных только хост → веб.** Никаких ключей/SSH к хостам,
  `hm_pull.py` удалён. Свой хост — read-only mount; остальные — `/api/ingest`.
- **Первый вход только с одноразовым кодом настройки.** Код печатает установщик
  или `run.py --reset-password` в консоли. Пароль ≥ 12 символов, argon2id.
  3 неверные попытки → пауза 5 минут, неудачные входы пишутся в
  `state_dir/login_failures.log` (IP, имя, время; 600).
- **Сеть.** Приложение само отвечает 403 адресам вне `app.allowed_networks`
  (по умолчанию только частные сети и loopback). Дополнительно закройте порт
  firewall'ом Proxmox для CT. Никогда не публикуйте порт в интернет.
- **Сессии и CSRF.** Cookie `HttpOnly`, `SameSite=Strict`, `Secure` при HTTPS.
  CSRF-токен на каждой POST-форме, иначе 400. Смена пароля завершает все сессии.
- **Заголовки.** CSP без inline-скриптов и внешних источников,
  `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`. JS только из `static/`.
- **«Папки».** `realpath` обязан остаться внутри корня шары; симлинк наружу и
  обход пути `../` → 403. Файлы не читаются и не скачиваются, имена и все данные
  из `status.json` экранируются Jinja (файл `<script>…` показывается текстом).
- **Секреты уведомлений.** Токен Telegram и тема ntfy лежат в `alerts_file`
  с правами 600; в интерфейсе видны только последние 4 символа.
- **Зависимости.** `requirements.txt` — точные версии и SHA-256 всех файлов
  (`pip install --require-hashes`). Без CDN и внешних шрифтов.

Пример systemd (непривилегированный пользователь, без capabilities):

```ini
[Service]
User=proxmox-monitor
Group=proxmox-monitor
Environment=PROXMOX_MONITOR_CONFIG=/etc/proxmox-monitor/config.json
ExecStart=/opt/proxmox-monitor/venv/bin/gunicorn -w 2 -b 127.0.0.1:8090 wsgi:app
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
CapabilityBoundingSet=
ReadWritePaths=/var/lib/proxmox-monitor /var/lib/host-monitor-web /var/lib/nas-monitor-requests
```

`nas.shares_root` и `nas.status_json` монтируйте в CT **только read-only**;
write нужен лишь `requests_dir`.

## Проверки безопасности

```bash
python3 tests/security_checks.py        # 72 проверки из SECURITY.md, раздел 5
python3 -m bandit -r core sections run.py wsgi.py
python3 -m pip_audit -r requirements.txt --no-deps --disable-pip
```

Результаты последнего прогона — в `security-report.txt`. Тесты поднимают
временный конфиг, проходят первый вход с кодом, проверяют CSRF, заголовки,
обход пути/симлинк/XSS, `/api/ingest` без токена/с чужим токеном/с кривым JSON,
одноразовость кода привязки, SMART-запрос и завершение сессий. `shellcheck` не
применялся: shell-скриптов в `webapp/` нет.

## Структура

```
.                          # корень репозитория
├── installer/             # install.sh, uninstall.sh, make-release.sh, lib/, tests/
├── src/
│   ├── host/              # сборщик и сторож на хосте Proxmox (hm_collect.py, hm_watchdog.py, hm_snapshot.py)
│   ├── nas/               # сборщик NAS и SMART-тесты (nas_collector.py, nas_discover.py, nas_smart_test.py)
│   └── webapp/
│       ├── run.py         # запуск: --demo, --fresh, --keep-time, --reset-password
│       ├── wsgi.py        # gunicorn wsgi:app
│       ├── config.example.json
│       ├── requirements.txt   # точные версии + --hash=sha256
│       ├── security-report.txt
│       ├── core/          # app, auth, api, ingest, hostreg, security, config, i18n*, nav, ...
│       ├── sections/      # hosts/ и nas/ — страницы разделов
│       ├── templates/     # base.html, login/setup, hosts/, nas/
│       ├── static/        # css/, js/, fonts/NotoSansSC.woff2, favicon.svg
│       ├── collectors/    # snmp_collect.py
│       ├── tests/         # security_checks.py, fixtures.py, test_*.py
│       ├── demo/          # демо-конфиг, hosts/ (три хоста), nas/
│       └── screenshots/   # сохранённые HTML-страницы демо
├── docs/screenshots/      # скриншоты для README
├── SECURITY.md  CHANGELOG.md  THIRD_PARTY_NOTICES.md  LICENSE
```

Все `.py`-модули — меньше 300 строк; страницы разделов разложены по
`sections/<раздел>/`, общая часть — в `core/`. Сборщики на хостах
(`src/host/`, `src/nas/`) пишут `status.json` (`schema=1`).
Хосты, привязанные через `/api/bind`, хранятся в
`state_dir/hosts.json` (600) и появляются в списке без перезапуска.

## Замечания

- Демо-скриншоты в `screenshots/` — это полные HTML-ответы: в окружении сборки
  не было браузера/Playwright. Файлы открываются локально (ссылки на CSS/JS
  относительные) и выглядят как страницы в браузере; см.
  `screenshots/README.md`.
- SMART-тест из демо пишет файл в `demo/nas/requests/`; реальный обработчик на
  NAS должен читать формат `{"disk": "<serial>", "test": "short|long"}` (см.
  выше). Хосты, у которых нет агента отправки, останутся серыми, пока агент не
  настроен; свой хост читается из `hosts.data_root/<key>/status.json`.
- Языки: русский (по умолчанию), English, 中文 — переключатель в правом верхнем
  углу; выбор запоминается в cookie `lang`.
