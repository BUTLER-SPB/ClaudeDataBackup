# Changelog

## v0.9.3 — fork BUTLER-SPB (2026-12-28)

- feat(macos): установщик с окном `ClaudeBackup.pkg` (`installer/mac/`): один файл для Apple Silicon и Intel, Python и библиотеки внутри, без интернета и пароля администратора
- fix(macos): `install.sh` берёт uv и Python с GitHub, а не с astral.sh, бросает зависшее соединение, собирает окружение заново и при неудаче возвращает прежнюю версию
- fix: rclone для Яндекс.Диска скачивается с GitHub, если основной сервер не отвечает
- ci: `.github/workflows/installers.yml` — те же проверки на macOS (Apple Silicon; на Intel — вручную); тесты Яндекс.Диска идут с настоящим rclone на Windows и macOS

## v0.9.2 — fork BUTLER-SPB (2026-12-28)

- feat(windows): `ClaudeBackup-Setup.exe` ставит без интернета — Python, библиотеки и программа лежат внутри (`installer/build.ps1`). Раньше установка зависала там, где серверы с пакетами не отвечают
- fix(windows): установка одной строкой берёт uv и Python с GitHub, а не с astral.sh, и бросает зависшее соединение через 20 секунд
- ci: установка и обновление проверяются с недоступными серверами

## v0.9.1 — fork BUTLER-SPB (2026-12-28)

- feat(windows): установщик с окном `ClaudeBackup-Setup.exe` (`installer/ClaudeBackup.iss`, Inno Setup): ставит и обновляет без командной строки, удаление — через «Приложения» Windows. Внутри тот же `scripts/install.ps1`
- feat(windows): установщик сам приносит всё нужное — свой uv и свой Python в папке программы, пакеты, WebView2 (если его нет) — и не опирается на то, что уже стоит на компьютере. Сбой сети — до трёх попыток, сертификаты антивируса/прокси поддерживаются. Окружение каждый раз собирается заново и проверяется запуском; если не вышло, возвращается прежняя версия
- fix(windows): установка без прав администратора падала («No virtual environment…»): Windows не пускала через ссылку на папку Python
- fix(windows): `install.ps1` закрывает открытую программу перед обновлением и удалением — раньше занятые файлы мешали
- ci: `.github/workflows/windows.yml` — на чистой Windows: тесты, сборка установщика, установка, обновление поверх открытой программы, удаление; по тегу `v*` — выпуск с `.exe`

## v0.9.0 — fork BUTLER-SPB (2026-12-28)

- feat: копия на Яндекс.Диске (`cloud.py`, rclone, официальный API) после каждого бэкапа: подключение в окне через вход в браузере, шифрование паролем, отправка только изменений, без удалений на Диске; ошибки (вход слетел, нет места, нет связи) видны в окне и истории
- feat: «Восстановить…» → «С Яндекс.Диска…»: скачать снимок любого подключённого компьютера и восстановить
- fix: окно claude.ai показывало служебную страницу с ошибкой «Invalid authorization», хотя бэкап шёл; теперь в нём пояснение. Если окно закрыть, бэкап сразу это замечает (раньше — 3 минуты ожидания и тысячи строк в журнале)
- feat(linux): установщик кладёт ярлык «Бэкап Claude» на рабочий стол
- tests: `tests/test_cloud.py` (настоящий rclone, вместо Диска — папка)

## v0.8.0 — fork BUTLER-SPB (2026-12-28)

