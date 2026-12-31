# Xray VPN на Keenetic — только для выбранных сайтов (ИИ)

Маршрутизация трафика из LAN (`br0`) через VLESS/REALITY-сервер
**только для доменов из белого списка** (`domains.txt`).
Политика списка: **ИИ-сервисы, недоступные из РФ** (OpenAI, Claude,
Gemini, Grok, Perplexity, Copilot, Character.AI и т.п.). Сервисы, которые
работают из России напрямую (DeepSeek, HuggingFace и подобные), в список
не входят и идут без VPN.
Всё остальное идёт напрямую; `nfqws2` продолжает работать на прямом трафике.

В репозитории: скрипты установки/удаления на роутер, консольный инструмент
`vpntool.py`, настольная программа `V2RayRouter.exe` (Windows, исходник
`vpntool_gui.py`).

## Установка на роутер

Требуется Keenetic с установленным **Entware** на USB-накопителе (`/opt` есть,
`opkg` работает) и включённым SSH.

1. Скопируйте папку `router/` на роутер (пример для SSH-порта 222):

   ```powershell
   scp -P 222 -r router root@192.168.1.1:/tmp/v2ray-router
   ssh -p 222 root@192.168.1.1
   ```

2. На роутере выполните установщик:

   ```sh
   sh /tmp/v2ray-router/install.sh
   ```

   Скрипт сам:
   - поставит пакет `xray-core` через `opkg`, если его нет;
   - разложит скрипты в `/opt/etc/xray/`, init `/opt/etc/init.d/S24xray`,
     NDM-хук `/opt/etc/ndm/netfilter.d/120-xray-redirect.sh` и cron
     `/opt/etc/cron.1min/xray-watchdog.sh`;
   - создаст `/opt/etc/xray/outbound.json` из шаблона `outbound.example.json`
     (если файла ещё нет), `domains.txt` и включит kill switch
     (`/opt/etc/xray/killswitch` = `on`);
   - соберёт `config.json`, проверит его через `xray run -test` и запустит Xray.

3. Задайте свой VPN-ключ:
   - через программу `V2RayRouter.exe` (раздел «VPN-ключ») или
   - через `vpntool.py` (см. ниже), или
   - вручную: отредактировать `/opt/etc/xray/outbound.json` и выполнить
     `/opt/etc/init.d/S24xray restart`.

Повторный запуск `install.sh` безопасен: существующие `outbound.json` и
`domains.txt` не перезаписываются.

## Удаление с роутера

На роутере:

```sh
sh /opt/etc/xray/uninstall.sh
```

или, если папка репозитория осталась в `/tmp`:

```sh
sh /tmp/v2ray-router/uninstall.sh
```

Скрипт останавливает Xray, снимает правила `nat`/`INPUT`, удаляет
`/opt/etc/xray`, init-скрипт, NDM-хук, cron, лог и pid, затем удаляет пакет
`xray-core` через `opkg`. Если пакет нужно оставить:

```sh
sh /opt/etc/xray/uninstall.sh --keep-package
```

## Как устроено

- `nat PREROUTING` для `-i br0 -p tcp --dports 80,443` делает `REDIRECT`
  в Xray на порт `12345` (`dokodemo-door` + SNI/HTTP sniffing).
- UDP 443 (QUIC/HTTP-3) тоже завёрнут в `nat` на порт `12345`: UDP-сокета
  там нет, ядро отвечает ICMP port unreachable, и браузер уходит на TCP.
  Это отключает QUIC для всего LAN-трафика `br0`, не только для списка.
- Прямой доступ из LAN к порту `12345` закрыт (`INPUT DROP` для `br0`,
  кроме соединений, попавших через REDIRECT/DNAT).
- IPv6-обход закрыт на `FORWARD`: Teredo (UDP 3544) и 6in4/6to4 (proto 41)
  от `br0` дропаются — иначе клиент с Teredo/туннелем уходил бы в IPv6
  мимо VPN (браузер по Happy Eyeballs выбирает IPv6, а REDIRECT — только IPv4).
- TPROXY не используется: в ядре Keenetic `4.9-ndm-6` нет модуля `xt_TPROXY`.
- Xray решает по домену (SNI / HTTP Host):
  - домен есть в `domains.txt` → outbound `proxy` (VLESS);
  - иначе → outbound `direct` (обычный выход провайдера).
