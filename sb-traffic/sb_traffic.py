#!/usr/bin/env python3
"""
sb-traffic — учёт и мониторинг трафика по пользователям sing-box 1.14+.

Работает через штатный API-сервис sing-box (services[].type = "api", gRPC
daemon.StartedService/SubscribeConnections) — пересобирать sing-box и вести
список пользователей не нужно: имя пользователя приходит в каждом соединении.

Трафик копится в SQLite (переживает перезапуски sing-box и самого экспортера) и
отдаётся так:
  /             — веб-таблица по пользователям (автообновление)
  /api/users    — JSON: сутки / неделя / месяц / год / всего, разбивка по outbound,
                  IP-адреса пользователя (сейчас и максимум за всё время)
  /metrics      — Prometheus

IP-адреса: для каждого пользователя считается, со скольких разных IP у него есть
открытые соединения непрерывно не меньше SBT_IP_HOLD секунд (180). Пропуск короче
SBT_IP_GAP секунд (30) непрерывность не прерывает. Наибольшее значение за всё время
хранится в БД с датой; сброс — POST /api/ipmax/reset.

Команды:
  serve    — сборщик + HTTP
  report   — таблица в консоли: сутки / неделя / месяц / год / всё время
  watch    — живой поток соединений из sing-box (для проверки)

Зависимости: pip install grpcio protobuf
"""

import argparse
import collections
import datetime as dt
import html
import ipaddress
import json
import logging
import os
import signal
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import grpc
from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

VERSION = "1.1.0"
log = logging.getLogger("sb-traffic")

# --------------------------------------------------------------------------
# gRPC: подмножество daemon/started_service.proto (sing-box 1.14), без кодогенерации.
# Лишние поля сообщений просто игнорируются при разборе.
# --------------------------------------------------------------------------

PKG = "daemon"
SERVICE = f"/{PKG}.StartedService"
EV_NEW, EV_UPDATE, EV_CLOSED = 0, 1, 2


def _build_messages():
    F = descriptor_pb2.FieldDescriptorProto
    fdp = descriptor_pb2.FileDescriptorProto(name="sbtraffic_daemon.proto", package=PKG, syntax="proto3")
    OPT, REP = F.LABEL_OPTIONAL, F.LABEL_REPEATED

    def msg(name, fields):
        m = fdp.message_type.add(name=name)
        for num, fname, ftype, *rest in fields:
            f = m.field.add(name=fname, number=num, type=ftype, label=rest[0] if rest else OPT)
            if ftype == F.TYPE_MESSAGE:
                f.type_name = f".{PKG}.{rest[1]}"

    S, I64, I32, B, MSG = F.TYPE_STRING, F.TYPE_INT64, F.TYPE_INT32, F.TYPE_BOOL, F.TYPE_MESSAGE
    msg("Empty", [])
    msg("StartedAt", [(1, "startedAt", I64)])
    msg("SubscribeConnectionsRequest", [(1, "interval", I64)])
    msg("Connection", [
        (1, "id", S), (2, "inbound", S), (3, "inboundType", S), (5, "network", S),
        (6, "source", S), (7, "destination", S), (8, "domain", S), (10, "user", S),
        (12, "createdAt", I64), (13, "closedAt", I64),
        (16, "uplinkTotal", I64), (17, "downlinkTotal", I64), (19, "outbound", S),
    ])
    msg("ConnectionEvent", [
        (1, "type", I32),  # enum ConnectionEventType — совместимо по wire-формату
        (2, "id", S), (3, "connection", MSG, OPT, "Connection"),
        (4, "uplinkDelta", I64), (5, "downlinkDelta", I64), (6, "closedAt", I64),
    ])
    msg("ConnectionEvents", [(1, "events", MSG, REP, "ConnectionEvent"), (2, "reset", B)])

    pool = descriptor_pool.DescriptorPool()
    pool.Add(fdp)
    if hasattr(message_factory, "GetMessageClass"):          # protobuf 4.21+
        get_cls = message_factory.GetMessageClass
    else:                                                    # protobuf 3.x (Debian 11/12, Ubuntu 22.04)
        proto = "GetPrototype"
        get_cls = getattr(message_factory.MessageFactory(pool), proto)
    return {d.name: get_cls(d)
            for d in (pool.FindMessageTypeByName(f"{PKG}.{m.name}") for m in fdp.message_type)}


M = _build_messages()
_ser = lambda m: m.SerializeToString()


class APIClient:
    def __init__(self, addr, secret=None):
        self.addr = addr
        self.metadata = (("authorization", f"Bearer {secret}"),) if secret else None
        self.channel = grpc.insecure_channel(addr, options=[
            ("grpc.keepalive_time_ms", 30000), ("grpc.keepalive_timeout_ms", 10000)])
        self._sub = self.channel.unary_stream(
            f"{SERVICE}/SubscribeConnections", request_serializer=_ser,
            response_deserializer=M["ConnectionEvents"].FromString)
        self._started = self.channel.unary_unary(
            f"{SERVICE}/GetStartedAt", request_serializer=_ser,
            response_deserializer=M["StartedAt"].FromString)

    def started_at(self):
        return cast(Any, self._started(M["Empty"](), timeout=5, metadata=self.metadata)).startedAt

    def subscribe(self, interval_s=1.0):
        req = M["SubscribeConnectionsRequest"](interval=int(interval_s * 1e9))  # наносекунды
        return self._sub(req, metadata=self.metadata)


