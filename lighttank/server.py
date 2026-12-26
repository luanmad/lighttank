#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
坦克对战 · 本地服务器（零第三方依赖，只用标准库）

作用有三件：
1. 把同目录下的 index.html（坦克对战页面）用 http 托管起来，手机/电脑在同一 WiFi 下扫码打开即可玩；
2. 用 SQLite（tank.db）记录「房间」和「每一局的结果」，这是页面里唯一需要落盘存储的数据；
3. 给页面提供 /api/ping 探测：页面发现你在用这个服务器，就会把房间心跳和对局结果上报过来；
   没启动服务器时页面自动退回纯 MQTT 大厅，功能不受影响。

为什么默认走 HTTPS：
    iPhone / 安卓浏览器里，「禁止息屏」（Wake Lock）和「网页全屏」只有在安全上下文
    （https 或 localhost）才给。局域网 http://192.168.x.x 一律被拒 —— 这就是手机上
    怎么调都会黑屏的原因。所以这里默认起 HTTPS（自签证书，第一次打开点「继续访问」）。

用法：
    python3 server.py                 # 默认 8888 端口，自动 HTTPS（需要 openssl 才能第一次生成证书）
    python3 server.py --port 9000
    python3 server.py --http          # 强行退回普通 http（手机上就不能禁止息屏了）
    python3 server.py --cert a.pem --key b.pem   # 用你自己的证书
启动后终端会打印本机地址（含局域网 IP），手机和电脑连同一个 WiFi 就能一起玩。
"""

import argparse
import base64
import collections
import contextlib
import hashlib
import json
import struct
import sys
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT, "tank.db")
DB_LOCK = threading.Lock()


SCHEMA_READY = False


@contextlib.contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=8)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    # 每次连接都顺手确认一次表在不在：老版本留下的 tank.db、被手动删过表的库、
    # 或者第一次启动时 init_db 恰好没跑完，都能在这里被自动补齐（否则会报 no such table: rooms）
    # 无条件建表（CREATE IF NOT EXISTS 很便宜）：老库缺表、手滑删了表、启动时没跑完，都能自愈
    try:
        create_tables(conn)
        conn.commit()
    except Exception:
        pass
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def create_tables(conn):
    conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS rooms (
                code        TEXT PRIMARY KEY,   -- 4 位房间号
                name        TEXT,               -- 房间名（房主可改）
                mode        TEXT,               -- ffa 自由混战 / team 两队对战
                cap         INTEGER,            -- 总人数上限（<=10）
                humans      INTEGER,            -- 房里真人数
                bots        INTEGER,            -- 房里机器人数
                need_code   INTEGER,            -- 1=需要房间号才能进
                started     INTEGER,            -- 1=对局中
                updated     REAL                -- 最后心跳时间戳
            );
            CREATE TABLE IF NOT EXISTS matches (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                code        TEXT,
                mode        TEXT,
                rounds      INTEGER,            -- 本房间累计局数
                win_a       INTEGER,            -- 蓝队/我方胜局
                win_b       INTEGER,            -- 红队/敌方胜局
                kills_a     INTEGER,
                kills_b     INTEGER,
                winner      INTEGER,            -- 0 蓝/1 红/-1 平或未知
                created     REAL
            );
            """
    )


def init_db():
    global SCHEMA_READY
    with DB_LOCK, db() as conn:
        create_tables(conn)
        conn.commit()
    SCHEMA_READY = True


def row_to_room(r):
    return {
        "code": r["code"], "name": r["name"], "mode": r["mode"], "cap": r["cap"],
        "humans": r["humans"], "bots": r["bots"],
        "need_code": r["need_code"], "started": r["started"], "age": round(time.time() - (r["updated"] or 0), 1),
    }


FAVICON_SVG = (
    b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
    b"<rect width='64' height='64' rx='14' fill='#0b0f14'/>"
    b"<rect x='10' y='30' width='40' height='16' rx='6' fill='#4fd2ff'/>"
    b"<rect x='20' y='20' width='16' height='12' rx='4' fill='#4fd2ff'/>"
    b"<path d='M36 24h14' stroke='#4fd2ff' stroke-width='4' stroke-linecap='round'/></svg>"
)


