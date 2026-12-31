#!/bin/sh
# Восстановление рабочей конфигурации на роутере.
#   restore.sh            — вернуть последнюю рабочую (good/)
#   restore.sh backup <ts> — вернуть из /opt/etc/xray/backup/<ts>
#   restore.sh list       — показать good и последние бэкапы
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
GOOD=$DIR/good
BACK=$DIR/backup
GEN=$DIR/gen-config.sh
INIT=/opt/etc/init.d/S24xray
LOCK=/opt/var/run/xray-apply.lock

case "$1" in
  list)
    echo "good: $(cat "$GOOD/stamp" 2>/dev/null || echo нет)"
    for d in $(ls -1dt "$BACK"/* 2>/dev/null | head -10); do
      echo "backup: $(basename "$d")"
    done
    exit 0
    ;;
  backup)
    src="$BACK/$2"
    if [ -z "$2" ] || [ ! -d "$src" ]; then
      echo "restore: нет бэкапа $2" >&2
      exit 1
    fi
    ;;
  ""|good)
    src="$GOOD"
    if [ ! -f "$src/domains.txt" ] || [ ! -f "$src/outbound.json" ]; then
      echo "restore: нет сохранённой рабочей конфигурации (good/)" >&2
      exit 1
    fi
    ;;
  *)
    echo "usage: $0 [good | backup <ts> | list]" >&2
    exit 2
    ;;
esac

# берём тот же lock, что apply/update; чужую живую операцию ждём до 15 с
mkdir -p /opt/var/run
i=0
while ! mkdir "$LOCK" 2>/dev/null; do
  owner=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$owner" ] && ! kill -0 "$owner" 2>/dev/null; then
    rm -rf "$LOCK"
    continue
  fi
  if [ $i -ge 15 ]; then
    echo "restore: не дождались освобождения lock (pid ${owner:-?})" >&2
    exit 1
  fi
  sleep 1
  i=$((i + 1))
done
echo $$ > "$LOCK/pid"
cleanup() { rm -rf "$LOCK"; }
trap cleanup EXIT
trap 'exit 1' INT TERM

[ -f "$src/domains.txt" ] && cp "$src/domains.txt" "$DIR/domains.txt"
[ -f "$src/outbound.json" ] && cp "$src/outbound.json" "$DIR/outbound.json"

if ! "$GEN"; then
  echo "restore: конфиг не собрался" >&2
  exit 1
fi

if "$INIT" restart; then
  echo "restore: восстановлено из $src"
  exit 0
fi

echo "restore: xray не поднялся" >&2
exit 1
