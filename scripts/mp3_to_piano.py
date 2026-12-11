#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""mp3_to_piano —— 把任意 mp3 变成钢琴曲（本地脚本，零外部采样依赖）。

流程：
  mp3 --(ffmpeg)--> wav(22.05k 单声道)
      --(basic-pitch 音频转 MIDI 转录)-->
  midi --(纯 numpy 钢琴合成器)--> 钢琴 wav(44.1k)
      --(ffmpeg)--> 钢琴版 mp3

依赖：ffmpeg、basic-pitch、pretty_midi、numpy、scipy、soundfile
（首次运行 basic-pitch 会下载约 100MB 模型权重）
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

import pretty_midi

# 确保能 import 同目录的钢琴合成器
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import piano_synth  # noqa: E402
import score_export  # noqa: E402  五线谱导出 / 再导入（零依赖）

# 修复 Bug A：中文 Windows 控制台默认 GBK 编码，basic-pitch 转录完会打印
# emoji（如 💅 Saved to ...）触发 UnicodeEncodeError 导致整段转换崩溃。
# 强制 stdout/stderr 为 UTF-8 输出，与系统编码彻底绝缘（无需每次手动设 PYTHONUTF8）。
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001  极旧环境无 reconfigure 时静默跳过
    pass

# ffmpeg 可执行文件：默认找 PATH；无法进 PATH 时可用环境变量 FFMPEG_EXE 指定绝对路径
FFMPEG = os.environ.get("FFMPEG_EXE") or "ffmpeg"

# --- 预设配方（零外部依赖，纯参数组合） -----------------------------------
# 用法：--preset ballad / pop / solo。预设作为「参数基底」，任何显式 CLI
# 参数都会覆盖预设中的同名项；未显式给出的参数沿用预设值。
# 注意：键名必须与 argparse 的 dest 一致（v9 曾误用 onset_threshold 导致
# 预设里的 onset/frame 从未生效，v12.4 已修正）。
PRESETS = {
    "ballad": dict(onset=0.5, frame=0.35, max_voices=4,
                   hpss=False, vel_smooth=0.5, reverb=0.22, tail=0.4,
                   snap_to_key=True, quantize=8),
    "pop": dict(onset=0.5, frame=0.3, max_voices=5,
                hpss=True, vel_smooth=0.4, reverb=0.18, tail=0.35,
                snap_to_key=True, quantize=16),
    "solo": dict(onset=0.45, frame=0.3, max_voices=0,
                 hpss=False, vel_smooth=0.6, reverb=0.2, tail=0.4,
                 snap_to_key=False, quantize=0),
}
# 预设参数名 -> 对应 CLI flag（用于判断用户是否显式给出，决定是否被预设覆盖）
_ATTR2TOK = {
    "onset": "--onset", "frame": "--frame",
    "max_voices": "--max-voices", "reverb": "--reverb",
    "vel_smooth": "--vel-smooth", "tail": "--tail", "quantize": "--quantize",
    "hpss": "--hpss", "snap_to_key": "--snap-to-key",
}


def _explicit_flags():
    """从 sys.argv 取出用户显式写出的 flag，供预设解析判断覆盖优先级。"""
    argv = sys.argv[1:]
    toks = []
    for t in ("--onset", "--frame", "--max-voices", "--reverb", "--vel-smooth",
              "--tail", "--quantize", "--hpss", "--snap-to-key", "--preset"):
        if t in argv:
            toks.append(t)
    return set(toks)


