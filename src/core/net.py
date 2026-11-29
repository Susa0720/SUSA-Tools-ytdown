# -*- coding: utf-8 -*-
"""网络基础层：会话 + 代理开关。

从 bilidown 的 core/api.py 抽出来的公共部分，跟站点无关：
  - 线程内独立 Session（requests.Session 不保证线程安全）
  - 代理只认工具自己的开关，不吃系统代理 / 环境变量
  - 代理地址优先读箱子设置 <箱子根>/data/shell.json 的 proxyType / proxyAddr，
    读不到再退回箱子注入的环境变量 SUSA_PROXY
"""

import json
import os
import threading
import time

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "*/*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_tls = threading.local()


def sess():
    s = getattr(_tls, "s", None)
    if s is None:
        s = requests.Session()
        s.trust_env = False          # 不吃系统代理/环境变量，代理只听工具的开关
        s.headers.update(BASE_HEADERS)
        _tls.s = s
    return s


def _shell_root():
    """从工具目录往上找箱子根（有 data/shell.json 的那一级）。"""
    here = os.path.dirname(os.path.abspath(__file__))      # .../tools/<id>/core
    cur = os.path.dirname(here)                            # .../tools/<id>
    for _ in range(4):
        cur = os.path.dirname(cur)
        if not cur or cur == os.path.dirname(cur):
            break
        if os.path.isfile(os.path.join(cur, "data", "shell.json")):
            return cur
    return ""


_PX = {"t": 0.0, "v": None}


def _proxy():
    """当前可用代理。

    环境变量 SUSA_PROXY 是工具**启动时**由箱子注入的，用户在工具箱里
    改完代理不会传播到已经在跑的进程。所以这里优先读箱子自己的设置
    文件 data/shell.json，读不到再退回环境变量。
    """
    now = time.time()
    if now - _PX["t"] < 1.0:
        return _PX["v"]
    val = None
    root = _shell_root()
    if root:
        try:
            with open(os.path.join(root, "data", "shell.json"), "r", encoding="utf-8") as fh:
                cfg = (json.load(fh) or {}).get("settings") or {}
            typ = str(cfg.get("proxyType") or "none")
            addr = str(cfg.get("proxyAddr") or "").strip()
            if typ in ("http", "socks5") and addr:
                val = typ + "://" + addr
        except (OSError, ValueError):
            val = None
        if val is None:
            p = (os.environ.get("SUSA_PROXY") or "").strip()
            val = p or None
    else:
        p = (os.environ.get("SUSA_PROXY") or "").strip()
        val = p or None
    _PX["t"] = now
    _PX["v"] = val
    return val


_USE_PROXY = None          # None = 跟随环境：有代理地址就默认开


def use_proxy(on):
    global _USE_PROXY
    _USE_PROXY = bool(on)


def proxy_on():
    if _USE_PROXY is None:
        return bool(_proxy())
    return bool(_USE_PROXY)


def _proxies():
    """开关关着就显式直连。

    requests 默认 trust_env=True，会自己捡 HTTP_PROXY / HTTPS_PROXY，
    在 Windows 上还会去读「Internet 选项」里的系统代理。那样「工具里没开
    代理」就不等于直连了。这里显式给出空值覆盖掉，代理只认自己的开关。
    """
    if not proxy_on():
        return {"http": None, "https": None}
    p = _proxy()
    return {"http": p, "https": p} if p else {"http": None, "https": None}


def get(url, timeout=15, headers=None, **kw):
    h = dict(BASE_HEADERS)
    if headers:
        h.update(headers)
    return sess().get(url, headers=h, timeout=timeout, proxies=_proxies(), **kw)
