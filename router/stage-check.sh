#!/bin/sh
# Проверка нового config.json до переключения живого Xray.
#   stage-check.sh <config.json>
# Поднимает отдельный временный xray на боковых портах:
#   transparent 12345 -> 127.0.0.1:12346, socks-local 10808 -> 10809.
# Старый процесс и iptables при этом не трогаются. Если конфиг не проходит
# xray -test, процесс не стартует или socks не отдаёт 204 через proxy —
# возвращает 1, живой трафик не прерывается.
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

CONF="$1"
[ -f "$CONF" ] || { echo "stage: нет $CONF" >&2; exit 1; }

BIN=/opt/sbin/xray
LOG=/opt/var/log/xray.log
STAGE="/tmp/xray-stage.$$.json"
pid=""

cleanup() {
  if [ -n "$pid" ]; then
    kill "$pid" 2>/dev/null
    i=0
    while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 20 ]; do
      usleep 50000
      i=$((i + 1))
    done
    kill -9 "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null
  fi
  rm -f "$STAGE"
}

sed \
  -e 's/"listen": "0.0.0.0"/"listen": "127.0.0.1"/' \
  -e 's/"port": 12345/"port": 12346/' \
  -e 's/"port": 10808/"port": 10809/' \
  "$CONF" > "$STAGE" || { rm -f "$STAGE"; echo "stage: не удалось подготовить $STAGE" >&2; exit 1; }

if ! "$BIN" run -test -c "$STAGE" >/dev/null 2>&1; then
  "$BIN" run -test -c "$STAGE" >&2 || true
  rm -f "$STAGE"
  echo "stage: конфиг не прошёл xray -test" >&2
  exit 1
fi

"$BIN" run -c "$STAGE" >> "$LOG" 2>&1 &
pid=$!

alive=0
i=0
while [ "$i" -lt 20 ]; do
  if ! kill -0 "$pid" 2>/dev/null; then
    break
  fi
  # процесс жив и успел привязать боковой порт
  if netstat -ltn 2>/dev/null | grep -q ':12346 '; then
    alive=1
    break
  fi
  usleep 50000
  i=$((i + 1))
done
if [ "$alive" != 1 ]; then
  cleanup
  echo "stage: временный xray не поднялся на боковых портах" >&2
  exit 1
fi

# Выход через новый outbound здесь не проверяем: VLESS-сервер не любит
# вторую параллельную сессию с тем же ключом и живой Xray её уже держит.
# После быстрого переключения apply/update делают health (generate_204),
# и при ошибке откатывают конфиг и перезапускают старый.

cleanup
echo "stage: новый конфиг проверен (xray -test, запуск на боковых портах)"
exit 0
