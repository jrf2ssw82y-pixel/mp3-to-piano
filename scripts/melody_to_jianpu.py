#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""旋律( MIDI / MusicXML )-> 简谱文本（与 jianpu_to_piano.py 配套，形成闭环）。

把一段旋律导出成 jianpu_to_piano 能直接吃的简谱文本：
  - 自动估计调号(1=X)与速度(bpm)
  - 每个音符换算成唱名(1-7) + 八度(' / ,) + 时值后缀(- / /2 / .)
  - 按每 4 拍插小节线 |，token 每 16 个换行，便于阅读与手改

用法：
  python melody_to_jianpu.py in.mid  -o out.jianpu.txt
  python melody_to_jianpu.py in.musicxml --merge-gap 0.18 -o out.jianpu.txt
"""
import argparse
import os
import sys
import tempfile

import pretty_midi

MAJOR = [0, 2, 4, 5, 7, 9, 11]
IDX_NAME = {v: k for k, v in
            {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5,
             "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}.items()}


def _load_notes(path):
    if path.lower().endswith((".xml", ".musicxml")):
        # 通过临时 MIDI 中转（pretty_midi 直接吃 musicxml 不稳）
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import score_export
        mid = os.path.join(tempfile.mkdtemp(), "m.mid")
        score_export.musicxml_to_midi(path, mid)
        path = mid
    pm = pretty_midi.PrettyMIDI(path)
    notes = []
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        for n in inst.notes:
            notes.append((n.start, n.end, n.pitch))
    notes.sort()
    return notes


def _melody(notes, merge_gap=0.12):
    """取「每个起音时刻最高音」作为主旋律，并合并极近的同音重击。"""
    if not notes:
        return []
    # 按起音分组，每组取最高音
    groups = []
    cur = [notes[0]]
    for n in notes[1:]:
        if n[0] - cur[-1][0] < 0.02:
            cur.append(n)
        else:
            groups.append(cur)
            cur = [n]
    groups.append(cur)
    mel = [(g[0][0], max(x[1] for x in g), max(x[2] for x in g)) for g in groups]
    # 合并极近同音
    out = []
    for st, en, p in mel:
        if out and out[-1][2] == p and st - out[-1][1] < merge_gap:
            out[-1] = (out[-1][0], max(out[-1][1], en), p)
        else:
            out.append((st, en, p))
    return out


def _pitch_to_token(pitch, base):
    semis = pitch - base
    octv = semis // 12
    rem = semis % 12
    best_d, best_off = 1, MAJOR[0]
    for d in range(1, 8):
        if abs(MAJOR[d - 1] - rem) < abs(best_off - rem):
            best_d, best_off = d, MAJOR[d - 1]
    acc = rem - best_off
    mark = "#" if acc > 0 else ("b" if acc < 0 else "")
    oct_mark = "'" if octv > 0 else ("," if octv < 0 else "")
    return "%s%d%s" % (mark, best_d, oct_mark)


def _dur_to_suffix(beats):
    beats = max(0.25, round(beats * 4) / 4)  # 量化到 1/4 拍网格
    if abs(beats - 0.25) < 1e-6:
        return "/4"
    if abs(beats - 0.5) < 1e-6:
        return "/2"
    if abs(beats - 1.5) < 1e-6:
        return "."
    if abs(beats - 1.0) < 1e-6:
        return ""
    # 整数拍 -> 减号延长
    n = int(round(beats))
    return "-" * (n - 1)


def melody_to_jianpu(path, merge_gap=0.12, beats_per_measure=4, tokens_per_line=16):
    notes = _load_notes(path)
    if not notes:
        raise RuntimeError("文件无音符")
    # 估计调号与速度：取旋律里最常出现的音级作主音候选
    from collections import Counter
    pc = Counter(n[2] % 12 for n in notes)
    tonic_pc = pc.most_common(1)[0][0]
    base = tonic_pc + 12 * 4
    try:
        tempo = pretty_midi.PrettyMIDI(path).estimate_tempo() if not \
            path.lower().endswith(".mid") else pretty_midi.PrettyMIDI(path).estimate_tempo()
    except Exception:
        tempo = 95.0
    beat = 60.0 / tempo

    mel = _melody(notes, merge_gap=merge_gap)
    tokens = []
    cum = 0.0
    last_bar = 0
    for st, en, p in mel:
        # 小节线：跨过整小节边界时插入
        while cum >= last_bar + beats_per_measure:
            tokens.append("|")
            last_bar += beats_per_measure
        tokens.append(_pitch_to_token(p, base))
        dur = max(0.25, round((en - st) / beat * 4) / 4)
        suf = _dur_to_suffix(dur)
        if suf:
            tokens[-1] += suf
        cum += dur
    tokens.append("|")

    # 换行排版
    lines = []
    buf = []
    for t in tokens:
        buf.append(t)
        if len(buf) >= tokens_per_line:
            lines.append(" ".join(buf))
            buf = []
    if buf:
        lines.append(" ".join(buf))

    header = ["1=%s" % IDX_NAME.get(tonic_pc, "C"),
              "%d/4" % beats_per_measure,
              "bpm=%d" % int(round(tempo))]
    text = "\n".join(header) + "\n\n" + "\n".join(lines) + "\n"
    return text, IDX_NAME.get(tonic_pc, "C"), int(round(tempo))


def main():
    ap = argparse.ArgumentParser(description="旋律 -> 简谱文本")
    ap.add_argument("input", help="MIDI 或 MusicXML")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--merge-gap", type=float, default=0.12)
    ap.add_argument("--bpm-measure", type=int, default=4)
    args = ap.parse_args()
    out = args.output or (os.path.splitext(args.input)[0] + ".jianpu.txt")
    text, tonic, tempo = melody_to_jianpu(
        args.input, merge_gap=args.merge_gap,
        beats_per_measure=args.bpm_measure)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    print("已导出简谱文本:", out)
    print("调号 1=%s  速度 bpm=%d" % (tonic, tempo))


if __name__ == "__main__":
    main()
