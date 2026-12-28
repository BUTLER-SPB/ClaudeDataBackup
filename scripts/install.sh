#!/bin/bash
# ClaudeDataBackup (BUTLER-SPB fork) — установка на macOS одной строкой, без sudo.
#
#   curl -fsSL https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/main/scripts/install.sh | bash
#
# Что делает:
#   1. скачивает с GitHub всё нужное в ~/Library/Application Support/ClaudeDataBackup:
#      uv (менеджер пакетов), Python 3.12, приложение и его библиотеки;
#   2. проверяет, что новая версия запускается, иначе возвращает прежнюю;
#   3. создаёт «Claude Backup.app» в ~/Applications и открывает его.
# Ничего заранее ставить не нужно, и на чужие программы скрипт не опирается.
# Повторный запуск той же строки обновляет приложение; бэкапы и настройки сохраняются.
#
# Параметры (через `bash -s --` при запуске из curl):
#   --ref <ветка>       другая ветка (по умолчанию main; также CDB_REF)
#   --source-dir <dir>  поставить из локальной копии (для проверки без GitHub)
#   --bundle <архив>    взять Python и библиотеки из архива, без интернета
#                       (так работает ClaudeBackup.pkg, см. installer/)
#   --no-launch         не открывать приложение после установки
#   --uninstall         удалить приложение и ежедневную задачу (бэкапы остаются)
set -euo pipefail

# Всё тело — в функции, вызываемой в последней строке: при `curl | bash` bash
# сначала прочитает скрипт целиком, а stdin команд отрезан (</dev/null), так что
# ни одна дочерняя программа не «съест» остаток скрипта из канала.
main() {
REF="${CDB_REF:-main}"
REPO="${CDB_REPO:-BUTLER-SPB/ClaudeDataBackup}"
SOURCE_DIR=""
BUNDLE_TAR=""
NO_LAUNCH=0
UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) REF="$2"; shift 2 ;;
    --source-dir) SOURCE_DIR="$2"; shift 2 ;;
    --bundle) BUNDLE_TAR="$2"; shift 2 ;;
    --no-launch) NO_LAUNCH=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    *) echo "Неизвестный параметр: $1" >&2; exit 2 ;;
  esac
done

step() { printf '\033[36m[ClaudeBackup]\033[0m %s\n' "$*"; }
die()  { printf '\033[31m[ClaudeBackup] %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || die "Этот установщик — для macOS. Linux: scripts/install-linux.sh, Windows: scripts/install.ps1"

BASE="$HOME/Library/Application Support/ClaudeDataBackup"
APP_DIR="$BASE/app"
VENV="$BASE/venv"
OLD_VENV="$BASE/venv.old"
PY_HOME="$BASE/python"
UV="$BASE/uv/uv"
PY="$VENV/bin/python3"
BUNDLE="$HOME/Applications/Claude Backup.app"
LABEL="com.butler.claudebackup"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"

# Закрыть открытое приложение (только запущенное из нашей папки): со старыми
# файлами из-под новой версии оно работало бы неправильно
stop_app() {
  if pkill -f "ClaudeDataBackup/venv/bin/python3" 2>/dev/null; then
    step "Закрываю открытое приложение…"
    sleep 2
  fi
}

# Зависшее соединение бросаем через 20 секунд: в некоторых сетях сервер
# открывает соединение и ничего не отдаёт
fetch() { curl -fsSL --connect-timeout 15 --speed-limit 1024 --speed-time 20 --retry 2 -o "$2" "$1"; }

retry() {
  local n
  for n in 1 2 3; do
    "$@" && return 0
    [ "$n" = 3 ] && return 1
    step "Не получилось, пробую ещё раз…"
    export UV_NATIVE_TLS=true   # сертификаты из системы: их подменяют антивирусы и прокси
    sleep $((n * 3))
  done
}

if [ "$UNINSTALL" = 1 ]; then
  stop_app
  launchctl bootout "gui/$(id -u)" "$AGENT" 2>/dev/null || true
  rm -f "$AGENT"
  rm -rf "$BUNDLE" "$BASE"
  step "Удалено. Бэкапы и настройки (~/.claude-data-backup) сохранены."
  exit 0
fi

mkdir -p "$BASE"
TMP="$(mktemp -d)"
# bash 3.2 (macOS) при некоторых ошибках завершается с кодом 0 — тогда сбой выглядел бы успехом
DONE=0
trap 'rm -rf "$TMP"; [ "$DONE" = 1 ] || exit 1' EXIT
# Процессор спрашиваем у системы: из-под Rosetta uname отвечает x86_64 и на Apple Silicon
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ]; then ARCH=aarch64; else ARCH=x86_64; fi

