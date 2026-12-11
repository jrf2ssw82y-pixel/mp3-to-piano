#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""MIDI -> 钢琴音色 WAV 合成器（纯 numpy，无需 SoundFont / fluidsynth）。

采用加法合成 + 钢琴声学特征建模：
  - 多谐波结构（含轻微 inharmonicity，模拟钢琴弦刚度）
  - 指数衰减包络（低音衰减慢、高音衰减快）
  - 击弦瞬态噪声（attack click）
  - 轻量卷积混响（增加空间感）
可选：若系统已安装 fluidsynth 且提供 --soundfont，则用真实钢琴采样合成。
"""
import argparse
import os
import shutil
import tempfile

import numpy as np
import soundfile as sf
import pretty_midi


def _ensure_ascii_path(soundfont):
    """Windows 上 C 运行时 fopen 用 ANSI 编码，含中文（如用户名含中文）的 SF2
    路径——包括其所在目录——会打不开导致加载失败。本函数把 SF2 复制到「完全 ASCII」
    的缓存目录再返回新路径，让 tinysoundfont/fluidsynth 能正常加载。

    关键坑：不能用 tempfile.gettempdir()，因为它在中文用户名下会解析成含中文的路径
    （如 C:\\Users\\用户名\\AppData\\Local\\Temp），复制过去照样打不开。
    因此改用「SF2 所在盘符根目录下的固定缓存目录」优先，并备若干 ASCII 回退目录。

    用固定缓存目录名（非 mkdtemp）避免多次运行累积残留临时文件。
    复制失败时退回原路径，交给下层函数给出清晰报错。
    """
    if getattr(soundfont, "isascii", lambda: False)() and os.path.isfile(soundfont):
        return soundfont
    drive = os.path.splitdrive(os.path.abspath(soundfont))[0]
    if not drive:
        drive = "C:"
    sep = os.sep
    candidates = [
        drive + sep + "mp3piano_sf2_cache",                       # SF2 所在盘根（优先，必为 ASCII）
        "C:" + sep + "mp3piano_sf2_cache",
        "C:" + sep + "Windows" + sep + "Temp" + sep + "mp3piano_sf2_cache",
    ]
    for base in candidates:
        try:
            os.makedirs(base, exist_ok=True)
            dst = os.path.join(base, "soundfont.sf2")
            shutil.copy2(soundfont, dst)
            if dst.isascii():   # 防御：复制后路径确实全 ASCII 才采用
                return dst
        except Exception:  # noqa: BLE001  该候选目录不可写 → 试下一个
            continue
    return soundfont


def find_soundfont():
    """自动探测常见位置的真实钢琴 SoundFont(.sf2)，返回首个找到的绝对路径或 None。

    探测顺序：技能 scripts/ 同级 soundfonts/ → 技能根目录 soundfonts/ →
    当前工作目录 → 当前工作目录的 soundfonts/。
    找不到返回 None，调用方会回退到内置 numpy 合成器（结果仍可用，仅非采样音色）。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, "..", "soundfonts"),
        os.path.join(here, "soundfonts"),
        os.getcwd(),
        os.path.join(os.getcwd(), "soundfonts"),
    ]
    for d in candidates:
        if os.path.isdir(d):
            sf2 = [f for f in os.listdir(d) if f.lower().endswith(".sf2")]
            if sf2:
                return os.path.join(d, sorted(sf2)[0])
    return None


def _decay_time(freq: float) -> float:
    """基频(h=1)衰减常数：低音长、高音短（经验公式）。"""
    return float(np.clip(3.2 * (220.0 / freq) ** 0.35, 0.5, 5.0))


