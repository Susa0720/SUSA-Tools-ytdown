"""下载引擎：分段并发 → 拼接 → ffmpeg 合流。

设计要点
- 队列串行：一次只下一集，集内视频切 4 段 + 音频 1 段并发；
- chunk 落成独立文件，暂停/断网/进程被杀后按已完成 chunk 续传；
- 直链有时效，每集开下前重新解析一次（解析结果由 core/youtube.py 提供）；
- 只在合并成功后删临时目录，失败保留现场供续传。

每条流形如 {"url": "...", "backup": ["..."], "http_headers": {...}}。
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import deps
from . import net

VERSION = "0.1.0"
CHUNKS = 4                                  # 同时并发几条连接
CHUNK_SIZE = 4 * 1024 * 1024                # 每段 4MB：暂停时最多损失这一段
BUF = 256 * 1024
BAD_NAME = re.compile(r'[\\/:*?"<>|\r\n\t]+')


# ── ffmpeg 定位 ─────────────────────────────────────────
def find_ffmpeg():
    env = os.environ.get("YTDOWN_FFMPEG")
    if env and os.path.isfile(env):
        return env
    return deps.find("ffmpeg")


FFMPEG = find_ffmpeg()


def refresh_ffmpeg():
    """缺项补齐后刷新缓存（用户点「重试」时调）。"""
    global FFMPEG
    FFMPEG = find_ffmpeg()
    return FFMPEG


# ── 小工具 ──────────────────────────────────────────────
def safe_name(s, limit=80):
    s = BAD_NAME.sub(" ", s or "").strip()
    s = re.sub(r"\s{2,}", " ", s)
    return s[:limit] or "未命名"


def uniq_path(path):
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    for i in range(2, 999):
        p = "%s (%d)%s" % (stem, i, ext)
        if not os.path.exists(p):
            return p
    return "%s (%d)%s" % (stem, int(time.time()), ext)


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.0f%s" % (n, unit)) if unit in ("B", "KB") else ("%.1f%s" % (n, unit))
        n /= 1024.0
    return "%.1fGB" % n


# ── 队列 ────────────────────────────────────────────────
class Engine:
    """全局唯一的下载队列。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = []          # [{i,title,kind,qn,state,got,total,err,...}]
        self.out_dir = ""
        self.save_cover = False
        self.box = ""           # mp4 / mkv
        self.cover = ""         # 合集封面
        self.season_title = ""
        self.multi = False
        self.stop = threading.Event()
        self.pause = threading.Event()
        self.worker = None
        self.speed_win = []     # [(ts, bytes)]
        self.speed_bytes = 0
        self.speed_ts = time.time()
        self.speed = 0.0
        self.msg = ""

    # ── 对外状态 ──
    def snapshot(self):
        with self.lock:
            cur = None
            for j in self.jobs:
                if j["state"] in ("run", "merge"):
                    cur = j
                    break
            done = sum(1 for j in self.jobs if j["state"] == "done")
            total = len(self.jobs)
            got = sum(j["got"] for j in self.jobs)
            size = sum(j["total"] for j in self.jobs)
            rows = [{"i": j["i"], "state": j["state"], "pct": _pct(j), "got": j["got"],
                     "total": j["total"], "err": j.get("err") or ""} for j in self.jobs]
            return {
                "running": bool(self.worker and self.worker.is_alive()),
                "paused": self.pause.is_set(),
                "done": done,
                "total": total,
                "got": got,
                "size": size,
                "speed": round(self.speed, 1),
                "cur": ({"i": cur["i"], "title": cur["title"], "state": cur["state"],
                         "pct": _pct(cur)} if cur else None),
                "msg": self.msg,
                "rows": rows,
            }

    # ── 入队 ──
    def start(self, items, out_dir, box, save_cover, cover, season_title, multi=False):
        self.shutdown()
        self.stop.clear()
        self.pause.clear()
        self.out_dir = out_dir
        self.box = "mkv" if (box or "").lower() == "mkv" else "mp4"
        self.save_cover = bool(save_cover)
        self.cover = cover or ""
        self.season_title = season_title or ""
        self.multi = bool(multi) or len(items) > 1
        self.speed_win = []
        self.speed = 0.0
        self.speed_bytes = 0                 # 每次开新任务重算速度，别累加上一轮的字节
        self.speed_ts = time.time()
        self.msg = ""
        with self.lock:
            self.jobs = []
            for it in items:
                self.jobs.append({
                    "i": it["i"], "title": it.get("title") or "",
                    "kind": it.get("kind") or "ugc",
                    "qn": it.get("qn"),
                    "video": it.get("video") or {},
                    "audio": it.get("audio") or {},
                    "state": "queued", "got": 0, "total": it.get("size") or 0,
                    "err": "",
                })
        self.worker = threading.Thread(target=self._run, name="dl-engine", daemon=True)
        self.worker.start()
        return self.snapshot()

    def shutdown(self):
        self.stop.set()
        w = self.worker
        if w and w.is_alive():
            w.join(timeout=3)
        self.worker = None

    def pause_all(self):
        self.pause.set()
        self.msg = "已暂停"
        return self.snapshot()

    def resume_all(self):
        self.pause.clear()
        self.msg = ""
        return self.snapshot()

    def cancel_all(self):
        self.stop.set()
        self.pause.clear()
        w = self.worker
        if w and w.is_alive():
            w.join(timeout=3)
        self.worker = None
        with self.lock:
            self.jobs = []
        self._purge_tmp()
        self.msg = "已取消"
        return self.snapshot()

    # ── 主循环 ──
    def _run(self):
        try:
            target = self._target_dir()
            os.makedirs(target, exist_ok=True)
            if self.save_cover and self.cover:
                self._save_cover(target)
            while not self.stop.is_set():
                if self.pause.is_set():
                    time.sleep(0.15)
                    continue
                job = self._next()
                if not job:
                    break
                try:
                    self._one(job, target)
                except _Paused:
                    with self.lock:
                        job["state"] = "queued"
                except _Aborted:
                    with self.lock:
                        job["state"] = "queued"
                    break
                except Exception as exc:
                    with self.lock:
                        job["state"] = "fail"
                        job["err"] = str(exc)[:160]
                    self.msg = "失败：%s（%s）" % (job["title"], str(exc)[:60])
            if not self.stop.is_set():
                self.msg = "全部完成"
        finally:
            self.speed = 0.0
            self.worker = None

    def _next(self):
        if self.stop.is_set():
            return None
        with self.lock:
            for j in self.jobs:
                if j["state"] == "queued":
                    j["state"] = "run"
                    return j
        return None

    def _target_dir(self):
        base = self.out_dir or os.path.join(os.path.expanduser("~"), "Downloads", "ytdown")
        if self.season_title and self.multi:
            base = os.path.join(base, safe_name(self.season_title, 60))
        return base

    def total_items(self):
        with self.lock:
            return len(self.jobs)

    def _tmp_root(self):
        return os.path.join(self._target_dir(), ".ytdown_tmp")

    def _purge_tmp(self):
        root = self._tmp_root()
        if os.path.isdir(root):
            shutil.rmtree(root, ignore_errors=True)

    # ── 单集 ──
    def _one(self, job, target):
        video = job.get("video") or {}
        audio = job.get("audio") or {}
        if not video.get("url"):
            raise RuntimeError("没有拿到下载地址（解析结果可能已过期，重新解析再试）")

        work = os.path.join(self._tmp_root(), "j%04d" % job["i"])
        os.makedirs(work, exist_ok=True)

        vpath = os.path.join(work, "video.bin")
        apath = os.path.join(work, "audio.bin")

        total = 0
        plan = [("video", video, vpath)]
        if audio.get("url"):
            plan.append(("audio", audio, apath))
        sizes = {}
        for tag, stream, path in plan:
            n = stream.get("size") or 0            # 解析层已给大小就不再探一次
            if not n:
                n = self._probe_size(stream)
            sizes[tag] = n
            total += n
        with self.lock:
            job["total"] = total
            job["got"] = 0

        for tag, stream, path in plan:
            if self.stop.is_set():
                raise _Aborted()
            self._fetch(stream, path, sizes[tag], job)

        if self.stop.is_set():
            raise _Aborted()

        with self.lock:
            job["state"] = "merge"
        self.msg = "正在合并：%s" % job["title"]
        out = self._merge(job, target, vpath if os.path.isfile(vpath) else None,
                          apath if audio and os.path.isfile(apath) else None)
        shutil.rmtree(work, ignore_errors=True)
        try:                                     # 临时根目录空了就一并收掉
            root = self._tmp_root()
            if os.path.isdir(root) and not os.listdir(root):
                os.rmdir(root)
        except OSError:
            pass
        with self.lock:
            job["state"] = "done"
            job["path"] = out
        self.msg = "已完成：%s" % job["title"]

    @staticmethod
    def _hdrs(stream):
        """请求头：基础头 + 解析层给的 GOOGLEVIDEO 专属头（缺了会 403）。"""
        h = dict(net.BASE_HEADERS)
        h.update(stream.get("http_headers") or {})
        return h

    def _urls_of(self, stream):
        out = [u for u in [stream.get("url")] if u]
        for u in (stream.get("backup") or []):
            if u and u not in out:
                out.append(u)
        return out

    def _probe_size(self, stream):
        """用 Range 探测单条流的真实字节数；主链失败就换备用链。"""
        for url in self._urls_of(stream):
            for _ in range(2):
                try:
                    h = self._hdrs(stream)
                    h["Range"] = "bytes=0-0"
                    r = net.sess().get(url, headers=h, timeout=10,
                                       proxies=net._proxies())
                    if r.status_code not in (200, 206):
                        continue
                    cr = r.headers.get("Content-Range") or ""
                    m = re.search(r"/(\d+)\s*$", cr)
                    if m:
                        return int(m.group(1))
                    n = int(r.headers.get("Content-Length") or 0)
                    if n > 1:
                        return n
                except Exception:
                    continue
        return 0

    def _fetch(self, stream, path, size, job):
        """分段下载一条流。每个分段独立落文件，已完成的分段直接跳过（断点续传）。"""
        urls = self._urls_of(stream)
        if not size:
            size = self._probe_size(stream)
        if not size:
            raise RuntimeError("无法确定文件大小")

        step = CHUNK_SIZE
        spans = []
        pos = 0
        while pos < size:
            end = min(size - 1, pos + step - 1)
            spans.append((pos, end))
            pos = end + 1

        # 统计已经下好的分段
        have = 0
        for i, sp in enumerate(spans):
            cf = "%s.c%d" % (path, i)
            need = sp[1] - sp[0] + 1
            if os.path.isfile(cf) and os.path.getsize(cf) == need:
                have += need
        if have:
            with self.lock:
                job["got"] += have

        def worker(pair):
            i, sp = pair
            if self.stop.is_set() or self.pause.is_set():
                return
            self._pull(stream, urls, i, sp, path, job)

        with ThreadPoolExecutor(max_workers=CHUNKS) as pool:
            list(pool.map(worker, list(enumerate(spans))))

        if self.stop.is_set():
            raise _Aborted()
        if self.pause.is_set():
            raise _Paused()

        def short():
            """还差哪些段（大小不符也算差）。"""
            out = []
            for i, sp in enumerate(spans):
                cf = "%s.c%d" % (path, i)
                need = sp[1] - sp[0] + 1
                if not os.path.isfile(cf) or os.path.getsize(cf) != need:
                    out.append(i)
            return out

        bad = short()
        if bad:                                  # 有缺就只补这几段，再跑一轮
            with ThreadPoolExecutor(max_workers=CHUNKS) as pool:
                list(pool.map(worker, [(i, spans[i]) for i in bad]))
            if self.stop.is_set():
                raise _Aborted()
            if self.pause.is_set():
                raise _Paused()
            bad = short()

        # 全部到位才拼接转正，中途留下的仍是 .cN
        if bad:
            raise RuntimeError("分段不完整（第 %d 段，共 %d 段未完成）" % (bad[0], len(bad)))

        tmp = path + ".cat"
        with open(tmp, "wb") as out:
            for i in range(len(spans)):
                with open("%s.c%d" % (path, i), "rb") as f:
                    shutil.copyfileobj(f, out, 1024 * 1024)
        if os.path.getsize(tmp) != size:
            raise RuntimeError("拼接后大小不符")
        os.replace(tmp, path)
        for i in range(len(spans)):
            try:
                os.remove("%s.c%d" % (path, i))
            except OSError:
                pass

    def _pull(self, stream, urls, idx, span, path, job):
        """下一段：段内续传 + 最多 3 轮重试，断连不再让整单失败。"""
        a, b = span
        need = b - a + 1
        cf = "%s.c%d" % (path, idx)

        for round_no in range(3):
            if self.stop.is_set() or self.pause.is_set():
                return
            have = os.path.getsize(cf) if os.path.isfile(cf) else 0
            if have > need:                       # 上次写坏了，从零重来
                try:
                    os.remove(cf)
                except OSError:
                    pass
                have = 0
            if have == need:
                return
            for url in urls:
                if self.stop.is_set() or self.pause.is_set():
                    return
                h = self._hdrs(stream)
                h["Range"] = "bytes=%d-%d" % (a + have, b)
                try:
                    r = net.sess().get(url, headers=h, timeout=25, stream=True,
                                       proxies=net._proxies())
                    if r.status_code not in (200, 206):
                        continue
                    with open(cf, "ab") as f:
                        left = need - have
                        for buf in r.iter_content(BUF):
                            if not buf:
                                continue
                            if self.stop.is_set() or self.pause.is_set():
                                return
                            if left <= 0:
                                break
                            if len(buf) > left:
                                buf = buf[:left]
                            f.write(buf)
                            left -= len(buf)
                            self._count(len(buf), job)
                    if os.path.getsize(cf) == need:
                        return
                except (_Aborted, _Paused):
                    return
                except Exception:
                    pass
                have = os.path.getsize(cf) if os.path.isfile(cf) else 0
                if have >= need:
                    return
            # 两轮之间退避：1s / 2s / 4s，按 0.25s 粒度切，随时可被打断
            for _ in range(4 * (1 << round_no)):
                if self.stop.is_set() or self.pause.is_set():
                    return
                time.sleep(0.25)
        return

    def _count(self, n, job):
        with self.lock:
            job["got"] += n
            self.speed_bytes += n
            now = time.time()
            dt = now - self.speed_ts
            if dt >= 0.5:
                inst = self.speed_bytes / dt
                if inst > 500 * 1024 * 1024:
                    inst = 500 * 1024 * 1024
                self.speed = inst if self.speed <= 0 else self.speed * 0.55 + inst * 0.45
                self.speed_bytes = 0
                self.speed_ts = now

    def _merge(self, job, target, vpath, apath):
        base = "%0*d %s" % (3, int(job["i"]) + 1, safe_name(job["title"]))
        if apath:
            ext = ".mkv" if self.box == "mkv" else ".mp4"
            out = uniq_path(os.path.join(target, base + ext))
            if not FFMPEG:
                raise RuntimeError("找不到 ffmpeg，无法合并音视频")
            cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                   "-i", vpath, "-i", apath,
                   "-c", "copy", "-map", "0:v:0", "-map", "1:a:0"]
            if ext == ".mp4":
                cmd += ["-movflags", "+faststart"]   # mkv 不认这参数，别塞空串当占位
            cmd.append(out)
            p = subprocess.run(cmd, capture_output=True, timeout=3600)
            if p.returncode != 0:
                raise RuntimeError("ffmpeg 合并失败：%s" % p.stderr.decode("utf-8", "ignore")[:160])
            return out
        out = uniq_path(os.path.join(target, base + ".mp4"))
        shutil.move(vpath, out)
        return out

    def _save_cover(self, target):
        try:
            cv = self.cover.replace("http://", "https://")
            r = net.sess().get(cv, timeout=15, headers=net.BASE_HEADERS,
                               proxies=net._proxies())
            if r.status_code != 200 or not r.content:
                return
            raw = os.path.join(target, "cover.src")
            with open(raw, "wb") as f:
                f.write(r.content)
            out = os.path.join(target, "cover.png")
            if FFMPEG:
                try:
                    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                                    "-i", raw, "-frames:v", "1", out],
                                   capture_output=True, timeout=60)
                except Exception:
                    pass
            if os.path.exists(out) and os.path.getsize(out) > 0:
                os.remove(raw)
                return
            # ffmpeg 不可用或转码失败：留原格式兜底，不丢图
            ext = ".png" if "png" in (r.headers.get("Content-Type") or "") else ".jpg"
            shutil.move(raw, os.path.join(target, "cover" + ext))
        except Exception:
            pass


class _Aborted(Exception):
    pass


class _Paused(Exception):
    pass


def _pct(j):
    t = j.get("total") or 0
    if not t:
        return 0
    return min(100, int(j.get("got", 0) * 100.0 / t))


ENGINE = Engine()
