#!/bin/sh
# Linux Download Manager on Ubuntu 24.04 (desktop session): checks prerequisites, creates a private Python
# environment, installs the Python packages and adds a menu entry. It never runs apt or sudo: missing system
# packages are printed for you to install yourself.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/linux-download-manager"
VENV="$DATA/venv"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"

fail() { printf 'HATA: %s\n' "$1" >&2; exit 1; }

[ "$(uname -s)" = "Linux" ] || fail "Bu betik Linux içindir."

if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
    echo "UYARI: Grafik oturumu yok (DISPLAY/WAYLAND_DISPLAY tanımlı değil)."
    echo "       Uygulama bir masaüstü penceresi açar. Sunucuda yalnızca SSH ile çalışıyorsanız"
    echo "       önce bir masaüstü oturumu açın (aşağıdaki README bölümüne bakın)."
fi

case "$ROOT$APPS" in *'"'*|*'\'*|*'$'*|*'`'*) fail "Klasör yolunda \" \\ \$ veya \` karakteri var; klasörü yeniden adlandırın." ;; esac

command -v python3 >/dev/null 2>&1 || fail "python3 yok. Kurun: sudo apt install python3 python3-venv"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' \
    || fail "Python 3.12 veya üstü gerekli (Ubuntu 24.04 ile gelir)."

# Qt needs these shared libraries at runtime; they are checked, not installed.
MISSING=""
for lib in libxcb-cursor.so.0 libEGL.so.1 libGL.so.1 libxkbcommon.so.0 libdbus-1.so.3; do
    if ! { /sbin/ldconfig -p 2>/dev/null || ldconfig -p 2>/dev/null; } | grep -q "$lib"; then
        MISSING="$MISSING $lib"
    fi
done
if [ -n "$MISSING" ]; then
    echo "UYARI: Eksik sistem kütüphaneleri:$MISSING"
    echo "       Kurulum: sudo apt install libxcb-cursor0 libegl1 libgl1 libxkbcommon0 libdbus-1-3"
fi

# Before 0_44 the app was called WIN Download Manager: its data folder (settings, download list, seasons, venv,
# tools) moves to the new name once. The download folder itself stays where settings.json points.
OLD_DATA="${XDG_DATA_HOME:-$HOME/.local/share}/win-download-manager"
if [ -d "$OLD_DATA" ]; then
    if [ -e "$DATA" ]; then
        echo "UYARI: Hem $OLD_DATA hem $DATA var; eski klasöre dokunulmadı. Ayarlarınız eski klasördeyse uygulamayı"
        echo "       kapatıp yeni klasörü silin, sonra bu betiği yeniden çalıştırın."
    else
        mv "$OLD_DATA" "$DATA" && echo "Veri klasörü taşındı: $OLD_DATA -> $DATA"
    fi
fi

if [ ! -x "$VENV/bin/python" ]; then
    mkdir -p "$DATA"
    python3 -m venv "$VENV" || { rm -rf "$VENV"; fail "Sanal ortam oluşturulamadı. Kurun: sudo apt install python3-venv"; }
fi
"$VENV/bin/python" -m pip install --quiet -r "$ROOT/app/requirements.txt"

chmod +x "$ROOT/linux/setup.sh" "$ROOT/linux/run.sh"
mkdir -p "$APPS"
rm -f "$APPS/win-download-manager.desktop"   # menu entry of the old name
cat > "$APPS/linux-download-manager.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Linux Download Manager
Comment=Download manager with browser capture, video and subtitles
Exec="$ROOT/linux/run.sh"
Icon=$ROOT/app/assets/icon.png
Terminal=false
Categories=Network;FileTransfer;
StartupNotify=true
EOF
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" >/dev/null 2>&1 || true

# Desktop shortcut: xdg-user-dir gives the localized folder (e.g. ~/Masaüstü) and falls back to $HOME when unset.
DESK=$(xdg-user-dir DESKTOP 2>/dev/null || true)
[ -n "$DESK" ] && [ "$DESK" != "$HOME" ] || DESK="$HOME/Desktop"
if [ -d "$DESK" ]; then
    rm -f "$DESK/win-download-manager.desktop"
    install -m 755 "$APPS/linux-download-manager.desktop" "$DESK/linux-download-manager.desktop"
    # Ubuntu's desktop icons run a launcher only when it is executable and marked trusted ("Allow Launching").
    command -v gio >/dev/null 2>&1 && gio set "$DESK/linux-download-manager.desktop" metadata::trusted true 2>/dev/null || true
    echo "Masaüstü kısayolu: $DESK/linux-download-manager.desktop"
fi

echo "Tamam. Uygulama menüsünde 'Linux Download Manager' olarak görünür."
echo "Başlatmak için: $ROOT/linux/run.sh"
