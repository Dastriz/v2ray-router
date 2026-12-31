#!/bin/sh
# Правила перехвата LAN-трафика в xray: iptables REDIRECT (nat PREROUTING)
# для TCP 80/443 из br0 на локальный порт xray 12345.
# UDP 443 (QUIC/HTTP-3) тоже заворачиваем на локальный порт xray: UDP-сокета
# там нет, ядро отвечает ICMP port unreachable, и браузер мгновенно уходит
# на TCP (в nat-таблице DROP запрещён). Иначе Google/Cloudflare отдают
# страницу с российского IP напрямую в обход VPN.
# Xray сам решает по SNI: домен из domains.txt -> proxy, остальное -> direct.
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

CHAIN=XRAY_REDIRECT
PORT=12345

up() {
  iptables -w -t nat -N "$CHAIN" 2>/dev/null || true
  iptables -w -t nat -F "$CHAIN" || exit 1

  for net in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
    iptables -w -t nat -A "$CHAIN" -d "$net" -j RETURN
  done

  # WARP Proxy mode (MASQUE HTTP/3) ходит только UDP 443 на эндпоинты Cloudflare.
  # Его не заворачиваем в Xray (там нет UDP-сокета), пускаем напрямую.
  for net in 162.159.198.2/32 162.159.192.0/24 188.114.96.0/24 \
             188.114.97.0/24 188.114.98.0/24 188.114.99.0/24; do
    iptables -w -t nat -A "$CHAIN" -d "$net" -p udp --dport 443 \
      -j RETURN || exit 1
  done

  iptables -w -t nat -A "$CHAIN" -p udp --dport 443 \
    -j REDIRECT --to-ports "$PORT" || exit 1

  iptables -w -t nat -A "$CHAIN" -p tcp -m multiport --dports 80,443 \
    -j REDIRECT --to-ports "$PORT" || exit 1

  iptables -w -t nat -C PREROUTING -i br0 -j "$CHAIN" 2>/dev/null || \
    iptables -w -t nat -I PREROUTING 1 -i br0 -j "$CHAIN" || exit 1

  # Прямой доступ из LAN к порту xray (12345) закрыт: порт должен быть
  # доступен только соединениям, попавшим сюда через REDIRECT (ctstate DNAT).
  iptables -w -C INPUT -i br0 -p tcp --dport "$PORT" \
    -m conntrack ! --ctstate DNAT -j DROP 2>/dev/null || \
  iptables -w -I INPUT -i br0 -p tcp --dport "$PORT" \
    -m conntrack ! --ctstate DNAT -j DROP 2>/dev/null || true

  # Закрыть IPv6-обход VPN: Teredo (UDP 3544) и 6in4/6to4 (proto 41) из LAN.
  # Роутер отдаёт LAN только link-local IPv6, поэтому рабочий IPv6 у клиентов —
  # это туннель внутри IPv4 в обход REDIRECT; режем его на выходе из br0.
  iptables -w -C FORWARD -i br0 -p udp --dport 3544 -j DROP 2>/dev/null || \
    iptables -w -I FORWARD 1 -i br0 -p udp --dport 3544 -j DROP || exit 1
  iptables -w -C FORWARD -i br0 -p 41 -j DROP 2>/dev/null || \
    iptables -w -I FORWARD 1 -i br0 -p 41 -j DROP || exit 1
}

down() {
  while iptables -w -t nat -D PREROUTING -i br0 -j "$CHAIN" 2>/dev/null; do :; done
  iptables -w -t nat -F "$CHAIN" 2>/dev/null || true
  iptables -w -t nat -X "$CHAIN" 2>/dev/null || true
  while iptables -w -D INPUT -i br0 -p tcp --dport "$PORT" \
      -m conntrack ! --ctstate DNAT -j DROP 2>/dev/null; do :; done
  while iptables -w -D FORWARD -i br0 -p udp --dport 3544 -j DROP 2>/dev/null; do :; done
  while iptables -w -D FORWARD -i br0 -p 41 -j DROP 2>/dev/null; do :; done
}

case "$1" in
  up) up ;;
  down) down ;;
  *) echo "usage: $0 up|down" >&2; exit 1 ;;
esac
