#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vpntool.py — управление VPN (Xray) на Keenetic Giga.

Меняет ключ/конфиг VPN (outbound) и список сайтов, которые идут через VPN.
Работает с ПК по SSH (Entware dropbear, root@192.168.1.1:222) через plink.

Команды:
  vpntool.py status [--check]          состояние xray, правил, конфига
  vpntool.py list                      список доменов через VPN
  vpntool.py add <домен|URL>...        добавить домены
  vpntool.py del <домен|URL>...        удалить домены
  vpntool.py import <файл>             добавить домены из файла (по одному в строке)
  vpntool.py export <файл>             сохранить список доменов в файл
  vpntool.py reload                    пересобрать конфиг и перезапустить xray
  vpntool.py sync                      стянуть domains.txt и outbound.json с роутера в router/
  vpntool.py vpn show [--raw]          показать текущий outbound (ключ)
  vpntool.py vpn set <ссылка|файл>     сменить VPN: vless://..., конфиг v2rayN или outbound.json
                                       (--dry-run — только показать, что будет залито)

Пароль: переменная окружения V2RAY_ROUTER_PASSWORD (или NFQWS_PASSWORD),
иначе спрашивается скрыто. Пароль в файлы не пишется.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import http.server
import json
import os
import pathlib
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.parse

if getattr(sys, "frozen", False):
    # в собранном .exe __file__ указывает внутрь _MEIPASS, локальные копии
    # router/ лежат рядом с исполняемым файлом
    HERE = pathlib.Path(sys.executable).resolve().parent
else:
    HERE = pathlib.Path(__file__).resolve().parent
LOCAL_ROUTER = HERE / "router"

DEFAULT_HOST = os.environ.get("V2RAY_ROUTER_HOST", "192.168.1.1")
DEFAULT_PORT = int(os.environ.get("V2RAY_ROUTER_PORT", "222"))
DEFAULT_USER = os.environ.get("V2RAY_ROUTER_USER", "root")
DEFAULT_HOSTKEY = os.environ.get(
    "V2RAY_ROUTER_HOSTKEY", "SHA256:FoMBeZBsJfNksMeKJXLNtl6YLx5H2GHjXyeGfmgATrI"
)

R_DIR = "/opt/etc/xray"
R_DOMAINS = f"{R_DIR}/domains.txt"
R_OUTBOUND = f"{R_DIR}/outbound.json"
R_CONFIG = f"{R_DIR}/config.json"
R_APPLY = f"{R_DIR}/apply.sh"
R_INIT = "/opt/etc/init.d/S24xray"
R_KILLSWITCH = f"{R_DIR}/killswitch.sh"
R_RESTORE = f"{R_DIR}/restore.sh"
R_CURL = "/opt/bin/curl"

# скрипты, которые vpntool.py push заливает на роутер (данные domains/outbound не трогаются)
PUSH_FILES = (
    "gen-config.sh", "apply.sh", "stage-check.sh", "redirect-rules.sh", "watchdog.sh",
    "killswitch.sh", "restore.sh", "xray-ai", "update.sh",
    "S24xray", "120-xray-redirect.sh", "install.sh", "uninstall.sh",
)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PREFIXES = ("domain:", "full:", "keyword:", "regexp:")
LINK_SCHEMES = ("vless://", "vmess://", "trojan://", "ss://", "hysteria2://", "hy2://", "wireguard://")
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


class ToolError(Exception):
    pass


def clean(text: str) -> str:
    return ANSI_RE.sub("", text.replace("\r", "")).strip()


def find_plink() -> str:
    for env in ("V2RAY_ROUTER_PLINK", "NFQWS_PLINK"):
        val = os.environ.get(env)
        if val and pathlib.Path(val).exists():
            return val
    found = shutil.which("plink") or shutil.which("plink.exe")
    if found:
        return found
    for cand in (r"D:\PuTTY\plink.exe", r"C:\Program Files\PuTTY\plink.exe"):
        if pathlib.Path(cand).exists():
            return cand
    raise ToolError("plink.exe не найден: положи в PATH или задай V2RAY_ROUTER_PLINK")


def get_password() -> str:
    for env in ("V2RAY_ROUTER_PASSWORD", "NFQWS_PASSWORD"):
        val = os.environ.get(env)
        if val:
            return val
    if not sys.stdin.isatty():
        raise ToolError("нужен пароль: задай V2RAY_ROUTER_PASSWORD (или NFQWS_PASSWORD)")
    return getpass.getpass(f"Пароль {DEFAULT_USER}@{DEFAULT_HOST}: ")