- Локальные сети, `br2` (IoT) и всё, что не `br0`, не перехватываются.
- `nfqws2` живёт в `mangle` и не тронут.
- Перезагрузка: `S24xray` в `/opt/etc/init.d` поднимается при старте Entware;
  хук `120-xray-redirect.sh` возвращает `nat`-правило после пересборки таблиц
  NDM; cron-сторож раз в минуту перезапускает Xray. Если поднять не вышло,
  поведение зависит от kill switch:
  - **kill switch вкл** (`/opt/etc/xray/killswitch` = `on`, по умолчанию):
    сторож поднимает резервный Xray с `config.killswitch.json` — сайты из
    VPN-списка рвутся (`block`), остальной интернет работает напрямую;
    если и резервный не поднялся — REDIRECT остаётся, трафик списка уходит
    в мёртвый порт и рвётся. В обоих случаях сайты из списка не идут
    напрямую с российского IP — утечки нет;
  - **kill switch выкл**: сторож снимает REDIRECT, чтобы LAN не осталась
    без интернета, но сайты из списка в это время доступны напрямую.
  Сторож же подрезает `/opt/var/log/xray.log` при размере > 2 МБ (хвост
  200 КБ), чтобы access-log не съел flash. `restart` в `S24xray`
  `nat`-правила не снимает — окна без REDIRECT при смене списка/ключа нет.

## Защита от сбоев и оборванных сессий

Работа с роутером через ИИ или SSH может прерваться в любой момент
(кончились лимиты, закрылось окно, пропал Wi-Fi). Каждое изменение
оформлено как транзакция, которую роутер доводит или откатывает сам:

- **apply (ключ/список)**: бэкап → pending-маркер → подмена → `xray -test`
  → **проверка нового конфига на боковых портах** (`stage-check.sh`:
  временный Xray на 12346/10809, `xray -test` и запуск без живого трафика) →
  быстрое переключение живого Xray (без 2-секундной паузы) → проверка
  реального запроса через VPN (`generate_204`, до ~36 секунд: VLESS-выход
  после перезапуска может несколько секунд не отдавать новую сессию).
  Если новый конфиг не прошёл проверку до переключения, живой Xray вообще
  не перезапускается — откат только файлов. Успех — снимок в
  `/opt/etc/xray/good/`.
- **оборванный apply**: если процесс убит на середине (pending остался,
  lock-процесс мёртв), cron-сторож в течение минуты сам откатит цель
  из бэкапа по pending-маркеру и поднимет Xray. При `SIGINT/SIGTERM`
  `apply.sh` оставляет pending для сторожа, а не удаляет его.
- **iptables после пересборки NDM**: NDM может снести таблицу `filter`
  (блокировка Teredo/6in4 и защита порта 12345). Сторож раз в минуту
  проверяет весь набор правил (nat REDIRECT TCP 80/443 и UDP 443, INPUT
  `12345`, FORWARD UDP 3544 и proto 41) и восстанавливает его; хук
  `120-xray-redirect.sh` реагирует и на `nat`, и на `filter`.
- **битые исходники**: если Xray не стартует, сторож пробует вернуть
  `domains.txt` + `outbound.json` из `good/` и поднять Xray. События
  пишутся в `/opt/var/log/xray-recovery.log`.
- **атомарная пара конфигов**: `gen-config.sh` заменяет `config.json` и
  `config.killswitch.json` только после успешного `xray -test` обоих;
  `regexp:`/`keyword:` корректно JSON-экранируются. `killswitch.sh on`
  откажется включать защиту, если конфиг не пересобрался.
- **оборванная заливка**: временные файлы (`/tmp/*.b64`, `vpntool-*`,
  `v2ray-push-*`, `*.new.*`) старше 30 минут чистит сторож.
- **обновление скриптов** — одной командой `vpntool.py push` (или кнопкой
  в GUI): загрузка с проверкой md5, установка из staging, `xray -test`,
  рестарт, проверка VPN, при ошибке/сигнале — откат скриптов. При жёстком
  обрыве (`SIGKILL`) остаётся `/opt/var/run/xray-update.pending`, и сторож
  в течение минуты сам откатывает скрипты из бэкапа.
