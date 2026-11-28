#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
alight - Agent 状态灯 v2（悬浮窗验证版）

用法：
    python alight.py                      启动悬浮灯 + 本地 HTTP 服务
    python alight.py report <id> <state>  上报状态（idle/working/waiting/error）
    python alight.py emit <agent> <event> [session]
                                          语义事件（turn.start/permission/turn.end/error…）
    python alight.py done <id>            标记完成（触发绿闪 5 下）
    python alight.py status               查看当前所有 Agent 与灯态
    python alight.py event <g|y|r> [n]    手动触发一次闪烁
    python alight.py demo                 启动并自动演示全部灯语

灯语 v2：
    layers = 持续态（哪几层亮）    ev = 瞬时事件（某层闪 N 下，不改变持续态）
    红 = 故障；绿 = 在跑/开始/完成；黄 = 待确认；蓝 = 离线
"""

import json
import os
import sys
import threading
import time
import tkinter as tk
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE = os.path.dirname(os.path.abspath(__file__))
VERSION = "0.1.1"
CFG_PATH = os.path.join(BASE, "alight.json")
DEFAULT_CFG = {
    "port": 7788,
    "transport": "none",        # none | serial
    "serial_port": "COM5",
    "baud": 115200,
}

S_IDLE, S_WORK, S_WAIT, S_STUCK, S_ERR = "idle", "working", "waiting", "stuck", "error"
CH_NAME = "gyrb"                # 0=绿 1=黄 2=红 3=蓝

# 统一事件契约：各家 harness 只报"发生了什么"，灯自己决定怎么亮
#
# 红灯只留给"阻塞性异常"——会话卡住、等人介入、无法自行恢复。
# 普通的工具报错 / 测试失败 / 重试成功，都不上灯，否则会出现"狼来了"。
EVENT_MAP = {
    "turn.start":  S_WORK, "session.start": S_WORK, "resume": S_WORK,
    "tool.before": S_WORK, "thinking": S_WORK, "generating": S_WORK,
    "permission":  S_WAIT, "approval": S_WAIT, "question": S_WAIT, "input": S_WAIT,
    "turn.end":    S_IDLE, "done": S_IDLE, "stop": S_IDLE, "session.end": S_IDLE,
    "blocked":     S_ERR,  "fatal": S_ERR,  "crash": S_ERR,
}
# 非阻塞错误：记录但不改灯
IGNORED_EVENTS = {"error", "fail", "warning", "retry"}


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    if os.path.exists(CFG_PATH):
        try:
            with open(CFG_PATH, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    return cfg


# ---------------------------------------------------------------- 状态模型

class Registry:
    """唯一的写入点：HTTP 线程与 UI 线程都通过它读写。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.agents = {}            # id -> record
        self.evq = deque()
        self.mute = False
        self.link_lost = False
        self.selftest_req = 0
        self._last_ev = {}
        self.merge_window = 3.0

    # -- 写入 ----------------------------------------------------------
    def report(self, aid, state, ttl=120, name=None, event=None):
        with self.lock:
            now = time.time()
            old = self.agents.get(aid, {})
            prev = old.get("state", S_IDLE)
            self.agents[aid] = {
                "id": aid,
                "name": name or old.get("name", aid),
                "state": state,
                "ttl": ttl,
                "updated": now,
                "since": old.get("since", now) if prev == state else now,
            }
            # 同一状态也可能需要升级提示（blocked -> fatal 的急闪）
            if prev != state or event in ("fatal", "crash"):
                self._emit(prev, state, event)

    def _emit(self, prev, cur, event=None):
        now = time.time()

        def push(key, ev):
            if now - self._last_ev.get(key, 0) < self.merge_window:
                return
            self._last_ev[key] = now
            self.evq.append(ev)

        if prev != S_WORK and cur == S_WORK:
            push("start", (0, 3, 250, 250))     # 新任务开始：绿眨 3 下
        if prev == S_WORK and cur == S_IDLE:
            push("done", (0, 5, 400, 240))      # 任务完成：绿慢闪 5 下
        if prev != S_WAIT and cur == S_WAIT:
            push("wait", (1, 3, 250, 250))      # 新的待确认：黄眨 3 下
        if cur == S_ERR:
            if event in ("fatal", "crash"):
                push("fatal", (2, 5, 120, 120))     # 崩溃/不可恢复：红急闪
            elif prev != S_ERR:
                push("blocked", (2, 2, 450, 350))   # 阻塞等人：红常亮 + 轻眨 2 下

    def push_event(self, ch, n=3, on=250, off=250):
        with self.lock:
            self.evq.append((ch, int(n), int(on), int(off)))

    def set_mute(self, on):
        with self.lock:
            self.mute = bool(on)

    def request_selftest(self):
        with self.lock:
            self.selftest_req += 1

    def set_link_lost(self, on):
        with self.lock:
            self.link_lost = bool(on)

    # -- 读取 ----------------------------------------------------------
    def _sweep(self):
        now = time.time()
        for a in self.agents.values():
            if a["state"] in (S_WORK, S_WAIT) and now - a["updated"] > a["ttl"]:
                a["state"], a["since"] = S_STUCK, now
            elif a["state"] == S_STUCK and now - a["updated"] > a["ttl"] * 4:
                a["state"], a["since"] = S_IDLE, now

    def snapshot(self):
        with self.lock:
            self._sweep()
            st = [a["state"] for a in self.agents.values()]
            layers = {
                0: any(s == S_WORK for s in st),
                1: any(s in (S_WAIT, S_STUCK) for s in st),
                2: any(s == S_ERR for s in st),
                3: self.link_lost,
            }
            agents = [dict(a) for a in self.agents.values()]
            return layers, agents, self.mute

    def pop_events(self):
        with self.lock:
            out = list(self.evq)
            self.evq.clear()
            return out

    def take_selftest(self):
        with self.lock:
            n = self.selftest_req
            self.selftest_req = 0
            return n