- feat: снимок для восстановления (`snapshot.py`) — при каждом бэкапе в `<папка бэкапа>/restore/<компьютер>_<пользователь>/`: `~/.claude` (сессии с подагентами и выводом инструментов, память, скиллы, настройки), MCP-серверы, список сессий вкладки Code, задачи Cowork и рабочие папки Claude Desktop. Инкрементально, с SHA-256; входы, куки, токены и кэши не копируются
- feat: восстановление — кнопка «Восстановить…» и команда `claude-backup-restore`: сначала план, затем слияние без удаления и без замены более нового; перевод путей между компьютерами и ОС, перенос в текущий аккаунт, копии изменённых файлов, `cleanupPeriodDays`
- fix: продолженные (ответвлённые) сессии Claude Code терялись в копии для чтения: id брался из первой строки — от родительской сессии, и копии перезаписывали друг друга (на проверочном сервере 9 из 155). Теперь id берётся из имени файла; пропавшие добавятся при следующем бэкапе
- feat(linux): программа видит, запущен ли Claude Desktop (`/proc`)
- tests: `tests/test_snapshot.py`; тесты только для Windows пропускаются на других системах

## v0.7.1 — fork BUTLER-SPB (2026-12-11)

- feat(linux): окно проверки claude.ai в веб-версии — отдельный Google Chrome / Chromium (`chrome_window.py`), управление через `--remote-debugging-pipe` без открытых портов и сторонних библиотек. Окно свёрнуто и разворачивается только при проверке Cloudflare; запросы и файлы идут через него (тот же `browser_bridge`, что на Windows). Экран для службы systemd берётся у процесса рабочего стола пользователя
- если окно claude.ai открыть не удалось, в журнале бэкапа это видно

## v0.7.0 — fork BUTLER-SPB (2026-12-11)

- feat: Linux. Веб-интерфейс `claude-backup-web` (`app_server.py`): тот же `web/index.html` и класс `Api`, что у окна, но через локальный HTTP-сервер (127.0.0.1:8770, доступ по токену, события long-poll, просмотрщик `/viewer` и вложения `/files/`). Установщик `scripts/install-linux.sh`: окружение в `~/.local/share/ClaudeDataBackup`, служба пользователя systemd, пункт меню, команды `claude-backup-web` / `claude-backup-open`
- feat: ключ claude.ai из Claude Desktop для Linux: v10 (пароль `peanuts`) и v11 (пароль «Claude Safe Storage» из KWallet или Secret Service), PBKDF2-SHA1 1 итерация, AES-128-CBC. Сохранённый ключ — `~/.claude-data-backup/session.key` (0600) для ночного запуска
- feat: ежедневный бэкап на Linux через cron пользователя (`linux_task.py`)
- окно браузера claude.ai (browser_bridge) в веб-версии не используется; при отказе защиты подсказка говорит об этом прямо
- tests: `tests/test_linux_web.py`

## v0.6.5 — fork BUTLER-SPB (2026-12-11)

- fix: ручной бэкап снова шёл в claude.ai напрямую и получал отказ защиты, если до этого прошёл успешный бэкап через окно: признак «нужно окно» брался только из последней записи истории. Теперь окно запоминается после любого бэкапа через него (`claude_via_browser`), и смотрятся последние 20 записей
- feat: если ручной бэкап напрямую получил отказ защиты claude.ai, он сразу сам повторяется через окно claude.ai — второй раз нажимать «Сделать бэкап» не нужно
- tests: `tests/test_app_web.py` (повтор через окно, запоминание)

## v0.6.4 — fork BUTLER-SPB (2026-12-11)

- feat: файлы из чатов (PDF `document_pdf`, превью картинок `preview`) тоже скачиваются через окно браузера claude.ai, если оно открыто для бэкапа: защита claude.ai отвечала на прямое скачивание 403. Окно отдаёт файл в base64 (`binary=1` у моста, `api_fetcher.bridge_get`)
- fix: без окна (ночной бэкап) после трёх отказов защиты подряд скачивание файлов останавливается одной строкой в журнале, а не сотней ошибок; файлы не помечаются скачанными и будут скачаны при следующем ручном бэкапе
- tests: файлы через окно и остановка при отказах — `tests/test_browser_bridge.py`

## v0.6.3 — fork BUTLER-SPB (2026-12-11)