def _piano_note(freq: float, dur: float, sr: int, velocity: float,
                sustain: float = 1.0) -> np.ndarray:
    """单音钢琴合成：逐谐波独立衰减 + 松键后延音尾巴。

    关键一：高次谐波衰减远快于基频（frequency-dependent damping）——这是真钢琴
    与电子琴/加法合成器最本质的区别。共用一条包络会让频谱静止 → 电子味。
    关键二：音符不在时值处硬切，而是继续渲染一段"松键后余响"（sustain 尾巴），
    模拟延音踏板/琴弦自然共鸣——否则转录出的碎音符之间全是死寂，听感断断续续。
    """
    base_decay = _decay_time(freq)
    # 尾巴长度：与音区相关（低音余响长），受 sustain 系数控制
    tail = float(np.clip(base_decay * 0.6, 0.25, 1.6)) * float(np.clip(sustain, 0.0, 2.0))
    n_key = max(int(dur * sr), 1)          # 按住琴键的段
    n = n_key + int(tail * sr)             # 总渲染长度 = 按键 + 余响
    t = np.arange(n) / sr
    attack = max(int(0.0025 * sr), 1)  # 极快起音 ~2.5ms，更"脆"

    # 起音包络（快速线性上升）；衰减交给各谐波各自的时间常数
    atk_env = np.ones(n)
    if n > attack:
        atk_env[:attack] = np.linspace(0.0, 1.0, attack)
    else:
        atk_env[:] = np.linspace(0.0, 1.0, n)

    # 松键(release)包络：n_key 之前不衰减；之后在自然衰减基础上再乘一条
    # 较快的指数衰减（制音器落下），平滑收尾、无咔哒声
    rel_env = np.ones(n)
    if n > n_key:
        rel_tau = max(tail * 0.35, 0.12)
        rel_env[n_key:] = np.exp(-(t[n_key:] - t[n_key]) / rel_tau)

    # 力度决定亮度：击键越重，高次谐波越丰富、越清脆
    brightness = 0.35 + 0.65 * float(np.clip(velocity, 0.0, 1.0))

    sig = np.zeros(n)
    nyq = sr * 0.5 * 0.95
    h = 1
    while h <= 18:
        fh = freq * h * (1.0 + 0.0004 * h * h)  # inharmonicity（弦刚度）
        if fh >= nyq:
            break
        # 谐波初始振幅：随阶次滚降，brightness 抬升高频占比
        a = (1.0 / (h ** 0.8)) * (brightness ** ((h - 1) * 0.35))
        # 逐谐波衰减：h 越高衰减越快 → 起音亮、余音暖（核心改进）
        tau_h = base_decay / (1.0 + 0.55 * (h - 1))
        sig += a * np.exp(-t / tau_h) * np.sin(2.0 * np.pi * fh * t)
        h += 1

    sig *= atk_env * rel_env

    # 击弦瞬态：短促、偏高频的"叮"（一阶高通白噪，比宽带白噪更接近真实锤击）
    click_len = min(int(0.006 * sr), n)
    if click_len > 4:
        raw = np.random.randn(click_len)
        hp = np.diff(raw, prepend=raw[0])  # 高通 → 更脆
        cenv = np.exp(-np.arange(click_len) / (0.0012 * sr + 1.0))
        sig[:click_len] += 0.16 * (0.4 + 0.6 * brightness) * hp * cenv

    return sig * velocity


def _clean_notes(notes, merge_gap=0.09, min_dur=0.045, vel_smooth=0.5):
    """清理转录碎片，消除"断断续续"的另一半根源。

    1) 同音高、间隙 < merge_gap 的相邻音符 → 合并成一个长音（本是同一个音被切碎）
    2) 丢弃时值 < min_dur 的孤立超短音（多为转录噪声）
    3) 力度向全曲均值方向压缩 vel_smooth 比例，避免忽大忽小的顿挫感
    """
    if not notes:
        return notes
    notes = sorted(notes, key=lambda x: (x.pitch, x.start))
    merged = []
    for nt in notes:
        if merged and merged[-1].pitch == nt.pitch and \
                nt.start - merged[-1].end < merge_gap:
            merged[-1].end = max(merged[-1].end, nt.end)
            merged[-1].velocity = max(merged[-1].velocity, nt.velocity)
        else:
            merged.append(nt)
    kept = [nt for nt in merged if nt.end - nt.start >= min_dur]
    if not kept:
        kept = merged
    if kept and vel_smooth > 0:
        mean_v = float(np.mean([nt.velocity for nt in kept]))
        for nt in kept:
            nt.velocity = int(round(nt.velocity * (1 - vel_smooth) + mean_v * vel_smooth))
    kept.sort(key=lambda x: x.start)
    return kept