def source_ip(source):
    """'1.2.3.4:5678' / '[2001:db8::1]:443' / '::ffff:1.2.3.4' → IP без порта ('' если не разобрать).
    Для inbound'ов за nginx sing-box (http, grpc) берёт адрес из X-Forwarded-For."""
    s = (source or "").strip()
    if not s:
        return ""
    if s.startswith("["):
        host = s[1:].split("]", 1)[0]
    elif s.count(":") == 1:
        host = s.rsplit(":", 1)[0]
    else:
        host = s                      # IPv6 без порта или уже голый адрес
    host = host.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:                          # IPv6 с портом без скобок: отрезать последний :порт
            ip = ipaddress.ip_address(host.rsplit(":", 1)[0])
        except ValueError:
            return ""
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return str(ip)


# --------------------------------------------------------------------------
# Хранилище
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS totals (
  kind TEXT NOT NULL, name TEXT NOT NULL,
  up INTEGER NOT NULL DEFAULT 0, down INTEGER NOT NULL DEFAULT 0,
  first_seen INTEGER, last_seen INTEGER,
  PRIMARY KEY (kind, name));
CREATE TABLE IF NOT EXISTS daily (
  day TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
  up INTEGER NOT NULL DEFAULT 0, down INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, kind, name));
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ipmax (
  user TEXT PRIMARY KEY, max INTEGER NOT NULL, at INTEGER NOT NULL);
