# -*- coding: utf-8 -*-
"""ytdown — 本地 HTTP 服务

端口协议（箱子硬要求）：
  1. 监听 127.0.0.1:0
  2. 拿到端口后往 stdout 打印且只打印一行 PORT=<数字>
  3. 之后 stdout 永久静默，所有日志走 stderr

退出协议：箱子会依次关闭 stdin / terminate / kill。
  - stdin 被关 -> 我们主动收尾退出
  - SIGTERM / SIGBREAK -> 同上
任何时刻被杀都不能坏数据：写盘一律 临时文件 + os.replace。
"""

import hashlib
import json
import mimetypes
import os
import socket
import sys
import threading
import signal
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(BASE, "static")

sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "vendor"))
from core import deps                  # noqa: E402
from core import net                  # noqa: E402
from core import youtube              # noqa: E402
from core import settings as bset     # noqa: E402
from core import downloader           # noqa: E402

VERSION = "1.0.1"

# 单用户本地工具：解析结果放在全局，一次只服务一个任务
STATE = {"model": None, "lock": threading.Lock(),
         "rows": {}, "streams": {}, "urls": [], "gen": 0}

PREFETCH_WORKERS = 3          # 播放列表预取并发；再高 YouTube 就判机器人了


def _fetch_img(url, rounds=4):
    """拉一张封面图。有代理时 i.ytimg.com 的 TLS 握手会偶发断，多试几次基本就过。"""
    last = ""
    for attempt in range(rounds):
        try:
            r = net.get(url, timeout=12, stream=True)
            if r.status_code == 200:
                return r.headers.get("Content-Type") or "image/jpeg", r.content
            last = "upstream %d" % r.status_code
        except Exception as exc:
            last = str(exc)
        time.sleep(0.15 * (attempt + 1))
    log("img proxy fail", url, last)
    return None


def _warm_cover(url):
    """解析完就先把封面拉进缓存，页面渲染时直接命中。"""
    try:
        cache = Handler.IMG_CACHE
        if url in cache or len(cache) >= Handler.IMG_CACHE_MAX:
            return
        got = _fetch_img(url)
        if got:
            if len(cache) >= Handler.IMG_CACHE_MAX:
                cache.clear()
            cache[url] = got
    except Exception:
        pass


def _prefetch(gen, urls):
    """播放列表：后台把每条的画质解析出来，谁先好谁先出现在列表里。

    并发压到 3 且每条错开 1.5~3 s 起步，被 YouTube 判成机器人时退避重试两次。
    """
    def bad(i, note):
        return i, {"ok": True, "locked": True, "best": None, "qualities": [],
                   "size": 0, "note": note}, None

    def one(i):
        u = urls[i]
        if not u:
            return bad(i, "拿不到这条的链接")
        time.sleep(1.5 + (i % 4) * 0.5)        # 错开，别在同一秒里扎堆请求
        last = "解析失败"
        for attempt in range(3):
            try:
                row, st = youtube.probe(u)
                return i, row, st
            except youtube.ParseError as exc:
                last = str(exc)
                if "机器人" not in last:
                    return bad(i, last)
                time.sleep(15 + 30 * attempt)
            except Exception:
                return bad(i, "解析失败")
        return bad(i, last)

    pool = ThreadPoolExecutor(max_workers=PREFETCH_WORKERS)
    futures = []
    try:
        futures = [pool.submit(one, i) for i in range(len(urls))]
        for fu in as_completed(futures):
            try:
                i, row, st = fu.result()
            except Exception:
                continue
            row["i"] = i
            with STATE["lock"]:
                if gen != STATE["gen"]:
                    # 用户又解析了新链接：把还没跑的任务全撤掉，别白烧 CPU
                    for f in futures:
                        f.cancel()
                    return
                STATE["rows"][i] = row
                if st:
                    STATE["streams"][i] = st
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

# Windows 文件名禁用字符，新建/改名时先挡掉再交给系统
_BAD_CHARS = '\\/:*?"<>|'


def _bad_name(name):
    """检查文件夹名，返回错误文案，空串表示合法。"""
    if not name:
        return "名字不能为空"
    if any(c in _BAD_CHARS for c in name):
        return '名字里不能有 \\ / : * ? " < > |'
    if name in (".", ".."):
        return "这个名字不能用"
    if len(name) > 100:
        return "名字太长了"
    return ""