def synth_midi_to_wav(midi_path, out_wav, sr=44100, reverb=0.12,
                       gain=0.9, soundfont=None, sustain=1.0,
                       clean=True, pedal=True, tail=0.35,
                       merge_gap=0.09, min_note_len=0.045, vel_smooth=0.5,
                       sf2_preset=None):
    pm = pretty_midi.PrettyMIDI(midi_path)
    end = pm.get_end_time()
    total = int((end + 2.5) * sr)   # 预留延音尾巴的空间
    mix = np.zeros(total, dtype=np.float64)

    if soundfont:
        # 三级降级链（永不神秘崩溃，永远产出可用结果）：
        #   tinysoundfont(纯 pip)  →  fluidsynth(需系统库)  →  内置 numpy 合成器
        # 任意一级失败都打印清晰[降级]提示并继续下一级，最后兜底用 numpy。
        try:
            return _synth_with_tinysoundfont(
                midi_path, out_wav, sr, soundfont, gain, pedal=pedal,
                reverb=reverb, tail=tail, merge_gap=merge_gap,
                min_note_len=min_note_len, vel_smooth=vel_smooth,
                sf2_preset=sf2_preset)
        except Exception as e:  # noqa: BLE001  tinysoundfont 任意失败都降级
            print("  [降级] tinysoundfont 真实采样渲染失败（%s），尝试 fluidsynth..." % e)
        try:
            return _synth_with_fluidsynth(midi_path, out_wav, sr, soundfont, gain)
        except Exception as e:  # noqa: BLE001  fluidsynth 也失败 → 兜底 numpy
            print("  [降级] fluidsynth 真实采样渲染失败（%s），回退内置 numpy 钢琴合成器。" % e)
        print("  [降级] 已使用内置 numpy 钢琴合成器（结果可用，仅非采样音色；"
              "想用真实钢琴采样见 SKILL.md「升级真实钢琴采样」一节）。")
        # 继续往下走 numpy 合成（soundfont 视为 None）

    for inst in pm.instruments:
        notes = _clean_notes(list(inst.notes), merge_gap=merge_gap,
                             min_dur=min_note_len,
                             vel_smooth=vel_smooth) if clean else inst.notes
        for note in notes:
            f = 440.0 * 2.0 ** ((note.pitch - 69) / 12)
            dur = max(note.end - note.start, 0.08)
            s = _piano_note(f, dur, sr, note.velocity / 127.0 * gain,
                            sustain=sustain)
            start = int(note.start * sr)
            if start + len(s) > total:
                s = s[: total - start]
            if len(s) > 0:
                mix[start : start + len(s)] += s

    # 去掉结尾多余的静音（保留 0.8s 余响）
    nz = np.nonzero(np.abs(mix) > 1e-5)[0]
    if len(nz):
        mix = mix[: min(int(nz[-1] + 0.8 * sr), total)]

    if reverb > 0:
        from scipy.signal import fftconvolve
        ir_len = int(0.8 * sr)               # 更短的房间混响，减少糊音
        ir = np.random.randn(ir_len) * np.exp(-np.arange(ir_len) / (0.16 * sr))
        ir /= np.sum(np.abs(ir))
        wet = fftconvolve(mix, ir)[: len(mix)]
        mix = mix + reverb * wet

    peak = np.max(np.abs(mix))
    if peak > 0:
        mix = mix / peak * 0.95
    sf.write(out_wav, mix.astype(np.float32), sr)
    return out_wav