"""


class Store:
    def __init__(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()

    def get_state(self, key, default=None):
        with self.lock:
            r = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def commit(self, deltas, state, now):
        """deltas: {(kind,name): [up,down]}; state пишется в той же транзакции —
        поэтому после падения экспортер продолжает ровно с того места."""
        day = dt.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        ts = int(now)
        with self.lock:
            for (kind, name), (up, down) in deltas.items():
                if not (up or down):
                    continue
                self.db.execute(
                    """INSERT INTO totals(kind,name,up,down,first_seen,last_seen) VALUES(?,?,?,?,?,?)
                       ON CONFLICT(kind,name) DO UPDATE SET up=up+excluded.up, down=down+excluded.down,
                       last_seen=excluded.last_seen""", (kind, name, up, down, ts, ts))
                self.db.execute(
                    """INSERT INTO daily(day,kind,name,up,down) VALUES(?,?,?,?,?)
                       ON CONFLICT(day,kind,name) DO UPDATE SET up=up+excluded.up, down=down+excluded.down""",
                    (day, kind, name, up, down))
            for k, v in state.items():
                self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (k, json.dumps(v)))
            self.db.commit()

    def totals(self, kind="user"):
        with self.lock:
            rows = self.db.execute("SELECT name, up, down, last_seen FROM totals WHERE kind=?", (kind,)).fetchall()
        return {r[0]: {"up": r[1], "down": r[2], "last_seen": r[3]} for r in rows}

    def period(self, kind, day_from, day_to):
        with self.lock:
            rows = self.db.execute(
                "SELECT name, SUM(up), SUM(down) FROM daily WHERE kind=? AND day BETWEEN ? AND ? GROUP BY name",
                (kind, day_from, day_to)).fetchall()
        return {r[0]: {"up": r[1], "down": r[2]} for r in rows}

    def user_outbounds(self, day_from=None, day_to=None):
        """{user: {outbound: {"up","down"}}} за период (или за всё время)."""
        data = self.period(UO, day_from, day_to) if day_from else self.totals(UO)
        out = {}
        for name, v in data.items():
            user, ob = uo_split(name)
            out.setdefault(user, {})[ob] = {"up": v["up"] or 0, "down": v["down"] or 0}
        return out

    def all_totals(self):
        with self.lock:
            return self.db.execute("SELECT kind, name, up, down FROM totals ORDER BY kind, name").fetchall()

    # --- максимум IP-адресов пользователя за всё время ---
    def ipmax(self):
        with self.lock:
            rows = self.db.execute("SELECT user, max, at FROM ipmax").fetchall()
        return {r[0]: {"max": r[1], "at": r[2]} for r in rows}

    def ipmax_update(self, counts, now):
        """counts: {user: n}. Записывает только новые рекорды; возвращает {user: n} записанных."""
        rec = {}
        with self.lock:
            cur = dict(self.db.execute("SELECT user, max FROM ipmax").fetchall())
            for user, n in counts.items():
                if n > 0 and n > cur.get(user, 0):
                    self.db.execute("INSERT OR REPLACE INTO ipmax(user,max,at) VALUES(?,?,?)", (user, n, int(now)))
                    rec[user] = n
            if rec:
                self.db.commit()
        return rec

    def ipmax_reset(self, user=None):
        with self.lock:
            if user:
                n = self.db.execute("DELETE FROM ipmax WHERE user=?", (user,)).rowcount
            else:
                n = self.db.execute("DELETE FROM ipmax").rowcount
            self.db.commit()
        return n


# --------------------------------------------------------------------------
# Сборщик
# --------------------------------------------------------------------------

DONE_KEEP = 20000  # сколько id закрытых соединений помнить (у sing-box в буфере 1000)
UO = "user_outbound"  # пары пользователь × outbound хранятся как name = "user\toutbound"


def uo_key(user, outbound):
    return f"{user}\t{outbound}"


def uo_split(name):
    user, _, outbound = name.partition("\t")
    return user, outbound


class IPTracker:
    """
    Сколько разных IP у пользователя держат открытые соединения непрерывно не меньше hold секунд.
    seen[(user, ip)] = [first, last]: first — начало непрерывного присутствия, last — последний раз,
    когда у пары были открытые соединения. Пропуск не длиннее gap не прерывает непрерывность.
    """

    def __init__(self, hold=180, gap=30):
        self.hold, self.gap = hold, gap
        self.seen = {}
        self.now_counts = {}
        self.ts = 0

    def update(self, pairs, now):
        """pairs: множество (user, ip) с открытыми соединениями сейчас. Возвращает {user: n}."""
        for key in pairs:
            v = self.seen.get(key)
            if v and now - v[1] <= self.gap:
                v[1] = now
            else:
                self.seen[key] = [now, now]
        for key in [k for k, v in self.seen.items() if now - v[1] > self.gap]:
            del self.seen[key]
        counts = collections.Counter(u for (u, _), (first, last) in self.seen.items()
                                     if now - first >= self.hold)
        self.now_counts, self.ts = dict(counts), now
        return self.now_counts

    def reset(self):
        """Связь с sing-box потеряна: что было открыто, неизвестно — непрерывность начинается заново."""
        self.seen.clear()
        self.now_counts = {}


class Collector(threading.Thread):
    """
    Для каждого соединения помним, сколько байт уже учли (open[id] = [user, inbound,
    outbound, up, down, ip]). Снимок при подключении (reset) сравнивается с этим
    состоянием, поэтому ни перезапуск экспортера, ни разрыв потока не дают ни
    двойного счёта, ни потерь (кроме «хвоста» соединений, оборванных рестартом
    самого sing-box, — не больше одного интервала).
    """

    def __init__(self, client, store, interval, flush_every, ip_hold=180, ip_gap=30, ip_tick=10):
        super().__init__(daemon=True)
        self.client, self.store = client, store
        self.interval, self.flush_every = interval, flush_every
        self.open = store.get_state("open", {})
        self.done = collections.OrderedDict((k, 1) for k in store.get_state("done", []))
        self.pending = collections.defaultdict(lambda: [0, 0])
        self.window = collections.defaultdict(lambda: [0, 0])
        self.speed = {}
        self.lock = threading.Lock()
        self.up = False
        self.errors = 0
        self.started_at = None
        self._last_flush = self._win_start = time.time()
        self.ips = IPTracker(ip_hold, ip_gap)
        self.ip_tick = ip_tick
        self._ip_next = 0

    # --- учёт ---
    def _add(self, user, inbound, outbound, up, down):
        up, down = max(up, 0), max(down, 0)
        if not (up or down):
            return
        keys = [("user", user), ("inbound", inbound), ("outbound", outbound)]
        if user:
            keys.append((UO, uo_key(user, outbound or "-")))
        for key in keys:
            if key[1]:
                for bucket in (self.pending, self.window):
                    bucket[key][0] += up
                    bucket[key][1] += down

    def _finish(self, cid):
        self.done[cid] = 1
        self.done.move_to_end(cid)
        while len(self.done) > DONE_KEEP:
            self.done.popitem(last=False)

    @staticmethod
    def _meta(c):
        return [c.user, c.inbound, c.outbound, c.uplinkTotal, c.downlinkTotal, source_ip(c.source)]

    def _account_snapshot_conn(self, c):
        """Соединение из снимка или CLOSED: досчитать до его итоговых байт."""
        base = self.open.get(c.id)
        bu, bd = (base[3], base[4]) if base else (0, 0)
        self._add(c.user, c.inbound, c.outbound, c.uplinkTotal - bu, c.downlinkTotal - bd)

    def handle(self, batch):
        with self.lock:
            if batch.reset:
                seen = set()
                for ev in batch.events:
                    c = ev.connection
                    if not c.id:
                        continue
                    if c.closedAt:
                        if c.id in self.done:
                            continue
                        self._account_snapshot_conn(c)
                        self.open.pop(c.id, None)
                        self._finish(c.id)
                    else:
                        seen.add(c.id)
                        self._account_snapshot_conn(c)
                        self.open[c.id] = self._meta(c)
                lost = [cid for cid in self.open if cid not in seen]
                for cid in lost:  # оборваны перезапуском sing-box, итог неизвестен
                    del self.open[cid]
                    self._finish(cid)
                log.info("снимок: %d активных соединений%s", len(seen),
                         f", {len(lost)} потеряно при перезапуске" if lost else "")
                return
            for ev in batch.events:
                cid = ev.id or ev.connection.id
                if ev.type == EV_NEW:
                    c = ev.connection
                    if cid in self.open or cid in self.done:
                        continue
                    self._add(c.user, c.inbound, c.outbound, c.uplinkTotal, c.downlinkTotal)
                    self.open[cid] = self._meta(c)
                elif ev.type == EV_UPDATE:
                    o = self.open.get(cid)
                    if o:  # без NEW атрибутировать нельзя — досчитаем при CLOSED
                        self._add(o[0], o[1], o[2], ev.uplinkDelta, ev.downlinkDelta)
                        o[3] += max(ev.uplinkDelta, 0)
                        o[4] += max(ev.downlinkDelta, 0)
                elif ev.type == EV_CLOSED:
                    if cid in self.done:
                        continue
                    if ev.HasField("connection") and ev.connection.id:
                        self._account_snapshot_conn(ev.connection)
                    self.open.pop(cid, None)
                    self._finish(cid)

    def maybe_flush(self, force=False):
        now = time.time()
        with self.lock:
            if not force and now - self._last_flush < self.flush_every:
                return
            deltas = {k: list(v) for k, v in self.pending.items()}
            self.pending.clear()
            state = {"open": self.open, "done": list(self.done)}
            el = now - self._win_start
            if el >= 1:
                self.speed = {k: (v[0] / el, v[1] / el) for k, v in self.window.items()}
                self.window.clear()
                self._win_start = now
            self._last_flush = now
            self.store.commit(deltas, state, now)

    def active_by_user(self):
        with self.lock:
            return collections.Counter(o[0] for o in self.open.values() if o[0])

    def ip_pairs(self):
        """(user, ip) открытых соединений; записи без IP (сохранены версией до 1.1) не учитываются."""
        with self.lock:
            return {(o[0], o[5]) for o in self.open.values() if o[0] and len(o) > 5 and o[5]}

    def ip_tick_once(self, now=None):
        now = time.time() if now is None else now
        if not self.up:
            self.ips.reset()
            return
        counts = self.ips.update(self.ip_pairs(), now)
        for user, n in self.store.ipmax_update(counts, now).items():
            log.info("новый максимум IP: %s — %d", user, n)

    # --- цикл ---
    def _ticker(self):
        while True:
            time.sleep(1)
            try:
                self.maybe_flush()
            except Exception:
                log.exception("ошибка записи в БД")
            if time.time() >= self._ip_next:
                self._ip_next = time.time() + self.ip_tick
                try:
                    self.ip_tick_once()
                except Exception:
                    log.exception("ошибка подсчёта IP")

    def run(self):
        threading.Thread(target=self._ticker, daemon=True).start()
        backoff = 1
        while True:
            try:
                self.started_at = self.client.started_at()
                stream = self.client.subscribe(self.interval)
                log.info("подключено к %s", self.client.addr)
                for batch in stream:
                    self.up, backoff = True, 1
                    self.handle(batch)
                log.warning("поток соединений закрыт сервером")
            except grpc.RpcError as e:
                self.errors += 1
                msg = e.details() if hasattr(e, "details") else e
                log.warning("API sing-box %s недоступен: %s %s", self.client.addr, e.code(), msg)
                if e.code() == grpc.StatusCode.UNAUTHENTICATED:
                    backoff = 30
            except Exception:
                self.errors += 1
                log.exception("ошибка обработки потока")
            self.up = False
            self.speed = {}
            self.maybe_flush(force=True)
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)


# --------------------------------------------------------------------------
# Отчёты и HTTP
# --------------------------------------------------------------------------

def human(n):
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024


# Календарные периоды в часовом поясе сервера: сутки (сегодня), неделя (с понедельника),
# месяц (с 1-го числа), год (с 1 января), всё время.
PERIODS = ("day", "week", "month", "year", "total")
PERIOD_RU = {"day": "сутки", "week": "неделя", "month": "месяц", "year": "год", "total": "всё время"}


def period_range(period, anchor=None):
    """(day_from, day_to, подпись) для периода, содержащего дату anchor; для total — (None, None)."""
    d = anchor or dt.date.today()
    if period == "day":
        start, end = d, d
    elif period == "week":
        start = d - dt.timedelta(days=d.weekday())
        end = start + dt.timedelta(days=6)
    elif period == "month":
        start = d.replace(day=1)
        end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    elif period == "year":
        start, end = d.replace(month=1, day=1), d.replace(month=12, day=31)
    else:
        return None, None, "всё время"
    label = {"day": f"сутки {start:%d.%m.%Y}",
             "week": f"неделя {start:%d.%m}–{end:%d.%m.%Y}",
             "month": f"месяц {start:%m.%Y}",
             "year": f"год {start:%Y}"}[period]
    return start.isoformat(), end.isoformat(), label


def _zero():
    return {"up": 0, "down": 0, "sum": 0}


def _val(v):
    up, down = (v or {}).get("up") or 0, (v or {}).get("down") or 0
    return {"up": up, "down": down, "sum": up + down}


def collect_periods(store, anchor=None):
    """{period: ({user: {up,down}}, {user: {outbound: {up,down}}})}"""
    res = {}
    for p in PERIODS:
        f, t, _ = period_range(p, anchor)
        users = store.period("user", f, t) if f else store.totals("user")
        res[p] = (users, store.user_outbounds(f, t))
    return res


def build_report(store, coll=None):
    data = collect_periods(store)
    totals = store.totals("user")
    active = coll.active_by_user() if coll else {}
    speed = dict(coll.speed) if coll else {}
    ips_now = dict(coll.ips.now_counts) if coll else {}
    ipmax = store.ipmax()
    users = []
    for name in sorted(set(totals) | set(active) | set(ipmax)):
        sp = speed.get(("user", name), (0, 0))
        obs = {}
        for p in PERIODS:
            for ob, v in data[p][1].get(name, {}).items():
                obs.setdefault(ob, {q: _zero() for q in PERIODS})[p] = _val(v)
        mx = ipmax.get(name) or {}
        users.append({
            "user": name,
            "connections": active.get(name, 0),
            "ips_now": ips_now.get(name, 0),
            "ips_max": mx.get("max", 0),
            "ips_max_at": mx.get("at"),
            "speed_bps": {"up": round(sp[0]), "down": round(sp[1])},
            **{p: _val(data[p][0].get(name)) for p in PERIODS},
            "outbounds": dict(sorted(obs.items(), key=lambda kv: kv[1]["total"]["sum"], reverse=True)),
            "last_seen": totals.get(name, {}).get("last_seen"),
        })
    users.sort(key=lambda u: (u["connections"] > 0, u["month"]["sum"]), reverse=True)
    return {"generated_at": int(time.time()), "version": VERSION,
            "periods": {p: period_range(p)[2] for p in PERIODS},
            "ip_hold_sec": coll.ips.hold if coll else None, "ip_gap_sec": coll.ips.gap if coll else None,
            "singbox_up": coll.up if coll else None,
            "singbox_started_at": coll.started_at if coll else None, "users": users}


def prometheus(store, coll):
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    out = ["# HELP sing_box_traffic_bytes_total Накопленный трафик (переживает перезапуски).",
           "# TYPE sing_box_traffic_bytes_total counter"]
    pairs = []
    for kind, name, up, down in store.all_totals():
        if kind == UO:
            pairs.append((name, up, down))
            continue
        for direction, v in (("uplink", up), ("downlink", down)):
            out.append(f'sing_box_traffic_bytes_total{{kind="{kind}",name="{esc(name)}",direction="{direction}"}} {v}')
    out += ["# HELP sing_box_user_outbound_traffic_bytes_total Трафик пользователя через каждый outbound.",
            "# TYPE sing_box_user_outbound_traffic_bytes_total counter"]
    for name, up, down in pairs:
        user, ob = uo_split(name)
        for direction, v in (("uplink", up), ("downlink", down)):
            out.append(f'sing_box_user_outbound_traffic_bytes_total{{name="{esc(user)}",outbound="{esc(ob)}",'
                       f'direction="{direction}"}} {v}')

    data = collect_periods(store)
    out += ["# HELP sing_box_user_period_traffic_bytes Трафик пользователя за текущие сутки/неделю/месяц/год.",
            "# TYPE sing_box_user_period_traffic_bytes gauge"]
    for p in PERIODS[:-1]:
        for name, v in sorted(data[p][0].items()):
            for direction, key in (("uplink", "up"), ("downlink", "down")):
                out.append(f'sing_box_user_period_traffic_bytes{{name="{esc(name)}",period="{p}",'
                           f'direction="{direction}"}} {v[key] or 0}')
    out += ["# HELP sing_box_user_outbound_period_traffic_bytes То же с разбивкой по outbound.",
            "# TYPE sing_box_user_outbound_period_traffic_bytes gauge"]
    for p in PERIODS[:-1]:
        for name, obs in sorted(data[p][1].items()):
            for ob, v in sorted(obs.items()):
                for direction, key in (("uplink", "up"), ("downlink", "down")):
                    out.append(f'sing_box_user_outbound_period_traffic_bytes{{name="{esc(name)}",'
                               f'outbound="{esc(ob)}",period="{p}",direction="{direction}"}} {v[key]}')

    out += ["# HELP sing_box_user_connections Активные соединения пользователя.",
            "# TYPE sing_box_user_connections gauge"]
    for name, n in sorted(coll.active_by_user().items()):
        out.append(f'sing_box_user_connections{{name="{esc(name)}"}} {n}')
    out += ["# HELP sing_box_user_ips IP-адреса пользователя с соединениями непрерывно не меньше ip_hold секунд.",
            "# TYPE sing_box_user_ips gauge"]
    for name, n in sorted(coll.ips.now_counts.items()):
        out.append(f'sing_box_user_ips{{name="{esc(name)}"}} {n}')
    out += ["# HELP sing_box_user_ips_max Наибольшее sing_box_user_ips за всё время (до сброса).",
            "# TYPE sing_box_user_ips_max gauge"]
    for name, v in sorted(store.ipmax().items()):
        out.append(f'sing_box_user_ips_max{{name="{esc(name)}"}} {v["max"]}')
    out += ["# HELP sing_box_user_last_seen_timestamp_seconds Последняя активность пользователя.",
            "# TYPE sing_box_user_last_seen_timestamp_seconds gauge"]
    for name, t in store.totals("user").items():
        if t["last_seen"]:
            out.append(f'sing_box_user_last_seen_timestamp_seconds{{name="{esc(name)}"}} {t["last_seen"]}')
    out += ["# HELP sing_box_exporter_up Подключён ли экспортер к API sing-box.",
            "# TYPE sing_box_exporter_up gauge", f"sing_box_exporter_up {1 if coll.up else 0}",
            "# TYPE sing_box_exporter_errors_total counter", f"sing_box_exporter_errors_total {coll.errors}"]
    return "\n".join(out) + "\n"


HTML_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>sing-box: трафик по пользователям</title>
<style>
 body{font:14px/1.4 system-ui,sans-serif;margin:24px;color:#1d1d1f;background:#fafafa}
 h1{font-size:20px;margin:0 0 4px} .sub{color:#666;margin-bottom:12px}
 table{border-collapse:collapse;width:100%;background:#fff;box-shadow:0 1px 2px #0001}
 th,td{padding:8px 10px;border-bottom:1px solid #eee;text-align:right;white-space:nowrap}
 th:first-child,td:first-child{text-align:left} th{background:#f3f3f5;font-weight:600}
 th small{display:block;font-weight:400;color:#888;font-size:11px}
 td.sel,th.sel{background:#eef2fe}
 .on{color:#1a7f37}.off{color:#b42318}.muted{color:#888}.multi{color:#b54708;font-weight:600}
 td.obs{text-align:left;white-space:normal;min-width:220px}
 .chip{display:inline-block;margin:2px 4px 2px 0;padding:1px 8px;border-radius:10px;background:#eef2fe;font-size:12px}
 .chip b{font-weight:600}
 .per{margin-bottom:10px} .per button{margin-right:4px;padding:3px 10px;border:1px solid #ccd;border-radius:6px;background:#fff;cursor:pointer}
 .per button.act{background:#4c7cf3;color:#fff;border-color:#4c7cf3}
 tfoot td{font-weight:600;background:#fafafb}
</style></head><body>
<h1>Трафик по пользователям sing-box</h1>
<div class="sub" id="status">загрузка…</div>
<div class="per">Разбивка по outbound за:
 <button data-p="day">сутки</button><button data-p="week">неделю</button><button data-p="month" class="act">месяц</button><button data-p="year">год</button><button data-p="total">всё время</button></div>
<table><thead><tr id="head"></tr></thead><tbody id="rows"></tbody><tfoot id="foot"></tfoot></table>
<script>
const P=["day","week","month","year","total"], PN={day:"Сутки",week:"Неделя",month:"Месяц",year:"Год",total:"Всего"};
let PER="month";
const h=n=>{n=+n||0;const u=["B","KiB","MiB","GiB","TiB"];let i=0;while(n>=1024&&i<4){n/=1024;i++}return (i?n.toFixed(2):n)+" "+u[i]};
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const ago=(t,c)=>{if(c)return '<span class="on">онлайн</span>';if(!t)return '<span class="muted">—</span>';const s=Date.now()/1000-t;
 if(s<120)return 'только что';if(s<3600)return Math.floor(s/60)+" мин назад";
 if(s<86400)return Math.floor(s/3600)+" ч назад";return new Date(t*1000).toLocaleDateString()};
const cell=v=>`<span title="↑ ${h(v.up)} · ↓ ${h(v.down)}">${v.sum?h(v.sum):'<span class="muted">—</span>'}</span>`;
const ips=u=>`<span class="${u.ips_now>1?'multi':''}">${u.ips_now||'<span class="muted">0</span>'}</span> / <span title="${u.ips_max_at?'зафиксирован '+new Date(u.ips_max_at*1000).toLocaleString():''}">${u.ips_max||'<span class="muted">0</span>'}</span>`;
const obs=u=>Object.entries(u.outbounds).filter(([,v])=>v[PER].sum>0).sort((a,b)=>b[1][PER].sum-a[1][PER].sum)
 .map(([k,v])=>`<span class="chip" title="↑ ${h(v[PER].up)} · ↓ ${h(v[PER].down)}">${esc(k)} <b>${h(v[PER].sum)}</b></span>`).join("")||'<span class="muted">—</span>';
document.querySelectorAll(".per button").forEach(b=>b.onclick=()=>{PER=b.dataset.p;
 document.querySelectorAll(".per button").forEach(x=>x.classList.toggle("act",x===b));load()});
async function load(){
 try{const r=await (await fetch(API)).json(), on=r.users.filter(u=>u.connections).length;
  document.getElementById("status").innerHTML=(r.singbox_up?'<span class="on">● sing-box подключён</span>':'<span class="off">● нет связи с API sing-box</span>')+
   ` · онлайн ${on} из ${r.users.length} · обновлено ${new Date().toLocaleTimeString()}`;
  document.getElementById("head").innerHTML='<th>Пользователь</th><th>Соедин.</th><th>IP сейчас / макс.<small>непрерывно ≥ '+Math.round((r.ip_hold_sec||180)/60)+' мин</small></th><th>Скорость ↑ / ↓</th>'+
   P.map(p=>`<th class="${p===PER?'sel':''}">${PN[p]}<small>${esc(r.periods[p])}</small></th>`).join("")+
   '<th>Активность</th><th style="text-align:left">По outbound · '+PN[PER].toLowerCase()+'</th>';
  document.getElementById("rows").innerHTML=r.users.map(u=>`<tr>
   <td>${esc(u.user)}</td><td>${u.connections||'<span class="muted">0</span>'}</td><td>${ips(u)}</td>
   <td>${h(u.speed_bps.up)}/s · ${h(u.speed_bps.down)}/s</td>
   ${P.map(p=>`<td class="${p===PER?'sel':''}">${cell(u[p])}</td>`).join("")}
   <td>${ago(u.last_seen,u.connections)}</td><td class="obs">${obs(u)}</td></tr>`).join("");
  const sum=p=>r.users.reduce((a,u)=>({up:a.up+u[p].up,down:a.down+u[p].down,sum:a.sum+u[p].sum}),{up:0,down:0,sum:0});
  document.getElementById("foot").innerHTML=`<tr><td>ИТОГО</td><td>${r.users.reduce((a,u)=>a+u.connections,0)}</td><td></td><td></td>`+
   P.map(p=>`<td class="${p===PER?'sel':''}">${cell(sum(p))}</td>`).join("")+'<td></td><td></td></tr>';
 }catch(e){document.getElementById("status").innerHTML='<span class="off">ошибка: '+esc(e)+'</span>'}}
load();setInterval(load,3000);
</script></body></html>"""


