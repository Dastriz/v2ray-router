#!/bin/sh
# Собирает /opt/etc/xray/config.json из domains.txt и outbound.json,
# а также /opt/etc/xray/config.killswitch.json для аварийного режима.
# domains.txt     — список доменов, которые идут через VPN (proxy).
# outbound.json   — один объект outbound'а proxy (VLESS/REALITY/xhttp и т.п.).
#
# LAN-трафик заворачивается в xray через iptables REDIRECT (nat PREROUTING) на :12345.
# Xray смотрит SNI (destOverride + routeOnly=true): домен используется только для
# маршрутизации, адрес назначения не подменяется. Домены из списка -> proxy,
# WARP-эндпоинт (cloudflareclient.com) не входит в список -> direct.
# Через VLESS WARP-эндпоинт не пускаем: выход отдаёт TLS unexpected EOF.
#
# config.killswitch.json — резервный конфиг без VPN: домены из списка уходят
# в block (доступ к ним рвётся, прямого выхода нет), остальное — direct.
# Его поднимает watchdog, если основной xray не стартует, при kill switch = on.
set -e

DIR=/opt/etc/xray
LIST="$DIR/domains.txt"
OUTBOUND="$DIR/outbound.json"
OUT="$DIR/config.json"
KS_OUT="$DIR/config.killswitch.json"
XRAY=/opt/sbin/xray

[ -f "$LIST" ] || { echo "нет $LIST" >&2; exit 1; }
[ -f "$OUTBOUND" ] || { echo "нет $OUTBOUND" >&2; exit 1; }

domains_awk() {
  awk '
    { sub(/\r$/, ""); gsub(/^[ \t]+|[ \t]+$/, "") }
    /^$/ || /^#/ { next }
    {
      entry = $0
      if (entry !~ /^(domain|full|keyword|regexp):/) entry = "domain:" entry
      # JSON-экранирование: regexp:/keyword: могут содержать \, кавычки
      gsub(/\\/, "\\\\", entry)
      gsub(/"/, "\\\"", entry)
      if (n++) printf ",\n"
      printf "          \"%s\"", entry
    }
    END {
      if (n) printf "\n"
    }
  ' "$LIST"
}

build_normal() {
  tmp="$OUT.tmp.json"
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
        "routeOnly": true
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

    domains_awk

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
  } > "$tmp"

  if ! "$XRAY" run -test -c "$tmp" >/dev/null 2>&1; then
    echo "xray: config.json не прошёл проверку, оставляю старый" >&2
    "$XRAY" run -test -c "$tmp" >&2 || true
    rm -f "$tmp"
    return 1
  fi
  # не подменяем config.json, пока не собран и killswitch-конфиг — пара атомарна
}

build_killswitch() {
  tmp="$KS_OUT.tmp.json"
  {
    cat <<'EOF_KS_HEAD'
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
        "routeOnly": true
      }
    }
  ],
  "outbounds": [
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
        "inboundTag": ["transparent"],
        "domain": [
EOF_KS_HEAD

    domains_awk

    cat <<'EOF_KS_TAIL'
        ],
        "outboundTag": "block"
      },
      {
        "type": "field",
        "inboundTag": ["transparent"],
        "outboundTag": "direct"
      }
    ]
  }
}
EOF_KS_TAIL
  } > "$tmp"

  if ! "$XRAY" run -test -c "$tmp" >/dev/null 2>&1; then
    echo "xray: config.killswitch.json не прошёл проверку" >&2
    "$XRAY" run -test -c "$tmp" >&2 || true
    rm -f "$tmp"
    return 1
  fi
}

build_normal
build_killswitch
mv "$OUT.tmp.json" "$OUT"
mv "$KS_OUT.tmp.json" "$KS_OUT"

COUNT=$(awk '{ sub(/\r$/, ""); gsub(/^[ \t]+|[ \t]+$/, "") } /^$/ || /^#/ { next } { n++ } END { print n+0 }' "$LIST")
echo "xray: config.json и config.killswitch.json обновлены, доменов: $COUNT"
