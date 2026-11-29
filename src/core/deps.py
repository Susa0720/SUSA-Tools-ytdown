# -*- coding: utf-8 -*-
"""外部依赖定位：工具目录 bin\\ 优先，其次 PATH。

三件套缺一不可：
  yt-dlp —— 解析链接、拿直链
  ffmpeg —— 合并音视频（单流视频不需要，但绝大多数档位都是分离流）
  node   —— 解 YouTube 的 n/sig 挑战；缺了画质会掉档甚至拿不到直链

find() 每次都重新扫，用户把 exe 补进 bin\\ 之后点一次「重试」就能恢复，
不需要重启工具。
"""

import os
import shutil

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(BASE, "bin")

# 键 -> 候选文件名（Windows 带 .exe，其他平台不带）
EXES = {
    "ytdlp": ("yt-dlp.exe", "yt-dlp"),
    "ffmpeg": ("ffmpeg.exe", "ffmpeg"),
    "node": ("node.exe", "node"),
}

LABEL = {"ytdlp": "yt-dlp", "ffmpeg": "ffmpeg", "node": "node"}

# 给用户看的放置说明里用得到
BIN_HINT = "bin\\"


def find(name):
    """返回可执行文件全路径，找不到返回空串。"""
    for fn in EXES[name]:
        p = os.path.join(BIN, fn)
        if os.path.isfile(p):
            return p
    for fn in EXES[name]:
        p = shutil.which(fn)
        if p:
            return p
    return ""


def status():
    deps = {}
    missing = []
    for k in EXES:
        p = find(k)
        deps[k] = {"path": p, "ok": bool(p)}
        if not p:
            missing.append(LABEL[k])
    deps["ok"] = not missing
    deps["missing"] = missing
    deps["bin"] = BIN
    return deps
