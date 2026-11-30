# -*- coding: utf-8 -*-
"""YouTube 解析层：调 bin\\yt-dlp.exe -J，归一成前端能吃的模型。

画质只认两档：1080p、720p，且只取 avc1（H.264）。同高度没有 60fps 版本时
取该高度的 30fps 版本，标签如实标 1080p / 720p。

音轨固定取原声：YouTube 的第二轨是自动配音（language_preference 更低），
不参与选择；原声里优先 m4a，其次码率高者。

只用 https 直链：m3u8 / manifest 那种（filesize 为 0 的 233-0 之类）和
storyboard 全部排除，所以每个入选档都有真实字节数。
"""

import json
import re
import subprocess

from . import deps
from . import net

CREATE_NO_WINDOW = 0x08000000

TIERS = (1080, 720)          # 顺序即优先级：能上 1080 就不给 720


class ParseError(Exception):
    pass


def _exe():
    p = deps.find("ytdlp")
    if not p:
        raise ParseError("缺少 yt-dlp.exe，请放进工具的 bin\\ 目录后点重试")
    return p


def _run(url, flat=False, timeout=150):
    cmd = [_exe(), "-J", "--no-warnings", "--ignore-config"]
    cmd += ["--flat-playlist"] if flat else ["--no-playlist", "--skip-download"]
    node = deps.find("node")
    if node:
        cmd += ["--js-runtimes", "node:" + node]
    if net.proxy_on():
        p = net._proxy()
        if p:
            cmd += ["--proxy", p]
    cmd.append(url)

    try:
        run = subprocess.run(cmd, capture_output=True, timeout=timeout,
                             creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise ParseError("解析超时（%d 秒），稍后重试或换个代理出口" % timeout)
    except OSError as exc:
        raise ParseError("调不起 yt-dlp：%s" % exc)

    text = run.stdout.decode("utf-8", "replace").strip()
    err = run.stderr.decode("utf-8", "replace")
    if not text or text == "null":
        # yt-dlp 取失败时会往 stdout 打一个 null，真正的原因在 stderr
        raise ParseError(_friendly(err))
    try:
        data = json.loads(text)
    except ValueError:
        raise ParseError("yt-dlp 输出不是 JSON：%s" % text[:160])
    if not data:
        raise ParseError(_friendly(err))
    return data


def _friendly(err):
    e = (err or "").strip()
    low = e.lower()
    if "no supported javascript runtime" in low:
        return "缺少 node.exe，放回 bin\\ 目录后点重试"
    if "not a bot" in low or "confirm you" in low:
        return "被 YouTube 判成机器人（请求太密），歇一会儿再试"
    if "unviewable" in low:
        return "这是 YouTube 自动生成的 Mix / 电台列表（list=RD…），列不出来；贴带 v= 的完整链接，或只贴单个视频"
    if "private video" in low or "sign in" in low or "confirm your age" in low:
        return "视频不公开或需要登录，本工具不做登录"
    if "not available in your country" in low or "geo" in low and "restrict" in low:
        return "该视频在当前出口地区不可用，换个代理出口再试"
    if "unsupported url" in low:
        return "不是可识别的 YouTube 链接"
    if "failed to resolve" in low or "proxy" in low and "error" in low or "urlopen error" in low:
        return "连不上 YouTube：检查代理开关与出口"
    lines = [x for x in e.splitlines() if x.strip()]
    return "解析失败：%s" % (lines[-1][:180] if lines else "yt-dlp 没有输出")


# ── 格式挑选 ────────────────────────────────────────────
def _is_video(f):
    return (f.get("protocol") == "https" and f.get("url")
            and f.get("vcodec") not in (None, "none"))


def _is_audio(f):
    return (f.get("protocol") == "https" and f.get("url")
            and f.get("vcodec") in (None, "none")
            and f.get("acodec") not in (None, "none"))


def _size_of(f):
    return int(f.get("filesize") or f.get("filesize_approx") or 0)


def _pick_audio(formats):
    auds = [f for f in formats if _is_audio(f)]
    if not auds:
        return None
    auds.sort(key=lambda f: (f.get("language_preference") or 0,
                             "mp4a" in (f.get("acodec") or ""),
                             f.get("abr") or 0), reverse=True)
    a = auds[0]
    return {
        "url": a.get("url"),
        "backup": [],
        "http_headers": a.get("http_headers") or {},
        "size": _size_of(a),
        "format_id": a.get("format_id"),
        "ext": a.get("ext") or "m4a",
    }


def _pick_tiers(formats, duration):
    vids = [f for f in formats if _is_video(f)]
    out = []
    for h in TIERS:
        cands = [f for f in vids if int(f.get("height") or 0) == h
                 and str(f.get("vcodec") or "").startswith("avc1")]
        if not cands:
            continue
        cands.sort(key=lambda f: (f.get("fps") or 0, _size_of(f)), reverse=True)
        f = cands[0]
        fps = int(f.get("fps") or 0)
        size = _size_of(f)
        tbr = f.get("tbr") or 0
        bw = int(round(tbr * 1000)) if tbr else (int(size * 8 / duration) if duration and size else 0)
        out.append({
            "id": h,
            "label": ("%dp60" % h) if fps >= 50 else ("%dp" % h),
            "code": "avc1",
            "w": int(f.get("width") or 0),
            "h": h,
            "fps": fps,
            "bandwidth": bw,
            "size": size,
            "format_id": f.get("format_id"),
            "url": f.get("url"),
            "backup": [],
            "http_headers": f.get("http_headers") or {},
            "ext": f.get("ext") or "mp4",
        })
    return out


def _quality(info):
    """一份 info → (前端要的 quality 行, {档位: {video, audio}})。"""
    fmt = info.get("formats") or []
    duration = info.get("duration") or 0
    tiers = _pick_tiers(fmt, duration)
    if not tiers:
        return ({"ok": True, "locked": True, "best": None, "qualities": [],
                 "size": 0, "note": "这条视频没有 1080p / 720p 的 avc1 档"}, {})

    audio = _pick_audio(fmt)
    asize = audio["size"] if audio else 0
    quals, streams = [], {}
    for t in tiers:
        quals.append({"id": t["id"], "label": t["label"], "code": t["code"],
                      "w": t["w"], "h": t["h"], "bandwidth": t["bandwidth"],
                      "size": t["size"]})
        streams[t["id"]] = {
            "video": {k: t[k] for k in ("url", "backup", "http_headers", "size", "format_id", "ext")},
            "audio": audio,
        }
    best = tiers[0]
    row = {"ok": True, "locked": False, "best": best["id"], "qualities": quals,
           "size": best["size"] + asize, "asize": asize}
    return row, streams


# ── 对外 ────────────────────────────────────────────────
_LIST_RE = re.compile(r"[?&]list=([A-Za-z0-9_-]+)")
_VID_RE = re.compile(r"[?&]v=([A-Za-z0-9_-]{6,})")
_SHORT_RE = re.compile(r"/shorts/([A-Za-z0-9_-]{6,})")


def _list_id(url):
    m = _LIST_RE.search(url)
    return m.group(1) if m else ""


def _video_id(url):
    m = _VID_RE.search(url) or _SHORT_RE.search(url)
    return m.group(1) if m else ""


def _is_radio_list(url):
    """RD 开头的是 YouTube 自动生成的 Mix / 电台列表（RDxxx、RDMM、RDCMUC…）。

    这类列表 yt-dlp 打不开，YouTube 直接回 `This playlist type is unviewable`，
    所以不能当普通播放列表去列条目。
    """
    return _list_id(url).startswith("RD")


def _looks_like_playlist(url):
    """带 list= 就算播放列表，不管有没有 v=；电台列表有 v= 时按单视频。"""
    if _is_radio_list(url) and _video_id(url):
        return False
    return bool(_list_id(url)) or "/playlist" in url.lower()


def _entry_url(e):
    u = e.get("url") or e.get("webpage_url") or ""
    if not u and e.get("id"):
        u = "https://www.youtube.com/watch?v=" + e["id"]
    return u


def _jpg_thumb(u):
    """封面统一换成 jpg。

    yt-dlp 给的最高档常常是 `vi_webp/.../maxresdefault.webp`，
    箱子里的 QtWebEngine 渲染 webp 背景图会空白，而 jpg 那一档同样存在。
    """
    u = (u or "").replace("/vi_webp/", "/vi/")
    return u[:-5] + ".jpg" if u.endswith(".webp") else u


def _parse_single(url):
    """单视频（含 Shorts）。"""
    info = _run(url)
    if not info.get("formats"):
        raise ParseError("没有拿到可下载的格式")

    row, streams = _quality(info)
    model = {"kind": "shorts" if "/shorts/" in url else "video",
             "title": info.get("title") or "",
             "up": info.get("uploader") or info.get("channel") or "",
             "cover": _jpg_thumb(info.get("thumbnail")),
             "total": 1, "vipCount": 0, "url": url,
             "items": [{"i": 0, "idx": 1,
                        "title": info.get("title") or "",
                        "duration": info.get("duration") or 0,
                        "id": info.get("id") or "",
                        "url": info.get("webpage_url") or url}]}
    return model, {0: (row, streams)}


def parse(url):
    """返回 (model, cache)；cache = {i: (quality_row, streams)}，播放列表为空。"""
    url = (url or "").strip()
    if not url:
        raise ParseError("链接为空")

    if _looks_like_playlist(url):
        lid = _list_id(url)
        target = ("https://www.youtube.com/playlist?list=" + lid) if lid else url
        try:
            info = _run(target, flat=True)
        except ParseError:
            # 列表打不开但链接里有 v=（私密列表、被删的列表…）→ 退回单视频
            if _video_id(url):
                return _parse_single(url)
            raise
        cur = _video_id(url)
        entries = [e for e in (info.get("entries") or []) if e]
        items = []
        for n, e in enumerate(entries):
            items.append({"i": n, "idx": n + 1,
                          "title": e.get("title") or "未命名",
                          "duration": e.get("duration") or 0,
                          "id": e.get("id") or "",
                          "url": _entry_url(e),
                          "cur": bool(cur) and e.get("id") == cur})
        if not items:
            raise ParseError("播放列表里没有条目")
        cover = info.get("thumbnail") or ""
        if not cover:
            for e in entries:                       # 列表页没有封面就拿第一条的
                ths = e.get("thumbnails") or []
                if ths and ths[-1].get("url"):
                    cover = ths[-1]["url"]
                    break
        model = {"kind": "playlist",
                 "title": info.get("title") or "",
                 "up": info.get("uploader") or info.get("channel") or "",
                 "cover": _jpg_thumb(cover),
                 "total": len(items), "vipCount": 0, "url": url,
                 "cur": cur, "items": items}
        return model, {}

    return _parse_single(url)


def probe(url):
    """播放列表里某一条补画质（再走一次 -J）。"""
    info = _run(url)
    if not info.get("formats"):
        raise ParseError("没有拿到可下载的格式")
    return _quality(info)