- feat: если защита claude.ai (Cloudflare) отвечает программе проверкой «Just a moment...» (403, `cf-mitigated: challenge`), ручной бэкап ходит в claude.ai через окно браузера «claude.ai — проверка» (`browser_bridge.py`). Окно скрыто; если Cloudflare показывает проверку, оно всплывает, и её проходит пользователь. Процесс бэкапа получает ответы через локальный мост `127.0.0.1` (случайный порт и токен, переменная `CDB_BROWSER_BRIDGE`, `ApiFetcher._send`). Ключ кладётся в сессионную куки окна и удаляется при закрытии
- окно включает этот путь после первого отказа защиты (в «Подготовке» или в бэкапе) и запоминает это (`config.json` → `claude_via_browser`)
- тексты: «Аккаунт» и «Сохранено частично» при отказе защиты подсказывают нажать «Сделать бэкап» и пройти проверку
- tests: `tests/test_browser_bridge.py`

## v0.6.2 — fork BUTLER-SPB (2026-12-11)

- fix: чаты claude.ai не скачивались, а программа писала «sessionKey invalid», хотя ключ был в порядке: так показывался любой сбой проверки — нет связи с claude.ai, 403 от защиты, отказ по региону, страница вместо JSON. Теперь причина определяется (`ApiError.kind`: `auth`, `network`, `blocked`, `region`, `bad_response`, `no_org`, `http`) и видна в окне («Аккаунт», «Сохранено частично», теги истории), в `history.jsonl` (`mode_a.kind`) и в журнале
- fix: при сбое связи или отказе защиты окно больше не предлагает перечитать ключ (это закрывало Claude Desktop и не помогало). Предложение остаётся только для `auth`
- fix: в журнал пишутся код ответа, `cf-mitigated`, `content-type` и начало тела ответа-ошибки, а при отсутствии связи — тип ошибки и прокси
- fix: сбой не по ключу в Mode A — статус `error` (итог «частично»), а не `skipped` с «sessionKey invalid»
- tests: `tests/test_api_errors.py`
- fix: установщик `scripts/install.ps1` падал с «Python 3.12 not found after install», если в пути профиля есть кириллица (`C:\Users\Администратор`): PowerShell читал путь от `uv python find` в кодировке консоли (cp866), а uv печатает UTF-8. Теперь вывод читается как UTF-8 и Python пишет в UTF-8 (`PYTHONUTF8=1`) — только в этой сессии PowerShell

## v0.6.1 — fork BUTLER-SPB (2026-11-24)

- fix: сессии Claude Code кладутся в бэкап обычной копией, а не hardlink. У hardlink одна запись файла с оригиналом, и если папка бэкапа в облаке (Яндекс.Диск, OneDrive), облако превращает в плейсхолдер и оригинал в `~/.claude/projects` — Claude Desktop не открывает сессию («looks like a link or a placeholder, not a regular file»). Копия обновляется, только если сессия изменилась (размер и время), пишется через временный файл и `os.replace`; старые hardlink в бэкапе заменяются копиями
- fix: перед Mode C исходные сессии проверяются (reparse point или больше одного имени) и пересоздаются обычными файлами с тем же временем изменения; файлы, изменённые за последние 10 минут, откладываются до следующего прогона. Итог — в журнале и в `stats.mode_c.guard`
- fix: ночной бэкап падал с `MemoryError` при сборке `index.html`: весь JSON (сотни МБ) собирался одной строкой. Теперь JSON пишется по одному элементу прямо в поток base64; пик памяти на бэкапе 244 чатов — ~620 МБ вместо ~2 ГБ
- fix: сбой сборки `index.html` больше не превращает прогон в ошибку: бэкап уже сохранён, прежний `index.html` остаётся, итог — «частично», причина в журнале и в `history.jsonl` (`viewer`)
- tests: `tests/test_session_copy.py`, новые проверки в `tests/test_html_stream.py`

## v0.6.0 — fork BUTLER-SPB (2026-11-23)

