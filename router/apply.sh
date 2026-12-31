#!/bin/sh
# Атомарно применяет новый outbound.json или domains.txt на роутере.
#   apply.sh outbound <newfile>
#   apply.sh domains  <newfile>
# Перед подменой делает бэкап в /opt/etc/xray/backup/<ts>/.
# Если gen-config.sh (xray -test) или перезапуск S24xray не удался —
# возвращает прежний файл, пересобирает конфиг и поднимает xray обратно.
PATH=/opt/sbin:/opt/bin:/opt/usr/sbin:/opt/usr/bin:/usr/sbin:/usr/bin:/sbin:/bin

DIR=/opt/etc/xray
GEN=$DIR/gen-config.sh
INIT=/opt/etc/init.d/S24xray
BACK=$DIR/backup

kind="$1"
src="$2"
case "$kind" in
  outbound) target="$DIR/outbound.json" ;;
  domains)  target="$DIR/domains.txt" ;;
  *) echo "usage: $0 outbound|domains <newfile>" >&2; exit 2 ;;
esac
[ -f "$src" ] || { echo "apply: нет файла $src" >&2; exit 2; }

ts=$(date +%Y%m%d-%H%M%S)
bd="$BACK/$ts"
mkdir -p "$bd" || { echo "apply: не удалось создать $bd" >&2; exit 1; }
[ -f "$target" ] && cp "$target" "$bd/$(basename "$target")"
[ -f "$DIR/config.json" ] && cp "$DIR/config.json" "$bd/config.json"
[ -f "$DIR/config.killswitch.json" ] && cp "$DIR/config.killswitch.json" "$bd/config.killswitch.json"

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

rollback() {
  if [ -f "$bd/$(basename "$target")" ]; then
    cp "$bd/$(basename "$target")" "$target"
  fi
  "$GEN" >/dev/null 2>&1 || true
  echo "apply: откат к прежнему $kind" >&2
}

mv "$new" "$target" || { rm -f "$new"; echo "apply: не удалось записать $target" >&2; exit 1; }

if ! "$GEN"; then
  rollback
  exit 1
fi

if ! "$INIT" restart; then
  echo "apply: xray не поднялся с новым $kind, откат" >&2
  rollback
  "$INIT" restart >/dev/null 2>&1 || true
  exit 1
fi

# держим последние 10 бэкапов
i=0
for d in $(ls -1dt "$BACK"/* 2>/dev/null); do
  i=$((i + 1))
  [ "$i" -gt 10 ] && rm -rf "$d"
done

echo "apply: $kind применён (бэкап $bd)"
exit 0
