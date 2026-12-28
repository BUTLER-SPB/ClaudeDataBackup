#!/bin/bash
# Собирает dist/ClaudeBackup.pkg из dist/bundle-arm64.tar.gz и dist/bundle-x86_64.tar.gz.
# Ставится в профиль пользователя, без пароля администратора и без интернета.
set -euo pipefail
cd "$(dirname "$0")/../.."
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)"
W=build/pkg
rm -rf "$W"; mkdir -p "$W/scripts" "$W/resources"
cp installer/mac/postinstall scripts/install.sh dist/bundle-arm64.tar.gz dist/bundle-x86_64.tar.gz "$W/scripts/"
chmod +x "$W/scripts/postinstall" "$W/scripts/install.sh"
cp installer/mac/resources/* "$W/resources/"
sed "s/@VERSION@/$VERSION/g" installer/mac/distribution.xml > "$W/distribution.xml"
pkgbuild --nopayload --scripts "$W/scripts" --identifier com.butler.claudebackup.pkg --version "$VERSION" "$W/app.pkg"
productbuild --distribution "$W/distribution.xml" --resources "$W/resources" --package-path "$W" dist/ClaudeBackup.pkg
ls -l dist/ClaudeBackup.pkg
