# mp3-to-piano

把任意歌曲 / 音频**离线**转成钢琴演奏版，并生成出版级真五线谱 + 简谱数字对照谱。全部本地脚本完成，不依赖任何云服务。

> WorkBuddy Skill，当前版本 **v13.1**。

![license](https://img.shields.io/badge/license-MIT-blue.svg)
![python](https://img.shields.io/badge/python-3.9--3.11-blue.svg)

## 能做什么

- **MP3 → 钢琴曲**：Basic Pitch（Spotify 开源多音高检测）转录成 MIDI，再合成钢琴音频。
- **双音色引擎**：默认内置 numpy 物理建模合成（零依赖）；放入 `.sf2` SoundFont 后自动切换**真实钢琴采样**（tinysoundfont → fluidsynth 降级链）。
- **真五线谱（v13.0）**：verovio WASM 渲染，谱号 / 调号 / 升降号 / 时值 / 符尾齐全，不再是手绘示意图。
- **简谱数字对照谱（v13.1）**：五线谱下方逐音标注 `1-7` 首调数字，八度高低用数字上 / 下方加点表示。
- **简谱 → 钢琴 MP3（v12.6）**：反向链路，"听歌写谱 → 改谱 → 弹出来"闭环，简谱成为可编辑的乐谱源代码。
- **一键预设 / 调性吸附 / 节奏量化 / 转录质检**：v9 四件套已并入主脚本。
- **离线声波画布**：附单文件 HTML，拖入音频即可看波形 + 频谱动画。

## 示例成品

以下音频与谱面均由本工具生成，放在 [`examples/`](examples/) 目录，可直接点开试听 / 查看：

| 类型 | 文件 | 说明 |
| --- | --- | --- |
| 钢琴（真实采样） | [珊瑚海 · 同 MIDI 钢琴对比](examples/珊瑚海_同MIDI_钢琴对比.mp3) | 同一份 MIDI 用真实钢琴采样渲染 |
| 钢琴（关踏板） | [珊瑚海 · 关踏板尾0.35](examples/珊瑚海_钢琴_关踏板_尾0.35.mp3) | 关掉延音踏板，音符更分明 |
| 古筝 | [珊瑚海 · FluidR3 大正琴（Koto）](examples/珊瑚海_筝版_FluidR3_Koto.mp3) | 换非钢琴音色的效果 |
| 钢琴（L3 真采样） | [比我幸福 · L3 真采样](examples/比我幸福_L3_真采样.mp3) | 真实钢琴采样渲染 |
| 五线谱 + 简谱数字 | [珊瑚海 · 带数字对照谱](examples/珊瑚海_五线谱带数字.png) | v13.1 真五线谱，下方逐音标 `1-7` 首调数字 |

## 快速开始

### 环境

- Python **3.9 ~ 3.11**（3.12+ 装不上 basic-pitch：依赖 numpy<2 / TF 无新版 wheel）
- `ffmpeg`（在 PATH 中，或用环境变量 `FFMPEG_EXE` 指定绝对路径）

```bash
pip install basic-pitch pretty_midi numpy scipy soundfile
# 遇到 ml_dtypes 版本冲突：
pip install "ml-dtypes==0.5.1"
# 真实钢琴采样（可选，推荐）
pip install tinysoundfont
```

> basic-pitch 自带 ONNX 模型，装有 `onnxruntime` 时**无需 TensorFlow、无需联网下载权重**，开箱即用。

### 转换

```bash
# 默认数学合成（稳，先听大概）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3

# 真实钢琴采样（推荐）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --soundfont piano.sf2

# 鼓点重/节奏飘 → 先分离打击乐再转录（最大杠杆）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --hpss

# 出带简谱数字的真五线谱
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 \
  --png --jianpu-notes --title "歌曲名" --composer "作者"
```

### 简谱 → 钢琴 MP3

```bash
# 简谱文本 → 钢琴 MP3
python scripts/jianpu_to_piano.py song.jianpu.txt -o song_piano.mp3 --png

# 旋律 MIDI/MusicXML → 简谱文本（反向导出，闭环）
python scripts/melody_to_jianpu.py melody.musicxml -o song.jianpu.txt
```

简谱文本格式（JTF v1）：头部 `1=G#` / `4/4` / `bpm=95` 选填；音符 `[升降][1-7][八度][时值]`，如 `#4` / `3'`（高八度）/ `3,`（低八度）/ `5--`（3 拍）/ `/2`（八分）/ `.`（附点）；`0` 为休止符，`|` 为小节线。

## 脚本一览

| 脚本 | 作用 |
| --- | --- |
| `scripts/mp3_to_piano.py` | 主流程：转录 → 清理 → 合成 → 出谱 |
| `scripts/jianpu_export.py` | 简谱 PNG 导出、旋律分析、首调映射 |
| `scripts/score_export.py` | MIDI → 标准 MusicXML（含简谱数字 lyric） |
| `scripts/verovio_score.py` | verovio WASM 渲染真五线谱 PNG + 八度点注入 |
| `scripts/piano_synth.py` | 三级降级钢琴合成（tinysoundfont / fluidsynth / numpy） |
| `scripts/jianpu_to_piano.py` | 简谱文本 → 钢琴 MP3 |
| `scripts/melody_to_jianpu.py` | 旋律 MIDI/MusicXML → 简谱文本 |
| `scripts/list_presets.py` | 列出 `.sf2` 里的预设编号（换乐器用） |

## 真五线谱渲染依赖

v13.0+ 的真五线谱走 **node + verovio WASM（字体内嵌）+ resvg-py**，绕开 Python wheel 的字体资源缺失问题：

```bash
# node 环境装 verovio WASM
npm install verovio
pip install resvg-py
python scripts/verovio_score.py in.mid -o out.png --jianpu --title "歌曲名"
```

> 注意：`resvg-py` 在 Python 3.9 的 venv 里源码构建容易卡住，建议在默认 Python 环境（3.13）里装，专门跑出谱链路。转录链路（basic-pitch）仍需 3.9~3.11，两条链路可用不同环境。

## 已知边界

- 转录质量取决于原曲：人声旋律、清晰和声效果好；重度失真、强鼓点、复杂编曲会有误判。
- "节奏业余 / 有怪音"是**转录层**问题，换音色 / 调混响解决不了，需调 `--onset / --frame` 或人工修 MIDI。
- `--soundfont` 只换音色、不动转录。
- 简谱是单旋律记谱，反向生成的是主旋律钢琴版（无伴奏和弦）。
- 五线谱用固定调、简谱用首调（`1=主音`），同一音两边写法不同属正常。

详细踩坑记录、全部 CLI 参数与实测数据见 [`SKILL.md`](SKILL.md)。

## License

MIT