# ============================================================================
# 局域网 WebSocket 中继（房间内消息直传）
#
# 为什么需要它：页面默认靠公共 MQTT broker 传房间消息，那条路要绕公网、还要排队，
# 实测同一台机器上往返就有 600ms，客端看到的画面自然"慢半拍"。
# 这台服务器本来就在同一个 WiFi 里 —— 让房间消息走它，延迟直接降到个位数毫秒。
#
# 协议：一条连接一个房间。客户端连 /ws 后先发 {"__join":"房间码"}，
# 之后发的一切文本都会原样转发给同房间的**其他**连接（不回给自己）。
# 只做转发，不懂业务，所以以后协议怎么改都不用动这里。
# ============================================================================
WS_LOCK = threading.Lock()
WS_ROOMS = {}     # 房间码 -> {id(conn): conn}（conn 是 dict，不能直接塞进 set）

# 中继日志：每帧都打会把终端刷爆、Windows 控制台还会拖慢转发，所以默认只每 5 秒打一行汇总。
# 要逐帧看就设环境变量 TANK_WS_LOG=1（或启动时加 --ws-log）。
WS_VERBOSE = os.environ.get("TANK_WS_LOG", "").strip().lower() in ("1", "true", "on", "yes")
WS_STAT = {}      # 房间码 -> [条数, 字节数]


def _ws_stat(room, nbytes):
    with WS_LOCK:
        st = WS_STAT.setdefault(room, [0, 0])
        st[0] += 1
        st[1] += nbytes


def _ws_report_loop():
    while True:
        time.sleep(5.0)
        with WS_LOCK:
            snap = {k: tuple(v) for k, v in WS_STAT.items() if v[0]}
            for k in list(WS_STAT):
                WS_STAT[k] = [0, 0]
            live = sum(len(v) for v in WS_ROOMS.values())
        if snap:
            parts = ["%s: %d 条 / %.1f KB" % (k, c, b / 1024.0) for k, (c, b) in snap.items()]
            print("[ws] 近 5 秒转发 —— " + "；".join(parts) + "；在线连接 %d" % live,
                  file=sys.stderr, flush=True)


threading.Thread(target=_ws_report_loop, daemon=True).start()

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_frame(op, data):
    n = len(data)
    head = bytes([0x80 | op])
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack(">H", n)
    else:
        head += bytes([127]) + struct.pack(">Q", n)
    return head + data


def _ws_write(wfile, lock, op, data):
    try:
        with lock:
            wfile.write(_ws_frame(op, data))
            wfile.flush()
        return True
    except Exception:
        return False


# WebSocket 发送队列（每个连接一条）
#
# 为什么要有它：以前房主那条连接的线程是「读到房主一帧 → 立刻同步写给每个客端」。
# wfile.flush() 在对方 TCP 发送缓冲满（手机信号一抖、4G 切 WiFi）时会阻塞，
# 于是房主线程被一个慢客端卡住 —— 其他人全部跟着卡，房主的读循环也停。
# 表现出来就是「一个人网络差，全房间一起卡」。
#
# 现在改成：转发只往队列里塞（纳秒级），每个连接自己的写线程慢慢写。
# 队列满了就丢最旧的帧 —— 对快照来说丢旧留新本来就是正确策略。
WS_QUEUE_MAX = 96            # 每个连接最多压多少帧（约 2 秒的快照量），超了丢最旧

# 调试用：给每条连接往下发的数据加固定延迟（秒），用来在本机模拟跨境链路。
# 只在排查联机不同步时用，正常部署必须保持 0。
RELAY_DELAY_S = 0.0