REG = Registry()


# ---------------------------------------------------------------- 硬件传输

class Transport:
    def send_layers(self, layers):
        pass

    def send_event(self, ev):
        pass

    def heartbeat(self):
        pass


class NullTransport(Transport):
    """现在：只做软件灯。等硬件协议到了，实现 SerialTransport 即可。"""


class SerialTransport(Transport):
    def __init__(self, port, baud=115200):
        import serial              # 需要 pyserial
        self.ser = serial.Serial(port, baud, timeout=0)

    def _write(self, payload):
        self.ser.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))

    def send_layers(self, layers):
        self._write({"v": 1, "layers": {CH_NAME[i]: int(bool(layers[i])) for i in range(4)}})

    def send_event(self, ev):
        ch, n, on, off = ev
        self._write({"v": 1, "ev": {"ch": CH_NAME[ch], "n": n, "on": on, "off": off}})

    def heartbeat(self):
        self._write({"v": 1, "hb": 1})


def make_transport(cfg):
    if cfg.get("transport") == "serial":
        try:
            return SerialTransport(cfg["serial_port"], cfg.get("baud", 115200))
        except Exception as exc:
            print("[alight] 串口打开失败，退回软件灯：", exc)
    return NullTransport()


# ---------------------------------------------------------------- HTTP 服务

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        if self.path.startswith("/status"):
            layers, agents, mute = REG.snapshot()
            self._json(200, {"version": VERSION, "layers": layers,
                             "agents": agents, "mute": mute})
        else:
            self._json(404, {"err": "not_found"})

    def do_POST(self):
        body = self._read()
        if self.path.startswith("/report"):
            REG.report(
                body.get("id", "agent"),
                body.get("state", S_IDLE),
                ttl=body.get("ttl", 120),
                name=body.get("name"),
            )
            self._json(200, {"ok": True})
        elif self.path.startswith("/event"):
            REG.push_event(body.get("ch", 0), body.get("n", 3), body.get("on", 250), body.get("off", 250))
            self._json(200, {"ok": True})
        elif self.path.startswith("/emit"):
            agent = body.get("agent", "agent")
            ev = body.get("event", "")
            if ev in IGNORED_EVENTS:
                self._json(200, {"ok": True, "ignored": ev,
                                 "note": "non-blocking error, light unchanged"})
                return
            state = EVENT_MAP.get(ev)
            if state is None:
                self._json(400, {"err": "unknown_event", "event": ev})
                return
            sid = body.get("session") or ""
            aid = "%s#%s" % (agent, sid) if sid else agent
            REG.report(aid, state, ttl=body.get("ttl", 90), name=agent, event=ev)
            self._json(200, {"ok": True, "state": state})
        elif self.path.startswith("/mute"):
            REG.set_mute(body.get("on", True))
            self._json(200, {"ok": True})
        elif self.path.startswith("/selftest"):
            REG.request_selftest()
            self._json(200, {"ok": True})
        else:
            self._json(404, {"err": "not_found"})


