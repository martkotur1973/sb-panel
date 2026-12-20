#!/usr/bin/env python3
"""
sb-panel — панель мониторинга и управления VPN-сервером (sing-box + nginx).

Универсальная установка на любой сервер с sing-box:
  • система: место на диске, ОС, аптайм, RAM, критичные обновления Linux, новая стабильная версия sing-box;
  • кнопки: перезапуск sing-box, обновление sing-box, обновление Linux, обновление информации;
  • конфиг sing-box: загрузка (прежний — в папку копий), восстановление предыдущего; перед каждым действием — sing-box check;
  • пользователи VPN: создание и удаление в выбранных inbound'ах, ссылки для клиентов;
    перед каждым изменением — копия конфига; комментарии и разметка конфига сохраняются;
  • домен панели: путь в nginx (location в блоке домена или свой server), сертификат через certbot;
  • уведомления в Telegram: проблемы, восстановление, обновления, действия, вход.

Роли: пользователь — просмотр; администратор — всё остальное. Только stdlib Python 3.8+.
Слушает 127.0.0.1, снаружи — nginx по HTTPS.

Команды:
  sb_panel.py serve                  — запуск (по умолчанию)
  sb_panel.py --check | --version
  sb_panel.py init                   — создать конфиг (параметры из SBM_*)
  sb_panel.py passwd user|admin      — задать логин/пароль из консоли
  sb_panel.py set-domain ДОМЕН       — настроить nginx для https://ДОМЕН{base_path}/
  sb_panel.py users                  — перечитать пользователей из конфига sing-box
"""
from __future__ import annotations

import base64
import concurrent.futures as cf
import copy
import datetime as dt
import getpass
import glob
import hashlib
import hmac
import html
import json
import logging
import os
import platform
import queue
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional, Tuple

VERSION = "1.0.7"
# Универсальная панель для любого сервера с sing-box.
# Имя продукта — по файлу или SBM_PRODUCT (совместимость со старыми путями sb-monitor сохранена).
PRODUCT = os.environ.get("SBM_PRODUCT") or ("sb-panel" if os.path.basename(__file__) == "sb_panel.py" else "sb-monitor")
PANEL = PRODUCT == "sb-panel"
PANEL_VERSION = VERSION
CONF_PATH = os.environ.get("SBM_CONFIG") or os.environ.get("SBP_CONFIG") or f"/etc/{PRODUCT}/config.json"
STATE_DIR = os.environ.get("SBM_STATE", f"/var/lib/{PRODUCT}")
log = logging.getLogger(PRODUCT)

DEFAULTS = {
    "listen": "127.0.0.1:8888",
    "base_path": "",
    "domain": "",
    "nginx_managed": True,   # установка сама настраивает домен через nginx; false — только include для загрузки конфига
    "title": "sing-box",
    "start_password": "",    # стартовый пароль учёток пользователей; задаётся при установке (SBM_START_PASSWORD)
    "services": ["nginx", "sing-box"],
    "intervals": {"services": 60, "clash": 180, "info": 600, "apt_hours": 6, "latest_hours": 6},
    "singbox_config": "/etc/sing-box/config.json",
    "singbox_service": "sing-box",
    "precheck_cmd": "sing-box check -c {config}",
    "disk_limit": 90,
    "clash": {"url": "", "secret": "", "test_url": "https://www.gstatic.com/generate_204", "timeout_ms": 5000,
              "fail_threshold": 2, "monitor": None},
    "traffic": {"url": "http://127.0.0.1:9550/api/users", "token": "", "direction": "up", "cache_sec": 30},
    "users": [],
    "users_updated": 0,
    "managed_inbounds": [],
    "links": {"host": "", "port": 443},
    "backup": {"dir": "", "keep": 30},
    "telegram": {"enabled": False, "token": "", "chat_id": "", "thread_id": "", "api": "https://api.telegram.org",
                 "events": {"problems": True, "recovery": True, "updates": True, "actions": True, "logins": True}},
    "session_hours": 12,
    "auth": {},           # только администратор: постоянная запись, настраивается отдельно
    "accounts": {},       # учётные записи пользователей панели = пользователи sing-box: {имя: {hash, default, created}}
}

def get_start_pw(c=None):
    """Стартовый пароль пользователей панели (из config.start_password; задаётся установщиком)."""
    if isinstance(c, dict):
        v = (c.get("start_password") or "").strip()
        if v:
            return v
    return (DEFAULTS.get("start_password") or "").strip()


ROLE_RU = {"user": "Пользователь", "admin": "Администратор"}
ACC_RE = re.compile(r"^[A-Za-z0-9._@-]{1,40}$")
DIR_RU = {"up": "↑ исходящий (от пользователя)", "down": "↓ входящий (к пользователю)", "sum": "↑+↓ сумма"}
EVENTS_RU = {"problems": "проблемы (служба, outbound, clash_api, диск, sb-traffic)", "recovery": "восстановление",
             "updates": "вышли обновления (Linux безопасности, sing-box)", "actions": "действия в панели и их итог",
             "logins": "входы администратора и блокировки подбора пароля"}
LOGIN_RE = re.compile(r"^[A-Za-z0-9._@-]{1,32}$")
VPN_NAME_RE = re.compile(r"^[A-Za-z0-9._@-]{1,40}$")
# проверка конфига — только sing-box check с ключами -c/-C/-D (раньше — любая команда от root, аудит А-1)
PRECHECK_RE = re.compile(r"^sing-box\s+check(\s+(-c\s+(\{config\}|/[A-Za-z0-9._/-]+\.json)|-C\s+/[A-Za-z0-9._/-]+|-D\s+/[A-Za-z0-9._/-]+|--disable-color))+$")
SBCONF_RE = re.compile(r"^/[A-Za-z0-9._/-]+\.json$")
BACKUP_PREFIXES = ("/root/", "/home/", "/var/backups/", "/var/lib/sb-monitor/", "/var/lib/sb-panel/", "/srv/", "/opt/", "/mnt/", "/media/")
MIN_PW = {"user": 6, "admin": 8}
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
SKIP_TYPES = {"Block", "Reject", "RejectDrop", "DNS", "Pass", "Compatible"}
UPLOAD_MAX = 2 << 20
SB_ARCH = {"armhf": "armv7", "armv7l": "armv7", "i386": "386", "x86_64": "amd64", "aarch64": "arm64"}
UPG_UNIT, UPG_LOG = f"{PRODUCT}-upgrade", f"/var/log/{PRODUCT}-upgrade.log"
NGX_SNIPPET = f"/etc/nginx/snippets/{PRODUCT}.conf"
NGX_ZONE = f"/etc/nginx/conf.d/{PRODUCT}-zone.conf"
NGX_SITE = f"/etc/nginx/conf.d/{PRODUCT}-site.conf"
NGX_MARK = f"# {PRODUCT}"
ZONE_NAME = PRODUCT.replace("-", "") + "_login"

# --------------------------------------------------------------------------
# Пароли и конфиг панели
# --------------------------------------------------------------------------

PBKDF2_ITER = 200_000


def hash_pw(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, PBKDF2_ITER)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ITER, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def check_pw(pw, stored):
    try:
        algo, it, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt), int(it))
        return hmac.compare_digest(calc, base64.b64decode(dk))
    except Exception:
        return False


def deep_merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def validate_conf(c):
    errs = []
    host, _, port = c["listen"].rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        errs.append("listen: адрес:порт, например 127.0.0.1:8890")
    if not re.match(r"^(/[A-Za-z0-9._-]+)*$", c["base_path"]):
        errs.append("base_path: путь вида /monitor или пусто")
    if c["domain"] and not DOMAIN_RE.match(c["domain"]):
        errs.append("domain: неверное имя")
    sp = (c.get("start_password") or "").strip()
    if not sp or len(sp) < MIN_PW["user"]:
        errs.append(f"start_password: не короче {MIN_PW['user']} символов (задайте при установке)")
    iv = c["intervals"]
    for k, lo, hi in (("services", 10, 86400), ("clash", 10, 86400), ("info", 60, 86400), ("apt_hours", 1, 168),
                      ("latest_hours", 1, 168)):
        if not isinstance(iv.get(k), int) or not lo <= iv[k] <= hi:
            errs.append(f"intervals.{k}: целое число {lo}–{hi}")
    if not isinstance(c["services"], list) or not all(isinstance(s, str) and re.match(r"^[\w@.:-]+$", s) for s in c["services"]):
        errs.append("services: список имён служб systemd")
    v = c["traffic"].get("cache_sec")
    if not isinstance(v, int) or not 5 <= v <= 3600:
        errs.append("traffic.cache_sec: 5–3600")
    if c["traffic"].get("direction") not in DIR_RU:
        errs.append("traffic.direction: up, down или sum")
    if not isinstance(c["managed_inbounds"], list):
        errs.append("managed_inbounds: список тегов")
    if not PRECHECK_RE.match(c.get("precheck_cmd") or ""):
        errs.append("precheck_cmd: только «sing-box check -c {config}» (или -C/-D каталог)")
    if not SBCONF_RE.match(c.get("singbox_config") or "") or "/../" in c["singbox_config"]:
        errs.append("singbox_config: абсолютный путь к .json")
    if not backup_dir_ok(c["backup"].get("dir") or ""):
        errs.append("backup.dir: пусто или каталог в " + ", ".join(BACKUP_PREFIXES))
    a = c["auth"].get("admin") or {}
    if not LOGIN_RE.match(a.get("login") or "") or not a.get("hash"):
        errs.append(f"auth.admin: нет логина или пароля ({os.path.basename(__file__)} passwd admin)")
    if not isinstance(c.get("accounts"), dict):
        errs.append("accounts: объект {имя: {...}}")
    return errs


def backup_dir_ok(d):
    d = (d or "").strip()
    return not d or (d.startswith(BACKUP_PREFIXES) and "/.." not in d and re.match(r"^/[A-Za-z0-9._/-]+$", d) is not None)


def write_atomic(path, data, mode=0o600):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    os.chmod(path, mode)


def write_json_atomic(path, data):
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


class Conf:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.data = None

    def load(self):
        with open(self.path, encoding="utf-8") as f:
            c = deep_merge(DEFAULTS, json.load(f))
        # значения, запрещённые с 1.0.1 (аудит А-1, А-2), не роняют службу — сбрасываются к безопасным
        if not PRECHECK_RE.match(c.get("precheck_cmd") or ""):
            log.warning("precheck_cmd %r не разрешён — используется %r", c.get("precheck_cmd"), DEFAULTS["precheck_cmd"])
            c["precheck_cmd"] = DEFAULTS["precheck_cmd"]
        if not backup_dir_ok(c["backup"].get("dir") or ""):
            log.warning("backup.dir %r не разрешён — используется /root/sing-box-backup", c["backup"].get("dir"))
            c["backup"]["dir"] = ""
        if c["auth"].pop("user", None):
            log.info("общая учётная запись «Пользователь» убрана: у каждого пользователя sing-box теперь своя (1.2.0)")
        errs = validate_conf(c)
        if errs:
            raise ValueError("; ".join(errs))
        with self.lock:
            self.data = c
        return c

    def get(self):
        with self.lock:
            data = self.data
            if data is None:
                raise RuntimeError("конфиг панели не загружен")
            return copy.deepcopy(data)

    def save(self, c):
        errs = validate_conf(c)
        if errs:
            raise ValueError("; ".join(errs))
        with self.lock:
            write_json_atomic(self.path, c)
            self.data = copy.deepcopy(c)

    def update(self, fn):
        with self.lock:
            c = self.get()
            fn(c)
            self.save(c)


def new_conf(admin_login, admin_pw):
    c = copy.deepcopy(DEFAULTS)
    c["auth"] = {"admin": {"login": admin_login, "hash": hash_pw(admin_pw), "default": False}}
    return c


# --------------------------------------------------------------------------
# Конфиг sing-box: JSON с комментариями # // /* */ и висячими запятыми
# --------------------------------------------------------------------------

def mask_jsonc(text):
    """Комментарии → пробелы (переводы строк сохраняются): позиции символов совпадают с исходным текстом."""
    out, i, n, in_str = list(text), 0, len(text), False
    while i < n:
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            i += 1
        elif ch == "#" or text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        else:
            i += 1
    return "".join(out)


def strip_trailing_commas(s):
    res, i, n, in_str = [], 0, len(s), False
    while i < n:
        ch = s[i]
        if in_str:
            res.append(ch)
            if ch == "\\" and i + 1 < n:
                res.append(s[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == ",":
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in "}]":
                i += 1
                continue
        res.append(ch)
        i += 1
    return "".join(res)


def parse_jsonc(text):
    return json.loads(strip_trailing_commas(mask_jsonc(text)))


def read_singbox(path):
    with open(path, encoding="utf-8") as f:
        return parse_jsonc(f.read())


class JSpan:
    """Разбор JSON (комментарии уже замаскированы) с позициями: узлы {t, s, e, items}."""

    def __init__(self, text):
        self.t, self.i = text, 0

    def ws(self):
        while self.i < len(self.t) and self.t[self.i] in " \t\r\n":
            self.i += 1

    def value(self):
        self.ws()
        ch = self.t[self.i]
        s = self.i
        if ch == "{":
            self.i += 1
            items = []
            while True:
                self.ws()
                if self.t[self.i] == "}":
                    self.i += 1
                    return {"t": "obj", "s": s, "e": self.i, "items": items}
                key = self.string()
                self.ws()
                if self.t[self.i] != ":":
                    raise ValueError(f"ожидалось ':' в позиции {self.i}")
                self.i += 1
                items.append((key, self.value()))
                self.ws()
                if self.t[self.i] == ",":
                    self.i += 1
        if ch == "[":
            self.i += 1
            items = []
            while True:
                self.ws()
                if self.t[self.i] == "]":
                    self.i += 1
                    return {"t": "arr", "s": s, "e": self.i, "items": items}
                items.append(self.value())
                self.ws()
                if self.t[self.i] == ",":
                    self.i += 1
        if ch == '"':
            v = self.string()
            return {"t": "str", "s": s, "e": self.i, "v": v}
        m = re.compile(r"-?\d+(\.\d+)?([eE][+-]?\d+)?|true|false|null").match(self.t, self.i)
        if not m:
            raise ValueError(f"неожиданный символ в позиции {self.i}")
        self.i = m.end()
        return {"t": "lit", "s": s, "e": self.i}

    def string(self):
        if self.t[self.i] != '"':
            raise ValueError(f"ожидалась строка в позиции {self.i}")
        j = self.i + 1
        while self.t[j] != '"':
            j += 2 if self.t[j] == "\\" else 1
        v = json.loads(self.t[self.i:j + 1])
        self.i = j + 1
        return v


def jget(node, key):
    for k, v in node.get("items") or []:
        if k == key:
            return v
    return None


BLOCK_MARK = "#sbm-blocked#"
BLOCK_RE = re.compile(r"^([ \t]*)" + re.escape(BLOCK_MARK) + r" ?(.*)$")


def _line_start(t, p):
    return t.rfind("\n", 0, p) + 1


def _whole_lines(text, masked, s, e):
    """Расширить [s, e) до целых строк, если до s и после e на строках только пробелы (вместе с переводом строки)."""
    ls = _line_start(masked, s)
    if masked[ls:s].strip() == "":
        s = ls
    le = masked.find("\n", e)
    le = len(masked) if le < 0 else le
    if masked[e:le].strip() == "":
        e = min(len(masked), le + 1)
    return s, e


def blocked_blocks(text, us):
    """Заблокированные пользователи внутри массива users (строки с меткой #sbm-blocked#):
    [{s, e, ind, raw, name, obj}] — s..e целые строки блока, raw — исходный текст объекта пользователя."""
    out, cur = [], None
    pos = _line_start(text, us["s"])
    for line in text[pos:us["e"]].split("\n"):
        ls, le = pos, pos + len(line) + 1
        pos = le
        m = BLOCK_RE.match(line)
        if m and ls >= us["s"]:
            if cur is not None and m.group(2).startswith("{"):   # первая строка следующей записи
                out.append(cur)
                cur = None
            if cur is None:
                cur = {"s": ls, "e": le, "ind": m.group(1), "lines": [m.group(2)]}
            else:
                cur["e"] = le
                cur["lines"].append(m.group(2))
            continue
        if cur:
            out.append(cur)
            cur = None
    if cur:
        out.append(cur)
    res = []
    for b in out:
        b["raw"] = "\n".join(b.pop("lines"))
        try:
            b["obj"] = parse_jsonc(b["raw"])
            b["name"] = (b["obj"].get("name") or b["obj"].get("username") or "") if isinstance(b["obj"], dict) else ""
        except Exception:
            b["obj"], b["name"] = None, ""
        res.append(b)
    return res


def _inbounds_map(text):
    masked = mask_jsonc(text)
    root = JSpan(masked).value()
    inbs = jget(root, "inbounds")
    if not inbs or inbs["t"] != "arr":
        raise ValueError("в конфиге нет inbounds")
    by_tag = {}
    for ib in inbs["items"]:
        tg = jget(ib, "tag")
        if tg and tg["t"] == "str":
            by_tag[tg["v"]] = ib
    return masked, by_tag


def blocked_users(text):
    """{имя: [теги inbound'ов, где пользователь заблокирован]}"""
    _, by_tag = _inbounds_map(text)
    res = {}
    for tag, ib in by_tag.items():
        us = jget(ib, "users")
        if us is None:
            continue
        for b in blocked_blocks(text, us):
            if b["name"]:
                res.setdefault(b["name"], []).append(tag)
    return res


def users_edit_text(text, edits):
    """edits: [(тег, 'add', объект) | (тег, 'del', имя) | (тег, 'block', имя) | (тег, 'unblock', имя)] → новый текст.
    Правка на месте: комментарии и разметка остального конфига сохраняются.
    block — объект пользователя закомментирован строками «#sbm-blocked# …» в конце массива users (sing-box его не видит);
    unblock — те же строки раскомментированы, объект возвращается как был; del удаляет и активного, и заблокированного."""
    for tag, op, arg in edits:                     # по одной правке: позиции считаются заново по новому тексту
        text = _edit_one(text, tag, op, arg)
    return text


def _edit_one(text, tag, op, arg):
    masked, by_tag = _inbounds_map(text)
    ops = []                                       # (позиция начала, позиция конца, вставка)
    if True:
        ib = by_tag.get(tag)
        if not ib:
            raise ValueError(f"inbound «{tag}» не найден")
        us = jget(ib, "users")
        if us is None:
            raise ValueError(f"у inbound «{tag}» нет списка users")
        m_ind = re.match(r"[ \t]*", text[_line_start(masked, us["s"]):])
        base_ind = m_ind.group(0) if m_ind is not None else ""
        items = us["items"]
        ind = base_ind + "  "
        if items:
            ls = _line_start(masked, items[0]["s"])
            if masked[ls:items[0]["s"]].strip() == "":
                ind = text[ls:items[0]["s"]]
        blocks = blocked_blocks(text, us)
        idx = None
        for k, u in enumerate(items):
            nm = jget(u, "name") or jget(u, "username")
            if nm and nm["t"] == "str" and nm["v"] == arg:
                idx = k

        def del_op(idx):
            """Удалить объект idx: его строки и одну соседнюю запятую; комментарии между записями не трогаются."""
            u = items[idx]
            if idx < len(items) - 1:                 # запятая после объекта
                c = masked.find(",", u["e"], items[idx + 1]["s"])
                return [_whole_lines(text, masked, u["s"], c + 1 if c >= 0 else u["e"]) + ("",)]
            res = [_whole_lines(text, masked, u["s"], u["e"]) + ("",)]
            if idx > 0:                              # последний: запятая перед ним
                c = masked.rfind(",", items[idx - 1]["e"], u["s"])
                if c >= 0:
                    res.append((c, c + 1, ""))
            return res

        if op == "add":
            body = json.dumps(arg, ensure_ascii=False, indent=2).replace("\n", "\n" + ind)
            if items:
                ops.append((items[-1]["e"], items[-1]["e"], ",\n" + ind + body))
            elif masked[us["s"] + 1:us["e"] - 1].strip() == "" and not blocks:
                ops.append((us["s"] + 1, us["e"] - 1, "\n" + ind + body + "\n" + base_ind))
            else:
                ops.append((us["s"] + 1, us["s"] + 1, "\n" + ind + body))
        elif op == "del":
            if idx is not None:
                ops += del_op(idx)
            for b in blocks:
                if b["name"] == arg:
                    ops.append((b["s"], b["e"], ""))
        elif op == "block":
            if idx is None:
                return text
            u = items[idx]
            uind = text[_line_start(masked, u["s"]):u["s"]]
            uind = uind if uind.strip() == "" else ind
            lines = text[u["s"]:u["e"]].split("\n")
            commented = "\n".join(uind + BLOCK_MARK + " " + l for l in lines)
            ops += del_op(idx)
            close = us["e"] - 1
            lc = _line_start(masked, close)
            if lc > u["e"] and masked[lc:close].strip() == "":
                ops.append((lc, lc, commented + "\n"))
            else:
                ops.append((close, close, "\n" + commented + "\n" + base_ind))
        elif op == "unblock":
            b = next((b for b in blocks if b["name"] == arg), None)
            if not b or idx is not None:
                return text
            raw_lines = b["raw"].split("\n")
            restored = b["ind"] + raw_lines[0] + ("\n" + "\n".join(raw_lines[1:]) if len(raw_lines) > 1 else "")
            if items and items[-1]["s"] > b["s"]:      # блок не в конце массива — вставить после последнего активного
                ops.append((b["s"], b["e"], ""))
                ops.append((items[-1]["e"], items[-1]["e"], ",\n" + restored))
            else:
                if items:
                    ops.append((items[-1]["e"], items[-1]["e"], ","))
                ops.append((b["s"], b["e"], restored + "\n"))
        else:
            raise ValueError(f"неизвестная операция {op}")
    for s, e, ins in sorted(ops, key=lambda o: (o[0], o[1]), reverse=True):
        text = text[:s] + ins + text[e:]
    return text


def singbox_users(sb):
    order, idx = [], {}
    for ib in sb.get("inbounds") or []:
        tag = ib.get("tag") or ib.get("type") or "?"
        for u in ib.get("users") or []:
            name = (u.get("name") or u.get("username") or "").strip() if isinstance(u, dict) else ""
            if not name:
                continue
            if name not in idx:
                idx[name] = {"name": name, "inbounds": []}
                order.append(idx[name])
            if tag not in idx[name]["inbounds"]:
                idx[name]["inbounds"].append(tag)
    return order


def singbox_clash(sb):
    ca = ((sb.get("experimental") or {}).get("clash_api")) or {}
    ec = ca.get("external_controller") or ""
    if not ec:
        return "", ""
    host, _, port = ec.rpartition(":")
    host = host.strip("[]")
    if host in ("", "0.0.0.0", "::"):  # noqa: S104 — проверка listen, не bind
        host = "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{port}", ca.get("secret") or ""


# --------------------------------------------------------------------------
# Команды, HTTP-клиент
# --------------------------------------------------------------------------

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _require_http_url(url):
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"URL: только http(s), получено {scheme!r}")
    return url


def http_json(url, token="", timeout=10, body=None):
    _require_http_url(url)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Accept": "application/json"})  # noqa: S310 — схема проверена
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with _OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "null")


