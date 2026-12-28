#!/bin/bash
# ClaudeDataBackup (BUTLER-SPB fork) — установка на Linux одной строкой, без sudo.
#
#   curl -fsSL https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/main/scripts/install-linux.sh | bash
#
# Что делает:
#   1. ставит uv (менеджер Python) в профиль пользователя, если его нет;
#   2. скачивает приложение с GitHub в ~/.local/share/ClaudeDataBackup;
#   3. создаёт отдельное окружение Python 3.12 и ставит приложение;
#   4. запускает веб-интерфейс как службу пользователя systemd (127.0.0.1:8770),
#      добавляет «Бэкап Claude» в меню приложений и команду claude-backup-web;
#   5. печатает ссылку на веб-интерфейс (с токеном доступа).
# Ежедневный бэкап (cron) включается в веб-интерфейсе при первом открытии.
# Повторный запуск той же строки обновляет приложение; бэкапы и настройки сохраняются.
#
# Параметры (через `bash -s --` при запуске из curl):
#   --ref <ветка>       другая ветка (по умолчанию main; также CDB_REF)
#   --source-dir <dir>  поставить из локальной копии (для проверки без GitHub)
#   --port <порт>       порт веб-интерфейса (по умолчанию 8770)
#   --no-service        не ставить службу systemd (запускать claude-backup-web вручную)
#   --no-launch         не открывать браузер после установки
#   --uninstall         удалить приложение, службу и ежедневную задачу (бэкапы остаются)
set -euo pipefail

main() {
REF="${CDB_REF:-main}"
REPO="${CDB_REPO:-BUTLER-SPB/ClaudeDataBackup}"
SOURCE_DIR=""
PORT="${CDB_WEB_PORT:-8770}"
NO_SERVICE=0
NO_LAUNCH=0
UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) REF="$2"; shift 2 ;;
    --source-dir) SOURCE_DIR="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --no-service) NO_SERVICE=1; shift ;;
    --no-launch) NO_LAUNCH=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    *) echo "Неизвестный параметр: $1" >&2; exit 2 ;;
  esac
done

