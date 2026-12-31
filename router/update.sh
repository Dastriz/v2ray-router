#!/bin/sh
# Атомарное обновление скриптов роутера из подготовленного каталога.
#   update.sh <staging_dir>
# Каталог содержит файлы из router/ (загружены с ПК с проверкой md5).
# Скрипты копируются в /opt/etc/xray/, init, NDM-хук и cron, затем
# gen-config.sh (xray -test), рестарт и проверка VPN через socks-local.
# При любой ошибке — откат скриптов из backup/scripts-<ts>/.
# outbound.json и domains.txt НЕ трогаются.
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
SRC="$1"
[ -d "$SRC" ] || { echo "update: нет каталога $SRC" >&2; exit 2; }

INIT=/opt/etc/init.d/S24xray
HOOK=/opt/etc/ndm/netfilter.d/120-xray-redirect.sh
CRON=/opt/etc/cron.1min/xray-watchdog.sh
BACK=$DIR/backup
GOOD=$DIR/good
RUNDIR=/opt/var/run
LOCK=$RUNDIR/xray-apply.lock
UPDATE_PENDING=$RUNDIR/xray-update.pending
TSP=$(date +%Y%m%d-%H%M%S)
BD="$BACK/scripts-$TSP"

# набор скриптов (всё, кроме данных: domains.txt, outbound*.json)
FILES="gen-config.sh apply.sh stage-check.sh redirect-rules.sh watchdog.sh killswitch.sh restore.sh xray-ai install.sh uninstall.sh update.sh"
for f in $FILES S24xray 120-xray-redirect.sh; do
  [ -s "$SRC/$f" ] || { echo "update: в каталоге нет или пуст $f" >&2; exit 1; }
done

mkdir -p "$RUNDIR"
if ! mkdir "$LOCK" 2>/dev/null; then
  owner=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$owner" ] && kill -0 "$owner" 2>/dev/null; then
    echo "update: уже идёт другая операция (pid $owner)" >&2
    exit 1
  fi
  rm -rf "$LOCK"
  mkdir "$LOCK" || { echo "update: не удалось взять lock" >&2; exit 1; }
fi
echo $$ > "$LOCK/pid"

SUCCESS=0
ROLLED_BACK=0
cleanup() {
  rc=$?
  # любой выход без успеха (ошибка или SIGINT/SIGTERM) откатывает скрипты
  if [ "$SUCCESS" != 1 ] && [ "$ROLLED_BACK" != 1 ] && [ -d "$BD" ]; then
    rollback_scripts
  fi
  # pending остаётся только при жёстком обрыве (SIGKILL) — его подхватит watchdog
  if [ "$SUCCESS" = 1 ] || [ "$ROLLED_BACK" = 1 ]; then
    rm -f "$UPDATE_PENDING"
  fi
  rm -rf "$LOCK"
}
trap cleanup EXIT
trap 'exit 1' INT TERM

# бэкап текущих скриптов
mkdir -p "$BD"
for f in $FILES; do [ -f "$DIR/$f" ] && cp "$DIR/$f" "$BD/$f"; done
[ -f "$INIT" ] && cp "$INIT" "$BD/S24xray"
[ -f "$HOOK" ] && cp "$HOOK" "$BD/120-xray-redirect.sh"
[ -f "$DIR/watchdog.sh" ] && cp "$DIR/watchdog.sh" "$BD/watchdog-cron.sh"
[ -d "$BD" ] || { echo "update: не удалось создать бэкап $BD" >&2; exit 1; }
printf 'backup=%s\n' "$BD" > "$UPDATE_PENDING"

# атомарная установка каждого файла: .new -> mv
put() {
  src="$1"; dst="$2"
  cp "$src" "$dst.new.$$" && chmod +x "$dst.new.$$" && mv "$dst.new.$$" "$dst"
}

live_alive() {
  [ -f /opt/var/run/xray.pid ] || return 1
  p=$(cat /opt/var/run/xray.pid 2>/dev/null)
  case "$p" in ''|*[!0-9]*) return 1 ;; esac
  kill -0 "$p" 2>/dev/null
}

rollback_scripts() {
  for f in $FILES; do
    [ -f "$BD/$f" ] && put "$BD/$f" "$DIR/$f"
  done
  [ -f "$BD/S24xray" ] && put "$BD/S24xray" "$INIT"
  [ -f "$BD/120-xray-redirect.sh" ] && put "$BD/120-xray-redirect.sh" "$HOOK"
  [ -f "$DIR/watchdog.sh" ] && put "$DIR/watchdog.sh" "$CRON"
  "$DIR/gen-config.sh" >/dev/null 2>&1 || true
  # живой xray до перезапуска не трогали — перезапускаем только если он мёртв
  if ! live_alive; then
    "$INIT" restart >/dev/null 2>&1 || true
  fi
  ROLLED_BACK=1
  echo "update: откат скриптов из $BD" >&2
}

for f in $FILES; do
  put "$SRC/$f" "$DIR/$f" || { echo "update: не удалось установить $f" >&2; rollback_scripts; exit 1; }
done
put "$SRC/S24xray" "$INIT" || { rollback_scripts; exit 1; }
put "$SRC/120-xray-redirect.sh" "$HOOK" || { rollback_scripts; exit 1; }
put "$DIR/watchdog.sh" "$CRON" || { rollback_scripts; exit 1; }
mkdir -p /opt/etc/cron.1min /opt/etc/ndm/netfilter.d

if ! "$DIR/gen-config.sh"; then
  rollback_scripts
  exit 1
fi

if ! "$DIR/stage-check.sh" "$DIR/config.json"; then
  echo "update: новый конфиг не прошёл проверку на боковых портах" >&2
  rollback_scripts
  exit 1
fi

if ! "$INIT" restart; then
  echo "update: xray не поднялся после обновления скриптов" >&2
  rollback_scripts
  exit 1
fi

health_check() {
  # VLESS-выход после перезапуска может несколько секунд не отдавать новую
  # сессию — даём до ~36 секунд, чтобы не откатывать рабочие скрипты зря.
  i=0
  while [ $i -lt 18 ]; do
    code=$(/opt/bin/curl -s -o /dev/null -w '%{http_code}' -m 8 \
      --socks5-hostname 127.0.0.1:10808 https://www.gstatic.com/generate_204 2>/dev/null)
    [ "$code" = "204" ] && return 0
    i=$((i + 1))
    sleep 2
  done
  return 1
}

if ! health_check; then
  echo "update: VPN не отвечает после обновления скриптов" >&2
  rollback_scripts
  exit 1
fi

# обновить снимок последней рабочей конфигурации
mkdir -p "$GOOD"
cp "$DIR/domains.txt" "$GOOD/domains.txt" 2>/dev/null || true
cp "$DIR/outbound.json" "$GOOD/outbound.json" 2>/dev/null || true
cp "$DIR/config.json" "$GOOD/config.json" 2>/dev/null || true
cp "$DIR/config.killswitch.json" "$GOOD/config.killswitch.json" 2>/dev/null || true
date +%Y-%m-%dT%H:%M:%S > "$GOOD/stamp"

SUCCESS=1
echo "update: скрипты установлены (бэкап $BD)"
exit 0
