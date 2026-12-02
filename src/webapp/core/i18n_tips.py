"""Переводы подсказок при наведении, меню пользователя, тем и уведомлений хостов.
Ключ — русская строка, значение — (en, zh)."""
from __future__ import annotations

CATALOG: dict[str, tuple[str, str]] = {
    # меню и темы
    'Меню': ('Menu', '菜单'),
    'Вы вошли как': ('Signed in as', '当前登录'),
    'Тема': ('Theme', '主题'),
    'Как в системе': ('System', '跟随系统'),
    'Светлая': ('Light', '浅色'),
    'Тёмная': ('Dark', '深色'),
    'Уведомления': ('Notifications', '通知'),

    # вкладки карточки
    'Главное о хосте: нагрузка, память, что требует внимания, сколько выделено гостям, CPU за сутки.': (
        'Host at a glance: load, memory, what needs attention, guest allocation, CPU for the day.',
        '主机概况：负载、内存、需要关注的问题、分配给虚拟机的资源、全天 CPU。'),
    'Хранилища Proxmox: сколько занято. Жёлтый — от 80%, красный — от 90%.': (
        'Proxmox storage usage. Yellow from 80%, red from 90%.', 'Proxmox 存储占用。80% 起黄色，90% 起红色。'),
    'Последняя резервная копия (vzdump) каждого гостя. Копия старше 7 дней — «старая».': (
        'Latest backup (vzdump) of each guest. A backup older than 7 days is "old".',
        '每台虚拟机的最近一次备份（vzdump）。超过 7 天为“过旧”。'),
    'Снимки гостей: список, создание и удаление снимков, сделанных монитором.': (
        'Guest snapshots: list, create, and delete snapshots made by the monitor.',
        '虚拟机快照：列表、创建以及删除由监控创建的快照。'),
    'Сетевые порты и bond: есть ли линк и на какой скорости. Здесь же срок сертификата веб-интерфейса.': (
        'Network ports and bonds: link and speed. Also the web UI certificate expiry.',
        '网络端口和 bond：是否连接及速率。另含 Web 界面证书有效期。'),
    'Режим обслуживания: на время работ тревоги хоста не красят дерево и не уходят в уведомления.': (
        'Maintenance mode: during work, host alerts do not color the tree and are not sent.',
        '维护模式：维护期间主机报警不会改变树的颜色，也不会发送通知。'),
    'Нагрузка гостя сейчас, графики за сутки и последняя резервная копия.': (
        'Current guest load, charts for the day and the latest backup.', '虚拟机当前负载、全天图表和最近一次备份。'),
    'Снимки этого гостя: создать новый или удалить сделанный монитором.': (
        'Snapshots of this guest: create one or delete one made by the monitor.', '此虚拟机的快照：新建，或删除由监控创建的快照。'),

    # карточка хоста
    'На этом хосте работает веб монитора. Если он выключится, пропадут и страница, и уведомления — на этот случай есть сигнал «монитор жив».': (
        'The monitor web runs on this host. If it goes down, both the page and notifications stop; that is what the "monitor alive" signal is for.',
        '监控网页运行在此主机上。它一旦关机，页面和通知都会中断——“监控存活”信号就是为此准备的。'),
    'Тревоги хоста не красят дерево и не уходят в уведомления. Выключить — вкладка «Обслуживание».': (
        'Host alerts do not color the tree and are not sent. Turn off on the "Maintenance" tab.',
        '主机报警不改变树的颜色，也不发送通知。在“维护”标签页关闭。'),
    'Когда хост последний раз прислал данные. Если новых нет дольше 3 минут, объект станет серым.': (
        'When the host last sent data. With no new data for over 3 minutes the item turns gray.',
        '主机最近一次发送数据的时间。超过 3 分钟没有新数据，对象会变灰。'),
    'Итог проверок хоста. «В норме» — ни одного флага; иначе флаги рядом, они же в «Требует внимания».': (
        'Result of the host checks. "OK" means no flags; otherwise the flags are shown next to it and under "Needs attention".',
        '主机检查结果。“正常”表示没有标记；否则标记显示在旁边，并列在“需要关注”中。'),
    'Загрузка процессора хоста сейчас, % от всех потоков. Ниже — модель процессора и средняя нагрузка (load average).': (
        'Current host CPU usage, % of all threads. Below: CPU model and load average.',
        '主机当前 CPU 占用（占全部线程的百分比）。下方为 CPU 型号和平均负载。'),
    'Занято / всего на хосте. Сюда входит кэш ZFS (ARC): он освобождается, когда память нужна гостям.': (
        'Used / total on the host. Includes the ZFS cache (ARC), which is released when guests need memory.',
        '主机已用 / 总内存。包含 ZFS 缓存（ARC），虚拟机需要内存时会释放。'),
    'Сколько времени хост работает без перезагрузки.': ('How long the host has been running since the last reboot.', '主机自上次重启以来的运行时间。'),
    'Температура процессора по датчику ядра (coretemp или k10temp). «Плата» — датчик материнской платы, если он есть.': (
        'CPU temperature from the kernel sensor (coretemp or k10temp). "Board" is the motherboard sensor, if present.',
        '内核传感器（coretemp 或 k10temp）读取的 CPU 温度。“主板”为主板传感器（如有）。'),
    'Ошибки памяти по планкам. CE — исправленные: единичные не страшны, рост — повод присмотреться к планке. UE — неисправимые: планку менять.': (
        'Memory errors per module. CE are corrected: a few are harmless, growth means watch the module. UE are uncorrectable: replace the module.',
        '各内存条的错误。CE 为已纠正：偶发无妨，持续增长需关注该内存条。UE 为不可纠正：需更换内存条。'),
    'Службы systemd на хосте, которые завершились с ошибкой. Подробности: systemctl status и имя службы.': (
        'systemd services on the host that failed. Details: systemctl status plus the service name.',
        '主机上失败的 systemd 服务。详情：systemctl status 加服务名。'),
    'Ядру не хватило памяти, и оно убило процесс.': ('The kernel ran out of memory and killed a process.', '内核内存不足，杀死了一个进程。'),
    'Аппаратная ошибка процессора или памяти (Machine Check).': ('Hardware error of the CPU or memory (Machine Check).', 'CPU 或内存硬件错误（Machine Check）。'),
    'Процесс завис дольше 2 минут — обычно ждёт медленный или зависший диск.': (
        'A process hung for over 2 minutes, usually waiting on a slow or stuck disk.', '进程挂起超过 2 分钟，通常是在等待缓慢或卡住的磁盘。'),

    # карточка гостя
    'Загрузка в процентах одного ядра: 100% — одно ядро занято целиком, 200% — два.': (
        'Load as a percentage of one core: 100% is one full core, 200% is two.', '以单核百分比表示的负载：100% 为占满一个核，200% 为两个。'),
    'Реально занято гостем (без кэша файлов, который ядро может освободить) / выделено в настройках Proxmox.': (
        'Actually used by the guest (without file cache the kernel can free) / allocated in Proxmox settings.',
        '虚拟机实际占用（不含内核可释放的文件缓存）/ Proxmox 设置中分配的内存。'),
    'ВМ: отвечает ли qemu-guest-agent внутри. Без агента копия идёт без «заморозки» файлов. LXC: отвечает ли сам контейнер.': (
        'VM: whether qemu-guest-agent inside responds. Without it, backups run without freezing the filesystem. LXC: whether the container itself responds.',
        '虚拟机：内部的 qemu-guest-agent 是否响应。没有代理时备份不会冻结文件系统。LXC：容器本身是否响应。'),
    'Последняя копия vzdump этого гостя. Копия старше 7 дней — «старая».': (
        'Latest vzdump backup of this guest. Older than 7 days is "old".', '此虚拟机最近一次 vzdump 备份。超过 7 天为“过旧”。'),

    # вкладки хоста
    'Все флаги этого хоста и его гостей. Клик по флагу открывает вкладку с подробностями.': (
        'All flags of this host and its guests. Click a flag to open the tab with details.', '此主机及其虚拟机的所有标记。点击标记打开详情标签页。'),
    'Сколько ресурсов отдано гостям в настройках Proxmox (а не сколько они реально тратят).': (
        'How much is allocated to guests in Proxmox settings (not how much they actually use).', 'Proxmox 设置中分配给虚拟机的资源（而非实际使用量）。'),
    'Сумма vCPU гостей против потоков хоста. 2:1–4:1 обычно нормально: гости редко грузят все ядра разом.': (
        'Total guest vCPUs vs host threads. 2:1–4:1 is usually fine: guests rarely load all cores at once.',
        '虚拟机 vCPU 总数与主机线程数之比。2:1–4:1 通常没问题：虚拟机很少同时占满所有核心。'),
    'Сумма лимитов памяти гостей против памяти хоста. Больше 100% — если все гости разом займут свой лимит, хосту не хватит памяти.': (
        'Total guest memory limits vs host memory. Over 100%: if all guests reach their limit at once, the host runs out of memory.',
        '虚拟机内存上限总和与主机内存之比。超过 100%：若所有虚拟机同时用满上限，主机内存将不足。'),
    'Хранилища из настроек Proxmox. Жёлтый — от 80%, красный — от 90%. «Не активно» — сейчас недоступно (например, отключена сетевая папка).': (
        'Storage from Proxmox settings. Yellow from 80%, red from 90%. "Inactive" means currently unavailable (e.g. a network share is disconnected).',
        'Proxmox 设置中的存储。80% 起黄色，90% 起红色。“未激活”表示当前不可用（例如网络共享已断开）。'),
    'Последняя копия vzdump каждого гостя по журналу задач Proxmox. Расписание задаётся в Proxmox: Datacenter → Backup.': (
        'Latest vzdump backup of each guest from the Proxmox task log. The schedule is set in Proxmox: Datacenter → Backup.',
        '根据 Proxmox 任务日志显示每台虚拟机最近一次 vzdump 备份。计划在 Proxmox 中设置：Datacenter → Backup。'),
    'Последней копии больше 7 дней.': ('The latest backup is older than 7 days.', '最近一次备份已超过 7 天。'),
    'Гостя нет ни в одном включённом задании копирования. Так задумано, поэтому тревоги нет.': (
        'The guest is not in any enabled backup job. This is intended, so there is no alert.', '此虚拟机不在任何已启用的备份任务中。这是有意为之，因此不报警。'),
    'Гость входит в задание копирования, но копии в журнале задач нет.': (
        'The guest is in a backup job, but there is no backup in the task log.', '此虚拟机在备份任务中，但任务日志里没有备份。'),
    'Снимок — состояние гостя на момент времени, к которому можно откатиться. Это не резервная копия: он лежит на том же диске.': (
        'A snapshot is the guest state at a point in time you can roll back to. It is not a backup: it lives on the same disk.',
        '快照是虚拟机在某一时刻的状态，可回滚到该状态。它不是备份：与数据在同一块磁盘上。'),
    'Снимок сделан не монитором. Удалить его отсюда нельзя — только в Proxmox.': (
        'This snapshot was not made by the monitor. It can only be deleted in Proxmox.', '此快照不是由监控创建的，只能在 Proxmox 中删除。'),
    'Впишите имя снимка — это защита от случайного клика. Хост удалит снимок при следующей отправке данных.': (
        'Type the snapshot name to guard against an accidental click. The host deletes it on its next data delivery.',
        '输入快照名称，防止误点。主机会在下次发送数据时删除该快照。'),
    'Задание уходит хосту в ответ на его следующую отправку данных. Не больше 6 операций со снимками в час на хост.': (
        'The task reaches the host in reply to its next data delivery. At most 6 snapshot operations per hour per host.',
        '任务会在主机下次发送数据时下发。每台主机每小时最多 6 次快照操作。'),
    'Физические порты и bond хоста. Жёлтая скорость — меньше 1 Гбит/с: проверьте кабель и порт коммутатора.': (
        'Physical ports and bonds of the host. Yellow speed means under 1 Gbit/s: check the cable and switch port.',
        '主机的物理端口和 bond。黄色速率表示低于 1 Gbit/s：请检查网线和交换机端口。'),
    'Сертификат HTTPS веб-интерфейса Proxmox (порт 8006). Жёлтый — меньше 14 дней, красный — меньше 3.': (
        'HTTPS certificate of the Proxmox web UI (port 8006). Yellow under 14 days, red under 3.',
        'Proxmox Web 界面（端口 8006）的 HTTPS 证书。少于 14 天黄色，少于 3 天红色。'),
    'Включить обслуживание на {h} ч. Потом оно выключится само.': (
        'Turn on maintenance for {h} h. It turns off by itself afterwards.', '开启维护 {h} 小时，之后自动关闭。'),

    'Сколько гость работает с последнего запуска (по главному процессу ВМ или init контейнера).': (
        'How long the guest has been running since its last start (from the VM main process or the container init).',
        '虚拟机自上次启动以来的运行时间（依据虚拟机主进程或容器 init 进程）。'),

    # неподключённый раздел
    'NAS не подключён: при установке на хосте не найден ZFS-пул. Сейчас поддерживается NAS на ZFS прямо на хосте Proxmox; отдельные NAS (QNAP, Synology, TrueNAS) — пока нет.': (
        'NAS is not connected: no ZFS pool was found on the host during installation. Supported now: NAS on ZFS directly on the Proxmox host; separate NAS boxes (QNAP, Synology, TrueNAS) are not yet.',
        '未连接 NAS：安装时主机上未发现 ZFS 池。目前支持直接位于 Proxmox 主机上的 ZFS NAS；独立 NAS（QNAP、Synology、TrueNAS）暂不支持。'),
    'Хосты не подключены. Добавить: установщик на хосте Proxmox.': (
        'No hosts are connected. To add one, run the installer on a Proxmox host.', '尚未连接主机。添加方法：在 Proxmox 主机上运行安装程序。'),

    # удаление ручных снимков
    'Снимок сделан не монитором (вручную в Proxmox или скриптом). Удалить можно и его — с вводом точного имени.': (
        'This snapshot was not made by the monitor (manually in Proxmox or by a script). It can be deleted too, by typing its exact name.',
        '此快照不是由监控创建的（在 Proxmox 中手动或由脚本创建）。也可以删除——需输入准确名称。'),
    'Создание и удаление снимков на этом хосте выключено. Включить: на хосте запустить установщик с флагом --allow-snapshots. Удаление — только с вводом точного имени снимка.': (
        'Creating and deleting snapshots is off on this host. To enable, run the installer on the host with --allow-snapshots. Deleting requires typing the exact snapshot name.',
        '此主机已关闭快照的创建和删除。启用方法：在主机上用 --allow-snapshots 参数运行安装程序。删除时需输入准确的快照名称。'),
    'Снимок vzdump ставит идущая резервная копия — его удалять нельзя.': (
        'The vzdump snapshot belongs to a running backup and cannot be deleted.', 'vzdump 快照属于正在进行的备份，不能删除。'),
    'Такого снимка у гостя нет (возможно, уже удалён).': (
        'The guest has no such snapshot (it may already be deleted).', '该虚拟机没有此快照（可能已被删除）。'),

    # уведомления хостов
    'Канал один на весь монитор: те же настройки видны в разделах «Хосты» и «NAS».': (
        'One channel for the whole monitor: the same settings appear in both "Hosts" and "NAS".',
        '整个监控共用一个通道：“主机”和“NAS”分区显示的是同一套设置。'),
    'События хостов': ('Host events', '主机事件'),
    'Красные аварии (диск, память, ZFS, OOM и т. п.) приходят всегда, когда уведомления включены. Ниже — разовые события. Хост в режиме обслуживания молчит.': (
        'Red failures (disk, memory, ZFS, OOM, etc.) are always sent when notifications are on. Below are one-off events. A host in maintenance stays silent.',
        '开启通知后，红色故障（磁盘、内存、ZFS、OOM 等）总会发送。下面是一次性事件。处于维护模式的主机不发送。'),
    'Красная тревога, если хост молчит дольше 15 минут; когда он вернётся — сообщение «исправлено».': (
        'A red alert if the host is silent for over 15 minutes; a "resolved" message when it returns.',
        '主机超过 15 分钟无数据时发送红色报警；恢复后发送“已解决”消息。'),
    'Хост пропал: нет данных дольше 15 минут': ('Host lost: no data for over 15 minutes', '主机失联：超过 15 分钟无数据'),
    'Монитор видит, что uptime хоста стал меньше прошлого. Плановую перезагрузку можно заглушить режимом обслуживания.': (
        'The monitor sees the host uptime drop below the previous value. Silence planned reboots with maintenance mode.',
        '监控发现主机运行时间比上次小。计划内的重启可用维护模式静音。'),
    'Хост перезагрузился': ('Host rebooted', '主机已重启'),
    'Гость сменил состояние или его главный процесс запущен заново. После перезагрузки самого хоста эти сообщения не дублируются.': (
        'The guest changed state or its main process was started again. Not repeated after a reboot of the host itself.',
        '虚拟机状态发生变化，或其主进程被重新启动。主机本身重启后不会重复发送。'),
    'Гость (CT/ВМ) остановлен, запущен или перезапущен': ('Guest (CT/VM) stopped, started or restarted', '虚拟机（CT/VM）已停止、启动或重启'),
    'Хост {host} перезагрузился: работает {d}.': ('Host {host} rebooted: up for {d}.', '主机 {host} 已重启：已运行 {d}。'),
    'Гость {g} остановлен.': ('Guest {g} stopped.', '虚拟机 {g} 已停止。'),
    'Гость {g} запущен.': ('Guest {g} started.', '虚拟机 {g} 已启动。'),
    'Гость {g} перезапущен.': ('Guest {g} restarted.', '虚拟机 {g} 已重启。'),
    'Нет данных от хоста {host}': ('No data from host {host}', '主机 {host} 无数据'),
    # внешние NAS по SNMP
    'Внешние NAS': ('External NAS', '外部 NAS'),
    'Подключить внешний NAS': ('Connect external NAS', '连接外部 NAS'),
    'NAS не подключён: на хосте не найден ZFS-пул и не добавлен внешний NAS. Отдельный NAS (Synology, QNAP или любой с SNMP) подключается в меню ☰ → «Подключить внешний NAS».': (
        'NAS is not connected: no ZFS pool on the host and no external NAS added. A separate NAS (Synology, QNAP or any with SNMP) is connected via menu ☰ → “Connect external NAS”.',
        '未连接 NAS：主机上没有 ZFS 池，也未添加外部 NAS。独立 NAS（Synology、QNAP 或任何支持 SNMP 的设备）可在菜单 ☰ →「连接外部 NAS」中添加。'),
    'Добавить NAS по SNMP': ('Add NAS via SNMP', '通过 SNMP 添加 NAS'),
    'Ключ (имя файла данных)': ('Key (data file name)', '标识（数据文件名）'),
    'Адрес (только частная сеть)': ('Address (private network only)', '地址（仅限私有网络）'),
    'Профиль': ('Profile', '配置类型'),
    'Внимание: SNMPv2c передаёт community открытым текстом — любой в сети может перехватить. Используйте SNMPv3 (authPriv), если NAS это поддерживает.': (
        'Warning: SNMPv2c sends the community in plain text — anyone on the network can capture it. Use SNMPv3 (authPriv) if the NAS supports it.',
        '注意：SNMPv2c 以明文传输 community，网络中任何人都可截获。如 NAS 支持，请使用 SNMPv3（authPriv）。'),
    'Добавить NAS': ('Add NAS', '添加 NAS'),
    'Секреты хранятся в отдельном файле 0600 и в интерфейсе не показываются.': (
        'Secrets are stored in a separate 0600 file and never shown in the interface.', '密钥保存在单独的 0600 文件中，界面中不会显示。'),
    'Внешних NAS пока нет': ('No external NAS yet', '暂无外部 NAS'),
    'Добавьте NAS по SNMP сверху — данные появятся после первого запуска сборщика (таймер proxmox-monitor-snmp.timer, раз в 5 минут).': (
        'Add a NAS via SNMP above — data appears after the first collector run (proxmox-monitor-snmp.timer, every 5 minutes).',
        '请在上方通过 SNMP 添加 NAS——采集器首次运行后显示数据（proxmox-monitor-snmp.timer，每 5 分钟）。'),
    'Удалить NAS {key}? Введите его ключ для подтверждения.': ('Delete NAS {key}? Type its key to confirm.', '删除 NAS {key}？请输入其标识以确认。'),
    'NAS не отвечает по SNMP. Последняя попытка: {t}.': ('NAS does not answer SNMP. Last attempt: {t}.', 'NAS 未响应 SNMP。最后一次尝试：{t}。'),
    'Прошивка': ('Firmware', '固件'),
    'Обновлено': ('Updated', '更新于'),
    'Температуры': ('Temperatures', '温度'),
    'Вентиляторы': ('Fans', '风扇'),
    'отказ': ('failed', '故障'),
    'норма': ('normal', '正常'),
    'Слот': ('Slot', '槽位'),
    'Темп.': ('Temp.', '温度'),
    'Тома': ('Volumes', '卷'),
    'ГБ': ('GB', 'GB'),
    'Секрет в конфиге: {hint}': ('Secret in config: {hint}', '配置中的密钥：{hint}'),
    'NAS не отвечает по SNMP': ('NAS does not answer SNMP', 'NAS 未响应 SNMP'),
    'NAS сообщает о сбое системы': ('NAS reports a system failure', 'NAS 报告系统故障'),
    'Отказ вентилятора': ('Fan failure', '风扇故障'),
    'Диск сообщает об отказе': ('Disk reports failure', '磁盘报告故障'),
    'RAID том отказал': ('RAID volume failed', 'RAID 卷故障'),
    'Высокая температура': ('High temperature', '温度过高'),
    'Том заполнен на 90%+': ('Volume 90%+ full', '卷已用 90% 以上'),
    'Диск в состоянии warn': ('Disk in warning state', '磁盘处于警告状态'),
    'RAID том degraded': ('RAID volume degraded', 'RAID 卷降级'),
    'Том заполнен на 80%+': ('Volume 80%+ full', '卷已用 80% 以上'),
    'SNMPv2c без шифрования': ('SNMPv2c without encryption', 'SNMPv2c 未加密'),
    'Внешний NAS {key} давно не присылал данные ({age}).': ('External NAS {key} has not sent data for a while ({age}).', '外部 NAS {key} 长时间未发送数据（{age}）。'),
    'Внешний NAS {key} ({host}) не отвечает по SNMP.': ('External NAS {key} ({host}) does not answer SNMP.', '外部 NAS {key}（{host}）未响应 SNMP。'),
    'Внешний NAS {key}: {flag}.': ('External NAS {key}: {flag}.', '外部 NAS {key}：{flag}。'),
    'Ключ NAS: только [a-z0-9-]{1,32}.': ('NAS key: only [a-z0-9-]{1,32}.', 'NAS 标识：仅限 [a-z0-9-]{1,32}。'),
    'Адрес NAS должен быть из частной сети (10/8, 172.16/12, 192.168/16).': ('NAS address must be in a private network (10/8, 172.16/12, 192.168/16).', 'NAS 地址必须属于私有网络（10/8、172.16/12、192.168/16）。'),
    'Профиль: synology, qnap или generic.': ('Profile: synology, qnap or generic.', '配置类型：synology、qnap 或 generic。'),
    'NAS с ключом «{key}» уже добавлен.': ('A NAS with key “{key}” already exists.', '标识为“{key}”的 NAS 已存在。'),
    'Community для SNMPv2c: 1–128 печатных символов без пробелов.': ('SNMPv2c community: 1–128 printable characters, no spaces.', 'SNMPv2c community：1–128 个可打印字符，不含空格。'),
    'SNMPv3 user: латиница, цифры, . _ - (до 64).': ('SNMPv3 user: latin letters, digits, . _ - (up to 64).', 'SNMPv3 用户：拉丁字母、数字、. _ -（最多 64）。'),
    'auth_proto: SHA или SHA-256.': ('auth_proto: SHA or SHA-256.', 'auth_proto：SHA 或 SHA-256。'),
    'priv_proto: только AES.': ('priv_proto: AES only.', 'priv_proto：仅限 AES。'),
    'Ключи auth и priv: 8–128 печатных символов без пробелов.': ('auth and priv keys: 8–128 printable characters, no spaces.', 'auth 和 priv 密钥：8–128 个可打印字符，不含空格。'),
    'Не удалось записать конфиг NAS.': ('Could not write NAS config.', '无法写入 NAS 配置。'),
    'Не удалось записать файл секретов.': ('Could not write secrets file.', '无法写入密钥文件。'),
    'NAS добавлен.': ('NAS added.', 'NAS 已添加。'),
    'Ключ не совпал — NAS не удалён.': ('Key did not match — NAS not deleted.', '标识不匹配——NAS 未删除。'),
    'Такого NAS нет в конфиге.': ('No such NAS in config.', '配置中没有该 NAS。'),
    'NAS удалён.': ('NAS deleted.', 'NAS 已删除。'),

    # журнал действий, уведомления безопасности, HTTPS
    'Журнал действий': ('Action log', '操作日志'),
    'Каждая запись хранит хеш предыдущей. Изменённая, вставленная или удалённая строка разрывает цепочку.': (
        'Each entry stores the hash of the previous one. An edited, inserted or deleted line breaks the chain.',
        '每条记录都保存上一条的哈希。修改、插入或删除任何一行都会使链条断裂。'),
    'Цепочка записей цела: {n} шт.': ('Entry chain is intact: {n} entries.', '记录链完整：{n} 条。'),
    'Журнал изменён вручную: цепочка разорвана на строке {n} из {total}. Копия всех записей есть в журнале systemd CT (journalctl -u proxmox-monitor-web | grep AUDIT).': (
        'The log was edited by hand: the chain breaks at line {n} of {total}. A copy of every entry is in the CT systemd journal (journalctl -u proxmox-monitor-web | grep AUDIT).',
        '日志被手动修改：链条在第 {n} 行（共 {total} 行）断裂。所有记录的副本在 CT 的 systemd 日志中（journalctl -u proxmox-monitor-web | grep AUDIT）。'),
    'Последние 300 действий: входы, смена пароля, снимки, настройки, NAS, привязка хостов. Пароли, токены и ключи не записываются.': (
        'Last 300 actions: logins, password changes, snapshots, settings, NAS, host binding. Passwords, tokens and keys are never logged.',
        '最近 300 项操作：登录、修改密码、快照、设置、NAS、主机绑定。密码、令牌和密钥不会被记录。'),
    'Время': ('Time', '时间'), 'Кто': ('Who', '用户'), 'Адрес': ('Address', '地址'),
    'Действие': ('Action', '操作'), 'Подробности': ('Details', '详情'),
    'новый адрес': ('new address', '新地址'), 'Записей пока нет.': ('No entries yet.', '暂无记录。'),
    'Вход': ('Login', '登录'), 'Неверный пароль': ('Wrong password', '密码错误'),
    'Вход заблокирован': ('Login locked', '登录已锁定'), 'Выход': ('Logout', '退出'),
    'Первая настройка пароля': ('Initial password setup', '首次设置密码'),
    'Смена пароля': ('Password change', '修改密码'), 'Смена пароля отклонена': ('Password change refused', '修改密码被拒绝'),
    'Снимок гостя': ('Guest snapshot', '虚拟机快照'), 'Режим обслуживания': ('Maintenance mode', '维护模式'),
    'Настройки уведомлений': ('Notification settings', '通知设置'), 'Тест уведомлений': ('Notification test', '通知测试'),
    'Поиск чата Telegram': ('Telegram chat lookup', '查找 Telegram 聊天'),
    'Код привязки хоста': ('Host bind code', '主机绑定码'), 'Отмена привязки хоста': ('Host bind cancelled', '取消主机绑定'),
    'Добавлен внешний NAS': ('External NAS added', '已添加外部 NAS'), 'Удалён внешний NAS': ('External NAS deleted', '已删除外部 NAS'),
    'SMART-тест диска': ('Disk SMART test', '磁盘 SMART 测试'), 'SMART-тест всех дисков': ('SMART test of all disks', '所有磁盘 SMART 测试'),
    'Хост привязан по коду': ('Host bound by code', '主机已通过代码绑定'),
    '🔐 Proxmox Monitor: безопасность': ('🔐 Proxmox Monitor: security', '🔐 Proxmox Monitor：安全'),
    'Вход пользователя {user} с нового адреса {ip}.': ('User {user} logged in from a new address {ip}.', '用户 {user} 从新地址 {ip} 登录。'),
    'Вход заблокирован: {n} неверных паролей подряд с адреса {ip} (имя «{user}»).': (
        'Login locked: {n} wrong passwords in a row from {ip} (name “{user}”).', '登录已锁定：来自 {ip} 连续 {n} 次密码错误（用户名“{user}”）。'),
    'Задан пароль первого входа, пользователь {user}, адрес {ip}.': ('Initial password set, user {user}, address {ip}.', '已设置首次登录密码，用户 {user}，地址 {ip}。'),
    'Пароль изменён (адрес {ip}). Все сессии завершены.': ('Password changed (address {ip}). All sessions ended.', '密码已修改（地址 {ip}）。所有会话已结束。'),
    'Удаление снимка {name} (хост {host}, гость {vmid}), адрес {ip}.': ('Snapshot {name} deletion (host {host}, guest {vmid}), address {ip}.', '删除快照 {name}（主机 {host}，虚拟机 {vmid}），地址 {ip}。'),
    '{what}: {detail}, адрес {ip}.': ('{what}: {detail}, address {ip}.', '{what}：{detail}，地址 {ip}。'),
    'Изменены настройки уведомлений: {what}, адрес {ip}.': ('Notification settings changed: {what}, address {ip}.', '通知设置已更改：{what}，地址 {ip}。'),
    'Вход с нового адреса, блокировка входа, смена пароля, удаление снимка или NAS, привязка хоста, изменение этих настроек. Всё это записано и в журнале действий (меню ☰).': (
        'Login from a new address, login lock, password change, snapshot or NAS deletion, host binding, changes to these settings. All of it is also in the action log (menu ☰).',
        '从新地址登录、登录锁定、修改密码、删除快照或 NAS、绑定主机、更改这些设置。这些也都记录在操作日志中（菜单 ☰）。'),
    'События безопасности: входы, смена пароля, удаления': ('Security events: logins, password changes, deletions', '安全事件：登录、修改密码、删除'),
    'На хосте (root), установщиком': ('On the host (root), with the installer', '在主机上（root），使用安装程序'),
    'Вручную (свой агент)': ('Manually (your own agent)', '手动（自定义代理）'),
    '--fp — отпечаток сертификата этого веба: агент проверит его и не отправит токен другому серверу.': (
        '--fp is the fingerprint of this web’s certificate: the agent checks it and will not send the token to another server.',
        '--fp 是此网页证书的指纹：代理会核对它，不会把令牌发送给其他服务器。'),
}
