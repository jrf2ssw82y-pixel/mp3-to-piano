#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简谱文本 -> 钢琴 MP3（mp3-to-piano 的反向链路）。

把「数字简谱」当作输入，解析成旋律事件，写 MIDI(钢琴 program=0)，
再复用 piano_synth 合成真实/内置钢琴音色，最后 ffmpeg 压成 MP3。

──────────────────────────────────────────────────────────────────
简谱文本格式（Jianpu Text Format v1，空格/换行均可分隔 token）：

  头部（均选填，缺省取默认值）：
    1=G#           调号：1 对应的音名(C C# D ... A B / 或 Db Eb 等)。决定音高
    4/4            拍号：每小节拍数/拍的单位(当前仅用前面的「每小节拍数」做小节线校验)
    bpm=95         速度：四分音符每分钟(也可用 ♩=95 / tempo 95)
    # 任意以 # 开头的行是注释，忽略

  音符 token（空格分隔）：
    [升降][1-7][八度][时值]
      · 数字 1-7 = 唱名 do re mi fa sol la si（按 1=调号 的大调音阶推算音高）
      · 升降前缀：#4 升半音 / b7 降半音（可选）
      · 八度后缀：' 高八度（如 3'） / , 低八度（如 3,） / 省略=中音区
      · 时值后缀（默认 1 拍=四分音符）：
            -     每多一个减号 +1 拍  例: 5- =2拍  5-- =3拍  5--- =4拍
            /2    八分音符(0.5拍)      例: 1/2
            /4    十六分音符(0.25拍)   例: 1/4
            .     附点(×1.5拍)         例: 1. =1.5拍
    休止符：0 及同样时值后缀（0 / 0- / 0/2 / 0.）
    小节线：| （仅用于阅读与小节校验，不参与计时；建议每 「每小节拍数」拍插一个）

  示例：
    1=G#
    4/4
    bpm=95
    3 2 1 2 | 3 - - - | 3 2 1 2 | 1 - - - |
    6/2 5/2 3/2 2/2 | 1 - - - |    # 前四个是八分音符(0.5拍)，最后是4拍长音

──────────────────────────────────────────────────────────────────
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

import numpy as np
import pretty_midi

# —— 音名 -> 距 C 的半音数 ——
NOTE_IDX = {
    "C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4, "F": 5,
    "F#": 6, "Gb": 6, "G": 7, "G#": 8, "Ab": 8, "A": 9, "A#": 10, "Bb": 10,
    "B": 11,
}
# 大调音阶相对主音的半音偏移
MAJOR = [0, 2, 4, 5, 7, 9, 11]
IDX_NAME = {v: k for k, v in NOTE_IDX.items() if len(k) == 1}  # 仅自然音名反查


# ───────────────────────── 解析 ─────────────────────────
def parse_jianpu(text):
    """解析简谱文本。

    返回 (events, tonic_idx, bpm, beats_per_measure)
      events: list of (kind, pitch_or_None, beats)
              kind ∈ {'note','rest'}；pitch 为 MIDI 号（rest 为 None）
      tonic_idx: 调式主音半音数(0-11)
      bpm: 四分音符速度
      beats_per_measure: 每小节拍数（拍号分子）
    """
    tonic_idx = 8            # 默认 1=G#（与珊瑚海演示一致）；无头部时回落
    bpm = 95.0
    beats_per_measure = 4
    tokens = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        # 头部行
        m = re.match(r"^1\s*=\s*([A-Ga-g][#b]?)", line)
        if m:
            tonic_idx = NOTE_IDX[m.group(1).capitalize()]
            continue
        m = re.match(r"^(\d+)\s*/\s*(\d+)", line)
        if m:
            beats_per_measure = int(m.group(1))
            continue
        if re.match(r"^(bpm|♩|tempo)\b", line, re.IGNORECASE):
            mm = re.search(r"(\d+(?:\.\d+)?)", line)
            if mm:
                bpm = float(mm.group(1))
            continue
        # 否则按 token 切分（以空白与 | 分隔）
        for tok in re.split(r"\s+|\|", line):
            tok = tok.strip()
            if not tok or tok == "|":
                continue
            # 独立的若干减号（如 "5 - - -"）视为延长前一音符，每根 +1 拍
            if set(tok) == {"-"}:
                if tokens:
                    last = list(tokens[-1])
                    # 把减号拼到前一 token 末尾，交给 _parse_token 统一计时
                    tokens[-1] = (tokens[-1] + tok)
                continue
            tokens.append(tok)

    base = tonic_idx + 12 * 4  # 中音区「1」落在第 4 八度(≈C4 区)
    events = []
    for tok in tokens:
        kind, pitch, beats = _parse_token(tok, base)
        events.append((kind, pitch, beats))
    return events, tonic_idx, bpm, beats_per_measure


