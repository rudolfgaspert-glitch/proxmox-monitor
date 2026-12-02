"""Переводы новых строк безопасности: привязка хостов, код настройки, SMART."""
from __future__ import annotations

CATALOG: dict[str, tuple[str, str]] = {
    "Добавить хост": ("Add host", "添加主机"),
    "К списку хостов": ("Back to hosts", "返回主机列表"),
    "Ключ": ("Key", "键"),
    "Название": ("Name", "名称"),
    "Название хоста": ("Host name", "主机名称"),
    "Ключ хоста:": ("Host key:", "主机键："),
    "до": ("until", "至"),
    "На хосте (root)": ("On the host (root)", "在主机上（root）"),
    "Выдать код привязки": ("Issue bind code", "生成绑定码"),
    "Код привязки для {title}": ("Bind code for {title}", "{title} 的绑定码"),
    "Код привязки не сохранён.": ("Bind code was not saved.", "绑定码未保存。"),
    "Укажите название хоста.": ("Enter a host name.", "请输入主机名称。"),
    "Уже настроенные хосты": ("Configured hosts", "已配置的主机"),
    "Пока нет ни одного хоста.": ("No hosts yet.", "还没有主机。"),
    "Одноразовый код настройки": ("One-time setup code", "一次性设置码"),
    "Из названия получится ключ хоста (латиницей), например pve200.": (
        "The host key is derived from the name (Latin), e.g. pve200.",
        "主机键由名称生成（拉丁字母），例如 pve200。"),
    "Веб не подключается к хосту и не хранит к нему ключей. Агент на хосте сам присылает данные с токеном, который выдаётся один раз по коду привязки.": (
        "The web app does not connect to hosts and keeps no host keys. An agent on the host sends data itself with a token issued once via a bind code.",
        "网页不连接主机，也不保存主机密钥。主机上的代理使用通过绑定码一次性发放的令牌自行发送数据。"),
    "Код действует 10 минут и срабатывает один раз. Скопируйте его сейчас — больше он не покажется.": (
        "The code is valid for 10 minutes and works once. Copy it now — it will not be shown again.",
        "绑定码 10 分钟内有效且只能使用一次。请现在复制——之后不会再显示。"),
    "Код печатает установщик в консоли (в демо — run.py --demo). Без кода задать пароль нельзя.": (
        "The installer prints the code in the console (in demo — run.py --demo). The password cannot be set without it.",
        "安装程序会在控制台打印该代码（演示模式下为 run.py --demo）。没有代码无法设置密码。"),
    "1. Обменяйте код на токен:": ("1. Exchange the code for a token:", "1. 用绑定码换取令牌："),
    "2. Отправляйте status.json по SCHEMA.md (не больше 1 МБ):": (
        "2. Send status.json per SCHEMA.md (max 1 MB):",
        "2. 按 SCHEMA.md 发送 status.json（不超过 1 MB）："),
    'Ответ: {"ok": true, "host_key": "...", "token": "..."}. Сохраните токен в файл 600 root — он показывается только один раз.': (
        'Response: {"ok": true, "host_key": "...", "token": "..."}. Save the token to a root-owned file with mode 600 — it is shown only once.',
        '响应：{"ok": true, "host_key": "...", "token": "..."}。将令牌保存到 root 所有、权限 600 的文件中——它只显示一次。'),
    "Токен хранится на вебе только как хеш. Ответ сервера — только ok или ошибка; агент не должен исполнять команды из ответа.": (
        "The web stores only a hash of the token. The server response is only ok or an error; the agent must not execute commands from it.",
        "网页只保存令牌的哈希。服务器响应仅为 ok 或错误；代理不得执行其中的命令。"),
    "SMART-тест диска": ("Disk SMART test", "磁盘 SMART 测试"),
    "SMART-тест дисков": ("Disk SMART tests", "磁盘 SMART 测试"),
    "Короткий тест всех дисков": ("Short test of all disks", "所有磁盘短测试"),
    "Длинный тест всех дисков": ("Long test of all disks", "所有磁盘长测试"),
    "Запустить короткий SMART-тест всех дисков? Данные не меняются, около 2 минут.": (
        "Run a short SMART test on all disks? Data is not changed, about 2 minutes.",
        "对所有磁盘运行短 SMART 测试？数据不会改变，约 2 分钟。"),
    "Запустить длинный SMART-тест всех дисков? Он может идти часами, NAS продолжает работать.": (
        "Run a long SMART test on all disks? It may take hours; the NAS keeps running.",
        "对所有磁盘运行长 SMART 测试？可能需要数小时，NAS 继续运行。"),
    "Диски не найдены: тест не отправлен.": (
        "No disks found: test not sent.", "未找到磁盘：测试未发送。"),
    "Запрос отправлен: {test} SMART-тест для дисков: {n}.": (
        "Request sent: {test} SMART test for {n} disk(s).", "请求已发送：{n} 块磁盘的 {test} SMART 测试。"),
    "Пропущено (запрос уже ждёт или не прошло 6 часов): {n}.": (
        "Skipped (request already pending or less than 6 hours passed): {n}.",
        "已跳过（请求已在等待或未满 6 小时）：{n}。"),
    "Ни один диск сейчас нельзя тестировать: запрос уже ждёт или не прошло 6 часов.": (
        "No disk can be tested right now: a request is pending or less than 6 hours passed.",
        "目前没有可测试的磁盘：请求已在等待或未满 6 小时。"),
    "отклонено: такого диска нет в пулах": ("rejected: no such disk in the pools", "已拒绝：池中没有此磁盘"),
    "отклонено: неверный формат запроса": ("rejected: invalid request format", "已拒绝：请求格式无效"),
    "Короткий": ("Short", "短"),
    "Длинный": ("Long", "长"),
    "Тест": ("Test", "测试"),
    "запрос отправлен": ("request sent", "请求已发送"),
    "через {d}": ("in {d}", "{d} 后"),
    "Короткий тест (~2 минуты) проверяет электронику и поверхность; длинный — всю поверхность (может идти часами). Данные не меняются, NAS продолжает работать. Запрос — только серийник диска и тип теста; не чаще раза в 6 часов на диск.": (
        "A short test (~2 minutes) checks the electronics and surface; a long one checks the whole surface (may take hours). Data is not changed and the NAS keeps running. The request contains only the disk serial and test type; at most once per 6 hours per disk.",
        "短测试（约 2 分钟）检查电子部件和表面；长测试检查整个表面（可能需要数小时）。数据不会改变，NAS 继续运行。请求仅包含磁盘序列号和测试类型；每块磁盘最多每 6 小时一次。"),
    "Запустить SMART-тест этого диска? Данные не меняются.": (
        "Run a SMART test on this disk? Data is not changed.",
        "对此磁盘运行 SMART 测试？数据不会改变。"),
    "Запустить длинный SMART-тест этого диска? Он может идти часами.": (
        "Run a long SMART test on this disk? It may take hours.",
        "对此磁盘运行长时间 SMART 测试？可能需要数小时。"),
    "Неизвестный диск: тест не отправлен.": (
        "Unknown disk: test not sent.", "未知磁盘：测试未发送。"),
    "Недопустимый тип теста.": ("Invalid test type.", "无效的测试类型。"),
    "Запрос для этого диска уже отправлен, хост его ещё не обработал.": (
        "A request for this disk was already sent and not processed by the host yet.",
        "此磁盘的请求已发送，主机尚未处理。"),
    "Тест для этого диска можно запускать не чаще раза в 6 часов. Подождите {d}.": (
        "A test for this disk can be started at most once every 6 hours. Wait {d}.",
        "此磁盘最多每 6 小时测试一次。请等待 {d}。"),
    "Запрос отправлен: {test} SMART-тест диска {disk}. Результат появится на этой странице после обработки на NAS.": (
        "Request sent: {test} SMART test of disk {disk}. The result will appear on this page after the NAS processes it.",
        "请求已发送：磁盘 {disk} 的 {test} SMART 测试。NAS 处理后会在此页面显示结果。"),
    "Сохранённая тема оканчивается на": (
        "The saved topic ends with", "已保存的主题结尾为"),
    "2. В приложении нажмите «+» и введите тему.": (
        "2. In the app tap “+” and enter the topic.",
        "2. 在应用中点击“+”并输入主题。"),
    "Имя темы — как пароль: кто его знает, тот видит сообщения. В интерфейсе показываются только последние 4 символа; полная тема хранится в файле настроек на хосте с правами 600.": (
        "The topic name is like a password: anyone who knows it sees the messages. The UI shows only the last 4 characters; the full topic is kept in the settings file on the host with mode 600.",
        "主题名如同密码：知道它的人就能看到消息。界面只显示最后 4 个字符；完整主题保存在主机上权限为 600 的设置文件中。"),
    "Токен сохранён (последние 4: {hint}), чат ещё не найден.": (
        "Token saved (last 4: {hint}), chat not found yet.",
        "令牌已保存（最后 4 位：{hint}），尚未找到聊天。"),
    "Неверный или уже использованный код настройки. Код печатает установщик (в демо — run.py --demo).": (
        "Wrong or already used setup code. The installer prints the code (in demo — run.py --demo).",
        "设置码错误或已使用。安装程序会打印该代码（演示模式下为 run.py --demo）。"),
    "Пароль изменён. Все сессии завершены, войдите заново.": (
        "Password changed. All sessions have been terminated; sign in again.",
        "密码已修改。所有会话已终止，请重新登录。"),
    "Доступ только из частных сетей (10/8, 172.16/12, 192.168/16).": (
        "Access is allowed only from private networks (10/8, 172.16/12, 192.168/16).",
        "仅允许从私有网络访问（10/8、172.16/12、192.168/16）。"),
    "Необязательно. Частный IPv4 (10.x, 172.16-31.x, 192.168.x). Веб к нему не подключается. Если IP указан, код сработает только с этого адреса: с другого веб ответит 403, а код останется действительным.": (
        "Optional. Private IPv4 (10.x, 172.16-31.x, 192.168.x). The web never connects to it. If an IP is set, the code only works from that address: from any other the web answers 403 and the code stays valid.",
        "可选。私有 IPv4（10.x、172.16-31.x、192.168.x）。网页不会连接它。如填写 IP，该代码仅在此地址有效：来自其他地址时返回 403，代码仍然有效。"),
    "Этот адрес сервера ntfy недопустим (loopback, link-local или сам CT).": (
        "This ntfy server address is not allowed (loopback, link-local or the CT itself).",
        "此 ntfy 服务器地址不允许（环回、链路本地或 CT 自身）。"),
    "Имя, которое хост сообщил о себе; отличается от названия в реестре.": (
        "The name the host reported about itself; it differs from the registry title.",
        "主机自报的名称；与登记名称不同。"),
    "сбой копии {what}: {status}": ("backup failure {what}: {status}", "备份失败 {what}：{status}"),
    "сбой копии {what} снят: следующий запуск успешен": (
        "backup failure {what} cleared: the next run succeeded", "备份失败 {what} 已解除：下一次运行成功"),
    "сбой копии {what} больше не показывается: прошло 48 часов": (
        "backup failure {what} no longer shown: 48 hours have passed", "备份失败 {what} 不再显示：已过 48 小时"),
}