def _videos_dir():
    """Windows 的「视频」文件夹真实位置（用户可能把它挪到别的盘）。

    优先问 Shell：FOLDERID_Videos = {18989B1D-99B5-455B-841C-AB7C74E4DDFC}。
    拿不到就按老规矩猜 %USERPROFILE%\\Videos，再不行退到用户主目录。
    """
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            guid = GUID(
                0x18989B1D, 0x99B5, 0x455B,
                (ctypes.c_ubyte * 8)(0x84, 0x1C, 0xAB, 0x7C, 0x74, 0xE4, 0xDD, 0xFC),
            )
            buf = ctypes.c_wchar_p()
            hr = ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(guid), 0, None, ctypes.byref(buf)
            )
            if hr == 0 and buf.value:
                path = buf.value
                ctypes.windll.ole32.CoTaskMemFree(buf)
                if os.path.isdir(path):
                    return path
        except Exception:
            pass
    home = os.path.expanduser("~")
    guess = os.path.join(home, "Videos")
    return guess if os.path.isdir(guess) else home


def log(*args):
    """唯一允许的日志出口：一律 stderr。"""
    try:
        print("[ytdown]", *args, file=sys.stderr, flush=True)
    except Exception:
        pass


def _ctype_for(path):
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in (
        "application/javascript",
        "application/json",
        "image/svg+xml",
    ):
        ctype += "; charset=utf-8"
    return ctype


