#!/usr/bin/env bash
# Install Marginalia for the current user (no root needed).
#
#   ./install.sh             install the app, launcher and icon
#   ./install.sh --default   ...and make it the default PDF application
#   ./install.sh --uninstall remove everything this script installed
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA/marginalia"
BIN_DIR="$HOME/.local/bin"
DESKTOP="$DATA/applications/marginalia.desktop"
ICON="$DATA/icons/hicolor/scalable/apps/marginalia.svg"

refresh() {
    command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" || true
    command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "$DATA/icons/hicolor" 2>/dev/null || true
}

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -rf "$APP_DIR"
    rm -f "$BIN_DIR/marginalia" "$DESKTOP" "$ICON"
    refresh
    echo "Marginalia removed. Saved signatures and settings were left in place:"
    echo "  $DATA/Marginalia  and  ${XDG_CONFIG_HOME:-$HOME/.config}/Marginalia"
    exit 0
fi

echo "Installing Marginalia into $APP_DIR ..."
python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/venv/bin/pip" install --quiet --upgrade "$HERE"

mkdir -p "$BIN_DIR" "$(dirname "$DESKTOP")" "$(dirname "$ICON")"
ln -sf "$APP_DIR/venv/bin/marginalia" "$BIN_DIR/marginalia"
install -m 644 "$HERE/marginalia/data/marginalia.svg" "$ICON"
# Point the launcher at the absolute path so it works even if ~/.local/bin
# is not on the desktop session's PATH.
sed "s|^Exec=marginalia|Exec=$BIN_DIR/marginalia|" "$HERE/marginalia/data/marginalia.desktop" > "$DESKTOP"
chmod 644 "$DESKTOP"
refresh

if [[ "${1:-}" == "--default" ]]; then
    xdg-mime default marginalia.desktop application/pdf
    echo "Marginalia is now the default PDF application."
fi

echo "Done. Start it from the app grid, or run: marginalia file.pdf"