- **restore** берёт тот же lock, что apply/update, и не гоняется с ними.
- **ручной откат** — `vpntool.py restore` (good/) или
  `vpntool.py restore --backup <ts>`; на роутере `/opt/etc/xray/restore.sh`.
  В GUI — кнопка «↩ Восстановить рабочую» на обзоре.

Если сессия ИИ прервалась посреди настройки: подождать до 1 минуты
(сторож сам вернёт рабочее состояние), затем проверить
`vpntool.py status --check`; при необходимости — `vpntool.py restore`.
Новые правки после обрыва начинать с `vpntool.py status`, а не с
повторения полувыполненных шагов.

## Файлы на роутере

| путь | зачем |
|---|---|
| `/opt/etc/xray/domains.txt` | список доменов (правки через GUI / vpntool / `xray-ai`) |
| `/opt/etc/xray/outbound.json` | proxy-outbound (ключ VPN: VLESS/REALITY/xhttp) |
| `/opt/etc/xray/gen-config.sh` | собирает `config.json` из `outbound.json` + `domains.txt`, проверяет `xray -test` |
| `/opt/etc/xray/stage-check.sh` | проверяет новый `config.json` на боковых портах (12346/10809: `xray -test` + запуск) до переключения живого Xray |
| `/opt/etc/xray/config.json` | сгенерированный конфиг Xray |
| `/opt/etc/xray/config.killswitch.json` | резервный конфиг для kill switch: домены списка → `block`, остальное → `direct` |
| `/opt/etc/xray/apply.sh` | атомарное применение `outbound`/`domains`: lock, бэкап, pending, `xray -test`, рестарт, health-check, откат |
| `/opt/etc/xray/restore.sh` | вернуть `good/` или `backup/<ts>`: `restore.sh [good | backup <ts> | list]` |
| `/opt/etc/xray/update.sh` | атомарное обновление скриптов из staging-каталога с откатом |
| `/opt/etc/xray/good/` | последняя рабочая конфигурация (domains, outbound, config) + `stamp` |
| `/opt/etc/xray/backup/<ts>/` | последние 10 бэкапов (плюс `scripts-<ts>/` — бэкапы скриптов) |
| `/opt/etc/xray/redirect-rules.sh` | `nat`-цепочка `XRAY_REDIRECT` и защита порта `12345` |
| `/opt/etc/xray/xray-ai` | управление списком на роутере: `list / add / del / reload` |
| `/opt/etc/xray/watchdog.sh` | сторож + ротация лога |
| `/opt/etc/xray/killswitch.sh` | kill switch: `on / off / status` |
| `/opt/etc/xray/killswitch` | флаг состояния kill switch (`on` / `off`) |
| `/opt/etc/init.d/S24xray` | init-скрипт: `start/stop/restart/status` |
| `/opt/etc/ndm/netfilter.d/120-xray-redirect.sh` | NDM-хук для таблиц `nat` и `filter` |
| `/opt/etc/cron.1min/xray-watchdog.sh` | cron раз в минуту |
| `/opt/var/log/xray.log` | лог Xray |
| `/opt/var/log/xray-recovery.log` | журнал авто-восстановлений (watchdog) |

## V2RayRouter.exe — настольная программа (Windows)

Готовый файл — в разделе **Releases** репозитория (один exe, без консоли,
Python внутри, установка не нужна).

Интерфейс — сайдбар слева, четыре раздела:

- **Обзор**
  - карточка «Роутер»: IP, SSH-порт, пароль root, кнопка подключения/обновления;
  - плитки состояния: Xray (работает/остановлен), перехват LAN (правило nat),
    конфиг (`xray -test`), число сайтов в VPN, kill switch (вкл/выкл);
  - в сайдбаре — переключатель **«⛔ Kill switch: вкл / ○ Kill switch: выкл»**:
    включает/выключает защиту от утечки при падении Xray (с подтверждением при
    выключении);
  - «VPN-ключ сейчас» — протокол, сервер, транспорт, SNI;
  - «Выход в интернет через VPN» — проверка `cdn-cgi/trace` (IP, страна,
    узел, HTTP/TLS), кнопки «Проверить выход» и «Перезапустить Xray».
