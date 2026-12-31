#!/bin/sh
# Полное удаление Xray-маршрутизатора и VPN с Keenetic (Entware).
#   sh uninstall.sh                — остановить, снять правила, удалить файлы и пакет xray-core
#   sh uninstall.sh --keep-package — не удалять пакет opkg xray-core
set -e

PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
INIT=/opt/etc/init.d/S24xray
RULES=$DIR/redirect-rules.sh
HOOK=/opt/etc/ndm/netfilter.d/120-xray-redirect.sh
CRON=/opt/etc/cron.1min/xray-watchdog.sh
LOGFILE=/opt/var/log/xray.log
PIDFILE=/opt/var/run/xray.pid
FALLBACK_PID=/opt/var/run/xray-ks.pid
LOCKDIR=/opt/var/run/xray-redirect.lock
KEEP_PKG=0
[ "$1" = "--keep-package" ] && KEEP_PKG=1

# 1. Снять правила и остановить xray
if [ -x "$RULES" ]; then
  "$RULES" down || true
fi
if [ -x "$INIT" ]; then
  "$INIT" stop || true
fi
for pf in "$PIDFILE" "$FALLBACK_PID"; do
  if [ -f "$pf" ]; then
    pid=$(cat "$pf" 2>/dev/null)
    case "$pid" in ''|*[!0-9]*) ;; *) kill "$pid" 2>/dev/null || true; sleep 1; kill -9 "$pid" 2>/dev/null || true ;; esac
  fi
done

# Страховка: убрать nat-цепочку и INPUT-правило, даже если скрипт правил уже удалён
while iptables -w -t nat -D PREROUTING -i br0 -j XRAY_REDIRECT 2>/dev/null; do :; done
iptables -w -t nat -F XRAY_REDIRECT 2>/dev/null || true
iptables -w -t nat -X XRAY_REDIRECT 2>/dev/null || true
while iptables -w -D INPUT -i br0 -p tcp --dport 12345 -m conntrack ! --ctstate DNAT -j DROP 2>/dev/null; do :; done
while iptables -w -D FORWARD -i br0 -p udp --dport 3544 -j DROP 2>/dev/null; do :; done
while iptables -w -D FORWARD -i br0 -p 41 -j DROP 2>/dev/null; do :; done

# 2. Удалить скрипты и конфиги
rm -f "$CRON" "$HOOK" "$INIT" "$LOGFILE" "$PIDFILE" "$FALLBACK_PID"
rm -rf "$LOCKDIR" "$DIR" /opt/var/run/xray-apply.lock /opt/var/run/xray-apply.pending /opt/var/log/xray-recovery.log

# 3. Убрать пакет xray-core (по желанию можно оставить)
if [ "$KEEP_PKG" = 0 ] && [ -x /opt/bin/opkg ]; then
  opkg remove xray-core >/dev/null 2>&1 || true
fi

echo "uninstall: готово, Xray и правила удалены"
exit 0
