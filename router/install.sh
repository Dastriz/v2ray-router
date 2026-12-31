#!/bin/sh
# Установка Xray-маршрутизатора (VPN только для доменов из domains.txt) на Keenetic с Entware.
# Запускать на роутере из распакованной папки router/:
#   sh install.sh
# Повторный запуск безопасен: существующие outbound.json и domains.txt не перезаписываются.
set -e

PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin
SRC=$(cd "$(dirname "$0")" && pwd)

DIR=/opt/etc/xray
INIT=/opt/etc/init.d/S24xray
HOOK=/opt/etc/ndm/netfilter.d/120-xray-redirect.sh
CRON=/opt/etc/cron.1min/xray-watchdog.sh
LOGFILE=/opt/var/log/xray.log
XRAY=/opt/sbin/xray

[ -d /opt/etc ] || { echo "install: нет /opt/etc — сначала установите Entware на USB-накопитель" >&2; exit 1; }

if [ ! -x "$XRAY" ]; then
  echo "install: ставлю xray-core через opkg..."
  opkg update
  opkg install xray-core
fi
[ -x "$XRAY" ] || { echo "install: xray-core не установлен" >&2; exit 1; }

mkdir -p "$DIR" /opt/etc/init.d /opt/etc/ndm/netfilter.d /opt/etc/cron.1min /opt/var/log /opt/var/run

for f in gen-config.sh apply.sh stage-check.sh redirect-rules.sh watchdog.sh xray-ai killswitch.sh restore.sh update.sh; do
  cp "$SRC/$f" "$DIR/$f"
  chmod +x "$DIR/$f"
done
cp "$SRC/S24xray" "$INIT"
chmod +x "$INIT"
cp "$SRC/120-xray-redirect.sh" "$HOOK"
chmod +x "$HOOK"
cp "$SRC/watchdog.sh" "$CRON"
chmod +x "$CRON"
cp "$SRC/uninstall.sh" "$DIR/uninstall.sh"
chmod +x "$DIR/uninstall.sh"

if [ ! -f "$DIR/outbound.json" ]; then
  cp "$SRC/outbound.example.json" "$DIR/outbound.json"
  echo "install: создан заготовочный $DIR/outbound.json — замените ключ (VPN-ключ в GUI/vpntool или вручную)."
fi
if [ ! -f "$DIR/domains.txt" ]; then
  cp "$SRC/domains.txt" "$DIR/domains.txt"
  echo "install: создан $DIR/domains.txt"
fi
if [ ! -f "$DIR/killswitch" ]; then
  printf 'on\n' > "$DIR/killswitch"
  echo "install: kill switch включён ($DIR/killswitch)"
fi

"$DIR/gen-config.sh"
if "$INIT" status >/dev/null 2>&1; then
  "$INIT" restart
else
  "$INIT" start
fi

# снимок последней рабочей конфигурации (для restore/watchdog)
if "$INIT" status >/dev/null 2>&1; then
  mkdir -p "$DIR/good"
  cp "$DIR/domains.txt" "$DIR/good/domains.txt" 2>/dev/null || true
  cp "$DIR/outbound.json" "$DIR/good/outbound.json" 2>/dev/null || true
  cp "$DIR/config.json" "$DIR/good/config.json" 2>/dev/null || true
  cp "$DIR/config.killswitch.json" "$DIR/good/config.killswitch.json" 2>/dev/null || true
  date +%Y-%m-%dT%H:%M:%S > "$DIR/good/stamp"
fi

echo "install: готово"
echo "  список доменов: $DIR/xray-ai list | add <domain> | del <domain>"
echo "  статус:         $INIT status"
echo "  удалить:        sh $DIR/uninstall.sh"