class WsOut:
    __slots__ = ("wf", "q", "cv", "closed", "dropped", "sent", "thread", "lock")

    def __init__(self, wfile):
        self.wf = wfile
        self.lock = threading.Lock()      # 只属于这一条连接，绝不与别的连接共享
        self.q = collections.deque()
        self.cv = threading.Condition()
        self.closed = False
        self.dropped = 0
        self.sent = 0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def push(self, op, data, prior=False):
        """入队即返回，永不阻塞调用方（房主线程靠这个不被拖死）。"""
        with self.cv:
            if self.closed:
                return
            due = (time.monotonic() + RELAY_DELAY_S) if RELAY_DELAY_S > 0 else 0.0
            if len(self.q) >= WS_QUEUE_MAX:
                # 丢最旧的；pong 这类控制帧插队，不参与丢弃
                self.q.popleft()
                self.dropped += 1
            item = (op, data, due)
            if prior:
                self.q.appendleft(item)
            else:
                self.q.append(item)
            self.cv.notify()

    def _run(self):
        while True:
            with self.cv:
                while not self.q and not self.closed:
                    self.cv.wait()
                if not self.q:
                    return
                if RELAY_DELAY_S > 0:
                    # 调试用：到点才取出来发，等效给每条连接加一程固定延迟
                    wait_for = self.q[0][2] - time.monotonic()
                    if wait_for > 0:
                        self.cv.wait(min(wait_for, 0.2))
                        continue
                op, data, _due = self.q.popleft()
            # flush 阻塞只影响这条连接自己的线程，不再拖累房间里的其他人
            if not _ws_write(self.wf, self.lock, op, data):
                with self.cv:
                    self.closed = True
                    self.q.clear()
                return
            self.sent += 1

    def close(self):
        with self.cv:
            self.closed = True
            self.q.clear()
            self.cv.notify()



def _ws_read(rfile):
    """返回 (opcode, payload)；连接断了返回 None"""
    h = rfile.read(2)
    if not h or len(h) < 2:
        return None
    b1, b2 = h[0], h[1]
    op = b1 & 0x0F
    masked = bool(b2 & 0x80)
    ln = b2 & 0x7F
    if ln == 126:
        ext = rfile.read(2)
        if len(ext) < 2:
            return None
        ln = struct.unpack(">H", ext)[0]
    elif ln == 127:
        ext = rfile.read(8)
        if len(ext) < 8:
            return None
        ln = struct.unpack(">Q", ext)[0]
    if ln > 4 * 1024 * 1024:      # 单帧上限 4MB，超了直接断
        return None
    mask = rfile.read(4) if masked else b"\x00\x00\x00\x00"
    if len(mask) < 4:
        return None
    data = rfile.read(ln) if ln else b""
    if ln and len(data) < ln:
        return None
    if masked and data:
        data = bytes(c ^ mask[i & 3] for i, c in enumerate(data))
    return op, data


