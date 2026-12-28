#!/bin/bash
# Собирает dist/bundle-<процессор>.tar.gz: Python и готовые пакеты.
#   build-bundle.sh [arm64|x86_64]    по умолчанию — процессор этого Mac
# Нужен uv. На Apple Silicon собирается и x86_64: Python для Intel работает через Rosetta.
set -euo pipefail
cd "$(dirname "$0")/../.."
ARCH="${1:-$(uname -m)}"
KEY="$ARCH"; [ "$ARCH" = arm64 ] && KEY=aarch64
B="build/bundle-$ARCH"
rm -rf "$B" "build/py-$ARCH"
mkdir -p "$B/python" "$B/wheels" dist
uv python install "cpython-3.12-macos-$KEY-none" --install-dir "build/py-$ARCH" --no-bin
PY_DIR="$(find "build/py-$ARCH" -maxdepth 1 -type d -name 'cpython-3.12.*' | sort | tail -1)"
"$PY_DIR/bin/python3.12" -m pip wheel --quiet . -w "$B/wheels"
# Пакеты должны подходить и старым macOS, а не только той, где идёт сборка
"$PY_DIR/bin/python3.12" - "$B/wheels" <<'PY'
import pathlib, re, sys
bad = [w.name for w in pathlib.Path(sys.argv[1]).glob("*.whl")
       if (v := [int(x) for x in re.findall(r"macosx_(\d+)_", w.name)]) and min(v) > 11]
sys.exit(f"Слишком новая macOS нужна пакетам: {bad}" if bad else 0)
PY
cp -R "$PY_DIR" "$B/python/"
find "$B/python" -type d \( -name test -o -name __pycache__ \) -prune -exec rm -rf {} +
tar -czf "dist/bundle-$ARCH.tar.gz" -C "$B" python wheels
# Проба: ставится без интернета и запускается на этом процессоре
"$PY_DIR/bin/python3.12" -m venv --without-pip "build/try-$ARCH"
"$PY_DIR/bin/python3.12" -m pip --python "build/try-$ARCH/bin/python3" install --quiet --no-index --find-links "$B/wheels" claude-data-backup
"build/try-$ARCH/bin/python3" -c 'import platform, webview.platforms.cocoa, claude_data_backup.app_web, claude_data_backup.cloud; print("OK    bundle", platform.machine())'
ls -l dist "$B/wheels"
