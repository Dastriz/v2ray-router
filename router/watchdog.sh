#!/bin/sh
# Cron-сторож: если xray упал — поднять; если поднять не вышло — снять
# правила REDIRECT, чтобы LAN не осталась без интернета.
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

PIDFILE=/opt/var/run/xray.pid
INIT=/opt/etc/init.d/S24xray
RULES=/opt/etc/xray/redirect-rules.sh
LOGFILE=/opt/var/log/xray.log
KILLSWITCH=/opt/etc/xray/killswitch

killswitch_on() {
  [ -f "$KILLSWITCH" ] || return 1
  grep -qi '^[[:space:]]*on[[:space:]]*$' "$KILLSWITCH"
}

# Ротация лога xray: flash на Keenetic маленький (98 МБ), access-log
# пишет ~0.6 МБ/час. При превышении 2 МБ оставляем хвост 200 КБ и
# перезаписываем файл на месте (xray держит тот же inode, O_APPEND).
if [ -f "$LOGFILE" ] && [ "$(wc -c < "$LOGFILE" 2>/dev/null || echo 0)" -gt 2097152 ]; then
  tail -c 204800 "$LOGFILE" > "$LOGFILE.tmp" 2>/dev/null && \
    cat "$LOGFILE.tmp" > "$LOGFILE" && rm -f "$LOGFILE.tmp"
fi

pid=$(cat "$PIDFILE" 2>/dev/null)
case "$pid" in ''|*[!0-9]*) pid="" ;; esac

if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
  exit 0
fi

"$INIT" start >/dev/null 2>&1
sleep 1
pid=$(cat "$PIDFILE" 2>/dev/null)
case "$pid" in ''|*[!0-9]*) pid="" ;; esac

if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
  exit 0
fi

# Xray поднять не удалось.
# Kill switch включён: оставляем/возвращаем REDIRECT — трафик на 80/443
# уходит в мёртвый порт и рвётся, сайты из VPN-списка не утекают напрямую.
# Выключен: снимаем правила, чтобы LAN не осталась без интернета.
if killswitch_on; then
  [ -x "$RULES" ] && "$RULES" up >/dev/null 2>&1
else
  [ -x "$RULES" ] && "$RULES" down >/dev/null 2>&1
fi
exit 0