def http_err(e):
    if isinstance(e, urllib.error.HTTPError):
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
            msg = body.get("message") or body.get("description") if isinstance(body, dict) else None
        except Exception:
            msg = None
        return f"HTTP {e.code}" + (f": {msg}" if msg else "")
    if isinstance(e, urllib.error.URLError):
        r = e.reason
        if isinstance(r, ConnectionRefusedError):
            return "порт не слушает (connection refused)"
        return str(r)
    if isinstance(e, TimeoutError):
        return "таймаут"
    return str(e) or e.__class__.__name__


def run(cmd, timeout=60, shell=False, env=None):
    try:
        r = subprocess.run(cmd, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,  # noqa: S603 — команды панели/установщика
                           env=dict(os.environ, LC_ALL="C", **(env or {})))
        return r.returncode, r.stdout.decode(errors="replace").strip()
    except subprocess.TimeoutExpired:
        return 124, f"превышено время ({timeout} с)"
    except Exception as e:
        return 127, str(e)


def sb_bin():
    return shutil.which("sing-box") or next((p for p in ("/usr/bin/sing-box", "/usr/local/bin/sing-box") if os.path.exists(p)), "")


def sb_version(binary=None):
    b = binary or sb_bin()
    if not b:
        return ""
    rc, out = run([b, "version"], 15)
    m = re.search(r"version\s+(\S+)", out) if rc == 0 else None
    return m.group(1) if m else ""


def ver_key(v):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)(\S*)", str(v or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if m.group(4) else 1) if m else None


def ver_sort_key(v):
    """Ключ для max(): неразобранная версия считается нулевой, сравнение остаётся определённым."""
    k = ver_key(v)
    return k if k is not None else (0, 0, 0, 0)


def check_args(c, path=None, binary=None):
    pre = (c.get("precheck_cmd") or "").strip() or "sing-box check -c {config}"
    if path and "{config}" not in pre:
        return None
    args = shlex.split(pre.replace("{config}", shlex.quote(path or c["singbox_config"])))
    if args and os.path.basename(args[0]) == "sing-box":
        args[0] = binary or sb_bin() or args[0]
    return args


_PREP_ERRORS = {
    "state_unavailable": "Нет доступа к каталогу состояния",
    "state_io": "Ошибка записи в каталог состояния",
}
_CFGCHECK_HIDDEN = "Вывод проверки скрыт"
_CFGCHECK_FAILED = "Проверка конфига не выполнена"
_STATE_DIR_MSG = "Каталог состояния недоступен"
_STATE_LOG_LOCK = threading.Lock()
_STATE_LOG = {}


def fs_error_text(e, path=None):
    """Путь, тип ошибки и errno — без содержимого файлов и секретов."""
    path = path or getattr(e, "filename", None) or STATE_DIR
    errno = getattr(e, "errno", None)
    extra = f", errno {errno}" if errno is not None else ""
    return f"{path}: {type(e).__name__}{extra}"


def state_dir_problem_msg():
    return _STATE_DIR_MSG


def cfgcheck_prep_error(e):
    """Ошибка доступа к каталогу состояния → (текст, код cfgcheck.error)."""
    code = "state_unavailable" if isinstance(e, PermissionError) else "state_io"
    return _PREP_ERRORS[code], code


def cfgcheck_error_code(text):
    return next((key for key, msg in _PREP_ERRORS.items() if msg == text), None)


def cfgcheck_safe_text(text, raw=None):
    """Текст проверки без сырого конфига."""
    t = text if isinstance(text, str) else ""
    ts, raw_s = t.strip(), raw.strip() if isinstance(raw, str) else ""
    if raw_s and ts and (ts == raw_s or (len(raw_s) >= 32 and raw_s in ts)
                         or (len(ts) >= 32 and ts[:1] in "{[" and ts in raw_s)):
        return _CFGCHECK_HIDDEN
    if ts[:1] in "{[" and len(ts) >= 32 and ('"inbounds"' in ts or '"outbounds"' in ts):
        return _CFGCHECK_HIDDEN
    return t[-1500:]


def check_state_storage(path="/var/lib/sb-panel"):
    """Installer preflight: validate the actual service directory, not an inherited SBM_STATE."""
    s = os.lstat(path)
    if s.st_uid or s.st_gid or s.st_mode != 0o40700:
        raise PermissionError(f"{path}: expected root:root 0700")
    probe_state_write(path)


def probe_state_write(path):
    with tempfile.NamedTemporaryFile(dir=path, prefix=".sb-state-") as probe:
        probe.write(b"x")
        probe.flush()


def probe_state_dir():
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        probe_state_write(STATE_DIR)
        return None
    except OSError as e:
        return e


def log_state_error(key, msg, *args, interval=None):
    """Повтор одинаковой ошибки каталога состояния — не чаще интервала проверки info."""
    if interval is None:
        interval = DEFAULTS["intervals"]["info"]
    now = time.monotonic()
    with _STATE_LOG_LOCK:
        if now < _STATE_LOG.get(key, 0):
            return
        _STATE_LOG[key] = now + interval
    log.error(msg, *args)


def check_config(c, path=None, binary=None):
    """sing-box check → (ok, текст, команда); ok=None — проверить нечем.
    OSError наружу не выходит. Служба root, единый STATE_DIR, без helper."""
    try:
        args = check_args(c, path, binary)
        if args is None:
            return None, "precheck_cmd проверяет каталог (-C) — отдельный файл так не проверить", ""
        cmd = " ".join(shlex.quote(a) for a in args)
        if not (shutil.which(args[0]) or os.path.exists(args[0])):
            return None, "sing-box не найден", cmd
        rc, out = run(args, 90)
        text = (out or "конфиг в порядке") if rc == 0 else (out or f"код {rc}")
        return rc == 0, text, cmd
    except OSError as e:
        log.warning("проверка конфига: %s", fs_error_text(e, path or c["singbox_config"]))
        return None, _CFGCHECK_FAILED, ""


def service_state(name):
    rc, out = run(["systemctl", "show", name, "--no-pager", "-p",
                   "LoadState,ActiveState,SubState,ActiveEnterTimestampMonotonic,Description"], 15)
    kv = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
    since = None
    mono = kv.get("ActiveEnterTimestampMonotonic", "0")
    up = uptime()
    if mono.isdigit() and int(mono) > 0 and up and kv.get("ActiveState") == "active":
        since = int(time.time() - (up - int(mono) / 1e6))
    return {"name": name, "load": kv.get("LoadState", "?"), "active": kv.get("ActiveState", "unknown"),
            "sub": kv.get("SubState", ""), "since": since, "desc": kv.get("Description", ""),
            "error": "" if rc == 0 else out[-200:]}


def uptime():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except Exception:
        return None


def sysinfo():
    r = {}
    osr = {}
    try:
        for l in open("/etc/os-release", encoding="utf-8"):
            k, _, v = l.strip().partition("=")
            osr[k] = v.strip('"')
    except OSError:
        pass
    r["os"] = osr.get("PRETTY_NAME") or platform.system()
    r["kernel"], r["arch"] = platform.release(), platform.machine()
    r["uptime"] = int(uptime() or 0)
    try:
        r["load"] = open("/proc/loadavg").read().split()[:3]
        mi = {l.split(":")[0]: int(l.split()[1]) for l in open("/proc/meminfo") if l.split()[0].rstrip(":") in ("MemTotal", "MemAvailable")}
        r["ram_pct"] = round(100 * (mi["MemTotal"] - mi["MemAvailable"]) / mi["MemTotal"])
        r["ram_mb"] = round(mi["MemTotal"] / 1024)
    except Exception as e:
        log.debug("sysinfo ram/load: %s", e)
    du = shutil.disk_usage("/")
    r["disk"] = {"pct": round(100 * du.used / du.total, 1), "total_gb": round(du.total / 1e9, 1), "free_gb": round(du.free / 1e9, 1)}
    r["reboot"] = os.path.exists("/var/run/reboot-required")
    return r


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

def tg_find_chats(tg):
    """Чаты, которые писали боту (getUpdates): подсказка для поля chat_id."""
    if not tg.get("token"):
        raise RuntimeError("сначала сохраните токен бота")
    url = f"{(tg.get('api') or 'https://api.telegram.org').rstrip('/')}/bot{tg['token']}/getUpdates?limit=100"
    _require_http_url(url)
    with urllib.request.urlopen(url, timeout=20) as r:  # noqa: S310 — схема проверена
        d = json.load(r)
    chats = {}
    for u in d.get("result") or []:
        for k in ("message", "channel_post", "my_chat_member", "edited_message"):
            m = u.get(k) or {}
            ch = m.get("chat") or {}
            if ch.get("id"):
                name = ch.get("title") or " ".join(x for x in (ch.get("first_name"), ch.get("last_name")) if x) or ch.get("username") or ""
                th = m.get("message_thread_id") if m.get("is_topic_message") else None
                key = (ch["id"], th)
                chats[key] = f"{ch['id']}" + (f" (тема {th})" if th else "") + f" — {ch.get('type')}: {name}"
    if not chats:
        return ("Боту пока никто не писал. Напишите боту любое сообщение (в группе — /start@имя_бота), затем снова «Найти chat_id». "
                "Если бот подключён к webhook, getUpdates не работает.")
    return "Чаты, писавшие боту: " + "; ".join(chats.values()) + ". Впишите нужный id в chat_id (тему — в «Тема группы») и сохраните."