def _synth_with_tinysoundfont(midi_path, out_wav, sr, soundfont, gain,
                               pedal=True, clean=True, reverb=0.12, tail=0.35,
                               merge_gap=0.09, min_note_len=0.045, vel_smooth=0.5,
                               sf2_preset=None):
    """V5：用 tinysoundfont 的 C 扩展(tsf)直接渲染真实钢琴采样。

    相对 fluidsynth CLI：纯 pip 安装，无需系统 fluidsynth 库；在 3.9 上也可用
    （绕开 tinysoundfont Python 包装层——其用了 3.10+ 语法在 3.9 无法 import）。

    流畅度关键修复（相对早期 V5 草稿）：
      1) 延音踏板默认踩下(CC64=127)，让采样余响自然衔接，消除"断断续续"。
      2) 音符事件调度精确到采样点（渲染精确推进到事件所在 sample，无 2048
         块栅格抖动），节奏不再发飘。
      3) 同 V4 一样先做转录碎片清理（同音合并/去超短音），连奏更顺。
    """
    import glob
    import importlib.util
    import os
    import sys

    if not os.path.isfile(soundfont):
        raise FileNotFoundError(
            "SoundFont 文件不存在: %s\n"
            "请传入有效的 .sf2 文件，或去掉 --soundfont 使用内置合成器。" % soundfont)

    # 中文路径修复：Windows ANSI fopen 打不开含中文(如用户名含中文)的 SF2，
    # 复制到 ASCII 临时目录再加载（_ensure_ascii_path 内部处理）
    soundfont = _ensure_ascii_path(soundfont)

    # 直接加载编译好的 C 扩展 .pyd，绕开损坏的 Python 包装层
    pyd = None
    for sp in sys.path:
        cand = glob.glob(os.path.join(sp, "tinysoundfont", "_tinysoundfont*.pyd"))
        if cand:
            pyd = cand[0]
            break
    if pyd is None:
        raise RuntimeError(
            "--soundfont(tinysoundfont 引擎) 需要先安装 tinysoundfont：\n"
            "  pip install tinysoundfont\n"
            "（若仍不可用，可去掉 --soundfont 用内置合成器，或改用系统 fluidsynth 方案）")

    spec = importlib.util.spec_from_file_location("_tinysoundfont", pyd)
    ts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ts)

    tsf = ts.SoundFont(soundfont)
    tsf.set_output(ts.OutputMode.StereoInterleaved, sr, 0.0)
    tsf.set_max_voices(256)

    # 选钢琴 preset：--sf2-preset 可强制指定；否则优先名字含 piano 的，否则用 0
    n = tsf.get_preset_count()
    if sf2_preset is not None and 0 <= int(sf2_preset) < n:
        piano_idx = int(sf2_preset)
    else:
        piano_idx = 0
        for i in range(n):
            if "piano" in tsf.get_preset_name(i).lower():
                piano_idx = i
                break
    tsf.channel_set_preset_index(0, piano_idx)

    # 中等杠杆：自动探测采样余响长度，自适应选择踏板/尾巴策略
    # 小体积 SF2 采样短(余响<1.5s) → 常踩踏板能补连奏；大编制(三角钢琴)采样长
    # (余响>1.5s) → 常踩踏板会让所有音堆叠发糊，应靠自然衰减衔接。一次探测
    # 定全局策略，避免对长短 SF2 一刀切（你日后丢进大编制 SF2 踏板会自动生效）。
    ringout = _detect_ringout(tsf, piano_idx, sr)
    use_pedal = bool(pedal) and (ringout < 1.5)
    eff_tail = tail if ringout < 1.5 else min(tail, 0.12)
    if ringout >= 1.5 and pedal:
        print("    [SF2] 检测到长采样钢琴(余响 %.1fs)，关闭常踩踏板改用自然衰减衔接，避免发糊" % ringout)
    elif use_pedal:
        print("    [SF2] 短采样钢琴(余响 %.1fs)，启用常踩踏板+尾巴补连奏" % ringout)
    else:
        print("    [SF2] 未启用踏板(余响 %.1fs)" % ringout)

    # 延音踏板：仅对短采样 SF2 常踩（长采样交给自然衰减，避免糊）
    if use_pedal:
        tsf.channel_midi_control(0, 64, 127)

    pm = pretty_midi.PrettyMIDI(midi_path)
    notes = []
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        notes.extend(list(inst.notes))
    if clean:
        notes = _clean_notes(notes, merge_gap=merge_gap,
                             min_dur=min_note_len, vel_smooth=vel_smooth)

    events = []
    for note in notes:
        events.append((note.start, 1, note.pitch, note.velocity))
        # 松键延音尾巴：让每个音多响 tail 秒，与下一音重叠 → 连奏（真实钢琴踏板/制音器余响）。
        # 注意：小体积 SF2 采样短，CC64 踏板往往无效，靠延长 note_off 才是可靠连奏手段。
        events.append((note.end + eff_tail, 0, note.pitch, 0))
    # 同一时刻先处理 note_off 再 note_on（避免同音重触发丢失）
    events.sort(key=lambda e: (e[0], e[1]))

    end_time = pm.get_end_time() + 4.0     # 尾部留 release 余响
    total = int(end_time * sr)
    out = np.zeros(total * 2, dtype=np.float32)

    def render_into(nsamples, pos):
        if nsamples <= 0:
            return pos
        buf = bytearray(nsamples * 2 * 4)   # stereo * float32
        tsf.render(memoryview(buf), False)
        out[pos * 2: (pos + nsamples) * 2] = np.frombuffer(buf, dtype=np.float32)
        return pos + nsamples

    # 关键：渲染精确推进到每个事件所在 sample，避免块栅格导致的节奏抖动
    pos = 0
    for (t, is_on, key, vel) in events:
        target = min(int(t * sr), total)
        while pos < target:
            step = min(2048, target - pos)
            pos = render_into(step, pos)
        if is_on and vel > 0:
            tsf.channel_note_on(0, int(key), vel / 127.0 * float(gain))
        else:
            tsf.channel_note_off(0, int(key))
    while pos < total:
        pos = render_into(min(2048, total - pos), pos)

    stereo = out.reshape(-1, 2)

    # 轻量卷积混响：把相邻采样尾音"粘"在一起，消除干涩/断奏感（同 V4 数学合成思路）
    if reverb > 0:
        from scipy.signal import fftconvolve
        ir_len = int(0.8 * sr)
        ir = np.random.randn(ir_len) * np.exp(-np.arange(ir_len) / (0.18 * sr))
        ir /= np.sum(np.abs(ir))
        wet = np.stack([fftconvolve(stereo[:, c], ir)[: len(stereo)]
                        for c in range(2)], axis=1)
        stereo = stereo + reverb * wet

    peak = float(np.max(np.abs(stereo)))
    if peak > 0:
        stereo = stereo / peak * 0.95
    sf.write(out_wav, stereo, sr)   # 模块级 soundfile 别名，勿与上面的 tsf 混淆
    return out_wav