python_ok() { [ -x "$1" ] && "$1" -c 'import venv, ssl, pip' >/dev/null 2>&1; }

if [ -n "$BUNDLE_TAR" ]; then
  # 1–2. Всё нужное — в архиве: python/cpython-3.12…/ и wheels/
  step "Распаковываю…"
  tar -xzf "$BUNDLE_TAR" -C "$TMP"
  NEW_PY="$(ls -d "$TMP"/python/cpython-3.12.* | head -1)"
  PY_DIR="$PY_HOME/$(basename "$NEW_PY")"
  if ! python_ok "$PY_DIR/bin/python3.12"; then
    stop_app
    mkdir -p "$PY_HOME"
    rm -rf "$PY_DIR"
    mv "$NEW_PY" "$PY_DIR"
  fi
else
  # 1. uv — своя копия, с GitHub: серверы astral.sh отвечают не во всех сетях
  if [ ! -x "$UV" ]; then
    step "Скачиваю менеджер пакетов uv…"
    mkdir -p "$BASE/uv"
    if retry fetch "https://github.com/astral-sh/uv/releases/latest/download/uv-$ARCH-apple-darwin.tar.gz" "$TMP/uv.tar.gz"; then
      tar -xzf "$TMP/uv.tar.gz" -C "$BASE/uv" --strip-components=1
    else
      UV="$(command -v uv || true)"
      [ -z "$UV" ] && [ -x "$HOME/.local/bin/uv" ] && UV="$HOME/.local/bin/uv"
      [ -n "$UV" ] || die "Не удалось скачать uv с GitHub. Проверьте интернет."
    fi
  fi

  # 2. Исходники и Python
  mkdir -p "$TMP/src-copy"
  if [ -n "$SOURCE_DIR" ]; then
    step "Копирую исходники из ${SOURCE_DIR}…"
    cp -R "$SOURCE_DIR/pyproject.toml" "$SOURCE_DIR/README.md" "$SOURCE_DIR/src" "$TMP/src-copy/"
  else
    step "Скачиваю $REPO ($REF)…"
    retry fetch "https://codeload.github.com/$REPO/tar.gz/refs/heads/$REF" "$TMP/src.tar.gz" \
      || die "Не удалось скачать программу с GitHub. Проверьте интернет."
    tar -xzf "$TMP/src.tar.gz" -C "$TMP/src-copy" --strip-components=1
  fi
  [ -f "$TMP/src-copy/pyproject.toml" ] || die "Архив без pyproject.toml"

  find_python() { find "$PY_HOME" -maxdepth 1 -type d -name 'cpython-3.12.*' 2>/dev/null | sort | tail -1; }
  PY_DIR="$(find_python)"
  if [ -z "$PY_DIR" ] || ! python_ok "$PY_DIR/bin/python3.12"; then
    step "Скачиваю Python 3.12…"
    UV_PYTHON_INSTALL_MIRROR="https://github.com/astral-sh/python-build-standalone/releases/download" \
      retry "$UV" python install 3.12 --install-dir "$PY_HOME" --reinstall --no-bin \
      || die "Не удалось скачать Python с GitHub. Проверьте интернет."
    PY_DIR="$(find_python)"
  fi
fi
BASE_PY="$PY_DIR/bin/python3.12"
python_ok "$BASE_PY" || die "Python 3.12 не запускается"