step() { printf '\033[36m[ClaudeBackup]\033[0m %s\n' "$*"; }
die()  { printf '\033[31m[ClaudeBackup] %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Linux" ] || die "Этот установщик — для Linux. macOS: scripts/install.sh, Windows: scripts/install.ps1"

BASE="${XDG_DATA_HOME:-$HOME/.local/share}/ClaudeDataBackup"
APP_DIR="$BASE/app"
VENV="$BASE/venv"
PY="$VENV/bin/python3"
BIN="$HOME/.local/bin"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="claude-backup-web.service"
DESKTOP="${XDG_DATA_HOME:-$HOME/.local/share}/applications/claude-backup.desktop"
# Ярлык на рабочем столе — если рабочий стол есть (на сервере без графики папки нет)
DESK_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESK_DIR" ] || DESK_DIR="$HOME/Desktop"
SHORTCUT="$DESK_DIR/claude-backup.desktop"

has_systemd_user() { command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1; }

if [ "$UNINSTALL" = 1 ]; then
  if has_systemd_user; then
    systemctl --user disable --now "$UNIT" 2>/dev/null || true
  fi
  rm -f "$UNIT_DIR/$UNIT"
  has_systemd_user && systemctl --user daemon-reload 2>/dev/null || true
  [ -x "$PY" ] && "$PY" -c 'from claude_data_backup import linux_task; linux_task.remove()' 2>/dev/null || true
  rm -f "$BIN/claude-backup-web" "$BIN/claude-backup-open" "$BIN/claude-backup-restore" "$DESKTOP" "$SHORTCUT"
  rm -rf "$BASE"
  step "Удалено. Бэкапы и настройки (~/.claude-data-backup) сохранены."
  exit 0
fi

# 1. uv
UV="$(command -v uv || true)"
[ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ] && UV="$HOME/.local/bin/uv"
if [ -z "$UV" ]; then
  step "Ставлю uv (в профиль пользователя, astral.sh)…"
  curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
  UV="$HOME/.local/bin/uv"
  [ -x "$UV" ] || die "uv не установился. См. https://docs.astral.sh/uv/"
fi

# 2. Исходники
mkdir -p "$BASE"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/src-copy"
if [ -n "$SOURCE_DIR" ]; then
  step "Копирую исходники из $SOURCE_DIR…"
  cp -R "$SOURCE_DIR/pyproject.toml" "$SOURCE_DIR/README.md" "$SOURCE_DIR/src" "$TMP/src-copy/"
else
  step "Скачиваю $REPO ($REF)…"
  curl -fsSL "https://codeload.github.com/$REPO/tar.gz/refs/heads/$REF" \
    | tar -xz -C "$TMP/src-copy" --strip-components=1
fi
[ -f "$TMP/src-copy/pyproject.toml" ] || die "Архив без pyproject.toml"
rm -rf "$APP_DIR"
mv "$TMP/src-copy" "$APP_DIR"

# 3. Окружение Python
if [ ! -x "$PY" ]; then
  step "Создаю окружение Python 3.12…"
  rm -rf "$VENV"
  "$UV" python install 3.12
  BASE_PY="$("$UV" python find 3.12)"
  [ -x "$BASE_PY" ] || die "Python 3.12 не найден после установки"
  "$BASE_PY" -m venv --without-pip "$VENV"
fi
step "Ставлю приложение…"
"$UV" pip install --python "$PY" --reinstall-package claude-data-backup "$APP_DIR"

# 4. Команды, меню приложений, служба
mkdir -p "$BIN"
cat > "$BIN/claude-backup-web" <<EOF
#!/bin/sh
# Бэкап Claude — веб-интерфейс (ссылку с токеном печатает при запуске)
export PYTHONUTF8=1
exec "$PY" -m claude_data_backup.app_server --port "$PORT" "\$@"
EOF
cat > "$BIN/claude-backup-open" <<EOF
#!/bin/sh
# Открыть веб-интерфейс в браузере (ссылка с токеном не хранится в ярлыке)
URL="\$("$PY" -m claude_data_backup.app_server --port "$PORT" --print-url)"
exec xdg-open "\$URL"
EOF
cat > "$BIN/claude-backup-restore" <<EOF
#!/bin/sh
# Восстановить Claude из снимка (без --apply — только показать план)
export PYTHONUTF8=1
exec "$PY" -m claude_data_backup.snapshot "\$@"
EOF
chmod +x "$BIN/claude-backup-web" "$BIN/claude-backup-open" "$BIN/claude-backup-restore"

mkdir -p "$(dirname "$DESKTOP")"
ICON="$("$PY" -c 'import claude_data_backup, pathlib; print(pathlib.Path(claude_data_backup.__file__).with_name("app-icon.ico"))')"
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=Бэкап Claude
Comment=Бэкап чатов claude.ai и сессий Claude Code
Exec=$BIN/claude-backup-open
Icon=$ICON
Terminal=false
Categories=Utility;
EOF
# xdg-user-dir без настроек возвращает сам $HOME — туда ярлык не кладём
if [ -d "$DESK_DIR" ] && [ "${DESK_DIR%/}" != "${HOME%/}" ]; then
  install -m 755 "$DESKTOP" "$SHORTCUT" || step "Ярлык на рабочий стол положить не удалось — программа есть в меню приложений."
  # GNOME запускает ярлык только с пометкой «доверенный»; в KDE хватает права на запуск
  command -v gio >/dev/null && gio set "$SHORTCUT" metadata::trusted true 2>/dev/null || true
fi

URL="$("$PY" -m claude_data_backup.app_server --port "$PORT" --print-url)"
SERVICE_OK=0
if [ "$NO_SERVICE" = 0 ] && has_systemd_user; then
  step "Запускаю веб-интерфейс как службу пользователя ($UNIT)…"
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT_DIR/$UNIT" <<EOF
[Unit]
Description=Бэкап Claude — веб-интерфейс (127.0.0.1:$PORT)

[Service]
Environment=PYTHONUTF8=1
ExecStart=$PY -m claude_data_backup.app_server --port $PORT
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable "$UNIT" >/dev/null 2>&1 || true
  systemctl --user restart "$UNIT" && SERVICE_OK=1
fi

# Ежедневная задача от прежней установки — перенаправить на это окружение
"$PY" - <<'PYCODE' || step "Ежедневную задачу обновить не удалось — включите расписание в веб-интерфейсе заново."
import sys
from claude_data_backup import linux_task
if linux_task.available():
    info = linux_task.query()
    if info.get("exists") and not linux_task.is_ours(info):
        ok, err = linux_task.install(info.get("at") or linux_task.DEFAULT_TIME)
        if not ok:
            print(err, file=sys.stderr)
            sys.exit(1)
PYCODE

step "Готово."
if [ "$SERVICE_OK" = 1 ]; then
  step "Веб-интерфейс работает: $URL"
  step "Он же — «Бэкап Claude» в меню приложений. Ссылку можно получить снова: claude-backup-web --print-url"
else
  step "Запустите веб-интерфейс командой: $BIN/claude-backup-web"
  step "и откройте ссылку, которую он напечатает: $URL"
fi
if [ "$NO_LAUNCH" = 0 ] && [ "$SERVICE_OK" = 1 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] \
   && command -v xdg-open >/dev/null; then
  sleep 1
  xdg-open "$URL" >/dev/null 2>&1 || true
fi
}

main "$@" </dev/null
