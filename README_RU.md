# ClaudeDataBackup — форк BUTLER-SPB (Windows, macOS, Linux)

Форк [morningcraft/ClaudeDataBackup](https://github.com/morningcraft/ClaudeDataBackup): локальный бэкап чатов claude.ai, кеша Claude Desktop и сессий Claude Code.

## Установка на macOS (одна строка)

Открыть «Терминал» (Программы → Утилиты) и вставить:

```bash
curl -fsSL https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/main/scripts/install.sh | bash
```

Без sudo. Скрипт ставит uv и Python 3.12 в профиль пользователя, приложение — в `~/Library/Application Support/ClaudeDataBackup`, создаёт **Claude Backup** в `~/Applications` (видно в Launchpad и Spotlight) и открывает окно. Повторный запуск обновляет приложение. Удаление: `curl -fsSL …/install.sh | bash -s -- --uninstall` (бэкапы остаются).

Отличия от Windows:

| | macOS |
|---|---|
| Ключ claude.ai | Claude закрывать не нужно: куки читаются копией, а ключ шифрования macOS выдаёт из Связки ключей («Claude Safe Storage»). При первом подключении macOS спросит пароль — нажмите **«Разрешить всегда»**, иначе запрос будет появляться при каждом бэкапе, в том числе ночном. Ключ приложением не сохраняется |
| Расписание | LaunchAgent `~/Library/LaunchAgents/com.butler.claudebackup.plist` (launchd, без sudo). Если Mac спал — запуск после пробуждения; если был выключен — в следующий раз по расписанию |
| Профиль Desktop | `~/Library/Application Support/Claude` (и другие `Claude*` там же), запущенный процесс находится через `ps` |
| Папка по умолчанию | `~/Documents/ClaudeDataBackup`. Если «Документы» синхронизируются с iCloud, лучше выбрать другую папку: просмотрщик `index.html` весит сотни МБ |

## Установка на Linux (одна строка, веб-интерфейс)

```bash
curl -fsSL https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/main/scripts/install-linux.sh | bash
```

Права root не нужны. Ставит uv и Python 3.12 в профиль пользователя, приложение — в `~/.local/share/ClaudeDataBackup`, запускает веб-интерфейс как службу пользователя systemd (`claude-backup-web.service`, только `127.0.0.1:8770`) и печатает ссылку с токеном доступа. Тот же интерфейс, что окно на Windows/macOS, открывается в браузере; в меню приложений появляется «Бэкап Claude». Повторный запуск обновляет приложение. Удаление: `curl -fsSL …/install-linux.sh | bash -s -- --uninstall` (бэкапы остаются).

| | Linux |
|---|---|
| Интерфейс | Браузер: `claude-backup-web` (ссылку с токеном напечатает; `--print-url` — только ссылка). Первый вход по ссылке с `?token=…` ставит куки, дальше токен не нужен. Токен — `~/.claude-data-backup/web_token` (0600). Сервер слушает только `127.0.0.1`; `--host` — на свой риск: в просмотрщике все чаты |
| Ключ claude.ai | Из куки Claude Desktop для Linux (`~/.config/Claude`): пароль «Claude Safe Storage» — из KWallet (KDE, папка «Claude Keys») или GNOME Keyring (`secret-tool`). Claude закрывать не нужно. Прочитанный ключ сохраняется в `~/.claude-data-backup/session.key` (0600): у cron нет доступа к хранилищу паролей. Без Desktop — `CLAUDE_SESSION_KEY` |
| Расписание | cron пользователя (строка с пометкой `# ClaudeDataBackup (BUTLER-SPB)`, остальной crontab не трогается). Пропущенный при выключенном компьютере запуск не выполняется |
| Папка | Меняется вводом полного пути (окна выбора папки на сервере нет) |
| Защита claude.ai | Как на Windows: если claude.ai не пускает программу напрямую, при ручном бэкапе открывается окно Google Chrome / Chromium с claude.ai (отдельный профиль `~/.claude-data-backup/chrome-profile`, ваш обычный Chrome не затрагивается). Окно свёрнуто и разворачивается, только если claude.ai просит проверку «я не робот» — её проходите вы, дальше бэкап идёт сам. Нужен Chrome и рабочий стол (в т.ч. RDP) этого пользователя; служба находит экран сама. Свой путь к браузеру — `CDB_CHROME`. Без Chrome или без экрана чаты claude.ai не сохраняются, Claude Code — сохраняется. Ночной запуск (cron) окна не открывает |

## Установка на Windows (одна строка)

Открыть PowerShell (Пуск → «PowerShell») и вставить:

```powershell
irm https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/main/scripts/install.ps1 | iex
```

Права администратора не нужны. Скрипт ставит uv и Python 3.12 в профиль пользователя, приложение — в `%LOCALAPPDATA%\ClaudeDataBackup` (окружение создаётся стандартным `python -m venv`, чтобы не было окна консоли), создаёт ярлык **Claude Backup** в меню Пуск и на рабочем столе и открывает окно. Повторный запуск той же строки обновляет приложение; бэкапы и настройки сохраняются.

Удаление: `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/main/scripts/install.ps1))) -Uninstall` (бэкапы остаются).

## Восстановление со всеми сессиями

Каждый бэкап обновляет снимок `<папка бэкапа>/restore/<компьютер>_<пользователь>/` — файлы Claude в том виде, в каком их ждёт сам Claude. Копируются только изменения; удалённое в Claude остаётся в снимке.

**На новом компьютере:** установить Claude Desktop, войти в аккаунт и полностью закрыть его → установить «Бэкап Claude» → «Восстановить…» → «Другая папка…» → папка бэкапа. Сначала показывается, что изменится. То же из терминала Linux:

```bash
claude-backup-restore /путь/к/бэкапу
```

Без `--apply` команда только показывает план. Ещё ключи: `--map "D:\work=/home/user/work"` — папка проектов теперь в другом месте, `--code-only` — без списка сессий Desktop (Claude можно не закрывать), `--machine` — если в папке снимки нескольких компьютеров. В Windows и macOS то же делает `python -m claude_data_backup.snapshot` из окружения программы.

| | |
|---|---|
| Возвращается | Сессии Claude Code с подагентами и выводом инструментов, память проектов, скиллы, агенты, команды, `CLAUDE.md`, настройки, MCP-серверы; список сессий вкладки Code (названия, архив, группы), задачи Cowork, рабочие папки Claude Desktop |
| Не копируется | Входы в аккаунты, куки, токены и пароли MCP (вместо них `<введите заново>`), кэши, плагины (Claude скачает сам), сами папки проектов |
| Чаты claude.ai | Хранятся на серверах Anthropic и видны после входа в тот же аккаунт. В другой аккаунт загрузить их как чаты нельзя; копия для чтения — «Открыть чаты» |
| Безопасность данных | Ничего не удаляется. Сессия заменяется, только если здесь её укороченная копия; настройки лишь дополняются. Прежние версии — `~/.claude-data-backup/pre-restore/<время>/` |
| Другой компьютер | Пути (`cwd`, имена папок проектов) переводятся автоматически: другой пользователь, Windows ↔ macOS ↔ Linux. Другой аккаунт — сессии появятся в списке текущего |
| 30 дней | Claude Code при запуске стирает сессии старше 30 дней. При восстановлении ставится `cleanupPeriodDays: 3650`, если своего значения нет |

Снимок занимает столько же, сколько `~/.claude/projects`. Отключить: `"snapshot": false` в `~/.claude-data-backup/config.json`. В снимке переписка целиком — в ней могут встретиться пароли, которые вы сами писали в чат.

### Окно «Бэкап Claude»

Окно на HTML (pywebview: Edge WebView2 в Windows, WebKit в macOS), светлая и тёмная тема по системе. Если WebView недоступен, открывается запасное окно на customtkinter (`app_ru.py`).

| Блок | Что делает |
|---|---|
| Статус | «Всё сохранено» / «Сохранено частично» / «Давно не было бэкапа», кнопки «Сделать бэкап» и «Открыть чаты», ход бэкапа с подробностями |
| Цифры | Чатов claude.ai, сессий Claude Code, время следующего бэкапа |
| Что сохраняется | Claude Desktop, чаты claude.ai (аккаунт и организации), Claude Code; проверка идёт сама при открытии (если прошлой больше 6 ч) |
| Настройки | Папка для бэкапов; кнопка «Восстановить…» (см. ниже); переключатель ежедневного бэкапа и время (Планировщик Windows, без админа; пропущенный запуск — при включении ПК) |
| История | Последние прогоны: когда, как запущен, результат, сколько нового |

При **первом запуске** всё делается само: проверка → (подключение claude.ai) → ежедневное расписание на 03:30 → первый бэкап. Сотруднику нужно только один раз согласиться закрыть Claude Desktop на несколько секунд (см. ниже).

### Почему просит закрыть Claude Desktop

Запущенный Claude Desktop держит файл с ключом входа (Cookies) с монопольной блокировкой — прочитать его можно только пока Claude закрыт. Кнопка «Подключить» закрывает Claude Desktop (только его процессы; Claude Code в терминале не трогается), читает ключ и сразу открывает Claude снова. Это делает отдельный процесс со сторожевым таймером (75 с), а окно ждёт его не больше 90 с и при необходимости само запускает Claude обратно; каждый шаг пишется в журнал с меткой `[read-key]`.

Прочитанный ключ хранится в `%USERPROFILE%\.claude-data-backup\session.dpapi`, зашифрованным Windows DPAPI: расшифровать его может только этот пользователь на этом ПК (так же Windows защищает сами куки Claude). Ночной бэкап пользуется этим ключом, даже если Claude открыт; когда Claude закрыт, ключ каждый раз обновляется из куки. Если ключ устарел (выход из аккаунта), «Подготовка» покажет ошибку в строке «Аккаунт» и снова предложит прочитать ключ.

### Проверка claude.ai «Подтвердите, что вы человек»

claude.ai закрыт защитой Cloudflare. Прямые запросы программы она иногда (на некоторых ПК — почти всегда) встречает страницей проверки «Just a moment...» (HTTP 403, `cf-mitigated: challenge`). В «Подготовке» это видно как «Защита claude.ai не пускает программу напрямую», в истории — тег «отказ защиты claude.ai». Ключ при этом в порядке, перечитывать его не нужно.

Если ручной бэкап («Сделать бэкап») получил такой отказ, он сразу сам повторяется через окно браузера, и дальше ручные бэкапы ходят в claude.ai только через отдельное окно браузера «claude.ai — проверка» (тот же WebView2, что и само окно). Обычно оно остаётся скрытым. Если Cloudflare показывает проверку, окно всплывает поверх остальных: пройдите её (галочка «Я не робот»), и бэкап продолжится сам; ждём до 10 минут. Ключ кладётся в куки этого окна только на время бэкапа и удаляется при закрытии. Процесс бэкапа получает ответы через локальный мост `127.0.0.1` со случайным портом и токеном (`browser_bridge.py`, переменная `CDB_BROWSER_BRIDGE`).

Через это же окно скачиваются файлы из чатов (PDF и картинки). Ночной бэкап идёт без окна, поэтому при отказе защиты чаты и файлы claude.ai в нём не сохраняются (Claude Code сохраняется): после трёх отказов подряд файлы откладываются до следующего ручного бэкапа. Окно предложит нажать «Сделать бэкап» и пройти проверку.

### Где Claude Desktop хранит данные (автопоиск)

| Вариант установки | Профиль |
|---|---|
| Классический установщик | `%APPDATA%\Claude` |
| Microsoft Store / MSIX, старые сборки | `%LOCALAPPDATA%\Packages\Claude_*\LocalCache\Roaming\Claude` |
| MSIX, новые сборки | `%LOCALAPPDATA%\Claude-Data\claude_<id>` (передаётся через `--user-data-dir`) |
| Прочие сборки | `%LOCALAPPDATA%\Claude*`, `%APPDATA%\Claude*` |

Порядок выбора: профиль запущенного Claude Desktop → сохранённый «Подготовкой» (`desktop_profile_dir` в `config.json`) → профиль с самым свежим файлом Cookies. Сессии Claude Code: `CLAUDE_CONFIG_DIR\projects`, иначе `%USERPROFILE%\.claude\projects`.

## Что изменено в форке

| Что | Зачем |
|---|---|
| Окно «Бэкап Claude» (`app_ru.py`) + установщик одной строкой (`scripts/install.ps1`) | Сотрудник ставит и пользуется без консоли и настроек |
| Автопоиск профиля Claude Desktop, включая новый MSIX-путь `Claude-Data` | Upstream искал только `%APPDATA%\Claude` и `Packages\…\LocalCache` — на новых сборках Desktop Mode A/B не работали |
| Сохранённый ключ (DPAPI) + перезапуск Claude для чтения куки | Запущенный Desktop блокирует Cookies (WinError 32) |
| История прогонов `history.jsonl` в папке бэкапа | Видно, что бэкапы реально делаются (и ночные тоже) |
| Задача Планировщика запускает `pythonw -m claude_data_backup.scheduled_run` | Без мигающей консоли, лог — `logs\scheduled-last.log` |
| Mode C: неизменённые сессии больше не переписываются каждый раз; `00_index.md` копит строки между прогонами | Upstream искал файл по префиксу id, а файлы называются `дата__заголовок__id.md` |
| Mode C: jsonl сессий в бэкап — копией, не hardlink; перед бэкапом сессии-ссылки и облачные плейсхолдеры в `~/.claude/projects` чинятся сами | Hardlink в облачную папку (Яндекс.Диск, OneDrive) делал плейсхолдером и оригинал — Claude Desktop переставал открывать сессию |
| Инкрементальный режим перекачивает изменённые чаты | В upstream обновлённый чат брался из старой копии `_raw/mode_a/*.json`, и продолжаемые диалоги в бэкапе не обновлялись |
| Обход **всех** организаций с чатами | Upstream брал только `orgs[0]`, поэтому при Team + личном аккаунте часть чатов терялась |
| Пагинация `chat_conversations` (limit/offset + дедуп + fallback) | На больших аккаунтах полный список может не прийти одним запросом |
| Бэкап знаний проектов: `project-knowledge/<org>/<project>/INSTRUCTIONS.md`, `docs/*`, `project.json` | Upstream сохранял только метаданные проектов |
| `CLAUDE_SESSION_KEY` | Ручной sessionKey, если расшифровка cookie Desktop не работает или нужен другой аккаунт |
| Корректная расшифровка cookie: SHA256(host_key)-префикс по версии БД ≥24 с проверкой хэша, явная ошибка для v20 | Upstream резал 32 байта вслепую |

## Установка для разработки

```powershell
cd $env:USERPROFILE\src
git clone https://github.com/BUTLER-SPB/ClaudeDataBackup.git
cd ClaudeDataBackup
pwsh -File scripts\setup-win.ps1 -BackupDir "$env:USERPROFILE\ClaudeBackup" -ScheduleDaily -At 03:30
```

Проверить установщик на локальной копии без пуша: `powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -SourceDir . -NoLaunch`. Другая ветка с GitHub: `$env:CDB_REF = "имя-ветки"` перед `irm … | iex`.

## Использование из консоли

```powershell
$cli = "$env:LOCALAPPDATA\ClaudeDataBackup\venv\Scripts\claude-data-backup.exe"
& $cli list                      # что найдено (без сети)
& $cli --incremental             # бэкап (первый раз — полный)
& $cli --incremental --mode a    # только claude.ai
& $cli status --json             # состояние
& "$env:LOCALAPPDATA\ClaudeDataBackup\venv\Scripts\python.exe" -m claude_data_backup.prepare   # «Подготовка» в JSON
```

Если cookie не расшифровывается: возьми `sessionKey` в браузере (DevTools → Application → Cookies → claude.ai) и запусти так:

```powershell
$env:CLAUDE_SESSION_KEY = "sk-ant-sid..."
& $cli --incremental --mode a
Remove-Item Env:CLAUDE_SESSION_KEY
```

sessionKey даёт полный доступ к аккаунту: не сохраняй его в файлах и истории.

## Структура бэкапа

```
ClaudeBackup/
├── index.html                    # офлайн-просмотрщик с поиском
├── history.jsonl                 # история прогонов (для окна приложения)
├── manifest.json                 # состояние инкрементального бэкапа
├── desktop-conversations/        # чаты claude.ai (md + json), по проектам
├── project-knowledge/<org>/<project>/  # инструкции и документы проектов
├── claude-code/                  # сессии Claude Code
└── _raw/mode_a/                  # сырые JSON из API
```

Логи и настройки: `%USERPROFILE%\.claude-data-backup\` (`config.json`, `session.dpapi`, `logs\app.log`, `logs\scheduled-last.log`).