class Handler(BaseHTTPRequestHandler):
    server_version = "ytdown/" + VERSION
    protocol_version = "HTTP/1.1"

    # 不往 stdout 写访问日志
    def log_message(self, fmt, *args):
        log("http", self.address_string(), fmt % args)

    def do_HEAD(self):
        self.do_GET(head_only=True)

    # ── POST ───────────────────────────────────────────
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return self._json(400, {"ok": False, "error": "bad json"})

        if path == "/api/parse":
            return self._api_parse(payload)

        if path == "/api/dl/start":
            return self._json(200, self._dl_start(payload))

        if path == "/api/dl/pause":
            return self._json(200, {"ok": True, "st": downloader.ENGINE.pause_all()})

        if path == "/api/dl/resume":
            return self._json(200, {"ok": True, "st": downloader.ENGINE.resume_all()})

        if path == "/api/dl/cancel":
            return self._json(200, {"ok": True, "st": downloader.ENGINE.cancel_all()})

        if path == "/api/open":
            return self._json(200, self._open_dir(payload))

        if path == "/api/settings":
            out = (payload.get("out") or "").strip()
            if out:
                bset.update(out=out)
            return self._json(200, {"ok": True, "settings": bset.load()})
        if path == "/api/pickdir":
            return self._json(200, self._pick_dir(payload))

        if path == "/api/mkdir":
            return self._json(200, self._mkdir(payload))

        if path == "/api/rename":
            return self._json(200, self._rename(payload))

        if path == "/api/rmdir":
            return self._json(200, self._rmdir(payload))

        if path == "/api/deps":
            # 重试：用户把缺的 exe 补进 bin\ 之后在这里重新扫一遍
            d = deps.status()
            downloader.refresh_ffmpeg()
            return self._json(200, {"ok": d["ok"], "deps": d})

        if path == "/api/proxy":
            on = bool(payload.get("on"))
            have = bool(net._proxy())
            if on and not have:
                return self._json(200, {"ok": False, "error": "未检测到代理，工具箱里开启代理后再试"})
            net.use_proxy(on)
            return self._json(200, {"ok": True, "on": on, "have": have})

        return self._json(404, {"ok": False, "error": "no route"})

    @staticmethod
    def _open_dir(payload):
        p = (payload.get("path") or "").strip()
        if not p:
            return {"ok": False, "error": "保存路径为空"}
        try:
            os.makedirs(p, exist_ok=True)
            os.startfile(p)  # noqa: S606 — 本地工具，路径由用户自己填
            return {"ok": True}
        except OSError as exc:
            return {"ok": False, "error": "打不开：%s" % exc}

    @staticmethod
    def _pick_dir(payload):
        """列目录，供页内自绘的文件夹选择器使用。

        不弹系统对话框：箱子里的工具视图一失焦，宿主有可能把它当异常处理，
        而且模态框属于子进程，出问题就是整页崩给你看。改成纯 HTTP 列目录。
        """
        raw = (payload.get("path") or "").strip().strip('"')
        if not raw:
            raw = _videos_dir()
        try:
            cur = os.path.abspath(raw)
        except OSError:
            return {"ok": False, "error": "这个位置不存在"}
        if not os.path.isdir(cur):
            return {"ok": False, "error": "这个位置不存在"}

        dirs = []
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if e.name.startswith("$"):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            dirs.append({"name": e.name, "path": e.path})
                    except OSError:
                        continue
        except OSError as exc:
            return {"ok": False, "error": "打不开这个目录：%s" % exc}

        dirs.sort(key=lambda d: d["name"].lower())
        parent = os.path.dirname(cur)
        if parent == cur:
            parent = ""
        drives = []
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            root = ch + ":\\"
            if os.path.exists(root):
                drives.append({"name": root, "path": root})
        return {"ok": True, "path": cur, "name": os.path.basename(cur) or cur,
                "parent": parent, "dirs": dirs, "drives": drives}

    @staticmethod
    def _mkdir(payload):
        parent = (payload.get("parent") or "").strip()
        name = (payload.get("name") or "").strip()
        bad = _bad_name(name)
        if bad:
            return {"ok": False, "error": bad}
        if not parent or not os.path.isdir(parent):
            return {"ok": False, "error": "要先选中一个文件夹"}
        dest = os.path.join(parent, name)
        if os.path.exists(dest):
            return {"ok": False, "error": "这里已经有同名的了"}
        try:
            os.mkdir(dest)
        except OSError as exc:
            return {"ok": False, "error": "建不了：%s" % exc}
        return {"ok": True, "path": dest, "name": name, "parent": os.path.abspath(parent)}

    @staticmethod
    def _rename(payload):
        src = (payload.get("path") or "").strip()
        name = (payload.get("name") or "").strip()
        bad = _bad_name(name)
        if bad:
            return {"ok": False, "error": bad}
        if not src or not os.path.isdir(src):
            return {"ok": False, "error": "这个位置不存在"}
        _drive, _tail = os.path.splitdrive(os.path.abspath(src))
        if _drive and _tail.strip("\\/") == "":
            return {"ok": False, "error": "盘符不能改名"}
        holder = os.path.dirname(os.path.abspath(src).rstrip("\\/"))
        if not holder or os.path.abspath(holder) == os.path.abspath(src):
            return {"ok": False, "error": "盘符不能改名"}
        if os.path.basename(src) == name:
            return {"ok": True, "path": src, "name": name, "parent": holder}
        dest = os.path.join(holder, name)
        if os.path.exists(dest):
            return {"ok": False, "error": "这里已经有同名的了"}
        try:
            os.rename(src, dest)
        except OSError as exc:
            return {"ok": False, "error": "改不了：%s" % exc}
        return {"ok": True, "path": dest, "name": name, "parent": holder}

    @staticmethod
    def _rmdir(payload):
        """只删空文件夹。里面有东西就让人自己去清，不替用户做主。"""
        src = (payload.get("path") or "").strip()
        if not src:
            return {"ok": False, "error": "没有选中文件夹"}
        if not os.path.isdir(src):
            return {"ok": False, "error": "这个位置不存在"}
        full = os.path.abspath(src).rstrip("\\/")
        _drive, _tail = os.path.splitdrive(full)
        if _drive and _tail.strip("\\/") == "":
            return {"ok": False, "error": "盘符不能删"}
        try:
            if os.listdir(full):
                return {"ok": False, "error": "文件夹里还有东西，先清空再删"}
            os.rmdir(full)
        except OSError as exc:
            return {"ok": False, "error": "删不掉：%s" % exc}
        return {"ok": True, "path": os.path.dirname(full)}

    def _dl_start(self, payload):
        items = payload.get("items") or []
        if not items:
            return {"ok": False, "error": "没有选中任何视频"}
        out = (payload.get("out") or "").strip() or os.path.join(
            os.path.expanduser("~"), "Downloads", "ytdown")
        try:
            os.makedirs(out, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": "保存路径不可用：%s" % exc}

        with STATE["lock"]:
            model = STATE["model"]
            streams = dict(STATE["streams"])

        jobs, miss = [], []
        for it in items:
            i = it.get("i")
            qn = int(it.get("qn") or 0)
            pair = (streams.get(i) or {}).get(qn)
            if not pair or not (pair.get("video") or {}).get("url"):
                miss.append(it.get("title") or ("#%s" % i))
                continue
            jobs.append({"i": i, "title": it.get("title") or "",
                         "qn": qn, "size": it.get("size") or 0,
                         "video": pair["video"], "audio": pair.get("audio") or {}})
        if not jobs:
            return {"ok": False, "error": "解析结果里没有下载地址，重新解析再试"}

        st = downloader.ENGINE.start(
            jobs,
            out_dir=out,
            box=payload.get("box") or "mp4",
            save_cover=payload.get("cover") or False,
            cover=payload.get("coverUrl") or "",
            season_title=payload.get("season") or "",
            multi=bool(model and (model.get("total") or 0) > 1),
        )
        log("download start", len(jobs), "items ->", out,
            ("skip %d" % len(miss)) if miss else "")
        return {"ok": True, "st": st, "skip": miss}

    def _api_parse(self, payload):
        url = (payload.get("url") or "").strip()
        if not url:
            return self._json(400, {"ok": False, "error": "链接为空"})
        try:
            model, cache = youtube.parse(url)
        except youtube.ParseError as exc:
            return self._json(200, {"ok": False, "error": str(exc)})

        rows, streams = {}, {}
        for i, (row, st) in cache.items():
            row["i"] = i
            rows[i] = row
            streams[i] = st
        urls = [""] * len(model["items"])
        for it in model["items"]:
            urls[it["i"]] = it.get("url") or ""

        with STATE["lock"]:
            STATE["model"] = model
            STATE["rows"] = rows
            STATE["streams"] = streams
            STATE["urls"] = urls
            STATE["gen"] += 1
            gen = STATE["gen"]
        log("parse", model["kind"], model["total"], "items")

        # 封面先预热进缓存：页面渲染时直接命中，不必现拉（代理链偶发握手失败就白框）
        cv = model.get("cover") or ""
        if cv:
            threading.Thread(target=_warm_cover, args=(cv,), daemon=True).start()

        # 播放列表：后台把每条的画质都解析出来，边解析边填列表
        if len(urls) > len(rows):
            threading.Thread(target=_prefetch, args=(gen, urls), daemon=True).start()
        return self._json(200, {"ok": True, "model": model})

    @staticmethod
    def _quality_rows(start, end):
        with STATE["lock"]:
            model = STATE["model"]
            rows = dict(STATE["rows"])
        if not model:
            return {"rows": [], "done": 0, "total": 0}

        total = len(model.get("items") or [])
        end = min(end, total) if end > 0 else total
        if start >= end:
            return {"rows": [], "done": len(rows), "total": total}

        return {"rows": [rows[i] for i in range(start, end) if i in rows],
                "done": len(rows), "total": total}

    def do_GET(self, head_only=False):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/settings":
            return self._json(200, {"ok": True, "settings": bset.load()})
        if path == "/api/health":
            d = deps.status()
            return self._json(200, {
                "ok": True,
                "version": VERSION,
                "pid": os.getpid(),
                "proxyHave": bool(net._proxy()),
                "proxyOn": net.proxy_on(),
                "ffmpeg": bool(d["ffmpeg"]["ok"]),
                "deps": d,
            })

        if path == "/api/deps":
            return self._json(200, {"ok": True, "deps": deps.status()})

        if path == "/api/quality":
            q = parse_qs(parsed.query)
            try:
                start = int((q.get("from") or ["0"])[0])
                end = int((q.get("to") or ["0"])[0])
            except ValueError:
                return self._json(400, {"ok": False, "error": "范围参数不对"})
            data = self._quality_rows(start, end)
            return self._json(200, {"ok": True, **data})

        if path == "/api/dl/status":
            snap = downloader.ENGINE.snapshot()
            snap["ffmpeg"] = bool(downloader.FFMPEG)
            return self._json(200, {"ok": True, "st": snap})

        if path == "/api/img":
            return self._api_img(parsed.query)

        if path in ("", "/"):
            path = "/index.html"

        rel = unquote(path).lstrip("/").replace("/", os.sep)
        if ".." in rel.split(os.sep):
            return self._text(403, "forbidden")

        for root in (STATIC, BASE):
            fp = os.path.join(root, rel)
            if os.path.isfile(fp):
                return self._file(fp, head_only)

        return self._text(404, "not found")

    # 封面缓存：同一张图只拉一次。有代理环境下 ytimg 的 TLS 握手会偶发断，
    # 命中缓存就不再冒这个险。封面几百 KB，超上限整批清空即可，不做 LRU。
    IMG_CACHE = {}
    IMG_CACHE_MAX = 64

    def _api_img(self, query):
        """封面图代理。
        YouTube 缩略图直连没问题，但走这里能统一走代理开关，
        并只允许自家域名，避免变成开放代理。"""
        qs = parse_qs(query)
        url = (qs.get("u") or [""])[0]
        if not url.startswith(("http://", "https://")):
            return self._text(400, "bad url")

        host = urlparse(url).hostname or ""
        allowed = ("ytimg.com", "ggpht.com", "googleusercontent.com", "youtube.com")
        if not any(host == d or host.endswith("." + d) for d in allowed):
            return self._text(403, "host not allowed")

        hit = self.IMG_CACHE.get(url)
        if hit:
            ctype, body = hit
        else:
            got = _fetch_img(url)
            if not got:
                return self._text(502, "fetch error")
            ctype, body = got
            if len(self.IMG_CACHE) >= self.IMG_CACHE_MAX:
                self.IMG_CACHE.clear()
            self.IMG_CACHE[url] = (ctype, body)

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _raw(self, code, body, ctype, head_only):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # 开发期禁用缓存，改了前端刷新就生效
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _file(self, fp, head_only):
        try:
            with open(fp, "rb") as f:
                body = f.read()
        except OSError:
            return self._text(500, "read error", head_only)
        self._raw(200, body, _ctype_for(fp), head_only)

    def _json(self, code, obj, head_only=False):
        self._raw(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                  "application/json; charset=utf-8", head_only)

    def _text(self, code, s, head_only=False):
        self._raw(code, s.encode("utf-8"), "text/plain; charset=utf-8", head_only)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        """前端轮询把连接一断就关很常见，别把 ConnectionReset 当异常写进日志。"""
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def _watch_stdin(stop_event, started_at):
    """stdin 只用来记日志，不再当退出信号。

    实测：在箱子宿主里点「解析」（工具进程正在 spawn yt-dlp）时，
    stdin 管道会被关掉（EOF），若照旧当退出信号，工具就在干活当中自杀，
    前端收到 Failed to fetch。箱子真正的关闭走 terminate + 杀整棵进程树
    （toolprocess.cpp 里 closeWriteChannel → 2s → terminate → 1s → TerminateJobObject），
    所以这里放弃 stdin 兜底，改由 _watch_parent 看父进程还在不在。
    """
    try:
        while True:
            data = sys.stdin.buffer.read(1)
            if not data:
                break
    except Exception:
        pass
    log("stdin EOF at %.2fs, ignored (parent watch still active)"
        % (time.time() - started_at))


def _watch_parent(stop_event, ppid):
    """父进程没了就退出，防止箱子异常退出后工具变孤儿。"""
    k32 = None
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
    except Exception:
        pass
    if k32 is None or not ppid:
        return
    STILL_ACTIVE = 259
    while not stop_event.wait(3.0):
        h = k32.OpenProcess(0x1000, False, int(ppid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            continue  # 打不开（权限不足）就不当死亡
        try:
            code = ctypes.c_ulong(0)
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            if ok and code.value != STILL_ACTIVE:
                log("parent %d exited -> shutting down" % ppid)
                stop_event.set()
                return
        finally:
            k32.CloseHandle(h)


def _setup_log_file():
    """日志落到用户目录，文件名按安装目录区分。

    同一台机可能同时装着试装区、dist、箱内三份副本；若都往同一个
    tool.log 追加，会互相占用导致后起的进程起不来。用目录哈希分开。
    """
    try:
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ytdown")
        os.makedirs(base, exist_ok=True)
        key = hashlib.sha1(os.path.abspath(BASE).encode("utf-8")).hexdigest()[:8]
        path = os.path.join(base, "tool-%s.log" % key)
        if os.path.isfile(path) and os.path.getsize(path) >= 2 * 1024 * 1024:
            try:
                os.replace(path, os.path.join(base, "tool-%s.1.log" % key))
            except OSError:
                pass
        sys.stderr = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    except Exception:
        pass


def main():
    # 1) 先绑定监听，拿到系统分配的端口
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(32)
    port = sock.getsockname()[1]

    # 2) 只打印这一行，然后 stdout 永久静默
    sys.stdout.write("PORT=%d\n" % port)
    sys.stdout.flush()

    # 3) 之后所有输出（stderr 与 stdout）都进日志文件
    _setup_log_file()
    sys.stdout = sys.stderr

    log("v%s listening on 127.0.0.1:%d" % (VERSION, port))

    httpd = Server(("127.0.0.1", port), Handler, bind_and_activate=False)
    httpd.socket.close()
    httpd.socket = sock
    httpd.server_address = ("127.0.0.1", port)

    stop_event = threading.Event()

    def _bye(signum, _frame):
        log("signal", signum, "-> shutting down")
        stop_event.set()

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _bye)
            except (OSError, ValueError):
                pass

    threading.Thread(target=_watch_stdin, args=(stop_event, time.time()), daemon=True).start()
    threading.Thread(target=_watch_parent, args=(stop_event, os.getppid()), daemon=True).start()

    def _serve():
        try:
            httpd.serve_forever(poll_interval=0.3)
        except Exception as exc:  # pragma: no cover
            log("serve error", exc)

    t = threading.Thread(target=_serve, daemon=True)
    t.start()

    # 主线程守候退出信号
    while not stop_event.wait(0.5):
        pass

    try:
        httpd.shutdown()
        httpd.server_close()
    except Exception:
        pass
    log("bye")


if __name__ == "__main__":
    main()
