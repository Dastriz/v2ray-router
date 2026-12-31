#!/bin/sh
# Хук ndm: после перестройки iptables вернуть правила REDIRECT для xray.
# Таблица берётся из переменной $table (как у хука nfqws2).
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

[ "$table" = "nat" ] || exit 0

PIDFILE=/opt/var/run/xray.pid
RULES=/opt/etc/xray/redirect-rules.sh
LOCKDIR=/opt/var/run/xray-redirect.lock
KILLSWITCH=/opt/etc/xray/killswitch

[ -x "$RULES" ] || exit 0

killswitch_on() {
  [ -f "$KILLSWITCH" ] || return 1
  grep -qi '^[[:space:]]*on[[:space:]]*$' "$KILLSWITCH"
}

# один установщик правил за раз
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  owner=$(cat "$LOCKDIR/pid" 2>/dev/null)
  if [ -n "$owner" ] && kill -0 "$owner" 2>/dev/null; then
    exit 0
  fi
  rm -rf "$LOCKDIR"
  mkdir "$LOCKDIR" 2>/dev/null || exit 0
fi
echo $$ > "$LOCKDIR/pid"
trap 'rm -rf "$LOCKDIR"' EXIT INT TERM

pid=$(cat "$PIDFILE" 2>/dev/null)
case "$pid" in ''|*[!0-9]*) pid="" ;; esac

if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
  "$RULES" up
elif killswitch_on; then
  # Xray не запущен, но kill switch включён: правило остаётся,
  # чтобы сайты из VPN-списка не пошли напрямую после пересборки nat.
  "$RULES" up
else
  "$RULES" down
fi
exit 0