def make_handler(store, coll, token):
    class H(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send(self, code, body, ctype):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self, url):
            if not token:
                return True
            q = parse_qs(url.query).get("token", [None])[0]
            return q == token or self.headers.get("Authorization", "") == f"Bearer {token}"

        def do_GET(self):
            url = urlparse(self.path)
            if not self._authorized(url):
                return self._send(401, "unauthorized\n", "text/plain")
            path = url.path.rstrip("/") or "/"
            if path == "/metrics":
                return self._send(200, prometheus(store, coll), "text/plain; version=0.0.4")
            if path == "/api/users":
                return self._send(200, json.dumps(build_report(store, coll), ensure_ascii=False),
                                  "application/json; charset=utf-8")
            if path == "/healthz":
                return self._send(200 if coll.up else 503, "ok\n" if coll.up else "down\n", "text/plain")
            if path == "/":
                api = "api/users" + (f"?token={html.escape(token)}" if token else "")
                return self._send(200, HTML_PAGE.replace("fetch(API)", f'fetch("{api}")'), "text/html; charset=utf-8")
            self._send(404, "not found\n", "text/plain")

        def do_POST(self):
            url = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > 4096:
                return self._send(413, "too large\n", "text/plain")
            raw = self.rfile.read(n) if n else b""
            if not self._authorized(url):
                return self._send(401, "unauthorized\n", "text/plain")
            path = url.path.rstrip("/")
            if path == "/api/ipmax/reset":
                # {"user": "имя"} — сбросить одного; {} или {"user": ""} — всех
                try:
                    body = json.loads(raw.decode("utf-8") or "{}") if raw else {}
                    user = str(body.get("user") or "").strip() if isinstance(body, dict) else ""
                except ValueError:
                    return self._send(400, '{"error":"bad json"}', "application/json")
                cnt = store.ipmax_reset(user or None)
                log.info("сброшен максимум IP: %s (%d записей)", user or "все пользователи", cnt)
                return self._send(200, json.dumps({"ok": True, "user": user, "reset": cnt}, ensure_ascii=False),
                                  "application/json; charset=utf-8")
            self._send(404, "not found\n", "text/plain")
    return H


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_serve(a):
    store = Store(a.db)
    coll = Collector(APIClient(a.api, a.secret), store, a.interval, a.flush,
                     ip_hold=a.ip_hold, ip_gap=a.ip_gap, ip_tick=a.ip_tick)
    coll.start()
    host, _, port = a.listen.rpartition(":")
    srv = ThreadingHTTPServer((host.strip("[]") or "0.0.0.0", int(port)), make_handler(store, coll, a.token))  # noqa: S104 — listen из конфига
    log.info("sb-traffic %s · API sing-box: %s · HTTP: http://%s/ · БД: %s · IP: непрерывно ≥ %d с, пропуск ≤ %d с",
             VERSION, a.api, a.listen, a.db, a.ip_hold, a.ip_gap)

    def _term(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _term)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        coll.maybe_flush(force=True)
    return 0


