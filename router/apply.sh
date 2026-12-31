#!/bin/sh
# Атомарно применяет новый outbound.json или domains.txt на роутере.
#   apply.sh outbound <newfile>
#   apply.sh domains  <newfile>
# Гарантии:
#  - один apply за раз (lock), протухший lock (pid мёртв) снимается;
#  - перед подменой бэкап в /opt/etc/xray/backup/<ts>/ и pending-маркер;
#    если процесс оборвался, watchdog откатит цель по маркеру;
#  - после рестарта проверка: xray жив + реальный запрос через VPN;
#  - при ошибке проверки/рестарта/сборки конфига — откат к прежнему;
#  - после успеха снимок в /opt/etc/xray/good/ (последняя рабочая конфигурация).
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
GEN=$DIR/gen-config.sh
INIT=/opt/etc/init.d/S24xray
BACK=$DIR/backup
GOOD=$DIR/good
RUNDIR=/opt/var/run
LOCK=$RUNDIR/xray-apply.lock
PENDING=$RUNDIR/xray-apply.pending
CURL=/opt/bin/curl

kind="$1"
src="$2"
case "$kind" in
  outbound) target="$DIR/outbound.json" ;;
  domains)  target="$DIR/domains.txt" ;;
  *) echo "usage: $0 outbound|domains <newfile>" >&2; exit 2 ;;
esac
[ -f "$src" ] || { echo "apply: нет файла $src" >&2; exit 2; }

# --- lock: один apply за раз; протухший lock (pid мёртв) снимаем
mkdir -p "$RUNDIR"
if ! mkdir "$LOCK" 2>/dev/null; then
  owner=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$owner" ] && kill -0 "$owner" 2>/dev/null; then
    echo "apply: уже идёт другая операция (pid $owner)" >&2
    exit 1
  fi
  rm -rf "$LOCK"
  mkdir "$LOCK" || { echo "apply: не удалось взять lock" >&2; exit 1; }
fi
echo $$ > "$LOCK/pid"

INTERRUPTED=0
cleanup() {
  # при обрыве по сигналу pending остаётся — watchdog откатит цель из бэкапа
  [ "$INTERRUPTED" = 1 ] || rm -f "$PENDING"
  rm -rf "$LOCK"
}
trap cleanup EXIT
trap 'INTERRUPTED=1; exit 1' INT TERM

ts=$(date +%Y%m%d-%H%M%S)
bd="$BACK/$ts"
mkdir -p "$bd" || { echo "apply: не удалось создать $bd" >&2; exit 1; }
[ -f "$target" ] && cp "$target" "$bd/$(basename "$target")"
[ -f "$DIR/config.json" ] && cp "$DIR/config.json" "$bd/config.json"
[ -f "$DIR/config.killswitch.json" ] && cp "$DIR/config.killswitch.json" "$bd/config.killswitch.json"
# для watchdog: что и откуда откатывать, если apply оборвётся
printf 'kind=%s\ntarget=%s\nbackup=%s\n' "$kind" "$target" "$bd" > "$PENDING"

new="$target.new.$$"
tr -d '\r' < "$src" > "$new" || { rm -f "$new"; echo "apply: не удалось прочитать $src" >&2; exit 1; }

if [ "$kind" = domains ]; then
  # в списке доменов не должно быть кавычек и пробелов внутри записи
  if grep -v '^[[:space:]]*#' "$new" | grep -v '^[[:space:]]*$' | grep -q '[[:space:]]'; then
    echo "apply: в списке доменов пробел внутри строки" >&2
    rm -f "$new"
    exit 1
  fi
  if grep -v '^[[:space:]]*#' "$new" | grep -q '"'; then
    echo "apply: в списке доменов кавычка" >&2
    rm -f "$new"
    exit 1
  fi
fi

health_check() {
  # реальный запрос через VPN: socks-local всегда идёт в proxy.
  # После перезапуска VLESS-выход может не отдавать новую сессию несколько
  # секунд, пока не отпустит прежнюю, поэтому ждём до ~36 секунд.
  i=0
  while [ $i -lt 18 ]; do
    code=$("$CURL" -s -o /dev/null -w '%{http_code}' -m 8 \
      --socks5-hostname 127.0.0.1:10808 https://www.gstatic.com/generate_204 2>/dev/null)
    [ "$code" = "204" ] && return 0
    i=$((i + 1))
    sleep 2
  done
  return 1
}

live_alive() {
  [ -f /opt/var/run/xray.pid ] || return 1
  p=$(cat /opt/var/run/xray.pid 2>/dev/null)
  case "$p" in ''|*[!0-9]*) return 1 ;; esac
  kill -0 "$p" 2>/dev/null
}

rollback() {
  if [ -f "$bd/$(basename "$target")" ]; then
    cp "$bd/$(basename "$target")" "$target"
  fi
  [ -f "$bd/config.json" ] && cp "$bd/config.json" "$DIR/config.json"
  [ -f "$bd/config.killswitch.json" ] && cp "$bd/config.killswitch.json" "$DIR/config.killswitch.json"
  # если живой xray ещё работает — не трогаем его, трафик не прерывается
  if ! live_alive; then
    "$GEN" >/dev/null 2>&1 || true
    "$INIT" restart >/dev/null 2>&1 || true
  fi
  echo "apply: откат к прежнему $kind" >&2
}

mv "$new" "$target" || { rm -f "$new"; echo "apply: не удалось записать $target" >&2; exit 1; }

if ! "$GEN"; then
  rollback
  exit 1
fi

# Проверка нового конфига на боковых портах, без остановки живого xray.
if ! "$DIR/stage-check.sh" "$DIR/config.json"; then
  echo "apply: новый конфиг не прошёл проверку, откат" >&2
  rollback
  exit 1
fi

if ! "$INIT" restart; then
  echo "apply: xray не поднялся с новым $kind, откат" >&2
  rollback
  exit 1
fi

if ! health_check; then
  echo "apply: VPN не отвечает после применения $kind, откат" >&2
  rollback
  exit 1
fi

# последняя рабочая конфигурация
mkdir -p "$GOOD"
cp "$DIR/domains.txt" "$GOOD/domains.txt" 2>/dev/null || true
cp "$DIR/outbound.json" "$GOOD/outbound.json" 2>/dev/null || true
cp "$DIR/config.json" "$GOOD/config.json" 2>/dev/null || true
cp "$DIR/config.killswitch.json" "$GOOD/config.killswitch.json" 2>/dev/null || true
date +%Y-%m-%dT%H:%M:%S > "$GOOD/stamp"

# держим последние 10 бэкапов
i=0
for d in $(ls -1dt "$BACK"/* 2>/dev/null); do
  i=$((i + 1))
  [ "$i" -gt 10 ] && rm -rf "$d"
done

echo "apply: $kind применён (бэкап $bd)"
exit 0
