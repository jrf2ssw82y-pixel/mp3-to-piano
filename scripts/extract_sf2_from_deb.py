#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 .deb 安装包里抽出 .sf2 / .sf3 音源。

为什么需要它：从 Debian 镜像下 GM 音源是最快的路子（见 SKILL.md），
但 .deb 是 ar 归档 —— Windows Git Bash 里通常既没有 `ar` 也没装 7z，
用这个纯 Python 脚本最省事。

用法：
    python scripts/extract_sf2_from_deb.py <下载的.deb> [输出目录=当前目录]

例：
    python scripts/extract_sf2_from_deb.py fluid-soundfont-gm_3.1-6_all.deb soundfonts/
"""
import io
import os
import sys
import tarfile


def read_ar(path):
    """解析 ar 归档，返回 (原始字节, [(成员名, 数据起点, 长度), ...])。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:8] != b"!<arch>\n":
        raise SystemExit("不是 ar 归档（.deb 应以 !<arch> 开头）")
    off = 8
    entries = []
    while off + 60 <= len(data):
        header = data[off:off + 60]
        name = header[0:16].decode("ascii", "replace").strip()
        size = int(header[48:58].decode("ascii").strip() or 0)
        start = off + 60
        entries.append((name, start, size))
        # ar 成员数据按偶数对齐
        off = start + size + (size % 2)
    return data, entries


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    deb = sys.argv[1]
    outdir = sys.argv[2] if len(sys.argv) > 2 else "."
    if not os.path.isfile(deb):
        raise SystemExit("文件不存在: %s" % deb)

    data, entries = read_ar(deb)
    found = []
    for name, start, size in entries:
        print("  成员: %-24s %d B" % (name, size))
        if not name.startswith("data.tar"):
            continue
        blob = data[start:start + size]
        with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
            for member in tar.getmembers():
                if not member.name.lower().endswith((".sf2", ".sf3")):
                    continue
                os.makedirs(outdir, exist_ok=True)
                out = os.path.join(outdir, os.path.basename(member.name))
                src = tar.extractfile(member)
                with open(out, "wb") as dst:
                    dst.write(src.read())
                found.append(out)
                print("  ✔ 抽出 %s (%.1f MB)" % (out, os.path.getsize(out) / 1048576))

    if not found:
        raise SystemExit("!! 该 .deb 里没有 .sf2/.sf3")
    print("\n完成，把音源放到 soundfonts/ 下即可用 --soundfont 指定。")


if __name__ == "__main__":
    main()
