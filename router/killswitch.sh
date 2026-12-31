#!/bin/sh
# Kill switch для сайтов из domains.txt (VPN-список).
#   killswitch.sh on     — при падении Xray правила REDIRECT остаются, прямой утечки нет
#   killswitch.sh off    — при падении Xray правила снимаются (LAN в интернет напрямую)
#   killswitch.sh status — on|off
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
FLAG=$DIR/killswitch
RULES=$DIR/redirect-rules.sh
INIT=/opt/etc/init.d/S24xray

case "$1" in
  on)
    printf 'on\n' > "$FLAG" || { echo "killswitch: не удалось записать $FLAG" >&2; exit 1; }
    [ -x "$RULES" ] && "$RULES" up
    echo "killswitch: on"
    ;;
  off)
    printf 'off\n' > "$FLAG" || { echo "killswitch: не удалось записать $FLAG" >&2; exit 1; }
    # Если xray не запущен, снимаем REDIRECT, чтобы LAN не осталась без интернета.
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