def start_http(port):
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        print("[alight] 端口 %d 已被占用（可能已有一个实例在运行）：%s" % (port, exc))
        sys.exit(2)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------------------------------------------------------------- 渲染

def _hex(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def blend(c1, c2, t):
    t = max(0.0, min(1.0, t))
    a, b = _hex(c1), _hex(c2)
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


BG = "#0e1014"
CARD = "#161a21"
EDGE = "#242a34"
OFF = "#232830"
DIM = "#4a515c"
TXT = "#8b95a5"
GREEN = "#2ee06b"
YELLOW = "#ffb020"
RED = "#ff4a4a"
BLUE = "#3aa0ff"
COLORS = (GREEN, YELLOW, RED, BLUE)

W, H = 126, 334
CX = W // 2
LAMP_Y = (82, 160, 238)          # 上→下
ORDER = (2, 1, 0)                # 上=红 中=黄 下=绿（对齐工业塔灯）
R_OUT, R_MID, R_CORE = 34, 24, 15
TRANSPARENT = "#010203"

SELFTEST_STEPS = [
    ({2: True}, 300), ({}, 120),
    ({1: True}, 300), ({}, 120),
    ({0: True}, 300), ({}, 150),
    ({0: True, 1: True, 2: True}, 220), ({}, 200),
    ({0: True, 1: True, 2: True}, 220), ({}, 200),
]


class LampWindow:
    def __init__(self, root, reg, cfg):
        self.root = root
        self.reg = reg
        self.cfg = cfg
        self.transport = make_transport(cfg)
        self.evq = []
        self.ev = None
        self.st = None
        self.st_i = 0
        self.st_next = 0
        self.last_out = None
        self.last_hb = 0
        self.last_layers_sent = None
        self._drag = (0, 0)
        self._build()
        self.root.after(40, self.tick)

    # -- 窗口 ----------------------------------------------------------
    def _build(self):
        r = self.root
        r.overrideredirect(True)
        r.configure(bg=TRANSPARENT)
        try:
            r.attributes("-transparentcolor", TRANSPARENT)
        except Exception:
            pass
        r.attributes("-topmost", True)
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        r.geometry("%dx%d+%d+%d" % (W, H, sw - W - 48, sh - H - 96))

        self.cv = tk.Canvas(r, width=W, height=H, bg=TRANSPARENT, highlightthickness=0)
        self.cv.pack()

        self.cv.create_polygon(
            self._rounded(2, 2, W - 2, H - 2, 16),
            smooth=True, splinesteps=24, fill=CARD, outline=EDGE,
        )
        self.cv.create_text(CX, 22, text="ALIGHT", fill=DIM,
                            font=("Consolas", 8, "bold"))
        self.dot = self.cv.create_oval(W - 20, 18, W - 14, 24, fill=GREEN, outline="")
        self.foot = self.cv.create_text(CX, H - 20, text="IDLE", fill=TXT,
                                        font=("Microsoft YaHei UI", 8))

        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._drag_move)
        self.cv.bind("<Button-3>", self._menu)
        self.cv.bind("<Double-Button-1>", lambda e: self._show_detail())
        self._draw((False, False, False, False))

    @staticmethod
    def _rounded(x1, y1, x2, y2, r):
        return [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
        ]

    def _press(self, e):
        self._drag = (e.x_root, e.y_root,
                      self.root.winfo_x(), self.root.winfo_y())

    def _drag_move(self, e):
        x0, y0, wx, wy = self._drag
        self.root.geometry("+%d+%d" % (wx + e.x_root - x0, wy + e.y_root - y0))

    def _menu(self, e):
        m = tk.Menu(self.root, tearoff=0)
        _, _, mute = self.reg.snapshot()
        m.add_command(label="取消静音" if mute else "静音", command=self._toggle_mute)
        m.add_command(label="自检", command=self.reg.request_selftest)
        m.add_separator()
        m.add_command(label="查看状态", command=self._show_detail)
        m.add_command(label="退出", command=self.root.destroy)
        m.tk_popup(e.x_root, e.y_root)

    def _toggle_mute(self):
        _, _, mute = self.reg.snapshot()
        self.reg.set_mute(not mute)

    def _show_detail(self):
        _, agents, mute = self.reg.snapshot()
        win = tk.Toplevel(self.root)
        win.title("alight status")
        win.attributes("-topmost", True)
        win.configure(bg=CARD)
        txt = tk.Text(win, width=46, height=14, bg=CARD, fg=TXT,
                      font=("Consolas", 9), relief="flat", padx=10, pady=8)
        txt.pack()
        if not agents:
            txt.insert("1.0", "没有 Agent 记录\n\n用 CLI 上报：\n"
                              "  python alight.py report trae working")
        else:
            for a in sorted(agents, key=lambda x: x["since"]):
                dur = int(time.time() - a["since"])
                txt.insert("end", "%-10s %-8s %3ds  ttl=%ds\n" % (
                    a["name"], a["state"], dur, a["ttl"]))
            txt.insert("end", "\nmute = %s\n" % mute)
        txt.configure(state="disabled")

    # -- 主循环 --------------------------------------------------------
    def tick(self):
        now = time.time()
        try:
            layers, agents, mute = self.reg.snapshot()

            for ev in self.reg.pop_events():
                if len(self.evq) < 3:
                    self.evq.append(ev)

            if self.reg.take_selftest():
                self.st = {"steps": SELFTEST_STEPS, "i": 0, "next": 0}

            out = dict(layers)
            if self.st is not None:
                out.update(self._step_selftest(now))
            elif self.ev is None and self.evq:
                ch, n, on, off = self.evq.pop(0)
                phase = not bool(layers.get(ch, False))   # 第一下必产生变化
                self.ev = {"ch": ch, "left": n * 2, "phase": phase,
                           "on": on, "off": off,
                           "next": now + (on if phase else off) / 1000.0}
                self.transport.send_event((ch, n, on, off))
            if self.ev is not None and self.st is None:
                ev = self.ev
                if now >= ev["next"]:
                    ev["phase"] = not ev["phase"]
                    ev["next"] = now + (ev["on"] if ev["phase"] else ev["off"]) / 1000.0
                    ev["left"] -= 1
                    if ev["left"] <= 0:
                        self.ev = None
                        ev = None
                if ev is not None:
                    out[ev["ch"]] = ev["phase"]

            if mute:
                out = {k: False for k in out}

            key = tuple(bool(out[i]) for i in range(4))
            if key != self.last_out:
                self._draw(key)
                self.last_out = key
                if key != self.last_layers_sent:
                    self.transport.send_layers(key)
                    self.last_layers_sent = key

            if now - self.last_hb > 5:
                self.transport.heartbeat()
                self.last_hb = now

            self._update_foot(agents, mute)
        except Exception as exc:            # 单帧异常不能让灯死掉
            print("[alight] tick error:", exc)
        self.root.after(40, self.tick)

    def _step_selftest(self, now):
        st = self.st
        if now < st["next"]:
            if st["i"] == 0:
                return {}
            return st["steps"][st["i"] - 1][0]
        if st["i"] >= len(st["steps"]):
            self.st = None
            return {}
        override, dur = st["steps"][st["i"]]
        st["i"] += 1
        st["next"] = now + dur / 1000.0
        return override

    # -- 绘制 ----------------------------------------------------------
    def _draw(self, layers):
        self.cv.delete("lamp")
        for i in range(3):
            ch = ORDER[i]
            self._lamp(LAMP_Y[i], COLORS[ch], layers[ch])

    def _lamp(self, cy, color, on):
        tag = "lamp"
        if not on:
            self.cv.create_oval(CX - R_CORE, cy - R_CORE, CX + R_CORE, cy + R_CORE,
                                fill=OFF, outline=EDGE, tags=tag)
            return
        for r, a in ((R_OUT, 0.10), (29, 0.20), (R_MID, 0.40), (19, 0.80), (R_CORE, 1.0)):
            self.cv.create_oval(CX - r, cy - r, CX + r, cy + r,
                                fill=blend(BG, color, a), outline="", tags=tag)
        # 圆柱高光
        self.cv.create_oval(CX - 8, cy - 12, CX - 1, cy - 5,
                            fill=blend(color, "#ffffff", 0.55), outline="", tags=tag)

    def _update_foot(self, agents, mute):
        if mute:
            text = "MUTED"
        else:
            n_run = sum(1 for a in agents if a["state"] == S_WORK)
            n_wait = sum(1 for a in agents if a["state"] in (S_WAIT, S_STUCK))
            n_err = sum(1 for a in agents if a["state"] == S_ERR)
            parts = []
            if n_err:
                parts.append("%d ERR" % n_err)
            if n_wait:
                parts.append("%d WAIT" % n_wait)
            if n_run:
                parts.append("%d RUN" % n_run)
            text = " · ".join(parts) if parts else "IDLE"
        self.cv.itemconfigure(self.foot, text=text)