def _anchor(a):
    return dt.date.fromisoformat(a.date) if a.date else None


def cmd_report_summary(a):
    """Сводка: пользователи × (сутки, неделя, месяц, год, всего)."""
    store = Store(a.db)
    anchor = _anchor(a)
    data = collect_periods(store, anchor)
    pick = {"up": lambda v: v["up"], "down": lambda v: v["down"], "sum": lambda v: v["sum"]}[a.direction]
    users = sorted(data["total"][0], key=lambda u: _val(data["total"][0][u])["sum"], reverse=True)
    if a.json:
        print(json.dumps({u: {p: _val(data[p][0].get(u)) for p in PERIODS} for u in users},
                         ensure_ascii=False, indent=2))
        return 0
    dname = {"up": "↑ upload", "down": "↓ download", "sum": "↑+↓"}[a.direction]
    print(f"Трафик по пользователям ({dname}) на {(anchor or dt.date.today()):%d.%m.%Y}")
    print("  " + " · ".join(period_range(p, anchor)[2] for p in ("week", "month")) + "\n")
    print(f"{'пользователь':<20}" + "".join(f"{PERIOD_RU[p]:>13}" for p in PERIODS))
    tot = {p: 0 for p in PERIODS}
    for u in users:
        row = {p: pick(_val(data[p][0].get(u))) for p in PERIODS}
        for p in PERIODS:
            tot[p] += row[p]
        print(f"{u:<20}" + "".join(f"{human(row[p]) if row[p] else '—':>13}" for p in PERIODS))
    print("-" * (20 + 13 * len(PERIODS)))
    print(f"{'ИТОГО':<20}" + "".join(f"{human(tot[p]):>13}" for p in PERIODS))
    return 0


