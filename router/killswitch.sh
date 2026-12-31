#!/bin/sh
# Kill switch для сайтов из domains.txt (VPN-список).
#   killswitch.sh on     — при падении Xray сайты из списка блокируются (block),
#                          остальное идёт direct; если резервный Xray не поднять,
#                          REDIRECT остаётся (fail closed, без утечки)
#   killswitch.sh off    — при падении Xray REDIRECT снимается (LAN напрямую)
#   killswitch.sh status — on|off
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
FLAG=$DIR/killswitch
RULES=$DIR/redirect-rules.sh
GEN=$DIR/gen-config.sh
INIT=/opt/etc/init.d/S24xray
FALLBACK_PID=/opt/var/run/xray-ks.pid

stop_fallback() {
  p=$(cat "$FALLBACK_PID" 2>/dev/null)
  case "$p" in
    ''|*[!0-9]*) ;;
    *) kill "$p" 2>/dev/null; sleep 1; kill -9 "$p" 2>/dev/null || true ;;
  esac
  rm -f "$FALLBACK_PID"
}

case "$1" in
  on)
    # обновить резервный конфиг под текущий список доменов; без свежего
    # killswitch-конфига включать защиту нельзя — новые домены утекут direct
    if [ -x "$GEN" ] && ! "$GEN" >/dev/null 2>&1; then
      echo "killswitch: не удалось пересобрать конфиг, kill switch не включён" >&2
      exit 1
    fi
    printf 'on\n' > "$FLAG" || { echo "killswitch: не удалось записать $FLAG" >&2; exit 1; }
    [ -x "$RULES" ] && "$RULES" up
    echo "killswitch: on"
    ;;
  off)
    printf 'off\n' > "$FLAG" || { echo "killswitch: не удалось записать $FLAG" >&2; exit 1; }
    stop_fallback
    # Если основной xray не запущен, снимаем REDIRECT, чтобы LAN не осталась без интернета.
    if [ -x "$INIT" ] && "$INIT" status >/dev/null 2>&1; then
      :
    else
      [ -x "$RULES" ] && "$RULES" down
    fi
    echo "killswitch: off"
    ;;
  status)
    if [ -f "$FLAG" ] && grep -qi '^[[:space:]]*on[[:space:]]*$' "$FLAG"; then
      echo on
    else
      echo off
    fi
    ;;
  *)
    echo "usage: $0 on|off|status" >&2
    exit 1
    ;;
esac
