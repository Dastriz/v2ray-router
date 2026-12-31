#!/bin/sh
# Cron-сторож: если xray упал — поднять. Если поднять не вышло:
#   kill switch on  — поднять резервный xray (config.killswitch.json):
#                     домены из списка в block, остальное direct;
#                     если и он не стартует — REDIRECT оставить (fail closed);
#   kill switch off — снять REDIRECT, чтобы LAN не осталась без интернета.
# Кроме того:
#  - если остался pending-маркер оборванного apply — откатить цель из бэкапа;
#  - если конфиг не проходит xray -test — вернуть good/ (последняя рабочая);
#  - подчистить старые временные файлы в /tmp и /opt/etc/xray.
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
CONF=$DIR/config.json
GOOD=$DIR/good
PIDFILE=/opt/var/run/xray.pid
FALLBACK_PID=/opt/var/run/xray-ks.pid
APPLY_PENDING=/opt/var/run/xray-apply.pending
APPLY_LOCK=/opt/var/run/xray-apply.lock
UPDATE_PENDING=/opt/var/run/xray-update.pending
HOOK=/opt/etc/ndm/netfilter.d/120-xray-redirect.sh
CRON=/opt/etc/cron.1min/xray-watchdog.sh
BIN=/opt/sbin/xray
FALLBACK_CONF=$DIR/config.killswitch.json
INIT=/opt/etc/init.d/S24xray
RULES=$DIR/redirect-rules.sh
LOGFILE=/opt/var/log/xray.log
RECOVERY_LOG=/opt/var/log/xray-recovery.log
KILLSWITCH=$DIR/killswitch

killswitch_on() {
  [ -f "$KILLSWITCH" ] || return 1
  grep -qi '^[[:space:]]*on[[:space:]]*$' "$KILLSWITCH"
}

pid_alive() {
  p=$(cat "$1" 2>/dev/null)
  case "$p" in ''|*[!0-9]*) return 1 ;; esac
  kill -0 "$p" 2>/dev/null
}

# NDM пересобирает таблицы iptables (в т.ч. filter) и может снести наши правила
# без вызова nat-хука. Проверяем весь набор: REDIRECT в nat, защита порта 12345
# от прямого доступа из LAN, блокировка IPv6-обхода (Teredo/6in4).
rules_ok() {
  iptables -w -t nat -C PREROUTING -i br0 -j XRAY_REDIRECT 2>/dev/null || return 1
  iptables -w -t nat -C XRAY_REDIRECT -p tcp -m multiport --dports 80,443 \
    -j REDIRECT --to-ports 12345 2>/dev/null || return 1
  iptables -w -t nat -C XRAY_REDIRECT -p udp --dport 443 \
    -j REDIRECT --to-ports 12345 2>/dev/null || return 1
  iptables -w -C INPUT -i br0 -p tcp --dport 12345 \
    -m conntrack ! --ctstate DNAT -j DROP 2>/dev/null || return 1
  iptables -w -C FORWARD -i br0 -p udp --dport 3544 -j DROP 2>/dev/null || return 1
  iptables -w -C FORWARD -i br0 -p 41 -j DROP 2>/dev/null || return 1
  return 0
}

ensure_rules() {
  if ! rules_ok; then
    if [ -x "$RULES" ] && "$RULES" up >/dev/null 2>&1; then
      echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: правила iptables восстановлены (nat/filter)" >> "$RECOVERY_LOG"
    else
      echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: НЕ удалось восстановить правила iptables" >> "$RECOVERY_LOG"
    fi
  fi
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

# --- 1. оборванный apply: pending есть, а процесс-владелец мёртв -> откат
if [ -f "$APPLY_PENDING" ]; then
  lockpid=$(cat "$APPLY_LOCK/pid" 2>/dev/null)
  if [ -z "$lockpid" ] || ! kill -0 "$lockpid" 2>/dev/null; then
    target=$(sed -n 's/^target=//p' "$APPLY_PENDING" | head -n 1)
    backup=$(sed -n 's/^backup=//p' "$APPLY_PENDING" | head -n 1)
    case "$target" in
      "$DIR/outbound.json"|"$DIR/domains.txt") ;;
      *) target="" ;;
    esac
    rolled=0
    if [ -n "$target" ] && [ -n "$backup" ] && [ -f "$backup/$(basename "$target")" ]; then
      if cp "$backup/$(basename "$target")" "$target" \
         && "$DIR/gen-config.sh" >/dev/null 2>&1 \
         && "$INIT" restart >/dev/null 2>&1 \
         && pid_alive "$PIDFILE"; then
        rolled=1
        echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: оборванный apply откатан ($target из $backup)" >> "$RECOVERY_LOG"
      fi
    fi
    rm -rf "$APPLY_LOCK"
    if [ "$rolled" = 1 ]; then
      rm -f "$APPLY_PENDING"
    else
      echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: откат оборванного apply не удался, повтор на следующем цикле" >> "$RECOVERY_LOG"
    fi
  fi