def _compute_beats(suffix):
    if "/2" in suffix:
        return 0.5
    if "/4" in suffix:
        return 0.25
    if "-" in suffix:
        return 1.0 + suffix.count("-")
    if "." in suffix:
        return 1.5
    return 1.0


def _parse_token(tok, base):
    if tok[0] == "0":  # 休止符
        return ("rest", None, _compute_beats(tok[1:]))
    i = 0
    acc = 0
    if tok[0] in "#b":
        acc = 1 if tok[0] == "#" else -1
        i = 1
    deg = int(tok[i])
    i += 1
    suffix = tok[i:]
    oct_shift = 0
    if "'" in suffix:
        oct_shift += 1
    if "," in suffix:
        oct_shift -= 1
    beats = _compute_beats(suffix)
    pitch = base + MAJOR[deg - 1] + acc + 12 * oct_shift
    return ("note", pitch, beats)


# ───────────────────────── MIDI ─────────────────────────
def events_to_midi(events, out_midi, bpm=95.0, velocity=82, gap=0.0):
    """把旋律事件写成钢琴 MIDI（program=0）。返回 (out_midi, total_beats)。"""
    pm = pretty_midi.PrettyMIDI(initial_tempo=bpm)
    inst = pretty_midi.Instrument(program=0, name="Acoustic Grand Piano")
    beat_sec = 60.0 / bpm
    t = 0.0
    total = 0.0
    for kind, pitch, beats in events:
        dur = max(beats, 0.125) * beat_sec
        if kind == "note":
            inst.notes.append(pretty_midi.Note(
                velocity=velocity, pitch=int(pitch),
                start=t, end=t + dur - gap))
        t += beats * beat_sec
        total += beats
    pm.instruments.append(inst)
    pm.write(out_midi)
    return out_midi, total


# ───────────────────────── 合成 ─────────────────────────
def _ffmpeg():
    return os.environ.get("FFMPEG_EXE") or "ffmpeg"


def _ensure_dir(p):
    d = os.path.dirname(os.path.abspath(p))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


def jianpu_to_piano(text, out_mp3, soundfont="auto", reverb=0.18,
                    gain=0.9, octave_shift=0, vel=82, png_title=None,
                    composer=None, keep_midi=False):
    """简谱文本 -> 钢琴 MP3。返回输出路径。

    octave_shift: 整体再升/降若干八度(-2..+2)。
    png_title: 若给定，额外渲染一张简谱 PNG（<mp3名>_简谱.png）。
    """
    _ensure_dir(out_mp3)
    events, tonic_idx, bpm, bpm_measure = parse_jianpu(text)
    if not events:
        raise RuntimeError("未能从简谱文本解析出任何音符，请检查格式。")
    # 应用整体八度偏移
    if octave_shift:
        events = [(k, (p + 12 * octave_shift) if p is not None else None, b)
                  for (k, p, b) in events]

    tmp = tempfile.mkdtemp(prefix="jianpu_")
    midi = os.path.join(tmp, "melody.mid")
    events_to_midi(events, midi, bpm=bpm, velocity=vel)

    # 真实采样探测（复用 piano_synth 的自动逻辑）
    sf = None
    if soundfont and str(soundfont).strip().lower() == "auto":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import piano_synth
        found = piano_synth.find_soundfont()
        sf = found
        if found:
            print("[采样] 启用真实钢琴采样:", found)
        else:
            print("[采样] 未找到 .sf2，使用内置 numpy 合成器")
    elif soundfont and str(soundfont).strip().lower() not in ("off", "none", "false"):
        sf = soundfont if os.path.isfile(soundfont) else None

    wav = os.path.join(tmp, "piano.wav")
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import piano_synth
    # 简谱旋律本就干净，关掉碎片清理、用干净连奏参数
    piano_synth.synth_midi_to_wav(
        midi, wav, sr=44100, reverb=reverb, gain=gain, soundfont=sf,
        pedal=True, tail=0.30, clean=False, merge_gap=0.09,
        min_note_len=0.02, vel_smooth=0.0)

    _run([_ffmpeg(), "-y", "-i", wav, "-codec:a", "libmp3lame",
          "-b:a", "192k", out_mp3])

    if keep_midi:
        try:
            shutil.copy2(midi, os.path.splitext(out_mp3)[0] + ".mid")
        except Exception:
            pass

    if png_title is not None:
        try:
            import jianpu_export
            jp = os.path.splitext(out_mp3)[0] + "_简谱.png"
            jianpu_export.midi_to_jianpu_png(
                midi, jp, title=png_title,
                composer=composer or "")
            print("    [简谱] 已渲染简谱 PNG:", jp)
        except Exception as e:
            print("    [简谱] PNG 渲染失败(不影响音频):", e)

    shutil.rmtree(tmp, ignore_errors=True)
    return out_mp3