def _detect_ringout(tsf, preset_idx, sr, pitch=60, vel=0.85):
    """探测某 preset 单音余响长度（note-off 后音量衰减到阈值以下的时间）。

    用于自适应踏板/尾巴策略：长采样(三角钢琴)余响数秒，常踩踏板会糊；
    短采样(轻量 upright)余响不足 1s，需靠踏板+尾巴补连奏。
    """
    tsf.channel_set_preset_index(0, preset_idx)
    tsf.channel_note_on(0, pitch, vel)
    hold = int(0.25 * sr)
    buf = bytearray(hold * 2 * 4)
    tsf.render(memoryview(buf), False)
    tsf.channel_note_off(0, pitch)
    rel = int(3.0 * sr)
    rbuf = bytearray(rel * 2 * 4)
    tsf.render(memoryview(rbuf), False)
    try:
        tsf.channel_midi_control(0, 123, 0)   # all notes off，清状态
    except Exception:
        pass
    stereo = np.frombuffer(rbuf, dtype=np.float32).reshape(-1, 2)
    env = np.sqrt(np.mean(stereo ** 2, axis=1))
    thr = 0.005
    idx = np.nonzero(env > thr)[0]
    return float(idx[-1] / sr) if len(idx) else 0.0


def _synth_with_fluidsynth(midi_path, out_wav, sr, soundfont, gain):
    """用真实钢琴 SoundFont 渲染（依赖 pyfluidsynth + 系统 fluidsynth 库）。

    依赖缺失或渲染失败时抛出带明确指引的异常，不再让用户看到裸 traceback。
    """
    import os
    if not os.path.isfile(soundfont):
        raise FileNotFoundError(
            "SoundFont 文件不存在: %s\n"
            "请传入有效的 .sf2 文件路径（如 FluidR3_GM.sf2），"
            "或去掉 --soundfont 使用内置合成器。" % soundfont)
    # 中文路径修复（同 tinysoundfont 路径）
    soundfont = _ensure_ascii_path(soundfont)
    try:
        import fluidsynth  # noqa: F401  (pyfluidsynth，pretty_midi 内部会用到)
    except ImportError as e:
        raise RuntimeError(
            "--soundfont 需要额外依赖 pyfluidsynth + 系统 fluidsynth 库：\n"
            "  pip install pyfluidsynth\n"
            "  系统库：Windows 下载 fluidsynth 发行包并把 bin 加入 PATH；"
            "macOS: brew install fluid-synth；Linux: apt install fluidsynth\n"
            "或者去掉 --soundfont，使用内置 numpy 钢琴合成器（无需任何系统依赖）。"
        ) from e
    pm = pretty_midi.PrettyMIDI(midi_path)
    # pretty_midi 会自行创建 fluidsynth Synth 并加载 sf2，无需手动管理实例
    wave = pm.fluidsynth(fs=float(sr), sf2_path=soundfont)
    wave = wave * gain
    peak = np.max(np.abs(wave))
    if peak > 0:
        wave = wave / peak * 0.95
    sf.write(out_wav, wave.astype(np.float32), sr)
    return out_wav


def main():
    ap = argparse.ArgumentParser(description="MIDI -> 钢琴 WAV 合成器")
    ap.add_argument("midi", help="输入 MIDI 文件")
    ap.add_argument("-o", "--out", default="piano.wav", help="输出 WAV")
    ap.add_argument("--sr", type=int, default=44100)
    ap.add_argument("--reverb", type=float, default=0.12)
    ap.add_argument("--gain", type=float, default=0.9)
    ap.add_argument("--soundfont", default=None, help="可选：真实钢琴 SoundFont(.sf2)")
    ap.add_argument("--sustain", type=float, default=1.0,
                    help="延音踏板量 0~2：越大余响越长越连贯（默认1.0）")
    ap.add_argument("--no-clean", action="store_true",
                    help="关闭转录碎片清理（同音合并/去超短音/力度平滑）")
    args = ap.parse_args()
    synth_midi_to_wav(args.midi, args.out, args.sr, args.reverb,
                      args.gain, args.soundfont, sustain=args.sustain,
                      clean=not args.no_clean)
    print("已合成:", args.out)


if __name__ == "__main__":
    main()