class Notifier(threading.Thread):
    """Очередь сообщений: склейка за 3 с, повтор при недоступности (до 30 мин), 429 — пауза по retry_after."""

    def __init__(self, conf):
        super().__init__(daemon=True, name="telegram")
        self.conf, self.q = conf, queue.Queue(500)

    def send_now(self, text, tg=None):
        tg = tg or self.conf.get()["telegram"]
        if not tg.get("token") or not tg.get("chat_id"):
            raise RuntimeError("не заданы токен бота или chat_id")
        body = {"chat_id": tg["chat_id"], "text": text[:4000], "disable_web_page_preview": True}
        if str(tg.get("thread_id") or "").strip():
            body["message_thread_id"] = int(tg["thread_id"])
        url = f"{(tg.get('api') or 'https://api.telegram.org').rstrip('/')}/bot{tg['token']}/sendMessage"
        _require_http_url(url)
        req = urllib.request.Request(url, data=json.dumps(body).encode(),  # noqa: S310 — схема проверена
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 — схема проверена
            r.read()

    def notify(self, event, text):
        tg = self.conf.get()["telegram"]
        if not tg.get("enabled") or not (tg.get("events") or {}).get(event, True):
            return
        try:
            self.q.put_nowait((time.time(), text))
        except queue.Full:
            log.warning("telegram: очередь переполнена, сообщение пропущено")

    def run(self):
        while True:
            t0, text = self.q.get()
            time.sleep(3)
            parts = [text]
            while not self.q.empty() and len(parts) < 20:
                parts.append(self.q.get_nowait()[1])
            title = self.conf.get()["title"]
            msg = f"[{title}]\n" + "\n".join(parts)
            deadline = time.time() + 1800
            while True:
                try:
                    if time.time() - t0 > 120:
                        msg += "\n(событие от " + dt.datetime.fromtimestamp(t0).strftime("%d.%m %H:%M") + ")"
                        t0 = time.time()
                    self.send_now(msg)
                    break
                except urllib.error.HTTPError as e:
                    if e.code == 429:
                        try:
                            wait = int(json.loads(e.read().decode()).get("parameters", {}).get("retry_after", 30))
                        except Exception:
                            wait = 30
                        time.sleep(min(wait, 300))
                        continue
                    log.warning("telegram: сообщение отклонено (%s), не повторяется", http_err(e))
                    break
                except Exception as e:
                    if time.time() > deadline:
                        log.warning("telegram: не доставлено за 30 мин (%s)", http_err(e))
                        break
                    time.sleep(30)


# --------------------------------------------------------------------------
# Состояние и фоновые проверки
# --------------------------------------------------------------------------

class State:
    def __init__(self, notifier):
        self.lock = threading.Lock()
        self.nt = notifier
        self.services, self.services_checked = {}, 0
        self.clash = {"ok": None, "error": "", "checked": 0, "url": ""}
        self.clash_list, self.outbounds = [], {}
        self.problems, self.resolved = {}, []
        self.traffic = {"ok": None, "error": "", "data": None, "ts": 0}
        self.info = None
        self.apt = None
        self.latest = None
        self.notified = {}            # что уже сообщали: обновления Linux, версия sing-box
        self.state_error = ""         # короткий текст для администратора; без секретов
        self._save_failed = False
        self.info_interval = DEFAULTS["intervals"]["info"]
        self.wake = threading.Event()
        self.force = set()
        self.load()

    def load(self):
        try:
            d = json.load(open(os.path.join(STATE_DIR, "state.json"), encoding="utf-8"))
            self.apt, self.latest, self.notified = d.get("apt"), d.get("latest"), d.get("notified") or {}
        except Exception as e:
            log.debug("state.json: %s", e)

    def save(self):
        path = os.path.join(STATE_DIR, "state.json")
        with self.lock:
            payload = {"apt": copy.deepcopy(self.apt), "latest": copy.deepcopy(self.latest),
                       "notified": copy.deepcopy(self.notified)}
        try:
            write_json_atomic(path, payload)
        except OSError as e:
            log_state_error(("state.json", type(e).__name__, getattr(e, "errno", None), path),
                            "state.json: %s", fs_error_text(e, path), interval=self.info_interval)
            self.note_state_dir_error(save_failed=True)
            return
        except Exception as e:
            log.warning("state.json: %s", type(e).__name__)
            return
        self.clear_state_dir_error(saved=True)

    def note_state_dir_error(self, detail="", save_failed=False):
        msg = state_dir_problem_msg()
        with self.lock:
            self.state_error = msg
            self._save_failed |= save_failed
        self.set_problem("state_dir", msg, "bad")
        if detail:
            log_state_error(("state_dir", detail), "каталог состояния: %s", detail, interval=self.info_interval)

    def clear_state_dir_error(self, saved=False):
        with self.lock:
            if self._save_failed and not saved:
                return
            self._save_failed = False
            self.state_error = ""
        self.clear_problem("state_dir")

    def set_problem(self, key, msg, level="bad"):
        with self.lock:
            p = self.problems.get(key)
            if p:
                p["msg"], p["level"] = msg, level
                return
            self.problems[key] = {"msg": msg, "since": int(time.time()), "level": level}
        log.warning("проблема: %s", msg)
        if not key.startswith("web:"):
            self.nt.notify("problems", ("🔴 " if level == "bad" else "🟡 ") + msg)

    def clear_problem(self, key):
        with self.lock:
            p = self.problems.pop(key, None)
            if not p:
                return
            self.resolved.insert(0, {"msg": p["msg"], "since": p["since"], "until": int(time.time())})
            del self.resolved[20:]
        log.info("решено: %s", p["msg"])
        if not key.startswith("web:"):
            mins = max(1, (int(time.time()) - p["since"]) // 60)
            self.nt.notify("recovery", f"🟢 решено (через {mins} мин): {p['msg']}")

    def clear_prefix(self, prefix, keep=()):
        with self.lock:
            keys = [k for k in self.problems if k.startswith(prefix) and k not in keep]
        for k in keys:
            self.clear_problem(k)


class Checker(threading.Thread):
    def __init__(self, conf, st):
        super().__init__(daemon=True, name="checker")
        self.conf, self.st = conf, st
        self.next = {"services": 0, "clash": 0, "info": 0, "apt": time.time() + 90, "latest": time.time() + 30}

    def check_services(self, c):
        res = {}
        for n in c["services"]:
            s = service_state(n)
            s["checked"] = int(time.time())
            s["ok"] = s["active"] == "active"
            res[n] = s
            key = f"service:{n}"
            if s["load"] == "not-found":
                self.st.set_problem(key, f"Служба {n}: не установлена")
            elif not s["ok"] and n == c["singbox_service"] and SB_LOCK.locked():
                continue                         # перезапуск/обновление из панели — состояние проверит само действие
            elif not s["ok"]:
                self.st.set_problem(key, f"Служба {n}: {s['active']}" + (f" ({s['sub']})" if s["sub"] else ""))
            else:
                self.st.clear_problem(key)
        self.st.clear_prefix("service:", keep={f"service:{n}" for n in c["services"]})
        with self.st.lock:
            self.st.services, self.st.services_checked = res, int(time.time())

    def clash_endpoint(self, c):
        url, secret = (c["clash"].get("url") or "").rstrip("/"), c["clash"].get("secret") or ""
        if not url or not secret:
            try:
                au, asec = singbox_clash(read_singbox(c["singbox_config"]))
            except Exception:
                au, asec = "", ""
            url, secret = url or au, secret or asec
        return url, secret

    def fetch_clash_list(self, c):
        url, secret = self.clash_endpoint(c)
        if not url:
            raise RuntimeError("clash_api не включён в конфиге sing-box (experimental.clash_api.external_controller)")
        data = http_json(url + "/proxies", secret, timeout=8)
        lst = [{"name": n, "type": (p or {}).get("type", "")} for n, p in ((data or {}).get("proxies") or {}).items()
               if n != "GLOBAL" and (p or {}).get("type", "") not in SKIP_TYPES]
        lst.sort(key=lambda x: x["name"].lower())
        return url, secret, lst

    def check_clash(self, c):
        now = int(time.time())
        try:
            url, secret, lst = self.fetch_clash_list(c)
        except Exception as e:
            err = str(e) if isinstance(e, RuntimeError) else http_err(e)
            with self.st.lock:
                self.st.clash.update(ok=False, error=err, checked=now)
                for o in self.st.outbounds.values():
                    o.update(ok=None, delay=None, error="clash_api недоступен — не проверялся", checked=now)
            self.st.set_problem("clash:api", f"clash_api недоступен: {err} — outbound'ы не проверяются")
            return
        self.st.clear_problem("clash:api")
        with self.st.lock:
            self.st.clash.update(ok=True, error="", checked=now, url=url)
            self.st.clash_list = lst
        cc = c["clash"]
        types = {x["name"]: x["type"] for x in lst}
        mon = cc.get("monitor")
        names = [x["name"] for x in lst] if mon is None else list(mon)
        q = urllib.parse.urlencode({"timeout": int(cc["timeout_ms"]), "url": cc["test_url"]})

        def probe(name):
            if name not in types:
                return name, None, "нет в clash_api (outbound удалён из конфига?)"
            try:
                r = http_json(f"{url}/proxies/{urllib.parse.quote(name, safe='')}/delay?{q}", secret, timeout=cc["timeout_ms"] / 1000 + 5)
                d = (r or {}).get("delay")
                return (name, int(d), "") if isinstance(d, (int, float)) and d > 0 else (name, None, "нет ответа")
            except Exception as e:
                err = http_err(e)
                if "HTTP 504" in err or "HTTP 408" in err:
                    err = f"таймаут {cc['timeout_ms']} мс"
                return name, None, err

        results = {}
        if names:
            with cf.ThreadPoolExecutor(max_workers=min(8, len(names))) as ex:
                for name, delay, err in ex.map(probe, names):
                    results[name] = (delay, err)
        thr = max(1, int(cc.get("fail_threshold") or 1))
        with self.st.lock:
            prev, new = self.st.outbounds, {}
            for name in names:
                delay, err = results[name]
                p = prev.get(name) or {}
                new[name] = {"name": name, "type": types.get(name, "?"), "ok": bool(delay), "delay": delay, "error": err,
                             "checked": now, "fails": 0 if delay else (p.get("fails") or 0) + 1}
            self.st.outbounds = new
        for name, o in new.items():
            if not o["ok"] and o["fails"] >= thr:
                self.st.set_problem(f"outbound:{name}", f"Outbound «{name}» недоступен: {o['error']}")
            elif o["ok"]:
                self.st.clear_problem(f"outbound:{name}")
        self.st.clear_prefix("outbound:", keep={f"outbound:{n}" for n in names if not new[n]["ok"]})

    def check_info(self, c):
        d = sysinfo()
        self.st.info_interval = c["intervals"]["info"]
        ok, chk_text, cmd, cfg_err = None, "", "", None
        try:
            ok, chk_text, cmd = check_config(c)
            if ok is None:
                cfg_err = cfgcheck_error_code(chk_text)
        except OSError as e:
            chk_text, cfg_err = cfgcheck_prep_error(e)
            ok, cmd = None, ""
            log_state_error(("check_info", type(e).__name__, getattr(e, "errno", None), STATE_DIR),
                            "проверка конфига: %s", fs_error_text(e, STATE_DIR), interval=self.st.info_interval)
        except Exception as e:
            ok, chk_text, cmd, cfg_err = None, _CFGCHECK_FAILED, "", None
            log.warning("проверка конфига: %s", type(e).__name__)
        p = c["singbox_config"]
        raw = None
        try:
            s = os.stat(p)
            cf_ = {"path": p, "exists": True, "size": s.st_size, "mtime": s.st_mtime}
        except OSError:
            cf_ = {"path": p, "exists": False}
        try:
            with open(p, encoding="utf-8") as source:
                raw = source.read()
            if [(u["name"], u["inbounds"]) for u in singbox_users(parse_jsonc(raw))] != \
                    [(u["name"], u.get("inbounds")) for u in c["users"]]:
                log.info(refresh_users(self.conf))
        except Exception as e:
            log.warning("список пользователей: %s", type(e).__name__)
        chk_text = cfgcheck_safe_text(chk_text, raw)
        raw = None
        st_err = probe_state_dir()
        try:
            sbver = sb_version()
        except Exception as e:
            sbver = ""
            log.warning("версия sing-box: %s", type(e).__name__)
        now = int(time.time())
        cfgcheck = {"ok": ok, "text": chk_text, "cmd": cmd or "", "t": now}
        if cfg_err:
            cfgcheck["error"] = cfg_err
        d.update(t=now, sbver=sbver, cfgcheck=cfgcheck, config=cf_)
        with self.st.lock:
            self.st.info = d
        if st_err is not None or cfg_err:
            self.st.note_state_dir_error(fs_error_text(st_err, STATE_DIR) if st_err else "")
        else:
            self.st.clear_state_dir_error()
        log.info("состояние системы обновлено")
        try:
            disk = d.get("disk") or {}
            pct = disk.get("pct")
            if pct is not None and pct >= c["disk_limit"]:
                self.st.set_problem("disk", f"Мало места на диске: занято {pct:g}% (порог {c['disk_limit']}%), свободно {disk.get('free_gb', 0):g} ГБ")
            elif pct is not None:
                self.st.clear_problem("disk")
        except Exception as e:
            log.warning("проверка диска: %s", type(e).__name__)
        try:
            if ok is False:
                self.st.set_problem("config", "Конфиг sing-box не проходит проверку (sing-box check) — следующий перезапуск не удастся")
            elif ok is True:
                self.st.clear_problem("config")
        except Exception as e:
            log.warning("проблема конфига: %s", type(e).__name__)

    def check_apt(self, c, update=True):
        if not shutil.which("apt-get"):
            self.st.apt = {"t": int(time.time()), "noapt": True}
            return
        err = ""
        if update:
            rc, out = run(["apt-get", "update", "-qq"], 600, env={"DEBIAN_FRONTEND": "noninteractive"})
            if rc:
                err = "apt-get update: " + (out.splitlines() or [f"код {rc}"])[-1][:200]
        rc, out = run(["apt-get", "-s", "upgrade"], 300)
        if rc:
            self.st.apt = {**(self.st.apt or {}), "t": int(time.time()), "err": "apt-get -s upgrade: " + (out.splitlines() or [f"код {rc}"])[-1][:200]}
            return
        inst = [l for l in out.splitlines() if l.startswith("Inst ")]
        sec = [l.split()[1] for l in inst if "securi" in l.lower()]
        self.st.apt = {"t": int(time.time()), "total": len(inst), "sec": len(sec), "seclist": sec[:60],
                       "list": [l.split()[1] for l in inst][:120], "err": err}
        new = sorted(set(sec) - set(self.st.notified.get("sec") or []))
        if new:
            self.st.nt.notify("updates", f"⬆ Обновления безопасности Linux: {len(sec)} ({', '.join(new[:10])}" +
                              (" …" if len(new) > 10 else "") + ")")
        self.st.notified["sec"] = sec
        self.st.save()

    def check_latest(self, c):
        errs = []
        try:
            gh = "https://api.github.com/repos/SagerNet/sing-box/releases?per_page=40"
            _require_http_url(gh)
            req = urllib.request.Request(gh,  # noqa: S310 — схема проверена
                                         headers={"User-Agent": f"{PRODUCT}/{PANEL_VERSION}", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 — схема проверена
                rel = json.load(r)
            st = [x["tag_name"].lstrip("v") for x in rel if not x.get("prerelease") and not x.get("draft")
                  and re.fullmatch(r"v?\d+\.\d+\.\d+", x.get("tag_name", ""))]
            if not st:
                raise RuntimeError("стабильных релизов не найдено")
            ver = max(st, key=ver_sort_key)
            self.st.latest = {"t": int(time.time()), "ver": ver, "err": ""}
            cur = sb_version()
            vk_cur, vk_ver = ver_key(cur), ver_key(ver)
            if vk_cur is not None and vk_ver is not None and vk_ver > vk_cur and self.st.notified.get("sb") != ver:
                self.st.nt.notify("updates", f"⬆ Вышла стабильная версия sing-box {ver} (установлена {cur})")
                self.st.notified["sb"] = ver
            self.st.save()
        except Exception as e:
            errs.append(http_err(e))
            self.st.latest = {**(self.st.latest or {}), "t": int(time.time()), "err": "; ".join(errs)[:200]}

    def run(self):
        while True:
            try:
                c = self.conf.get()
                iv = c["intervals"]
                period = {"services": iv["services"], "clash": iv["clash"], "info": iv["info"],
                          "apt": iv["apt_hours"] * 3600, "latest": iv["latest_hours"] * 3600}
                now = time.time()
                with self.st.lock:
                    force, self.st.force = self.st.force, set()
                busy = JOBS.busy()
                for kind, fn in (("services", self.check_services), ("clash", self.check_clash), ("info", self.check_info),
                                 ("apt", self.check_apt), ("latest", self.check_latest)):
                    if kind == "apt" and busy:
                        continue
                    if kind in force or now >= self.next[kind]:
                        self.next[kind] = now + period[kind]
                        try:
                            fn(c)
                        except Exception:
                            log.exception("ошибка проверки %s", kind)
            except Exception:
                log.exception("ошибка цикла проверок")
            self.st.wake.wait(1)
            self.st.wake.clear()

    def trigger(self, *kinds):
        with self.st.lock:
            self.st.force.update(kinds or ("services", "clash", "info"))
        self.st.wake.set()


def get_traffic(conf, st, force=False):
    t = conf.get()["traffic"]
    with st.lock:
        if st.traffic["data"] is not None and time.time() - st.traffic["ts"] < t.get("cache_sec", 30) and not force:
            return dict(st.traffic)
    try:
        data = http_json(t["url"], t.get("token") or "", timeout=10)
        with st.lock:
            st.traffic = {"ok": True, "error": "", "data": data, "ts": time.time()}
        st.clear_problem("traffic:api")
    except Exception as e:
        err = http_err(e)
        with st.lock:
            st.traffic.update(ok=False, error=err, ts=time.time())
        st.set_problem("traffic:api", f"Нет данных о трафике (sb-traffic): {err}" +
                      ("" if os.path.exists("/opt/sb-traffic/sb_traffic.py") else
                       " — sb-traffic не установлен: sudo bash sb-traffic/install-sb-traffic.sh из папки дистрибутива"), "warn")
    with st.lock:
        return dict(st.traffic)


def ipmax_reset(conf, st, user=""):
    t = conf.get()["traffic"]
    u = urllib.parse.urlsplit(t["url"])
    url = urllib.parse.urlunsplit((u.scheme, u.netloc, re.sub(r"/api/users/?$", "", u.path.rstrip("/")) + "/api/ipmax/reset", "", ""))
    try:
        r = http_json(url, t.get("token") or "", timeout=10, body={"user": user})
    except Exception as e:
        raise RuntimeError(http_err(e)) from e
    with st.lock:
        st.traffic["ts"] = 0
    n = (r or {}).get("reset", 0)
    if user:
        return f"Максимум IP у «{user}» сброшен." if n else f"У «{user}» максимум IP ещё не был зафиксирован."
    return f"Максимум IP сброшен у всех пользователей (записей: {n})."


def refresh_users(conf):
    """Пользователи из конфига sing-box → список для таблицы и учётные записи панели:
    новый пользователь sing-box — учётная запись со стартовым паролем; удалённый — запись удаляется;
    заблокированный (закомментирован #sbm-blocked#) — запись остаётся, но вход запрещён."""
    c = conf.get()
    text = open(c["singbox_config"], encoding="utf-8").read()
    new = singbox_users(parse_jsonc(text))
    try:
        blocked = set(blocked_users(text))
    except Exception:
        blocked = set()
    old, names = {u["name"] for u in c["users"]}, {u["name"] for u in new}
    keep = {n for n in names | blocked if ACC_RE.match(n)}
    acc_add = sorted(keep - set(c["accounts"]))
    acc_rem = sorted(set(c["accounts"]) - keep)
    spw = get_start_pw(c)
    hashes = {n: hash_pw(spw) for n in acc_add}

    def upd(x):
        x["users"], x["users_updated"] = new, int(time.time())
        acc = x.setdefault("accounts", {})
        for n in acc_add:
            acc.setdefault(n, {"hash": hashes[n], "default": True, "created": int(time.time())})
        for n in acc_rem:
            acc.pop(n, None)
    conf.update(upd)
    add, rem = sorted(names - old), sorted(old - names)
    msg = f"Пользователей в конфиге sing-box: {len(new)}."
    if add:
        msg += " Добавлены: " + ", ".join(add) + "."
    if rem:
        msg += " Убраны: " + ", ".join(rem) + "."
    if acc_add:
        msg += f" Учётные записи панели созданы (пароль {spw}): " + ", ".join(acc_add) + "."
    if acc_rem:
        msg += " Учётные записи панели удалены: " + ", ".join(acc_rem) + "."
    return msg


# --------------------------------------------------------------------------
# Копии конфига sing-box
# --------------------------------------------------------------------------

def backup_target(c):
    d = (c["backup"].get("dir") or "").strip()
    if d:
        return os.path.expanduser(d), 0, 0
    return "/root/sing-box-backup", 0, 0


def list_backups(c):
    d = backup_target(c)[0]
    fs = [f for f in glob.glob(os.path.join(d, "config-*.json")) if os.path.isfile(f)]
    fs.sort(key=lambda f: (os.path.getmtime(f), f), reverse=True)
    return [{"name": os.path.basename(f), "path": f, "size": os.path.getsize(f), "mtime": os.path.getmtime(f)} for f in fs]


def read_bytes(p):
    with open(p, "rb") as f:
        return f.read()


def make_backup(c, why=""):
    """Текущий конфиг → config-ГГГГММДД-ЧЧММСС[-причина].json (600). Такой же, как последняя копия, — не дублируется."""
    cur = read_bytes(c["singbox_config"])
    d = backup_target(c)[0]
    bl = list_backups(c)
    if bl and read_bytes(bl[0]["path"]) == cur:
        return bl[0]["path"], False
    os.makedirs(d, mode=0o700, exist_ok=True)
    tag = re.sub(r"[^A-Za-z0-9._@-]+", "_", why)[:40]
    base = os.path.join(d, "config-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + (f"-{tag}" if tag else ""))
    fn, n = base + ".json", 2
    while os.path.exists(fn):
        fn, n = f"{base}-{n}.json", n + 1
    fd = os.open(fn, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(cur)
    for old in list_backups(c)[max(1, int(c["backup"].get("keep") or 30)):]:
        try:
            os.remove(old["path"])
        except OSError:
            pass
    return fn, True


def stage_config(c, data):
    d = os.path.dirname(os.path.abspath(c["singbox_config"]))
    fn = os.path.join(d, f".sbm-config-{secrets.token_hex(4)}.json")
    fd = os.open(fn, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return fn


def install_staged(c, tmp):
    p = c["singbox_config"]
    try:
        s = os.stat(p)
        os.chmod(tmp, s.st_mode & 0o7777)
        os.chown(tmp, s.st_uid, s.st_gid)
    except OSError:
        pass
    os.replace(tmp, p)


def rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


# --------------------------------------------------------------------------
# Действия (по одному за раз, ход — на странице)
# --------------------------------------------------------------------------

SB_LOCK = threading.Lock()


class Jobs:
    def __init__(self):
        self.lock = threading.Lock()
        self.job = None
        self.ctx: Optional[Tuple[Any, Any, Any, Any]] = None  # (conf, st, checker, notifier)

    def bound_ctx(self):
        ctx = self.ctx
        if ctx is None:
            raise RuntimeError("контекст действий не задан")
        return ctx

    def busy(self):
        with self.lock:
            return bool(self.job and self.job["state"] == "running")

    def start(self, kind, title, who, fn, *args):
        with self.lock:
            if self.job and self.job["state"] == "running":
                return False, f"уже выполняется: {self.job['title']}"
            self.job = {"id": secrets.token_hex(4), "kind": kind, "title": title, "who": who, "state": "running",
                        "log": [], "started": int(time.time()), "ended": None}
            job = self.job
        threading.Thread(target=self._run, args=(job, fn, args), daemon=True, name="job-" + kind).start()
        return True, ""

    def _run(self, job, fn, args):
        conf, st, checker, nt = self.bound_ctx()
        c = conf.get()
        log.info("действие: %s (%s)", job["title"], job["who"])
        try:
            res = fn(job, c, *args)
        except Exception as e:
            log.exception("действие %s", job["kind"])
            jlog(job, f"!! ошибка: {type(e).__name__}: {e}")
            res = "error"
        job["state"] = res if res in ("ok", "warn", "error") else ("ok" if res else "error")
        job["ended"] = int(time.time())
        icon = {"ok": "✅", "warn": "⚠", "error": "🔴"}[job["state"]]
        last = next((l for l in reversed(job["log"]) if l.strip()), "")
        nt.notify("actions", f"{icon} {job['title']} ({job['who']}): {last[:300]}")
        log.info("действие: %s — %s", job["title"], job["state"])
        checker.trigger("services", "clash", "info")

    def get(self):
        with self.lock:
            return copy.deepcopy(self.job) if self.job else None


JOBS = Jobs()


def jlog(job, text):
    for l in str(text).splitlines() or [""]:
        job["log"].append(l[:600])
    del job["log"][:-500]


def restart_verify(c):
    svc = c["singbox_service"]
    rc, out = run(["systemctl", "restart", svc], 90)
    if rc:
        return False, f"systemctl restart {svc}: код {rc} {out[-300:]}"
    stt = ""
    for _ in range(10):
        time.sleep(1)
        stt = service_state(svc)["active"]
        if stt == "active":
            time.sleep(2)
            stt = service_state(svc)["active"]
            if stt == "active":
                return True, f"служба {svc} active"
    tail = run(["journalctl", "-u", svc, "-n", "15", "--no-pager", "-o", "cat"], 15)[1]
    return False, f"служба {svc}: {stt}\n{tail}"


def job_check(job, c):
    ok, text, cmd = check_config(c)
    jlog(job, f"== проверка конфига: {cmd}")
    jlog(job, text)
    return ok


def job_restart(job, c):
    with SB_LOCK:
        if not job_check(job, c):
            jlog(job, "!! Конфиг не проходит проверку — sing-box НЕ перезапущен (работает прежний процесс).")
            return "error"
        jlog(job, "== перезапуск sing-box")
        ok, text = restart_verify(c)
        jlog(job, text)
    jlog(job, "Готово: sing-box перезапущен" if ok else "!! sing-box не запустился")
    return ok


def download(url, dst, timeout=300):
    _require_http_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": f"{PRODUCT}/{PANEL_VERSION}"})  # noqa: S310 — схема проверена
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dst + ".part", "wb") as f:  # noqa: S310 — схема проверена
        shutil.copyfileobj(r, f)
    with open(dst + ".part", "rb") as f:
        if f.read(7) != b"!<arch>" or os.path.getsize(dst + ".part") < 1 << 20:
            rm(dst + ".part")
            raise RuntimeError("скачанный файл не похож на deb-пакет")
    os.replace(dst + ".part", dst)


def job_sb_update(job, c):
    conf, st, checker, nt = JOBS.bound_ctx()
    jlog(job, "== последняя стабильная версия sing-box")
    checker.check_latest(c)
    lat, cur = (st.latest or {}).get("ver"), sb_version()
    if not lat:
        jlog(job, "!! не удалось узнать версию: " + (st.latest or {}).get("err", ""))
        return "error"
    jlog(job, f"установлена {cur or 'нет'}, последняя стабильная {lat}")
    vk_cur, vk_lat = ver_key(cur), ver_key(lat)
    if cur and vk_cur is not None and vk_lat is not None and vk_cur >= vk_lat:
        jlog(job, "Обновление не требуется.")
        return "ok"
    da = run(["dpkg", "--print-architecture"], 10)[1].strip() if shutil.which("dpkg") else ""
    arch = SB_ARCH.get(da or platform.machine(), da or platform.machine())
    dl = os.path.join(STATE_DIR, "dl")
    os.makedirs(dl, exist_ok=True)
    for old in glob.glob(os.path.join(dl, "*")):
        if not old.endswith(f"_{lat}_linux_{arch}.deb"):
            shutil.rmtree(old, True) if os.path.isdir(old) else rm(old)
    deb = os.path.join(dl, f"sing-box_{lat}_linux_{arch}.deb")
    if not os.path.exists(deb):
        url = f"https://github.com/SagerNet/sing-box/releases/download/v{lat}/sing-box_{lat}_linux_{arch}.deb"
        jlog(job, f"== загрузка {url}")
        try:
            download(url, deb)
        except Exception as e:
            jlog(job, f"!! {http_err(e)}")
            return "error"
    x = os.path.join(dl, "x")
    shutil.rmtree(x, True)
    rc, out = run(["dpkg-deb", "-x", deb, x], 120)
    nb = os.path.join(x, "usr", "bin", "sing-box")
    if rc or not os.path.exists(nb):
        jlog(job, f"!! не удалось распаковать пакет: {out[-300:]}")
        return "error"
    if sb_version(nb) != lat:
        jlog(job, f"!! в пакете версия «{sb_version(nb)}», ожидалась {lat}")
        return "error"
    with SB_LOCK:
        ok, text, cmd = check_config(c, binary=nb)
        jlog(job, f"== проверка текущего конфига новой версией {lat}: {cmd}")
        jlog(job, text)
        if not ok:
            jlog(job, f"!! sing-box {lat} не принимает текущий конфиг — обновление отменено, ничего не изменено.")
            return "error"
        b = sb_bin() or "/usr/bin/sing-box"
        prev = os.path.join(STATE_DIR, "sing-box.prev")
        if os.path.exists(b):
            shutil.copy2(b, prev)
            jlog(job, f"прежняя версия сохранена: {prev}")
        if shutil.which("dpkg") and run(["dpkg", "-s", "sing-box"], 15)[0] == 0:
            jlog(job, "== dpkg -i")
            rc, out = run(["dpkg", "-i", "--force-confold", deb], 300, env={"DEBIAN_FRONTEND": "noninteractive"})
        else:
            jlog(job, f"== замена файла {b}")
            try:
                shutil.copy2(nb, b + ".sbm-new")
                os.chmod(b + ".sbm-new", 0o755)  # noqa: S103 — исполняемый бинарник sing-box
                os.replace(b + ".sbm-new", b)
                rc, out = 0, ""
            except OSError as e:
                rc, out = 1, str(e)
        jlog(job, out[-1500:])

        def rollback(why):
            jlog(job, f"!! {why} — откат на {cur}")
            if os.path.exists(prev):
                shutil.copy2(prev, b + ".sbm-old")
                os.replace(b + ".sbm-old", b)
            ok2, t2 = restart_verify(c)
            jlog(job, ("Возвращена версия " + sb_version() + ", служба active") if ok2 else "!! и после отката: " + t2)
            return "error"
        if rc:
            return rollback(f"установка завершилась с кодом {rc}")
        ok, text, cmd = check_config(c)
        jlog(job, f"== проверка конфига установленной версией: {cmd}")
        jlog(job, text)
        if not ok:
            return rollback("установленная версия не принимает конфиг")
        jlog(job, "== перезапуск sing-box")
        ok, text = restart_verify(c)
        jlog(job, text)
        if not ok:
            return rollback("sing-box не запустился")
    shutil.rmtree(x, True)
    rm(deb)
    jlog(job, f"Готово: sing-box {sb_version()}, служба active")
    return "ok"


UPG_SCRIPT = r"""export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l LC_ALL=C
O="-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"
H=""   # sing-box обновляется своей кнопкой (с проверкой конфига и откатом) — на время обновления системы пакет закреплён
if dpkg -s sing-box >/dev/null 2>&1 && ! apt-mark showhold 2>/dev/null | grep -qx sing-box; then apt-mark hold sing-box >/dev/null && H=1; fi
unhold() { [ -n "$H" ] && apt-mark unhold sing-box >/dev/null; }
echo "== проверка конфига sing-box до обновления: @CHECK@"
@CHECK@ && echo "конфиг в порядке" || echo "!! конфиг не проходит проверку (sing-box при обновлении системы не меняется)"
echo "== dpkg --configure -a"; dpkg --configure -a --force-confdef --force-confold
echo "== apt-get update"; apt-get update || { unhold; exit 1; }
echo "== apt-get upgrade"; apt-get -y $O upgrade || { unhold; exit 2; }
unhold
echo "== проверка конфига sing-box после обновления"
@CHECK@ && echo "конфиг в порядке" || echo "!! конфиг не проходит проверку после обновления системы"
for s in @SVCS@; do systemctl is-active --quiet "$s" && echo "служба $s active" || echo "!! служба $s не работает: $(systemctl is-active $s)"; done
echo "== готово"
[ -f /var/run/reboot-required ] && echo "!! Требуется перезагрузка: $(tr '\n' ' ' < /var/run/reboot-required.pkgs 2>/dev/null)"
exit 0
"""


def job_os_update(job, c, attach=False):
    conf, st, checker, nt = JOBS.bound_ctx()
    rcf = UPG_LOG + ".rc"
    if not attach:
        if not shutil.which("apt-get"):
            jlog(job, "!! apt-get не найден")
            return "error"
        args = check_args(c) or ["true"]
        script = (UPG_SCRIPT.replace("@CHECK@", " ".join(shlex.quote(a) for a in args))
                  .replace("@SVCS@", " ".join(shlex.quote(s) for s in c["services"])))
        os.makedirs(STATE_DIR, exist_ok=True)
        sp = os.path.join(STATE_DIR, "upgrade.sh")
        write_atomic(sp, script, 0o700)
        rm(rcf)
        inner = f"bash {shlex.quote(sp)} > {UPG_LOG} 2>&1; echo $? > {rcf}"
        if shutil.which("systemd-run") and os.path.isdir("/run/systemd/system"):
            run(["systemctl", "reset-failed", UPG_UNIT], 15)
            rc, out = run(["systemd-run", f"--unit={UPG_UNIT}", "--collect", "--quiet", "/bin/bash", "-c", inner], 30)
            if rc:
                jlog(job, f"!! systemd-run: {out}")
                return "error"
        else:
            subprocess.Popen(["/bin/bash", "-c", inner], start_new_session=True, stdin=subprocess.DEVNULL,  # noqa: S603 — локальный upgrade.sh
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        jlog(job, f"Запущено в фоне (служба {UPG_UNIT}, журнал {UPG_LOG}). Перезапуск панели его не прерывает.")
    head = list(job["log"])
    t0 = time.time()
    while time.time() - t0 < 3 * 3600:
        time.sleep(2)
        try:
            lines = open(UPG_LOG, encoding="utf-8", errors="replace").read().splitlines()
        except OSError:
            lines = []
        job["log"] = head + [l[:600] for l in lines[-480:]]
        if os.path.exists(rcf):
            break
        if attach and run(["systemctl", "is-active", UPG_UNIT], 10)[1] not in ("active", "activating"):
            time.sleep(3)
            if not os.path.exists(rcf):
                jlog(job, "!! служба обновления завершилась без кода — смотрите " + UPG_LOG)
                return "error"
    else:
        jlog(job, "!! обновление идёт дольше 3 часов — смотрите " + UPG_LOG)
        return "error"
    try:
        rc = int(open(rcf).read().strip() or 1)
    except (OSError, ValueError):
        rc = 1
    jlog(job, "== обновляю список доступных обновлений")
    checker.check_apt(c, update=False)
    if rc:
        jlog(job, f"!! обновление завершилось с кодом {rc}")
        return "error"
    return "warn" if any(l.startswith("!!") for l in job["log"]) else "ok"


def job_refresh(job, c):
    conf, st, checker, nt = JOBS.bound_ctx()
    jlog(job, "== последняя стабильная версия sing-box")
    checker.check_latest(c)
    lt = st.latest or {}
    jlog(job, f"{lt.get('ver', '—')}" + (f"; ошибка: {lt['err']}" if lt.get("err") else ""))
    jlog(job, "== обновления Linux (apt-get update)")
    checker.check_apt(c)
    a = st.apt or {}
    jlog(job, "apt не найден" if a.get("noapt") else f"всего {a.get('total', 0)}, безопасности {a.get('sec', 0)}"
         + (f"; {a['err']}" if a.get("err") else ""))
    jlog(job, "== службы, outbound'ы, диск, проверка конфига")
    checker.check_services(c)
    checker.check_clash(c)
    try:
        checker.check_info(c)
    except Exception as e:
        jlog(job, f"!! ошибка проверки состояния: {type(e).__name__}")
        log.exception("ошибка проверки info")
        info = None
    else:
        with st.lock:
            info = copy.deepcopy(st.info) if st.info else None
    ck = (info or {}).get("cfgcheck") if isinstance(info, dict) else None
    if not isinstance(ck, dict):
        jlog(job, "!! состояние системы не получено")
        get_traffic(conf, st, force=True)
        jlog(job, "Готово: информация обновлена частично")
        return "warn"
    jlog(job, "конфиг: " + ("в порядке" if ck.get("ok") else (ck.get("text") or "")[-300:]))
    get_traffic(conf, st, force=True)
    jlog(job, "Готово: информация обновлена")
    return "warn" if (lt.get("err") and not lt.get("ver")) or a.get("err") or ck.get("ok") is False or ck.get("error") else "ok"


def apply_config(job, c, data, what, why=""):
    """Новый конфиг: sing-box check → копия прежнего → установка → перезапуск; не запустился — возврат прежнего."""
    conf = JOBS.bound_ctx()[0]
    p = c["singbox_config"]
    if os.path.isdir(p) or check_args(c, p + ".x") is None:
        jlog(job, "!! конфиг задан каталогом (-C) — изменение отдельного файла не поддерживается")
        return "error"
    cur = read_bytes(p) if os.path.exists(p) else None
    if cur == data:
        jlog(job, f"{what} совпадает с текущим конфигом — ничего не изменено.")
        return "ok"
    warn = False
    try:
        cfg = parse_jsonc(data.decode("utf-8"))
        if not singbox_clash(cfg)[0]:
            jlog(job, "!! в конфиге нет experimental.clash_api.external_controller — outbound'ы не будут проверяться")
            warn = True
    except Exception as e:
        jlog(job, f"предупреждение: файл не разбирается как JSON ({type(e).__name__}) — решает проверка sing-box")
    with SB_LOCK:
        tmp = stage_config(c, data)
        try:
            ok, text, cmd = check_config(c, path=tmp)
            jlog(job, f"== проверка: {cmd}")
            jlog(job, text)
            if not ok:
                jlog(job, f"!! {what} не прошёл проверку — ничего не изменено, sing-box не перезапускался.")
                return "error"
            bk, made = (make_backup(c, why) if cur is not None else (None, False))
            if bk:
                jlog(job, f"копия прежнего конфига: {bk}" + ("" if made else " (такая копия уже была)"))
            install_staged(c, tmp)
            jlog(job, f"установлен: {p}")
        finally:
            rm(tmp)
        jlog(job, "== перезапуск sing-box")
        ok, text = restart_verify(c)
        jlog(job, text)
        if not ok and bk:
            jlog(job, "!! sing-box не запустился с новым конфигом — возвращаю прежний")
            install_staged(c, stage_config(c, read_bytes(bk)))
            ok2, t2 = restart_verify(c)
            jlog(job, "Прежний конфиг возвращён, служба active" if ok2 else "!! и с прежним конфигом: " + t2)
            if made:
                rm(bk)
            return "error"
    if not ok:
        return "error"
    try:
        jlog(job, refresh_users(conf))
    except Exception as e:
        jlog(job, f"список пользователей не обновлён: {e}")
    jlog(job, f"Готово: {what} установлен, sing-box перезапущен")
    return "warn" if warn else "ok"


def job_upload(job, c, data, fname):
    jlog(job, f"файл «{fname}», {len(data)} байт")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        jlog(job, "!! файл не в UTF-8 — это не конфиг sing-box")
        return "error"
    return apply_config(job, c, data, "новый конфиг", "before-upload")


def job_restore(job, c):
    cur = read_bytes(c["singbox_config"]) if os.path.exists(c["singbox_config"]) else None
    bl = [b for b in list_backups(c) if read_bytes(b["path"]) != cur]
    if not bl:
        jlog(job, f"!! в {backup_target(c)[0]} нет копий, отличающихся от текущего конфига")
        return "error"
    b = bl[0]
    jlog(job, f"восстанавливается {b['path']} от {dt.datetime.fromtimestamp(b['mtime']):%d.%m.%Y %H:%M:%S}")
    return apply_config(job, c, read_bytes(b["path"]), "сохранённый конфиг", "before-restore")


# --------------------------------------------------------------------------
# Пользователи VPN
# --------------------------------------------------------------------------

def new_credentials(ib, sample, name, cred):
    """Объект пользователя для inbound: поля как у существующих пользователей, иначе — по типу inbound."""
    t = ib.get("type", "")
    keys = list(sample.keys()) if isinstance(sample, dict) else []
    if not keys:
        keys = {"vless": ["name", "uuid"], "vmess": ["name", "uuid", "alterId"], "tuic": ["name", "uuid", "password"],
                "trojan": ["name", "password"], "hysteria2": ["name", "password"], "shadowsocks": ["name", "password"],
                "naive": ["username", "password"], "http": ["username", "password"], "socks": ["username", "password"],
                "mixed": ["username", "password"], "anytls": ["name", "password"], "hysteria": ["name", "auth_str"]}.get(t, ["name", "password"])
    u = {}
    for k in keys:
        if k in ("name", "username"):
            u[k] = name
        elif k == "uuid":
            u[k] = cred["uuid"]
        elif k in ("password", "auth_str"):
            u[k] = cred["ss"] if (t == "shadowsocks" and str(ib.get("method", "")).startswith("2022-")) else cred["password"]
        else:
            u[k] = sample.get(k)
    return u


def user_link(ib, u, host, port):
    t, tr = ib.get("type", ""), ib.get("transport") or {}
    tt = tr.get("type", "tcp")
    name = urllib.parse.quote(f"{u.get('name') or u.get('username') or ''} · {ib.get('tag', '')}", safe="")
    q = {"security": "tls", "sni": host, "fp": "chrome"}
    if tt == "grpc":
        q.update(type="grpc", serviceName=tr.get("service_name", ""), mode="gun", alpn="h2")
    elif tt == "http":
        q.update(type="http", path=tr.get("path", "/"), host=host, alpn="h2")
        if tr.get("method"):
            q["method"] = tr["method"]
    elif tt in ("ws", "httpupgrade"):
        q.update(type=tt, path=tr.get("path", "/"), host=host)
    else:
        q["type"] = "tcp"
    if t == "vless":
        q["encryption"] = "none"
        if u.get("flow"):
            q["flow"] = u["flow"]
        return f"vless://{u.get('uuid')}@{host}:{port}?{urllib.parse.urlencode(q, safe='/')}#{name}"
    if t == "trojan":
        return f"trojan://{urllib.parse.quote(str(u.get('password')), safe='')}@{host}:{port}?{urllib.parse.urlencode(q, safe='/')}#{name}"
    if t == "vmess":
        v = {"v": "2", "ps": u.get("name", ""), "add": host, "port": str(port), "id": u.get("uuid"), "aid": str(u.get("alterId", 0)),
             "net": "h2" if tt == "http" else tt, "type": "gun" if tt == "grpc" else "none", "host": host,
             "path": tr.get("service_name") if tt == "grpc" else tr.get("path", ""), "tls": "tls", "sni": host}
        return "vmess://" + base64.b64encode(json.dumps(v, ensure_ascii=False).encode()).decode()
    return ""


def link_host(c):
    """Адрес для ссылок: настройка links.host, иначе server_name блока nginx, который проксирует на порт inbound'а."""
    return (c["links"].get("host") or "").strip()


def nginx_host_for_port(port):
    try:
        for _f, text in nginx_conf_files():
            m = mask_nginx(text)
            for s, e in server_blocks(m):
                b = m[s:e]
                if re.search(r"(grpc_pass|proxy_pass)\s+(grpcs?|https?)://(127\.0\.0\.1|localhost|\[::1\]):%d\b" % port, b):
                    names = " ".join(re.findall(r"\bserver_name\s+([^;]+);", b)).split()
                    names = [n for n in names if DOMAIN_RE.match(n)]
                    if names:
                        return names[0]
    except Exception as e:
        log.debug("nginx_host_for_port: %s", e)
    return ""


def vpn_users(c):
    """Пользователи управляемых inbound'ов: [{name, inbounds: {tag: user}}], inbound'ы, ссылки."""
    sb = read_singbox(c["singbox_config"])
    ibs = [ib for ib in sb.get("inbounds") or [] if ib.get("tag") in c["managed_inbounds"]]
    host = link_host(c)
    users, idx, info = [], {}, []
    for ib in ibs:
        h = host or nginx_host_for_port(int(ib.get("listen_port") or 0)) or c["domain"]
        info.append({"tag": ib["tag"], "type": ib.get("type", ""), "transport": (ib.get("transport") or {}).get("type", "tcp"),
                     "port": ib.get("listen_port"), "host": h, "count": len(ib.get("users") or [])})
        for u in ib.get("users") or []:
            nm = (u.get("name") or u.get("username") or "") if isinstance(u, dict) else ""
            if not nm:
                continue
            if nm not in idx:
                idx[nm] = {"name": nm, "inbounds": {}}
                users.append(idx[nm])
            idx[nm]["inbounds"][ib["tag"]] = {"cred": u.get("uuid") or u.get("password") or "",
                                              "link": user_link(ib, u, h, c["links"].get("port") or 443) if h else ""}
    try:
        blk = blocked_users(open(c["singbox_config"], encoding="utf-8").read())
    except Exception:
        blk = {}
    for nm, tgs in blk.items():
        tgs = [t for t in tgs if t in c["managed_inbounds"]]
        if not tgs:
            continue
        if nm not in idx:
            idx[nm] = {"name": nm, "inbounds": {}}
            users.append(idx[nm])
        idx[nm]["blocked"] = tgs
    for u in users:
        u.setdefault("blocked", [])
    all_tags = [ib.get("tag") for ib in sb.get("inbounds") or [] if ib.get("tag")]
    return {"users": users, "inbounds": info, "all_tags": all_tags,
            "missing": [t for t in c["managed_inbounds"] if t not in all_tags]}


def job_user_add(job, c, name, tags):
    p = c["singbox_config"]
    text = open(p, encoding="utf-8").read()
    sb = parse_jsonc(text)
    ibs = {ib.get("tag"): ib for ib in sb.get("inbounds") or []}
    cred = {"uuid": str(uuid.uuid4()), "password": secrets.token_urlsafe(18), "ss": base64.b64encode(secrets.token_bytes(16)).decode()}
    edits = []
    for tg in tags:
        ib = ibs.get(tg)
        if not ib:
            jlog(job, f"!! inbound «{tg}» не найден")
            return "error"
        us = ib.get("users") or []
        if tg in blocked_users(text).get(name, []):
            jlog(job, f"!! в «{tg}» пользователь {name} заблокирован — разблокируйте его, а не создавайте заново")
            return "error"
        if any((u.get("name") or u.get("username")) == name for u in us if isinstance(u, dict)):
            jlog(job, f"в «{tg}» пользователь {name} уже есть — пропускаю")
            continue
        u = new_credentials(ib, us[0] if us else {}, name, cred)
        edits.append((tg, "add", u))
        jlog(job, f"«{tg}» ({ib.get('type')}): + {name}")
    if not edits:
        jlog(job, "Изменений нет.")
        return "ok"
    new = users_edit_text(text, edits)
    after = singbox_users(parse_jsonc(new))
    got = {t for u in after if u["name"] == name for t in u["inbounds"]}
    if not {e[0] for e in edits} <= got:
        jlog(job, "!! после правки пользователь не найден в конфиге — изменение отменено")
        return "error"
    res = apply_config(job, c, new.encode("utf-8"), f"конфиг с пользователем {name}", f"before-add-{name}")
    if res != "error":
        jlog(job, f"Пользователь {name} создан. Строки подключения — на странице «Пользователи VPN» (📋 Копировать).")
    return res


USER_OPS = {"del": ("удаление", "без пользователя", "before-del"), "block": ("блокировка", "с заблокированным", "before-block"),
            "unblock": ("разблокировка", "с разблокированным", "before-unblock")}


def job_user_op(job, c, name, tags, op):
    """Удалить / заблокировать (закомментировать) / разблокировать пользователя в выбранных inbound'ах."""
    text = open(c["singbox_config"], encoding="utf-8").read()
    active = {t for u in singbox_users(parse_jsonc(text)) if u["name"] == name for t in u["inbounds"]}
    blocked = set(blocked_users(text).get(name, []))
    edits = []
    for tg in tags:
        if op == "del" and (tg in active or tg in blocked):
            edits.append((tg, op, name))
            jlog(job, f"«{tg}»: − {name}" + (" (был заблокирован)" if tg in blocked and tg not in active else ""))
        elif op == "block" and tg in active:
            edits.append((tg, op, name))
            jlog(job, f"«{tg}»: {name} → закомментирован ({BLOCK_MARK})")
        elif op == "unblock" and tg in blocked and tg not in active:
            edits.append((tg, op, name))
            jlog(job, f"«{tg}»: {name} → раскомментирован")
    if not edits:
        jlog(job, f"У пользователя {name} в выбранных inbound'ах нечего менять ({USER_OPS[op][0]}) — конфиг не изменён.")
        return "ok"
    new = users_edit_text(text, edits)
    act2 = {t for u in singbox_users(parse_jsonc(new)) if u["name"] == name for t in u["inbounds"]}
    blk2 = set(blocked_users(new).get(name, []))
    want = {e[0] for e in edits}
    ok = {"del": not (want & (act2 | blk2)), "block": want <= blk2 and not (want & act2),
          "unblock": want <= act2 and not (want & blk2)}[op]
    if not ok:
        jlog(job, "!! после правки состояние пользователя не то, что ожидалось — изменение отменено")
        return "error"
    what, label, why = USER_OPS[op]
    return apply_config(job, c, new.encode("utf-8"), f"конфиг {label} {name}", f"{why}-{name}")


# --------------------------------------------------------------------------
# nginx: путь /monitor на домене панели
# --------------------------------------------------------------------------

def mask_nginx(text):
    return re.sub(r"#[^\n]*", lambda m: " " * len(m.group(0)), text)


def server_blocks(masked):
    """[(начало, конец)] блоков server { } в тексте с замаскированными комментариями."""
    out = []
    for m in re.finditer(r"(?<![\w$])server\s*\{", masked):
        depth, i = 1, m.end()
        while i < len(masked) and depth:
            depth += {"{": 1, "}": -1}.get(masked[i], 0)
            i += 1
        out.append((m.start(), i))
    return out


def nginx_conf_files():
    """[(путь, текст)] всех файлов конфигурации nginx (из nginx -T; без nginx — conf.d и sites-enabled)."""
    rc, out = run(["nginx", "-T"], 30)
    files = re.findall(r"^# configuration file (.+):$", out, re.M) if rc == 0 else []
    if not files:
        files = ["/etc/nginx/nginx.conf"] + sorted(glob.glob("/etc/nginx/conf.d/*.conf")) + sorted(glob.glob("/etc/nginx/sites-enabled/*"))
    res = []
    for f in dict.fromkeys(files):
        try:
            res.append((f, open(f, encoding="utf-8", errors="replace").read()))
        except OSError:
            pass
    return res


def ngx_snippet(c):
    bp, port = c["base_path"] or "/monitor", c["listen"].rpartition(":")[2]
    return f"""{NGX_MARK}: путь {bp}/ → 127.0.0.1:{port}. Файл создаёт панель — правки будут перезаписаны.
location = {bp} {{
    absolute_redirect off;
    return 301 {bp}/;
}}
location ~ ^{re.escape(bp)}/login/?$ {{
    limit_req zone={ZONE_NAME} burst=5 nodelay;
    limit_req_status 429;
    include {NGX_SNIPPET[:-5]}-proxy.conf;
}}
location {bp}/ {{
    client_max_body_size 4m;
    include {NGX_SNIPPET[:-5]}-proxy.conf;
}}
"""


def ngx_proxy(c):
    port = c["listen"].rpartition(":")[2]
    return f"""{NGX_MARK}: общие параметры прокси панели
proxy_pass http://127.0.0.1:{port};
proxy_http_version 1.1;
proxy_set_header Connection "";
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto https;
proxy_read_timeout 300s;
proxy_buffering off;
"""


NGX_ZONE_TEXT = f"{NGX_MARK}: лимит попыток входа в панель (уровень http)\nlimit_req_zone $binary_remote_addr zone={ZONE_NAME}:1m rate=10r/m;\n"


def set_domain(log_fn, c, domain):
    """Настроить nginx: https://domain{base_path}/ → панель. Блок домена есть — в него добавляется include (с пометкой);
    нет — создаётся свой server с сертификатом Let's Encrypt (certbot dns-cloudflare). Прежний домен отключается.
    Все изменённые файлы сохраняются, nginx -t; ошибка — всё возвращается. → (ok, текст)"""
    domain = domain.strip().lower().rstrip(".")
    if not DOMAIN_RE.match(domain):
        return False, "неверное имя домена"
    if not shutil.which("nginx"):
        return False, "nginx не установлен"
    files = nginx_conf_files()
    inc_line = f"    include {NGX_SNIPPET};  {NGX_MARK}"
    plan = {}                       # путь → новый текст (None — удалить)
    # 1. снять include со всех блоков (прежний домен) и свой server
    for f, text in files:
        if NGX_SNIPPET in text and f not in (NGX_SITE,):
            new = re.sub(r"[ \t]*include\s+" + re.escape(NGX_SNIPPET) + r"\s*;[^\n]*\n?", "", text)
            if new != text:
                plan[f] = new
    if os.path.exists(NGX_SITE):
        plan[NGX_SITE] = None
    # 2. блок нужного домена (кроме нашего файла)
    target = None
    listen_tpl, realip = "", False
    for f, text in files:
        if f == NGX_SITE:
            continue
        text_now = plan.get(f, text)
        m = mask_nginx(text_now)
        for s, e in server_blocks(m):
            b = m[s:e]
            names = " ".join(re.findall(r"\bserver_name\s+([^;]+);", b)).split()
            ls = re.findall(r"\blisten\s+([^;]+);", b)
            ssl_ls = [l for l in ls if re.search(r"\bssl\b", l)]
            if ssl_ls and not listen_tpl and re.search(r"ssl_certificate\s", b):
                pp = [l for l in ssl_ls if "proxy_protocol" in l]
                listen_tpl = (pp or ssl_ls)[0]
                realip = bool(pp)
            if domain in names and ssl_ls and target is None:
                target = (f, s, e)
    if target:
        f, s, e = target
        text = plan.get(f, dict(files)[f])
        end = text.rfind("}", s, e)
        plan[f] = text[:end].rstrip() + "\n" + inc_line + "\n" + text[end:]
        log_fn(f"блок server {domain} найден в {f} — добавляю include")
    else:
        log_fn(f"блока server для {domain} с ssl нет — создаю {NGX_SITE}")
        live = f"/etc/letsencrypt/live/{domain}"
        if not os.path.exists(live + "/fullchain.pem"):
            ini = next((p for p in ("/etc/letsencrypt/cloudflare.ini", "/root/.secrets/cloudflare.ini") if os.path.exists(p)), "")
            if not shutil.which("certbot") or not ini:
                return False, (f"нет сертификата {live} и нет certbot с учётными данными Cloudflare. Выпустите сертификат "
                               f"(certbot certonly … -d {domain}) и повторите, либо укажите домен, у которого уже есть блок server в nginx")
            log_fn(f"== certbot: сертификат для {domain} (DNS Cloudflare)")
            rc, out = run(["certbot", "certonly", "--non-interactive", "--agree-tos", "--dns-cloudflare",
                           "--dns-cloudflare-credentials", ini, "--dns-cloudflare-propagation-seconds", "30",
                           "--keep-until-expiring", "--register-unsafely-without-email", "-d", domain], 600)
            log_fn(out[-1500:])
            if rc or not os.path.exists(live + "/fullchain.pem"):
                return False, "certbot не выпустил сертификат"
        lst = re.sub(r"\b(default_server|reuseport|http2|deferred)\b", "", listen_tpl or "443 ssl")
        lst = re.sub(r"\s+", " ", lst).strip()
        plan[NGX_SITE] = (f"{NGX_MARK}: https://{domain}{c['base_path']}/ — файл создаёт панель\nserver {{\n"
                          f"    listen {lst};\n    server_name {domain};\n"
                          f"    ssl_certificate     {live}/fullchain.pem;\n    ssl_certificate_key {live}/privkey.pem;\n"
                          f"    ssl_protocols TLSv1.2 TLSv1.3;\n" +
                          ("    set_real_ip_from 127.0.0.1;\n    real_ip_header proxy_protocol;\n" if realip else "") +
                          f"    server_tokens off;\n    add_header Strict-Transport-Security \"max-age=31536000\" always;\n"
                          f"    location = / {{\n        absolute_redirect off;\n        return 302 {c['base_path'] or ''}/;\n    }}\n{inc_line}\n}}\n")
    plan[NGX_SNIPPET] = ngx_snippet(c)
    plan[NGX_SNIPPET[:-5] + "-proxy.conf"] = ngx_proxy(c)
    plan[NGX_ZONE] = NGX_ZONE_TEXT
    # 3. применение с откатом
    saved = {}
    for f in plan:
        saved[f] = read_bytes(f) if os.path.exists(f) else None
    bdir = os.path.join(STATE_DIR, "nginx-backup", dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    for f, b in saved.items():
        if b is not None:
            write_atomic(os.path.join(bdir, f.strip("/").replace("/", "__")), b, 0o600)
    try:
        for f, t in plan.items():
            if t is None:
                rm(f)
            else:
                os.makedirs(os.path.dirname(f), exist_ok=True)
                write_atomic(f, t, 0o644)
        rc, out = run(["nginx", "-t"], 30)
        log_fn("== nginx -t\n" + out)
        if rc:
            raise RuntimeError("nginx -t: " + (out.splitlines() or ["ошибка"])[-1])
        rc, out = run(["systemctl", "reload", "nginx"], 60)
        if rc:
            raise RuntimeError("reload nginx: " + out[-300:])
    except Exception as e:
        for f, b in saved.items():
            if b is None:
                rm(f)
            else:
                write_atomic(f, b, 0o644)
        run(["systemctl", "reload", "nginx"], 60)
        return False, f"{e} — файлы nginx возвращены (копии: {bdir})"
    return True, f"панель: https://{domain}{c['base_path']}/ (копии прежних файлов nginx: {bdir})"


def refresh_nginx(log_fn, c):
    """Переписать только файлы панели (snippet, proxy, лимит входа) — после обновления панели. nginx -t, ошибка — откат."""
    if not c["nginx_managed"]:
        return ensure_upload_location(log_fn, c)
    if not c["domain"] or not os.path.exists(NGX_SNIPPET):
        return True, "домен панели не настроен — файлы nginx не трогаю"
    plan = {NGX_SNIPPET: ngx_snippet(c), NGX_SNIPPET[:-5] + "-proxy.conf": ngx_proxy(c), NGX_ZONE: NGX_ZONE_TEXT}
    saved = {f: (read_bytes(f) if os.path.exists(f) else None) for f in plan}
    if all(saved[f] == t.encode() for f, t in plan.items()):
        return True, "файлы nginx панели актуальны"
    for f, t in plan.items():
        write_atomic(f, t, 0o644)
    rc, out = run(["nginx", "-t"], 30)
    if rc == 0:
        rc, out = run(["systemctl", "reload", "nginx"], 60)
        if rc == 0:
            return True, "файлы nginx панели обновлены (" + ", ".join(plan) + ")"
    for f, b in saved.items():
        if b is None:
            rm(f)
        else:
            write_atomic(f, b, 0o644)
    run(["systemctl", "reload", "nginx"], 60)
    log_fn(out)
    return False, "nginx -t не прошёл — файлы панели возвращены"


def ensure_upload_location(log_fn, c):
    """Блок nginx домена настроен вручную (m10): адрес входа и сам блок не меняются; добавляется только include с
    location {base}/api/config (client_max_body_size 4m — в блоке m10 стоит 64k, а конфиг sing-box до 2 МБ).
    Копии файлов, nginx -t, ошибка — откат."""
    port = c["listen"].rpartition(":")[2]
    snippet = (f"{NGX_MARK}: загрузка конфига sing-box в панель (до 2 МБ). Файл создаёт панель; остальное в блоке "
               f"{c['domain']} настроено вручную и не меняется.\nlocation = {c['base_path']}/api/config {{\n"
               f"    client_max_body_size 4m;\n    proxy_pass http://127.0.0.1:{port};\n    proxy_read_timeout 120s;\n}}\n")
    files = nginx_conf_files()
    target = None
    for f, text in files:
        m = mask_nginx(text)
        for s_, e in server_blocks(m):
            if c["domain"] in " ".join(re.findall(r"\bserver_name\s+([^;]+);", m[s_:e])).split():
                target = (f, text, s_, e)
                break
        if target:
            break
    if not target:
        return False, f"в nginx нет блока server для {c['domain']} — загрузка конфига больше 64 КБ работать не будет"
    f, text, s_, e = target
    blk = mask_nginx(text)[s_:e]
    if "proxy_protocol" in " ".join(re.findall(r"\blisten\s+([^;]+);", blk)) and not re.search(r"\breal_ip_header\b", blk):
        # listen ... proxy_protocol без real_ip: $remote_addr = 127.0.0.1, лимит входа общий на всех — добавляем на уровень server
        snippet = (f"{NGX_MARK}: настоящий IP клиента из proxy_protocol (для лимита и блокировки входа)\n"
                   "set_real_ip_from 127.0.0.1;\nreal_ip_header proxy_protocol;\n" + snippet)
    elif os.path.exists(NGX_SNIPPET) and "real_ip_header" in read_bytes(NGX_SNIPPET).decode(errors="replace"):
        rest = blk.replace(f"include {NGX_SNIPPET};", "")
        if not re.search(r"\breal_ip_header\b", rest):
            snippet = (f"{NGX_MARK}: настоящий IP клиента из proxy_protocol (для лимита и блокировки входа)\n"
                       "set_real_ip_from 127.0.0.1;\nreal_ip_header proxy_protocol;\n" + snippet)
    plan = {NGX_SNIPPET: snippet}
    if NGX_SNIPPET not in text[s_:e]:
        end = text.rfind("}", s_, e)
        plan[f] = text[:end].rstrip() + f"\n    include {NGX_SNIPPET};  {NGX_MARK}\n" + text[end:]
    saved = {p: (read_bytes(p) if os.path.exists(p) else None) for p in plan}
    if all(saved[p] == t.encode() for p, t in plan.items()):
        return True, "файлы nginx панели актуальны"
    bdir = os.path.join(STATE_DIR, "nginx-backup", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(bdir, mode=0o700, exist_ok=True)
    for p, b in saved.items():
        if b is not None:
            write_atomic(os.path.join(bdir, p.strip("/").replace("/", "__")), b, 0o600)
    for p, t in plan.items():
        write_atomic(p, t, 0o644)
    rc, out = run(["nginx", "-t"], 30)
    if rc == 0:
        rc, out = run(["systemctl", "reload", "nginx"], 60)
        if rc == 0:
            return True, (f"nginx: в блок {c['domain']} ({f}) добавлен include {NGX_SNIPPET} (загрузка конфига до 2 МБ); "
                          "адрес входа не изменился" if f in plan else f"обновлён {NGX_SNIPPET}")
    for p, b in saved.items():
        if b is None:
            rm(p)
        else:
            write_atomic(p, b, 0o644)
    run(["systemctl", "reload", "nginx"], 60)
    log_fn(out)
    return False, "nginx -t не прошёл — файлы nginx возвращены"


def job_domain(job, c, domain):
    conf = JOBS.bound_ctx()[0]
    ok, msg = set_domain(lambda t: jlog(job, t), c, domain)
    jlog(job, ("Готово: " if ok else "!! ") + msg)
    if ok:
        def upd(x):
            x["domain"] = domain.strip().lower().rstrip(".")
        conf.update(upd)
        try:
            ip = socket.gethostbyname(domain)
            jlog(job, f"DNS: {domain} → {ip}")
        except OSError:
            jlog(job, f"!! DNS: {domain} не разрешается — проверьте A-запись")
            return "warn"
    return ok


ACTIONS = {"restart": ("Перезапуск sing-box", job_restart), "sb_update": ("Обновление sing-box", job_sb_update),
           "os_update": ("Обновление Linux", job_os_update), "refresh": ("Обновление информации", job_refresh),
           "restore": ("Восстановление предыдущей конфигурации", job_restore)}


# --------------------------------------------------------------------------
# Сессии
# --------------------------------------------------------------------------

class Sessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.s, self.fails = {}, {}

    def new(self, role, login, hours):
        sid = secrets.token_urlsafe(32)
        with self.lock:
            now = time.time()
            for k in [k for k, v in self.s.items() if v["exp"] <= now]:
                del self.s[k]
            self.s[sid] = {"role": role, "login": login, "csrf": secrets.token_urlsafe(24), "exp": now + hours * 3600, "flash": []}
        return sid

    def get(self, sid):
        with self.lock:
            s = self.s.get(sid or "")
            if s and s["exp"] > time.time():
                return s
            self.s.pop(sid or "", None)
            return None

    def drop(self, sid):
        with self.lock:
            self.s.pop(sid or "", None)

    def drop_login(self, role, login, except_sid=None):
        with self.lock:
            for k in [k for k, v in self.s.items() if v["role"] == role and v["login"] == login and k != except_sid]:
                del self.s[k]

    def drop_role(self, role, except_sid=None):
        with self.lock:
            for k in [k for k, v in self.s.items() if v["role"] == role and k != except_sid]:
                del self.s[k]

    def blocked(self, ip):
        with self.lock:
            lst = [t for t in self.fails.get(ip, []) if t > time.time() - 900]
            self.fails[ip] = lst
            return len(lst) >= 8

    def failed(self, ip):
        with self.lock:
            self.fails.setdefault(ip, []).append(time.time())
            if len(self.fails) > 5000:
                self.fails.clear()
            return len(self.fails[ip])

    def ok(self, ip):
        with self.lock:
            self.fails.pop(ip, None)


# --------------------------------------------------------------------------
# Веб: страницы
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# i18n (ru / en)
# --------------------------------------------------------------------------
LANGS = ("ru", "en")
LANG_COOKIE = "sbp_lang" if PANEL else "sbm_lang"
_I18N_CACHE = None


def load_i18n():
    global _I18N_CACHE
    if _I18N_CACHE is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "i18n.json")
        try:
            _I18N_CACHE = json.load(open(path, encoding="utf-8"))
        except Exception:
            _I18N_CACHE = {"ru": {}, "en": {}}
    return _I18N_CACHE


def tr(lang, key, **kw):
    data = load_i18n()
    s = (data.get(lang) or {}).get(key)
    if s is None:
        s = (data.get("ru") or {}).get(key, key)
    if kw:
        try:
            s = s.format(**kw)
        except Exception:  # noqa: S110 — битый плейсхолдер i18n: оставляем сырую строку
            pass
    return s


def parse_lang(handler):
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(handler.path).query)
    if qs.get("lang") and qs["lang"][0] in LANGS:
        return qs["lang"][0]
    raw = handler.headers.get("Cookie") or ""
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k == LANG_COOKIE and v in LANGS:
            return v
    try:
        p = os.path.join(os.path.dirname(CONF_PATH), "ui_lang")
        v = open(p, encoding="utf-8").read().strip()
        if v in LANGS:
            return v
    except Exception as e:
        log.debug("ui_lang: %s", e)
    return "ru"


def lang_cookie(lang):
    return f"{LANG_COOKIE}={lang}; Path=/; Max-Age=31536000; SameSite=Lax"


E = lambda s: html.escape(str(s), quote=True)
FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' "
           "height='32' rx='8' fill='%2314b8a6'/%3E%3Cpath d='M9 17l5 5 9-11' stroke='white' stroke-width='3.5' "
           "fill='none' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")


def page(bp, title, body, sess=None, wide=False, active="", lang="ru"):
    nav = ""
    lang_sw = (
        f'<nav class="lang" aria-label="Language">'
        f'<a class="tab{" cur" if lang == "ru" else ""}" href="{bp}/?lang=ru">RU</a>'
        f'<a class="tab{" cur" if lang == "en" else ""}" href="{bp}/?lang=en">EN</a></nav>'
    )
    if sess:
        links = [("", tr(lang, "nav.overview")),
                 ] + ([("/vpnusers", tr(lang, "nav.vpn")), ("/settings", tr(lang, "nav.settings"))] if sess["role"] == "admin"
                      else [("/account", tr(lang, "nav.password"))])
        tabs = "".join(f'<a class="tab{" cur" if active == p else ""}" href="{bp}{p or "/"}">{E(t)}</a>' for p, t in links)
        role = tr(lang, "role.admin" if sess["role"] == "admin" else "role.user")
        nav = (f'<nav class="tabs">{tabs}</nav>{lang_sw}<div class="who"><span class="role {E(sess["role"])}">{E(role)}</span>'
               f'<span class="who-login">{E(sess["login"])}</span><form method="post" action="{bp}/logout"><input type="hidden" '
               f'name="csrf" value="{E(sess["csrf"])}"><button class="btn ghost small">{E(tr(lang, "nav.logout"))}</button></form></div>')
    else:
        nav = lang_sw
    csrf = E(sess["csrf"]) if sess else ""
    return f"""<!doctype html><html lang="{E(lang)}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="same-origin">
<title>{E(title)}</title><link rel="icon" href="{FAVICON}"><link rel="stylesheet" href="{bp}/static/app.css?v={PANEL_VERSION}">
<script src="{bp}/static/app.js?v={PANEL_VERSION}" defer></script>
</head><body data-base="{E(bp)}" data-csrf="{csrf}" data-role="{E(sess['role']) if sess else ''}" data-lang="{E(lang)}"><header class="top"><a class="brand" href="{bp}/">
<span class="logo"></span>{E(title.split(" — ")[-1])}</a>{nav}</header>
<main class="{'wide' if wide else ''}">{body}</main><footer>{PRODUCT} {PANEL_VERSION}</footer></body></html>"""


def flash_html(sess):
    return "".join(f'<div class="flash {E(k)}">{E(m)}</div>' for k, m in sess.pop("flash_now", []))


def login_body(bp, err="", login="", lang="ru"):
    return f"""<div class="login-wrap"><form class="card login" method="post" action="{bp}/login" autocomplete="on">
<h1>{E(tr(lang, "login.title"))}</h1>{f'<div class="flash bad">{E(err)}</div>' if err else ''}
<label>{E(tr(lang, "login.user"))} <small>{E(tr(lang, "login.user_hint"))}</small><input name="login" value="{E(login)}" autocomplete="username" required autofocus maxlength="40"></label>
<label>{E(tr(lang, "login.password"))}<input name="password" type="password" autocomplete="current-password" required maxlength="128"></label>
<button class="btn primary">{E(tr(lang, "login.submit"))}</button></form></div>"""


def dashboard_body(bp, sess, c, lang="ru"):
    admin = sess["role"] == "admin"
    csrf = E(sess["csrf"])
    T = lambda k, **kw: E(tr(lang, k, **kw))
    warn = ""
    if admin:
        if (c["auth"].get("admin") or {}).get("default"):
            warn += f'<div class="flash warn">{T("dash.warn_admin_pw")} <a href="{bp}/settings">→</a></div>'
        nd = sum(1 for a in c["accounts"].values() if a.get("default"))
        if nd:
            spw = get_start_pw(c)
            warn += (f'<div class="flash warn">{T("dash.warn_start_pw", pw=spw, n=nd, total=len(c["accounts"]))} '
                     f'<a href="{bp}/settings#accounts">→</a></div>')
        if not c["domain"] and c["nginx_managed"]:
            warn += f'<div class="flash warn">{T("dash.warn_domain")} <a href="{bp}/settings#domain">→</a></div>'
    elif (c["accounts"].get(sess["login"]) or {}).get("default"):
        warn += f'<div class="flash warn">{T("dash.warn_user_pw")} <a href="{bp}/account">→</a></div>'
    check_btn = (f'<form method="post" action="{bp}/check" class="inline"><input type="hidden" name="csrf" value="{csrf}">'
                 f'<button class="btn small ghost">{T("dash.check_now")}</button></form>') if admin else ""
    ipreset = (f'<form method="post" action="{bp}/ipmax/reset" class="inline" data-confirm="{T("dash.reset_ipmax_confirm")}">'
               f'<input type="hidden" name="csrf" value="{csrf}"><button class="btn small ghost">{T("dash.reset_ipmax")}</button></form>') if admin else ""
    sb_btns = sys_btns = cfg_card = ""
    if admin:
        sb_btns = (f'<div class="btns"><button class="btn small warn" data-act="restart" data-confirm="{T("dash.restart_confirm")}">{T("dash.restart")}</button>'
                   f'<button class="btn small" data-act="sb_update" id="sbupd" data-confirm="{T("dash.sb_update_confirm")}">{T("dash.sb_update")}</button></div>')
        sys_btns = (f'<div class="btns"><button class="btn small" data-act="os_update" data-confirm="{T("dash.os_update_confirm")}">{T("dash.os_update")}</button>'
                    f'<button class="btn small ghost" data-act="refresh">{T("dash.refresh")}</button></div>')
        cfg_card = f"""<section class="card" id="cfgcard"><div class="card-h"><h2>{T("dash.cfg")}</h2></div>
 <div class="kv-grid" id="cfginfo"><div class="muted">{T("dash.loading")}</div></div>
 <div class="upload"><input type="file" id="cfgfile" accept=".json,application/json,text/plain">
  <button class="btn primary small" id="upbtn">{T("dash.upload")}</button></div>
 <p class="note">{T("dash.cfg_note")}</p>
 <div class="btns"><button class="btn small danger" data-act="restore" id="restorebtn" disabled>{T("dash.restore")}</button></div>
 <p class="note" id="restorenote"></p>
 <details class="sub"><summary>{T("dash.backups")}</summary><div id="backups"></div></details></section>"""
    return f"""{flash_html(sess)}{warn}
<section class="card job" id="job" hidden></section>
<div class="grid">
 <section class="card"><div class="card-h"><h2>{T("dash.services")}</h2><span class="hint" id="svc-hint"></span></div>
  <div id="services" class="svc-list"><div class="muted">{T("dash.loading")}</div></div>
  <div class="kv-grid sbinfo" id="sbinfo"></div>{sb_btns}</section>
 <section class="card"><div class="card-h"><h2>{T("dash.outbounds")} <small>clash_api</small></h2><span class="hint" id="ob-hint"></span></div>
  <div id="outbounds" class="ob-list"><div class="muted">{T("dash.loading")}</div></div></section>
</div>
<section class="card"><div class="card-h"><h2>{T("dash.system")}</h2><span class="hint" id="sys-hint"></span></div>
 <div class="kv-grid" id="sysinfo"><div class="muted">{T("dash.loading")}</div></div><div id="seclist"></div>{sys_btns}</section>
<details class="card problems" id="problems-box"><summary><h2>{T("dash.problems")}</h2><span class="count" id="pcount">…</span>
 <span class="hint grow" id="phint"></span>{check_btn}</summary><div id="problems"></div></details>
<section class="card"><div class="card-h"><h2>{T("dash.traffic")}</h2><span class="hint" id="tr-hint"></span>{ipreset}</div>
 <div class="table-wrap"><table class="traffic"{' data-admin="1"' if admin else ''}><thead><tr><th data-sort="name" class="sort">{T("dash.user")}</th>
 <th data-sort="inb" class="sort">{T("dash.inbound")}</th><th class="num sort" data-sort="conn">{T("dash.conn")}</th>
 <th class="num sort" data-sort="ipnow" id="th-ipnow">{T("dash.ip_now")}</th><th class="num sort" data-sort="ipmax">{T("dash.ip_max")}</th>
 <th class="num sort per" data-sort="day">{T("dash.day")}</th><th class="num sort per" data-sort="week">{T("dash.week")}</th>
 <th class="num sort per" data-sort="month">{T("dash.month")}</th><th class="num sort per" data-sort="year">{T("dash.year")}</th></tr></thead>
 <tbody id="users"><tr><td colspan="9" class="muted">{T("dash.loading")}</td></tr></tbody><tfoot id="utotal"></tfoot></table></div>
 <div class="note" id="tr-note"></div></section>
{cfg_card}"""


def vpnusers_body(bp, sess, c):
    try:
        vu = vpn_users(c)
        err = ""
    except Exception as e:
        vu, err = {"users": [], "inbounds": [], "all_tags": [], "missing": []}, str(e)
    tags = [i["tag"] for i in vu["inbounds"]]
    boxes = "".join(f'<label class="chk"><input type="checkbox" name="ib" value="{E(t)}" checked><span>{E(t)}</span></label>' for t in tags) \
        or '<span class="muted">нет управляемых inbound\'ов</span>'
    ibinfo = "".join(f'<li><b>{E(i["tag"])}</b> — {E(i["type"])}, транспорт {E(i["transport"])}, порт {E(i["port"])}, '
                     f'пользователей {i["count"]}, адрес в ссылках: <code>{E(i["host"] or "не найден")}</code></li>' for i in vu["inbounds"])
    rows = ""
    for u in vu["users"]:
        cells = ""
        for t in tags:
            v = u["inbounds"].get(t)
            if v and v["link"]:
                cells += (f'<td class="c"><button type="button" class="btn small ghost copylink" data-link="{E(v["link"])}" '
                          f'title="{E(v["link"])}">📋 Копировать</button></td>')
            elif v:
                cells += '<td class="c"><span class="pill warn" title="адрес для ссылки не найден — задайте «Адрес в ссылках» в настройках">нет адреса</span></td>'
            elif t in u["blocked"]:
                cells += '<td class="c"><span class="pill bad">⛔ заблокирован</span></td>'
            else:
                cells += '<td class="c muted">—</td>'
        links = [v["link"] for v in u["inbounds"].values() if v["link"]]
        allbox = (f'<details class="links"><summary>строки подключения ({len(links)})</summary>'
                  f'<textarea readonly rows="{max(2, len(links) * 2)}">{E(chr(10).join(links))}</textarea>'
                  f'<button type="button" class="btn small ghost copyall">📋 Копировать все</button></details>') if links else ""
        state = '<span class="pill bad">заблокирован</span>' if u["blocked"] and not u["inbounds"] else (
            f'<span class="pill warn" title="заблокирован в: {E(", ".join(u["blocked"]))}">частично заблокирован</span>' if u["blocked"] else "")
        acts = ""
        if u["inbounds"]:
            acts += f'<button class="btn small warn" data-user-op="user_block" data-name="{E(u["name"])}">⛔ Заблокировать</button>'
        if u["blocked"]:
            acts += f'<button class="btn small" data-user-op="user_unblock" data-name="{E(u["name"])}">✓ Разблокировать</button>'
        acts += f'<button class="btn small danger" data-user-op="user_del" data-name="{E(u["name"])}">Удалить</button>'
        rows += (f'<tr class="{"blocked" if u["blocked"] and not u["inbounds"] else ""}"><td class="uname">{E(u["name"])} {state}{allbox}</td>'
                 f'{cells}<td class="acts">{acts}</td></tr>')
    if not rows:
        rows = f'<tr><td colspan="{len(tags) + 2}" class="muted">нет пользователей</td></tr>'
    ths = "".join(f"<th class='c'>{E(t)}</th>" for t in tags)
    miss = (f'<div class="flash warn">Нет в конфиге sing-box: {E(", ".join(vu["missing"]))} — выберите inbound\'ы в '
            f'<a href="{bp}/settings#inbounds">настройках</a>.</div>') if vu["missing"] else ""
    return f"""{flash_html(sess)}{f'<div class="flash bad">Конфиг sing-box не читается: {E(err)}</div>' if err else ''}{miss}
<section class="card job" id="job" hidden></section>
<section class="card"><div class="card-h"><h2>Новый пользователь</h2></div>
 <form id="useradd" class="useradd" autocomplete="off"><label>Имя <small>латиница, цифры, . _ @ - (до 40)</small>
  <input name="name" required maxlength="40" pattern="[A-Za-z0-9._@\\-]+"></label>
  <div class="chk-row">{boxes}</div>
  <button class="btn primary">Создать</button></form>
 <p class="note">Для каждого inbound'а создаётся пользователь с теми же полями, что у существующих (vless — новый UUID, один на все
  выбранные inbound'ы). Перед изменением — копия конфига в <code>{E(backup_target(c)[0])}</code>, затем sing-box check, установка и
  перезапуск sing-box (подключения оборвутся на несколько секунд); не запустился — прежний конфиг вернётся. Комментарии в конфиге сохраняются.</p>
 <p class="note"><b>Заблокировать</b> — запись пользователя закомментируется в конфиге строками <code>{E(BLOCK_MARK)}</code> (sing-box её не
  видит, ключ перестаёт работать, ничего не удаляется); <b>Разблокировать</b> — раскомментирует её как была. <b>Удалить</b> — убирает запись
  совсем, в том числе заблокированную. Перед каждым изменением — копия конфига.</p></section>
<section class="card"><div class="card-h"><h2>Пользователи VPN</h2><span class="hint">{len(vu["users"])}</span></div>
 <div class="table-wrap"><table class="plain vpn"><thead><tr><th>Имя</th>{ths}<th></th></tr></thead><tbody>{rows}</tbody></table></div>
 <ul class="note iblist">{ibinfo}</ul>
 <p class="note">«📋 Копировать» — полная строка подключения для этого inbound'а: вставьте в клиент (v2rayN, v2rayNG, Hiddify, NekoBox,
  Streisand…) через «Импорт из буфера обмена». Строки собраны из настроек inbound'а и nginx (адрес — блок server, который проксирует на порт inbound'а, или
  «Адрес в ссылках» в настройках). Проверьте первую ссылку в клиенте.</p></section>"""


def account_body(bp, sess, c):
    a = c["accounts"].get(sess["login"]) or {}
    return f"""{flash_html(sess)}
<div class="login-wrap"><form class="card login" method="post" action="{bp}/account" autocomplete="off">
<h1>Смена пароля</h1>
<p class="note">Учётная запись: <b>{E(sess["login"])}</b> — пользователь VPN. {'Сейчас стартовый пароль — смените его.' if a.get('default') else ''}</p>
<input type="hidden" name="csrf" value="{E(sess['csrf'])}">
<input type="text" name="username" value="{E(sess['login'])}" autocomplete="username" hidden>
<label>Текущий пароль<input name="cur" type="password" autocomplete="current-password" required maxlength="128"></label>
<label>Новый пароль <small>не короче {MIN_PW['user']} символов, не {E(get_start_pw(c))}</small><input name="pw1" type="password" autocomplete="new-password" required maxlength="128"></label>
<label>Новый пароль ещё раз<input name="pw2" type="password" autocomplete="new-password" required maxlength="128"></label>
<button class="btn primary">Сменить пароль</button></form></div>"""


def accounts_card(bp, c, csrf):
    active = {u["name"] for u in c["users"]}
    rows = ""
    for n in sorted(c["accounts"], key=str.lower):
        a = c["accounts"][n]
        st = ('<span class="pill bad">заблокирован — вход запрещён</span>' if n not in active else
              ('<span class="pill warn">стартовый пароль</span>' if a.get("default") else '<span class="pill ok">пароль сменён</span>'))
        same = ' <small class="muted">(совпадает с логином администратора — см. INSTALL.md)</small>' if n == c["auth"]["admin"]["login"] else ""
        rows += (f'<tr><td>{E(n)}{same}</td><td>{st}</td><td class="acts"><form method="post" action="{bp}/settings/accreset" class="inline" '
                 f'data-confirm="Сбросить пароль {E(n)} на стартовый {E(get_start_pw(c))}?"><input type="hidden" name="csrf" value="{csrf}">'
                 f'<input type="hidden" name="name" value="{E(n)}"><button class="btn small ghost">↺ Сбросить пароль</button></form></td></tr>')
    rows = rows or '<tr><td colspan="3" class="muted">нет — список берётся из пользователей sing-box</td></tr>'
    return f"""<details class="card" id="accounts" open><summary><h2>Пользователи панели</h2></summary>
 <p class="note">Учётные записи создаются из пользователей sing-box: новый пользователь VPN — новая учётная запись со стартовым
  паролем <code>{E(get_start_pw(c))}</code>, удалённый — запись удаляется, заблокированный — вход в панель запрещён. Логин — имя
  пользователя VPN. Пользователь видит в таблице трафика только себя и может сменить пароль («🔑 Пароль»).</p>
 <div class="table-wrap"><table class="plain"><thead><tr><th>Логин</th><th>Состояние</th><th></th></tr></thead><tbody>{rows}</tbody></table></div></details>"""


def domain_card(c):
    dom = c["domain"]
    listen_host = (c.get("listen") or "").rsplit(":", 1)[0]
    standalone = listen_host in ("0.0.0.0", "::", "") or listen_host.startswith("0.0.0.0")  # noqa: S104 — сравнение listen, не bind
    if not c["nginx_managed"]:
        if standalone or not dom:
            port = (c.get("listen") or "").rsplit(":", 1)[-1]
            return (f'<details class="card" id="domain" open><summary><h2>Адрес входа</h2></summary><p class="note">Автономный режим: '
                    f'панель слушает <code>{E(c.get("listen") or "")}</code>, без nginx. '
                    f'Откройте <code>http://&lt;IP-сервера&gt;:{E(port)}{E(c["base_path"])}/</code> '
                    f'из сети, куда разрешён доступ (firewall/UFW). Вход — формой панели.</p></details>')
        return (f'<details class="card" id="domain" open><summary><h2>Адрес входа</h2></summary><p class="note"><a href="https://{E(dom)}{E(c["base_path"])}/">'
                f'https://{E(dom)}{E(c["base_path"])}/</a> — блок nginx для этого домена настроен вручную, панель его не меняет '
                f'(добавлен только <code>include {E(NGX_SNIPPET)}</code> для загрузки конфига до 2 МБ).</p></details>')
    return f"""<details class="card" id="domain" open><summary><h2>Домен панели</h2></summary>
 <p class="note">Сейчас: {f'<a href="https://{E(dom)}{E(c["base_path"])}/">https://{E(dom)}{E(c["base_path"])}/</a>' if dom else '<b>не задан</b>'}.
  Панель открывается по пути <code>{E(c['base_path'])}/</code>. Если в nginx уже есть блок server этого домена (с сертификатом) — в него
  добавляется <code>include {E(NGX_SNIPPET)}</code>; если нет — создаётся свой блок и сертификат Let's Encrypt (certbot, DNS Cloudflare).
  Прежний домен отключается. Все файлы nginx сохраняются, затем nginx -t; при ошибке — всё возвращается.</p>
 <div class="domrow"><input id="domain-in" value="{E(dom)}" placeholder="panel.example.com" maxlength="253">
  <button type="button" class="btn primary small" id="domain-btn">Применить домен</button></div></details>"""


def settings_body(bp, sess, c, clash_list, ckr):
    csrf = E(sess["csrf"])
    aa, cc, tc, tg = c["auth"].get("admin", {}), c["clash"], c["traffic"], c["telegram"]
    mon = cc.get("monitor")
    known = {x["name"]: x["type"] for x in clash_list}
    for n in mon or []:
        known.setdefault(n, "нет в clash_api")
    ob_html = ('<div class="chk-grid">' + "".join(
        f'<label class="chk"><input type="checkbox" name="mon" value="{E(n)}"{" checked" if (mon is None or n in mon) else ""}>'
        f'<span>{E(n)}</span><small>{E(t)}</small></label>' for n, t in sorted(known.items(), key=lambda kv: kv[0].lower())) + "</div>"
               if known else '<div class="muted">Список пуст: clash_api ещё не опрошен. Нажмите «Обновить список».</div>')
    try:
        all_tags = [(ib.get("tag"), ib.get("type")) for ib in read_singbox(c["singbox_config"]).get("inbounds") or [] if ib.get("tag")]
    except Exception:
        all_tags = []
    for t in c["managed_inbounds"]:
        if t not in [x[0] for x in all_tags]:
            all_tags.append((t, "нет в конфиге"))
    ib_html = "".join(f'<label class="chk"><input type="checkbox" name="mib" value="{E(t)}"{" checked" if t in c["managed_inbounds"] else ""}>'
                      f'<span>{E(t)}</span><small>{E(ty)}</small></label>' for t, ty in all_tags)
    ev_html = "".join(f'<label class="chk"><input type="checkbox" name="ev_{k}"{" checked" if (tg.get("events") or {}).get(k, True) else ""}>'
                      f'<span>{E(v)}</span></label>' for k, v in EVENTS_RU.items())
    dir_opts = "".join(f'<option value="{k}"{" selected" if tc["direction"] == k else ""}>{E(v)}</option>' for k, v in DIR_RU.items())
    iv = c["intervals"]
    auto_url, _ = ckr.clash_endpoint({**c, "clash": {**cc, "url": "", "secret": ""}})
    dom_card = domain_card(c)
    return f"""{flash_html(sess)}
<div class="page-h"><h1>Настройки</h1></div>
<section class="card job" id="job" hidden></section>
<form id="f-obs" method="post" action="{bp}/settings/outbounds"><input type="hidden" name="csrf" value="{csrf}"></form>
<form id="f-tgtest" method="post" action="{bp}/settings/tgtest"><input type="hidden" name="csrf" value="{csrf}"></form>
<form id="f-tgchats" method="post" action="{bp}/settings/tgchats"><input type="hidden" name="csrf" value="{csrf}"></form>

{dom_card}

{accounts_card(bp, c, csrf)}

<form method="post" action="{bp}/settings" class="settings" autocomplete="off">
<input type="hidden" name="csrf" value="{csrf}">
<details class="card" open><summary><h2>Администратор</h2></summary>
 <p class="note">Постоянная запись, не зависит от пользователей sing-box. Пароль: пустое поле — не менять; после смены другие сеансы
  администратора завершаются.</p>
 <div class="row2">
   <label>Логин<input name="admin_login" value="{E(aa.get('login', ''))}" required maxlength="32" pattern="[A-Za-z0-9._@\\-]+"></label>
   <label>Новый пароль<input name="admin_pw" type="password" autocomplete="new-password" maxlength="128" placeholder="{'по умолчанию — смените' if aa.get('default') else 'задан'}"></label>
 </div>
 <label class="mt">Стартовый пароль пользователей панели <small>для новых учёток из sing-box; пусто — не менять</small>
  <input name="start_password" type="password" autocomplete="new-password" maxlength="128" placeholder="задан при установке"></label>
</details>

<details class="card" id="telegram" open><summary><h2>Уведомления в Telegram</h2></summary>
 <div class="card-h"><span></span>
 <button type="submit" class="btn small ghost" form="f-tgchats" title="Показать чаты, которые писали боту (getUpdates)">🔎 Найти chat_id</button>
 <button type="submit" class="btn small ghost" form="f-tgtest" title="Отправить пробное сообщение с сохранёнными настройками">✉ Проверить</button></div>
 <p class="note">Как создать бота и узнать chat_id — TELEGRAM.md. Коротко: @BotFather → /newbot → токен сюда → «Сохранить» →
  напишите боту (в группе — <code>/start@имя_бота</code>) → «🔎 Найти chat_id» → впишите id → «Сохранить» → «✉ Проверить».</p>
 <label class="chk"><input type="checkbox" name="tg_enabled"{' checked' if tg.get('enabled') else ''}><span>Отправлять уведомления</span></label>
 <div class="row2 mt">
  <label>Токен бота <small>{'задан' if tg.get('token') else 'не задан'}; пусто — не менять, «-» — очистить</small>
   <input name="tg_token" type="password" autocomplete="new-password" maxlength="100" placeholder="123456:ABC…"></label>
  <label>chat_id <small>личный чат, группа (-100…) или канал</small><input name="tg_chat" value="{E(tg.get('chat_id', ''))}" maxlength="40"></label>
  <label>Тема группы (message_thread_id) <small>необязательно</small><input name="tg_thread" value="{E(tg.get('thread_id', ''))}" maxlength="12"></label>
 </div>
 <div class="chk-grid">{ev_html}</div>
 <p class="note">Сообщения за 3 с склеиваются в одно; при недоступности Telegram повтор до 30 мин. «Проверить» — после сохранения.</p></details>

<details class="card" id="inbounds" open><summary><h2>Пользователи VPN: inbound'ы</h2></summary>
 <p class="note">В каких inbound'ах создавать и удалять пользователей на странице «Пользователи VPN».</p>
 <div class="chk-grid">{ib_html or '<span class="muted">конфиг sing-box не читается</span>'}</div>
 <div class="row2 mt">
  <label>Адрес в ссылках <small>пусто — из nginx (блок, проксирующий на порт inbound'а)</small><input name="link_host" value="{E(c['links'].get('host', ''))}" maxlength="253"></label>
  <label>Порт в ссылках<input name="link_port" type="number" min="1" max="65535" value="{E(c['links'].get('port', 443))}"></label>
  <label>Папка копий конфига<input name="backup_dir" value="{E(c['backup'].get('dir', ''))}" placeholder="/root/sing-box-backup" maxlength="200"></label>
  <label>Сколько копий хранить<input name="backup_keep" type="number" min="1" max="500" value="{E(c['backup'].get('keep', 30))}"></label>
 </div></details>

<details class="card" open><summary><h2>Интервалы</h2></summary>
 <div class="row3">
  <label>Службы ({E(', '.join(c['services']))}), с<input name="int_services" type="number" min="10" max="86400" value="{iv['services']}"></label>
  <label>Outbound'ы (clash_api), с<input name="int_clash" type="number" min="10" max="86400" value="{iv['clash']}"></label>
  <label>Диск, ОС, версия sing-box, проверка конфига, с<input name="int_info" type="number" min="60" max="86400" value="{iv['info']}"></label>
  <label>Обновления Linux (apt-get update), ч<input name="int_apt" type="number" min="1" max="168" value="{iv['apt_hours']}"></label>
  <label>Новая версия sing-box, ч<input name="int_latest" type="number" min="1" max="168" value="{iv['latest_hours']}"></label>
  <label>Трафик в таблице, с<input name="int_traffic" type="number" min="5" max="3600" value="{tc['cache_sec']}"></label>
 </div></details>

<details class="card" id="outbounds" open><summary><h2>Outbounds для мониторинга</h2></summary>
 <div class="card-h"><span></span>
 <button type="submit" class="btn small ghost" form="f-obs">↻ Обновить список</button></div>
 <div class="radio-row"><label class="chk"><input type="radio" name="mon_mode" value="all"{' checked' if mon is None else ''}><span>Все из clash_api</span></label>
  <label class="chk"><input type="radio" name="mon_mode" value="sel"{'' if mon is None else ' checked'}><span>Только отмеченные</span></label></div>
 {ob_html}</details>

<details class="card"><summary><h2>Дополнительно</h2></summary>
 <div class="row2">
  <label>Заголовок панели<input name="title" value="{E(c['title'])}" maxlength="60"></label>
  <label>Трафик в таблице<select name="direction">{dir_opts}</select></label>
  <label>Конфиг sing-box<input name="singbox_config" value="{E(c['singbox_config'])}" maxlength="200"></label>
  <label>Проверка конфига <small>{{config}} — путь</small><input name="precheck_cmd" value="{E(c['precheck_cmd'])}" maxlength="200"></label>
  <label>Порог места на диске, %<input name="disk_limit" type="number" min="50" max="99" value="{c['disk_limit']}"></label>
  <label>Адрес clash_api <small>пусто — из конфига: {E(auto_url or 'не найден')}</small><input name="clash_url" value="{E(cc.get('url') or '')}" maxlength="200"></label>
  <label>Secret clash_api <small>{'задан' if cc.get('secret') else 'пусто — из конфига'}; «-» — очистить</small><input name="clash_secret" type="password" autocomplete="new-password" maxlength="200"></label>
  <label>Адрес проверки outbound'ов<input name="test_url" value="{E(cc['test_url'])}" maxlength="300"></label>
  <label>Таймаут проверки, мс<input name="timeout_ms" type="number" min="1000" max="30000" value="{cc['timeout_ms']}"></label>
  <label>Неудач подряд до «проблемы»<input name="fail_threshold" type="number" min="1" max="10" value="{cc['fail_threshold']}"></label>
  <label>Адрес sb-traffic /api/users<input name="traffic_url" value="{E(tc['url'])}" maxlength="200"></label>
  <label>Токен sb-traffic <small>{'задан' if tc.get('token') else 'не задан'}; «-» — очистить</small><input name="traffic_token" type="password" autocomplete="new-password" maxlength="200"></label>
 </div></details>
<div class="actions"><button class="btn primary">Сохранить</button><a class="btn ghost" href="{bp}/">Отмена</a></div>
</form>"""


# --------------------------------------------------------------------------
# Веб: обработчик
# --------------------------------------------------------------------------

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
SEC_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
    "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=()",
}
COOKIE = "sbp_sid" if PANEL else "sbm_sid"


def num(x):
    """Число из чужих данных (sb-traffic): не число — 0."""
    try:
        return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0
    except (ValueError, OverflowError):
        return 0


def build_status(conf, st, sess):
    c = conf.get()
    tr = get_traffic(conf, st)
    direction = c["traffic"]["direction"]
    tdata = tr.get("data") or {}
    tdata = tdata if isinstance(tdata, dict) else {}
    by_user = {u.get("user"): u for u in (tdata.get("users") or []) if isinstance(u, dict)}
    ip_ok = isinstance(tdata, dict) and tdata.get("ip_hold_sec") is not None
    users, totals = [], {p: 0 for p in ("day", "week", "month", "year")}
    admin = sess["role"] == "admin"
    for u in (c["users"] if admin else [u for u in c["users"] if u["name"] == sess["login"]]):
        t = by_user.get(u["name"]) or {}
        row = {"name": u["name"], "inbounds": u.get("inbounds", []), "connections": num(t.get("connections")),
               "last_seen": num(t.get("last_seen")) or None, "ips_now": num(t.get("ips_now")), "ips_max": num(t.get("ips_max")),
               "ips_max_at": num(t.get("ips_max_at")) or None}
        for p in totals:
            tp = t.get(p)
            v = num((tp if isinstance(tp, dict) else {}).get(direction))
            row[p] = v
            totals[p] += v
        users.append(row)
    admin = sess["role"] == "admin"
    with st.lock:
        services = [st.services.get(n) or {"name": n, "active": "unknown", "ok": None, "checked": 0} for n in c["services"]]
        obs = sorted(st.outbounds.values(), key=lambda o: o["name"].lower())
        problems = sorted(({"key": k, **v} for k, v in st.problems.items()), key=lambda p: p["since"])
        resolved = list(st.resolved[:10])
        clash = {k: st.clash.get(k) for k in ("ok", "error", "checked")}
        info = copy.deepcopy(st.info) or {}
        state_error = st.state_error or ""
        state_dir_p = copy.deepcopy(st.problems.get("state_dir"))
    lt = st.latest or {}
    cur = info.get("sbver", "")
    vk_cur, vk_lt = ver_key(cur), ver_key(lt.get("ver"))
    out = {
        "version": PANEL_VERSION, "title": c["title"], "now": int(time.time()), "role": sess["role"],
        "services": services, "services_interval": c["intervals"]["services"],
        "clash": {**clash, "interval": c["intervals"]["clash"]}, "outbounds": obs, "problems": problems, "resolved": resolved,
        "info": info, "info_interval": c["intervals"]["info"], "apt": st.apt or {}, "apt_hours": c["intervals"]["apt_hours"],
        "latest": lt, "sb_newer": bool(lt.get("ver") and vk_cur is not None and vk_lt is not None and vk_lt > vk_cur),
        "traffic": {"ok": tr.get("ok"), "error": tr.get("error"), "direction": direction, "direction_ru": DIR_RU[direction], "refresh": c["traffic"]["cache_sec"],
                    "periods": tdata.get("periods") or {}, "users": users, "totals": totals, "updated": int(tr.get("ts") or 0),
                    "users_updated": c["users_updated"],
                    "ip": {"ok": ip_ok, "hold": tdata.get("ip_hold_sec") if ip_ok else None, "gap": tdata.get("ip_gap_sec") if ip_ok else None}},
    }
    if not admin:
        out["info"].pop("cfgcheck", None)
        out["info"].pop("config", None)
        out["info"].pop("state_error", None)
    else:
        if state_error:
            out["info"]["state_error"] = state_error
        elif state_dir_p:
            out["info"]["state_error"] = state_dir_p.get("msg") or state_dir_problem_msg()
        out["job"] = JOBS.get()
        bl = list_backups(c)
        try:
            curb = read_bytes(c["singbox_config"])
        except OSError:
            curb = None
        nxt = next((b for b in bl if read_bytes(b["path"]) != curb), None)
        out["backups"] = {"dir": backup_target(c)[0], "keep": c["backup"].get("keep"), "count": len(bl),
                          "items": [{k: b[k] for k in ("name", "size", "mtime")} for b in bl[:10]],
                          "next": {k: nxt[k] for k in ("name", "mtime")} if nxt else None}
    return out


def make_handler(conf, st, sessions, checker, nt):
    class H(BaseHTTPRequestHandler):
        server_version = PRODUCT
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *a):
            log.debug("%s %s", self.client_ip(), format % a)

        @property
        def bp(self):
            return conf.get()["base_path"]

        def client_ip(self):
            peer = self.client_address[0]
            if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                xr = (self.headers.get("X-Real-IP") or "").strip()
                if xr:
                    return xr
            return peer

        def send(self, code, body, ctype="text/html; charset=utf-8", headers=None):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in {**SEC_HEADERS, "Cache-Control": "no-store", **(headers or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def jsend(self, code, obj):
            self.send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

        def redirect(self, to, cookie=None):
            h = {"Location": self.bp + to}
            if cookie:
                h["Set-Cookie"] = cookie
            self.send(303, "", "text/plain", h)

        def cookie_sid(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE:
                    return v
            return None

        def session(self):
            sid = self.cookie_sid()
            s = sessions.get(sid)
            if s and s["role"] == "user":
                c = conf.get()
                if s["login"] not in c["accounts"] or s["login"] not in {u["name"] for u in c["users"]}:
                    sessions.drop(sid)          # пользователь удалён или заблокирован в sing-box
                    return None
            return s

        def set_cookie(self, sid, max_age):
            # Secure только по HTTPS (nginx с X-Forwarded-Proto). В автономном режиме (HTTP на 0.0.0.0) Secure ломает вход.
            bits = [f"{COOKIE}={sid}", f"Path={self.bp or ''}/", f"Max-Age={max_age}", "HttpOnly", "SameSite=Strict"]
            proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            if proto == "https":
                bits.append("Secure")
            return "; ".join(bits)

        def body(self, limit=65536):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > limit:
                return None
            return self.rfile.read(n) if n else b""

        def origin_ok(self):
            o = self.headers.get("Origin")
            if not o or o == "null":
                return o is None
            host = (self.headers.get("Host") or "").lower()
            host = host[1:].split("]")[0] if host.startswith("[") else host.split(":")[0]
            return (urllib.parse.urlparse(o).hostname or "") == host

        def route(self):
            path = urllib.parse.urlparse(self.path).path
            bp = self.bp
            if bp and (path == bp or path.startswith(bp + "/")):
                path = path[len(bp):]
            if self.command == "POST" and len(path) > 1 and path.endswith("/"):
                return "/-"   # POST только по точному адресу: /login/ обходил бы limit_req nginx «location = /login» (m10)
            path = path.rstrip("/") or "/"
            return path

        def check_real_ip(self):
            """Через nginx (есть X-Forwarded-Proto) пришёл X-Real-IP 127.x — nginx за stream не берёт IP из proxy_protocol:
            лимит nginx и блокировка входа становятся общими на всех (из sb-panel 1.2.0)."""
            if not self.headers.get("X-Forwarded-Proto"):
                return
            xr = (self.headers.get("X-Real-IP") or "").strip()
            if xr.startswith("127.") or xr in ("::1", "::ffff:127.0.0.1"):
                st.set_problem("web:realip", "nginx передаёт панели адрес 127.0.0.1 вместо IP клиента — лимит и блокировка входа "
                               "общие для всех. В блок nginx панели добавьте: set_real_ip_from 127.0.0.1; real_ip_header proxy_protocol;", "warn")
            elif xr:
                st.clear_problem("web:realip")

        def flash(self, sess, kind, msg):
            sess.setdefault("flash", []).append((kind, msg))

        def take_flash(self, sess):
            sess["flash_now"], sess["flash"] = sess.get("flash", []), []

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = self.route()
            bp = self.bp
            lang = parse_lang(self)
            try:
                # переключатель языка: /?lang=en → cookie + редирект на /
                q = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(q.query)
                if qs.get("lang") and qs["lang"][0] in LANGS:
                    lang = qs["lang"][0]
                    loc = (bp or "") + (path if path != "/" else "/")
                    self.send_response(302)
                    self.send_header("Location", loc)
                    self.send_header("Set-Cookie", lang_cookie(lang))
                    for k, v in SEC_HEADERS.items():
                        self.send_header(k, v)
                    self.end_headers()
                    return
                if path == "/healthz":
                    return self.send(200, "ok\n", "text/plain")
                if path.startswith("/static/"):
                    return self.static(path[8:])
                c = conf.get()
                self.check_real_ip()
                if path == "/login":
                    if self.session():
                        return self.redirect("/")
                    return self.send(200, page(bp, tr(lang, "login.title") + " — " + c["title"], login_body(bp, lang=lang), lang=lang))
                sess = self.session()
                if not sess:
                    if path.startswith("/api/"):
                        return self.jsend(401, {"error": "auth"})
                    return self.redirect("/login")
                if path == "/":
                    self.take_flash(sess)
                    return self.send(200, page(bp, c["title"], dashboard_body(bp, sess, c, lang), sess, True, "", lang))
                if path == "/api/status":
                    return self.jsend(200, build_status(conf, st, sess))
                if path == "/account":
                    if sess["role"] == "admin":
                        return self.redirect("/settings")
                    self.take_flash(sess)
                    return self.send(200, page(bp, tr(lang, "nav.password") + " — " + c["title"], account_body(bp, sess, c), sess, False, "/account", lang))
                if sess["role"] != "admin":
                    return self.send(403, page(bp, "403", '<div class="card">Forbidden</div>', sess, lang=lang))
                if path == "/api/job":
                    return self.jsend(200, {"job": JOBS.get()})
                if path == "/vpnusers":
                    self.take_flash(sess)
                    return self.send(200, page(bp, tr(lang, "nav.vpn") + " — " + c["title"], vpnusers_body(bp, sess, c), sess, True, "/vpnusers", lang))
                if path == "/settings":
                    self.take_flash(sess)
                    with st.lock:
                        cl = list(st.clash_list)
                    return self.send(200, page(bp, tr(lang, "nav.settings") + " — " + c["title"], settings_body(bp, sess, c, cl, checker), sess, False, "/settings", lang))
                return self.send(404, page(bp, "404", '<div class="card">Not found</div>', sess, lang=lang))
            except Exception:
                log.exception("GET %s", path)
                self.send(500, "internal error\n", "text/plain")

        def static(self, name):
            if name not in ("app.js", "app.css", "i18n.json"):
                return self.send(404, "not found\n", "text/plain")
            try:
                data = read_bytes(os.path.join(STATIC_DIR, name))
            except OSError:
                return self.send(404, "not found\n", "text/plain")
            ctype = ("application/json; charset=utf-8" if name.endswith(".json")
                     else "text/javascript; charset=utf-8" if name.endswith(".js")
                     else "text/css; charset=utf-8")
            self.send(200, data, ctype, {"Cache-Control": "public, max-age=86400"})

        def do_POST(self):
            path = self.route()
            try:
                limit = UPLOAD_MAX if path == "/api/config" else 65536
                raw = self.body(limit)
                if raw is None:
                    self.close_connection = True
                    return self.jsend(413, {"ok": False, "error": f"слишком большой запрос (больше {limit >> 10} КБ)"})
                if not self.origin_ok():
                    return self.send(403, "bad origin\n", "text/plain")
                f = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True) \
                    if (self.headers.get("Content-Type") or "").startswith("application/x-www-form-urlencoded") else {}
                g = lambda k, d="": (f.get(k) or [d])[0]
                self.check_real_ip()
                if path == "/login":
                    return self.login(g("login").strip(), g("password"))
                sess = self.session()
                if not sess:
                    return self.jsend(401, {"ok": False, "error": "нужен вход — обновите страницу"}) if path.startswith("/api/") else self.redirect("/login")
                token = self.headers.get("X-CSRF") if path.startswith("/api/") else g("csrf")
                if not hmac.compare_digest(token or "", sess["csrf"]):
                    return self.send(403, "csrf\n", "text/plain")
                if path == "/logout":
                    sessions.drop(self.cookie_sid())
                    return self.redirect("/login", self.set_cookie("", 0))
                if path == "/account" and sess["role"] == "user":
                    return self.change_own_pw(sess, g("cur"), g("pw1"), g("pw2"))
                if sess["role"] != "admin":
                    return self.send(403, "forbidden\n", "text/plain")
                if conf.get()["auth"]["admin"].get("default") and path != "/settings":
                    msg = "Сначала смените пароль администратора в «Настройках» — пароль по умолчанию совпадает со стартовым паролем пользователей."
                    if path.startswith("/api/"):
                        return self.jsend(403, {"ok": False, "error": msg})
                    self.flash(sess, "bad", msg)
                    return self.redirect("/settings")
                who = f"{sess['login']}, {self.client_ip()}"
                if path == "/api/action":
                    return self.api_action(sess, who, raw)
                if path == "/api/config":
                    if not raw.strip():
                        return self.jsend(400, {"ok": False, "error": "пустой файл"})
                    name = urllib.parse.unquote(self.headers.get("X-Filename", "config.json"))[:120]
                    ok, err = JOBS.start("upload", "Загрузка конфига sing-box", who, job_upload, raw, name)
                    return self.jsend(200 if ok else 409, {"ok": ok, "error": err})
                if path == "/check":
                    checker.trigger()
                    get_traffic(conf, st, force=True)
                    self.flash(sess, "ok", "Проверка запущена — результаты появятся через несколько секунд.")
                    return self.redirect("/")
                if path == "/ipmax/reset":
                    user = g("user").strip()
                    if user and user not in {u["name"] for u in conf.get()["users"]}:
                        self.flash(sess, "bad", f"Пользователя «{user}» нет в списке.")
                        return self.redirect("/")
                    try:
                        self.flash(sess, "ok", ipmax_reset(conf, st, user))
                    except Exception as e:
                        self.flash(sess, "bad", f"Не удалось сбросить максимум IP: {e}")
                    return self.redirect("/")
                if path == "/settings":
                    return self.save_settings(sess, f)
                if path == "/settings/outbounds":
                    try:
                        url, _, lst = checker.fetch_clash_list(conf.get())
                        with st.lock:
                            st.clash_list = lst
                        self.flash(sess, "ok", f"clash_api {url}: outbound'ов — {len(lst)}.")
                        checker.trigger("clash")
                    except Exception as e:
                        self.flash(sess, "bad", "clash_api недоступен: " + (str(e) if isinstance(e, RuntimeError) else http_err(e)))
                    return self.redirect("/settings#outbounds")
                if path == "/settings/accreset":
                    name = g("name").strip()
                    if name not in conf.get()["accounts"]:
                        self.flash(sess, "bad", f"Учётной записи «{name}» нет.")
                        return self.redirect("/settings#accounts")
                    h = hash_pw(get_start_pw(conf.get()))

                    def upd(x):
                        x["accounts"][name].update(hash=h, default=True)
                    conf.update(upd)
                    sessions.drop_login("user", name)
                    log.info("пароль %s сброшен на стартовый (%s)", name, sess["login"])
                    self.flash(sess, "ok", f"Пароль «{name}» сброшен на стартовый; его сеансы завершены.")
                    return self.redirect("/settings#accounts")
                if path == "/settings/tgchats":
                    try:
                        self.flash(sess, "ok", tg_find_chats(conf.get()["telegram"]))
                    except Exception as e:
                        self.flash(sess, "bad", f"Telegram: {http_err(e)}")
                    return self.redirect("/settings#telegram")
                if path == "/settings/tgtest":
                    try:
                        nt.send_now(f"[{conf.get()['title']}]\n✉ Проверка уведомлений {PRODUCT} ({sess['login']})")
                        self.flash(sess, "ok", "Пробное сообщение отправлено — проверьте Telegram.")
                    except Exception as e:
                        self.flash(sess, "bad", f"Telegram: {http_err(e)}")
                    return self.redirect("/settings#telegram")
                return self.send(404, "not found\n", "text/plain")
            except Exception:
                log.exception("POST %s", path)
                self.send(500, "internal error\n", "text/plain")

        def api_action(self, sess, who, raw):
            try:
                d = json.loads(raw.decode() or "{}")
            except ValueError:
                d = {}
            if not isinstance(d, dict):
                d = {}
            if not isinstance(d.get("inbounds"), list):
                d["inbounds"] = []
            a = d.get("action")
            c = conf.get()
            if a in ACTIONS:
                ok, err = JOBS.start(a, ACTIONS[a][0], who, ACTIONS[a][1])
            elif a in ("user_add", "user_del", "user_block", "user_unblock"):
                name = str(d.get("name") or "").strip()
                tags = [t for t in (d.get("inbounds") or []) if t in c["managed_inbounds"]]
                if not VPN_NAME_RE.match(name):
                    return self.jsend(400, {"ok": False, "error": "имя: 1–40 символов, латиница, цифры, . _ @ -"})
                if not tags:
                    return self.jsend(400, {"ok": False, "error": "не выбран ни один inbound"})
                if a == "user_add":
                    ok, err = JOBS.start(a, f"Создание пользователя {name}", who, job_user_add, name, tags)
                else:
                    op = a[5:]
                    ok, err = JOBS.start(a, f"{USER_OPS[op][0].capitalize()} пользователя {name}", who, job_user_op, name, tags, op)
            elif a == "domain":
                if not c["nginx_managed"]:
                    return self.jsend(403, {"ok": False, "error": "адрес входа этой панели настроен в nginx вручную и из панели не меняется"})
                dom = str(d.get("domain") or "").strip().lower().rstrip(".")
                if not DOMAIN_RE.match(dom):
                    return self.jsend(400, {"ok": False, "error": "неверное имя домена"})
                ok, err = JOBS.start(a, f"Домен панели {dom}", who, job_domain, dom)
            else:
                return self.jsend(400, {"ok": False, "error": "неизвестное действие"})
            return self.jsend(200 if ok else 409, {"ok": ok, "error": err})

        def login(self, login, pw):
            ip, c, bp = self.client_ip(), conf.get(), self.bp
            if sessions.blocked(ip):
                lang = parse_lang(self)
                return self.send(429, page(bp, tr(lang, "login.title"), login_body(bp, "Too many failed attempts. Wait 15 minutes." if lang == "en" else "Слишком много неудачных попыток. Подождите 15 минут.", login, lang), lang=lang))
            role = None
            adm = c["auth"]["admin"]
            if hmac.compare_digest(login.encode(), (adm.get("login") or "").encode()) and check_pw(pw, adm["hash"]):
                role = "admin"
            else:
                acc = c["accounts"].get(login) if ACC_RE.match(login) else None
                # пароль проверяется всегда — время ответа не выдаёт, есть ли такой логин
                if check_pw(pw, (acc or {}).get("hash") or adm["hash"]) and acc:
                    role = "user"
            if role == "user" and login not in {u["name"] for u in c["users"]}:
                log.warning("вход заблокированного пользователя: %s ip=%s", login, ip)
                lang = parse_lang(self)
                return self.send(403, page(bp, tr(lang, "login.title"), login_body(bp, "Access blocked by administrator." if lang == "en" else "Доступ заблокирован администратором.", login, lang), lang=lang))
            if role is None:
                n = sessions.failed(ip)
                log.warning("неудачный вход: login=%r ip=%s", login[:32], ip)
                if n == 8:
                    nt.notify("logins", f"⛔ 8 неудачных попыток входа с {ip} — адрес заблокирован на 15 минут")
                time.sleep(0.5)
                lang = parse_lang(self)
                return self.send(401, page(bp, tr(lang, "login.title"), login_body(bp, "Invalid username or password." if lang == "en" else "Неверный логин или пароль.", login, lang), lang=lang))
            sessions.ok(ip)
            sid = sessions.new(role, login, c["session_hours"])
            log.info("вход: %s (%s) ip=%s", login, role, ip)
            if role == "admin":
                nt.notify("logins", f"🔑 вход администратора {login} с {ip}")
            return self.redirect("/", self.set_cookie(sid, int(c["session_hours"] * 3600)))

        def change_own_pw(self, sess, cur, pw1, pw2):
            c = conf.get()
            a = c["accounts"].get(sess["login"])
            err = ""
            if not a or not check_pw(cur, a["hash"]):
                err = "Текущий пароль неверный."
            elif pw1 != pw2:
                err = "Новые пароли не совпадают."
            elif len(pw1) < MIN_PW["user"] or pw1 == get_start_pw(c):
                err = f"Новый пароль: не короче {MIN_PW['user']} символов и не стартовый."
            elif pw1 == cur:
                err = "Новый пароль совпадает с текущим."
            if err:
                time.sleep(0.3)
                self.flash(sess, "bad", err)
                return self.redirect("/account")
            h = hash_pw(pw1)

            def upd(x):
                if sess["login"] in x["accounts"]:
                    x["accounts"][sess["login"]].update(hash=h, default=False, changed=int(time.time()))
            conf.update(upd)
            sessions.drop_login("user", sess["login"], except_sid=self.cookie_sid())
            log.info("пользователь %s сменил пароль (ip %s)", sess["login"], self.client_ip())
            self.flash(sess, "ok", "Пароль изменён. Другие ваши сеансы завершены.")
            return self.redirect("/")

        def save_settings(self, sess, f):
            g = lambda k, d="": (f.get(k) or [d])[0].strip()
            c = conf.get()
            errs = []

            def num(k, lo, hi, nm):
                try:
                    v = int(g(k))
                    if lo <= v <= hi:
                        return v
                except ValueError:
                    pass
                errs.append(f"{nm}: целое число от {lo} до {hi}.")
                return None
            al = g("admin_login")
            if not LOGIN_RE.match(al):
                errs.append("Логин администратора: 1–32 символа, латиница, цифры, . _ @ -")
            iv = {"services": num("int_services", 10, 86400, "Интервал служб"), "clash": num("int_clash", 10, 86400, "Интервал clash_api"),
                  "info": num("int_info", 60, 86400, "Интервал системы"), "apt_hours": num("int_apt", 1, 168, "Обновления Linux"),
                  "latest_hours": num("int_latest", 1, 168, "Версия sing-box")}
            int_traffic = num("int_traffic", 5, 3600, "Трафик")
            timeout_ms, thr = num("timeout_ms", 1000, 30000, "Таймаут"), num("fail_threshold", 1, 10, "Порог неудач")
            disk_limit, link_port, keep = num("disk_limit", 50, 99, "Порог диска"), num("link_port", 1, 65535, "Порт в ссылках"), num("backup_keep", 1, 500, "Копий")
            test_url, tr_url, cl_url = g("test_url"), g("traffic_url"), g("clash_url").rstrip("/")
            for nm, v, req in (("Адрес проверки", test_url, True), ("Адрес sb-traffic", tr_url, True), ("Адрес clash_api", cl_url, False)):
                if (v or req) and not re.match(r"^https?://\S+$", v):
                    errs.append(f"{nm}: ожидается http(s)://…")
            if g("direction") not in DIR_RU:
                errs.append("Направление трафика: неизвестное значение.")
            sbc, bdir, lhost = g("singbox_config"), g("backup_dir"), g("link_host").lower()
            if not SBCONF_RE.match(sbc) or "/../" in sbc:
                errs.append("Конфиг sing-box: абсолютный путь к файлу .json.")
            elif sbc != c["singbox_config"]:
                try:
                    x = read_singbox(sbc)
                    if not isinstance(x, dict) or not ("inbounds" in x or "outbounds" in x):
                        raise ValueError
                except Exception:
                    errs.append("Конфиг sing-box: файл не найден или это не конфиг sing-box (нет inbounds/outbounds).")
            if not backup_dir_ok(bdir):
                errs.append("Папка копий: пусто (/root/sing-box-backup) или каталог в " + ", ".join(BACKUP_PREFIXES) + ".")
            if lhost and not (DOMAIN_RE.match(lhost) or re.match(r"^[0-9a-f.:]+$", lhost)):
                errs.append("Адрес в ссылках: домен или IP.")
            pre = re.sub(r"\s+", " ", g("precheck_cmd") or DEFAULTS["precheck_cmd"])
            if not PRECHECK_RE.match(pre):
                errs.append("Проверка конфига: только «sing-box check -c {config}» или «sing-box check -C /каталог».")
            chat, thread = g("tg_chat"), g("tg_thread")
            if chat and not re.match(r"^(-?\d{1,20}|@[A-Za-z0-9_]{5,32})$", chat):
                errs.append("chat_id: число (для групп -100…) или @имя_канала.")
            if thread and not thread.isdigit():
                errs.append("Тема группы: число.")
            tok = g("tg_token")
            if tok and tok != "-" and not re.match(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$", tok):
                errs.append("Токен бота: вида 123456789:AA… (у @BotFather).")
            apw = (f.get("admin_pw") or [""])[0]
            if apw and (len(apw) < MIN_PW["admin"] or apw == get_start_pw(c)):
                errs.append(f"Пароль администратора: не короче {MIN_PW['admin']} символов и не пароль по умолчанию.")
            if c["auth"]["admin"].get("default") and not apw:
                errs.append("Сначала смените пароль администратора: сейчас он по умолчанию (как стартовый пароль пользователей).")
            if "tg_enabled" in f and not ((tok and tok != "-") or (c["telegram"].get("token") and tok != "-")):
                errs.append("Telegram: для включения нужен токен бота.")
            if errs:
                for e in errs:
                    self.flash(sess, "bad", e)
                return self.redirect("/settings")
            changed = set()
            for role, lg, pw in (("admin", al, apw),):
                a = c["auth"].setdefault(role, {})
                if a.get("login") != lg:
                    a["login"] = lg
                    changed.add(role)
                if pw:
                    a.update(hash=hash_pw(pw), default=False)
                    changed.add(role)
            c["intervals"].update(iv)
            c["clash"].update(timeout_ms=timeout_ms, fail_threshold=thr, test_url=test_url, url=cl_url)
            sec = g("clash_secret")
            if sec:
                c["clash"]["secret"] = "" if sec == "-" else sec
            ttok = g("traffic_token")
            if ttok:
                c["traffic"]["token"] = "" if ttok == "-" else ttok
            c["traffic"].update(url=tr_url, direction=g("direction"), cache_sec=int_traffic)
            c.update(singbox_config=sbc, title=g("title") or DEFAULTS["title"], disk_limit=disk_limit, precheck_cmd=pre)
            sp_new = g("start_password")
            if sp_new:
                if len(sp_new) < MIN_PW["user"]:
                    self.flash(sess, "bad", f"Стартовый пароль пользователей: не короче {MIN_PW['user']} символов.")
                    return self.redirect("/settings")
                c["start_password"] = sp_new
            c["clash"]["monitor"] = None if g("mon_mode", "all") == "all" else sorted(set(f.get("mon") or []))
            c["managed_inbounds"] = list(dict.fromkeys(f.get("mib") or []))
            c["links"] = {"host": lhost, "port": link_port}
            c["backup"] = {"dir": bdir, "keep": keep}
            tg = c["telegram"]
            if tok:
                tg["token"] = "" if tok == "-" else tok
            tg.update(enabled="tg_enabled" in f, chat_id=chat, thread_id=thread,
                      events={k: f"ev_{k}" in f for k in EVENTS_RU})
            try:
                conf.save(c)
            except Exception as e:
                self.flash(sess, "bad", f"Не сохранено: {e}")
                return self.redirect("/settings")
            sid = self.cookie_sid()
            for role in changed:
                sessions.drop_role(role, except_sid=sid)
            if "admin" in changed:
                sess["login"] = al
            with st.lock:
                st.traffic["ts"] = 0
            checker.trigger()
            log.info("настройки сохранены (%s)", sess["login"])
            self.flash(sess, "ok", "Настройки сохранены и применены.")
            return self.redirect("/settings")

    return H


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_serve():
    conf = Conf(CONF_PATH)
    if not os.path.exists(CONF_PATH):
        log.error("нет %s — сначала выполните install.sh или: python3 %s init (SBM_ADMIN_PASS, SBM_START_PASSWORD)",
                  CONF_PATH, os.path.basename(__file__))
        return 1
    conf.load()
    c = conf.get()
    nt = Notifier(conf)
    nt.start()
    st = State(nt)
    try:
        log.info(refresh_users(conf))
    except Exception as e:
        log.warning("пользователи из %s: %s", c["singbox_config"], e)
    checker = Checker(conf, st)
    JOBS.ctx = (conf, st, checker, nt)
    checker.start()
    if os.path.exists(UPG_LOG) and not os.path.exists(UPG_LOG + ".rc") and run(["systemctl", "is-active", UPG_UNIT], 10)[1] in ("active", "activating"):
        JOBS.start("os_update", "Обновление Linux (продолжается)", "панель", job_os_update, True)
    host, _, port = c["listen"].rpartition(":")
    srv = ThreadingHTTPServer((host.strip("[]"), int(port)), make_handler(conf, st, Sessions(), checker, nt))
    srv.daemon_threads = True
    srv.handle_error = lambda request, client_address: log.debug("соединение %s: %s", client_address, sys.exc_info()[1])
    log.info("%s %s: http://%s%s/ · конфиг %s · домен %s", PRODUCT, PANEL_VERSION, c["listen"], c["base_path"], CONF_PATH, c["domain"] or "не задан")
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_check():
    try:
        c = Conf(CONF_PATH).load()
    except FileNotFoundError:
        print(f"нет файла {CONF_PATH}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"ошибка конфига {CONF_PATH}: {e}", file=sys.stderr)
        return 1
    print(f"ok: {CONF_PATH} · listen {c['listen']} · путь {c['base_path']} · домен {c['domain'] or '—'}")
    return 0


def cmd_init():
    if os.path.exists(CONF_PATH) and "--force" not in sys.argv:
        print(f"{CONF_PATH} уже есть — не трогаю (--force для пересоздания)")
        return 0
    env = lambda k, d=None: os.environ.get(k) or os.environ.get("SBP" + k[3:]) or d   # SBM_* или SBP_* (install.sh sb-panel)
    # пароли по умолчанию не используются: админ — из SBM_ADMIN_PASS или случайный; стартовый пароль пользователей — обязателен
    apw = env("SBM_ADMIN_PASS") or secrets.token_urlsafe(12)
    spw = (env("SBM_START_PASSWORD") or "").strip()
    if not spw or len(spw) < MIN_PW["user"]:
        print(f"ошибка: задайте SBM_START_PASSWORD (≥{MIN_PW['user']} символов)", file=sys.stderr)
        return 1
    c = new_conf(env("SBM_ADMIN_LOGIN", "admin"), apw)
    c["start_password"] = spw
    shown = {"admin": None if env("SBM_ADMIN_PASS") else apw}
    old = "/etc/sb-panel/config.json"
    if "--from-sb-panel" in sys.argv and os.path.exists(old):
        try:
            o = json.load(open(old, encoding="utf-8"))
            if (o.get("auth") or {}).get("admin"):
                c["auth"] = {"admin": o["auth"]["admin"]}
                shown = {"admin": None}
            for k in ("title", "singbox_config"):
                if o.get(k):
                    c[k] = o[k]
            for k in ("url", "secret", "test_url", "timeout_ms", "fail_threshold", "monitor"):
                if k in (o.get("clash") or {}):
                    c["clash"][k] = o["clash"][k]
            for k in ("url", "token", "direction", "cache_sec"):
                if k in (o.get("traffic") or {}):
                    c["traffic"][k] = o["traffic"][k]
            print(f"перенесены логины и настройки из {old}")
        except Exception as e:
            print(f"не удалось прочитать {old}: {e}")
    for k, e in (("title", "SBM_TITLE"), ("singbox_config", "SBM_SINGBOX_CONFIG"),
                 ("listen", "SBM_LISTEN"), ("domain", "SBM_DOMAIN")):
        if env(e):
            c[k] = env(e)
    if "SBM_BASE_PATH" in os.environ or "SBP_BASE_PATH" in os.environ:
        c["base_path"] = env("SBM_BASE_PATH", "") or ""
    if env("SBM_NGINX_MANAGED") is not None:
        c["nginx_managed"] = str(env("SBM_NGINX_MANAGED")).strip().lower() in ("1", "true", "yes", "y", "on")
    if "SBM_MANAGED_INBOUNDS" in os.environ or "SBP_MANAGED_INBOUNDS" in os.environ:
        raw = (env("SBM_MANAGED_INBOUNDS") or "").strip()
        c["managed_inbounds"] = [x.strip() for x in raw.split(",") if x.strip()] if raw else []
    if env("SBM_LINKS_HOST"):
        c.setdefault("links", DEFAULTS["links"].copy())["host"] = env("SBM_LINKS_HOST")
    links_port = env("SBM_LINKS_PORT")
    if links_port:
        try:
            c.setdefault("links", DEFAULTS["links"].copy())["port"] = int(links_port)
        except ValueError:
            pass
    if env("SBM_BACKUP_DIR"):
        c.setdefault("backup", DEFAULTS["backup"].copy())["dir"] = env("SBM_BACKUP_DIR")
    services = env("SBM_SERVICES")
    if services:
        c["services"] = [x.strip() for x in services.split(",") if x.strip()]
    # access_mode: nginx | standalone (автономно)
    am = (env("SBM_ACCESS_MODE") or "").strip().lower()
    if am in ("standalone", "direct", "auto", "autonomous"):
        c["nginx_managed"] = False
        if not env("SBM_LISTEN"):
            port = (c.get("listen") or "127.0.0.1:8888").rsplit(":", 1)[-1]
            c["listen"] = f"0.0.0.0:{port}"
        if "SBM_BASE_PATH" not in os.environ and "SBP_BASE_PATH" not in os.environ:
            c["base_path"] = ""
        if not env("SBM_SERVICES"):
            c["services"] = ["sing-box"]
    elif am in ("nginx", "proxy"):
        if env("SBM_NGINX_MANAGED") is None:
            c["nginx_managed"] = True
        listen = c.get("listen") or DEFAULTS["listen"]
        if listen.startswith("0.0.0.0:"):
            c["listen"] = "127.0.0.1:" + listen.rsplit(":", 1)[-1]
    errs = validate_conf(deep_merge(DEFAULTS, c))
    if errs:
        print("ошибка: " + "; ".join(errs), file=sys.stderr)
        return 1
    write_json_atomic(CONF_PATH, c)
    print(f"создан {CONF_PATH}")
    print(f"  пользователи панели — из пользователей sing-box при первом запуске, стартовый пароль {get_start_pw(c)}")
    for r in ("admin",):
        if shown[r]:
            print(f"  {ROLE_RU[r].lower()}: логин {c['auth'][r]['login']}  пароль {shown[r]}   ← сохраните, больше не показывается")
    return 0


def cmd_passwd(role):
    """passwd admin — логин/пароль администратора; passwd ИМЯ — пароль пользователя панели (имя пользователя sing-box)."""
    if not role:
        print(f"использование: {os.path.basename(__file__)} passwd admin|ИМЯ_ПОЛЬЗОВАТЕЛЯ", file=sys.stderr)
        return 2
    conf = Conf(CONF_PATH)
    conf.load()
    c = conf.get()
    if role != "admin" and role not in c["accounts"]:
        print(f"нет учётной записи {role} (пользователи панели — из sing-box: {os.path.basename(__file__)} users)", file=sys.stderr)
        return 1
    login = role
    if role == "admin":
        cur = c["auth"]["admin"].get("login", "")
        login = input(f"Логин администратора [{cur}]: ").strip() or cur
        if not LOGIN_RE.match(login):
            print("недопустимый логин", file=sys.stderr)
            return 1
    r = "admin" if role == "admin" else "user"
    pw = getpass.getpass("Новый пароль: ")
    if pw != getpass.getpass("Повторите: ") or len(pw) < MIN_PW[r] or pw == get_start_pw(conf.get()):
        print(f"пароли не совпадают, короче {MIN_PW[r]} символов или стартовый пароль", file=sys.stderr)
        return 1
    if role == "admin":
        c["auth"]["admin"] = {"login": login, "hash": hash_pw(pw), "default": False}
    else:
        c["accounts"][role].update(hash=hash_pw(pw), default=False)
    conf.save(c)
    print("сохранено; перезапустите службу: systemctl restart " + PRODUCT)
    return 0


def cmd_set_domain(domain):
    conf = Conf(CONF_PATH)
    conf.load()
    if not conf.get()["nginx_managed"]:
        print("адрес входа этой панели настроен в nginx вручную (nginx_managed: false) — set-domain не применяется; "
              "для загрузки конфига: nginx-refresh")
        return 1
    ok, msg = set_domain(print, conf.get(), domain)
    print(("ГОТОВО: " if ok else "ОШИБКА: ") + msg)
    if ok:
        def upd(x):
            x["domain"] = domain.strip().lower().rstrip(".")
        conf.update(upd)
        print("перезапустите панель, если она запущена: systemctl restart " + PRODUCT)
    return 0 if ok else 1


def nginx_check(args):
    """nginx-check <файл>... --domain D --port P — блок server панели: listen, proxy_protocol, real_ip, limit_req (из sb-panel)."""
    domain = port = None
    files, it = [], iter(args)
    for a in it:
        if a == "--domain":
            domain = next(it, None)
        elif a == "--port":
            port = next(it, None)
        else:
            files.append(a)
    for f in files:
        try:
            m = mask_nginx(open(f, encoding="utf-8", errors="replace").read())
        except OSError:
            continue
        for s_, e in server_blocks(m):
            b = m[s_:e]
            names = " ".join(re.findall(r"\bserver_name\s+([^;]+);", b)).split()
            by_port = port and re.search(r"proxy_pass\s+http://127\.0\.0\.1:%s\b" % re.escape(port), b)
            if not ((domain and domain in names) or by_port):
                continue
            listens = re.findall(r"\blisten\s+([^;]+);", b)
            print("file=" + f)
            print("listen=" + " | ".join(listens))
            print("proxy_protocol=%d" % any("proxy_protocol" in l for l in listens))
            print("real_ip=%d" % bool(re.search(r"real_ip_header\s+proxy_protocol", b)))
            print("limit_req=%d" % ("limit_req " in b))
            print("proxy_port_ok=%d" % bool(by_port))
            return 0
    print("file=")
    return 1


def main():
    logging.basicConfig(level=logging.DEBUG if os.environ.get("SBM_DEBUG") else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    a = sys.argv[1:]
    if "--version" in a:
        print(PANEL_VERSION)
        return 0
    if "--check" in a:
        return cmd_check()
    cmd = a[0] if a else "serve"
    if cmd == "serve":
        return cmd_serve()
    if cmd == "init":
        return cmd_init()
    if cmd == "passwd":
        return cmd_passwd(a[1] if len(a) > 1 else "")
    if cmd == "set-domain" and len(a) > 1:
        return cmd_set_domain(a[1])
    if cmd == "nginx-check":
        return nginx_check(a[1:])
    if cmd == "nginx-refresh":
        conf = Conf(CONF_PATH)
        conf.load()
        ok, msg = refresh_nginx(print, conf.get())
        print(msg)
        return 0 if ok else 1
    if cmd == "users":
        conf = Conf(CONF_PATH)
        conf.load()
        print(refresh_users(conf))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
