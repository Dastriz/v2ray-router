#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""vpntool_gui.py — V2Ray Router: настольный пульт VPN на Keenetic Giga.

Интерфейс:
  • Обзор — состояние Xray, перехвата, конфига, число сайтов, проверка выхода;
  • VPN-ключ — замена ключа (vless://, config.json v2rayN, outbound.json, JSON)
    и тонкая настройка параметров VLESS;
  • Сайты через VPN — поиск, добавление, удаление, импорт/экспорт списка;
  • Журнал — что происходило в программе и на роутере.

Все изменения применяются на роутере атомарно (бэкап -> xray -test -> рестарт
-> откат при ошибке). Пароль root на диск не сохраняется.
"""
from __future__ import annotations

import argparse
import copy
import ctypes
import json
import os
import pathlib
import queue
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import vpntool

APP_TITLE = "V2Ray Router"
SETTINGS_FILE = (
    pathlib.Path(os.environ.get("APPDATA", str(pathlib.Path.home())))
    / "v2ray-router"
    / "settings.json"
)
NETWORKS = ["xhttp", "splithttp", "tcp", "ws", "grpc", "httpupgrade", "http", "h2", "kcp", "quic"]
SECURITIES = ["reality", "tls", "none"]
TRANSPORT_KEYS = [
    "tcpSettings", "xhttpSettings", "splithttpSettings", "wsSettings",
    "grpcSettings", "httpupgradeSettings", "httpSettings", "kcpSettings", "quicSettings",
]
SECRET_FIELDS = ("v_address", "v_uuid", "v_sni", "v_pbk", "v_sid", "v_spx", "v_host",
                 "v_encryption")

# ------------------------------------------------------------------ цензура
# Маскирование IP, UUID, ключей и адресов серверов в интерфейсе, журнале и
# буфере обмена, чтобы скриншот или лог не выдал точку входа. Форма правки
# остаётся рабочей: поля показываются точками и раскрываются по фокусу.
_IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_IPV6_RE = re.compile(
    r"(?<![0-9A-Fa-f:])"
    r"(?:(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4})"
    r"(?![0-9A-Fa-f:])")
_UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_+/-])[A-Za-z0-9_+/-]{20,}={0,2}(?![A-Za-z0-9_+/-])")
_LABELED_HOST_RE = re.compile(
    r'(?i)(?P<label>"?\b(?:sni|host|serverName|server|address|адрес|сервер)\b"?\s*[:=]\s*"?\s*)'
    r'(?P<host>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)')
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")
_SECRET_KV_RE = re.compile(
    r'(?i)(?P<label>"?\b(?:sid|shortId|pbk|publicKey|spx|spiderX|encryption)\b"?\s*[:=]\s*"?\s*)'
    r'(?P<val>[^\s,;"}]+)')


def mask_domain(domain: str) -> str:
    parts = domain.split(".")
    masked = []
    for i, p in enumerate(parts):
        if i == len(parts) - 1:
            masked.append(p)
        elif len(p) <= 2:
            masked.append((p[:1] or "•") + "•")
        else:
            masked.append(p[:2] + "•" * max(3, len(p) - 2))
    return ".".join(masked)


def mask_host(host: str) -> str:
    h = (host or "").strip()
    if not h:
        return h
    if _IPV4_RE.fullmatch(h) or _IPV6_RE.fullmatch(h):
        return "•••.•••.•••.•••"
    if _DOMAIN_RE.match(h):
        return mask_domain(h)
    return "•" * 6


def censor_text(text: str) -> str:
    s = str(text)
    s = _UUID_RE.sub("••••••••-••••-••••-••••-••••••••••••", s)
    s = _IPV4_RE.sub("•••.•••.•••.•••", s)
    s = _IPV6_RE.sub("••••:••••:••••:••••", s)
    s = _LABELED_HOST_RE.sub(
        lambda m: m.group("label") + (mask_domain(m.group("host"))
                                      if _DOMAIN_RE.match(m.group("host")) else m.group("host")),
        s)
    s = _SECRET_KV_RE.sub(lambda m: m.group("label") + "•••", s)
    s = _TOKEN_RE.sub(lambda m: m.group(0)[:3] + "•" * 6, s)
    return s

# ------------------------------------------------------------------ палитра
# Две темы: тёмная (по умолчанию) и светлая. apply_theme() перекрашивает
# глобальные имена, а toggle_theme() пересобирает интерфейс с сохранением
# введённых, но ещё не применённых данных формы.
THEMES = {
    "dark": {
        "BG": "#0b1220",
        "CARD": "#111a2e",
        "BORDER": "#1e293b",
        "TEXT": "#e2e8f0",
        "MUTED": "#94a3b8",
        "FAINT": "#64748b",
        "ACCENT": "#818cf8",
        "ACCENT_HOVER": "#6366f1",
        "ACCENT_SOFT": "#1e1b4b",
        "ACCENT_BORDER": "#3730a3",
        "GREEN": "#4ade80",
        "GREEN_SOFT": "#052e1f",
        "GREEN_BORDER": "#166534",
        "RED": "#f87171",
        "RED_SOFT": "#3b0d12",
        "AMBER": "#fbbf24",
        "AMBER_SOFT": "#3a2a0a",
        "SIDEBAR_BG": "#070d19",
        "SIDEBAR_HOVER": "#16213a",
        "SIDEBAR_TEXT": "#94a3b8",
        "SIDEBAR_TITLE": "#f8fafc",
        "SIDEBAR_ACTIVE_FG": "#ffffff",
        "CONSOLE_BG": "#050a14",
        "CONSOLE_FG": "#cbd5e1",
        "CONSOLE_DIM": "#475569",
        "LOG_HEADER": "#94a3b8",
        "LOG_DIM": "#64748b",
        "LOG_ERR": "#fca5a5",
        "LOG_OK": "#86efac",
        "INPUT_BG": "#0f172a",
        "TILE_BG": "#0f172a",
        "HOVER_BG": "#1e293b",
        "HOVER_FG": "#e2e8f0",
        "DISABLED_BG": "#1e293b",
        "DISABLED_FG": "#64748b",
        "SELECT_BG": "#312e81",
        "TEXT_ON_ACCENT": "#ffffff",
    },
    "light": {
        "BG": "#f1f5f9",
        "CARD": "#ffffff",
        "BORDER": "#e2e8f0",
        "TEXT": "#0f172a",
        "MUTED": "#64748b",
        "FAINT": "#94a3b8",
        "ACCENT": "#4f46e5",
        "ACCENT_HOVER": "#4338ca",
        "ACCENT_SOFT": "#eef2ff",
        "ACCENT_BORDER": "#c7d2fe",
        "GREEN": "#15803d",
        "GREEN_SOFT": "#dcfce7",
        "GREEN_BORDER": "#bbf7d0",
        "RED": "#b91c1c",
        "RED_SOFT": "#fee2e2",
        "AMBER": "#b45309",
        "AMBER_SOFT": "#fef3c7",
        "SIDEBAR_BG": "#0f172a",
        "SIDEBAR_HOVER": "#1e293b",
        "SIDEBAR_TEXT": "#94a3b8",
        "SIDEBAR_TITLE": "#f8fafc",
        "SIDEBAR_ACTIVE_FG": "#ffffff",
        "CONSOLE_BG": "#0b1220",
        "CONSOLE_FG": "#cbd5e1",
        "CONSOLE_DIM": "#475569",
        "LOG_HEADER": "#94a3b8",
        "LOG_DIM": "#64748b",
        "LOG_ERR": "#fca5a5",
        "LOG_OK": "#86efac",
        "INPUT_BG": "#f8fafc",
        "TILE_BG": "#f8fafc",
        "HOVER_BG": "#eef2ff",
        "HOVER_FG": "#4f46e5",
        "DISABLED_BG": "#e2e8f0",
        "DISABLED_FG": "#94a3b8",
        "SELECT_BG": "#c7d2fe",
        "TEXT_ON_ACCENT": "#ffffff",
    },
}
DEFAULT_THEME = "dark"
CURRENT_THEME = DEFAULT_THEME

# Значения по умолчанию до вызова apply_theme (нужны на этапе импорта).
for _k, _v in THEMES[DEFAULT_THEME].items():
    globals()[_k] = _v


def apply_theme(name: str):
    """Переключить глобальную палитру. Возвращает фактическое имя темы."""
    global CURRENT_THEME
    global BG, CARD, BORDER, TEXT, MUTED, FAINT, ACCENT, ACCENT_HOVER
    global ACCENT_SOFT, ACCENT_BORDER, GREEN, GREEN_SOFT, GREEN_BORDER
    global RED, RED_SOFT, AMBER, AMBER_SOFT, SIDEBAR_BG, SIDEBAR_HOVER
    global SIDEBAR_TEXT, SIDEBAR_TITLE, SIDEBAR_ACTIVE_FG, CONSOLE_BG
    global CONSOLE_FG, CONSOLE_DIM, LOG_HEADER, LOG_DIM, LOG_ERR, LOG_OK
    global INPUT_BG, TILE_BG, HOVER_BG, HOVER_FG, DISABLED_BG, DISABLED_FG
    global SELECT_BG, TEXT_ON_ACCENT
    if name not in THEMES:
        name = DEFAULT_THEME
    CURRENT_THEME = name
    for key, val in THEMES[name].items():
        globals()[key] = val
    return name


apply_theme(DEFAULT_THEME)

FONT = "Segoe UI"
MONO = "Consolas"


def _colorref(hex_color: str) -> int:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return r | (g << 8) | (b << 16)


def apply_titlebar_theme(win):
    """Окрасить нативную шапку окна Windows под текущую палитру (DWM)."""
    if sys.platform != "win32":
        return
    try:
        from ctypes import wintypes
        win.update_idletasks()
        user32 = ctypes.windll.user32
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        hwnd = user32.GetParent(wintypes.HWND(win.winfo_id())) or wintypes.HWND(win.winfo_id())
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                              ctypes.c_void_p, wintypes.DWORD]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        dark = ctypes.c_int(1 if CURRENT_THEME == "dark" else 0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        caption = ctypes.c_uint(_colorref(CARD))
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
        text_col = ctypes.c_uint(_colorref(TEXT))
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_col), ctypes.sizeof(text_col))
        win.update_idletasks()
    except Exception:
        pass


def make_button(parent, text, command, kind="secondary", width=None, small=False):
    """Плоская кнопка в палитре приложения."""
    styles = {
        "primary": (ACCENT, TEXT_ON_ACCENT, ACCENT_HOVER, TEXT_ON_ACCENT),
        "secondary": (CARD, TEXT, HOVER_BG, HOVER_FG),
        "ghost": (CARD, MUTED, HOVER_BG, TEXT),
        "danger": (CARD, RED, RED_SOFT, RED),
        "green": (GREEN_SOFT, GREEN, GREEN_BORDER, GREEN),
    }
    bg, fg, hover_bg, hover_fg = styles.get(kind, styles["secondary"])
    btn = tk.Button(
        parent, text=text, command=command, bg=bg, fg=fg,
        activebackground=hover_bg, activeforeground=hover_fg,
        relief="flat", bd=0, highlightthickness=1,
        highlightbackground=BORDER, highlightcolor=ACCENT,
        disabledforeground=DISABLED_FG,
        font=(FONT, 9 if small else 10, "bold" if kind == "primary" else "normal"),
        cursor="hand2", padx=10 if small else 14, pady=4 if small else 7,
    )
    if width:
        btn.configure(width=width)

    def _enter(_e):
        if str(btn.cget("state")) != "disabled":
            btn.configure(bg=hover_bg, fg=hover_fg)

    def _leave(_e):
        if str(btn.cget("state")) != "disabled":
            btn.configure(bg=bg, fg=fg)

    btn.bind("<Enter>", _enter)
    btn.bind("<Leave>", _leave)
    return btn


def make_card(parent, title=None, subtitle=None):
    """Карточка с рамкой. Возвращает (внешний, внутренний) фреймы."""
    outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
    inner = tk.Frame(outer, bg=CARD)
    inner.pack(fill="both", expand=True, padx=18, pady=16)
    if title:
        tk.Label(inner, text=title, bg=CARD, fg=TEXT,
                 font=(FONT, 11, "bold"), anchor="w").pack(fill="x", anchor="w")
    if subtitle:
        tk.Label(inner, text=subtitle, bg=CARD, fg=MUTED, font=(FONT, 9),
                 anchor="w", justify="left").pack(fill="x", anchor="w", pady=(2, 0))
    return outer, inner


def field_label(parent, text):
    return tk.Label(parent, text=text, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w")


def make_entry(parent, textvariable=None, width=None, show=None):
    ent = tk.Entry(
        parent, textvariable=textvariable, font=(FONT, 10), bg=INPUT_BG, fg=TEXT,
        insertbackground=TEXT, relief="flat", highlightthickness=1,
        highlightbackground=BORDER, highlightcolor=ACCENT, show=show or "",
    )
    if width:
        ent.configure(width=width)
    return ent


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title(APP_TITLE)
        root.geometry("1120x780")
        root.minsize(980, 680)
        root.configure(bg=BG)

        self.settings = self.load_settings()
        apply_theme(self.settings.get("theme", DEFAULT_THEME))
        root.configure(bg=BG)
        self.outbound: dict | None = None
        self.domains_text: str = ""
        self.censor = bool(self.settings.get("censor", True))
        self.killswitch = False
        self._log_entries: list[tuple[str, str, str]] = []
        self._egress_data: dict | None = None
        self._form_entries: dict[str, tk.Entry] = {}
        self.dirty = False
        self.busy = False
        self._loading = False
        self.connected = False
        self._page = "overview"
        self._nav_buttons: dict[str, tk.Button] = {}
        self._pages: dict[str, tk.Frame] = {}
        self.form_vars: list[tk.StringVar] = []
        self._result_q: queue.Queue = queue.Queue()
        self._poll_results()

        self.host_var = tk.StringVar(value=str(self.settings.get("host", vpntool.DEFAULT_HOST)))
        self.port_var = tk.StringVar(value=str(self.settings.get("port", vpntool.DEFAULT_PORT)))
        self.pw_var = tk.StringVar(value="")

        self._build_layout()
        self._page_overview()
        self._page_vpn()
        self._page_sites()
        self._page_log()
        self.show_page("overview")
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)
        self._apply_initial_state()
        self._apply_scrollbar_style()
        self.root.bind_all("<Map>", self._on_window_map, add="+")
        self.root.after(30, lambda: apply_titlebar_theme(self.root))
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        env_pw = os.environ.get("V2RAY_ROUTER_PASSWORD") or os.environ.get("NFQWS_PASSWORD")
        if env_pw:
            self.pw_var.set(env_pw)
            self.root.after(350, self.connect)

    def _on_window_map(self, event):
        if isinstance(event.widget, tk.Toplevel):
            apply_titlebar_theme(event.widget)

    # ------------------------------------------------------------------ тема
    def _theme_button_text(self) -> str:
        return "☀  Светлая тема" if CURRENT_THEME == "dark" else "☾  Тёмная тема"

    def _censor_button_text(self) -> str:
        return "🙈  Цензура: вкл" if self.censor else "👁  Цензура: выкл"

    def _killswitch_button_text(self) -> str:
        return "⛔  Kill switch: вкл" if self.killswitch else "○  Kill switch: выкл"

    def _render_killswitch(self):
        if hasattr(self, "btn_killswitch"):
            self.btn_killswitch.configure(text=self._killswitch_button_text())
        if hasattr(self, "ov_ks"):
            if self.killswitch:
                self.ov_ks.configure(text="Вкл", fg=GREEN)
                self.ov_ks_sub.configure(text="при падении Xray — без утечки")
            else:
                self.ov_ks.configure(text="Выкл", fg=MUTED)
                self.ov_ks_sub.configure(text="при падении Xray — LAN напрямую")

    def toggle_killswitch(self):
        if self.busy:
            return
        if not self.connected:
            messagebox.showinfo("Kill switch", "Сначала подключитесь к роутеру.",
                                parent=self.root)
            return
        new_state = not self.killswitch
        if not new_state and not messagebox.askyesno(
                "Kill switch",
                "Выключить kill switch?\n"
                "При падении Xray перехват будет снят и LAN уйдёт в интернет напрямую.",
                parent=self.root):
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Kill switch", str(exc), parent=self.root)
            return
        action = "on" if new_state else "off"

        def work():
            return r.must(f"exec {vpntool.R_KILLSWITCH} {action}")

        def on_ok(res):
            self.killswitch = new_state
            self._render_killswitch()
            self.log(f"Kill switch: {'включён' if new_state else 'выключен'}", "ok")
            self.set_status(res or f"Kill switch: {'вкл' if new_state else 'выкл'}")

        self.run_async("Kill switch", work, on_ok)

    def mask(self, text) -> str:
        return censor_text(text) if self.censor else str(text)

    def mask_site(self, domain: str) -> str:
        return mask_domain(domain) if self.censor else domain

    def toggle_censor(self):
        if self.busy:
            return
        self.censor = not self.censor
        self.settings["censor"] = self.censor
        try:
            self.save_settings()
        except Exception:
            pass
        if hasattr(self, "btn_censor"):
            self.btn_censor.configure(text=self._censor_button_text())
        self._apply_censor_masks()
        if self.outbound is not None:
            self.set_summary(self.outbound)
        if self._egress_data is not None:
            self._render_egress()
        elif hasattr(self, "ov_egress"):
            self._reset_egress()
        self._render_log()
        if self.dirty:
            self.update_dirty_ui()
        if hasattr(self, "statusbar"):
            self.statusbar.configure(text=self.mask(self.statusbar.cget("text")))
        self.set_status("Цензура " + ("включена: IP, ключи и адреса скрыты" if self.censor
                                      else "выключена: данные видны"))

    def _apply_censor_masks(self):
        """Точки в чувствительных полях формы; по фокусу значение показывается."""
        for name in SECRET_FIELDS:
            ent = self._form_entries.get(name)
            if ent is None:
                continue
            try:
                ent.configure(show="•" if self.censor else "")
            except tk.TclError:
                pass
        host_ent = getattr(self, "host_entry", None)
        if host_ent is not None:
            try:
                host_ent.configure(show="•" if self.censor else "")
            except tk.TclError:
                pass
        if hasattr(self, "conn_hint"):
            self._update_conn_hint()
        self._apply_extra_censor()

    def _update_conn_hint(self):
        if self.connected:
            self.conn_hint.configure(
                text=self.mask(f"SSH: {self.settings.get('user', vpntool.DEFAULT_USER)}@"
                               f"{self.host_var.get().strip()}:{self.port_var.get().strip()}"))
        else:
            self.conn_hint.configure(text="")

    def _capture_state(self) -> dict:
        s = {
            "outbound": copy.deepcopy(self.outbound),
            "domains_text": self.domains_text,
            "dirty": self.dirty,
            "connected": self.connected,
            "page": self._page,
            "search": self.search_var.get() if hasattr(self, "search_var") else "",
            "domain_input": self.domain_var.get() if hasattr(self, "domain_var") else "",
            "params_visible": getattr(self, "_params_visible", False),
            "status": self.statusbar.cget("text") if hasattr(self, "statusbar") else "",
            "form": {},
            "ov": {},
        }
        for name in ("v_address", "v_port", "v_uuid", "v_flow", "v_encryption",
                     "v_sni", "v_fp", "v_pbk", "v_sid", "v_spx", "v_host",
                     "v_path", "v_mode"):
            var = getattr(self, name, None)
            if var is not None:
                s["form"][name] = var.get()
        if hasattr(self, "v_extra"):
            try:
                s["form"]["v_extra"] = self.v_extra.get("1.0", "end-1c")
            except tk.TclError:
                pass
        for name in ("ov_xray", "ov_xray_sub", "ov_nat", "ov_nat_sub", "ov_cfg",
                     "ov_cfg_sub", "ov_domains", "ov_domains_sub", "ov_ks",
                     "ov_ks_sub", "ov_key", "ov_egress", "vpn_summary"):
            w = getattr(self, name, None)
            if w is not None:
                try:
                    s["ov"][name] = (w.cget("text"), str(w.cget("fg")))
                except tk.TclError:
                    pass
        if hasattr(self, "log_text"):
            try:
                s["log"] = self.log_text.get("1.0", "end-1c")
            except tk.TclError:
                s["log"] = ""
        s["log_entries"] = list(self._log_entries)
        return s

    def _restore_state(self, s: dict, remap: dict | None = None):
        self._loading = True
        try:
            if s.get("form"):
                for name, val in s["form"].items():
                    if name == "v_extra":
                        self.v_extra.delete("1.0", "end")
                        if val:
                            self.v_extra.insert("1.0", val)
                    else:
                        var = getattr(self, name, None)
                        if var is not None:
                            var.set(val)
        finally:
            self._loading = False
        self.outbound = s.get("outbound")
        self.domains_text = s.get("domains_text", "")
        if hasattr(self, "search_var"):
            self.search_var.set(s.get("search", ""))
        if hasattr(self, "domain_var"):
            self.domain_var.set(s.get("domain_input", ""))
        self.render_domains()
        for name, (text, fg) in s.get("ov", {}).items():
            w = getattr(self, name, None)
            if w is not None:
                try:
                    if remap and fg in remap:
                        fg = remap[fg]
                    w.configure(text=text, fg=fg)
                except tk.TclError:
                    pass
        if "log_entries" in s:
            self._log_entries = list(s["log_entries"])
            self._render_log()
        elif s.get("log") and hasattr(self, "log_text"):
            self.log_text.configure(state="normal")
            self.log_text.insert("1.0", s["log"])
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        if s.get("status"):
            self.statusbar.configure(text=self.mask(s["status"]))
        self.connected = bool(s.get("connected"))
        self._set_chip_connected(self.connected)
        self._update_conn_hint()
        self._apply_censor_masks()
        self.dirty = bool(s.get("dirty"))
        self.update_dirty_ui()
        if s.get("params_visible") and self.outbound and self.outbound.get("protocol") == "vless":
            self.toggle_params()
        elif self.outbound and self.outbound.get("protocol") != "vless":
            self.params_body.pack_forget()
            self._params_visible = False
            self.btn_toggle_params.configure(text="▸ Параметры (только VLESS)")
            self.vpn_summary.configure(
                text=self.mask("\n".join(vpntool.outbound_summary(self.outbound))) +
                "\n\n(тип не VLESS — правьте через «JSON вручную»)")
        self.show_page(s.get("page", "overview"))

    def _apply_initial_state(self):
        self.update_dirty_ui()

    def _apply_scrollbar_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Vertical.TScrollbar",
            background=CARD, troughcolor=BG, bordercolor=BG,
            arrowcolor=MUTED, darkcolor=CARD, lightcolor=CARD,
            gripcount=0, relief="flat",
        )
        style.map(
            "Vertical.TScrollbar",
            background=[("active", HOVER_BG), ("pressed", ACCENT)],
            arrowcolor=[("active", TEXT)],
        )
        style.configure(
            "TCombobox",
            fieldbackground=INPUT_BG, background=CARD, foreground=TEXT,
            arrowcolor=TEXT, bordercolor=BORDER, lightcolor=BORDER,
            darkcolor=BORDER, selectbackground=INPUT_BG, selectforeground=TEXT,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", INPUT_BG), ("disabled", DISABLED_BG)],
            foreground=[("readonly", TEXT), ("disabled", DISABLED_FG)],
            selectbackground=[("readonly", INPUT_BG)],
            selectforeground=[("readonly", TEXT)],
            arrowcolor=[("disabled", DISABLED_FG)],
        )
        self.root.option_add("*TCombobox*Listbox.background", INPUT_BG)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", SELECT_BG)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    def toggle_theme(self):
        if self.busy:
            return
        new_theme = "light" if CURRENT_THEME == "dark" else "dark"
        old_theme = CURRENT_THEME
        state = self._capture_state()
        apply_theme(new_theme)
        old_map = THEMES.get(old_theme, {})
        new_map = THEMES.get(new_theme, {})
        remap = {old_map[k]: new_map[k] for k in old_map if k in new_map}
        self.settings["theme"] = new_theme
        try:
            self.save_settings()
        except Exception:
            pass
        # пересобираем интерфейс с нуля под новую палитру
        for child in list(self.root.winfo_children()):
            child.destroy()
        self._nav_buttons.clear()
        self._pages.clear()
        self._canvases = {}
        self._bodies = {}
        self.root.configure(bg=BG)
        self._build_layout()
        self._page_overview()
        self._page_vpn()
        self._page_sites()
        self._page_log()
        self._params_visible = False
        self._restore_state(state, remap)
        self._apply_scrollbar_style()
        apply_titlebar_theme(self.root)
        self.root.after(30, lambda: apply_titlebar_theme(self.root))
        self.log(f"Тема переключена: {'тёмная' if new_theme == 'dark' else 'светлая'}")
        self.set_status("Тема изменена")

    # ------------------------------------------------------------------ каркас
    def _build_layout(self):
        # нижняя строка состояния упаковывается первой, чтобы не перекрывать сайдбар
        bar = tk.Frame(self.root, bg=CARD, height=28, highlightbackground=BORDER,
                       highlightthickness=1)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        self.busy_label = tk.Label(bar, text="", bg=CARD, fg=AMBER, font=(FONT, 9))
        self.busy_label.pack(side="right", padx=16)
        self.statusbar = tk.Label(bar, text="Готово", bg=CARD, fg=MUTED,
                                  font=(FONT, 9), anchor="w")
        self.statusbar.pack(side="left", padx=16, fill="x", expand=True)

        self.sidebar = tk.Frame(self.root, bg=SIDEBAR_BG, width=220)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)

        brand = tk.Frame(self.sidebar, bg=SIDEBAR_BG)
        brand.pack(fill="x", padx=20, pady=(22, 18))
        tk.Label(brand, text="V2Ray Router", bg=SIDEBAR_BG, fg=SIDEBAR_TITLE,
                 font=(FONT, 15, "bold"), anchor="w").pack(fill="x")
        tk.Label(brand, text="Keenetic Giga · Xray", bg=SIDEBAR_BG, fg=SIDEBAR_TEXT,
                 font=(FONT, 8), anchor="w").pack(fill="x")

        nav_items = [
            ("overview", "▦  Обзор"),
            ("vpn", "◆  VPN-ключ"),
            ("sites", "◎  Сайты через VPN"),
            ("log", "≡  Журнал"),
        ]
        for key, label in nav_items:
            btn = tk.Button(
                self.sidebar, text=label, anchor="w", bg=SIDEBAR_BG, fg=SIDEBAR_TEXT,
                activebackground=SIDEBAR_HOVER, activeforeground=SIDEBAR_ACTIVE_FG,
                relief="flat", bd=0, highlightthickness=0, font=(FONT, 10),
                padx=20, pady=11, cursor="hand2",
                command=lambda k=key: self.show_page(k),
            )
            btn.pack(fill="x", padx=10, pady=1)
            btn.bind("<Enter>", lambda _e, b=btn, k=key: (
                b.configure(bg=SIDEBAR_HOVER, fg=SIDEBAR_ACTIVE_FG) if self._page != k else None))
            btn.bind("<Leave>", lambda _e, b=btn, k=key: (
                b.configure(bg=SIDEBAR_HOVER if self._page == k else SIDEBAR_BG,
                            fg=SIDEBAR_ACTIVE_FG if self._page == k else SIDEBAR_TEXT)))
            self._nav_buttons[key] = btn

        tk.Frame(self.sidebar, bg=SIDEBAR_BG).pack(fill="both", expand=True)

        self.btn_killswitch = tk.Button(
            self.sidebar, text=self._killswitch_button_text(), anchor="w", bg=SIDEBAR_BG,
            fg=SIDEBAR_TEXT, activebackground=SIDEBAR_HOVER, activeforeground=SIDEBAR_ACTIVE_FG,
            relief="flat", bd=0, highlightthickness=0, font=(FONT, 9),
            padx=20, pady=9, cursor="hand2", command=self.toggle_killswitch,
        )
        self.btn_killswitch.pack(fill="x", padx=10)
        self.btn_censor = tk.Button(
            self.sidebar, text=self._censor_button_text(), anchor="w", bg=SIDEBAR_BG,
            fg=SIDEBAR_TEXT, activebackground=SIDEBAR_HOVER, activeforeground=SIDEBAR_ACTIVE_FG,
            relief="flat", bd=0, highlightthickness=0, font=(FONT, 9),
            padx=20, pady=9, cursor="hand2", command=self.toggle_censor,
        )
        self.btn_censor.pack(fill="x", padx=10)
        self.btn_theme = tk.Button(
            self.sidebar, text=self._theme_button_text(), anchor="w", bg=SIDEBAR_BG,
            fg=SIDEBAR_TEXT, activebackground=SIDEBAR_HOVER, activeforeground=SIDEBAR_ACTIVE_FG,
            relief="flat", bd=0, highlightthickness=0, font=(FONT, 9),
            padx=20, pady=9, cursor="hand2", command=self.toggle_theme,
        )
        self.btn_theme.pack(fill="x", padx=10)
        tk.Button(
            self.sidebar, text="⚙  Параметры SSH", anchor="w", bg=SIDEBAR_BG,
            fg=SIDEBAR_TEXT, activebackground=SIDEBAR_HOVER, activeforeground=SIDEBAR_ACTIVE_FG,
            relief="flat", bd=0, highlightthickness=0, font=(FONT, 9),
            padx=20, pady=9, cursor="hand2", command=self.open_settings,
        ).pack(fill="x", padx=10)
        tk.Label(self.sidebar, text="v2 · Keenetic", bg=SIDEBAR_BG, fg=CONSOLE_DIM,
                 font=(FONT, 8)).pack(anchor="w", padx=20, pady=(0, 16))

        main = tk.Frame(self.root, bg=BG)
        main.pack(side="left", fill="both", expand=True)

        topbar = tk.Frame(main, bg=CARD, height=66, highlightbackground=BORDER,
                          highlightthickness=1)
        self.topbar = topbar
        topbar.pack(fill="x")
        topbar.pack_propagate(False)

        titles = tk.Frame(topbar, bg=CARD)
        titles.pack(side="left", padx=24)
        self.page_title = tk.Label(titles, text="Обзор", bg=CARD, fg=TEXT,
                                   font=(FONT, 16, "bold"), anchor="w")
        self.page_title.pack(anchor="w")
        self.page_sub = tk.Label(titles, text="", bg=CARD, fg=MUTED,
                                 font=(FONT, 9), anchor="w")
        self.page_sub.pack(anchor="w")

        right = tk.Frame(topbar, bg=CARD)
        right.pack(side="right", padx=20)

        self.status_chip = tk.Label(
            right, text="●  не подключено", bg=AMBER_SOFT, fg=AMBER,
            font=(FONT, 9, "bold"), padx=12, pady=5,
        )
        self.status_chip.pack(side="left", padx=(0, 10))

        self.btn_refresh = make_button(right, "↻  Обновить", self.refresh_all, small=True)
        self.btn_refresh.pack(side="left")

        self.content = tk.Frame(main, bg=BG)
        self.content.pack(fill="both", expand=True)

    def _page_frame(self, key: str, title: str, subtitle: str):
        outer = tk.Frame(self.content, bg=BG)
        outer.grid(row=0, column=0, sticky="nsew")
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        vsb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        body = tk.Frame(canvas, bg=BG)
        win_id = canvas.create_window((0, 0), window=body, anchor="nw")

        def _sync_view(_e=None):
            # тело страницы всегда не ниже видимой области, но растёт под контент
            h = max(canvas.winfo_height(), body.winfo_reqheight())
            if int(canvas.itemcget(win_id, "height") or 0) != h:
                canvas.itemconfigure(win_id, height=h)
            canvas.configure(scrollregion=canvas.bbox("all"))

        body.bind("<Configure>", _sync_view)
        canvas.bind("<Configure>", lambda e: (canvas.itemconfigure(win_id, width=e.width), _sync_view()))
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self._pages[key] = outer
        if not hasattr(self, "_canvases"):
            self._canvases = {}
            self._bodies = {}
        self._canvases[key] = canvas
        self._bodies[key] = body
        return body

    def _refresh_scroll(self, key: str):
        canvas = getattr(self, "_canvases", {}).get(key)
        body = getattr(self, "_bodies", {}).get(key)
        if canvas is None or body is None:
            return
        canvas.update_idletasks()
        h = max(canvas.winfo_height(), body.winfo_reqheight())
        for item in canvas.find_all():
            canvas.itemconfigure(item, width=canvas.winfo_width(), height=h)
        canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), h))

    def _on_mousewheel(self, event):
        if isinstance(event.widget, (tk.Text, tk.Listbox, ttk.Combobox)):
            return
        canvas = getattr(self, "_canvases", {}).get(self._page)
        page = self._pages.get(self._page)
        if canvas is not None and page is not None and self._in_widget(event.widget, page):
            canvas.yview_scroll(int(-event.delta / 120), "units")

    @staticmethod
    def _in_widget(widget, ancestor):
        while widget is not None:
            if widget == ancestor:
                return True
            widget = getattr(widget, "master", None)
        return False

    def show_page(self, key: str):
        self._page = key
        for k, frame in self._pages.items():
            if k == key:
                frame.tkraise()
        titles = {
            "overview": ("Обзор", "Состояние роутера и проверка выхода через VPN"),
            "vpn": ("VPN-ключ", "Заменить ключ или поправить параметры VLESS"),
            "sites": ("Сайты через VPN", "Домены, которые идут через тоннель; остальное — напрямую"),
            "log": ("Журнал", "Операции программы и ответы роутера"),
        }
        t, s = titles.get(key, ("", ""))
        self.page_title.configure(text=t)
        self.page_sub.configure(text=s)
        self.root.after_idle(lambda: self._refresh_scroll(key))
        for k, btn in self._nav_buttons.items():
            if k == key:
                btn.configure(bg=SIDEBAR_HOVER, fg=SIDEBAR_ACTIVE_FG, font=(FONT, 10, "bold"))
            else:
                btn.configure(bg=SIDEBAR_BG, fg=SIDEBAR_TEXT, font=(FONT, 10))

    def _page_overview(self):
        body = self._page_frame("overview", "Обзор", "")
        wrap = tk.Frame(body, bg=BG)
        wrap.pack(fill="both", expand=True, padx=24, pady=20)

        # карточка подключения
        conn_outer, conn = make_card(wrap, "Роутер",
                                     "SSH Entware dropbear. Пароль root хранится только в памяти на время сессии.")
        conn_outer.pack(fill="x", pady=(0, 14))
        row = tk.Frame(conn, bg=CARD)
        row.pack(fill="x", pady=(12, 0))

        col = tk.Frame(row, bg=CARD)
        col.pack(side="left", padx=(0, 14))
        field_label(col, "IP-адрес").pack(anchor="w", pady=(0, 3))
        self.host_entry = make_entry(col, self.host_var, width=16)
        self.host_entry.pack()
        self.host_entry.bind("<FocusIn>", lambda _e: self.host_entry.configure(show="")
                             if self.censor else None)
        self.host_entry.bind("<FocusOut>", lambda _e: self.host_entry.configure(show="•")
                             if self.censor else None)
        if self.censor:
            self.host_entry.configure(show="•")

        col = tk.Frame(row, bg=CARD)
        col.pack(side="left", padx=(0, 14))
        field_label(col, "SSH-порт").pack(anchor="w", pady=(0, 3))
        make_entry(col, self.port_var, width=7).pack()

        col = tk.Frame(row, bg=CARD)
        col.pack(side="left", padx=(0, 14))
        field_label(col, "Пароль root").pack(anchor="w", pady=(0, 3))
        self.pw_entry = make_entry(col, self.pw_var, width=20, show="•")
        self.pw_entry.pack()
        self.pw_entry.bind("<Return>", lambda _e: self.connect())

        col = tk.Frame(row, bg=CARD)
        col.pack(side="left", pady=(17, 0))
        self.btn_connect = make_button(col, "Подключиться", self.connect, kind="primary")
        self.btn_connect.pack()

        self.conn_hint = tk.Label(row, text="", bg=CARD, fg=MUTED, font=(FONT, 9))
        self.conn_hint.pack(side="right", pady=(17, 0))

        # плитки состояния
        cards = tk.Frame(wrap, bg=BG)
        cards.pack(fill="x", pady=(0, 14))
        for i in range(5):
            cards.grid_columnconfigure(i, weight=1, uniform="stat")

        def stat_card(parent, col_idx, title, total=5):
            outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
            outer.grid(row=0, column=col_idx, sticky="ew",
                       padx=(0, 10) if col_idx < total - 1 else 0)
            inner = tk.Frame(outer, bg=CARD)
            inner.pack(fill="both", expand=True, padx=14, pady=12)
            tk.Label(inner, text=title, bg=CARD, fg=MUTED, font=(FONT, 8)).pack(anchor="w")
            val = tk.Label(inner, text="—", bg=CARD, fg=TEXT, font=(FONT, 13, "bold"))
            val.pack(anchor="w", pady=(4, 0))
            sub = tk.Label(inner, text="", bg=CARD, fg=FAINT, font=(FONT, 8))
            sub.pack(anchor="w")
            return val, sub

        self.ov_xray, self.ov_xray_sub = stat_card(cards, 0, "XRAY")
        self.ov_nat, self.ov_nat_sub = stat_card(cards, 1, "ПЕРЕХВАТ LAN")
        self.ov_cfg, self.ov_cfg_sub = stat_card(cards, 2, "КОНФИГ")
        self.ov_domains, self.ov_domains_sub = stat_card(cards, 3, "САЙТОВ В VPN")
        self.ov_ks, self.ov_ks_sub = stat_card(cards, 4, "KILL SWITCH")
        self._render_killswitch()

        # две большие карточки
        duo = tk.Frame(wrap, bg=BG)
        duo.pack(fill="x", pady=(0, 14))
        duo.grid_columnconfigure(0, weight=1, uniform="duo")
        duo.grid_columnconfigure(1, weight=1, uniform="duo")

        key_outer, key = make_card(duo, "VPN-ключ сейчас",
                                   "Сервер, через который идут выбранные сайты")
        key_outer.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        self.ov_key = tk.Label(key, text="— подключитесь к роутеру —", bg=CARD, fg=TEXT,
                               font=(MONO, 9), justify="left", anchor="w")
        self.ov_key.pack(fill="x", pady=(10, 10))
        rowk = tk.Frame(key, bg=CARD)
        rowk.pack(fill="x")
        make_button(rowk, "Сменить ключ →", lambda: self.show_page("vpn"),
                    kind="primary", small=True).pack(side="left")
        make_button(rowk, "Показать полностью", self.show_key_details,
                    small=True).pack(side="left", padx=(8, 0))
        make_button(rowk, "↩ Восстановить рабочую", self.restore_good, small=True).pack(
            side="left", padx=(8, 0))

        out_outer, out = make_card(duo, "Выход в интернет через VPN",
                                   "Проверка curl с роутера через локальный SOCKS")
        out_outer.grid(row=0, column=1, sticky="nsew", padx=(7, 0))
        self.ov_egress = tk.Label(out, text="Проверка ещё не выполнялась", bg=CARD, fg=MUTED,
                                  font=(MONO, 9), justify="left", anchor="w")
        self.ov_egress.pack(fill="x", pady=(10, 10))
        rowo = tk.Frame(out, bg=CARD)
        rowo.pack(fill="x")
        self.btn_check = make_button(rowo, "Проверить выход", self.check_vpn_connection,
                                     kind="primary", small=True)
        self.btn_check.pack(side="left")
        make_button(rowo, "Перезапустить Xray", self.restart_xray, small=True).pack(
            side="left", padx=(8, 0))

        # подсказка
        hint_outer, hint = make_card(wrap, "Как это работает")
        hint_outer.pack(fill="x")
        hint_txt = tk.Label(
            hint,
            text=("Трафик сайтов из списка заворачивается в Xray и уходит через ваш VPN-сервер. "
                  "Остальные сайты идут напрямую. QUIC (UDP 443) принудительно переводится на TCP, "
                  "чтобы браузер не обходил туннель по HTTP/3."),
            bg=CARD, fg=MUTED, font=(FONT, 9), justify="left", anchor="w",
        )
        hint_txt.pack(fill="x", pady=(6, 0))

        def _wrap_hint(e):
            if e.width > 40:
                hint_txt.configure(wraplength=e.width)
        hint.bind("<Configure>", _wrap_hint)

    def _page_vpn(self):
        body = self._page_frame("vpn", "VPN-ключ", "")
        wrap = tk.Frame(body, bg=BG)
        wrap.pack(fill="both", expand=True, padx=24, pady=20)

        # баннер неприменённых изменений
        self.vpn_banner = tk.Frame(wrap, bg=ACCENT_SOFT, highlightbackground=ACCENT_BORDER,
                                   highlightthickness=1)
        self.vpn_banner_lbl = tk.Label(
            self.vpn_banner, text="Есть неприменённые изменения ключа",
            bg=ACCENT_SOFT, fg=ACCENT, font=(FONT, 10, "bold"))
        self.vpn_banner_lbl.pack(side="left", padx=16, pady=10)
        self.btn_apply_banner = make_button(
            self.vpn_banner, "Применить на роутер", self.apply_vpn, kind="primary", small=True)
        self.btn_apply_banner.pack(side="right", padx=12, pady=7)
        self.btn_revert_banner = make_button(
            self.vpn_banner, "Отменить", self.revert_vpn, kind="ghost", small=True)
        self.btn_revert_banner.pack(side="right", pady=7)

        # замена ключа — три способа
        rep_outer, rep = make_card(
            wrap, "Заменить ключ",
            "Выберите удобный способ. После импорта проверьте параметры и нажмите «Применить».")
        rep_outer.pack(fill="x", pady=(0, 14))
        self._vpn_replace_card = rep_outer

        tiles = tk.Frame(rep, bg=CARD)
        tiles.pack(fill="x", pady=(14, 0))
        for i in range(3):
            tiles.grid_columnconfigure(i, weight=1, uniform="tile")

        def tile(col, icon, title, desc, btn_text, command):
            box = tk.Frame(tiles, bg=TILE_BG, highlightbackground=BORDER, highlightthickness=1)
            box.grid(row=0, column=col, sticky="nsew",
                     padx=(0, 10) if col < 2 else 0)
            tk.Label(box, text=icon, bg=TILE_BG, fg=ACCENT,
                     font=(FONT, 18)).pack(anchor="w", padx=14, pady=(12, 0))
            tk.Label(box, text=title, bg=TILE_BG, fg=TEXT,
                     font=(FONT, 10, "bold")).pack(anchor="w", padx=14, pady=(4, 0))
            tk.Label(box, text=desc, bg=TILE_BG, fg=MUTED, font=(FONT, 8),
                     justify="left", anchor="w", wraplength=250).pack(
                anchor="w", padx=14, pady=(2, 8), fill="x")
            make_button(box, btn_text, command, small=True).pack(anchor="w", padx=14, pady=(0, 14))

        tile(0, "🔗", "Ссылка vless://",
             "Скопируйте «Поделиться» из v2rayN или панели провайдера и вставьте сюда.",
             "Вставить ссылку…", self.paste_link)
        tile(1, "📄", "Файл конфигурации",
             "config.json от v2rayN целиком или готовый outbound.json.",
             "Выбрать файл…", self.import_v2rayn)
        tile(2, "{}", "JSON вручную",
             "Полный outbound.json для нестандартных случаев и других протоколов.",
             "Открыть редактор…", self.open_json_editor)

        # текущий ключ
        cur_outer, cur = make_card(wrap, "Текущий ключ на роутере")
        cur_outer.pack(fill="x", pady=(0, 14))
        self.vpn_summary = tk.Label(cur, text="— подключитесь к роутеру —", bg=CARD, fg=TEXT,
                                    font=(MONO, 9), justify="left", anchor="w")
        self.vpn_summary.pack(fill="x", pady=(10, 10))
        rowc = tk.Frame(cur, bg=CARD)
        rowc.pack(fill="x")
        make_button(rowc, "Загрузить с роутера", self.connect, small=True).pack(side="left")
        make_button(rowc, "Показать JSON ключа", self.show_key_details, small=True).pack(
            side="left", padx=(8, 0))
        make_button(rowc, "Проверить соединение", self.check_vpn_connection, small=True).pack(
            side="left", padx=(8, 0))

        # параметры VLESS
        params_outer, params = make_card(wrap, "Параметры VLESS")
        params_outer.pack(fill="both", expand=True)
        self.btn_toggle_params = make_button(
            params, "▸ Показать параметры", self.toggle_params, kind="ghost", small=True)
        self.btn_toggle_params.pack(anchor="w", pady=(8, 0))
        self.params_body = tk.Frame(params, bg=CARD)
        self._build_vless_form(self.params_body)
        self._params_visible = False

    def _build_vless_form(self, form):
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)
        self._form_entries = {}

        def mkvar():
            var = tk.StringVar()
            var.trace_add("write", lambda *_a: self.on_form_edit())
            self.form_vars.append(var)
            return var

        def register_secret(attr, ent):
            if attr in SECRET_FIELDS:
                self._form_entries[attr] = ent
                ent.bind("<FocusIn>", lambda _e, w=ent: w.configure(show="")
                         if self.censor else None)
                ent.bind("<FocusOut>", lambda _e, w=ent: w.configure(show="•")
                         if self.censor else None)

        def add_field(row, col, text, attr, width=22, show=None):
            field_label(form, text).grid(row=row, column=col, sticky="w",
                                         padx=(0 if col == 0 else 16, 4), pady=(8, 2))
            var = mkvar()
            setattr(self, attr, var)
            ent = make_entry(form, var, width=width, show=show)
            ent.grid(row=row, column=col + 1, sticky="ew", pady=(8, 2))
            register_secret(attr, ent)
            return ent

        def add_combo(row, col, text, attr, values):
            field_label(form, text).grid(row=row, column=col, sticky="w",
                                         padx=(0 if col == 0 else 16, 4), pady=(8, 2))
            var = mkvar()
            setattr(self, attr, var)
            cb = ttk.Combobox(form, textvariable=var, values=values, state="readonly")
            cb.grid(row=row, column=col + 1, sticky="ew", pady=(8, 2))
            return cb

        self.e_address = add_field(0, 0, "Адрес сервера", "v_address")
        self.e_port = add_field(0, 2, "Порт", "v_port")
        field_label(form, "UUID").grid(row=1, column=0, sticky="w", padx=(0, 4), pady=(8, 2))
        self.v_uuid = mkvar()
        self.e_uuid = make_entry(form, self.v_uuid)
        self.e_uuid.grid(row=1, column=1, columnspan=3, sticky="ew", pady=(8, 2))
        register_secret("v_uuid", self.e_uuid)
        add_field(2, 0, "Flow", "v_flow")
        add_field(2, 2, "Encryption", "v_encryption")
        add_combo(3, 0, "Транспорт", "v_network", NETWORKS)
        add_combo(3, 2, "Security", "v_security", SECURITIES)
        add_field(4, 0, "SNI (serverName)", "v_sni")
        add_field(4, 2, "Fingerprint", "v_fp")
        add_field(5, 0, "Public key (pbk)", "v_pbk")
        add_field(5, 2, "Short ID (sid)", "v_sid")
        add_field(6, 0, "SpiderX (spx)", "v_spx")
        add_field(6, 2, "Host (HTTP/WS)", "v_host")
        add_field(7, 0, "Path / serviceName", "v_path")
        add_field(7, 2, "Mode (xhttp)", "v_mode")

        self.extra_label = field_label(form, "Extra (JSON для xhttp)")
        self.extra_label.grid(row=8, column=0, sticky="nw", padx=(0, 4), pady=(8, 2))
        self.v_extra = tk.Text(form, height=4, font=(MONO, 9), wrap="none", bg=INPUT_BG,
                               fg=TEXT, insertbackground=TEXT, relief="flat",
                               highlightthickness=1, highlightbackground=BORDER,
                               highlightcolor=ACCENT)
        self.v_extra.grid(row=8, column=1, columnspan=3, sticky="ew", pady=(8, 2))
        self.v_extra.bind("<KeyRelease>", lambda _e: self.on_form_edit())
        self.v_extra.bind("<FocusIn>", lambda _e: self.v_extra.configure(fg=TEXT))
        self.v_extra.bind("<FocusOut>", lambda _e: self._mask_extra())
        foot = tk.Frame(form, bg=CARD)
        foot.grid(row=9, column=0, columnspan=4, sticky="ew", pady=(14, 0))
        self.btn_apply_foot = make_button(foot, "Применить на роутер", self.apply_vpn,
                                          kind="primary")
        self.btn_apply_foot.pack(side="right")
        self.btn_revert_foot = make_button(foot, "Отменить изменения", self.revert_vpn,
                                           kind="ghost")
        self.btn_revert_foot.pack(side="right", padx=(0, 8))
        self.form_state_lbl = tk.Label(foot, text="", bg=CARD, fg=MUTED, font=(FONT, 9))
        self.form_state_lbl.pack(side="left")
        self._apply_censor_masks()

    def _mask_extra(self):
        try:
            if self.censor and self.v_extra is not self.root.focus_get():
                self.v_extra.configure(fg=INPUT_BG)
        except (tk.TclError, AttributeError):
            pass

    def _apply_extra_censor(self):
        if not hasattr(self, "v_extra"):
            return
        try:
            focused = self.v_extra is self.root.focus_get()
            self.v_extra.configure(fg=INPUT_BG if (self.censor and not focused) else TEXT)
            if hasattr(self, "extra_label"):
                self.extra_label.configure(
                    text="Extra (JSON) — нажмите, чтобы показать" if self.censor
                    else "Extra (JSON для xhttp)")
        except tk.TclError:
            pass

    def toggle_params(self):
        if self.outbound is None or self.outbound.get("protocol") != "vless":
            self.params_body.pack_forget()
            self._params_visible = False
            return
        if self._params_visible:
            self.params_body.pack_forget()
            self.btn_toggle_params.configure(text="▸ Показать параметры")
            self._params_visible = False
            self.root.after_idle(lambda: self._refresh_scroll("vpn"))
        else:
            self.params_body.pack(fill="both", expand=True, pady=(12, 0))
            self.btn_toggle_params.configure(text="▾ Скрыть параметры")
            self._params_visible = True

            def _show_and_scroll():
                self._refresh_scroll("vpn")
                self._canvases["vpn"].yview_moveto(1.0)
            self.root.after_idle(_show_and_scroll)

    def update_dirty_ui(self):
        if self.dirty:
            self.vpn_banner.pack(fill="x", pady=(0, 14), before=self._vpn_replace_card)
        else:
            self.vpn_banner.pack_forget()
        for b in (getattr(self, "btn_apply_banner", None),
                  getattr(self, "btn_apply_foot", None)):
            if b is not None:
                b.configure(
                    state="normal" if self.dirty else "disabled",
                    bg=ACCENT if self.dirty else DISABLED_BG,
                    fg=TEXT_ON_ACCENT if self.dirty else DISABLED_FG,
                    disabledforeground=DISABLED_FG,
                    activebackground=ACCENT_HOVER,
                )
        for b in (getattr(self, "btn_revert_banner", None),
                  getattr(self, "btn_revert_foot", None)):
            if b is not None:
                b.configure(state="normal" if self.dirty else "disabled")
        txt = ("Есть неприменённые изменения — нажмите «Применить на роутер»"
               if self.dirty else "Изменений нет")
        if hasattr(self, "form_state_lbl"):
            self.form_state_lbl.configure(text=txt, fg=ACCENT if self.dirty else MUTED)

    def show_key_details(self):
        if self.outbound is None:
            messagebox.showinfo("VPN-ключ", "Сначала подключитесь к роутеру.", parent=self.root)
            return
        self.open_json_view(json.dumps(self.outbound, indent=2, ensure_ascii=False),
                            title="Текущий outbound.json")

    def open_json_view(self, text, title="JSON"):
        shown = self.mask(text)
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("780x600")
        win.minsize(480, 320)
        win.configure(bg=BG)
        win.transient(self.root)
        win.bind("<Escape>", lambda _e: win.destroy())

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(shown)
            self.set_status("JSON скопирован в буфер обмена (с учётом цензуры)")

        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", side="bottom", padx=10, pady=(0, 10))
        make_button(bar, "Закрыть", win.destroy).pack(side="right")
        make_button(bar, "Скопировать", copy, kind="primary").pack(side="right", padx=(0, 8))
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=10)
        box = tk.Text(body, font=(MONO, 9), wrap="none", bg=CONSOLE_BG, fg=CONSOLE_FG,
                      insertbackground=CONSOLE_FG, relief="flat", padx=12, pady=10)
        sb = ttk.Scrollbar(body, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=sb.set)
        box.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        box.insert("1.0", shown)
        box.configure(state="disabled")

    # ---------------------------------------------------- формы key/outbound
    def set_summary(self, ob: dict):
        text = self.mask("\n".join(vpntool.outbound_summary(ob)))
        self.vpn_summary.configure(text=text)
        self.update_overview_key(ob)

    def update_overview_key(self, ob: dict | None):
        if not ob:
            self.ov_key.configure(text="— подключитесь к роутеру —", fg=MUTED)
            return
        st = ob.get("settings") or {}
        ss = ob.get("streamSettings") or {}
        lines = [
            f"Протокол:   {ob.get('protocol')}",
            f"Сервер:     {st.get('address', '?')}:{st.get('port', '?')}",
            f"Транспорт:  {ss.get('network', 'tcp')} + {ss.get('security', 'none')}",
        ]
        rs = ss.get("realitySettings") or {}
        ts = ss.get("tlsSettings") or {}
        sni = rs.get("serverName") or ts.get("serverName") or ""
        if sni:
            lines.append(f"SNI:        {sni}")
        self.ov_key.configure(text=self.mask("\n".join(lines)), fg=TEXT)

    def on_form_edit(self):
        if self._loading or self.outbound is None:
            return
        if self.outbound.get("protocol") != "vless":
            return
        if not self.dirty:
            self.dirty = True
            self.update_dirty_ui()

    def fill_form(self, ob: dict):
        self._loading = True
        try:
            self.outbound = ob
            st = ob.get("settings") if isinstance(ob.get("settings"), dict) else {}
            ss = ob.get("streamSettings") if isinstance(ob.get("streamSettings"), dict) else {}
            rs = ss.get("realitySettings") if isinstance(ss.get("realitySettings"), dict) else {}
            ts = ss.get("tlsSettings") if isinstance(ss.get("tlsSettings"), dict) else {}
            network = str(ss.get("network") or "tcp").lower()
            if network == "splithttp":
                network = "xhttp"
            security = str(ss.get("security") or "none").lower()

            self.v_address.set(str(st.get("address", "")))
            self.v_port.set(str(st.get("port", "")))
            self.v_uuid.set(str(st.get("id", "")))
            self.v_flow.set(str(st.get("flow", "")))
            self.v_encryption.set(str(st.get("encryption", "none")))
            self.v_network.set(network)
            self.v_security.set(security)
            self.v_sni.set(str(rs.get("serverName") or ts.get("serverName") or ""))
            self.v_fp.set(str(rs.get("fingerprint") or ts.get("fingerprint") or ""))
            self.v_pbk.set(str(rs.get("publicKey", "")))
            self.v_sid.set(str(rs.get("shortId", "")))
            self.v_spx.set(str(rs.get("spiderX", "")))

            host = path = mode = ""
            extra = None
            if network in ("xhttp", "splithttp"):
                xs = ss.get("xhttpSettings") or ss.get("splithttpSettings") or {}
                host = str(xs.get("host", ""))
                path = str(xs.get("path", "/"))
                mode = str(xs.get("mode", ""))
                extra = xs.get("extra")
            elif network == "ws":
                ws = ss.get("wsSettings") or {}
                host = str((ws.get("headers") or {}).get("Host", ""))
                path = str(ws.get("path", "/"))
            elif network in ("httpupgrade", "http", "h2"):
                key = "httpupgradeSettings" if network == "httpupgrade" else "httpSettings"
                hs = ss.get(key) or {}
                host = str(hs.get("host", ""))
                path = str(hs.get("path", "/"))
            elif network == "grpc":
                gs = ss.get("grpcSettings") if isinstance(ss.get("grpcSettings"), dict) else {}
                host = str(gs.get("authority", ""))
                path = str(gs.get("serviceName", ""))
            elif network == "tcp":
                tcp = ss.get("tcpSettings") if isinstance(ss.get("tcpSettings"), dict) else {}
                header = tcp.get("header") if isinstance(tcp.get("header"), dict) else {}
                req = header.get("request") if isinstance(header.get("request"), dict) else {}
                hosts = (req.get("headers") or {}).get("Host") or []
                paths = req.get("path") or []
                host = str(hosts[0]) if hosts else ""
                path = str(paths[0]) if paths else ""
                mode = str(header.get("type", ""))
            self.v_host.set(host)
            self.v_path.set(path)
            self.v_mode.set(mode)
            self.v_extra.delete("1.0", "end")
            if extra:
                self.v_extra.insert("1.0", json.dumps(extra, indent=2, ensure_ascii=False))

            is_vless = ob.get("protocol") == "vless"
            self.btn_apply_foot.configure(state="disabled")
            self.dirty = False
            self.update_dirty_ui()
            self.set_summary(ob)
            if is_vless:
                self.btn_toggle_params.configure(state="normal")
            if not is_vless:
                self.params_body.pack_forget()
                self._params_visible = False
                self.btn_toggle_params.configure(
                    text="▸ Параметры (только VLESS)", state="disabled")
                self.vpn_summary.configure(
                    text=self.mask("\n".join(vpntool.outbound_summary(ob))) +
                    "\n\n(тип не VLESS — правьте через «JSON вручную»)")
        finally:
            self._loading = False

    def revert_vpn(self):
        if not self.dirty:
            return
        base = getattr(self, "_applied_outbound", None) or self.outbound
        if base is not None:
            self.fill_form(copy.deepcopy(base))
            self.log("Изменения ключа отменены, форма восстановлена из применённого ключа")

    def collect_outbound(self) -> dict:
        if not isinstance(self.outbound, dict) or self.outbound.get("protocol") != "vless":
            raise vpntool.ToolError("Форма доступна только для VLESS. Используйте «JSON вручную».")
        ob = copy.deepcopy(self.outbound)
        ob["tag"] = "proxy"
        st = ob.setdefault("settings", {})

        addr = self.v_address.get().strip()
        if not addr:
            raise vpntool.ToolError("Не заполнен адрес сервера")
        try:
            port = int(self.v_port.get().strip())
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            raise vpntool.ToolError("Порт должен быть числом 1..65535")
        uid = self.v_uuid.get().strip()
        if not uid:
            raise vpntool.ToolError("Не заполнен UUID")
        st["address"] = addr
        st["port"] = port
        st["id"] = uid
        st["encryption"] = self.v_encryption.get().strip() or "none"
        flow = self.v_flow.get().strip()
        if flow:
            st["flow"] = flow
        else:
            st.pop("flow", None)

        ss = ob.setdefault("streamSettings", {})
        network = self.v_network.get().strip() or "tcp"
        if network == "splithttp":
            network = "xhttp"
        security = self.v_security.get().strip() or "none"
        ss["network"] = network
        ss["security"] = security
        sni = self.v_sni.get().strip()
        fp = self.v_fp.get().strip()

        if security == "reality":
            ss.pop("tlsSettings", None)
            rs = ss.setdefault("realitySettings", {})
            pbk = self.v_pbk.get().strip()
            if not pbk:
                raise vpntool.ToolError("Для REALITY нужен Public key (pbk)")
            rs["serverName"] = sni
            rs["fingerprint"] = fp or "chrome"
            rs.setdefault("show", False)
            rs["publicKey"] = pbk
            rs["shortId"] = self.v_sid.get().strip()
            rs["spiderX"] = self.v_spx.get().strip() or "/"
        elif security == "tls":
            ss.pop("realitySettings", None)
            ts = ss.setdefault("tlsSettings", {})
            if sni:
                ts["serverName"] = sni
            else:
                ts.pop("serverName", None)
            if fp:
                ts["fingerprint"] = fp
            else:
                ts.pop("fingerprint", None)
        else:
            ss.pop("realitySettings", None)
            ss.pop("tlsSettings", None)

        host = self.v_host.get().strip()
        path = self.v_path.get().strip()
        mode = self.v_mode.get().strip()

        if network in ("xhttp", "splithttp"):
            for key in TRANSPORT_KEYS:
                if key != "xhttpSettings":
                    ss.pop(key, None)
            xs = ss.setdefault("xhttpSettings", {})
            xs["path"] = path or "/"
            if host:
                xs["host"] = host
            else:
                xs.pop("host", None)
            if mode:
                xs["mode"] = mode
            else:
                xs.pop("mode", None)
            extra_txt = self.v_extra.get("1.0", "end").strip()
            if extra_txt:
                try:
                    extra = json.loads(extra_txt)
                except json.JSONDecodeError as exc:
                    raise vpntool.ToolError(f"Extra — некорректный JSON: {exc}")
                if not isinstance(extra, dict):
                    raise vpntool.ToolError("Extra должен быть JSON-объектом")
                if mode and "mode" in extra:
                    extra["mode"] = mode
                xs["extra"] = extra
            else:
                xs.pop("extra", None)
        elif network == "ws":
            for key in TRANSPORT_KEYS:
                if key != "wsSettings":
                    ss.pop(key, None)
            ws = ss.setdefault("wsSettings", {})
            ws["path"] = path or "/"
            headers = ws.get("headers") if isinstance(ws.get("headers"), dict) else {}
            if host:
                headers["Host"] = host
            else:
                headers.pop("Host", None)
            if headers:
                ws["headers"] = headers
            else:
                ws.pop("headers", None)
        elif network == "grpc":
            for key in TRANSPORT_KEYS:
                if key != "grpcSettings":
                    ss.pop(key, None)
            gr = ss.setdefault("grpcSettings", {})
            gr["serviceName"] = path
            if host:
                gr["authority"] = host
            else:
                gr.pop("authority", None)
        elif network in ("httpupgrade", "http", "h2"):
            if network == "httpupgrade":
                key = "httpupgradeSettings"
            else:
                key = "httpSettings"
            for k in TRANSPORT_KEYS:
                if k != key:
                    ss.pop(k, None)
            hs = ss.setdefault(key, {})
            hs["path"] = path or "/"
            if host:
                hs["host"] = host
            else:
                hs.pop("host", None)
        elif network == "tcp":
            for key in TRANSPORT_KEYS:
                if key != "tcpSettings":
                    ss.pop(key, None)
            tcp = ss.setdefault("tcpSettings", {})
            header = tcp.get("header") if isinstance(tcp.get("header"), dict) else {}
            htype = (mode or str(header.get("type") or "none")).strip() or "none"
            header["type"] = htype
            if htype == "http":
                req = header.get("request") if isinstance(header.get("request"), dict) else {}
                if path:
                    req["path"] = [path]
                else:
                    req.pop("path", None)
                if host:
                    hdrs = req.get("headers") if isinstance(req.get("headers"), dict) else {}
                    hdrs["Host"] = [host]
                    req["headers"] = hdrs
                else:
                    hdrs = req.get("headers")
                    if isinstance(hdrs, dict):
                        hdrs.pop("Host", None)
                        if not hdrs:
                            req.pop("headers", None)
                if req:
                    header["request"] = req
                else:
                    header.pop("request", None)
            else:
                header.pop("request", None)
            tcp["header"] = header
        elif network in ("kcp", "quic"):
            key = "kcpSettings" if network == "kcp" else "quicSettings"
            for k in TRANSPORT_KEYS:
                if k != key:
                    ss.pop(k, None)
            ss.setdefault(key, {})
        else:
            raise vpntool.ToolError(f"Неизвестный транспорт: {network}")
        # любой Settings-блок, не соответствующий выбранному network, убираем
        expected = {
            "xhttp": "xhttpSettings", "ws": "wsSettings", "grpc": "grpcSettings",
            "httpupgrade": "httpupgradeSettings", "http": "httpSettings",
            "h2": "httpSettings", "tcp": "tcpSettings", "kcp": "kcpSettings",
            "quic": "quicSettings",
        }.get(network)
        for k in TRANSPORT_KEYS:
            if k != expected:
                ss.pop(k, None)

        vpntool.validate_outbound(ob)
        return ob

    def _page_sites(self):
        body = self._page_frame("sites", "Сайты через VPN", "")
        wrap = tk.Frame(body, bg=BG)
        wrap.pack(fill="both", expand=True, padx=24, pady=20)

        add_outer, add = make_card(
            wrap, "Добавить сайт в VPN",
            "Домен или полная ссылка. Поддомены (www, api, cdn…) покрываются автоматически. "
            "Изменение сразу применяется на роутере.")
        add_outer.pack(fill="x", pady=(0, 14))
        row = tk.Frame(add, bg=CARD)
        row.pack(fill="x", pady=(12, 0))
        self.domain_var = tk.StringVar()
        self.domain_entry = make_entry(row, self.domain_var)
        self.domain_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.domain_entry.bind("<Return>", lambda _e: self.add_domains())
        self.btn_add_domain = make_button(row, "＋  Добавить", self.add_domains, kind="primary")
        self.btn_add_domain.pack(side="left")
        tk.Label(add, text="Можно вставить несколько через пробел или по одному в строке.",
                 bg=CARD, fg=FAINT, font=(FONT, 8)).pack(anchor="w", pady=(6, 0))

        list_outer, lst = make_card(wrap)
        list_outer.pack(fill="both", expand=True)
        top = tk.Frame(lst, bg=CARD)
        top.pack(fill="x")

        search_box = tk.Frame(top, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1)
        search_box.pack(side="left", fill="x", expand=True)
        tk.Label(search_box, text="🔍", bg=INPUT_BG, fg=FAINT, font=(FONT, 9)).pack(
            side="left", padx=(8, 2))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_a: self.render_domains())
        se = tk.Entry(search_box, textvariable=self.search_var, bg=INPUT_BG, fg=TEXT,
                      relief="flat", font=(FONT, 10), insertbackground=TEXT)
        se.pack(side="left", fill="x", expand=True, padx=(0, 8), pady=6)

        self.domains_count = tk.Label(top, text="0", bg=ACCENT_SOFT, fg=ACCENT,
                                      font=(FONT, 9, "bold"), padx=10, pady=4)
        self.domains_count.pack(side="left", padx=(10, 0))

        bar = tk.Frame(top, bg=CARD)
        bar.pack(side="right")
        self.btn_del_domains = make_button(bar, "Удалить выбранные", self.del_domains,
                                           kind="danger", small=True)
        self.btn_del_domains.pack(side="left", padx=(8, 0))
        make_button(bar, "Импорт…", self.import_domains, small=True).pack(side="left", padx=(8, 0))
        make_button(bar, "Экспорт…", self.export_domains, small=True).pack(side="left", padx=(8, 0))
        make_button(bar, "↻", self.refresh_domains, small=True).pack(side="left", padx=(8, 0))

        lrow = tk.Frame(lst, bg=CARD)
        lrow.pack(fill="both", expand=True, pady=(12, 0))
        self.domains_list = tk.Listbox(
            lrow, selectmode="extended", font=(FONT, 10), activestyle="none",
            bg=INPUT_BG, fg=TEXT, selectbackground=SELECT_BG, selectforeground=TEXT,
            relief="flat", highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT, height=18,
        )
        sb = ttk.Scrollbar(lrow, orient="vertical", command=self.domains_list.yview)
        self.domains_list.configure(yscrollcommand=sb.set)
        self.domains_list.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.domains_list.bind("<Delete>", lambda _e: self.del_domains())

        foot = tk.Frame(lst, bg=CARD)
        foot.pack(fill="x", pady=(8, 0))
        self.sites_hint = tk.Label(
            foot, text="Выберите строки (Ctrl/Shift) и нажмите «Удалить выбранные» или клавишу Delete.",
            bg=CARD, fg=FAINT, font=(FONT, 8))
        self.sites_hint.pack(anchor="w")

    def _page_log(self):
        body = self._page_frame("log", "Журнал", "")
        wrap = tk.Frame(body, bg=BG)
        wrap.pack(fill="both", expand=True, padx=24, pady=20)

        outer = tk.Frame(wrap, bg=CONSOLE_BG, highlightbackground=BORDER, highlightthickness=1)
        outer.pack(fill="both", expand=True)
        row = tk.Frame(outer, bg=CONSOLE_BG)
        row.pack(fill="x", padx=14, pady=(10, 0))
        tk.Label(row, text="События программы", bg=CONSOLE_BG, fg=LOG_HEADER,
                 font=(FONT, 9, "bold")).pack(side="left")
        make_button(row, "Очистить", self.clear_log, kind="ghost", small=True).pack(side="right")
        make_button(row, "Скопировать", self.copy_log, kind="ghost", small=True).pack(
            side="right", padx=(0, 8))

        txt_frame = tk.Frame(outer, bg=CONSOLE_BG)
        txt_frame.pack(fill="both", expand=True, padx=10, pady=10)
        self.log_text = tk.Text(txt_frame, font=(MONO, 9), wrap="word", state="disabled",
                                bg=CONSOLE_BG, fg=CONSOLE_FG, insertbackground=CONSOLE_FG,
                                relief="flat", padx=6, pady=6)
        sb = ttk.Scrollbar(txt_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.log_text.tag_configure("dim", foreground=LOG_DIM)
        self.log_text.tag_configure("err", foreground=LOG_ERR)
        self.log_text.tag_configure("ok", foreground=LOG_OK)

    # ------------------------------------------------------------- журнал/статус
    def log(self, text: str, tag: str | None = None):
        stamp = time.strftime("%H:%M:%S")
        entry = (stamp, str(text), tag or "")
        self._log_entries.append(entry)
        if len(self._log_entries) > 5000:
            del self._log_entries[:1000]
            self._render_log()
            return
        if not hasattr(self, "log_text"):
            return
        self._insert_log_entry(entry)

    def _insert_log_entry(self, entry):
        stamp, body, tag = entry
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] ", "dim")
        self.log_text.insert("end", self.mask(body).rstrip() + "\n", tag)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _render_log(self):
        if not hasattr(self, "log_text"):
            return
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        for entry in self._log_entries:
            self._insert_log_entry(entry)

    def clear_log(self):
        self._log_entries.clear()
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.log_text.get("1.0", "end").strip())
        self.set_status("Журнал скопирован в буфер обмена")

    def set_status(self, text: str):
        self.statusbar.configure(text=self.mask(text))

    def _set_controls_enabled(self, enabled: bool):
        """Блокирует/разблокирует кнопки действий, пока идёт фоновая операция."""
        def walk(widget):
            for child in widget.winfo_children():
                if isinstance(child, tk.Button):
                    try:
                        child.configure(state="normal" if enabled else "disabled")
                    except tk.TclError:
                        pass
                walk(child)
        for area in (getattr(self, "content", None), getattr(self, "topbar", None)):
            if area is not None:
                walk(area)
        if enabled and hasattr(self, "update_dirty_ui"):
            self.update_dirty_ui()
            if hasattr(self, "btn_toggle_params"):
                is_vless = bool(self.outbound and self.outbound.get("protocol") == "vless")
                self.btn_toggle_params.configure(state="normal" if is_vless else "disabled")

    def set_busy(self, busy: bool, label: str = ""):
        self.busy = busy
        if busy:
            self.busy_label.configure(text="⏳ " + (label or "работаю…"))
            self._set_controls_enabled(False)
        else:
            self.busy_label.configure(text="")
            self._set_controls_enabled(True)

    # ------------------------------------------------------------- настройки
    def on_close(self):
        if self.busy:
            if not messagebox.askyesno(
                    "Операция ещё выполняется",
                    "Дождаться завершения лучше, чем закрывать окно сейчас.\n"
                    "Закрыть программу всё равно?",
                    parent=self.root):
                return
        elif self.dirty:
            if not messagebox.askyesno(
                    "Неприменённые изменения",
                    "Изменения ключа не применены на роутер.\nЗакрыть программу?",
                    parent=self.root):
                return
        try:
            self.save_settings()
        except Exception as exc:
            print(f"не удалось сохранить настройки: {exc}", file=sys.stderr)
        self.root.destroy()

    def load_settings(self) -> dict:
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_settings(self):
        data = {k: self.settings[k] for k in ("user", "hostkey", "plink", "theme", "censor")
                if k in self.settings}
        data["host"] = self.host_var.get().strip() or vpntool.DEFAULT_HOST
        try:
            data["port"] = int(self.port_var.get().strip())
        except ValueError:
            data["port"] = vpntool.DEFAULT_PORT
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def make_router(self) -> vpntool.Router:
        host = self.host_var.get().strip()
        if not host:
            raise vpntool.ToolError("Укажите IP роутера")
        try:
            port = int(self.port_var.get().strip())
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            raise vpntool.ToolError("Порт SSH должен быть числом 1..65535")
        password = self.pw_var.get()
        if not password:
            raise vpntool.ToolError("Введите пароль root")
        ns = argparse.Namespace(
            host=host, port=port,
            user=self.settings.get("user", vpntool.DEFAULT_USER),
            hostkey=self.settings.get("hostkey", vpntool.DEFAULT_HOSTKEY),
            plink=self.settings.get("plink") or None,
            password=password,
        )
        return vpntool.Router(ns)

    # ------------------------------------------------------------- фон/очередь
    def run_async(self, label: str, fn, on_ok=None):
        if self.busy:
            messagebox.showinfo("Подождите", "Предыдущая операция ещё выполняется.",
                                parent=self.root)
            return
        self.set_busy(True, label + "…")
        self.set_status(label + "…")
        self.log(f"→ {label}")

        def work():
            result = None
            try:
                result = fn()
            except BaseException as exc:  # noqa: BLE001 — в т.ч. SystemExit, чтобы не заклинить busy
                result = exc
            finally:
                try:
                    self._result_q.put((result, label, on_ok))
                except Exception:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _poll_results(self):
        try:
            while True:
                result, label, on_ok = self._result_q.get_nowait()
                self.finish(result, label, on_ok)
        except queue.Empty:
            pass
        except Exception as exc:  # noqa: BLE001
            self.log(f"ошибка обработки результата: {exc}", "err")
        try:
            self.root.after(80, self._poll_results)
        except tk.TclError:
            pass

    def finish(self, result, label: str, on_ok):
        self.set_busy(False)
        if isinstance(result, BaseException):
            self.set_status("Ошибка: " + label)
            self.log(f"ОШИБКА: {result}", "err")
            self._flash_chip_error()
            messagebox.showerror("Ошибка", str(result), parent=self.root)
            return
        if isinstance(result, str) and result.strip():
            self.log(result.strip(), "ok")
        self.set_status("Готово: " + label)
        if on_ok is not None:
            try:
                on_ok(result)
            except Exception as exc:  # noqa: BLE001
                self.log(f"ОШИБКА: {exc}", "err")
                messagebox.showerror("Ошибка", str(exc), parent=self.root)

    def _flash_chip_error(self):
        if not self.connected:
            self.status_chip.configure(text="●  нет связи", bg=RED_SOFT, fg=RED)

    def _set_chip_connected(self, ok: bool):
        self.connected = bool(ok)
        if ok:
            self.status_chip.configure(text="●  подключено", bg=GREEN_SOFT, fg=GREEN)
            self.btn_connect.configure(text="↻  Обновить данные")
            self.conn_hint.configure(
                text=self.mask(f"SSH: {self.settings.get('user', vpntool.DEFAULT_USER)}@"
                               f"{self.host_var.get().strip()}:{self.port_var.get().strip()}"))
        else:
            self.status_chip.configure(text="●  не подключено", bg=AMBER_SOFT, fg=AMBER)
            self.btn_connect.configure(text="Подключиться")
            self.conn_hint.configure(text="")

    def _confirm_discard_dirty(self) -> bool:
        if not self.dirty:
            return True
        return messagebox.askyesno(
            "Есть неприменённые изменения",
            "В форме ключа есть неприменённые изменения.\n"
            "Отменить их и перечитать данные с роутера?",
            parent=self.root)

    def _reset_egress(self):
        self._egress_data = None
        if hasattr(self, "ov_egress"):
            self.ov_egress.configure(text="Проверка ещё не выполнялась", fg=MUTED)

    def _render_egress(self):
        d = self._egress_data
        if not d or not hasattr(self, "ov_egress"):
            return
        ip = self.mask(d.get("ip", "?"))
        loc = d.get("loc", "?")
        colo = d.get("colo", "?")
        proto = d.get("http", "?")
        tls = d.get("tls", "?")
        text = f"IP: {ip}\nСтрана: {loc}  ·  узел: {colo}\nHTTP: {proto}  ·  TLS: {tls}"
        self.ov_egress.configure(text=text, fg=TEXT)

    # ------------------------------------------------------------- подключение
    def connect(self, skip_dirty_check: bool = False):
        if self.busy:
            return
        if not skip_dirty_check and not self._confirm_discard_dirty():
            return
        try:
            self.save_settings()
        except Exception:
            pass
        try:
            r = self.make_router()
        except Exception as exc:
            self._set_chip_connected(False)
            messagebox.showerror("Подключение", str(exc), parent=self.root)
            return
        self.status_chip.configure(text="●  подключение…", bg=ACCENT_SOFT, fg=ACCENT)

        def work():
            st = self.gather_status(r)
            domains_text = vpntool.fetch_domains(r)
            ob = vpntool.fetch_outbound(r)
            return {"status": st, "domains_text": domains_text, "outbound": ob}

        self.run_async("Подключение и чтение настроек", work, self.on_connected)

    def on_connected(self, res: dict):
        self.domains_text = res["domains_text"]
        self.render_domains()
        self.fill_form(res["outbound"])
        self._applied_outbound = copy.deepcopy(res["outbound"])
        self._set_chip_connected(True)
        self.apply_status(res["status"], res["outbound"])
        self._reset_egress()
        st = res.get("status") or {}
        self.log(f"Xray: {st.get('xray_line', '—')}")
        self.log(f"Подключено: {self.host_var.get().strip()}:{self.port_var.get().strip()}, "
                 f"доменов {len(vpntool.active_domains(self.domains_text))}", "ok")

    def apply_status(self, st: dict, ob: dict | None = None):
        # плитки
        if st.get("xray_ok"):
            self.ov_xray.configure(text="Работает", fg=GREEN)
            self.ov_xray_sub.configure(text=st.get("xray_pid", "процесс запущен"))
        else:
            self.ov_xray.configure(text="Остановлен", fg=RED)
            self.ov_xray_sub.configure(text="проверьте журнал")

        if st.get("nat_ok"):
            self.ov_nat.configure(text="Активен", fg=GREEN)
            self.ov_nat_sub.configure(text="правило XRAY_REDIRECT в nat")
        else:
            self.ov_nat.configure(text="Нет правила", fg=RED)
            self.ov_nat_sub.configure(text="трафик не перехватывается")

        if st.get("cfg_ok"):
            self.ov_cfg.configure(text="ОК", fg=GREEN)
            self.ov_cfg_sub.configure(text="xray -test пройден")
        else:
            self.ov_cfg.configure(text="Ошибка", fg=RED)
            self.ov_cfg_sub.configure(text="конфиг не проходит проверку")

        nd = st.get("domains")
        if nd is not None:
            self.ov_domains.configure(text=str(nd), fg=TEXT)
            self.ov_domains_sub.configure(text="идут через VPN")

        self.killswitch = bool(st.get("ks_on"))
        self._render_killswitch()

        if ob is not None:
            self.update_overview_key(ob)
        if st.get("vpn_error"):
            self.ov_key.configure(text=self.mask(st["vpn_error"]), fg=RED)

    def gather_status(self, r: vpntool.Router) -> dict:
        st: dict = {}
        rc, out = r.run(f"exec {vpntool.R_INIT} status")
        first = out.splitlines()[0] if out.splitlines() else f"rc={rc}"
        st["xray_line"] = first
        st["xray_ok"] = "running" in first.lower()
        if "pid" in first.lower():
            st["xray_pid"] = first.split("pid")[-1].strip(" )")
        rc, rules = r.run("exec iptables -t nat -S PREROUTING")
        st["nat_ok"] = any("XRAY_REDIRECT" in l for l in rules.splitlines())
        rc, _tst = r.run(f"exec /opt/sbin/xray run -test -c {vpntool.R_CONFIG}")
        st["cfg_ok"] = rc == 0
        rc_ks, ks_out = r.run(f"exec {vpntool.R_KILLSWITCH} status")
        st["ks_on"] = rc_ks == 0 and ks_out.strip().splitlines()[-1:] == ["on"]
        try:
            st["domains"] = len(vpntool.active_domains(vpntool.fetch_domains(r)))
        except vpntool.ToolError:
            st["domains"] = None
        return st

    def refresh_all(self):
        if self.busy:
            return
        self.connect()

    def check_vpn_connection(self):
        if self.busy:
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Проверка выхода", str(exc), parent=self.root)
            return

        def work():
            rc, out = r.run(
                f"exec {vpntool.R_CURL} -s -m 20 --socks5-hostname 127.0.0.1:10808 "
                "https://chatgpt.com/cdn-cgi/trace", timeout=40)
            if rc != 0 or not out.strip():
                raise vpntool.ToolError("проверка не удалась: " + (out.strip() or "пустой ответ"))
            data = {}
            for line in out.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    data[k.strip()] = v.strip()
            return data

        def on_ok(data: dict):
            self._egress_data = dict(data)
            self._render_egress()
            ip = data.get("ip", "?")
            loc = data.get("loc", "?")
            colo = data.get("colo", "?")
            proto = data.get("http", "?")
            tls = data.get("tls", "?")
            self.log(f"Выход через VPN: {ip} ({loc}, {colo}, {proto}, {tls})", "ok")

        self.run_async("Проверка выхода через VPN", work, on_ok)

    def restore_good(self):
        if self.busy:
            return
        if not messagebox.askyesno(
                "Восстановление",
                "Вернуть последнюю рабочую конфигурацию (VPN-ключ и список сайтов)?\n"
                "Текущие значения на роутере будут заменены сохранёнными.",
                parent=self.root):
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Восстановление", str(exc), parent=self.root)
            return

        def work():
            out = r.must(f"exec {vpntool.R_RESTORE}")
            return out or "рабочая конфигурация восстановлена"

        def on_ok(res):
            self.log(f"Восстановление: {res}", "ok")
            self.connect()

        self.run_async("Восстановление рабочей конфигурации", work, on_ok)

    def restart_xray(self):
        if self.busy:
            return
        if not messagebox.askyesno(
                "Перезапуск Xray",
                "Перезапустить Xray на роутере?\n"
                "Активные соединения через VPN на несколько секунд прервутся.",
                parent=self.root):
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Перезапуск Xray", str(exc), parent=self.root)
            return

        def work():
            out = r.must(f"exec {vpntool.R_INIT} restart")
            return out or "Xray перезапущен"

        def on_ok(_res):
            self._reset_egress()
            self.connect()

        self.run_async("Перезапуск Xray", work, on_ok)

    def sync_local(self):
        if self.busy:
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Синхронизация", str(exc), parent=self.root)
            return

        def work():
            text = vpntool.fetch_domains(r)
            ob = vpntool.fetch_outbound(r)
            vpntool.save_local("domains.txt", text)
            vpntool.save_local("outbound.json", json.dumps(ob, indent=2, ensure_ascii=False) + "\n")
            return (f"Сохранено в {vpntool.LOCAL_ROUTER}: "
                    f"domains.txt ({len(vpntool.active_domains(text))} доменов), outbound.json")

        self.run_async("Синхронизация с роутером", work)

    # ------------------------------------------------------------- VPN-ключ
    def apply_vpn(self):
        if self.busy:
            return
        try:
            ob = self.collect_outbound()
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Применение ключа", str(exc), parent=self.root)
            return
        text = json.dumps(ob, indent=2, ensure_ascii=False) + "\n"

        def work():
            out = r.push_and_apply("outbound", text.encode("utf-8"))
            vpntool.save_local("outbound.json", text)
            return out

        def on_ok(out: str):
            self._applied_outbound = copy.deepcopy(ob)
            self.fill_form(ob)
            self._reset_egress()
            self.log("Ключ применён на роутере", "ok")
            self.connect(skip_dirty_check=True)

        self.run_async("Применение VPN-ключа на роутер", work, on_ok)

    def _load_new_outbound(self, ob: dict, source_desc: str):
        if self.dirty and not messagebox.askyesno(
                "Заменить ключ в форме",
                "В форме уже есть неприменённые изменения.\n"
                "Заменить их новым ключом?",
                parent=self.root):
            return
        self.fill_form(ob)
        is_vless = ob.get("protocol") == "vless"
        self.dirty = is_vless
        self.update_dirty_ui()
        if is_vless:
            if not self._params_visible:
                self.toggle_params()
        else:
            self.log("Протокол не VLESS: правьте и применяйте через «JSON вручную»")
        self.show_page("vpn")
        st = ob.get("settings") or {}
        ss = ob.get("streamSettings") or {}
        self.log(f"Загружен новый ключ ({source_desc}): {ob.get('protocol')} "
                 f"{mask_host(str(st.get('address', '?')))}:{st.get('port', '?')} / "
                 f"{ss.get('network', 'tcp')} + {ss.get('security', 'none')}")
        self.set_status("Ключ загружен в форму — проверьте параметры и нажмите «Применить на роутер»")

    def import_v2rayn(self):
        if self.busy:
            return
        initial = self.settings.get("last_dir") or ""
        path = filedialog.askopenfilename(
            parent=self.root, title="Выберите config.json от v2rayN или outbound.json",
            initialdir=initial or None,
            filetypes=[("JSON", "*.json"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            doc = json.loads(pathlib.Path(path).read_text(encoding="utf-8-sig"))
            ob = vpntool.extract_outbound(doc)
        except Exception as exc:
            messagebox.showerror("Импорт ключа", str(exc), parent=self.root)
            return
        self.settings["last_dir"] = str(pathlib.Path(path).parent)
        self._load_new_outbound(ob, pathlib.Path(path).name)

    def paste_link(self):
        if self.busy:
            return
        win = tk.Toplevel(self.root)
        win.title("Ссылка vless://")
        win.geometry("640x260")
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()
        tk.Label(win, text="Вставьте ссылку «Поделиться» из v2rayN или панели провайдера",
                 bg=BG, fg=TEXT, font=(FONT, 10, "bold")).pack(anchor="w", padx=16, pady=(14, 6))
        txt = tk.Text(win, height=5, font=(MONO, 9), wrap="char", bg=CARD, fg=TEXT,
                      relief="flat", highlightthickness=1, highlightbackground=BORDER,
                      highlightcolor=ACCENT, padx=8, pady=8)
        txt.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        txt.focus_set()

        def ok():
            raw = txt.get("1.0", "end").strip()
            if not raw:
                return
            try:
                ob = vpntool.parse_vless_link(raw)
            except Exception as exc:
                messagebox.showerror("Ссылка vless://", str(exc), parent=win)
                return
            win.destroy()
            self._load_new_outbound(ob, "ссылка vless://")

        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=16, pady=(0, 12))
        make_button(bar, "Разобрать", ok, kind="primary").pack(side="right")
        make_button(bar, "Отмена", win.destroy).pack(side="right", padx=(0, 8))
        txt.bind("<Control-Return>", lambda _e: ok())
        win.bind("<Escape>", lambda _e: win.destroy())

    def open_json_editor(self):
        if self.outbound is None:
            messagebox.showinfo("JSON-редактор",
                                "Сначала подключитесь и загрузите ключ с роутера.",
                                parent=self.root)
            return
        win = tk.Toplevel(self.root)
        win.title("Редактор outbound.json")
        win.geometry("800x640")
        win.configure(bg=BG)
        win.transient(self.root)
        hint = ("Полный outbound.json — для нестандартных протоколов и ручной правки"
                + ("  ⚠ здесь сырые данные ключа без цензуры" if self.censor else ""))
        tk.Label(win, text=hint, bg=BG, fg=AMBER if self.censor else MUTED,
                 font=(FONT, 9)).pack(anchor="w", padx=14, pady=(12, 6))
        bar = tk.Frame(win, bg=BG)
        bar.pack(side="bottom", fill="x", padx=14, pady=12)
        box = tk.Frame(win, bg=BG)
        box.pack(fill="both", expand=True, padx=14)
        text = tk.Text(box, font=(MONO, 9), wrap="none", undo=True, bg=CONSOLE_BG,
                       fg=CONSOLE_FG, insertbackground=CONSOLE_FG, relief="flat",
                       padx=10, pady=8)
        sb = ttk.Scrollbar(box, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=sb.set)
        text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        text.insert("1.0", json.dumps(self.outbound, indent=2, ensure_ascii=False))

        def fmt():
            try:
                obj = json.loads(text.get("1.0", "end"))
            except json.JSONDecodeError as exc:
                messagebox.showerror("JSON", f"Некорректный JSON: {exc}", parent=win)
                return
            text.delete("1.0", "end")
            text.insert("1.0", json.dumps(obj, indent=2, ensure_ascii=False))

        def apply_json():
            try:
                raw = json.loads(text.get("1.0", "end"))
            except json.JSONDecodeError as exc:
                messagebox.showerror("JSON", f"Некорректный JSON: {exc}", parent=win)
                return
            try:
                if isinstance(raw, dict) and "outbounds" in raw and "protocol" not in raw:
                    ob = vpntool.extract_outbound(raw)
                else:
                    if not isinstance(raw, dict):
                        raise vpntool.ToolError("нужен JSON-объект outbound")
                    ob = copy.deepcopy(raw)
                    ob["tag"] = "proxy"
                    vpntool.validate_outbound(ob)
            except Exception as exc:
                messagebox.showerror("Ошибка outbound", str(exc), parent=win)
                return
            if self.busy:
                messagebox.showinfo("Подождите", "Дождитесь завершения текущей операции.",
                                    parent=win)
                return
            try:
                r = self.make_router()
            except Exception as exc:
                messagebox.showerror("Ошибка", str(exc), parent=win)
                return
            payload = json.dumps(ob, indent=2, ensure_ascii=False) + "\n"

            def work():
                out = r.push_and_apply("outbound", payload.encode("utf-8"))
                vpntool.save_local("outbound.json", payload)
                return out

            def on_ok(out: str):
                self._applied_outbound = copy.deepcopy(ob)
                self.fill_form(ob)
                self._reset_egress()
                self.log("JSON применён на роутере", "ok")
                win.destroy()
                self.connect(skip_dirty_check=True)

            self.run_async("Применение JSON на роутер", work, on_ok)

        make_button(bar, "Форматировать", fmt).pack(side="left")
        make_button(bar, "Применить на роутер", apply_json, kind="primary").pack(side="right")
        make_button(bar, "Закрыть", win.destroy).pack(side="right", padx=(0, 8))
        win.bind("<Escape>", lambda _e: win.destroy())

    # ------------------------------------------------------------- параметры SSH
    def open_settings(self):
        win = tk.Toplevel(self.root)
        win.title("Параметры SSH")
        win.geometry("620x300")
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()

        card_outer, card = make_card(
            win, "Подключение к роутеру",
            "Обычно менять ничего не нужно. Пароль root вводится на вкладке «Обзор» "
            "и на диск не сохраняется.")
        card_outer.pack(fill="both", expand=True, padx=14, pady=14)
        card.columnconfigure(1, weight=1)

        def row(r, text):
            tk.Label(card, text=text, bg=CARD, fg=MUTED, font=(FONT, 9)).grid(
                row=r, column=0, sticky="w", pady=6, padx=(0, 10))

        row(0, "Пользователь SSH")
        user_var = tk.StringVar(value=self.settings.get("user", vpntool.DEFAULT_USER))
        make_entry(card, user_var).grid(row=0, column=1, sticky="ew", pady=6)

        row(1, "Host key (SHA256)")
        hk_var = tk.StringVar(value=self.settings.get("hostkey", vpntool.DEFAULT_HOSTKEY))
        make_entry(card, hk_var).grid(row=1, column=1, sticky="ew", pady=6)

        row(2, "Путь к plink.exe")
        plink_var = tk.StringVar(value=self.settings.get("plink", ""))
        pf = tk.Frame(card, bg=CARD)
        pf.grid(row=2, column=1, sticky="ew", pady=6)
        make_entry(pf, plink_var).pack(side="left", fill="x", expand=True)
        make_button(pf, "…", lambda: self._pick_plink(plink_var, win),
                    small=True).pack(side="left", padx=(6, 0))

        tk.Label(card, text="Пусто — искать в PATH или D:\\PuTTY\\plink.exe.",
                 bg=CARD, fg=FAINT, font=(FONT, 8)).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(0, 8))

        def ok():
            self.settings["user"] = user_var.get().strip() or vpntool.DEFAULT_USER
            self.settings["hostkey"] = hk_var.get().strip() or vpntool.DEFAULT_HOSTKEY
            self.settings["plink"] = plink_var.get().strip()
            try:
                self.save_settings()
            except Exception as exc:
                messagebox.showerror("Сохранение настроек", str(exc), parent=win)
                return
            self.log(f"Параметры SSH сохранены в {SETTINGS_FILE}")
            win.destroy()

        def sync_from_modal():
            win.grab_release()
            win.destroy()
            self.sync_local()

        bf = tk.Frame(card, bg=CARD)
        bf.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        make_button(bf, "Синхронизировать локально (router/)", sync_from_modal,
                    kind="ghost", small=True).pack(side="left")
        make_button(bf, "Сохранить", ok, kind="primary", small=True).pack(side="right")
        make_button(bf, "Отмена", win.destroy, small=True).pack(side="right", padx=(0, 8))
        win.bind("<Escape>", lambda _e: win.destroy())

    def _pick_plink(self, var, parent):
        p = filedialog.askopenfilename(
            parent=parent, title="plink.exe",
            filetypes=[("plink.exe", "plink.exe"), ("EXE", "*.exe"), ("Все файлы", "*.*")])
        if p:
            var.set(p)

    # ------------------------------------------------------------- домены
    def render_domains(self):
        entries = vpntool.active_domains(self.domains_text)
        q = self.search_var.get().strip().lower() if hasattr(self, "search_var") else ""
        shown = [e for e in entries if q in e.lower()] if q else entries
        self.domains_list.delete(0, "end")
        for e in shown:
            self.domains_list.insert("end", e)
        if q:
            self.domains_count.configure(text=f"{len(shown)} из {len(entries)}")
        else:
            self.domains_count.configure(text=f"{len(entries)}")

    def refresh_domains(self):
        if self.busy:
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Обновление списка", str(exc), parent=self.root)
            return

        def work():
            return vpntool.fetch_domains(r)

        def on_ok(text: str):
            self.domains_text = text
            self.render_domains()
            n = len(vpntool.active_domains(text))
            self.ov_domains.configure(text=str(n))
            self.log(f"Список сайтов обновлён: {n} доменов")

        self.run_async("Обновление списка сайтов", work, on_ok)

    def _apply_new_domains(self, r, new_text: str) -> str:
        out = r.push_and_apply("domains", new_text.encode("utf-8"))
        vpntool.save_local("domains.txt", new_text)
        return out

    def add_domains(self):
        if self.busy:
            return
        raw = self.domain_var.get()
        if not raw.strip():
            messagebox.showinfo("Добавление сайта", "Введите домен, например grok.com.",
                                parent=self.root)
            return
        parts = raw.split()
        try:
            normalized = [vpntool.normalize_domain(p) for p in parts]
        except vpntool.ToolError as exc:
            messagebox.showerror("Добавление сайта", str(exc), parent=self.root)
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Добавление сайта", str(exc), parent=self.root)
            return

        def work():
            text = vpntool.fetch_domains(r)
            entries = vpntool.active_domains(text)
            keys = {vpntool.entry_key(e) for e in entries}
            added, existing = [], []
            for d in normalized:
                if not d:
                    continue
                k = vpntool.entry_key(d)
                if k in keys:
                    existing.append(d)
                    continue
                keys.add(k)
                added.append(d)
            if not added:
                return {"text": text, "added": [], "existing": existing, "out": ""}
            if not text.endswith("\n"):
                text += "\n"
            text += "\n".join(added) + "\n"
            out = self._apply_new_domains(r, text)
            return {"text": text, "added": added, "existing": existing, "out": out}

        def on_ok(res: dict):
            self.domains_text = res["text"]
            self.render_domains()
            self.domain_var.set("")
            for d in res["existing"]:
                self.log(f"уже в списке: {self.mask_site(d)}")
            for d in res["added"]:
                self.log(f"добавлен сайт: {self.mask_site(d)}", "ok")
            if res["out"]:
                self.log(res["out"])
                n = len(vpntool.active_domains(res["text"]))
                self.ov_domains.configure(text=str(n))
                self.set_status("Добавлено в VPN: " + ", ".join(
                    self.mask_site(d) for d in res["added"]))
            else:
                self.log("изменений нет")

        self.run_async("Добавление сайта в VPN", work, on_ok)

    def del_domains(self):
        if self.busy:
            return
        sel = [self.domains_list.get(i) for i in self.domains_list.curselection()]
        if not sel:
            messagebox.showinfo("Удаление сайтов",
                                "Выберите домены в списке (Ctrl/Shift для нескольких).",
                                parent=self.root)
            return
        preview = "\n".join(sel[:15])
        if len(sel) > 15:
            preview += f"\n…и ещё {len(sel) - 15}"
        if not messagebox.askyesno(
                "Удалить из VPN",
                "Убрать из VPN следующие сайты?\n\n" + preview,
                parent=self.root):
            return
        keys = {vpntool.entry_key(s) for s in sel}
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Удаление сайтов", str(exc), parent=self.root)
            return

        def work():
            text = vpntool.fetch_domains(r)
            kept, removed = [], []
            for line in text.splitlines():
                s = line.strip()
                if s and not s.startswith("#") and vpntool.entry_key(s) in keys:
                    removed.append(s)
                    continue
                kept.append(line)
            if not removed:
                return {"text": text, "removed": [], "out": ""}
            new_text = "\n".join(kept) + "\n"
            out = self._apply_new_domains(r, new_text)
            return {"text": new_text, "removed": removed, "out": out}

        def on_ok(res: dict):
            self.domains_text = res["text"]
            self.render_domains()
            for d in res["removed"]:
                self.log(f"удалён сайт: {self.mask_site(d)}", "ok")
            if res["out"]:
                self.log(res["out"])
                n = len(vpntool.active_domains(res["text"]))
                self.ov_domains.configure(text=str(n))
                self.set_status(f"Удалено из VPN: {len(res['removed'])}")
            else:
                self.log("изменений нет")

        self.run_async("Удаление сайтов из VPN", work, on_ok)

    def import_domains(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(
            parent=self.root, title="Файл со списком доменов",
            initialdir=self.settings.get("last_dir") or None,
            filetypes=[("Текст", "*.txt"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            raw = pathlib.Path(path).read_text(encoding="utf-8-sig")
            normalized = []
            for lineno, line in enumerate(raw.splitlines(), 1):
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                try:
                    normalized.append(vpntool.normalize_domain(s))
                except vpntool.ToolError as exc:
                    raise vpntool.ToolError(f"строка {lineno}: {exc}") from exc
        except Exception as exc:
            messagebox.showerror("Импорт сайтов", str(exc), parent=self.root)
            return
        self.settings["last_dir"] = str(pathlib.Path(path).parent)
        if not normalized:
            messagebox.showinfo("Импорт сайтов", "В файле нет доменов.", parent=self.root)
            return
        try:
            r = self.make_router()
        except Exception as exc:
            messagebox.showerror("Импорт сайтов", str(exc), parent=self.root)
            return

        def work():
            text = vpntool.fetch_domains(r)
            keys = {vpntool.entry_key(e) for e in vpntool.active_domains(text)}
            added, existing = [], []
            for d in normalized:
                k = vpntool.entry_key(d)
                if k in keys:
                    existing.append(d)
                    continue
                keys.add(k)
                added.append(d)
            if not added:
                return {"text": text, "added": [], "existing": existing, "out": ""}
            if not text.endswith("\n"):
                text += "\n"
            text += "\n".join(added) + "\n"
            out = self._apply_new_domains(r, text)
            return {"text": text, "added": added, "existing": existing, "out": out}

        def on_ok(res: dict):
            self.domains_text = res["text"]
            self.render_domains()
            self.log(f"Импорт из {path}: добавлено {len(res['added'])}, уже было {len(res['existing'])}", "ok")
            if res["out"]:
                self.log(res["out"])
                n = len(vpntool.active_domains(res["text"]))
                self.ov_domains.configure(text=str(n))
            messagebox.showinfo("Импорт сайтов",
                                f"Добавлено: {len(res['added'])}\nУже было: {len(res['existing'])}",
                                parent=self.root)

        self.run_async("Импорт списка сайтов", work, on_ok)

    def export_domains(self):
        entries = vpntool.active_domains(self.domains_text)
        if not entries:
            messagebox.showinfo("Экспорт сайтов",
                                "Список пуст. Сначала подключитесь к роутеру.",
                                parent=self.root)
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Сохранить список доменов", defaultextension=".txt",
            initialfile="domains.txt", filetypes=[("Текст", "*.txt"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            pathlib.Path(path).write_text("\n".join(entries) + "\n", encoding="utf-8", newline="\n")
        except Exception as exc:
            messagebox.showerror("Экспорт сайтов", str(exc), parent=self.root)
            return
        self.log(f"Экспортировано {len(entries)} доменов в {path}", "ok")
        self.set_status(f"Сохранено: {path}")


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()





