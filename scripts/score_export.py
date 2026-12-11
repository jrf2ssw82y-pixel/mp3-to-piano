#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""五线谱导出 / 再导入（零外部依赖，仅用 numpy + pretty_midi + 标准库）。

功能：
  1) midi_to_musicxml(midi, out.xml)  —— 把转录出的 MIDI 写成可编辑的钢琴五线谱
     （双行谱 grand staff，MusicXML 格式，可用 MuseScore / 任意打谱软件打开修改）。
  2) musicxml_to_midi(xml, out.mid)   —— 把用户修改过的 .musicxml 解析回 MIDI，
     供 mp3_to_piano 的 --from 直接渲染更优钢琴曲。
  3) render_score_png(midi, out.png) —— 纯 numpy + zlib 本地渲染一张五线谱视图 PNG，
     无需联网、无需 ImageMagick/LilyPond/MuseScore。

为什么不用 music21：本机 PyPI 网络不可达，music21/Pillow 装不上。故全部手写，
保证「任何环境都能跑」。
"""
import os
import xml.etree.ElementTree as ET

import pretty_midi

# --- 音高 <-> 音名/谱表映射 -----------------------------------------------
# 半音 -> (字母, 升降记号)；C=0,D=2,E=4,F=5,G=7,A=9,B=11 为自然音，alt 取 0/1(升号)
_STEP = ['C', 'C', 'D', 'D', 'E', 'F', 'F', 'G', 'G', 'A', 'A', 'B']
_ALTER = [0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0]
# 半音 -> 全音阶序号（用于五线谱纵向定位：C=0,C#=0,D=1,D#=1,E=2,...）
_DIATONIC = [0, 0, 1, 1, 2, 3, 3, 4, 4, 5, 5, 6]
_STEP_TO_PC = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}


def _pitch_to_step(pitch, prefer_flat=False):
    octave = pitch // 12 - 1
    pc = pitch % 12
    if prefer_flat and pc in (1, 3, 6, 8, 10):
        # 降号调：C#->Db, D#->Eb, F#->Gb, G#->Ab, A#->Bb
        flat_map = {1: ('D', -1), 3: ('E', -1), 6: ('G', -1),
                    8: ('A', -1), 10: ('B', -1)}
        step, alter = flat_map[pc]
        return step, alter, octave
    return _STEP[pc], _ALTER[pc], octave


def _step_to_midi(step, alter, octave):
    return (octave + 1) * 12 + _STEP_TO_PC[step] + alter


def _diatonic(pitch):
    return (pitch // 12 - 1) * 7 + _DIATONIC[pitch % 12]


def _int_text(el):
    if el is None or el.text is None:
        return None
    try:
        return int(float(el.text))
    except (ValueError, TypeError):
        return None


def _note_type(dur_div):
    """把 duration(以 divisions 计) 近似成音符类型名，提升五线谱可读性。"""
    table = [(1920, 'whole'), (960, 'half'), (480, 'quarter'),
             (240, 'eighth'), (120, '16th'), (60, '32nd'), (30, '64th')]
    best = None
    bestd = 1e9
    for d, name in table:
        dd = abs(d - dur_div)
        if dd < bestd:
            bestd = dd
            best = (d, name)
    if best and abs(best[0] - dur_div) <= best[0] * 0.12:
        return best[1]
    return None


# --- 1) MIDI -> MusicXML（可编辑五线谱） ----------------------------------
# 五度圈：fifths>0 升号顺序 F C G D A E B；fifths<0 降号顺序 B E A D G C F
_SHARP_ORDER = ['F', 'C', 'G', 'D', 'A', 'E', 'B']
_FLAT_ORDER = ['B', 'E', 'A', 'D', 'G', 'C', 'F']


def _pc_in_key(step, alter, fifths):
    """该音名+升降是否属于调号内（True=调号已覆盖，无需临时记号）。"""
    if alter == 0:
        return None  # 自然音：若其音名在调号里被升降，则反而是调号外
    if fifths > 0:
        return step in _SHARP_ORDER[:fifths] and alter > 0
    if fifths < 0:
        return step in _FLAT_ORDER[:-fifths] and alter < 0
    return False


def _estimate_key_fifths(notes):
    """按音级分布估调号（五度圈 fifths，-7..+7）。

    修正 v13.0：旧版写死 fifths=0（C 大调）却逐音标 alter=1，
    打谱软件认为临时记号与调号冲突而抑制显示 → 谱面看不到升降号。
    """
    from collections import Counter
    c = Counter(p % 12 for (_s, _e, p, _v) in notes)
    if not c:
        return 0
    major = [0, 2, 4, 5, 7, 9, 11]
    # (fifths, 主音pc)：-4=Ab, -3=Eb, -5=Db, 6=F#, 1=G ...
    candidates = [(0, 0), (1, 7), (-1, 5), (2, 2), (-2, 10),
                  (3, 9), (-3, 3), (4, 4), (-4, 8), (5, 11),
                  (-5, 1), (6, 6), (-6, 11)]
    best = (0, -1)
    for fifths, tonic in candidates:
        scale = {(tonic + s) % 12 for s in major}
        score = sum(v for pc, v in c.items() if pc in scale) - abs(fifths) * 8
        if score > best[1]:
            best = (fifths, score)
    return best[0]


def midi_to_musicxml(midi_path, out_xml, title=None, composer=None,
                     jianpu=False, dots_path=None):
    """导出可编辑钢琴五线谱 MusicXML。

    v13.1 新增 jianpu：给每个音符附加首调简谱数字 lyric（1~7 + 升降前缀），
    并把每个音符的八度点数按顺序写入 dots_path（JSON 列表），供 verovio
    渲染后在数字上/下方精确注入圆点（简谱高低八度记号）。
    这样得到「五线谱 + 数字简谱」对照谱，数字逐个对齐到符头正下方。
    """
    pm = pretty_midi.PrettyMIDI(midi_path)
    notes = []
    for inst in pm.instruments:
        if inst.is_drum:
            continue
        for n in inst.notes:
            notes.append((n.start, n.end, n.pitch, n.velocity))
    if not notes:
        raise RuntimeError("MIDI 无音符，无法导出五线谱")

    try:
        tempo = pm.estimate_tempo()
    except Exception:
        tempo = 120.0
    # 显示用拍速：basic-pitch 的 estimate_tempo 对钢琴曲常估得过快/过慢，
    # 这里只用于五线谱排版（不影响音色/节奏），故夹到 [60,160] 的合理区间，
    # 越界则退回 120，避免小节过碎或过疏导致文件爆炸。
    if not (60.0 <= tempo <= 160.0):
        tempo = 120.0
    fifths = _estimate_key_fifths(notes)

    # ---- v13.1：简谱数字标注所需的主音/八度基准 ----
    jp_tonic = jp_shift = 0
    jp_dots = []  # 按 written note 顺序记录八度点数（>0高音点，<0低音点）
    if jianpu:
        import jianpu_export as _jp
        jp_tonic = _jp._estimate_major_tonic(
            [(s, e, p) for (s, e, p, _v) in notes])
        # 八度基准：全部音符中位八度，使多数音落在中音区（不带点）
        octs = sorted(int(p // 12) for (_s, _e, p, _v) in notes)
        jp_shift = octs[len(octs) // 2] if octs else 0

    beat = 60.0 / tempo
    DIV = 480  # 每四分音符 480 分
    MEAS = DIV * 4  # 4/4 每小节 1920 分
    # v13.0：合法时值表（divisions 的整数倍且为 MusicXML 标准音符时值）。
    # 旧版直接 round(dur/beat*DIV) 会产生 2048、1584 这类非法 duration，
    # verovio/MuseScore 会丢弃这些音 → 谱面只剩零星几个音。
    _LEGAL = [(1920, 'whole', False), (1440, 'half', True),
              (960, 'half', False), (720, 'quarter', True),
              (480, 'quarter', False), (240, 'eighth', False),
              (120, '16th', False), (60, '32nd', False)]
    _DOT = {d: dot for d, _t, dot in _LEGAL}

    def _dur_type(d):
        for dur, t, _dot in _LEGAL:
            if dur == d:
                return t
        return 'quarter'

    def _dur_div(dur_sec):
        raw = max(60, int(round(dur_sec / beat * DIV)))
        d, _t, _dot = min(_LEGAL, key=lambda x: abs(x[0] - raw))
        return d

    # 按「谱表 + 小节」分组；每个 staff 用独立 voice，遵循 MusicXML
    # 标准写法：voice 1 从头写到尾，<backup> 回小节首再写 voice 2。
    song_end = pm.get_end_time()
    from collections import defaultdict
    bym = defaultdict(list)  # (measure, staff) -> [(start_div, dur_div, pitch, vel)]
    maxm = 0
    for (st, en, pitch, vel) in notes:
        st = min(max(st, 0.0), song_end)
        en = min(en, song_end + 0.01)
        if en <= st:
            continue
        # 全局量化到 1/4 拍（120 divisions）网格，避免起音落在非节拍位置
        st_q = round(st / beat * DIV / 120) * 120
        dur_d = _dur_div(en - st)
        m = int(st_q // MEAS)
        sim = st_q - m * MEAS
        if sim >= MEAS:
            sim, m = 0, m + 1
        # 时长不得越过小节尾；越界则裁到小节内并重新取合法值
        if sim + dur_d > MEAS:
            dur_d = max(60, MEAS - sim)
            d, _t, _dot = min(_LEGAL, key=lambda x: abs(x[0] - dur_d))
            dur_d = min(d, MEAS - sim)
        staff = 1 if pitch >= 60 else 2
        bym[(m, staff)].append((sim, dur_d, pitch, vel))
        maxm = max(maxm, m)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">',
        '<score-partwise version="4.0">',
    ]
    if title:
        lines.append('  <work><work-title>%s</work-title></work>' % title)
    if composer:
        lines.append('  <identification><creator type="composer">%s'
                     '</creator></identification>' % composer)
    lines += [
        '  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>',
        '  <part id="P1">',
    ]
    m = 0
    while m <= maxm:
        lines.append('    <measure number="%d">' % (m + 1))
        if m == 0:
            lines.append('      <attributes>')
            lines.append('        <divisions>%d</divisions>' % DIV)
            lines.append('        <key><fifths>%d</fifths></key>' % fifths)
            lines.append('        <time><beats>4</beats><beat-type>4</beat-type></time>')
            lines.append('        <staves>2</staves>')
            lines.append('        <clef number="1"><sign>G</sign><line>2</line></clef>')
            lines.append('        <clef number="2"><sign>F</sign><line>4</line></clef>')
            lines.append('      </attributes>')
        # 按谱表分别输出；每个 staff 都从 cursor=0 开始，独立 voice
        for staff in (1, 2):
            frags = sorted(bym.get((m, staff), []), key=lambda f: (f[0], f[2]))
            if not frags:
                continue
            if staff == 2:
                lines.append('      <backup><duration>%d</duration></backup>' % MEAS)
            cursor = 0
            written = False
            for (start_div, dur_div, pitch, vel) in frags:
                if start_div > cursor:
                    lines.append('      <forward><duration>%d</duration></forward>'
                                 % (start_div - cursor))
                    cursor = start_div
                elif start_div < cursor:
                    continue  # 已被前一音覆盖，避免重叠导致 verovio 丢音
                step, alter, octave = _pitch_to_step(pitch, prefer_flat=(fifths < 0))
                ntype = _dur_type(dur_div)
                lines.append('      <note>')
                lines.append('        <pitch><step>%s</step><alter>%d</alter>'
                             '<octave>%d</octave></pitch>' % (step, alter, octave))
                lines.append('        <duration>%d</duration>' % dur_div)
                lines.append('        <voice>%d</voice>' % staff)
                if ntype:
                    lines.append('        <type>%s</type>' % ntype)
                    if _DOT.get(dur_div, False):
                        lines.append('        <dot/>')
                # MusicXML 元素顺序：pitch → duration → voice → type → dot →
                # accid → staff。调号内已有的升降音不必重复标 accid；
                # 仅调号之外的临时变化音才显式写记号。
                if alter != 0 and _pc_in_key(step, alter, fifths) is False:
                    lines.append('        <accid>%s</accid>'
                                 % ('sharp' if alter > 0 else 'flat'))
                elif alter == 0:
                    # 调号覆盖了此音名的升降，但这里记为自然音 → 需还原号
                    changed = (_SHARP_ORDER[:fifths] if fifths > 0
                               else _FLAT_ORDER[:-fifths] if fifths < 0 else [])
                    if step in changed:
                        lines.append('        <accid>natural</accid>')
                lines.append('        <staff>%d</staff>' % staff)
                if jianpu:
                    import jianpu_export as _jp
                    deg, acc = _jp._pitch_to_degree(pitch, jp_tonic)
                    oct_dots = int((pitch - jp_tonic) // 12) - jp_shift
                    jp_dots.append(oct_dots)
                    jp_txt = acc + str(deg)
                    lines.append('        <lyric number="1" placement="below">'
                                 '<syllabic>single</syllabic><text>%s</text>'
                                 '</lyric>' % jp_txt)
                lines.append('      </note>')
                cursor += dur_div
                written = True
            if written and cursor < MEAS:
                lines.append('      <forward><duration>%d</duration></forward>'
                             % (MEAS - cursor))
        lines.append('    </measure>')
        m += 1
    lines.append('  </part>')
    lines.append('</score-partwise>')

    with open(out_xml, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines))
    if jianpu and dots_path:
        import json
        with open(dots_path, 'w', encoding='utf-8') as f:
            json.dump(jp_dots, f)
    return out_xml


# --- 2) MusicXML -> MIDI（用户修改后再导入） ------------------------------
def musicxml_to_midi(xml_path, out_mid):
    tree = ET.parse(xml_path)
    root = tree.getroot()

    divisions = 480
    tempo = 120.0
    for el in root.iter():
        if el.tag == 'divisions' and el.text:
            try:
                divisions = int(float(el.text))
            except (ValueError, TypeError):
                pass
        if el.tag == 'sound' and el.get('tempo'):
            try:
                tempo = float(el.get('tempo'))
            except (ValueError, TypeError):
                pass

    part = root.find('.//part') or root
    spb = 60.0 / tempo
    measures = part.findall('measure')
    events = []
    m_idx = 0
    for meas in measures:
        for at in meas.findall('attributes'):
            dv = at.find('divisions')
            if dv is not None and dv.text:
                try:
                    divisions = int(float(dv.text))
                except (ValueError, TypeError):
                    pass
        meas_start = m_idx * 4 * spb  # 假定 4/4
        local = 0
        prev_start = None
        for note in meas.findall('note'):
            if note.find('rest') is not None:
                d = _int_text(note.find('duration')) or 0
                local += d
                continue
            pit = note.find('pitch')
            if pit is None:
                d = _int_text(note.find('duration')) or 0
                if note.find('chord') is None:
                    local += d
                continue
            is_chord = note.find('chord') is not None
            step = pit.find('step').text
            alter = _int_text(pit.find('alter')) or 0
            octave = int(pit.find('octave').text)
            pitch = _step_to_midi(step, alter, octave)
            dur = _int_text(note.find('duration')) or 1
            vel_el = note.find('velocity')
            vel = int(vel_el.text) if (vel_el is not None and vel_el.text) else 80
            start_div = prev_start if (is_chord and prev_start is not None) else local
            st = meas_start + start_div / divisions * spb
            en = st + dur / divisions * spb
            events.append((st, en, pitch, vel))
            if is_chord:
                pass
            else:
                local += dur
                prev_start = start_div
        m_idx += 1

    if not events:
        raise RuntimeError("MusicXML 未解析到任何音符，无法再导入")

    pm = pretty_midi.PrettyMIDI(initial_tempo=tempo)
    inst = pretty_midi.Instrument(program=0, name='Piano')
    for (st, en, pitch, vel) in events:
        inst.notes.append(pretty_midi.Note(
            velocity=max(1, min(127, int(vel))),
            pitch=pitch, start=st, end=en))
    pm.instruments.append(inst)
    pm.write(out_mid)
    return out_mid


def load_score(path, tmp_dir):
    """统一入口：返回可供 synth_midi_to_wav 消费的 .mid 路径。

    - .mid / .midi：直接返回
    - .musicxml / .xml：解析回 MIDI 后返回临时文件
    """
    low = path.lower()
    if low.endswith('.mid') or low.endswith('.midi'):
        return path
    if low.endswith('.musicxml') or low.endswith('.xml'):
        os.makedirs(tmp_dir, exist_ok=True)
        out_mid = os.path.join(tmp_dir, "imported_score.mid")
        musicxml_to_midi(path, out_mid)
        return out_mid
    raise RuntimeError("不支持的乐谱格式（仅支持 .mid / .musicxml / .xml）：%s" % path)


# --- 3) 纯 numpy 渲染五线谱视图 PNG（无第三方绘图库） ---------------------
def _write_png(path, arr):
    import struct
    import zlib
    H, W = arr.shape[:2]
    raw = bytearray()
    for y in range(H):
        raw.append(0)  # filter type 0 (None)
        raw.extend(arr[y].tobytes())
    comp = zlib.compress(bytes(raw), 9)

    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data +
                struct.pack(">I", zlib.crc32(typ + data) & 0xffffffff))

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(sig + chunk(b"IHDR", ihdr) + chunk(b"IDAT", comp) +
                chunk(b"IEND", b""))


def render_score_png(midi_path, out_png, title=None, composer=None,
                     notes_override=None, tempo_override=None,
                     measures_per_row=8, positioned=None):
    """渲染五线谱视图 PNG。

    v12.5 起支持与简谱联动：
      positioned       —— [(start_beat, dur_beats, pitch)]，由简谱的条目流
                          经 items_to_positioned() 转出。传入后五线谱与简谱
                          共用同一条排版流：行数、小节、音符位置逐一对齐，
                          可逐行对照（推荐，与 --jianpu 联动时自动启用）。
      notes_override   —— 旧式入口：只画这根旋律线 [(st,en,pitch)]（秒为单位），
                          排版仍按拍位独立计算，行数可能与简谱不完全一致；
      tempo_override   —— 与简谱相同的显示拍速（倍频折半归一后）；
      measures_per_row —— 与简谱对照时传 4（= 简谱每行 16 拍）。
    都不传则维持旧行为：画 MIDI 全部音符（钢琴卷帘式总览）。
    """
    import numpy as np

    if positioned is not None:
        if not positioned:
            raise RuntimeError("排版流为空，无法绘制五线谱")
        tempo = float(tempo_override) if tempo_override else 120.0
        beat = 60.0 / tempo
        mps = measures_per_row
        bpr = mps * 4                       # 每行拍数（与简谱一致）
        systems = max(int(sb // bpr) for sb, _d, _p in positioned) + 1
        measures = systems * mps
        end_time = 0.0                      # positioned 路径不使用秒
        notes = []
    elif notes_override is not None:
        notes = [(st, en, p) for (st, en, p) in notes_override if en > st]
        if not notes:
            raise RuntimeError("旋律线为空，无法绘制五线谱")
        tempo = float(tempo_override) if tempo_override else 120.0
        end_time = max(en for (_st, en, _p) in notes)
    else:
        pm = pretty_midi.PrettyMIDI(midi_path)
        notes = []
        for inst in pm.instruments:
            if inst.is_drum:
                continue
            for n in inst.notes:
                notes.append((n.start, n.end, n.pitch))
        if not notes:
            raise RuntimeError("MIDI 无音符，无法绘制五线谱")
        try:
            tempo = pm.estimate_tempo()
        except Exception:
            tempo = 120.0
        end_time = pm.get_end_time()

    if positioned is None:
        beat = 60.0 / tempo
        total_beats = end_time / beat
        measures = max(1, -(-int(total_beats) // 4))  # ceil
        mps = measures_per_row  # 每行小节数（与简谱对照时传 4）
        systems = max(1, -(-measures // mps))
    # positioned 路径的 beat/measures/mps/systems 已在分支内按简谱排版流算好

    W = 1500
    margin_x = 60
    margin_top = 40
    staff_step = 11
    yA3_off = 150
    system_pitch = 300
    H = margin_top + systems * system_pitch + 40

    arr = np.full((H, W, 3), 255, dtype=np.uint8)

    def hline(y):
        if 0 <= y < H:
            arr[y:y + 2, margin_x:W - margin_x] = 0

    def vline(x, y0, y1):
        if x < 0 or x >= W:
            return
        a, b = min(y0, y1), max(y0, y1)
        if 0 <= a < H and 0 <= b < H:
            arr[a:b, x:x + 2] = 0

    for s in range(systems):
        yA3 = margin_top + yA3_off + s * system_pitch
        for d in (18, 20, 22, 24, 26):       # 低音谱表
            hline(int(yA3 - (d - 26) * staff_step))
        for d in (30, 32, 34, 36, 38):       # 高音谱表
            hline(int(yA3 - (d - 26) * staff_step))

    rx = max(3, int(staff_step * 0.55))
    ry = max(2, int(staff_step * 0.45))
    mw = (W - 2 * margin_x) / mps

    # 小节线（浅灰，v12.5 新增）：方便与简谱逐小节对照
    for s in range(systems):
        yA3 = margin_top + yA3_off + s * system_pitch
        y_top = int(yA3 - (38 - 26) * staff_step)   # 高音谱表顶线
        y_bot = int(yA3 - (18 - 26) * staff_step)   # 低音谱表底线
        for mi in range(s * mps, min((s + 1) * mps, measures) + 1):
            bx = int(margin_x + (mi % mps) * mw)
            if mi % mps == 0:
                continue  # 行首不画，避免与谱表左端重叠
            arr[y_top:y_bot, bx:bx + 2] = (190, 190, 190)

    def _draw_head(x, y, D):
        rx2 = max(3, int(staff_step * 0.55))
        ry2 = max(2, int(staff_step * 0.45))

        def ledger(d):
            ly = int(yA3_ref[0] - (d - 26) * staff_step)
            if 0 <= ly < H:
                arr[ly:ly + 2, max(0, x - 7):min(W, x + 7)] = 0

        if D > 38:
            for ld in range(40, D + 2, 2):
                ledger(ld)
        elif D < 18:
            for ld in range(16, D - 2, -2):
                ledger(ld)
        elif 26 < D < 30:
            ledger(28)

        for dy in range(-ry2, ry2 + 1):
            for dx in range(-rx2, rx2 + 1):
                if (dx * dx) / (rx2 * rx2) + (dy * dy) / (ry2 * ry2) <= 1:
                    px, py = x + dx, y + dy
                    if 0 <= px < W and 0 <= py < H:
                        arr[py, px] = 0
        if D >= 28:
            vline(x + rx2, y, y + 18)
        else:
            vline(x - rx2, y - 18, y)

    yA3_ref = [0]

    if positioned is not None:
        # 联动路径：按简谱条目流的绝对拍位摆放，逐行逐小节与简谱对齐
        for (sb, _dur, pitch) in positioned:
            row = int(sb // bpr)
            frac = (sb - row * bpr) / bpr
            s = min(row, systems - 1)
            yA3_ref[0] = margin_top + yA3_off + s * system_pitch
            x = int(margin_x + frac * (W - 2 * margin_x))
            D = _diatonic(pitch)
            y = int(yA3_ref[0] - (D - 26) * staff_step)
            _draw_head(x, y, D)
    else:
        for (start, end, pitch) in notes:
            m_idx = int(start / beat / 4)
            s = min(m_idx // mps, systems - 1)
            yA3_ref[0] = margin_top + yA3_off + s * system_pitch
            x = int(margin_x + (m_idx % mps) * mw +
                    ((start - m_idx * 4 * beat) / beat) * (mw / 4))
            D = _diatonic(pitch)
            y = int(yA3_ref[0] - (D - 26) * staff_step)
            _draw_head(x, y, D)

    # 顶部标题/作曲者（v12.4）：PIL 可用时叠加中文字标题，不可用时静默跳过
    if title or composer:
        try:
            from PIL import Image, ImageDraw, ImageFont
            img = Image.fromarray(arr)
            draw = ImageDraw.Draw(img)
            font = None
            for fp in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf"):
                if os.path.isfile(fp):
                    font = ImageFont.truetype(fp, 36)
                    break
            if font is not None:
                if title:
                    tw = draw.textlength(title, font=font)
                    draw.text(((W - tw) / 2, 8), title, fill=(0, 0, 0), font=font)
                if composer:
                    sf2 = ImageFont.truetype(fp, 22)
                    draw.text((W - margin_x - draw.textlength(composer, font=sf2),
                               52), composer, fill=(60, 60, 60), font=sf2)
                arr = np.asarray(img)
        except Exception:  # noqa: BLE001  无 PIL/字体时标题降级为不显示
            pass

    _write_png(out_png, arr)
    return out_png