def cmd_report_by_outbound(a):
    store = Store(a.db)
    d_from, d_to, title = period_range(a.period, _anchor(a))
    data = store.user_outbounds(d_from, d_to)
    pick = {"up": lambda v: v["up"], "down": lambda v: v["down"], "sum": lambda v: v["up"] + v["down"]}[a.direction]
    if a.json:
        print(json.dumps({u: {ob: _val(v) for ob, v in obs.items()} for u, obs in data.items()},
                         ensure_ascii=False, indent=2))
        return 0
    ob_tot = collections.Counter()
    for obs in data.values():
        for ob, v in obs.items():
            ob_tot[ob] += pick(v)
    cols = [ob for ob, _ in ob_tot.most_common()]
    users = sorted(data, key=lambda u: sum(pick(v) for v in data[u].values()), reverse=True)
    dname = {"up": "↑ upload", "down": "↓ download", "sum": "↑+↓"}[a.direction]
    w = max([12] + [len(c) + 2 for c in cols])
    print(f"Трафик пользователей по outbound ({dname}) — {title}")
    print(f"{'пользователь':<20}" + "".join(f"{c:>{w}}" for c in cols) + f"{'ИТОГО':>{w}}")
    for u in users:
        row = [pick(data[u][c]) if c in data[u] else 0 for c in cols]
        print(f"{u:<20}" + "".join(f"{human(x) if x else '—':>{w}}" for x in row) + f"{human(sum(row)):>{w}}")
    print("-" * (20 + w * (len(cols) + 1)))
    print(f"{'ИТОГО':<20}" + "".join(f"{human(ob_tot[c]):>{w}}" for c in cols) + f"{human(sum(ob_tot.values())):>{w}}")
    return 0