def _run(cmd):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise RuntimeError("命令失败: %s\n%s" % (
            " ".join(cmd), r.stderr.decode("utf-8", "ignore")[-800:]))


# ───────────────────────── CLI ─────────────────────────
def main():
    ap = argparse.ArgumentParser(
        description="简谱文本 -> 钢琴 MP3（mp3-to-piano 反向链路）")
    ap.add_argument("input", help="简谱文本文件(.txt/.jianpu)，或已写好的 .mid")
    ap.add_argument("-o", "--output", default=None,
                    help="输出 mp3（默认 <输入名>_piano.mp3）")
    ap.add_argument("--soundfont", default="auto",
                    help="auto=自动探测真实采样 / off=内置合成器 / 指定 .sf2 路径")
    ap.add_argument("--reverb", type=float, default=0.18)
    ap.add_argument("--gain", type=float, default=0.9)
    ap.add_argument("--octave", type=int, default=0,
                    help="整体升/降八度数(-2..2)，用于把旋律移调区")
    ap.add_argument("--vel", type=int, default=82, help="力度 0-127")
    ap.add_argument("--title", default=None, help="歌名(用于简谱 PNG)")
    ap.add_argument("--composer", default=None, help="作曲者(用于简谱 PNG)")
    ap.add_argument("--png", action="store_true",
                    help="额外渲染简谱 PNG（与 MP3 同名 _简谱.png）")
    ap.add_argument("--keep-midi", action="store_true", help="保留中间 MIDI")
    args = ap.parse_args()

    out = args.output or (os.path.splitext(args.input)[0] + "_piano.mp3")
    if args.input.lower().endswith(".mid"):
        # 已给 MIDI：直接合成（仍走同一条合成链，便于统一音色）
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import piano_synth
        tmp = tempfile.mkdtemp(prefix="jianpu_mid_")
        wav = os.path.join(tmp, "piano.wav")
        sf = None
        if args.soundfont == "auto":
            sf = piano_synth.find_soundfont()
        elif args.soundfont not in ("off", "none", "false"):
            sf = args.soundfont if os.path.isfile(args.soundfont) else None
        piano_synth.synth_midi_to_wav(
            args.input, wav, sr=44100, reverb=args.reverb, gain=args.gain,
            soundfont=sf, pedal=True, tail=0.30, clean=False)
        _run([_ffmpeg(), "-y", "-i", wav, "-codec:a", "libmp3lame",
              "-b:a", "192k", out])
        shutil.rmtree(tmp, ignore_errors=True)
        print("已合成(由MIDI):", out)
        return

    with open(args.input, "r", encoding="utf-8") as f:
        text = f.read()
    jianpu_to_piano(
        text, out, soundfont=args.soundfont, reverb=args.reverb,
        gain=args.gain, octave_shift=args.octave, vel=args.vel,
        png_title=(args.title if args.png else None),
        composer=args.composer, keep_midi=args.keep_midi)
    print("已合成(由简谱):", out)
    if args.png:
        print("简谱 PNG:", os.path.splitext(out)[0] + "_简谱.png")


if __name__ == "__main__":
    main()