class Handler(SimpleHTTPRequestHandler):
    server_version = "TankLocal/1.0"

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    # 浏览器断开（刷新/切页/手机锁屏）时别把 BrokenPipe 打成异常堆栈
    def handle_one_request(self):
        try:
            return super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def handle_error(self, request, client_address):
        import sys as _sys
        et = _sys.exc_info()[0]
        if et in (BrokenPipeError, ConnectionResetError):
            return
        return super().handle_error(request, client_address)

    # 终端少刷点日志
    def log_message(self, fmt, *args):
        if "/api/" in (fmt % args):
            pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---------------- WebSocket 中继 ----------------
    def _ws_relay(self):
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in (self.headers.get("Upgrade") or "").lower():
            return self._json({"ok": 0, "err": "not a websocket"}, 400)
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.protocol_version = "HTTP/1.1"      # WebSocket 握手必须是 1.1，Python 默认 1.0
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        try:
            self.wfile.flush()
        except Exception:
            return
        self.close_connection = True
        # 小包游戏最怕 Nagle 攒包：关掉它，快照立刻发出去
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        # 发送缓冲故意压小到 32KB：应用层已经有「队列满丢最旧帧」的机制，
        # 内核缓冲留大反而会在慢链路上悄悄积压（256KB / 54KB/s ≈ 4.7 秒），
        # 表现就是「越打延迟越大」，而丢帧策略根本没机会生效。
        # 32KB ≈ 0.6 秒，够吸收突发，又不会变成延迟黑洞。
        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32 * 1024)
        except Exception:
            pass
        out = WsOut(self.wfile)
        conn = {"wf": self.wfile, "lock": threading.Lock(), "room": None, "out": out}
        try:
            while True:
                r = _ws_read(self.rfile)
                if r is None:
                    break
                op, data = r
                if op == 0x8:                      # close
                    break
                if op == 0x9:                      # ping -> pong
                    conn["out"].push(0xA, data, prior=True)   # 插队，别被快照压在后面
                    continue
                if op != 0x1:                      # 只要文本帧
                    continue
                txt = data.decode("utf-8", "ignore")
                room = conn["room"]
                # 控制帧：切房间
                if '"__join"' in txt:
                    try:
                        mm = json.loads(txt)
                        room = str(mm.get("__join") or "")
                        conn["room"] = room
                        if room:
                            with WS_LOCK:
                                WS_ROOMS.setdefault(room, {})[id(conn)] = conn
                            print("[ws] join", room, "在线", sum(len(v) for v in WS_ROOMS.values()), file=sys.stderr, flush=True)
                    except Exception:
                        pass
                    continue
                if '"__leave"' in txt:
                    conn["room"] = None
                    with WS_LOCK:
                        for kk in list(WS_ROOMS.keys()):
                            WS_ROOMS[kk].pop(id(conn), None)
                            if not WS_ROOMS[kk]:
                                del WS_ROOMS[kk]
                    continue
                if not room:
                    continue
                with WS_LOCK:
                    targets = [c for cid, c in WS_ROOMS.get(room, {}).items() if cid != id(conn)]
                if WS_VERBOSE:
                    print("[ws] relay", room, "->", len(targets), "targets", len(data), "bytes",
                          file=sys.stderr, flush=True)
                else:
                    _ws_stat(room, len(data))
                for c in targets:
                    # 只入队，不写 socket：谁的网差谁自己丢帧，不连累房主和其他人
                    c["out"].push(0x1, data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        except Exception:
            pass
        finally:
            try:
                conn["out"].close()
            except Exception:
                pass
            with WS_LOCK:
                for k in list(WS_ROOMS.keys()):
                    WS_ROOMS[k].pop(id(conn), None)
                    if not WS_ROOMS[k]:
                        del WS_ROOMS[k]

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/ws":
            return self._ws_relay()
        if path.startswith("/api/"):
            try:
                return self._api_get(path)
            except Exception as e:
                try:
                    init_db()
                    return self._api_get(path)
                except Exception:
                    try:
                        self._json({"ok": 0, "err": str(e)}, 500)
                    except Exception:
                        pass
                return
        if path == "/":
            self.path = "/index.html"
        if path == "/favicon.ico":
            # 以前这里直接 404（文件不存在），浏览器随即断开，服务端刷一堆 BrokenPipe 堆栈
            try:
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Content-Length", str(len(FAVICON_SVG)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(FAVICON_SVG)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            return
        return super().do_GET()

    def _api_get(self, path):
        if path == "/api/ping":
            return self._json({"ok": 1, "ts": int(time.time())})
        if path == "/api/rooms":
            with DB_LOCK, db() as conn:
                rows = conn.execute(
                    "SELECT * FROM rooms WHERE updated > ? ORDER BY humans DESC, updated DESC LIMIT 10",
                    (time.time() - 40,),
                ).fetchall()
            return self._json({"ok": 1, "rooms": [row_to_room(r) for r in rows]})
        if path == "/api/history":
            with DB_LOCK, db() as conn:
                rows = conn.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 20").fetchall()
            return self._json({"ok": 1, "matches": [dict(r) for r in rows]})
        if path == "/api/leaderboard":
            with DB_LOCK, db() as conn:
                rows = conn.execute(
                    """
                    SELECT code, mode, COUNT(*) AS games, SUM(win_a) AS win_a, SUM(win_b) AS win_b,
                           SUM(kills_a) AS kills_a, SUM(kills_b) AS kills_b, MAX(created) AS last
                    FROM matches GROUP BY code, mode ORDER BY last DESC LIMIT 20
                    """
                ).fetchall()
            return self._json({"ok": 1, "board": [dict(r) for r in rows]})
        return self._json({"ok": 0, "err": "unknown api"}, 404)

    def do_POST(self):
        try:
            return self._do_post()
        except Exception as e:
            # 表被删 / 老库缺表 / 并发写冲突：补一次表再试，还不行就返回 JSON 错误（不要让请求直接断掉）
            try:
                init_db()
                return self._do_post()
            except Exception:
                try:
                    self._json({"ok": 0, "err": str(e)}, 500)
                except Exception:
                    pass

    def _do_post(self):
        path = self.path.split("?")[0]
        data = self._body()
        if path == "/api/room":
            code = str(data.get("code") or "")[:8]
            if not code:
                return self._json({"ok": 0, "err": "no code"}, 400)
            mode = "team" if data.get("mode") == "team" else "ffa"
            cap = max(2, min(10, int(data.get("cap") or 10)))
            with DB_LOCK, db() as conn:
                conn.execute(
                    """INSERT INTO rooms(code,name,mode,cap,humans,bots,need_code,started,updated)
                       VALUES(?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(code) DO UPDATE SET
                         name=excluded.name, mode=excluded.mode, cap=excluded.cap,
                         humans=excluded.humans, bots=excluded.bots,
                         need_code=excluded.need_code, started=excluded.started, updated=excluded.updated""",
                    (code, str(data.get("name") or "")[:32], mode, cap,
                     int(data.get("humans") or 0), int(data.get("bots") or 0),
                     1 if data.get("need_code") else 0, 1 if data.get("started") else 0, time.time()),
                )
            return self._json({"ok": 1})
        if path == "/api/result":
            with DB_LOCK, db() as conn:
                conn.execute(
                    """INSERT INTO matches(code,mode,rounds,win_a,win_b,kills_a,kills_b,winner,created)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (str(data.get("code") or "")[:8],
                     "team" if data.get("mode") == "team" else "ffa",
                     int(data.get("rounds") or 0), int(data.get("win_a") or 0), int(data.get("win_b") or 0),
                     (data.get("kills") or [0, 0])[0] if isinstance(data.get("kills"), list) else 0,
                     (data.get("kills") or [0, 0])[-1] if isinstance(data.get("kills"), list) else 0,
                     int(data.get("winner") if data.get("winner") is not None else -1),
                     time.time()),
                )
            return self._json({"ok": 1})
        return self._json({"ok": 0, "err": "not found"}, 404)


CERT_PATH = os.path.join(ROOT, "cert.pem")
KEY_PATH = os.path.join(ROOT, "key.pem")


def lan_ips():
    """尽量把所有本机 IPv4 都找出来，写进证书的 SAN，浏览器才不会报域名不匹配。"""
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    ips.add("127.0.0.1")
    return sorted(ips)


def make_cert():
    """用 openssl 生成包含本机所有 IP 的自签证书；已经生成过就复用。"""
    if os.path.exists(CERT_PATH) and os.path.exists(KEY_PATH):
        return True
    if not shutil.which("openssl"):
        return False
    san = ",".join("IP:%s" % ip for ip in lan_ips()) + ",DNS:localhost"
    cmd = [
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", KEY_PATH, "-out", CERT_PATH, "-days", "3650",
        "-subj", "/CN=lighttank", "-addext", "subjectAltName=%s" % san,
    ]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return os.path.exists(CERT_PATH) and os.path.exists(KEY_PATH)
    except Exception:
        return False


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8888)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--http", action="store_true", help="用普通 http 起（手机上无法禁止息屏/全屏）")
    ap.add_argument("--cert", default="", help="自定义证书路径")
    ap.add_argument("--key", default="", help="自定义私钥路径")
    ap.add_argument("--ws-log", action="store_true", help="逐帧打印 WebSocket 中继日志（排查丢包时用，默认只每 5 秒汇总一行）")
    ap.add_argument("--relay-delay-ms", type=int, default=0,
                    help="【只用于排查】给每条连接往下发的数据加固定延迟(毫秒)，本机模拟跨境链路。"
                         "例如 --relay-delay-ms 100 相当于单程 100ms。正常部署不要加。")
    args = ap.parse_args()

    global WS_VERBOSE, RELAY_DELAY_S
    if args.ws_log:
        WS_VERBOSE = True
    if args.relay_delay_ms > 0:
        RELAY_DELAY_S = args.relay_delay_ms / 1000.0
        print("!! 调试模式：中继每条连接加 %.0f ms 单程延迟（正常部署不要开）" % args.relay_delay_ms)

    if not os.path.exists(os.path.join(ROOT, "index.html")):
        print("!! 没找到 index.html：请把本文件和坦克对战页面放在同一个文件夹里")
        return

    ip = lan_ip()

    # 端口策略（别再用 https 占着本机那个端口）：
    #   --port（默认 8888）永远跑 http —— 本机 http://127.0.0.1 本身就是"安全上下文"，
    #   「禁止息屏 / 全屏」照样能用，而且永远不会弹证书警告（Chrome 对自签证书的"继续前往"经常点不动）。
    #   --port+1（默认 8889）再额外跑一个 https —— 只有手机（局域网 IP）需要它，才能拿到常亮权限。
    srv = ThreadingHTTPServer((args.host, args.port), Handler)

    sec = None
    scheme_note = ""
    if not args.http:
        cert, key = (args.cert or CERT_PATH), (args.key or KEY_PATH)
        ok = (os.path.exists(cert) and os.path.exists(key)) or (not args.cert and make_cert())
        if ok:
            try:
                sec = ThreadingHTTPServer((args.host, args.port + 1), Handler)
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(cert, key)
                sec.socket = ctx.wrap_socket(sec.socket, server_side=True)
                threading.Thread(target=sec.serve_forever, daemon=True).start()
            except Exception as e:
                sec = None
                scheme_note = "（https 端口没起来：%s）" % e
        else:
            scheme_note = "（没找到 openssl，只开 http；手机端拿不到「禁止息屏」）"

    print("=" * 62)
    print(" 坦克对战 · 本地服务器已启动")
    print("-" * 62)
    print(" ① 这台电脑上玩（推荐，不会有任何证书提示）：")
    print("      http://127.0.0.1:%d/" % args.port)
    print("    这种方式也能禁止息屏、也能全屏。")
    print("")
    if sec:
        print(" ② 手机同 WiFi 玩（要「禁止息屏」就用这个）：")
        print("      https://%s:%d/" % (ip, args.port + 1))
        print("    第一次打开会提示「不是私密连接」→ 点 高级 → 继续前往。")
        print("    点不动或者白屏，就用下面的 ③，一样能玩。")
        print("")
        print(" ③ 手机备用入口（没有息屏保护，但一定能进）：")
        print("      http://%s:%d/" % (ip, args.port))
    else:
        print(" ② 手机同 WiFi 玩：")
        print("      http://%s:%d/" % (ip, args.port))
        print("    %s" % (scheme_note or "http 下手机不会保持常亮，玩着可能黑屏"))
    # 多网卡（VPN / 虚拟机 / 有线无线同时开）时，上面那个 IP 可能不是手机能到的那个
    others = [x for x in sorted(lan_ips()) if x != ip and not x.startswith("127.") and not x.startswith("169.254.")]
    if others:
        print("")
        print(" 手机连不上？这台电脑还有别的网卡，地址换成：")
        for c in others:
            print("      http%s://%s:%d/" % ("s" if sec else "", c, args.port + 1 if sec else args.port))
    print(" 数据库：    %s" % DB_PATH)
    print(" 房间/战绩接口：/api/rooms  /api/history  /api/leaderboard")
    print(" 按 Ctrl+C 停止")
    print("=" * 60)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
