#!/bin/sh
# Cron-сторож: если xray упал — поднять. Если поднять не вышло:
#   kill switch on  — поднять резервный xray (config.killswitch.json):
#                     домены из списка в block, остальное direct;
#                     если и он не стартует — REDIRECT оставить (fail closed);
#   kill switch off — снять REDIRECT, чтобы LAN не осталась без интернета.
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

PIDFILE=/opt/var/run/xray.pid
FALLBACK_PID=/opt/var/run/xray-ks.pid
BIN=/opt/sbin/xray
FALLBACK_CONF=/opt/etc/xray/config.killswitch.json
INIT=/opt/etc/init.d/S24xray
RULES=/opt/etc/xray/redirect-rules.sh
LOGFILE=/opt/var/log/xray.log
KILLSWITCH=/opt/etc/xray/killswitch

killswitch_on() {
  [ -f "$KILLSWITCH" ] || return 1
  grep -qi '^[[:space:]]*on[[:space:]]*$' "$KILLSWITCH"
}

pid_alive() {
  p=$(cat "$1" 2>/dev/null)
  case "$p" in ''|*[!0-9]*) return 1 ;; esac
  kill -0 "$p" 2>/dev/null
}

stop_fallback() {
  p=$(cat "$FALLBACK_PID" 2>/dev/null)
  case "$p" in
    ''|*[!0-9]*) ;;
    *) kill "$p" 2>/dev/null; sleep 1; kill -9 "$p" 2>/dev/null || true ;;
  esac
  rm -f "$FALLBACK_PID"
}

start_fallback() {
  [ -x "$BIN" ] && [ -f "$FALLBACK_CONF" ] || return 1
  "$BIN" run -c "$FALLBACK_CONF" >> "$LOGFILE" 2>&1 &
  echo $! > "$FALLBACK_PID"
  sleep 1
  pid_alive "$FALLBACK_PID"
}

# Ротация лога xray: flash на Keenetic маленький (98 МБ), access-log
# пишет ~0.6 МБ/час. При превышении 2 МБ оставляем хвост 200 КБ и
# перезаписываем файл на месте (xray держит тот же inode, O_APPEND).
if [ -f "$LOGFILE" ] && [ "$(wc -c < "$LOGFILE" 2>/dev/null || echo 0)" -gt 2097152 ]; then
  tail -c 204800 "$LOGFILE" > "$LOGFILE.tmp" 2>/dev/null && \
    cat "$LOGFILE.tmp" > "$LOGFILE" && rm -f "$LOGFILE.tmp"
fi

if pid_alive "$PIDFILE"; then
  if pid_alive "$FALLBACK_PID"; then
    stop_fallback
  fi
  exit 0
fi

"$INIT" start >/dev/null 2>&1
sleep 1

if pid_alive "$PIDFILE"; then
  if pid_alive "$FALLBACK_PID"; then
    stop_fallback
  fi
  exit 0
fi

# Основной xray поднять не удалось.
if killswitch_on; then
  if ! pid_alive "$FALLBACK_PID"; then
    rm -f "$FALLBACK_PID"
    start_fallback || rm -f "$FALLBACK_PID"
  fi
  # Резервный xray режет домены из списка в block и пускает остальное direct.
  # Если и он не поднялся — REDIRECT остаётся: трафик 80/443 уходит в мёртвый
  # порт и рвётся, утечки на сайты из VPN-списка нет.
  [ -x "$RULES" ] && "$RULES" up >/dev/null 2>&1
else
  stop_fallback
  [ -x "$RULES" ] && "$RULES" down >/dev/null 2>&1
fi
exit 0