class Router:
    def __init__(self, args: argparse.Namespace):
        self.host = args.host
        self.port = args.port
        self.user = args.user
        self.hostkey = args.hostkey
        self.plink = args.plink or find_plink()
        self._password = args.password or get_password()
        self._local_ip = ""
        self._pwfile_supported: bool | None = None

    def _supports_pwfile(self) -> bool:
        """plink 0.78+ умеет -pwfile; старые сборки — только -pw."""
        if self._pwfile_supported is None:
            try:
                help_out = subprocess.run(
                    [self.plink, "-help"], capture_output=True, timeout=10,
                    text=True, encoding="utf-8", errors="replace",
                )
                self._pwfile_supported = "-pwfile" in ((help_out.stdout or "") + (help_out.stderr or ""))
            except Exception:
                self._pwfile_supported = False
        return self._pwfile_supported

    def run(self, command: str, timeout: int = 120) -> tuple[int, str]:
        pwfile: str | None = None
        pw_args: list[str]
        try:
            if self._supports_pwfile():
                fd, pwfile = tempfile.mkstemp(prefix="vpntool-pw-", suffix=".txt")
                # файл читается только владельцем: пароль не светится в списке процессов
                try:
                    os.chmod(pwfile, 0o600)
                except OSError:
                    pass
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                    fh.write(self._password)
                pw_args = ["-pwfile", pwfile]
            else:
                pw_args = ["-pw", self._password]
            try:
                proc = subprocess.run(
                    [
                        self.plink, "-batch", "-ssh",
                        "-P", str(self.port),
                        "-hostkey", self.hostkey,
                        *pw_args,
                        f"{self.user}@{self.host}",
                        command,
                    ],
                    capture_output=True, timeout=timeout, text=True,
                    encoding="utf-8", errors="replace",
                )
            except subprocess.TimeoutExpired:
                raise ToolError(f"таймаут {timeout} с: {command[:80]}")
            except OSError as exc:
                raise ToolError(f"не удалось запустить plink ({self.plink}): {exc}")
        finally:
            if pwfile:
                try:
                    os.unlink(pwfile)
                except OSError:
                    pass
        return proc.returncode, clean((proc.stdout or "") + (proc.stderr or ""))

    def must(self, command: str, timeout: int = 120) -> str:
        rc, out = self.run(command, timeout=timeout)
        if rc != 0:
            raise ToolError(f"команда на роутере не выполнена ({rc}): {command[:80]}\n{out}")
        return out

    # --- транспорт: HTTP-сервер на ПК, router забирает wget'ом ---
    def local_ip(self) -> str:
        if self._local_ip:
            return self._local_ip
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((self.host, self.port))
                self._local_ip = sock.getsockname()[0]
        except OSError as exc:
            raise ToolError(f"не удалось определить локальный IP для доставки файла: {exc}")
        return self._local_ip

    def upload(self, data: bytes, remote_path: str) -> None:
        token = secrets.token_hex(12)
        payload = data

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path != "/" + token:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt, *a):
                pass

        server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://{self.local_ip()}:{server.server_address[1]}/{token}"
            self.must(f"exec wget -q -O {remote_path} {url}", timeout=60)
            want = hashlib.md5(data).hexdigest()
            got = self.must(f"exec md5sum {remote_path}")
            got_hash = got.split()[0] if got else ""
            if got_hash.lower() != want.lower():
                raise ToolError(f"md5 не совпал при заливке {remote_path}: {got_hash} != {want}")
        finally:
            server.shutdown()
            server.server_close()

    def push_and_apply(self, kind: str, data: bytes) -> str:
        ext = "json" if kind == "outbound" else "txt"
        remote_tmp = f"/tmp/vpntool-{kind}-{secrets.token_hex(6)}.{ext}"
        try:
            self.upload(data, remote_tmp)
            rc, out = self.run(f"exec sh {R_APPLY} {kind} {remote_tmp}", timeout=120)
            if rc != 0:
                raise ToolError(f"apply.sh {kind} не выполнен:\n{out}")
            return out
        finally:
            try:
                self.run(f"exec rm -f {remote_tmp}", timeout=30)
            except ToolError:
                pass