- **VPN-ключ**
  - три способа заменить ключ: вставить ссылку `vless://`, выбрать файл
    (`config.json` v2rayN целиком или готовый `outbound.json`), открыть
    JSON-редактор вручную;
  - «Текущий ключ на роутере» — сводка, загрузка с роутера, показ JSON,
    проверка соединения;
  - «Параметры VLESS» (раскрывающаяся форма): адрес, порт, UUID, flow,
    encryption, транспорт, security, SNI/fingerprint/pbk/sid/spx,
    host/path/mode и Extra (JSON) для xhttp;
  - после импорта появляется баннер «Есть неприменённые изменения» с кнопками
    «Применить на роутер» и «Отменить»; применение — заливка, бэкап,
    `xray -test`, рестарт; при ошибке — автоматический откат на прежний ключ.
- **Сайты через VPN**
  - добавление домена или ссылки (можно несколько через пробел/строки),
    поиск по списку, удаление выбранных (Ctrl/Shift или Delete), импорт/экспорт
    `.txt`, обновление списка; каждое изменение сразу применяется на роутере.
- **Журнал**
  - лента операций программы и ответов роутера, копирование и очистка.

Тема интерфейса — тёмная по умолчанию, светлая переключается кнопкой
«☀ Светлая тема» внизу сайдбара (выбор сохраняется в
`%APPDATA%\v2ray-router\settings.json`; несохранённые правки формы при
переключении не теряются).

Режим цензуры («🙈 Цензура: вкл» в сайдбаре, включён по умолчанию) скрывает
IP сервера и роутера, UUID, SNI, public key/sid/spx, encryption, содержимое
Extra и результат проверки выхода — в обзоре, сводке ключа, журнале, окне
«Показать JSON ключа» и буфере обмена. В форме правки значения остаются
рабочими: поля показываются точками и раскрываются по фокусу, Extra —
по клику. Состояние сохраняется в настройках.
Исключение — «JSON вручную»: это рабочий редактор, он показывает сырой
`outbound.json` (иначе правка невозможна) и выводит при включённой цензуре
предупреждение «здесь сырые данные ключа». Для показа/копирования с маской
используйте «Показать JSON ключа».

Подключение: IP роутера, SSH-порт (222), пароль root. Пароль **не сохраняется
на диск**; можно задать `V2RAY_ROUTER_PASSWORD` (или `NFQWS_PASSWORD`) до
запуска — тогда программа подключится сама. Внизу сайдбара —
«⚙ Параметры SSH»: пользователь, hostkey, путь к `plink.exe` (иначе ищется
в PATH и `D:\PuTTY\plink.exe`) и кнопка локальной синхронизации
`router\domains.txt` / `router\outbound.json`.

Пересборка exe после правок исходников:

```powershell
cd v2ray-router
.\build_exe.bat
```

Исходники: `vpntool_gui.py` (интерфейс, Tkinter) + `vpntool.py` (логика
SSH/заливки/разбора конфигов, общая с CLI).

## vpntool.py — управление с ПК (CLI)

Нужен Python 3.10+ и `plink.exe` (в PATH или `D:\PuTTY\plink.exe`).
Пароль берётся из `V2RAY_ROUTER_PASSWORD` (или `NFQWS_PASSWORD`), иначе
спрашивается скрыто. В файлы пароль не пишется.

```powershell
$env:V2RAY_ROUTER_PASSWORD = "<пароль root>"

python vpntool.py status --check         # xray, nat-правило, конфиг, проверка выхода через VPN
python vpntool.py list                   # домены, которые идут через VPN
python vpntool.py add example.com        # добавить (можно URL и сразу несколько)
python vpntool.py add https://site.org/page other.org
python vpntool.py del example.com        # удалить
python vpntool.py import sites.txt       # добавить из файла (по одному в строке)
python vpntool.py export sites.txt       # сохранить список в файл
python vpntool.py reload                 # пересобрать конфиг и перезапустить xray
python vpntool.py killswitch status      # состояние kill switch
python vpntool.py killswitch on          # при падении Xray не пускать сайты напрямую
python vpntool.py killswitch off         # при падении Xray снимать REDIRECT (LAN без интернета не остаётся)
python vpntool.py restore                # вернуть последнюю рабочую конфигурацию (good/)
python vpntool.py restore --list         # показать good и бэкапы
python vpntool.py restore --backup 20261231-160124   # вернуть конкретный бэкап
python vpntool.py push                   # залить скрипты router/ на роутер (md5 + откат при ошибке)
python vpntool.py sync                   # стянуть domains.txt и outbound.json с роутера в router/
```