# ---------------------------------------------------------------- CLI

def _api(cfg, path, body=None, timeout=2):
    url = "http://127.0.0.1:%d%s" % (cfg["port"], path)
    try:
        if body is None:
            with urlopen(url, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        req = Request(url, data=json.dumps(body).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:
            return {"err": "http_%d" % exc.code}


def run_cli(args):
    cfg = load_cfg()
    cmd = args[0]
    try:
        if cmd == "report" and len(args) >= 3:
            ttl = int(args[3]) if len(args) > 3 else 120
            _api(cfg, "/report", {"id": args[1], "state": args[2], "ttl": ttl})
            print("%s -> %s" % (args[1], args[2]))
        elif cmd in ("idle", "working", "waiting", "error", "stuck") and len(args) >= 2:
            _api(cfg, "/report", {"id": args[1], "state": cmd})
            print("%s -> %s" % (args[1], cmd))
        elif cmd == "done" and len(args) >= 2:
            _api(cfg, "/report", {"id": args[1], "state": S_IDLE})
            print("%s -> done" % args[1])
        elif cmd == "event" and len(args) >= 2:
            ch = CH_NAME.index(args[1]) if args[1] in CH_NAME else 0
            n = int(args[2]) if len(args) > 2 else 3
            _api(cfg, "/event", {"ch": ch, "n": n})
            print("event %s x%d" % (args[1], n))
        elif cmd == "emit" and len(args) >= 3:
            sid = args[3] if len(args) > 3 else ""
            res = _api(cfg, "/emit", {"agent": args[1], "event": args[2], "session": sid})
            if res.get("err"):
                print("未知事件 %s；可用：%s" % (args[2], ", ".join(sorted(EVENT_MAP))))
                sys.exit(2)
            if res.get("ignored"):
                print("%s %s -> 非阻塞，灯不变" % (args[1], args[2]))
            else:
                print("%s %s -> %s" % (args[1], args[2], res.get("state")))
        elif cmd == "status":
            print(json.dumps(_api(cfg, "/status"), ensure_ascii=False, indent=2))
        elif cmd == "mute":
            _api(cfg, "/mute", {"on": True})
            print("muted")
        elif cmd == "unmute":
            _api(cfg, "/mute", {"on": False})
            print("unmuted")
        else:
            print(__doc__)
    except Exception as exc:
        print("[alight] 连不上灯（先运行 python alight.py）：", exc)
        sys.exit(1)


# ---------------------------------------------------------------- demo

def demo_loop(reg):
    time.sleep(1.2)
    while True:
        reg.report("trae", S_WORK, name="TRAE")
        time.sleep(3.0)
        reg.report("codex", S_WAIT, name="CODEX")
        time.sleep(3.0)
        reg.report("codex", S_IDLE)
        time.sleep(3.0)
        reg.report("trae", S_ERR)
        time.sleep(3.0)
        reg.report("trae", S_WORK)
        time.sleep(3.0)
        reg.report("trae", S_IDLE)
        time.sleep(5.0)


def run_gui(cfg, demo=False):
    start_http(cfg["port"])                 # 先占端口，避免双开
    root = tk.Tk()
    root.title("alight")
    root.bind("<Escape>", lambda e: root.destroy())
    LampWindow(root, REG, cfg)
    if demo:
        threading.Thread(target=demo_loop, args=(REG,), daemon=True).start()
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass


def main():
    args = sys.argv[1:]
    if args and args[0] in ("-v", "--version"):
        print("alight " + VERSION)
        return
    if not args:
        run_gui(load_cfg())
    elif args[0] == "demo":
        run_gui(load_cfg(), demo=True)
    else:
        run_cli(args)


if __name__ == "__main__":
    main()