# --------------------------------------------------------------------------
# outbound: разбор ссылок и конфигов
# --------------------------------------------------------------------------

def _decode_extra(raw: str) -> dict | None:
    txt = raw.strip()
    if not txt:
        return None
    candidates = [txt, urllib.parse.unquote(txt)]
    # base64 (обычный и url-safe) на случай старого формата v2rayN
    for pad in ("", "=", "==", "==="):
        try:
            dec = base64.urlsafe_b64decode(txt + pad).decode("utf-8")
            candidates.append(dec)
        except Exception:
            pass
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    raise ToolError("параметр extra в ссылке не разбирается как JSON")


def parse_vless_link(link: str) -> dict:
    link = link.strip()
    u = urllib.parse.urlsplit(link)
    if u.scheme.lower() != "vless":
        raise ToolError("из ссылок поддерживается только vless://; остальное — файлом outbound.json или конфигом v2rayN")
    uid = urllib.parse.unquote(u.username or "")
    if not uid:
        raise ToolError("в ссылке vless:// нет uuid")
    host = u.hostname
    if not host:
        raise ToolError("в ссылке vless:// нет адреса сервера")
    try:
        port = u.port or 443
    except ValueError:
        raise ToolError("в ссылке vless:// некорректный порт")
    if not (1 <= port <= 65535):
        raise ToolError(f"порт вне диапазона: {port}")

    q = {k: (v[-1] if v else "") for k, v in
         urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
    network = (q.get("type") or "tcp").lower()
    security = (q.get("security") or "none").lower()

    settings = {
        "address": host,
        "port": int(port),
        "id": uid,
        "encryption": q.get("encryption") or "none",
    }
    if q.get("flow"):
        settings["flow"] = q["flow"]

    ss: dict = {"network": network, "security": security}
    path = q.get("path") or ""

    if network == "tcp":
        ht = q.get("headerType") or "none"
        if ht != "none":
            hdr: dict = {"type": ht}
            if ht == "http":
                req: dict = {}
                if path:
                    req["path"] = [path]
                if q.get("host"):
                    req["headers"] = {"Host": [q["host"]]}
                if req:
                    hdr["request"] = req
            ss["tcpSettings"] = {"header": hdr}
    elif network == "ws":
        w: dict = {"path": path or "/"}
        if q.get("host"):
            w["headers"] = {"Host": q["host"]}
        ss["wsSettings"] = w
    elif network == "grpc":
        g = {"serviceName": q.get("serviceName") or path}
        if (q.get("mode") or "").lower() == "multi":
            g["multiMode"] = True
        ss["grpcSettings"] = g
    elif network in ("xhttp", "splithttp"):
        x: dict = {"path": path or "/"}
        if q.get("host"):
            x["host"] = q["host"]
        if q.get("mode"):
            x["mode"] = q["mode"]
        if q.get("extra"):
            extra = _decode_extra(q["extra"])
            if extra:
                x["extra"] = extra
        # splithttp — старое имя xhttp; Xray 26.x ждёт network=xhttp
        ss["network"] = "xhttp"
        ss["xhttpSettings"] = x
    elif network == "httpupgrade":
        h: dict = {"path": path or "/"}
        if q.get("host"):
            h["host"] = q["host"]
        ss["httpupgradeSettings"] = h
    elif network in ("http", "h2"):
        h = {"path": path or "/"}
        if q.get("host"):
            h["host"] = q["host"]
        ss["httpSettings"] = h
    elif network == "kcp":
        k: dict = {}
        if q.get("headerType") or q.get("seed"):
            k["header"] = {"type": q.get("headerType") or "none"}
            if q.get("seed"):
                k["seed"] = q["seed"]
        ss["kcpSettings"] = k
    else:
        raise ToolError(f"неизвестный type={network!r} в ссылке vless://")

    if security == "reality":
        if not q.get("pbk"):
            raise ToolError("в reality-ссылке нет pbk (publicKey)")
        rs: dict = {
            "serverName": q.get("sni") or q.get("serverName") or "",
            "fingerprint": q.get("fp") or "chrome",
            "show": False,
            "publicKey": q["pbk"],
            "shortId": q.get("sid") or "",
            "spiderX": q.get("spx") or "/",
        }
        if q.get("pqv"):
            rs["mldsa65Verify"] = q["pqv"]
        ss["realitySettings"] = rs
    elif security == "tls":
        ts: dict = {}
        sni = q.get("sni") or q.get("serverName")
        if sni:
            ts["serverName"] = sni
        if q.get("alpn"):
            ts["alpn"] = [a for a in q["alpn"].split(",") if a]
        if q.get("fp"):
            ts["fingerprint"] = q["fp"]
        if q.get("pinnedPeerCertSha256"):
            ts["pinnedPeerCertSha256"] = q["pinnedPeerCertSha256"]
        ss["tlsSettings"] = ts
    elif security not in ("none", ""):
        raise ToolError(f"неизвестный security={security!r} в ссылке vless://")

    return {
        "tag": "proxy",
        "protocol": "vless",
        "settings": settings,
        "streamSettings": ss,
        "mux": {"enabled": False, "concurrency": -1},
    }


def _looks_like_outbound(obj: object) -> bool:
    return isinstance(obj, dict) and "protocol" in obj and "settings" in obj


def extract_outbound(doc: object) -> dict:
    """Достаёт proxy-outbound из конфига v2rayN/Xray, списка или готового outbound'а."""
    if isinstance(doc, list):
        candidates = doc
    elif isinstance(doc, dict):
        if _looks_like_outbound(doc):
            candidates = [doc]
        elif isinstance(doc.get("outbounds"), list):
            candidates = doc["outbounds"]
        else:
            raise ToolError("в JSON нет outbounds[] и это не похоже на outbound")
    else:
        raise ToolError("ожидался JSON-объект outbound или конфиг с outbounds[]")

    skip = {"freedom", "blackhole", "dns", "loopback"}
    proxy = None
    for o in candidates:
        if isinstance(o, dict) and o.get("tag") == "proxy" and _looks_like_outbound(o):
            proxy = o
            break
    if proxy is None:
        for o in candidates:
            if _looks_like_outbound(o) and str(o.get("protocol")).lower() not in skip:
                proxy = o
                break
    if proxy is None:
        raise ToolError("не найден proxy-outbound (vless/vmess/trojan/shadowsocks/...)")

    out = json.loads(json.dumps(proxy))
    out["tag"] = "proxy"
    validate_outbound(out, strict=False)
    return out


def validate_outbound(o: dict, strict: bool = True) -> None:
    if not _looks_like_outbound(o):
        raise ToolError("outbound должен быть объектом с полями protocol и settings")
    proto = str(o.get("protocol")).lower()
    if proto == "vless":
        st = o.get("settings") or {}
        for key in ("address", "port", "id"):
            if not st.get(key):
                raise ToolError(f"в vless settings нет {key}")
        try:
            port = int(st["port"])
        except (TypeError, ValueError):
            raise ToolError("в vless settings.port не число")
        if not (1 <= port <= 65535):
            raise ToolError("в vless settings.port вне диапазона")
        ss = o.get("streamSettings") or {}
        if strict and ss.get("security") == "reality":
            rs = ss.get("realitySettings") or {}
            if not rs.get("publicKey"):
                raise ToolError("reality без publicKey")


def load_outbound_source(src: str) -> dict:
    raw = src.strip()
    if raw.lower().startswith("vless://"):
        return parse_vless_link(raw)
    if raw.lower().startswith(LINK_SCHEMES):
        raise ToolError("поддерживается только vless://; для vmess/trojan/ss пришли outbound.json или конфиг v2rayN")
    if raw.startswith("{"):
        try:
            doc = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ToolError(f"JSON не разбирается: {exc}")
        return extract_outbound(doc)
    path = pathlib.Path(raw.strip('"'))
    if not path.is_file():
        raise ToolError(f"нет файла {src} и это не vless:// ссылка")
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ToolError(f"{path}: не читается: {exc}")
    except json.JSONDecodeError as exc:
        raise ToolError(f"{path}: JSON не разбирается: {exc}")
    return extract_outbound(doc)


def outbound_summary(o: dict) -> list[str]:
    lines = []
    lines.append(f"protocol:     {o.get('protocol')}")
    st = o.get("settings") or {}
    if isinstance(st, dict):
        addr = st.get("address") or st.get("servers")
        if addr is not None:
            port = st.get("port", "")
            lines.append(f"сервер:       {addr}:{port}" if port else f"сервер:       {addr}")
        for key in ("id", "flow", "encryption", "security", "method"):
            if st.get(key):
                lines.append(f"{key + ':':13}{st[key]}")
    ss = o.get("streamSettings") or {}
    if ss:
        lines.append(f"транспорт:    {ss.get('network', 'tcp')} / security={ss.get('security', 'none')}")
        for key in ("xhttpSettings", "wsSettings", "grpcSettings", "tcpSettings",
                    "httpupgradeSettings", "httpSettings", "kcpSettings"):
            if key in ss:
                sub = ss[key]
                if key == "xhttpSettings":
                    lines.append(f"xhttp:        path={sub.get('path')} mode={sub.get('mode')} host={sub.get('host', '')}")
                elif key == "wsSettings":
                    lines.append(f"ws:           path={sub.get('path')} host={(sub.get('headers') or {}).get('Host', '')}")
        if ss.get("realitySettings"):
            rs = ss["realitySettings"]
            lines.append(f"reality:      sni={rs.get('serverName')} fp={rs.get('fingerprint')} sid={rs.get('shortId')}")
            lines.append(f"              pbk={rs.get('publicKey')} spx={rs.get('spiderX')}")
        if ss.get("tlsSettings"):
            ts = ss["tlsSettings"]
            lines.append(f"tls:          sni={ts.get('serverName', '')} alpn={','.join(ts.get('alpn') or [])}")
    return lines


# --------------------------------------------------------------------------
# домены
# --------------------------------------------------------------------------

def normalize_domain(arg: str) -> str:
    raw = arg.strip()
    if not raw:
        return ""
    low = raw.lower()
    if low.startswith(PREFIXES):
        prefix, _, val = raw.partition(":")
        prefix = prefix.lower()
        val = val.strip()
        if not val:
            raise ToolError(f"пустая запись: {arg!r}")
        if prefix in ("domain", "full"):
            val = val.lower()
            if not HOST_RE.match(val):
                raise ToolError(f"не домен: {arg!r}")
        elif any(ch in val for ch in ' \t"'):
            raise ToolError(f"недопустимый символ в {arg!r}")
        return f"{prefix}:{val}"
    d = low
    if "://" in d:
        u = urllib.parse.urlsplit(d)
        host = (u.hostname or "").strip(".")
        d = host
    d = d.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].partition(":")[0].strip(".")
    if not d:
        raise ToolError(f"не удалось выделить домен из {arg!r}")
    try:
        d = d.encode("idna").decode("ascii")
    except UnicodeError:
        raise ToolError(f"не домен: {arg!r}")
    if not HOST_RE.match(d):
        raise ToolError(f"не домен: {arg!r}")
    return d


