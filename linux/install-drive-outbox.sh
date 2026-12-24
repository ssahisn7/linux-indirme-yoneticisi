#!/bin/sh
# Switches the drive-gonder user service from "rclone copy" to the upload-once helper (drive_outbox.py).
# Run as the normal user, never as root. The timer, its interval, rclone credentials and rclone
# settings are not changed; only a systemd drop-in that replaces ExecStart and a separate cleanup unit pair
# (drive-cleanup.service/.timer, every 30 s) are added (remove them to roll back).
set -eu

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
HELPER="$APP_DIR/linux/drive_outbox.py"
SOURCE="${DRIVE_SOURCE:-$HOME/Drive-Gonder}"
REMOTE="${DRIVE_REMOTE:-gdrive:Sunucu-Aktarim}"
STATE="${DRIVE_STATE:-$HOME/.local/state/drive-outbox}"
RCLONE=$(command -v rclone || echo /usr/bin/rclone)
SERVICE=drive-gonder.service
TIMER=drive-gonder.timer
CLEAN_SERVICE=drive-cleanup.service     # independent Trash cleanup: own unit pair, never waits for an upload run
CLEAN_TIMER=drive-cleanup.timer
UNIT_DIR="$HOME/.config/systemd/user"
DROPIN_DIR="$UNIT_DIR/$SERVICE.d"
DROPIN="$DROPIN_DIR/outbox.conf"
STAMP=$(date +%Y%m%d-%H%M%S)

if [ "$(id -u)" -eq 0 ]; then
    echo "Bu betik root olarak çalışmamalı; normal kullanıcınızla çalıştırın." >&2
    exit 1
fi
if [ ! -f "$HELPER" ]; then
    echo "Yardımcı bulunamadı: $HELPER (arşivi doğru klasöre açtınız mı?)" >&2
    exit 1
fi
if [ ! -f "$APP_DIR/linux/drive_cleanup.py" ]; then
    echo "Temizlik modülü bulunamadı: $APP_DIR/linux/drive_cleanup.py (güncelleme arşivi eksik açılmış olabilir)." >&2
    exit 1
fi
# Pre-flight before anything is stopped: both modules must import with this Python (-B: no __pycache__ written).
/usr/bin/python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import drive_outbox, drive_cleanup' "$APP_DIR/linux" \
    || { echo "Yardımcı modüller bu Python ile açılamadı; hiçbir servis durdurulmadı." >&2; exit 1; }
[ -x "$RCLONE" ] || { echo "rclone bulunamadı." >&2; exit 1; }
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

echo "1) Mevcut servis birimi (yedeği alınıyor):"
systemctl --user cat "$SERVICE" > "$HOME/drive-gonder-birim-yedek-$STAMP.txt"
cat "$HOME/drive-gonder-birim-yedek-$STAMP.txt"

echo "2) Yükleme ve temizlik zamanlayıcıları/servisleri durduruluyor (yükleme yapılmaz)."
systemctl --user stop "$TIMER" || true
systemctl --user stop "$SERVICE" || true
systemctl --user stop "$CLEAN_TIMER" || true
systemctl --user stop "$CLEAN_SERVICE" || true
busy=0
for u in "$TIMER" "$SERVICE" "$CLEAN_TIMER" "$CLEAN_SERVICE"; do
    # ActiveState, not is-active: a oneshot run reports "activating" while it runs, and is-active does not count that.
    st=$(systemctl --user show -p ActiveState --value "$u" 2>/dev/null || echo unknown)
    case "$st" in
        inactive|failed) ;;
        *) echo "  $u: $st" >&2; busy=1 ;;
    esac
done
if [ "$busy" -ne 0 ]; then
    echo "DURDURULAMADI: zamanlayıcı veya servis hâlâ çalışıyor. Hiçbir dosya değiştirilmedi; önce onları durdurun." >&2
    exit 1
fi

echo "3) ExecStart drop-in'i yazılıyor: $DROPIN"
mkdir -p "$DROPIN_DIR"
if [ -f "$DROPIN" ]; then cp -n "$DROPIN" "$DROPIN.yedek-$STAMP"; fi   # -n: never overwrite an existing backup
{
    echo "[Service]"
    echo "ExecStart="
    echo "ExecStart=/usr/bin/python3 $HELPER --once --source $SOURCE --remote $REMOTE --state-dir $STATE --rclone $RCLONE"
} > "$DROPIN.tmp"
mv "$DROPIN.tmp" "$DROPIN"
echo "3b) Temizlik birimleri yazılıyor (30 sn; yükleme turunu beklemez; başlatma adım 5'te)."
{
    echo "[Unit]"
    echo "Description=Drive-Gonder Trash cleanup (only entries this tool made)"
    echo ""
    echo "[Service]"
    echo "Type=oneshot"
    echo "ExecStart=/usr/bin/python3 -B $APP_DIR/linux/drive_cleanup.py --state-dir $STATE"
} > "$UNIT_DIR/$CLEAN_SERVICE.tmp"
mv "$UNIT_DIR/$CLEAN_SERVICE.tmp" "$UNIT_DIR/$CLEAN_SERVICE"
{
    echo "[Unit]"
    echo "Description=Drive-Gonder Trash cleanup timer (every 30 s, independent of the upload timer)"
    echo ""
    echo "[Timer]"
    echo "OnBootSec=30"
    echo "OnUnitInactiveSec=30"
    echo "AccuracySec=1"
    echo ""
    echo "[Install]"
    echo "WantedBy=timers.target"
} > "$UNIT_DIR/$CLEAN_TIMER.tmp"
mv "$UNIT_DIR/$CLEAN_TIMER.tmp" "$UNIT_DIR/$CLEAN_TIMER"
systemctl --user daemon-reload

if [ -f "$STATE/ledger.json" ]; then
    echo "4) Kayıt defteri zaten var; ilk kurulum kapısı atlanıyor."
else
    echo "4) İlk kurulum: gönderi klasörü BOŞ olmalı."
    if ! /usr/bin/python3 "$HELPER" --init --source "$SOURCE" --remote "$REMOTE" --state-dir "$STATE" --rclone "$RCLONE"; then
        echo ""
        echo "DURDURULDU: yükleme zamanlayıcısı kapalı bırakıldı; temizlik zamanlayıcısı da başlatılmadı."
        echo "Drive'da doğruladığınız dosyaları $SOURCE DIŞINA taşıyın (silmeyin), klasörü boşaltın,"
        echo "sonra bu betiği yeniden çalıştırın: sh $APP_DIR/linux/install-drive-outbox.sh"
        exit 1
    fi
fi

echo "5) Yükleme zamanlayıcısı başlatılıyor (aralık 60 sn, değişmedi); temizlik zamanlayıcısı 30 sn ile açılıyor."
systemctl --user start "$TIMER"
systemctl --user enable --now "$CLEAN_TIMER"
systemctl --user list-timers "$TIMER" "$CLEAN_TIMER" --no-pager || true
echo "Tamam. Durum: /usr/bin/python3 $HELPER --status --source $SOURCE --state-dir $STATE"
echo "Günlük: journalctl --user -u $SERVICE -n 50 --no-pager"
echo "Temizlik günlüğü: journalctl --user -u $CLEAN_SERVICE -n 50 --no-pager"
echo "Sıradaki: uygulamayı şimdi açın; tamamlanan dosyaların hedef klasörünü bu betikten SONRA ayarlayın."