def cmd_report(a):
    if a.by_outbound:
        return cmd_report_by_outbound(a)
    if a.period is None:
        return cmd_report_summary(a)
    store = Store(a.db)
    d_from, d_to, title = period_range(a.period, _anchor(a))
    data = store.period(a.kind, d_from, d_to) if d_from else store.totals(a.kind)
    rows = sorted(data.items(), key=lambda kv: _val(kv[1])["sum"], reverse=True)
    if a.json:
        print(json.dumps({k: _val(v) for k, v in rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"Трафик ({a.kind}) — {title}")
    print(f"{'имя':<24}{'↑ upload':>14}{'↓ download':>14}{'всего':>14}")
    tu = td = 0
    for name, v in rows:
        v = _val(v)
        tu, td = tu + v["up"], td + v["down"]
        print(f"{name:<24}{human(v['up']):>14}{human(v['down']):>14}{human(v['sum']):>14}")
    print("-" * 66)
    print(f"{'ИТОГО':<24}{human(tu):>14}{human(td):>14}{human(tu + td):>14}")
    return 0


def cmd_watch(a):
    c = APIClient(a.api, a.secret)
    names = {EV_NEW: "NEW", EV_UPDATE: "UPD", EV_CLOSED: "CLOSE"}
    print(f"sing-box запущен: {dt.datetime.fromtimestamp(c.started_at() / 1000)}")
    for batch in c.subscribe(a.interval):
        batch_msg = cast(Any, batch)
        if batch_msg.reset:
            print(f"--- снимок: {len(batch_msg.events)} соединений ---")
        for ev in batch_msg.events:
            cn = ev.connection
            if ev.type == EV_UPDATE:
                print(f"UPD   {ev.id[:8]} +{ev.uplinkDelta}↑ +{ev.downlinkDelta}↓")
            else:
                print(f"{names.get(ev.type, ev.type):<5} {(ev.id or cn.id)[:8]} user={cn.user or '-'} "
                      f"src={source_ip(cn.source) or cn.source or '-'} "
                      f"in={cn.inbound} out={cn.outbound} {cn.domain or cn.destination} "
                      f"total={cn.uplinkTotal}↑/{cn.downlinkTotal}↓")


def main(argv=None):
    p = argparse.ArgumentParser(prog="sb-traffic", description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)
    env = os.environ.get

    def api_args(sp):
        sp.add_argument("--api", default=env("SBT_API", "127.0.0.1:9091"), help="адрес сервиса api sing-box")
        sp.add_argument("--secret", default=env("SBT_SECRET"), help="secret сервиса api")
        sp.add_argument("--interval", type=float, default=float(env("SBT_INTERVAL", "1")),
                        help="как часто sing-box присылает дельты трафика, с")

    s = sub.add_parser("serve", help="сборщик + HTTP (веб, JSON, Prometheus)")
    api_args(s)
    s.add_argument("--listen", default=env("SBT_LISTEN", "127.0.0.1:9550"))
    s.add_argument("--db", default=env("SBT_DB", "/var/lib/sb-traffic/traffic.db"))
    s.add_argument("--flush", type=float, default=float(env("SBT_FLUSH", "5")), help="запись в БД раз в N с")
    s.add_argument("--token", default=env("SBT_TOKEN"), help="требовать ?token= или Bearer для HTTP")
    s.add_argument("--ip-hold", type=int, default=int(env("SBT_IP_HOLD", "180")),
                   help="IP учитывается, если соединения с него открыты непрерывно не меньше N с")
    s.add_argument("--ip-gap", type=int, default=int(env("SBT_IP_GAP", "30")),
                   help="пропуск не длиннее N с не прерывает непрерывность")
    s.add_argument("--ip-tick", type=int, default=int(env("SBT_IP_TICK", "10")), help="пересчёт IP раз в N с")
    s.set_defaults(fn=cmd_serve)

    r = sub.add_parser("report", help="таблица в консоли")
    r.add_argument("--db", default=env("SBT_DB", "/var/lib/sb-traffic/traffic.db"))
    r.add_argument("--period", choices=["day", "week", "month", "year", "total"],
                   help="один период; без него — сводка сутки/неделя/месяц/год/всего")
    r.add_argument("--date", help="YYYY-MM-DD: дата внутри нужного периода (по умолчанию сегодня)")
    r.add_argument("--kind", default="user", choices=["user", "inbound", "outbound"], help="для --period")
    r.add_argument("--by-outbound", action="store_true", help="пользователи × outbound за --period")
    r.add_argument("--direction", choices=["up", "down", "sum"], default="sum",
                   help="up — от клиента, down — к клиенту, sum — оба")
    r.add_argument("--json", action="store_true")
    r.set_defaults(fn=cmd_report)

    w = sub.add_parser("watch", help="живой поток соединений (проверка связи)")
    api_args(w)
    w.set_defaults(fn=cmd_watch)

    a = p.parse_args(argv)
    if a.cmd != "serve" and hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # спокойно работать с | head
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        return a.fn(a)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
