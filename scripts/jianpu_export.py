#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jianpu_export —— 从 MIDI 生成「简谱」PNG（v12.4 新增，PIL 绘制）。

要素对齐人工制谱样式（参考虫虫钢琴/歌谱简谱网）：
  顶部居中歌名；左侧调号(1=X) + 拍号(4/4) + 拍速；右侧作曲者；
  主体为数字简谱：1~7 数字、高低八度加点、时值用下划线(减时线)/延音横线、
  附点，以及小节线与 0 休止符。

用法：
  python jianpu_export.py in.mid -o out.png --title 珊瑚海 --composer 周杰伦
  或由 mp3_to_piano.py 的 --jianpu / --title / --composer 自动调用。

实现说明（诚实边界）：
- 旋律线取「每个起音时刻的最高音」——自动转录的复音墙里，最上层通常是主旋律，
  但副旋律/高音伴奏也会混入；这是"草稿级"简谱，精确分声部需人工精修后再导。
- 简谱写法为首调 movable-do：大调 1=主音；小调用关系大调记谱（1=主音上方小三度）。
- 时值按 1/16 拍网格做「显示用」量化，不修改 MIDI 本身。
- 转录出的密集碎音会让简谱偏碎，建议先用 --quantize 16 --merge-gap 0.10 转录。
"""
import argparse
import os
import sys
from collections import defaultdict

from PIL import Image, ImageDraw, ImageFont

_MAJOR_STEPS = [0, 2, 4, 5, 7, 9, 11]
_MINOR_STEPS = [0, 2, 3, 5, 7, 8, 10]
_PC_NAME = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

_BEATS_PER_ROW = 16      # 每行 16 拍 = 4/4 的 4 小节
_MEAS_BEATS = 4
_W = 1600
_MARGIN_X = 80
_HEADER_H = 170
_ROW_H = 100


def _load_notes(midi_path):
    """读 MIDI → [(start, end, pitch)]，跳过鼓轨。"""
    import pretty_midi
    pm = pretty_midi.PrettyMIDI(midi_path)
    notes = []
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        for n in inst.notes:
            if n.end > n.start:
                notes.append((n.start, n.end, n.pitch))
    try:
        tempo = pm.estimate_tempo()
    except Exception:
        tempo = 120.0
    if not (40.0 <= tempo <= 240.0):
        tempo = 120.0
    # basic-pitch 的拍速估计常偏快一倍或两倍（实测《珊瑚海》真速 73、估出 190）。
    # 显示用拍速倍频折半归一到 [60,160)：190→95，符合人的节拍感。
    while tempo >= 160.0:
        tempo /= 2.0
    while tempo < 60.0:
        tempo *= 2.0
    return notes, tempo


def _estimate_major_tonic(notes):
    """按时长加权估计调性；小调换算成关系大调主音（简谱 1=相对大调）。"""
    weight = defaultdict(float)
    for st, en, p in notes:
        weight[p % 12] += max(0.0, en - st)
    if not weight:
        return 0
    best = None
    for tonic in range(12):
        for steps in (_MAJOR_STEPS, _MINOR_STEPS):
            scale = set((tonic + s) % 12 for s in steps)
            sc = sum(w for p, w in weight.items() if p in scale)
            if best is None or sc > best[0]:
                best = (sc, tonic, steps)
    _sc, tonic, steps = best
    if steps is _MINOR_STEPS:
        tonic = (tonic + 3) % 12   # 关系大调
    return tonic


def _pitch_to_degree(pitch, tonic):
    """音高 → (简谱数字 1~7, 升降记号 ''/'#'/'b')，首调按大调音阶映射。"""
    d = (pitch - tonic) % 12
    for i, s in enumerate(_MAJOR_STEPS):
        if d == s:
            return i + 1, ""
    for i in range(7):
        s = _MAJOR_STEPS[i]
        s2 = _MAJOR_STEPS[i + 1] if i < 6 else 12
        if s < d < s2:
            if d - s == 1:
                return i + 1, "#"
            if s2 - d == 1:
                return ((i + 1) % 7) + 1, "b"
    return 1, ""


def _melody_line(notes):
    """旋律提取：同一起音时刻(±40ms)只保留最高音。返回按时间排序的 [(st,en,pitch)]。"""
    notes = sorted(notes, key=lambda n: (n[0], -n[2]))
    out = []
    i = 0
    while i < len(notes):
        j = i
        while j + 1 < len(notes) and notes[j + 1][0] - notes[i][0] <= 0.04:
            j += 1
        best = max(notes[i:j + 1], key=lambda n: (n[2], n[1] - n[0]))
        out.append(best)
        i = j + 1
    return out


def _build_items(melody, beat):
    """旋律 → 显示条目列表：note/rest + 量化时值(拍) + 八度点 + 数字。"""
    # 八度基准：让全曲中位八度 = 0（不带点），点数 = 相对该基准的八度差
    octs = [int((p[2] - 0) // 12) for p in melody]
    octs_sorted = sorted(octs)
    shift = octs_sorted[len(octs_sorted) // 2] // 1 if octs_sorted else 0
    tonic_oct = None  # 占位

    items = []
    prev_end = None
    for k, (st, en, pitch) in enumerate(melody):
        # 休止：与前一音的间隙（显示用，≥1/4 拍才画）
        if prev_end is not None:
            gap = (st - prev_end) / beat
            gap_q = round(gap * 4) / 4
            if gap_q >= 0.25:
                items.append(dict(kind="rest", beats=min(gap_q, 8.0)))
        # 单旋律显示：本音显示时长不超过下一音的起音（重叠部分不重复计拍），
        # 否则 1040 个碎片音逐个四舍五入会让总拍数虚增、与五线谱行数岔开
        nxt = melody[k + 1][0] if k + 1 < len(melody) else en
        disp = max(0.05, min(en, nxt) - st)
        dur_q = max(0.25, round(disp / beat * 4) / 4)
        deg, acc = _pitch_to_degree(pitch, _TONIC[0])
        oct_dots = int((pitch - _TONIC[0]) // 12) - shift
        items.append(dict(kind="note", beats=dur_q, deg=deg, acc=acc,
                          dots=oct_dots, pitch=pitch))
        prev_end = max(prev_end or st, en)
    return items


def build_jianpu_items(midi_path):
    """统一入口（v12.5）：返回 (items, tempo, tonic)，简谱渲染与五线谱联动共用。"""
    melody, tempo, tonic = analyze_melody(midi_path)
    _TONIC[0] = tonic
    return _build_items(melody, 60.0 / tempo), tempo, tonic


def items_to_positioned(items, beats_per_row=16):
    """把简谱条目流转成绝对拍位 [(start_beat, dur_beats, pitch)]。

    五线谱视图按这些拍位摆放音符，与简谱共用同一条排版流，
    行数、小节、音符位置逐一对齐。
    """
    out = []
    cum = 0.0
    for it in items:
        b = it["beats"]
        if it["kind"] == "note":
            out.append((cum, b, it["pitch"]))
        cum += b
    return out


_TONIC = [0]  # 模块级传递（_build_items 内引用）


def analyze_melody(midi_path):
    """统一旋律分析入口（v12.5）：返回 (melody[(st,en,pitch)], tempo, tonic)。

    简谱与五线谱视图共用此函数，保证两张谱取同一根旋律线、同一拍速，
    可逐行对照。此前两图各画各的（五线谱画全部音符+固定调+120拍，
    简谱画旋律+首调+折半拍速），导致对不上。
    """
    notes, tempo = _load_notes(midi_path)
    if not notes:
        raise RuntimeError("MIDI 无音符")
    tonic = _estimate_major_tonic(notes)
    melody = _melody_line(notes)
    return melody, tempo, tonic


def midi_to_jianpu_png(midi_path, out_png, title=None, composer=None):
    items, tempo, tonic = build_jianpu_items(midi_path)
    beat = 60.0 / tempo

    if not title:
        title = os.path.splitext(os.path.basename(out_png))[0].replace("_简谱", "")

    # ---- 版面计算 ----
    beats_total = 0.0
    for it in items:
        beats_total += it["beats"]
    rows = max(1, int(-(-int(beats_total + _MEAS_BEATS) // _BEATS_PER_ROW)))
    H = _HEADER_H + rows * _ROW_H + 60
    img = Image.new("RGB", (_W, H), "white")
    draw = ImageDraw.Draw(img)

    fp_big = _load_font(46)
    fp_mid = _load_font(30)
    fp_num = _load_font(30)
    fp_small = _load_font(22)

    # ---- 顶部要素 ----
    if title:
        tw = draw.textlength(title, font=fp_big)
        draw.text(((_W - tw) / 2, 18), title, fill="black", font=fp_big)
    key_txt = "1 = %s" % _PC_NAME[tonic]
    draw.text((_MARGIN_X, 84), key_txt, fill="black", font=fp_mid)
    draw.text((_MARGIN_X + 130, 84), "4/4", fill="black", font=fp_mid)
    draw.text((_MARGIN_X + 200, 88), "♩= %d" % round(tempo), fill="black",
              font=fp_small)
    if composer:
        cw = draw.textlength("作曲：%s" % composer, font=fp_small)
        draw.text((_W - _MARGIN_X - cw, 90), "作曲：%s" % composer,
                  fill=(70, 70, 70), font=fp_small)

    # ---- 主体排版 ----
    bw = (_W - 2 * _MARGIN_X) / _BEATS_PER_ROW   # 每拍宽度
    y_num = 0      # 当前行的数字基线（行内逐步填充）
    row = 0
    x = _MARGIN_X
    beats_in_row = 0.0

    def row_origin(r):
        return _HEADER_H + r * _ROW_H

    for idx, it in enumerate(items):
        beats = it["beats"]
        adv = max(beats * bw, 46)   # 极短音也保证可读宽度

        # 换行：本行 16 拍放不下时收尾（补小节线）并换行
        if beats_in_row + beats > _BEATS_PER_ROW + 1e-6:
            _barline(draw, x, row_origin(row))
            row += 1
            x = _MARGIN_X
            beats_in_row = 0.0

        y0 = row_origin(row)
        cy = y0 + 44   # 数字垂直中心

        if it["kind"] == "rest":
            draw.text((x + 4, cy - 18), "0", fill="black", font=fp_num)
        else:
            txt = it["acc"] + str(it["deg"])
            draw.text((x + 4, cy - 18), txt, fill="black", font=fp_num)
            num_w = draw.textlength(txt, font=fp_num)
            # 八度点
            if it["dots"] > 0:
                for k in range(it["dots"]):
                    _dot(draw, x + 4 + num_w / 2, cy - 30 - k * 9)
            elif it["dots"] < 0:
                for k in range(-it["dots"]):
                    _dot(draw, x + 4 + num_w / 2, cy + 30 + k * 9)
            # 时值：下划线（减时线）与附点
            frac = beats - int(beats)
            if beats < 1:
                if abs(frac - 0.75) < 1e-6:
                    _underline(draw, x + 4, cy + 26, min(adv - 10, num_w + 14))
                    _dot(draw, x + 10 + num_w, cy - 10, r=3)
                else:
                    n_ul = 2 if abs(frac - 0.25) < 1e-6 else 1
                    for k in range(n_ul):
                        _underline(draw, x + 4, cy + 26 + k * 7,
                                   min(adv - 10, num_w + 14))
            else:
                n_dash = int(beats) - 1
                for k in range(n_dash):
                    dx = x + adv + k * bw - bw / 2
                    draw.text((dx, cy - 18), "—", fill="black", font=fp_num)
                if abs(frac - 0.5) < 1e-6 and int(beats) >= 1:
                    _dot(draw, x + 10 + num_w, cy - 10, r=3)
                if abs(frac - 0.75) < 1e-6 and int(beats) >= 1:
                    _dot(draw, x + 10 + num_w, cy - 10, r=3)

        # 小节线：跨过 4 拍边界
        prev_b = beats_in_row
        beats_in_row += beats
        x += adv
        if int(prev_b / _MEAS_BEATS) != int(beats_in_row / _MEAS_BEATS) \
                and beats_in_row < _BEATS_PER_ROW - 1e-6:
            _barline(draw, x, y0)

    # 收尾小节线
    _barline(draw, x, row_origin(row))

    img.save(out_png)
    return out_png


def _load_font(size):
    for fp in ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc",
               "C:/Windows/Fonts/simhei.ttf"):
        if os.path.isfile(fp):
            return ImageFont.truetype(fp, size)
    return ImageFont.load_default()


def _dot(draw, cx, cy, r=3):
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill="black")


def _underline(draw, x, y, w):
    draw.rectangle([x, y, x + max(20, w), y + 3], fill="black")


def _barline(draw, x, y0):
    draw.rectangle([x, y0 + 14, x + 2, y0 + 72], fill="black")


def main():
    ap = argparse.ArgumentParser(description="MIDI → 简谱 PNG（草稿级，首调简谱）")
    ap.add_argument("midi", help="输入 .mid")
    ap.add_argument("-o", "--output", required=True, help="输出 PNG 路径")
    ap.add_argument("--title", default=None, help="歌名（默认取输出文件名）")
    ap.add_argument("--composer", default=None, help="作曲者")
    args = ap.parse_args()
    out = midi_to_jianpu_png(args.midi, args.output,
                             title=args.title, composer=args.composer)
    print("已生成简谱:", out)


if __name__ == "__main__":
    main()