- feat(macOS): установщик одной строкой `scripts/install.sh` (`curl | bash`, без sudo): uv + Python 3.12, стандартный venv в `~/Library/Application Support/ClaudeDataBackup`, `Claude Backup.app` в `~/Applications`, `--uninstall`, `--source-dir`
- feat(macOS): расписание через launchd (`mac_task.py`, LaunchAgent `com.butler.claudebackup`); общий выбор механизма — `task_backend.py`
- feat(macOS): ключ из Связки ключей без закрытия Claude; явная ошибка «нет доступа» (`KeychainAccessError`), таймаут запроса 120 с; окно объясняет запрос заранее и не повторяет его в фоне после отказа
- feat(macOS): процессы Claude Desktop через `ps` (только `Claude*.app` текущего пользователя), имя и иконка приложения в Dock/меню
- fix: Cookies всегда читаются копией (и на macOS — без «database is locked»)
- fix: PBKDF2 для куки macOS — явно HMAC-SHA1 (в pycryptodome вызов без хэша устаревает)
- fix: `index.html` писался одной строкой с копиями на каждую замену — `MemoryError` на больших бэкапах, и файл оставался обнулённым. Теперь данные пишутся потоком во временный файл и атомарно подменяют старый
- fix: повторный запрос `/organizations` сразу после проверки ключа получал 403 и превращался в «нет организаций» с итогом «успешно». Список берётся из проверки, на 403 — одна пауза и повтор, ошибка Mode A даёт «частично»
- tests: `tests/test_macos.py`, `tests/test_html_stream.py`

## v0.5.0 — fork BUTLER-SPB (2026-11-23)

- feat: новое окно на HTML (`app_web.py` + `web/index.html`, pywebview): статус, цифры, источники, настройки, история-лента вместо таблиц; светлая/тёмная тема; модальные подтверждения; автопроверка источников при открытии. `app_ru.py` остаётся запасным окном
- fix: чёрное окно консоли — venv, созданный `uv venv`, содержит консольный `pythonw.exe`; установщик создаёт окружение через `python -m venv` (старое пересоздаётся), ярлык и задача запускают оконные лаунчеры `claude-backup.exe` / `claude-backup-run.exe`
- fix: зависание «Читаю ключ…» — чтение ключа вынесено в отдельный процесс (сторожевой таймер 75 с, ожидание окна 90 с, перезапуск Claude из окна, если его нет); процессы Desktop завершаются через WinAPI TerminateProcess с ожиданием выхода вместо taskkill; шаги пишутся в журнал `[read-key]`
- feat: своя иконка окна и группа на панели задач (AppUserModelID)
- tests: `tests/test_app_web.py`

## v0.5.0-dev — fork BUTLER-SPB (2026-11-23)

- feat: окно «Бэкап Claude» на русском (`app_ru.py`): подготовка, папка, расписание, история бэкапов; первый запуск всё делает сам
- feat: установщик одной строкой `scripts/install.ps1` (`irm … | iex`, без админа, ярлыки, обновление повторным запуском, `-Uninstall`)
- feat: автопоиск профиля Claude Desktop — `%APPDATA%\Claude`, MSIX `Packages\…\LocalCache`, новый MSIX `Claude-Data\claude_<id>`, `--user-data-dir` запущенного процесса (WinAPI, без PowerShell); выбранный профиль сохраняется в `config.json`
- feat: сохранённый sessionKey (DPAPI CurrentUser) — ночной бэкап работает при открытом Claude, который блокирует Cookies; «Закрыть Claude и прочитать ключ» с повторным запуском (MSIX через AppsFolder)
- feat: `history.jsonl` — история прогонов (вручную / по расписанию / консоль)
- feat: `win_task.py` + `scheduled_run.py` — задача Планировщика через pythonw без консоли
- feat: `CLAUDE_CONFIG_DIR` для сессий Claude Code
- fix: Mode C переписывал все сессии на каждом прогоне (поиск файла по префиксу id вместо суффикса); путь проекта в manifest через `safe_name`; `00_index.md` копит строки между прогонами
- fix: `setup-win.ps1` сохранён с BOM — Windows PowerShell 5.1 ломался на кириллице
- tests: `tests/test_simple_app.py`

