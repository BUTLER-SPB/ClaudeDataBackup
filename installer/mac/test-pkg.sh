#!/bin/bash
# CI: ставит dist/ClaudeBackup.pkg на чистый Mac, ломает, чинит и удаляет.
# Не запускать на своём Mac: в конце программа удаляется.
set -euo pipefail
[ -n "${GITHUB_ACTIONS:-}" ] || { echo "CI only"; exit 1; }
cd "$(dirname "$0")/../.."
BASE="$HOME/Library/Application Support/ClaudeDataBackup"
PY="$BASE/venv/bin/python3"; APP="$HOME/Applications/Claude Backup.app"; LOG="$HOME/Library/Logs/ClaudeBackup-install.log"
mkdir -p shots
ok() { echo "OK    $*"; }
fail() { echo "FAIL  $*"; tail -40 "$LOG" 2>/dev/null; cp "$LOG" shots/ 2>/dev/null; exit 1; }
check() { local w="$1"; shift; if "$@"; then ok "$w"; else fail "$w"; fi; }
running() { pgrep -f "ClaudeDataBackup/venv/bin/python3 -m claude_data_backup.app_web" >/dev/null; }
starts() { "$PY" -c 'import claude_data_backup.app_web'; }
pkg() { installer -pkg dist/ClaudeBackup.pkg -target CurrentUserHomeDirectory; }
sudo cp /etc/hosts /tmp/hosts.was
block() { { cat /tmp/hosts.was; for h in "$@"; do echo "10.255.255.1 $h"; done; } | sudo tee /etc/hosts >/dev/null; sudo dscacheutil -flushcache; sudo killall -HUP mDNSResponder || true; }

if [ "${1:-}" = upgrade ]; then
  curl -fsSL https://raw.githubusercontent.com/BUTLER-SPB/ClaudeDataBackup/12a88d02a9c4bb8f9f660c916ff0d9ae88e7e76f/scripts/install.sh | bash -s -- --no-launch >/dev/null 2>&1
  check "old 0.9.0-style install" test -x "$PY"
fi

block astral.sh releases.astral.sh github.com codeload.github.com objects.githubusercontent.com release-assets.githubusercontent.com pypi.org files.pythonhosted.org
if curl -s -m 5 -o /dev/null https://pypi.org/; then fail "servers are still reachable"; fi
ok "package servers are unreachable"

N="${1:-clean}"; screencapture -x "shots/$N-1-before.png" || true
T=$SECONDS; pkg || fail "pkg install"; ok "pkg installed without sudo and internet in $((SECONDS - T)) s"
check "app in ~/Applications" test -d "$APP"
check "own Python" test -n "$(ls -d "$BASE"/python/cpython-3.12.*)"
for _ in $(seq 20); do running && break; sleep 1; done
check "app is running after install" running
sleep 6; screencapture -x "shots/$N-2-app.png" || echo "no screenshot"
check "app is still running" running
file "$BASE"/python/cpython-3.12.*/bin/python3.12 | sed 's/.*: /OK    /'
check "version" "$PY" -c 'import claude_data_backup as c; print("version", c.__version__)'

T=$SECONDS; pkg >/dev/null || fail "update"; ok "update over the running app in $((SECONDS - T)) s"
check "starts after update" starts

rm -f "$PY" "$BASE"/python/cpython-3.12.*/lib/libpython3.12.dylib
pkg >/dev/null || fail "repair"; check "broken install is repaired" starts

block astral.sh releases.astral.sh
T=$SECONDS; bash scripts/install.sh --source-dir . --no-launch || fail "online install"
ok "online install without astral.sh in $((SECONDS - T)) s"; check "starts after online install" starts

mkdir -p /tmp/bad; cp -R pyproject.toml README.md src /tmp/bad/
sed -i '' 's/"requests>=2.31"/"requests>=999"/' /tmp/bad/pyproject.toml
if bash scripts/install.sh --source-dir /tmp/bad --no-launch; then fail "bad package is not reported"; fi
ok "bad package is reported"; check "previous version is back and works" starts
sudo cp /tmp/hosts.was /etc/hosts

check "daily task: install, find, remove" "$PY" - <<'PY'
from claude_data_backup import mac_task as t
ok, err = t.install("03:30"); assert ok, err
i = t.query(); assert i.get("exists") and t.is_ours(i) and i.get("at") == "03:30", i
t.remove(); assert not t.query().get("exists")
PY

mkdir -p "$HOME/.claude-data-backup"; echo 1 > "$HOME/.claude-data-backup/keep.txt"
bash scripts/install.sh --uninstall
check "app removed" test ! -e "$APP" -a ! -e "$BASE"
check "settings kept" test -f "$HOME/.claude-data-backup/keep.txt"