### Смена VPN (ключа)

```powershell
# из конфига v2rayN (binConfigs\config.json — берётся proxy-outbound):
python vpntool.py vpn set "C:\path\to\config.json"

# из ссылки «Поделиться» v2rayN (vless://uuid@host:port?type=xhttp&security=reality&...):
python vpntool.py vpn set "vless://..."

# из готового outbound.json (или JSON-строкой):
python vpntool.py vpn set my-outbound.json

python vpntool.py vpn show               # текущий ключ кратко
python vpntool.py vpn show --raw         # текущий outbound.json целиком
python vpntool.py vpn set <...> --dry-run  # только показать, что уйдёт на роутер
```

`vpn set` заливает `outbound.json` на роутер, `gen-config.sh` проверяет
конфиг через `xray -test`, затем `S24xray restart`. Если проверка или рестарт
не удались — `apply.sh` возвращает прежний `outbound.json`, пересобирает
конфиг и поднимает Xray на старом ключе. Бэкап каждого применения —
`/opt/etc/xray/backup/<ts>/` (хранятся 10 последних). После успеха локальная
копия обновляется в `router/outbound.json`.

### Как добавить / удалить сайт на роутере (SSH, порт 222)

```sh
/opt/etc/xray/xray-ai list                       # показать список
/opt/etc/xray/xray-ai add example.com site2.org  # добавить (поддомены покрыты)
/opt/etc/xray/xray-ai del example.com            # удалить
/opt/etc/xray/xray-ai reload                     # перечитать список вручную
```

`add`/`del` идут через `apply.sh`: бэкап → `gen-config.sh` (`xray -test`) →
`S24xray restart`; при ошибке — откат. Формат строки в `domains.txt`: просто
`example.com` (то же, что `domain:example.com` — домен и все поддомены), либо
`full:`, `keyword:`, `regexp:` — как в Xray. Строки с `#` — комментарии.

Можно отредактировать `/opt/etc/xray/domains.txt` вручную (LF, UTF-8) и
выполнить `/opt/etc/init.d/S24xray restart` (или `/opt/etc/xray/xray-ai reload`).

## Проверка

```sh
/opt/etc/init.d/S24xray status
tail -n 30 /opt/var/log/xray.log
iptables -t nat -S PREROUTING | grep XRAY
iptables -t nat -S XRAY_REDIRECT
/opt/etc/xray/killswitch.sh status
```

С ПК в LAN:

```powershell
curl.exe -s https://api.ipify.org                                # прямой выход провайдера
curl.exe -s https://chatgpt.com/cdn-cgi/trace | findstr "^ip="   # выход через VPN
```

## Cloudflare WARP на ПК вместе с роутерным VPN

WARP на ПК и роутерный Xray работают одновременно: обычный трафик идёт через
WARP, а домены из `router/domains.txt` — через роутер (Xray → VLESS-сервер).

Схема прохождения трафика:

```
Обычный сайт (ya.ru, youtube и т.п.)
  ПК -> WARP туннель -> Cloudflare WARP -> интернет

Домен из domains.txt (chatgpt.com, claude.ai, gemini.google.com, ...)
  ПК -> WARP Exclude (не заходит в туннель) -> Ethernet -> роутер
  роутер: iptables REDIRECT 80/443 -> Xray :12345 -> sniff SNI -> proxy (VLESS)
  -> выход 144.31.195.127 (DE) -> сайт

WARP-эндпоинт (162.159.198.2:443, SNI consumer-masque.cloudflareclient.com)
  ПК -> роутер -> Xray sniff (routeOnly) -> не в списке -> direct -> Cloudflare
```

Как устроено:
- `warp-exclude.ps1` переводит клиент в режим Warp (`warp-cli mode warp`),
  выключает trusted-сети (иначе WARP отключается на Ethernet/Wi-Fi),
  включает MASQUE HTTP/2, фиксирует эндпоинт и добавляет в WARP split-tunnel
  **Exclude** каждый домен из `router/domains.txt` в виде `host` и `*.host`
  (для `full:` — только сам хост; `keyword:`/`regexp:` не поддерживаются,
  скрипт остановится с ошибкой) — эти адреса не попадают в туннель WARP и
  уходят на роутер, где Xray ловит их по SNI. WARP-клиент ставится только
  на ПК, на роутере его нет.