## v0.4.1 — fork BUTLER-SPB (2026-11-23)

- fix: инкрементальный Mode A больше не подставляет устаревшую копию из `_raw/mode_a` для обновлённых чатов
- feat: обход всех организаций с capability `chat` (раньше только `orgs[0]`)
- feat: пагинация `chat_conversations` (limit/offset, дедуп, fallback на запрос без параметров)
- feat: бэкап знаний проектов → `project-knowledge/<org>/<project>/` (INSTRUCTIONS.md, docs/, project.json)
- feat: `CLAUDE_SESSION_KEY` — ручной sessionKey
- fix: cookie — SHA256(host_key)-префикс снимается по версии Cookies DB (>=24) с проверкой хэша; явная ошибка для v20
- feat: `scripts/setup-win.ps1` (uv + Планировщик задач без админа), `README_RU.md`
- tests: `tests/test_fork.py`
- Python 3.13 разрешён

## v0.4.0 (2026-05-28)

### Agent-Driven Backup（Agent 可调用的 CLI 模式）
- **三个新子命令**：`capabilities`（工具能力自描述）、`list`（本地内容发现）、`status`（备份状态查询）
- **`--json` 全局 flag**：所有命令和子命令支持机器可读 JSON 输出，Agent 可靠解析
- **标准化退出码**：0=成功、1=运行时错误、2=参数无效、3=认证失败、4=部分成功
- **`AGENTS.md`**（new）：Agent 自描述文档，Agent 读了就能完整理解工具并开始工作
- **`ClaudeDataBackupCLI.spec`**（new）：Console-only PyInstaller spec，供 Agent 调用的 CLI 二进制
- 子命令通过 pre-scan `sys.argv[1]` 路由，不改现有 argparse 结构，完全向后兼容

### 使用场景
用户装完 DMG → 对 Claude Code 说"我装了个备份工具" → Agent 自动发现内容、执行备份、展示结果，全程不需要打开 GUI

### i18n
- zh.json / en.json 各新增约 25 个 key（`cli.*`、`agent.*`、`exit.*`）

## v0.3.0 (2026-05-18)

### 自动备份调度引擎
- **`scheduler.py`** (new)：跨平台核心，ScheduleConfig / TimeTrigger / ConditionTriggers dataclass
- `evaluate_schedule(trigger_reason)` 统一评估：time / claude_start / claude_close / system_wake / manual
- Compound logic：`min_interval_minutes` 对所有触发类型生效（manual 除外）
- 时间触发：periodic（每 N 分钟）/ daily / weekly / monthly
- 条件触发：Claude Desktop 启动/关闭/系统唤醒
- `schedule.json` 存储在备份目录下（与备份数据绑定，跨机器可移动）

### macOS 执行层
- **`scheduler_mac.py`** (new)：launchd plist 管理，数组 ProgramArguments（不经过 /bin/sh）
- **`autobackup_daemon.py`** (new)：常驻守护进程，内部定时器 + Claude 进程轮询 + 状态文件
- **`run_daemon.py`** (new)：入口脚本，launchd 直接调用（不依赖 `-m`）
- macOS 菜单栏图标：PyObjC NSStatusBar "CB" + 菜单（立即备份/打开设置/退出）
- 系统通知：osascript display notification

### Windows 执行层
- **`scheduler_win.py`** (new)：HKCU\Run 注册表键实现登录自启（不需要管理员权限）
- `_find_real_python()` 跳过 PyInstaller bootloader，找真实 Python（pythonw.exe 优先）
- daemon 复用 `autobackup_daemon.py`（headless 模式，Win 端无 PyObjC）
- `_pid_exists()` Windows 用 `ctypes.OpenProcess`（`os.kill` 不可靠）
- 通知：log fallback（预留 winrt toast 接口）