def check_env():
    """启动自检：把常见环境坑在跑之前一次性报清楚，而不是中途裸 traceback。"""
    problems = []

    v = sys.version_info
    if v >= (3, 12):
        problems.append(
            "Python %d.%d 大概率装不上 basic-pitch（其依赖 numpy<2 / TensorFlow "
            "在 3.12+ 无预编译 wheel）。推荐使用 Python 3.9~3.11 建 venv。" % (v.major, v.minor))

    if shutil.which(FFMPEG) is None and not os.path.isfile(FFMPEG):
        problems.append(
            "未找到 ffmpeg。请安装 ffmpeg 并加入 PATH，"
            "或设置环境变量 FFMPEG_EXE 指向 ffmpeg 可执行文件"
            "（可用 `pip install imageio-ffmpeg` 后取其自带的静态 ffmpeg 二进制）。")

    try:
        import basic_pitch  # noqa: F401
    except ImportError:
        problems.append(
            "未安装 basic-pitch（音频转 MIDI 的核心引擎）。安装：\n"
            "    pip install basic-pitch pretty_midi numpy scipy soundfile\n"
            "  提示：basic-pitch 自带 ONNX 模型，装好 onnxruntime 后无需 TensorFlow、无需联网下载权重。")

    if problems:
        print("环境自检未通过，共 %d 项：" % len(problems))
        for i, p in enumerate(problems, 1):
            print("  [%d] %s" % (i, p))
        sys.exit(1)


