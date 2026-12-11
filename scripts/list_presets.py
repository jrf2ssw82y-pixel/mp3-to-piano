#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""列出 .sf2 / .sf3 里的全部 preset，配合 --sf2-preset 选音色。

用法：
    python scripts/list_presets.py soundfonts/piano.sf2
    python scripts/list_presets.py soundfonts/GM/FluidR3_GM.sf2 | grep -i koto

为什么要单独一个脚本：渲染器默认只挑「名字含 piano」的预设，
想用别的乐器（如 GM 107=Koto、106=Shamisen、151=Taisho Koto、40=Violin）
必须先知道它的预设编号，再用 --sf2-preset <编号> 指定。

依赖：tinysoundfont（pip install tinysoundfont）。纯读取，不渲染、不改动任何文件。
"""
import glob
import importlib.util
import os
import shutil
import sys


def load_tinysoundfont():
    """加载编译好的 C 扩展（绕开上游 Python 包装层在新版 Python 下的语法问题）。"""
    pyd = None
    for sp in sys.path:
        cand = glob.glob(os.path.join(sp, "tinysoundfont", "_tinysoundfont*.pyd"))
        if cand:
            pyd = cand[0]
            break
    if pyd is None:
        raise SystemExit(
            "找不到 tinysoundfont 扩展，请先：pip install tinysoundfont")
    spec = importlib.util.spec_from_file_location("_tinysoundfont", pyd)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def ensure_ascii_path(path):
    """Windows 下 C 运行时 fopen 用 ANSI 编码，含中文的路径会打不开；
    复制到盘符根目录下的纯 ASCII 缓存目录再加载。"""
    if path.isascii():
        return path
    drive = os.path.splitdrive(os.path.abspath(path))[0] or "C:"
    cache = os.path.join(drive + os.sep, "mp3piano_sf2_cache")
    os.makedirs(cache, exist_ok=True)
    dst = os.path.join(cache, os.path.basename(path))
    if not os.path.isfile(dst) or os.path.getsize(dst) != os.path.getsize(path):
        shutil.copy2(path, dst)
    return dst


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    ts = load_tinysoundfont()
    for path in sys.argv[1:]:
        if not os.path.isfile(path):
            print("!! 文件不存在: %s" % path)
            continue
        try:
            sf = ts.SoundFont(ensure_ascii_path(path))
        except Exception as exc:  # noqa: BLE001
            print("!! 加载失败 %s -> %s" % (path, exc))
            continue
        count = sf.get_preset_count()
        print("=== %s : %d 个 preset ===" % (os.path.basename(path), count))
        for i in range(count):
            try:
                name = sf.get_preset_name(i)
            except Exception:  # noqa: BLE001
                name = "<读取失败>"
            print("  [%3d] %s" % (i, name))
        print()


if __name__ == "__main__":
    main()