- На роутере `gen-config.sh` использует `routeOnly: true`: SNI применяется
  только к маршрутизации, адрес назначения не подменяется. WARP-эндпоинт
  не входит в списки и идёт direct с исходным адресом `162.159.198.2:443`.
  Через VLESS-выход WARP-эндпоинт не пускаем — выход отдаёт
  `TLS handshake failed unexpected EOF` (TCP), а UDP до WARP-эндпоинта через
  VLESS-выход ответов не получает.
- Из inbound'ов убран `warp-udp`.
- Режим `Warp` (TUN) ходит MASQUE HTTP/2 (`h2-only`, TCP 443) с эндпоинтом
  `162.159.198.2:443`; режим `proxy` (локальный SOCKS5 40000) — MASQUE
  HTTP/3 по UDP 443, для него WARP-подсети исключены из UDP-redirect.

Почему не работало раньше:
- Клиент стоял в режиме WarpProxy: в логе `dns_mode=No DNS tunnel_mode=No Tunnel
  forward_proxy=enabled`, туннель и DNS не поднимались, connect бесконечно
  падал с `AllChecksTimedOut`. Цикл переподключений шёл каждые ~13 с.
- UDP 443 к WARP-эндпоинту заворачивался в Xray :12345, где нет UDP-сокета,
  и попытки MASQUE HTTP/3 падали с `AllChecksTimedOut`; после исключения
  WARP-подсетей из UDP-redirect режим `proxy` поднимается нативно.
- `127.0.0.1:40000` занимал старый обходной `xray.exe`
  (`warp-local-proxy.ps1` + задача `WARP Local Proxy`), из-за чего WARP
  падал с `ProxyAddressNotAvailable { bound_processes: Some(["xray.exe"]) }`.
  Обход и задачу убрали.
- При `routeOnly:false` Xray подменял адрес назначения на SNI
  `consumer-masque-proxy.cloudflareclient.com`; такого домена нет в DNS,
  соединение обрывалось с `TLS handshake failed unexpected EOF`.
- Прямой путь до `162.159.198.2:443` периодически деградирует у провайдера:
  в логе WARP бывает `bytes_rexmit` 5-7% (`Network: unstable`), но туннель
  поднимается и живёт; обход через VLESS не работает (см. выше).

### Локальный прокси 127.0.0.1:40000 (режим WarpProxy)

Режим `warp-cli mode proxy` (локальный SOCKS5 `127.0.0.1:40000`) работает
нативно. Он использует MASQUE HTTP/3 по UDP 443 на эндпоинт
`162.159.198.2:443` (SNI `consumer-masque-proxy.cloudflareclient.com`),
поэтому в `redirect-rules.sh` добавлено исключение: UDP 443 к подсетям
WARP-эндпоинтов (`162.159.198.2/32`, `162.159.192.0/24`,
`188.114.96-99.0/24`) идёт direct, а не в Xray :12345.

Важно: порт 40000 должен быть свободен. Старый обходной
`warp-local-proxy.ps1` (xray.exe на 40000 + задача-сторож `WARP Local Proxy`)
удалён — именно он занимал порт и не давал WARP поднять прокси:
`ProxyAddressNotAvailable { bound_processes: Some(["xray.exe"]) }`.

```powershell
& 'C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe' mode proxy
& 'C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe' connect
curl.exe -s --socks5 127.0.0.1:40000 https://api.ipify.org   # IP Cloudflare WARP
```

Важно: в режиме `proxy` split-tunnel Exclude не действует на трафик,
отправленный в SOCKS5 — он целиком идёт через туннель WARP (выход Cloudflare).
Если домены из `domains.txt` должны идти через роутерный VPN, используйте
режим `Warp` (TUN) с Exclude или не направляйте их в этот локальный прокси.

Что нужно после правок:
- `domains.txt` изменён — запустить `.\warp-exclude.ps1 -Clear -Connect`
  (пересинхронизирует Exclude в WARP).
- `gen-config.sh` изменён — `vpntool.py push` (пересоберёт конфиг Xray и
  перезапустит его с проверкой/откатом).
- На ПК нужен установленный Cloudflare WARP; на роутере — только Xray и
  iptables, никакого клиента Cloudflare.

