# -*- coding: utf-8 -*-
"""本机小配置：保存路径等，落盘到 %LOCALAPPDATA%\\ytdown\\settings.json

为什么不放 localStorage：箱子给工具分配的是随机端口，页面 origin 每次都不同
（http://127.0.0.1:<随机端口>），localStorage 天然按 origin 隔离，等于每次都是空的。
"""

import json
import os


def data_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "ytdown")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def _file():
    return os.path.join(data_dir(), "settings.json")


def load():
    try:
        with open(_file(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save(d):
    try:
        os.makedirs(data_dir(), exist_ok=True)
        p = _file()
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def update(**kw):
    d = load()
    d.update({k: v for k, v in kw.items() if v is not None})
    save(d)
    return d