# 3. Окружение каждый раз собирается заново — так чинится любая поломка.
# Прежнее хранится, пока новое не проверено.
stop_app
if [ -d "$OLD_VENV" ]; then   # прошлая установка прервалась
  rm -rf "$VENV"
  mv "$OLD_VENV" "$VENV"
fi
[ -d "$VENV" ] && mv "$VENV" "$OLD_VENV"
step "Устанавливаю программу и всё, что ей нужно…"
set +e
(
  set -e
  "$BASE_PY" -m venv --without-pip "$VENV"
  echo "created by install.sh" > "$VENV/.stdlib-venv"
  if [ -n "$BUNDLE_TAR" ]; then
    "$BASE_PY" -m pip --python "$PY" --disable-pip-version-check install --quiet \
      --no-index --find-links "$TMP/wheels" claude-data-backup
  else
    retry "$UV" pip install --python "$PY" --refresh-package claude-data-backup \
      --reinstall-package claude-data-backup "$TMP/src-copy"
  fi
  step "Проверяю, что программа запускается…"
  "$PY" -c 'import webview, webview.platforms.cocoa, claude_data_backup.app_web, claude_data_backup.cloud, claude_data_backup.scheduled_run'
)
RC=$?
set -e
if [ "$RC" != 0 ]; then
  rm -rf "$VENV"
  if [ -d "$OLD_VENV" ]; then
    mv "$OLD_VENV" "$VENV"
    die "Установить не получилось. Прежняя версия на месте и работает."
  fi
  die "Установить не получилось."
fi
rm -rf "$OLD_VENV" "$APP_DIR"

# 4. Claude Backup.app (лаунчер запускает окно из окружения)
step "Создаю «Claude Backup» в ~/Applications…"
rm -rf "$BUNDLE"
mkdir -p "$BUNDLE/Contents/MacOS" "$BUNDLE/Contents/Resources"
ICNS="$("$PY" -c 'import claude_data_backup, pathlib; print(pathlib.Path(claude_data_backup.__file__).with_name("app-icon.icns"))')"
[ -f "$ICNS" ] && cp "$ICNS" "$BUNDLE/Contents/Resources/AppIcon.icns"
VERSION="$("$PY" -c 'import claude_data_backup as c; print(c.__version__)')"
cat > "$BUNDLE/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Claude Backup</string>
  <key>CFBundleDisplayName</key><string>Бэкап Claude</string>
  <key>CFBundleIdentifier</key><string>$LABEL.app</string>
  <key>CFBundleExecutable</key><string>claude-backup</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST
cat > "$BUNDLE/Contents/MacOS/claude-backup" <<'LAUNCHER'
#!/bin/bash
# Окно «Бэкап Claude» из окружения в ~/Library/Application Support/ClaudeDataBackup
export PYTHONUTF8=1
exec "$HOME/Library/Application Support/ClaudeDataBackup/venv/bin/python3" -m claude_data_backup.app_web
LAUNCHER
chmod +x "$BUNDLE/Contents/MacOS/claude-backup"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
  -f "$BUNDLE" >/dev/null 2>&1 || true

# Ежедневная задача от прежней установки — перенаправить на это окружение
if [ -f "$AGENT" ]; then
  if "$PY" - <<'PYCODE'
import sys
from claude_data_backup import mac_task
info = mac_task.query()
if info.get("exists") and not mac_task.is_ours(info):
    ok, err = mac_task.install(info.get("at") or mac_task.DEFAULT_TIME)
    if not ok:
        print(err, file=sys.stderr)
        sys.exit(1)
PYCODE
  then
    step "Ежедневная задача проверена."
  else
    step "Ежедневную задачу обновить не удалось — включите расписание в окне приложения заново."
  fi
fi

step "Готово. «Claude Backup» — в папке «Программы» вашей учётной записи (~/Applications) и в Launchpad."
[ "$NO_LAUNCH" = 1 ] || open "$BUNDLE"
DONE=1
}

main "$@" </dev/null