### Bug 修复（Windows 端验证）
- `schtasks /Create /SC ONLOGON` 在 Win11 需管理员 → 改用 HKCU\Run 注册表
- PyInstaller bootloader 重启 daemon 会重复打开 GUI → `_find_real_python()` 跳过 bootloader
- `run_daemon.py` 打包后路径失效 → 改用 `python -c "import ..."` 启动
- daemon 黑色控制台窗口 → 优先使用 `pythonw.exe`
- `signal.signal(SIGTERM)` 非主线程崩溃 → 添加线程检查

### 动态 User-Agent 检测
- **`paths.py`**：`detect_claude_desktop_info()` + `get_user_agent()`
  - Mac：Info.plist + mmap 扫 Electron Framework → Chrome 版本
  - Win：pywin32 GetFileVersionInfo + PowerShell + Get-AppxPackage 兜底
  - Electron 30–41 → Chrome 映射表
- **`api_fetcher.py`** / **`file_extractor.py`**：硬编码 UA → 动态调用

### GUI
- 自动备份卡片：checkbox 触发器（定时 + 关闭 Claude）+ H+M 时间选择器
- daemon 状态：⟳ 正在启动 / ● 运行中 / ○ 已停止 / ✗ 启动失败
- 首次备份 gate：未备份过时禁用自动备份 checkbox
- 窗口 580×860，日志区 14 行高度
- 启动时自动拉起 daemon（安全延迟 + 分阶段检查）

### 数据模型变更
- `TimeTrigger.interval_hours` → `interval_minutes` (default 1440)
- `ScheduleConfig.min_interval_hours` → `min_interval_minutes` (default 1)
- `from_dict()` 向后兼容旧的 `interval_hours` 字段

### CLI
- `--schedule install / uninstall / status` 子命令

### 兼容性验证
- Claude Desktop 0.14.2 → 1.7196.0：Cookie v10、Cache v5、API 端点全部兼容
- Claude Code 2.1.114 → 2.1.143：JSONL schema 不变
- Windows 全功能验证：Mode A 22 条 + Mode B 3 条 + Mode C 9 条，CLI schedule 全部正常
- Mac 回归验证：smoke test 8/8，Mode B 40 条 + Mode C 54 session 正常

---

## v0.2.0 (2026-05-07)

### 中英双语 i18n
- 自定义轻量 i18n 模块，238 条翻译 key
- 系统语言自动检测（macOS AppleLocale / Windows LCID）
- 语言偏好持久化到备份目录
- GUI 右下角中/英切换按钮
- HTML 查看器 JS I18N 动态翻译

### GUI 滚动架构重构
- macOS Tk/Cocoa Canvas 控件不响应触控板事件
- 去滚动容器，用固定布局 + CTkTextbox（原生触控板滚动）
- CC 项目列表用 CTkTextbox + 文本勾选标记（☑/☐）
- 按钮颜色统一 Apple 蓝（#007AFF / #0A84FF）

### Bug 修复
- `cookies.py` `UnboundLocalError`：`for _ in target` 遮蔽 i18n `_`
- `main.py` `NameError: backup_dir`：Mode C 使用未定义变量
- i18n 启动日志：`init_language()` 移到 `setup_logging()` 之前

---

## v0.1.0 (2026-05-04)

### 首次发布
- 三模式备份：Mode A（在线 API）/ Mode B（缓存挖掘）/ Mode C（Claude Code 日志）
- 增量备份 + 一次性导出
- Mac (.app/.dmg) + Windows (.exe) 双平台
- HTML 聊天记录查看器（内嵌 MarkedLite，仿聊天 UI，滚动导航条）
- 文件附件提取（文本附件 + 缓存图片 + API 下载）
- 日志系统（`_FlushFileHandler`，crash 不丢数据）
- 系统代理自动检测（Win 注册表 + macOS networksetup + 环境变量）
- Manifest 文件存在性校验
- safe_name 字节截断（NAS/SMB 兼容，255 字节限制）
