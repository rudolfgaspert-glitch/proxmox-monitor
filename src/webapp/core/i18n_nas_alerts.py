"""Переводы раздела «NAS»: уведомления (ntfy/Telegram)."""
from __future__ import annotations

CATALOG: dict[str, tuple[str, str]] = {
    'Уведомления': ('Notifications', '通知'),
    'Уведомления в телефон': ('Phone notifications', '手机通知'),
    'включены': ('on', '已开启'),
    'выключены': ('off', '已关闭'),
    'Выключено': ('Off', '关闭'),
    'Сообщение приходит, когда появляется проблема и когда она уходит. Если красная проблема не решена — напоминание раз в сутки. Проверка — каждые 5 минут, язык сообщений — как у страницы при сохранении.': (
        'You get a message when a problem appears and when it goes away. An unresolved red problem is repeated once a day. Checked every 5 minutes; messages use the page language at the time you save.',
        '出现问题和问题消失时都会收到消息。未解决的红色问题每天提醒一次。每 5 分钟检查一次，消息语言为保存时页面所用的语言。'),
    'Сейчас на «Обзоре» замечаний: {n} — они придут первым сообщением после включения.': (
        'There are {n} items on “Overview” right now — they will arrive as the first message after you turn this on.',
        '“概览”中当前有 {n} 条提示——开启后将作为第一条消息发送。'),
    'проще всего: без регистрации и ботов': ('easiest: no account, no bot', '最简单：无需注册和机器人'),
    '1. Установите приложение ntfy (Android / iPhone).': (
        '1. Install the ntfy app (Android / iPhone).',
        '1. 安装 ntfy 应用（Android / iPhone）。'),
    '2. В приложении нажмите «+» и введите тему:': (
        '2. In the app tap “+” and enter the topic:',
        '2. 在应用中点击“+”并输入主题：'),
    'Сервер:': ('Server:', '服务器：'),
    '3. Выберите здесь ntfy, сохраните и нажмите «Отправить тест».': (
        '3. Select ntfy here, save and press “Send test”.',
        '3. 在此选择 ntfy，保存后点击“发送测试”。'),
    'Или откройте в браузере:': ('Or open in a browser:', '或在浏览器中打开：'),
    'Имя темы — как пароль: кто его знает, тот видит сообщения. Сообщения проходят через сервер ntfy.sh.': (
        'The topic name works like a password: whoever knows it sees the messages. Messages go through the ntfy.sh server.',
        '主题名相当于密码：知道它的人就能看到消息。消息经由 ntfy.sh 服务器传递。'),
    'Свой сервер ntfy / новая тема': ('Own ntfy server / new topic', '自建 ntfy 服务器 / 新主题'),
    'Сменить тему (старая перестанет получать сообщения)': (
        'Change topic (the old one will stop receiving messages)',
        '更换主题（旧主题将不再收到消息）'),
    '1. В Telegram откройте @BotFather → /newbot → придумайте имя. Он пришлёт токен.': (
        '1. In Telegram open @BotFather → /newbot → choose a name. It will send you a token.',
        '1. 在 Telegram 中打开 @BotFather → /newbot → 起个名字。它会发给你一个令牌。'),
    '2. Вставьте токен сюда и сохраните:': ('2. Paste the token here and save:', '2. 将令牌粘贴到此处并保存：'),
    '3. Откройте своего бота, нажмите «Старт», затем здесь — «Найти чат».': (
        '3. Open your bot, press “Start”, then press “Find chat” here.',
        '3. 打开你的机器人，点击“开始”，然后在此点击“查找聊天”。'),
    'Чат: {name}': ('Chat: {name}', '聊天：{name}'),
    'Токен сохранён, чат ещё не найден.': ('Token saved, chat not found yet.', '令牌已保存，尚未找到聊天。'),
    'Присылать и жёлтые предупреждения (не только аварии)': (
        'Also send yellow warnings (not only failures)',
        '同时发送黄色警告（不只是故障）'),
    'Сохранить': ('Save', '保存'),
    'Отправить тест': ('Send test', '发送测试'),
    'Найти чат': ('Find chat', '查找聊天'),
    'Настройки сохранены.': ('Settings saved.', '设置已保存。'),
    'Адрес сервера ntfy должен начинаться с https://': (
        'The ntfy server address must start with https://',
        'ntfy 服务器地址必须以 https:// 开头'),
    'Это не похоже на токен бота. Он выглядит так: 123456789:AA…, его выдаёт @BotFather.': (
        'This does not look like a bot token. It looks like 123456789:AA… and comes from @BotFather.',
        '这看起来不像机器人令牌。令牌形如 123456789:AA…，由 @BotFather 提供。'),
    'Сначала вставьте токен бота и сохраните.': ('Paste the bot token and save first.', '请先粘贴机器人令牌并保存。'),
    'Бот пока не получил ни одного сообщения. Откройте его в Telegram, нажмите «Старт» и попробуйте снова.': (
        'The bot has not received any messages yet. Open it in Telegram, press “Start” and try again.',
        '机器人尚未收到任何消息。请在 Telegram 中打开它，点击“开始”后重试。'),
    'Чат найден: {name}. Теперь нажмите «Отправить тест».': (
        'Chat found: {name}. Now press “Send test”.',
        '已找到聊天：{name}。现在点击“发送测试”。'),
    'Тестовое сообщение отправлено — проверьте телефон.': (
        'Test message sent — check your phone.',
        '测试消息已发送——请查看手机。'),
    'Не удалось отправить: {error}': ('Could not send: {error}', '发送失败：{error}'),
    '✅ Тестовое сообщение: уведомления работают.': ('✅ Test message: notifications work.', '✅ 测试消息：通知正常工作。'),
    'Исправлено: {text}': ('Resolved: {text}', '已解决：{text}'),
    '(напоминание)': ('(reminder)', '（提醒）'),
}
