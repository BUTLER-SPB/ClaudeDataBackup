#!/bin/bash
# Собирает dist/bundle-<процессор>.tar.gz: Python и готовые пакеты для этого Mac.
# Нужен uv. Запускать на Mac с тем процессором, для которого собираем.
set -euo pipefail
cd "$(dirname "$0")/../.."
ARCH="$(uname -m)"
B="build/bundle-$ARCH"
rm -rf "$B" "build/py-$ARCH"
mkdir -p "$B/python" "$B/wheels" dist
uv python install 3.12 --install-dir "build/py-$ARCH" --no-bin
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
ls -l dist "$B/wheels"
