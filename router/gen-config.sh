#!/bin/sh
# Собирает /opt/etc/xray/config.json из domains.txt и outbound.json.
# domains.txt     — список доменов, которые идут через VPN (proxy).
# outbound.json   — один объект outbound'а proxy (VLESS/REALITY/xhttp и т.п.).
#
# LAN-трафик заворачивается в xray через iptables REDIRECT (nat PREROUTING) на :12345.
# Xray смотрит SNI (destOverride + routeOnly=false) и пускает домены из списка
# в proxy, остальное — direct.
set -e

DIR=/opt/etc/xray
LIST="$DIR/domains.txt"
OUTBOUND="$DIR/outbound.json"
OUT="$DIR/config.json"
TMP="$OUT.tmp.json"
XRAY=/opt/sbin/xray

[ -f "$LIST" ] || { echo "нет $LIST" >&2; exit 1; }
[ -f "$OUTBOUND" ] || { echo "нет $OUTBOUND" >&2; exit 1; }

{
cat <<'EOF_HEAD'
{
  "log": {
    "loglevel": "warning"
  },
  "inbounds": [
    {
      "tag": "transparent",
      "listen": "0.0.0.0",
      "port": 12345,
      "protocol": "dokodemo-door",
      "settings": {
        "network": "tcp",
        "followRedirect": true
      },
      "sniffing": {
        "enabled": true,
        "destOverride": ["http", "tls", "quic"],
        "routeOnly": false
      }
    },
    {
      "tag": "socks-local",
      "listen": "127.0.0.1",
      "port": 10808,
      "protocol": "socks",
      "settings": {
        "auth": "noauth",
        "udp": false
      }
    }
  ],
  "outbounds": [
EOF_HEAD

cat "$OUTBOUND"

cat <<'EOF_MID'
,
    {
      "tag": "direct",
      "protocol": "freedom"
    },
    {
      "tag": "block",
      "protocol": "blackhole"
    }
  ],
  "routing": {
    "domainStrategy": "AsIs",
    "rules": [
      {
        "type": "field",
        "inboundTag": ["socks-local"],
        "outboundTag": "proxy"
      },
      {
        "type": "field",
        "inboundTag": ["transparent"],
        "domain": [
EOF_MID

awk '
  { sub(/\r$/, ""); gsub(/^[ \t]+|[ \t]+$/, "") }
  /^$/ || /^#/ { next }
  {
    gsub(/"/, "")
    entry = $0
    if (entry !~ /^(domain|full|keyword|regexp):/) entry = "domain:" entry
    if (n++) printf ",\n"
    printf "          \"%s\"", entry
  }
  END { if (n) printf "\n" }
' "$LIST"

cat <<'EOF_TAIL'
        ],
        "outboundTag": "proxy"
      },
      {
        "type": "field",
        "inboundTag": ["transparent"],
        "outboundTag": "direct"
      }
    ]
  }
}
EOF_TAIL
} > "$TMP"

if ! "$XRAY" run -test -c "$TMP" >/dev/null 2>&1; then
  echo "xray: конфиг не прошёл проверку, оставляю старый" >&2
  "$XRAY" run -test -c "$TMP" >&2 || true
  rm -f "$TMP"
  exit 1
fi

mv "$TMP" "$OUT"
COUNT=$(awk '{ sub(/\r$/, ""); gsub(/^[ \t]+|[ \t]+$/, "") } /^$/ || /^#/ { next } { n++ } END { print n+0 }' "$LIST")
echo "xray: config.json обновлён, доменов: $COUNT"