def _run(cmd):
    res = subprocess.run(cmd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError("命令失败: %s\n%s" % (" ".join(cmd), res.stderr[-500:]))


def _limit_polyphony(instrument, max_voices):
    """复音限制器：同一时刻最多保留 max_voices 个最响的音，丢弃重叠中的弱音 → 直接去糊。

    满编流行歌经 basic-pitch 转录后，鼓/贝斯/人声/伴奏常堆叠成大量同时响的音，
    numpy 合成器把它们等权叠在一起就糊成一锅。此函数按力度保留最响的 N 个，
    让旋律与关键和声突出、冗余填充音消失。
    实现：事件扫描，音符起始(on)时若当前活动音超过上限，移除活动集中力度最小者。
    """
    notes = instrument.notes
    if len(notes) <= max_voices:
        return
    # 事件：(时间, 类型) 类型 0=off 先于 1=on，保证恰好衔接的音不重复计数
    events = []
    for n in notes:
        events.append((n.start, 1, n))  # 1=on
        events.append((n.end, 0, n))    # 0=off（同刻先 off 后 on，避免恰好衔接的音重复计数）
    events.sort(key=lambda e: (e[0], e[1]))
    active = set()
    drop = set()
    for _t, kind, n in events:
        if kind == 1:  # on
            active.add(n)
            while len(active) > max_voices:
                quiet = min(active, key=lambda x: x.velocity)
                active.discard(quiet)
                drop.add(quiet)
        else:  # off
            active.discard(n)
    if drop:
        instrument.notes = [n for n in notes if n not in drop]
        print("    [复音限制] 已剔除 %d 个重叠弱音（上限 %d，剩余 %d 音）"
              % (len(drop), max_voices, len(instrument.notes)))


# --- 乐理辅助：调性估计 / 吸附 / 量化 / 质检（纯 Python，无第三方乐理库）--
_MAJOR_STEPS = [0, 2, 4, 5, 7, 9, 11]
_MINOR_STEPS = [0, 2, 3, 5, 7, 8, 10]
_PC_NAME = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']


def _kc(t, m):
    return "%s%s" % (_PC_NAME[t], "大调" if m == "major" else "小调")


def _estimate_key(pm):
    """按时长加权的音阶级出现频率，选覆盖率最高的大/小调作为估计调性。

    返回 (tonic, mode, scale_set)。对转录错音较多的满编歌只是粗略估计，
    足以支撑「离调吸附」这类保守修正，不保证绝对准确（不确定时仅当提示）。
    """
    from collections import defaultdict
    weight = defaultdict(float)
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        for n in inst.notes:
            weight[n.pitch % 12] += max(0.0, n.end - n.start)
    if not weight:
        return 0, "major", set(_MAJOR_STEPS)
    best = None
    for tonic in range(12):
        for mode, steps in (("major", _MAJOR_STEPS), ("minor", _MINOR_STEPS)):
            scale = set((tonic + s) % 12 for s in steps)
            sc = sum(w for p, w in weight.items() if p in scale)
            if best is None or sc > best[0]:
                best = (sc, tonic, mode, scale)
    return best[1], best[2], best[3]


def _snap_to_key(pm, scale):
    """把离调（不在音阶内）的音就近吸附回音阶，修正转录错音。返回吸附音数。

    仅对「音阶级不在音阶内」的音做最小半音位移；已在音阶内的音不动，
    因此不会破坏原本正确的旋律与和声。
    """
    snapped = 0
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        for n in inst.notes:
            pc = n.pitch % 12
            if pc in scale:
                continue
            best_pc, best_d = None, 99
            for s in scale:
                d = (s - pc) % 12
                d = min(d, 12 - d)
                if d < best_d:
                    best_d, best_pc = d, s
            base = n.pitch - pc
            c1 = base + best_pc
            c2 = base + best_pc + 12
            cand = c1 if abs(c1 - n.pitch) <= abs(c2 - n.pitch) else c2
            if cand != n.pitch:
                n.pitch = cand
                snapped += 1
    return snapped


def _quantize(pm, subdiv, tempo=None):
    """把音符起止时间吸附到网格（subdiv=音符分母，如 16=十六分、8=八分、32=三十二分）。

    让转录出来的「犹豫/抢拍」对齐到规整节奏，听感更稳。网格基于估计拍速，
    拍速估偏时夹到 [40,240] 防止网格崩坏。
    """
    if tempo is None:
        try:
            tempo = pm.estimate_tempo()
        except Exception:
            tempo = 120.0
    if not (40.0 <= tempo <= 240.0):
        tempo = 120.0
    beat = 60.0 / tempo
    # subdiv 为音符分母(8/16/32)，每拍含 subdiv/4 个网格点 → 网格 = 拍长×4/subdiv
    grid = beat * 4.0 / max(1, subdiv)
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        for n in inst.notes:
            st = round(max(0.0, n.start) / grid) * grid
            en = round(n.end / grid) * grid
            if en <= st:
                en = st + grid
            n.start = st
            n.end = en


def _gather_stats(pm):
    """采集转录统计：音数、密度、音域、峰值复音、离调音数、估计拍速/调性。"""
    notes = []
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        notes.extend(inst.notes)
    if not notes:
        return dict(notes=0)
    dur_total = max(n.end for n in notes)
    events = []
    for n in notes:
        events.append((n.start, 1))
        events.append((n.end, -1))
    events.sort(key=lambda e: (e[0], e[1]))
    poly = cur = mx = 0
    for _t, d in events:
        cur += d
        if cur > mx:
            mx = cur
    key_tonic, key_mode, scale = _estimate_key(pm)
    off = sum(1 for n in notes if (n.pitch % 12) not in scale)
    try:
        tempo = pm.estimate_tempo()
    except Exception:
        tempo = 120.0
    if not (40.0 <= tempo <= 240.0):
        tempo = 120.0
    pitches = [n.pitch for n in notes]
    return dict(
        notes=len(notes), duration=dur_total,
        density=len(notes) / dur_total if dur_total > 0 else 0,
        min_pitch=min(pitches), max_pitch=max(pitches),
        max_poly=mx, off_scale=off, tempo=tempo,
        key_tonic=key_tonic, key_mode=key_mode,
        distinct_pcs=len(set(pitches)),
    )


def _fmt_report(raw, final, opts, snap_count, removed, mode):
    """生成转录质检报告文本。"""
    if not raw or raw.get("notes", 0) == 0:
        return "（无音符，无法生成质检报告）"
    lines = []
    lines.append("=" * 52)
    lines.append("  MP3→钢琴 转录质检报告  (%s)" % mode)
    lines.append("=" * 52)
    lines.append("估计调性      : %s" % _kc(raw["key_tonic"], raw["key_mode"]))
    lines.append("估计拍速 BPM  : %.1f" % raw["tempo"])
    lines.append("总时长(秒)    : %.1f" % raw["duration"])
    lines.append("音符总数      : %d" % raw["notes"])
    lines.append("音符密度(个/秒): %.2f" % raw["density"])
    lines.append("音域          : %s(%d) ~ %s(%d)" % (
        _PC_NAME[raw["min_pitch"] % 12], raw["min_pitch"],
        _PC_NAME[raw["max_pitch"] % 12], raw["max_pitch"]))
    lines.append("峰值同时音数  : %d" % raw["max_poly"])
    lines.append("离调(疑似错音): %d  (占 %.1f%%)" % (
        raw["off_scale"], 100.0 * raw["off_scale"] / max(1, raw["notes"])))
    lines.append("-" * 52)
    lines.append("处理选项      :")
    lines.append("  复音限制     : %s" % (opts.get("max_voices") or "关"))
    lines.append("  调性吸附     : %s" % ("开 (吸附 %d 音)" % snap_count
                                         if opts.get("snap_to_key") else "关"))
    lines.append("  节奏量化     : %s" % ("1/%d 网格" % opts["quantize"]
                                         if opts.get("quantize") else "关"))
    lines.append("  HPSS 去鼓    : %s" % ("开" if opts.get("hpss") else "关"))
    if final:
        lines.append("-" * 52)
        lines.append("清洗后音符数  : %d  (共移除 %d 音)" % (
            final.get("notes", 0), removed))
        if final.get("notes"):
            lines.append("清洗后离调音  : %d" % final.get("off_scale", 0))
    lines.append("=" * 52)
    lines.append("提示：离调音占比高通常表示转录把人声/鼓/贝斯误判为")
    lines.append("      旋律音。开 --snap-to-key 可自动就近吸附修正；")
    lines.append("      满编流行歌建议再加 --hpss 与 --max-voices。")
    lines.append("=" * 52)
    return "\n".join(lines)


def mp3_to_piano(mp3_path, out_path,
                 reverb=0.18, gain=0.9, soundfont=None,
                 onset_threshold=0.5, frame_threshold=0.3,
                 min_note=21, max_note=108, pedal=True, tail=0.35,
                 hpss=False, merge_gap=0.09, min_note_len=0.045,
                 vel_smooth=0.5, keep_midi=False, sf2_preset=None,
                 max_voices=0,
                 from_file=None, export_score=True, score_png=False,
                 snap_to_key=False, quantize=0, report=True,
                 score_title=None, score_composer=None, jianpu=False,
                 jianpu_notes=False):
    # 延迟导入：让 check_env() 有机会先给出友好指引
    from basic_pitch.inference import predict_and_save
    from basic_pitch import ICASSP_2022_MODEL_PATH

    tmp = tempfile.mkdtemp(prefix="mp3piano_")
    midi_dir = os.path.join(tmp, "midi")
    os.makedirs(midi_dir, exist_ok=True)

    if from_file:
        # 再导入模式：用户修改过五线谱(.musicxml)或导出的 .mid，跳过转录直接渲染
        print("[再导入] 读取用户提供的乐谱:", from_file)
        midi_path = score_export.load_score(from_file, midi_dir)
        print("    [再导入] 已载入音符，跳过转录/HPSS 直接合成")
    else:
        wav = os.path.join(tmp, "input.wav")
        # 1) mp3 -> wav (basic-pitch 推荐 22050Hz 单声道)
        _run([FFMPEG, "-y", "-i", mp3_path, "-ar", "22050", "-ac", "1", wav])

        # 1.5) 可选：HPSS 谐波/打击乐分离，只把旋律(谐波)喂给转录器
        # 最大杠杆点：鼓点/打击乐会被 basic-pitch 误判成快速装饰音或怪音，
        # 分离后转录只听旋律轨，节奏漂移和怪音显著减少。
        if hpss:
            try:
                import librosa
                import soundfile as sf
                y, _ = librosa.load(wav, sr=22050, mono=True)
                y_h, _ = librosa.effects.hpss(y)
                # 温和归一化，避免谐波轨能量过低导致转录漏音
                y_h = librosa.util.normalize(y_h)
                wav_h = os.path.join(tmp, "harmonic.wav")
                sf.write(wav_h, y_h, 22050)
                wav = wav_h
                print("    [HPSS] 已分离打击乐，仅用谐波(旋律)轨转录")
            except Exception as e:
                print("    [HPSS] 分离失败，回退全曲转录：", e)

        # 2) 音频 -> MIDI 转录
        predict_and_save(
            [wav], midi_dir,
            save_midi=True, sonify_midi=False,
            save_model_outputs=False, save_notes=False,
            model_or_model_path=ICASSP_2022_MODEL_PATH,
            onset_threshold=onset_threshold, frame_threshold=frame_threshold,
        )
        midis = [f for f in os.listdir(midi_dir) if f.endswith(".mid")]
        if not midis:
            raise RuntimeError("basic-pitch 未生成 MIDI，转录失败")
        midi_path = os.path.join(midi_dir, midis[0])
        # （音高范围过滤 + 复音限制统一在下方第 3 步处理，两种模式共用）

    # 3) 统一清理：音高范围过滤 + 复音限制（转录模式与 --from 再导入模式共用）
    pm = pretty_midi.PrettyMIDI(midi_path)

    # 2.5) 调性估计 → 吸附 → 量化（v9 并入，转录模式与 --from 导入共用）
    raw_stats = _gather_stats(pm)
    snap_count = 0
    if raw_stats.get("notes", 0) > 0:
        if snap_to_key:
            _, _, raw_scale = _estimate_key(pm)
            snap_count = _snap_to_key(pm, raw_scale)
            print("    [调性吸附] 估计调性 %s，已吸附 %d 个离调音"
                  % (_kc(raw_stats["key_tonic"], raw_stats["key_mode"]), snap_count))
        if quantize and quantize > 0:
            _quantize(pm, quantize, tempo=raw_stats.get("tempo"))
            print("    [节奏量化] 已对齐到 1/%d 网格" % quantize)

    for inst in pm.instruments:
        if min_note > 0 or max_note < 128:
            inst.notes = [n for n in inst.notes
                          if min_note <= n.pitch <= max_note]
        if max_voices and max_voices > 0:
            _limit_polyphony(inst, max_voices)
    midi_path2 = os.path.join(tmp, "final.mid")
    pm.write(midi_path2)
    midi_path = midi_path2

    # 3.5) 转录质检报告（v9 并入）
    final_stats = _gather_stats(pm)
    removed = raw_stats.get("notes", 0) - final_stats.get("notes", 0)
    if report:
        text = _fmt_report(
            raw_stats, final_stats,
            dict(max_voices=max_voices, snap_to_key=snap_to_key,
                 quantize=quantize, hpss=hpss),
            snap_count, removed, "再导入" if from_file else "转录")
        rep_out = os.path.splitext(out_path)[0] + "_质检报告.txt"
        try:
            with open(rep_out, "w", encoding="utf-8") as f:
                f.write(text)
            print("    [质检报告] 已写出:", rep_out)
        except Exception as e:  # noqa: BLE001  报告非关键，失败不影响主流程
            print("    [质检报告] 写出失败:", e)

    # 4) MIDI -> 钢琴 WAV
    piano_wav = os.path.join(tmp, "piano.wav")
    piano_synth.synth_midi_to_wav(
        midi_path, piano_wav, sr=44100,
        reverb=reverb, gain=gain, soundfont=soundfont, pedal=pedal, tail=tail,
        merge_gap=merge_gap, min_note_len=min_note_len, vel_smooth=vel_smooth,
        sf2_preset=sf2_preset,
    )

    # 4.5) 可选：保留中间 MIDI 便于对比调试（转录+清理后的最终版本）
    if keep_midi:
        midi_out = os.path.splitext(out_path)[0] + ".mid"
        try:
            # basic-pitch 默认把乐器写死成 program=4(Rhodes 电钢)，部分播放器
            # 音色库里没有该 patch 会静音。统一改成 0(Acoustic Grand Piano)，
            # 任何 GM 播放器都能出标准钢琴声，兼容性最好。
            pm_mid = pretty_midi.PrettyMIDI(midi_path)
            for inst in pm_mid.instruments:
                inst.program = 0
                inst.name = "Acoustic Grand Piano"
            pm_mid.write(midi_out)
            print("    [keep-midi] 已保留中间 MIDI(GM 钢琴 program=0):", midi_out)
        except Exception as e:
            print("    [keep-midi] 保留失败:", e)

    # 4.6) 导出乐谱：可编辑 MusicXML（默认开）、五线谱视图 PNG（--png）、
    #      简谱 PNG（--jianpu，v12.4 新增：歌名 + 调号 1=X + 数字简谱）
    if export_score or jianpu or jianpu_notes:
        base = os.path.splitext(out_path)[0]
        if export_score:
            xml_out = base + ".musicxml"
            try:
                score_export.midi_to_musicxml(midi_path, xml_out,
                                              title=score_title,
                                              composer=score_composer)
                print("    [五线谱] 已导出可编辑五线谱(用 MuseScore/打谱软件打开修改):", xml_out)
            except Exception as e:
                print("    [五线谱] MusicXML 导出失败:", e)
            if score_png:
                # v13.0：优先用 verovio WASM 出出版级真五线谱（调号/升降号/
                # 符头符干符尾齐全）；失败才降级到旧 numpy 示意谱。两版并存。
                true_png = base + "_真五线谱.png"
                try:
                    import verovio_score
                    ok, why = verovio_score.available()
                    if not ok:
                        raise RuntimeError(why)
                    verovio_score.render_musicxml_to_png(xml_out, true_png)
                    print("    [五线谱] 已导出出版级真五线谱 PNG:", true_png)
                except Exception as e:
                    print("    [五线谱] 真五线谱渲染跳过(降级到示意谱):", e)

                png_out = base + "_score.png"
                try:
                    if jianpu:
                        # v12.5：五线谱视图与简谱共用同一条排版流（同一旋律、
                        # 同一拍速、同一行/小节划分），两张谱逐行逐小节可对照
                        import jianpu_export
                        items_jp, tempo_jp, _tonic = \
                            jianpu_export.build_jianpu_items(midi_path)
                        positioned = jianpu_export.items_to_positioned(items_jp)
                        score_export.render_score_png(
                            midi_path, png_out, title=score_title,
                            composer=score_composer,
                            tempo_override=tempo_jp, measures_per_row=4,
                            positioned=positioned)
                        print("    [五线谱] 已导出旋律示意谱 PNG(与简谱逐行对应):",
                              png_out)
                    else:
                        score_export.render_score_png(midi_path, png_out,
                                                      title=score_title,
                                                      composer=score_composer)
                        print("    [五线谱] 已导出五线谱示意 PNG(全部音符):", png_out)
                except Exception as e:
                    print("    [五线谱] PNG 视图导出失败:", e)
        # v13.1：带简谱数字标注的对照谱（每个音符下方 1-7 + 高低八度点）。
        # 独立于 --png/--no-score：只要 --jianpu-notes 就出，不覆盖纯五线谱版。
        if jianpu_notes:
            jn_png = base + "_五线谱简谱.png"
            try:
                import verovio_score
                verovio_score.render_midi_to_png(
                    midi_path, jn_png, title=score_title,
                    composer=score_composer, jianpu=True)
                print("    [五线谱] 已导出带简谱数字对照谱 PNG:", jn_png)
            except Exception as e:
                print("    [五线谱] 简谱数字对照谱导出失败:", e)
        if jianpu:
            jp_out = base + "_简谱.png"
            try:
                import jianpu_export
                jianpu_export.midi_to_jianpu_png(
                    midi_path, jp_out, title=score_title,
                    composer=score_composer)
                print("    [简谱] 已导出简谱 PNG(歌名+调号+数字简谱):", jp_out)
            except Exception as e:
                print("    [简谱] 导出失败:", e)

    # 5) 钢琴 WAV -> mp3
    _run([FFMPEG, "-y", "-i", piano_wav,
          "-codec:a", "libmp3lame", "-b:a", "192k", out_path])
    # 清理中间文件
    shutil.rmtree(tmp, ignore_errors=True)
    return out_path


def main():
    ap = argparse.ArgumentParser(
        description="把 mp3 变成钢琴曲（本地脚本）")
    ap.add_argument("input", nargs="?", default=None,
                    help="输入 mp3 文件（使用 --from 重新导入乐谱时可省略）")
    ap.add_argument("-o", "--output", default=None, help="输出 mp3（默认 <输入名>_piano.mp3）")
    ap.add_argument("--reverb", type=float, default=0.18, help="混响量 0-0.6（默认 0.18）")
    ap.add_argument("--gain", type=float, default=0.9, help="整体音量增益（默认 0.9）")
    ap.add_argument("--soundfont", default="auto",
                    help="真实钢琴采样 SoundFont(.sf2) 路径；默认 auto=自动探测 soundfonts/ 下的 .sf2 启用真实采样；"
                         "off=强制内置 numpy 合成器（最稳、零采样依赖）")
    ap.add_argument("--no-pedal", action="store_true", help="--soundfont 时关闭延音踏板（默认踩下，更连贯）")
    ap.add_argument("--tail", type=float, default=0.35, help="--soundfont 时每个音的松键延音尾巴秒数(默认0.35，越大越连奏越糊)")
    ap.add_argument("--onset", type=float, default=0.5, help="转录 onset 阈值，越低音符越密（默认 0.5）")
    ap.add_argument("--frame", type=float, default=0.3, help="转录 frame 阈值，越低音符越密（默认 0.3）")
    ap.add_argument("--min-note", type=int, default=21, help="最低音高 MIDI 号（默认 21=A0）")
    ap.add_argument("--max-note", type=int, default=108, help="最高音高 MIDI 号（默认 108=C8）")
    ap.add_argument("--hpss", action="store_true",
                    help="转录前用 HPSS 分离打击乐，只把旋律(谐波)喂给转录器，"
                         "减少鼓点误判导致的怪音/节奏漂移（流行/电音/鼓点重的歌建议开）")
    ap.add_argument("--merge-gap", type=float, default=0.09,
                    help="同音高、间隙小于此值(秒)的相邻音符合并为一个长音(默认0.09，越大越合并)")
    ap.add_argument("--min-note-len", type=float, default=0.045,
                    help="丢弃时值小于此值(秒)的孤立超短音(默认0.045，越大越去噪、但快歌易丢音)")
    ap.add_argument("--vel-smooth", type=float, default=0.5,
                    help="力度向全曲均值压缩比例0~1(默认0.5，越大力度越均匀、越小越保留原动态)")
    ap.add_argument("--keep-midi", action="store_true",
                    help="保留转录+清理后的中间 MIDI(<输出名>.mid)，便于逐音对比调试")
    ap.add_argument("--sf2-preset", type=int, default=None,
                    help="--soundfont 时强制指定预设编号(先用 tinysoundfont 列出 preset 名)；不填自动选 piano")
    ap.add_argument("--max-voices", type=int, default=0,
                    help="复音限制器：同一时刻最多保留 N 个最响的音(默认0=不限制)；"
                         "满编流行歌转录易堆叠成糊音，设 4~6 可显著去糊、突出旋律")
    ap.add_argument("--from", dest="from_file", default=None,
                    help="再导入模式：传入你修改过的 .musicxml 或导出的 .mid，跳过转录直接渲染更优钢琴曲")
    ap.add_argument("--no-score", action="store_true",
                    help="不导出可编辑五线谱(.musicxml)；默认会导出，便于你在打谱软件里修改后 --from 导入")
    ap.add_argument("--png", action="store_true",
                    help="额外渲染一张五线谱视图 PNG（纯本地生成，无需联网），方便直接预览")
    ap.add_argument("--jianpu", action="store_true",
                    help="额外生成简谱 PNG（v12.4：歌名+调号1=X+数字简谱+八度点+时值线，"
                         "旋律取每个起音时刻的最高音，草稿级）")
    ap.add_argument("--jianpu-notes", action="store_true",
                    help="v13.1：在出版级五线谱每个音符下方标注简谱数字(1-7=do re mi fa sol la si"
                         ")+高低八度圆点，输出 _五线谱简谱.png；与纯五线谱版并存")
    ap.add_argument("--title", default=None, help="歌名（写入简谱/五线谱标题，默认取输出文件名）")
    ap.add_argument("--composer", default=None, help="作曲者（写入简谱右上角与 MusicXML 元数据）")
    ap.add_argument("--snap-to-key", action="store_true",
                    help="调性吸附：把离调(疑似转录错音)就近吸附回估计调性的音阶，"
                         "显著降噪；不确定时仅作保守修正，不改已在音阶内的音")
    ap.add_argument("--quantize", type=int, default=0,
                    help="节奏量化：把音符对齐到网格(每拍分数)。8=八分、16=十六分、"
                         "32=三十二分；0=不量化(默认)")
    ap.add_argument("--preset", choices=list(PRESETS.keys()), default=None,
                    help="一键配方：ballad(干净抒情)/pop(满编流行)/solo(清唱独奏)。"
                         "预设作参数基底，任何显式 CLI 参数都会覆盖它")
    ap.add_argument("--no-report", action="store_true",
                    help="不输出转录质检报告(<输出名>_质检报告.txt)；默认会输出")
    args = ap.parse_args()

    # 预设解析：preset 作为参数基底，用户显式写出的 CLI 参数覆盖预设同名项
    if args.preset:
        explicit = _explicit_flags()
        for k, v in PRESETS[args.preset].items():
            tok = _ATTR2TOK.get(k)
            if tok is None or tok not in explicit:
                setattr(args, k, v)
        print("[预设] 已套用配方: %s" % args.preset)

    check_env()

    # L3 采样层：--soundfont auto(默认) 自动探测 .sf2；off/none 强制内置 numpy 合成器
    if args.soundfont and str(args.soundfont).strip().lower() == "auto":
        found = piano_synth.find_soundfont()
        if found:
            print("[采样] 自动启用真实钢琴采样: %s" % found)
            args.soundfont = found   # 关键：把探测到的路径写回，否则下游会拿"auto"当文件路径
        else:
            print("[采样] 未找到 .sf2，使用内置 numpy 合成器（把 .sf2 放进 soundfonts/ 即可启用真实采样）")
            args.soundfont = None
    elif args.soundfont and str(args.soundfont).strip().lower() in ("off", "none", "false"):
        print("[采样] 已关闭真实采样，使用内置 numpy 合成器")
        args.soundfont = None
    elif args.soundfont:
        if not os.path.isfile(args.soundfont):
            print("[采样] 警告：指定 --soundfont 路径不存在: %s，回退内置合成器" % args.soundfont)
            args.soundfont = None

    if args.output:
        out = args.output
    elif args.from_file:
        out = os.path.splitext(args.from_file)[0] + "_piano.mp3"
    else:
        out = os.path.splitext(args.input)[0] + "_piano.mp3"
    if args.from_file:
        print("[1/3] 读取用户乐谱 ...")
        print("[2/3] 渲染钢琴 ...")
        print("[3/3] 导出 mp3 + 五线谱 ...")
    else:
        print("[1/5] mp3 -> wav ...")
        print("[2/5] 音频转 MIDI 转录（首次会下载模型）...")
        print("[3/5] 过滤音符范围 ...")
        print("[4/5] MIDI -> 钢琴合成 ...")
        print("[5/5] 导出 mp3 + 五线谱 ...")
    mp3_to_piano(
        args.input, out,
        reverb=args.reverb, gain=args.gain, soundfont=args.soundfont,
        onset_threshold=args.onset, frame_threshold=args.frame,
        min_note=args.min_note, max_note=args.max_note,
        pedal=not args.no_pedal, tail=args.tail, hpss=args.hpss,
        merge_gap=args.merge_gap, min_note_len=args.min_note_len,
        vel_smooth=args.vel_smooth, keep_midi=args.keep_midi,
        sf2_preset=args.sf2_preset, max_voices=args.max_voices,
        from_file=args.from_file, export_score=not args.no_score, score_png=args.png,
        snap_to_key=args.snap_to_key, quantize=args.quantize,
        report=not args.no_report,
        score_title=args.title, score_composer=args.composer, jianpu=args.jianpu,
        jianpu_notes=args.jianpu_notes,
    )
    print("✅ 完成:", out)


if __name__ == "__main__":
    main()