def entry_key(line: str) -> str:
    raw = line.strip()
    low = raw.lower()
    if low.startswith(PREFIXES):
        prefix, _, val = raw.partition(":")
        prefix = prefix.lower()
        val = val.strip()
        if prefix in ("domain", "full"):
            val = val.lower()
        return f"{prefix}:{val}"
    return f"domain:{low}"


def active_domains(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        out.append(s)
    return out


def save_local(name: str, text: str) -> None:
    try:
        LOCAL_ROUTER.mkdir(parents=True, exist_ok=True)
        (LOCAL_ROUTER / name).write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ToolError(f"не удалось сохранить {LOCAL_ROUTER / name}: {exc}")


# --------------------------------------------------------------------------
# команды
# --------------------------------------------------------------------------

def fetch_domains(router: Router) -> str:
    rc, out = router.run(f"exec cat {R_DOMAINS}")
    if rc != 0:
        raise ToolError(f"не прочитан {R_DOMAINS}:\n{out}")
    text = out.replace("\r\n", "\n").replace("\r", "\n")
    # Router.run() strips the trailing newline; restore it so the local
    # snapshot stays byte-identical to /opt/etc/xray/domains.txt.
    return text.rstrip("\n") + "\n"


def fetch_outbound(router: Router) -> dict:
    rc, out = router.run(f"exec cat {R_OUTBOUND}")
    if rc != 0:
        raise ToolError(f"не прочитан {R_OUTBOUND}:\n{out}")
    try:
        obj = json.loads(out)
    except json.JSONDecodeError as exc:
        raise ToolError(f"{R_OUTBOUND} на роутере не JSON: {exc}")
    if not isinstance(obj, dict):
        raise ToolError(f"{R_OUTBOUND} на роутере — не объект")
    return obj


def cmd_status(args: argparse.Namespace, router: Router) -> int:
    print("== роутер ==")
    rc_s, out_s = router.run(f"exec {R_INIT} status")
    first = out_s.splitlines()[0] if out_s.splitlines() else ""
    if first.startswith("xray:"):
        first = first[len("xray:"):].strip()
    print("xray:       " + (first if first else ("работает" if rc_s == 0 else "остановлен")))
    rules = router.must("exec iptables -t nat -S PREROUTING")
    n_rule = sum(1 for line in rules.splitlines() if "XRAY_REDIRECT" in line)
    print(f"правило nat: {'есть' if n_rule else 'НЕТ'} (PREROUTING -i br0 -j XRAY_REDIRECT)")
    rc, test_out = router.run(f"exec /opt/sbin/xray run -test -c {R_CONFIG}")
    print(f"config.json: {'ok' if rc == 0 else 'ОШИБКА'}")
    if rc != 0:
        print(test_out)

    rc_ks, ks_out = router.run(f"exec {R_KILLSWITCH} status")
    ks_state = ks_out.strip().splitlines()[-1].strip() if ks_out.strip() else "off"
    print(f"kill switch: {ks_state}")
    rc_g, g_out = router.run(f"exec cat {R_DIR}/good/stamp")
    if rc_g == 0 and g_out.strip():
        print(f"good:       {g_out.strip().splitlines()[-1]}")

    try:
        text = fetch_domains(router)
        entries = active_domains(text)
        print(f"доменов:    {len(entries)}")
    except ToolError as exc:
        print(f"домены:     ошибка ({exc})")

    try:
        ob = fetch_outbound(router)
        st = ob.get("settings") or {}
        ss = ob.get("streamSettings") or {}
        print(f"VPN:        {ob.get('protocol')} {st.get('address', '?')}:{st.get('port', '?')} "
              f"/ {ss.get('network', 'tcp')} + {ss.get('security', 'none')}")
    except ToolError as exc:
        print(f"VPN:        ошибка ({exc})")

    if args.check:
        print("== проверка выхода через VPN (curl с роутера через socks-local) ==")
        rc, out = router.run(
            f"exec {R_CURL} -s -m 20 --socks5-hostname 127.0.0.1:10808 https://chatgpt.com/cdn-cgi/trace",
            timeout=40,
        )
        if rc != 0 or not out:
            print("проверка не удалась: " + (out or "пустой ответ"))
        else:
            for line in out.splitlines():
                if line.split("=")[0] in ("ip", "loc", "colo", "http", "tls"):
                    print("  " + line)
    return 0


def cmd_list(args: argparse.Namespace, router: Router) -> int:
    entries = active_domains(fetch_domains(router))
    for i, e in enumerate(entries, 1):
        print(f"{i:3}. {e}")
    print(f"всего: {len(entries)}")
    return 0


def cmd_add(args: argparse.Namespace, router: Router) -> int:
    text = fetch_domains(router)
    entries = active_domains(text)
    keys = {entry_key(e) for e in entries}
    new_entries = []
    for arg in args.domains:
        d = normalize_domain(arg)
        if not d:
            continue
        k = entry_key(d)
        if k in keys:
            print(f"уже есть: {d}")
            continue
        keys.add(k)
        new_entries.append(d)
        print(f"добавлен: {d}")
    if not new_entries:
        print("изменений нет")
        return 0
    if not text.endswith("\n"):
        text += "\n"
    text += "\n".join(new_entries) + "\n"
    out = router.push_and_apply("domains", text.encode("utf-8"))
    print(out)
    save_local("domains.txt", text)
    return 0


def cmd_del(args: argparse.Namespace, router: Router) -> int:
    text = fetch_domains(router)
    drop_keys = set()
    for arg in args.domains:
        d = normalize_domain(arg)
        if d:
            drop_keys.add(entry_key(d))
    if not drop_keys:
        print("нечего удалять")
        return 0
    kept, removed = [], []
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and entry_key(s) in drop_keys:
            removed.append(s)
            continue
        kept.append(line)
    for key in drop_keys:
        if not any(entry_key(r) == key for r in removed):
            print(f"не найден: {key}")
    if not removed:
        print("изменений нет")
        return 0
    for r in removed:
        print(f"удалён: {r}")
    new_text = "\n".join(kept) + "\n"
    out = router.push_and_apply("domains", new_text.encode("utf-8"))
    print(out)
    save_local("domains.txt", new_text)
    return 0


def cmd_import(args: argparse.Namespace, router: Router) -> int:
    path = pathlib.Path(args.file)
    if not path.is_file():
        raise ToolError(f"нет файла {args.file}")
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ToolError(f"не удалось прочитать {args.file}: {exc}")
    names = []
    for line in raw.splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            names.append(s)
    if not names:
        print("в файле нет доменов")
        return 0
    args.domains = names
    return cmd_add(args, router)


def cmd_export(args: argparse.Namespace, router: Router) -> int:
    entries = active_domains(fetch_domains(router))
    try:
        pathlib.Path(args.file).write_text("\n".join(entries) + "\n", encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ToolError(f"не удалось записать {args.file}: {exc}")
    print(f"сохранено {len(entries)} доменов в {args.file}")
    return 0


def cmd_reload(args: argparse.Namespace, router: Router) -> int:
    print(router.must(f"exec {R_INIT} restart"))
    return 0


def cmd_killswitch(args: argparse.Namespace, router: Router) -> int:
    if args.ks_cmd == "status":
        rc, out = router.run(f"exec {R_KILLSWITCH} status")
        state = out.strip().splitlines()[-1].strip() if out.strip() else "?"
        if rc != 0:
            raise ToolError(f"не удалось узнать состояние kill switch:\n{out}")
        print(f"kill switch: {state}")
        if state == "on":
            print("при падении Xray правила REDIRECT остаются, сайты из VPN-списка не идут напрямую")
        else:
            print("при падении Xray правила снимаются, LAN уходит напрямую")
        return 0
    print(router.must(f"exec {R_KILLSWITCH} {args.ks_cmd}"))
    return 0


def cmd_restore(args: argparse.Namespace, router: Router) -> int:
    if args.list:
        print(router.must(f"exec {R_RESTORE} list"))
        return 0
    if args.backup:
        out = router.must(f"exec {R_RESTORE} backup {args.backup}")
    else:
        out = router.must(f"exec {R_RESTORE}")
    if out:
        print(out)
    return 0


def cmd_push(args: argparse.Namespace, router: Router) -> int:
    src = pathlib.Path(args.dir) if args.dir else LOCAL_ROUTER
    if not src.is_dir():
        raise ToolError(f"нет каталога {src}")
    missing = [f for f in PUSH_FILES
               if not (src / f).is_file() or (src / f).stat().st_size == 0]
    if missing:
        raise ToolError("в каталоге нет файлов: " + ", ".join(missing))
    token = secrets.token_hex(6)
    remote = f"/tmp/v2ray-push-{token}"
    router.must(f"exec mkdir -p {remote}")
    try:
        for name in PUSH_FILES:
            router.upload((src / name).read_bytes(), f"{remote}/{name}")
        rc, out = router.run(f"exec sh {remote}/update.sh {remote}", timeout=180)
        if out:
            print(out)
        if rc != 0:
            raise ToolError("обновление скриптов не удалось: роутер откатил изменения")
    finally:
        try:
            router.run(f"exec rm -rf {remote}", timeout=30)
        except ToolError:
            pass
    print(f"скрипты залиты: {len(PUSH_FILES)} файлов")
    return 0


def cmd_sync(args: argparse.Namespace, router: Router) -> int:
    text = fetch_domains(router)
    save_local("domains.txt", text)
    ob = fetch_outbound(router)
    save_local("outbound.json", json.dumps(ob, indent=2, ensure_ascii=False) + "\n")
    print(f"router/domains.txt — {len(active_domains(text))} доменов")
    st = ob.get("settings") or {}
    print(f"router/outbound.json — {ob.get('protocol')} {st.get('address', '?')}:{st.get('port', '?')}")
    return 0


def cmd_vpn_show(args: argparse.Namespace, router: Router) -> int:
    ob = fetch_outbound(router)
    if args.raw:
        print(json.dumps(ob, indent=2, ensure_ascii=False))
    else:
        for line in outbound_summary(ob):
            print(line)
        print("(полный JSON: vpntool.py vpn show --raw)")
    return 0


def cmd_vpn_set(args: argparse.Namespace, router: Router | None) -> int:
    ob = load_outbound_source(args.source)
    validate_outbound(ob)
    text = json.dumps(ob, indent=2, ensure_ascii=False) + "\n"
    if args.dry_run:
        print(text, end="")
        return 0
    assert router is not None
    out = router.push_and_apply("outbound", text.encode("utf-8"))
    print(out)
    save_local("outbound.json", text)
    for line in outbound_summary(ob):
        print("  " + line)
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", default=DEFAULT_HOST, help=f"IP роутера (по умолчанию {DEFAULT_HOST})")
    common.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"SSH-порт (по умолчанию {DEFAULT_PORT})")
    common.add_argument("--user", default=DEFAULT_USER, help=f"SSH-пользователь (по умолчанию {DEFAULT_USER})")
    common.add_argument("--hostkey", default=DEFAULT_HOSTKEY, help="SHA256-отпечаток хоста")
    common.add_argument("--plink", default=None, help="путь к plink.exe")
    common.add_argument("--password", default=None, help="пароль (лучше через V2RAY_ROUTER_PASSWORD)")

    p = argparse.ArgumentParser(
        prog="vpntool.py",
        description="VPN (Xray) на Keenetic: смена ключа/конфига и списка сайтов через VPN.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("status", parents=[common], help="состояние xray, правил, конфига")
    sp.add_argument("--check", action="store_true", help="проверить выход через VPN")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("list", parents=[common], help="показать домены через VPN")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("add", parents=[common], help="добавить домены в VPN")
    sp.add_argument("domains", nargs="+", help="домен или URL (поддомены покрываются)")
    sp.set_defaults(func=cmd_add)

    sp = sub.add_parser("del", parents=[common], help="удалить домены из VPN")
    sp.add_argument("domains", nargs="+", help="домен или URL")
    sp.set_defaults(func=cmd_del)

    sp = sub.add_parser("import", parents=[common], help="добавить домены из файла")
    sp.add_argument("file", help="файл: один домен в строке, # — комментарий")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("export", parents=[common], help="сохранить список доменов в файл")
    sp.add_argument("file", help="куда сохранить")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("reload", parents=[common], help="пересобрать конфиг и перезапустить xray")
    sp.set_defaults(func=cmd_reload)

    spk = sub.add_parser("killswitch", help="kill switch при падении Xray (on/off/status)")
    ksub = spk.add_subparsers(dest="ks_cmd", required=True)
    for name, hlp in (("on", "оставлять REDIRECT при падении Xray (нет утечки)"),
                      ("off", "снимать REDIRECT при падении Xray (LAN без интернета не остаётся)"),
                      ("status", "показать состояние")):
        kp = ksub.add_parser(name, parents=[common], help=hlp)
        kp.set_defaults(func=cmd_killswitch)

    sp = sub.add_parser("sync", parents=[common], help="стянуть domains.txt и outbound.json с роутера в router/")
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("restore", parents=[common],
                        help="вернуть последнюю рабочую конфигурацию (good/) или бэкап")
    sp.add_argument("--backup", default=None, help="имя бэкапа из backup/ (по умолчанию good/)")
    sp.add_argument("--list", action="store_true", help="показать good и бэкапы")
    sp.set_defaults(func=cmd_restore)

    sp = sub.add_parser("push", parents=[common],
                        help="залить скрипты router/ на роутер атомарно (md5 + откат при ошибке)")
    sp.add_argument("--dir", default=None, help="каталог со скриптами (по умолчанию router/)")
    sp.set_defaults(func=cmd_push)

    spv = sub.add_parser("vpn", help="управление ключом/конфигом VPN")
    subv = spv.add_subparsers(dest="vpn_cmd", required=True)

    sp = subv.add_parser("show", parents=[common], help="показать текущий outbound (ключ)")
    sp.add_argument("--raw", action="store_true", help="полный JSON")
    sp.set_defaults(func=cmd_vpn_show)

    sp = subv.add_parser("set", parents=[common], help="сменить VPN (vless:// ссылка, конфиг v2rayN или outbound.json)")
    sp.add_argument("source", help="vless://... | путь к config.json v2rayN | путь к outbound.json | JSON строкой")
    sp.add_argument("--dry-run", action="store_true", help="только показать, что будет залито")
    sp.set_defaults(func=cmd_vpn_set)

    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    router: Router | None = None
    try:
        if not (args.cmd == "vpn" and args.vpn_cmd == "set" and args.dry_run):
            router = Router(args)
        return args.func(args, router)
    except ToolError as exc:
        print(f"ошибка: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("прервано", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