fi

# --- 1b. оборванный update скриптов (SIGKILL): pending есть, владелец мёртв
if [ -f "$UPDATE_PENDING" ]; then
  lockpid=$(cat "$APPLY_LOCK/pid" 2>/dev/null)
  if [ -z "$lockpid" ] || ! kill -0 "$lockpid" 2>/dev/null; then
    backup=$(sed -n 's/^backup=//p' "$UPDATE_PENDING" | head -n 1)
    restored=0
    restore_file() {
      cp "$1" "$2.new.$$" && chmod +x "$2.new.$$" && mv "$2.new.$$" "$2"
    }
    if [ -n "$backup" ] && [ -d "$backup" ]; then
      for f in gen-config.sh apply.sh stage-check.sh redirect-rules.sh watchdog.sh killswitch.sh restore.sh xray-ai install.sh uninstall.sh update.sh; do
        [ -f "$backup/$f" ] && restore_file "$backup/$f" "$DIR/$f"
      done
      [ -f "$backup/S24xray" ] && restore_file "$backup/S24xray" "$INIT"
      [ -f "$backup/120-xray-redirect.sh" ] && restore_file "$backup/120-xray-redirect.sh" "$HOOK"
      if [ -f "$backup/watchdog-cron.sh" ]; then
        restore_file "$backup/watchdog-cron.sh" "$DIR/watchdog.sh"
        restore_file "$backup/watchdog-cron.sh" "$CRON"
      fi
      if "$DIR/gen-config.sh" >/dev/null 2>&1 \
         && "$INIT" restart >/dev/null 2>&1 \
         && pid_alive "$PIDFILE"; then
        restored=1
        echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: оборванный update откатан из $backup" >> "$RECOVERY_LOG"
      fi
    fi
    rm -rf "$APPLY_LOCK"
    if [ "$restored" = 1 ]; then
      rm -f "$UPDATE_PENDING"
    else
      echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: откат оборванного update не удался, повтор на следующем цикле" >> "$RECOVERY_LOG"
    fi
  fi
fi

# --- 2. чистка старых временных файлов (брошенные загрузки/новые версии)
find /tmp -maxdepth 1 \( -name '*.b64' -o -name 'vpntool-*' -o -name 'ks-*' -o -name 'v2ray-push-*' \) -mmin +30 2>/dev/null | while read -r p; do
  rm -rf "$p"
done
find "$DIR" -maxdepth 1 \( -name '*.new.*' -o -name '*.tmp' -o -name '*.tmp.*' \) -mmin +30 2>/dev/null | while read -r p; do
  rm -f "$p"
done

if pid_alive "$PIDFILE"; then
  if pid_alive "$FALLBACK_PID"; then
    stop_fallback
  fi
  ensure_rules
  exit 0
fi

"$INIT" start >/dev/null 2>&1
sleep 1

# --- 3. не поднялся -> вернуть последнюю рабочую конфигурацию good/
if ! pid_alive "$PIDFILE"; then
  if [ -f "$GOOD/outbound.json" ] && [ -f "$GOOD/domains.txt" ]; then
    cp "$GOOD/domains.txt" "$DIR/domains.txt"
    cp "$GOOD/outbound.json" "$DIR/outbound.json"
    "$DIR/gen-config.sh" >/dev/null 2>&1 || true
    "$INIT" start >/dev/null 2>&1 || true
    sleep 1
    if pid_alive "$PIDFILE"; then
      echo "$(date '+%Y-%m-%d %H:%M:%S') watchdog: восстановлен good/ ($(cat "$GOOD/stamp" 2>/dev/null))" >> "$RECOVERY_LOG"
    fi
  fi
fi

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
  ensure_rules
else
  stop_fallback
  [ -x "$RULES" ] && "$RULES" down >/dev/null 2>&1
fi
exit 0