```powershell
# из папки v2ray-router, один раз и после правки domains.txt
.\warp-exclude.ps1 -Clear -Connect

# проверка
& 'C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe' status   # Connected, Network: healthy
curl.exe -s https://api.ipify.org                                     # IP Cloudflare WARP
curl.exe -s https://chatgpt.com/cdn-cgi/trace | findstr "^(ip|loc)="  # ip=144.31.195.127, loc=DE (роутерный VPN)
curl.exe -s -o NUL -w "%{http_code}" https://ya.ru/                   # 302, напрямую
curl.exe -s --socks5-hostname 127.0.0.1:40000 https://api.ipify.org  # IP Cloudflare WARP (локальный прокси)
```

Список в WARP нужно пересинхронизировать (`warp-exclude.ps1 -Clear -Connect`)
после добавления/удаления доменов в `domains.txt`.

## Ограничения

- Проксируется TCP 80/443 из `br0` через userspace Xray; UDP 443 (QUIC)
  завёрнут в `nat` на порт без UDP-сокета (ICMP port unreachable), поэтому
  браузеры откатываются на TCP/HTTPS. QUIC для LAN-трафика `br0` фактически
  отключён.
- Все HTTP/HTTPS-соединения `br0` (и домены не из списка тоже) проходят
  через userspace Xray — небольшой расход CPU и потолок скорости по роутеру.
- Домены, которые отдают TLS только с ECH/без SNI, по SNI не распознаются
  (на практике ИИ-сервисы сейчас отдают обычный SNI).
- DNS не менялся: резолвит `ndnproxy` на роутере. Из-за `routeOnly: true`
  адрес назначения не подменяется — для доменов из списка на выход уходит
  исходный IP, а SNI используется только для выбора proxy/direct.
- `br2` (172.16.1.0/24) не заворачивается в VPN.
- `warp-exclude.ps1` проверен в Windows PowerShell 5.1 (`powershell -File`);
  скрипт завершится с ошибкой, если встречает `keyword:`/`regexp:` (их
  нельзя выразить в Exclude), или если `warp-cli` вернул ошибку.
- WARP split-tunnel Exclude на ПК синхронизируется с `domains.txt` вручную
  (`warp-exclude.ps1 -Clear -Connect`). Если домен добавлен в `domains.txt`,
  но не исключён в WARP, WARP уведёт его в свой туннель мимо роутера.
- Сработавший kill switch — это осознанный разрыв: сайты из VPN-списка
  недоступны, пока основной Xray не поднимется (обычно ≤ 1 минуты, цикл
  cron). Такова цена отсутствия утечки; выключается
  `vpntool.py killswitch off` или кнопкой в GUI.

## Ручное удаление (если скрипт недоступен)

```sh
/opt/etc/init.d/S24xray stop
rm -f /opt/etc/cron.1min/xray-watchdog.sh \
      /opt/etc/ndm/netfilter.d/120-xray-redirect.sh \
      /opt/etc/init.d/S24xray
rm -rf /opt/etc/xray /opt/var/log/xray.log /opt/var/run/xray.pid
opkg remove xray-core
```

## Поддержать разработчика · Donations

Если вы считаете проект полезным и хотите поддержать разработку — реквизиты ниже.
If you find this project useful and wish to support development, use the details below.

### Картой или переводом · Card or transfer

| Способ / Method | Реквизиты / Details |
|---|---|
| ЮMoney — карта, СБП | [4100 1196 9994 0503](https://yoomoney.ru/to/4100119699940503) |
| CloudTips — карта, СБП | [pay.cloudtips.ru/p/0355092c](https://pay.cloudtips.ru/p/0355092c) |

### Криптовалюта · Crypto

| Сеть / Network | Адрес / Address |
|---|---|
| ETH, USDT (ERC-20), USDC | `0xe829c84002a7f715b54f86e2d8c3459c7923a196` |
| USDT (TRC-20), TRON | `TEqTakn9BNgR4XxtV1Rv1NVruXAucCuQsm` |
| Bitcoin (BTC) | `17es4RLra8AiG3NJTXkSx3aTXAdy8qKkRx` |
| Litecoin (LTC) | `LVcs4KYRg9pcA7Fympqcq65TvkqTVH4JWW` |

> Проверяйте адрес и сеть перед переводом: средства, отправленные в чужую сеть, вернуть нельзя.
> Always check the address and network: funds sent on the wrong network cannot be recovered.
