---
name: mp3-to-piano
description: 把 mp3 / wav 等音频转换成钢琴曲（钢琴版 / 钢琴伴奏 / 钢琴翻弹）时使用。完全本地脚本完成，无需联网（首次运行 basic-pitch 会下载约 100MB 模型权重）。当用户说"把这首歌变成钢琴曲""转成钢琴伴奏""做个钢琴翻弹版"等意图时调用。
---

# MP3 → 钢琴曲

把任意歌曲/音频离线转成钢琴演奏版。本地完成，**默认零采样依赖**：未放 SoundFont 时用内置 numpy 合成器；一旦在 `soundfonts/` 下放入 `.sf2`，`--soundfont auto`（默认）会自动启用真实钢琴采样，音色天花板直线提升。

## 原理

1. **mp3 → wav**：ffmpeg 转 22050Hz 单声道（basic-pitch 推荐输入）
2. **音频转 MIDI 转录**：basic-pitch（Spotify 开源的神经网络多音高检测）把频谱转录成 MIDI 音符。若开 `--hpss`，转录前先用 librosa 做谐波/打击乐分离，只把旋律(谐波)轨送进去，避开鼓点误判
3. **音符过滤**（可选）：按音高范围去除底鼓/超高频误判
4. **MIDI → 钢琴 WAV**：默认用内置 numpy 加法合成器（建模钢琴声学特征）；若检测到 `.sf2` 则自动换用**真实钢琴采样**渲染（tinysoundfont C 引擎，立体声、音色天花板远高于数学合成）
5. **WAV → mp3**：ffmpeg 导出 192kbps 钢琴版

## 依赖

```bash
# 系统
ffmpeg          # 在 PATH 中，或用环境变量 FFMPEG_EXE 指定绝对路径

# Python —— 必须 3.9~3.11（3.12+ 装不上 basic-pitch：其依赖 numpy<2/TF 无新版 wheel）
pip3 install basic-pitch pretty_midi numpy scipy soundfile
# 注意：basic-pitch 会顺带安装 tensorflow/jax，若遇到 ml_dtypes 版本冲突，执行：
#   pip3 install "ml-dtypes==0.5.1"

# 真实钢琴采样渲染（--soundfont 用，可选但推荐）
#   引擎 A（优先，纯 pip，3.9 也能用）：
pip3 install tinysoundfont
#   引擎 B（回退，需系统库）：pip install pyfluidsynth + 系统装 fluidsynth
#   钢琴 SoundFont：FreePats UprightPianoKW(CC0, 6MB) / FluidR3_GM / Salamander Grand
```

脚本启动时会自动做环境自检（Python 版本 / ffmpeg / basic-pitch），不通过会给出修复指引后退出。

**关于模型权重**：basic-pitch 安装包内已自带 ONNX 格式模型（`nmp.onnx`），装有 `onnxruntime` 时**无需 TensorFlow、无需联网下载权重**，开箱即用。只有走 TF 后端才需要首次联网下载约 100MB 权重。

## Windows / 沙箱环境跑通指南（已实测）

在「无 ffmpeg + 默认 Python 3.13」的 Windows 机器上，按以下方式可完整跑通：

```bash
# 1) 用系统已有的 Python 3.9~3.11 建 venv（py -0 可列出已装版本）
py -3.9 -m venv venv39
venv39/Scripts/python.exe -m pip install basic-pitch pretty_midi numpy scipy soundfile

# 2) 没有 ffmpeg？用 imageio-ffmpeg 拿静态二进制，再用 FFMPEG_EXE 指过去
venv39/Scripts/python.exe -m pip install imageio-ffmpeg
# 二进制位置：<venv>/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-*.exe

# 3) 运行（FFMPEG_EXE 指向上面的二进制；沙箱中建议加 PYTHONDONTWRITEBYTECODE=1
#    避免向系统 Python 目录写 __pycache__ 被拦截）
FFMPEG_EXE="<ffmpeg绝对路径>" PYTHONDONTWRITEBYTECODE=1 \
  venv39/Scripts/python.exe scripts/mp3_to_piano.py 输入.mp3 -o 输出.mp3
```

实测环境：Windows + Python 3.9.5 + basic-pitch 0.4.0（ONNX 后端）+ imageio-ffmpeg 静态二进制，端到端通过。

## 用法

```bash
python3.11 scripts/mp3_to_piano.py 输入.mp3 -o 输出.mp3
```

### 参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `input` | 必填 | 输入 mp3 路径 |
| `-o/--output` | `<输入名>_piano.mp3` | 输出 mp3 路径 |
| `--reverb` | `0.18` | 混响量 0–0.6，越大空间感越强 |
| `--gain` | `0.9` | 整体音量增益 |
| `--onset` | `0.5` | 转录 onset 阈值，越低音符越密 |
| `--frame` | `0.3` | 转录 frame 阈值，越低音符越密 |
| `--min-note` | `21` | 最低音高 MIDI 号（默认 A0），过滤低频误判 |
| `--max-note` | `108` | 最高音高 MIDI 号（默认 C8） |
| `--soundfont` | `auto` | 真实钢琴采样开关：**`auto`（默认）= 自动探测 `soundfonts/` 下的 `.sf2` 启用真实采样**（无则回退 numpy）；`off`= 强制内置 numpy 合成器（最稳、零采样依赖）；也可直接传 `.sf2` 路径。引擎顺序：**tinysoundfont（纯 pip，优先）→ fluidsynth（回退）→ numpy** |
| `--no-pedal` | 关 | `--soundfont` 时关闭延音踏板（默认踩下，连奏更自然；关掉各音更分明、更"颗粒"） |
| `--tail` | `0.35` | `--soundfont` 时每个音的松键延音尾巴秒数。真实钢琴连奏的核心手段（小体积 SF2 的踏板常无效，靠延长余响衔接邻音）；越大越连奏、过大发糊 |
| `--hpss` | 关 | 转录前用 HPSS 谐波/打击乐分离，只把旋律(谐波)轨喂给 basic-pitch。减少鼓点/打击乐误判导致的怪音与节奏漂移（流行/电音/鼓点重的歌强烈建议开；纯钢琴/人声独唱提升小可不开）。零额外依赖（librosa 已随 basic-pitch 环境可用） |
| `--merge-gap` | `0.09` | 同音高、间隙小于此值(秒)的相邻音符合并为一个长音。越大越合并（修碎音），过大会吞掉快速重复音 |
| `--min-note-len` | `0.045` | 丢弃时值小于此值(秒)的孤立超短音（二次去转录噪声）。越大越去噪，但快歌装饰音易丢；与 basic-pitch 自带 ~127ms 阈值互补 |
| `--vel-smooth` | `0.5` | 力度向全曲均值压缩比例 0–1。越大力度越均匀（去"忽大忽小顿挫"），越小越保留原动态 |
| `--keep-midi` | 关 | 保留转录+清理后的中间 MIDI（输出同名 `.mid`），便于逐音对比调试 / 手动改谱后再渲染 |
| `--sf2-preset` | 无 | `--soundfont` 时强制指定预设编号；不填则自动选「名字含 piano」的预设。**想换非钢琴乐器必须显式指定**——先用 `python scripts/list_presets.py <你的.sf2>` 列出编号（GM 常见：104 Sitar / 106 Shamisen / 107 Koto / 151 Taisho Koto / 40 Violin） |
| `--max-voices` | `0`(不限制) | **复音限制器**：同一时刻最多保留 N 个最响的音，重叠中的弱音被剔除 → 直接去糊。满编流行歌经 basic-pitch 转录后常堆叠成大量同时响的音，numpy 合成器等权叠在一起就糊；设 `4~6` 可显著突出旋律与关键和声（例：陈晓东《比我幸福》原版平均复音 4.67、偏糊，限到 4 后明显干净） |
| `--from` | 无 | **再导入模式**：传入你修改过的 `.musicxml` 或导出的 `.mid`，跳过转录/HPSS 直接渲染更优钢琴曲（人机协作精修闭环） |
| `--no-score` | 关 | 不导出可编辑五线谱 `.musicxml`；默认会导出，便于你在打谱软件里修改后 `--from` 回灌 |
| `--png` | 关 | 额外渲染一张五线谱视图 PNG（纯本地生成，无需联网），方便直接预览 |

## 调优建议

- **鼓点重/节奏飘/怪音多（最大杠杆）** → 加 `--hpss` 先分离打击乐再转录，低频鼓点误判可减少约 68%（实测《Four Leaf Clover》音符数 2984→1107、低频音符 397→127），音符更干净、更连贯
- **音符太稀疏/丢旋律** → 调低 `--onset 0.3 --frame 0.2`
- **噪声多/误判鼓点** → 调高 `--onset 0.6`，或收窄 `--min-note 36`（去掉低音区底鼓误判）
- **想要更"厅堂"感** → 调高 `--reverb 0.3`
- **追求录音级真实钢琴** → `pip install tinysoundfont` + 一个钢琴 SoundFont（如 FreePats UprightPianoKW / FluidR3_GM.sf2），用 `--soundfont` 渲染。引擎自动选 tinysoundfont，缺依赖再回退 fluidsynth。觉得太糊可加 `--no-pedal` 让各音更分明。
- **转录碎片/力度不稳（小杠杆，已暴露）** → 先 `--keep-midi` 导出 MIDI 听一遍，定位是转录层还是渲染层问题；再调 `--merge-gap 0.12`（更积极合并碎音）、`--vel-smooth 0.7`（力度更平）、`--min-note-len 0.06`（更去噪）。默认值已是 v1–v6 最佳配方，大部分歌无需动。
- **满编流行歌"糊成一锅"（最常见抱怨）** → 核心是复音堆叠，而非音色。用 `--max-voices 4`（或 5/6）直接砍掉同时响的弱音；再配 `--reverb 0.12`（降混响让各音更分明）、`--vel-smooth 0.25`（保留原动态、别压平）、`--merge-gap 0.10`（轻微合并碎音）。**"干净抒情歌"预设（实测《比我幸福》A/B 明显更清晰）**：
  ```
  --hpss --max-voices 4 --merge-gap 0.10 --vel-smooth 0.25 --reverb 0.12 --min-note-len 0.06
  ```
  仍觉得糊就把 `--max-voices` 降到 3；觉得太单薄就升到 5~6。这招只改密度不改变音色——想要"真钢琴"质感仍要走 SoundFont（见上）。
- **换更大编制钢琴 SF2（中等杠杆）** → 把 `--soundfont` 指向 Salamander Grand / FluidR3_GM 等长采样 SF2。渲染器会**自动探测余响长度**：短采样(余响<1.5s)保持常踩踏板+尾巴；长采样(余响>1.5s)自动关掉常踩踏板、改用自然衰减衔接（否则会糊）。即你换上大钢琴，踏板会"自动生效"，不用改代码。

## 转录脏 MIDI 的渲染铁律：尾巴必须短于音符间距（v12.3 实测）

机器转录出的 MIDI 有个特性：**音符很密**。《珊瑚海》清理后 690 个音 / 252.6 秒 → **平均音间距 0.37 秒**。
而 `--tail`（松键尾巴）一旦接近或超过这个间距，**全曲每个音的余音都会拖到下一个音身上**，相邻音级（二度关系）重叠 → **拍频** → 听感立刻变成「一个音听出好几个调」+ 一片噪声。

实测（同一份 MIDI，`--reverb 0.12 --vel-smooth 0.25`，只改踏板与尾巴）：

| | **尾巴 0.2**（< 间距） | **尾巴 0.35**（≈ 间距） |
|---|---|---|
| **关踏板** | ✅ 干净、连奏够用（已听感确认） | ❌ 糊、"多个调"（已听感确认） |
| **开踏板** | ✅ **用户勉强收货的最终版**（2026-09 确认） | ❌ 最脏（已听感确认） |

**《珊瑚海》用户收货配方（可作同类满编流行歌起点）**：
```
--from 精修.mid --soundfont piano.sf2 --tail 0.2 --vel-smooth 0.25 --reverb 0.12
# （踏板默认开 + 短尾巴；音符密度高的歌 tail 别超过 0.2~0.25）
```

**结论：`--tail` 的经验上限 ≈ 平均音间距 × 0.6。** 音符越密（快歌 / 满编）尾巴越要短。先算 `音符数 ÷ 时长` 再定尾巴。

**推论：踏板和长尾巴都是「转录误差的放大器」。** 它们延长每个音，把 MIDI 里本来的杂质（碎片、泛音幻影、错音）从"一闪而过的瞬间"放大成"持续可闻"。
→ **干净的 MIDI 才配开踏板；在脏 MIDI 上开踏板 = 把缺陷放大。** 顺序反了会越"还原"越难听。

### MIDI 降噪的收益天花板（实测，别再盲目抛光）
| 步骤 | 音符数 | 相对削减 |
|---|---|---|
| `--keep-midi` 存下的原始转录 | 1230 | — |
| 渲染器 `_clean_notes` 合并碎片后（**真正发声的数量**） | **690** | **−44%** |
| 再消谐波幻影（未实装；有误伤"八度加厚"的风险） | 662 | 仅再 −4% |

并且实测：清理后同时响的音里，**不协和音程（小二/大二/三全音/大七）只有 2 对 = 2.7%** —— MIDI 的"和声"其实已经干净。

**结论：MIDI 侧抛光的边际收益已低于 5%。** 收益最大的一步（碎片合并）渲染器已经在做。要再上一个台阶，得换**输入端**（demucs 分轨后分别转录），而不是继续在 MIDI 上磨。

> ⚠️ 注意 `--keep-midi` 存的是**清理前**的 MIDI（本例 1230 音），而实际发声的是清理后的 690 音。用 `--from` 回灌时渲染器会再清理一次，**结果一致、不会出错**——但直接看 MIDI 文件里的音符数会误以为更密。

## 实战调参记录（v1–v5 经验沉淀，可直接抄）

本技能在真实歌曲《Four Leaf Clover》(5:40) 上迭代了 5 版，以下为可复用的实证结论，不是拍脑袋建议。

### A. 数学合成路径（默认，无 `--soundfont`）
- v1 默认参数被听出「像电子琴不像清脆钢琴」→ v2 改**逐谐波衰减包络**后明显改善；v3 加**延音踏板 + 碎片清理**更连贯；v4 收紧转录阈值（`--onset 0.5 --frame 0.3`）+ 调性过滤 + 软量化 → 音色最接近钢琴，但被听出**「节奏像业余人弹、偶发怪音」**（这是转录层问题，不是合成层）。
- 结论：数学合成路径靠「逐音松键尾巴 + 轻混响(0.18) + 力度平滑」自带给连奏，无需额外调。

### B. 真实采样路径（`--soundfont`）
- v5 换真实 Kawai 立式钢琴采样（FreePats UprightPianoKW，6MB，CC0）→ **音色天花板远高于数学合成**，是最大一步升级。
- 但初版「断断续续、流畅度比 v4 差」：实测定位两个根因——
  1. ❌ **节奏抖动**：检查渲染循环发现已精确到采样点，不存在（没白改）。
  2. ❌ **踏板连奏**：合成两音 + 2s 长间隙测试，踏板开/关在 1.6s 后 RMS 都 = 0 → **小体积 SF2 采样太短，CC64 踏板对其完全无效**，音在采样结束即死。
  3. ✅ **真连奏手段 = `--tail` 松键延音尾巴**：间隙段 RMS `0.0196`(无尾) → `0.0904`(尾 0.35s)，衔接度 **4.6×**。
- v5b 把 V4 的连奏机制搬到真采样上（`--tail 0.35` + 混响 0.18 + 音符清理）→ 非静音帧 **93% → 98.3%**，连奏回来且保留真钢琴音色。

### C. 抄作业命令
```bash
# 默认数学合成（稳，先听个大概）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3

# 真实钢琴采样（推荐，音色天花板高）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --soundfont piano.sf2

# 采样版太糊 → 收尾巴
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --soundfont piano.sf2 --tail 0.15

# 采样版想要各音分明、颗粒感 → 关踏板
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --soundfont piano.sf2 --no-pedal

# 大编制长采样 SF2（如 Salamander Grand）→ 踏板真正生效，可让尾巴交给踏板
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --soundfont salamander.sf2

# 转录太稀疏/丢旋律
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --onset 0.3 --frame 0.2

# 噪声/鼓点误判多
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --onset 0.6 --min-note 36

# 鼓点重/节奏飘/怪音多（最大杠杆）→ 先分离打击乐再转录
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --soundfont piano.sf2 --hpss
```
> ⚠️ **关键边界**：`--soundfont` 只换音色、不动转录。若听完觉得「节奏业余/有怪音」，那是 basic-pitch 转录层的问题，靠音色参数（reverb/tail/pedal）解决不了，需回到 `--onset/--frame` 重新转录或换 MIDI 重编。

### D. 打击乐分离（`--hpss`，v6 最大杠杆落地）
- 听感上「节奏飘、混杂怪音」的最大单一来源是 **basic-pitch 把鼓点/打击乐误判成快速装饰音或低频怪音**。
- v6 在转录前插入 librosa HPSS 谐波/打击乐分离，只把旋律(谐波)轨喂给转录器。
- 实测《Four Leaf Clover》(5:40)：
  - 音符总数 **2984 → 1107**（砍掉 63% 噪声音符）
  - 低频鼓点误判音符 **397 → 127（减少 68%）**，极低频(C1 以下) **1.2% → 0.0%**
  - 平均音符时长 **0.38s → 0.55s**（残余音符更连贯、更稳定）
  - 渲染后静音帧 **2.1% → 1.1%**（断续感减半），单首歌处理耗时约 **1.3 分钟**（纯 CPU、零新增依赖）
- 结论：`--hpss` 是性价比最高的「流畅度提升」开关，流行/电音/鼓点重的歌默认就该开；纯钢琴独奏或清唱人声提升有限、可不开。

### E. 小杠杆 + 中等杠杆落地（v7）
- **小杠杆（暴露参数）**：把原本硬编码的转录清理参数（合并间隙 / 最短音 / 力度平滑）全部暴露为 `--merge-gap / --min-note-len / --vel-smooth`，并新增 `--keep-midi`（保留中间 MIDI 便于调试）。这些参数与"歌的风格"相关，不同歌曲可微调，但默认值已是 v1–v6 迭代出的最佳配方，大部分歌无需动。
- **中等杠杆（SoundFont 自适应）**：新增 `_detect_ringout()` 在渲染前自动探测 SF2 单音余响长度，自适应选择「常踩踏板+尾巴」还是「自然衰减」策略，并新增 `--sf2-preset` 指定钢琴预设。意义：当前自带的 UprightPianoKW 余响仅 0.2s（极短采样），必须靠 `--tail` 补连奏；而一旦你换成余响数秒的大编制三角钢琴，渲染器会**自动切到自然衰减、让踏板真正生效**，连奏更自然且不糊。这部分代码已就绪，只等你提供更大的 SF2 即可见效（见下节）。
- **实测验证**：V7 与 V6（HPSS+真采样）输出逐字节相同 → 新代码零回归；自适应探测正确判定当前 SF2 为短采样并沿用踏板+尾巴。

## 升级到更大钢琴 SoundFont（中等杠杆的落地指引）

中等杠杆的"真收益"——让延音踏板真正生效、连奏接近录音级——需要**更长的采样 SF2**（当前自带的 UprightPianoKW 仅 6MB、余响 0.2s，踏板无效）。渲染器已自适应就绪，你只需提供更大的 SF2：

1. **下载**：**走国内 Debian 镜像最快最稳**（v12.2 实测：清华源 7.3MB/s，119MB 的 FluidR3_GM 16 秒下完），远好于 GitHub release CDN。
   ```bash
   # FluidR3_GM：141MB / 189 个 preset（含钢琴、Koto、Shamisen、Violin…）
   curl -LO --ssl-no-revoke \
     https://mirrors.tuna.tsinghua.edu.cn/debian/pool/main/f/fluid-soundfont/fluid-soundfont-gm_3.1-6_all.deb
   # .deb 是 ar 归档。Git Bash 下既没 ar 也没 7z，用自带脚本直接抽：
   python scripts/extract_sf2_from_deb.py fluid-soundfont-gm_3.1-6_all.deb soundfonts/
   ```
   - **更小的应急选择**：`timgm6mb-soundfont`（同镜像 `/debian/pool/main/t/timgm6mb-soundfont/`，仅 5.7MB / 136 个 preset，能跑但音色偏薄、低音尤其单薄）
   - **Salamander Grand Piano**（CC0，~120MB）：搜索 `SalamanderGrandpiano` 仓库的 `.sf2` 发布物
   - ⚠️ Windows 下 curl 若报 `CRYPT_E_REVOCATION_OFFLINE` 等 SSL 错，加 `--ssl-no-revoke` 即可绕开
   - 解出的 `.sf2` 放到 `soundfonts/`（tinysoundfont C 引擎支持 `.sf2` / `.sf3`）
2. **列预设选音色（可选）**：默认只挑「名字含 piano」的预设；想指定别的乐器，先
   `python scripts/list_presets.py <你的.sf2>` 打印全部编号，再 `--sf2-preset <编号>`。
3. **渲染**：`python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --soundfont <大钢琴>.sf2`
   - 渲染器会自动探测到余响 >1.5s → 关掉常踩踏板、改用自然衰减，连奏自然且不糊。
4. **若仍想用常踩踏板**：传较小的 `--tail 0.2` 之类，避免长采样叠加发糊。

> 注：当前 `soundfonts/piano.sf2` 是 6MB 的 UprightPianoKW，音色已足够"真钢琴"，只是连奏靠尾巴模拟。换大编制是"锦上添花"而非"必须"，按需操作即可（下载很快，见上）。

## 换成非钢琴乐器（筝类 / 小提琴等，v12.2 新增实测）

**只要换音源 + 指定预设，就能出别的乐器版本——这部分零代码。** 但要先认清 GM 音色表的边界：

- **GM 标准里没有"古筝"**。最接近的拨弦筝类是 **Koto(107) 日本筝**，另有 **Shamisen(106) 三味线**、**Taisho Koto(151) 大正琴**、**Sitar(104)**。想要真古筝音色，只能找专门的古筝 SF2（市面上极少，多为 VST/网盘格式，tinysoundfont 用不了）。
- **小提琴 = 40（Violin）**，GM 里有，但独奏弓弦采样质量普遍一般。

### 抄作业命令（《珊瑚海》实测）
```bash
# 先列出音源里的预设编号
python scripts/list_presets.py soundfonts/GM/FluidR3_GM.sf2

# 筝类试水：按上一步拿到的编号指定（Koto=107 / 大正琴=151）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 \
  --soundfont soundfonts/GM/FluidR3_GM.sf2 --sf2-preset 107 \
  --hpss --max-voices 3 --no-pedal --tail 0.2 --vel-smooth 0.25 --reverb 0.12
```

### 拨弦乐器必须改的三个参数（三件套）
钢琴的参数直接套到筝类上会**发糊、发单薄**，实测需要：
1. **`--max-voices 3`（关键）**：转录出来的密集和弦，钢琴扛得住，筝类扛不住（它是单音为主 + 少量双音）。实测《珊瑚海》限到 3 后剔除了 945 个重叠弱音。
2. **`--no-pedal`**：拨弦乐器没有延音踏板，开着会糊成一片。
3. **`--tail 0.2`**：缩短松键尾巴，贴近拨弦的自然衰减。

### 音源体积决定音色厚度（实测数据）
同一份 MIDI 分别渲不同音源，频谱差异显著——**小音源的低频会塌**：

| 音源 / 预设 | 频谱质心 | 低频<250Hz | 高频>4kHz | 听感倾向 |
|---|---|---|---|---|
| FluidR3_GM Koto(107) | 1553 Hz | 11.9% | 8.4% | 厚度够，推荐 |
| FluidR3_GM 大正琴(151) | 1624 Hz | 16.2% | 11.9% | 最"弹"最亮 |
| TimGM6mb Koto(107) | 1758 Hz | **2.9%** | 7.4% | 太单薄，只有高频 |
| （对照）钢琴 UprightPianoKW | 769 Hz | 18.6% | 0.9% | 明显更暗更厚 |

结论：做非钢琴乐器时**优先用 FluidR3_GM 这类大音源**，5.7MB 级的小音源在这个乐器上会明显发薄。

## 出版级真五线谱（v13.0 新增，修复"示意谱冒充五线谱"）

**背景/踩坑**：v12.x 的 `--png` 生成的是**纯 numpy 手绘示意图**——只有五条线+椭圆符头+固定长度符干，**没有升降号、谱号、调号、时值、符尾**。实测《珊瑚海》1230 个音符里 718 个带升降音，图上一个 ♯/♭ 都没画，超过一半的音在图上是错的。同时旧 `midi_to_musicxml` 写出 `<backup><duration>0</duration>` 非法写法、时长 2048/1584 等非法值，专业打谱软件会静默丢音。

**v13.0 修法（三层全改）**：
1. `midi_to_musicxml` 重写：时值量化到 480 divisions 的合法表（1920/960/720/480/240/120/60）、双 staff 独立 voice + 标准 backup/forward、按音级分布估调号（`fifths`，如《珊瑚海》= Ab 大调 -4）、音高拼写按调号选降号名（Ab 而非 G#）、调号外变化音才写 `<accid>`（元素顺序 pitch→duration→voice→type→dot→accid→staff，放错会被忽略）。
2. 新增 `verovio_score.py`：用 **verovio WASM 版**（字体内嵌，绕开 Python wheel 缺 Bravura/Leipzig/Liberation 字体、`setResourcePath` 恒 False 的缺陷）+ `resvg-py`（纯静态 wheel，Windows 无需系统 cairo）渲染出版级五线谱；多页自动纵向拼接。
3. 主脚本 `--png` 优先出 `<名>_真五线谱.png`，失败降级旧示意谱 `<名>_score.png`，两版并存供对比。

```bash
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --png
# 产出：out.musicxml（规范可编辑谱）+ out_真五线谱.png（出版级）+ out_score.png（示意谱降级版）
# 单独渲染已有 MIDI/XML：
python scripts/verovio_score.py in.musicxml -o out.png   # 或 import 后调 render_musicxml_to_png
```

依赖（缺任一则自动降级到旧示意谱，不影响主转换）：`node`（v22 实测可用）、`assets/verovio/verovio-toolkit-wasm.js`（随技能包，7.4MB，字体内嵌）、`pip install resvg-py`（1.2MB 静态 wheel）。注意 verovio **Python wheel 不可直接用于渲染**——别浪费时间装它。**两个 venv 都要装 resvg-py**：转录引擎在 `venv39`、默认 python 也常被调用，`verovio_score.available()` 会检查当前解释器；哪个环境跑主脚本就得给哪个装，否则带数字谱导出会跳过。

## 带简谱数字标注的五线谱（v13.1 新增：五线谱下方补 1-7 数字）

用户习惯看数字简谱（1-7 = do re mi fa sol la si），要在出版级五线谱每个音符正下方标注对应数字，数字**下方加点=低八度、上方加点=高八度**。

```bash
# 主脚本：--jianpu-notes 输出 <名>_五线谱简谱.png（与纯五线谱版并存，不覆盖）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --jianpu-notes --title 珊瑚海 --composer 周杰伦
# 单独从 MIDI/XML 渲染带数字谱：
python scripts/verovio_score.py in.mid -o out.png --jianpu
```

**实现要点（踩坑记录）**：
- MusicXML 的 `<lyric>` 机制让数字**自动对齐到符头正下方**（比自己按拍位画可靠得多）——在 `midi_to_musicxml(jianpu=True)` 里给每个 note 写 lyric 数字（首调 `_pitch_to_degree`，1=主音）。
- **Unicode 组合点（U+0323 低音 / U+0307 高音）在 Bravura 字体里不渲染**——数字下/上方的点会丢失。改为 SVG 后处理注入 `<circle>`：`inject_octave_dots()` 按 `<g class="syl">` 顺序读每个数字的 `x/y/font-size`，按八度点数在数字上/下方画圆点。
- 八度点数通过 sidecar `.dots.json`（与 lyric 数量一一对应，实测《珊瑚海》811 vs 811）传递，跨页用游标累积保证不错位。
- **数字取全部音符**（含低音谱表伴奏），不是只取旋律——每个符头都有对应数字；调号按 Ab 等自动估，数字是首调（1=主音），所以 Ab 大调里 Ab 记为 1、Bb 记为 2，与五线谱固定调写法不同属正常。
- 依赖同 v13.0（node + WASM + resvg-py），双击注"两个 venv 都要装 resvg-py"。

## 五线谱导出 / 编辑 / 再导入工作流（v8 新增）

把"机器转录"升级成"人机协作"：机器先出初稿五线谱，你用打谱软件精修，再一键渲染成更优质的钢琴曲。

### 导出可编辑五线谱
默认每次转换都会在**同目录**导出 `<输出名>.musicxml`（钢琴双行谱 Grand Staff，标准 MusicXML）。这是一个**可编辑**的乐谱文件，用 MuseScore（免费，https://musescore.org）或任意打谱软件打开即可看到并修改音高、时值、和声。

```bash
python scripts/mp3_to_piano.py song.mp3 -o out.mp3        # 自动产出 out.musicxml（可编辑五线谱）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --png   # 额外渲染一张五线谱视图 out_score.png（纯本地，方便直接预览）
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --no-score   # 不想要 musicxml 时关掉
```

### 编辑后重新导入
在打谱软件里改好乐谱（修正错音、调整节奏、重编和声…）→ 另存为 `.musicxml`（或导出 `.mid`）→ 用 `--from` 直接渲染，**跳过转录、直接出钢琴曲**：

```bash
python scripts/mp3_to_piano.py 原曲.mp3 -o 精修版.mp3 --from 我改好的谱子.musicxml
python scripts/mp3_to_piano.py 原曲.mp3 -o 精修版.mp3 --from 我改好的谱子.mid
```

`--from` 模式下所有渲染参数（`--reverb` / `--soundfont` / `--hpss` 等）照常生效，HPSS/转录会自动跳过。
这形成一个可不断打磨的正循环：机器出初稿 → 你精修 → 渲染试听 → 再精修，直到满意。（想保留精修谱子供复用，配 `--keep-midi` 即可。）

### 实现说明（零依赖）
- `midi_to_musicxml`：把转录 MIDI 写成双行谱 MusicXML（高/低音谱表按音高自动分配，和弦用 `<chord/>`，音符按 4/4 小节切分），**无任何第三方库**。
- `musicxml_to_midi`：把用户改过的 `.musicxml` 解析回 MIDI（支持 `<note>/<chord>/<rest>/<backup>/<forward>` 与多小节顺序），供渲染消费。
- `render_score_png`：纯 numpy + zlib 本地画**示意谱**（非出版级五线谱！），**不依赖 Pillow/LilyPond/MuseScore/联网**，任意环境都能出图。真五线谱见上方 v13.0 章节。
- 跨歌稳定性修复见下节。

## 稳定性与健壮性修复（v8）

之前"换首歌就崩"是两个独立 bug，现已固化进代码，**不再依赖手动绕过**：

1. **GBK 编码崩溃（Bug A）**：basic-pitch 转录完会往控制台打印 emoji，中文 Windows 默认 GBK 编码直接 `UnicodeEncodeError` 中断。已在脚本顶部 `sys.stdout/stderr.reconfigure(encoding='utf-8')`，与系统编码彻底绝缘——**无需再手动设 `PYTHONUTF8=1`**。
2. **SoundFont 加载失败崩溃（Bug B）**：以前一旦 `--soundfont` 的 SF2 被 tinysoundfont 拒载，就裸 traceback。现改为**三级降级链**：
   `tinysoundfont(纯 pip) → fluidsynth(需系统库) → 内置 numpy 合成器`，任意一级失败都打印清晰的 `[降级]` 提示并继续下一级，**永远产出可用结果，不再神秘崩溃**。
   - 想用真正的"采样钢琴"音色，把 `.sf2` 放进 `soundfonts/`（或 `--soundfont` 直接传路径）即可。本机自带的 UprightPianoKW（`soundfonts/piano.sf2`）**实测可被 tinysoundfont 正常加载**（v12 修复了中文路径导致加载失败的问题，见下 Bug C），开箱即享真实钢琴采样。
3. **中文路径导致 SF2 加载失败（Bug C，v12）**：Windows 下 C 运行时 `fopen` 用 ANSI 编码，SF2 路径含中文（如用户名含中文）时 tinysoundfont/fluidsynth 会报 "Could not load SoundFont file"。现已在加载前自动把 SF2 **复制到完全 ASCII 的缓存目录**（取 SF2 所在盘符根目录，避免 `%TEMP%` 也含中文），加载即用，复制失败才退回原路径。因此放在含中文路径的工作区里也能直接 `--soundfont auto` 启用真实采样。

## v9 四件套（预设 / 调性吸附 / 节奏量化 / 转录质检，v12.4 起并入主脚本）

> 版本说明：这四样曾在 v9 独立分支上，v12 系列一度缺失；**v12.4 起完成合并**，主脚本同时具备 v9 四件套 + v12 的 L3 真实采样/中文路径修复/换乐器支持。合并时还修了 v9 的一个隐藏 bug：预设键名 `onset_threshold` 与 argparse 的 dest `onset` 不一致，导致预设里的 onset/frame 从未生效——v12.4 已修正。

### 一键预设（--preset）
| 预设 | 适用 | 关键参数 |
|------|------|----------|
| `ballad` | 干净抒情歌 | `--max-voices 4 --snap-to-key --quantize 8 --vel-smooth 0.5 --reverb 0.22` |
| `pop` | 满编流行歌 | `--hpss --max-voices 5 --snap-to-key --quantize 16 --vel-smooth 0.4` |
| `solo` | 清唱 / 独奏 | `--max-voices 0 --snap-to-key off --quantize 0 --vel-smooth 0.6`（尽量保真，不误伤装饰音） |

预设是**参数基底**，任何显式 CLI 参数都会覆盖预设同名项。

### 调性吸附（--snap-to-key）
把离调（不在估计调性音阶内）的音就近吸附回音阶，修掉疑似转录错音；已在音阶内的音不动，不破坏正确旋律与和声。

### 节奏量化（--quantize）
把音符起止对齐到网格（8=八分、16=十六分、32=三十二分），「犹豫/抢拍」更稳。拍速估偏时自动夹到 [40,240] 防崩。

### 转录质检报告（默认输出）
每次转换自动写出 `<输出名>_质检报告.txt`：估计调性/拍速/时长/音数/密度/音域/峰值复音/**离调占比**/生效选项/清洗前后对比。离调占比高会主动提示开 `--snap-to-key` / `--hpss` / `--max-voices`。`--no-report` 关闭。

## 简谱导出（v12.4 新增；v12.5 起五线谱视图与简谱联动）

对齐人工制谱样式（歌名居中、左侧 `1=X` 调号 + `4/4` + 拍速、右侧作曲者；主体 1~7 数字简谱 + 高低八度点 + 减时线/延音横线/附点 + 小节线 + 0 休止符）：

```bash
# 完整流程一步出齐：钢琴 mp3 + 五线谱 musicxml + 简谱 PNG + 旋律五线谱 PNG
python scripts/mp3_to_piano.py song.mp3 -o out.mp3 --png --jianpu --title 珊瑚海 --composer 周杰伦
# 只想要简谱（跳过转录，从已有 MIDI）
python scripts/mp3_to_piano.py x.mp3 -o out.mp3 --from in.mid --jianpu --no-score --title 曲名
# 单独用（零乐理库依赖，PIL 绘制）
python scripts/jianpu_export.py in.mid -o out.png --title 曲名 --composer 作者
```

**v12.5 关键修复——五线谱与简谱对不上**：v12.4 里两张 PNG 各画各的（五线谱画全部音符+固定调+拍速夹 120；简谱只取旋律+首调+拍速折半），导致音符对不上、行数岔开。v12.5 起 `--png --jianpu` 同开时自动联动：`build_jianpu_items()` 排出同一条目流（同一旋律线、同一拍速、同一行 16 拍划分），`items_to_positioned()` 转成绝对拍位喂给五线谱渲染器（`render_score_png(positioned=...)`）——**两张谱行数、小节、音符位置逐一对齐**，且五线谱加了浅灰小节线方便逐小节对照。注意记谱体系仍不同：五线谱固定调（C 谱表+升降号）、简谱首调（1=X），同一音两边写法不同属正常。同时修了简谱虚增拍数问题：单旋律显示时本音时长不再超过下一音起音（v12.4 因 1040 个碎片音逐个四舍五入，总拍数 727 虚增于实际 424）。

**诚实边界（草稿级简谱）**：
- 旋律线取「每个起音时刻的最高音」——复音转录里最上层通常是主旋律，但副旋律/高音伴奏会混入；精确分声部需人工精修 MIDI 后再导。
- 调号是**自动估计**（时长加权音阶覆盖法），实测《珊瑚海》估成 1=G#（真值 1=A），差半音属正常误差；小调自动换成关系大调记谱。
- 显示用拍速做了倍频折半归一（basic-pitch 常估快一倍：真速 73 估成 190 → 归一成 95）。
- 时值按 1/16 拍网格做**显示用**量化，不改 MIDI。转录碎音多时简谱也碎——建议先 `--quantize 16 --merge-gap 0.10` 转录。
- **歌词不自动生成**（那是语音识别+对齐的另一个工程），需要歌词请人工对照原曲添加。

## 反向链路：简谱 → 钢琴 MP3（v12.6 新增，"钢琴软件"闭环）

此前技能只做正向（mp3→简谱）。v12.6 补上反向：**把简谱文本当作输入，直接合成钢琴 MP3**——这样「听歌写谱 → 改谱 → 弹出来」整条链闭环，简谱成了一个可编辑、可回放的"乐谱源代码"。

```bash
# 简谱文本 -> 钢琴 MP3（真实采样 auto / off 内置合成器）
python scripts/jianpu_to_piano.py 珊瑚海.jianpu.txt -o 珊瑚海_钢琴.mp3 --title 珊瑚海 --composer 周杰伦 --png
# 旋律(MIDI/MusicXML) -> 简谱文本（配套反向导出，形成 简谱↔MIDI↔MP3 闭环）
python scripts/melody_to_jianpu.py 珊瑚海_谱面演示.musicxml -o 珊瑚海.jianpu.txt --merge-gap 0.18
```

**简谱文本格式（Jianpu Text Format v1）**——空格/换行均可分隔，`#` 开头为注释：
- 头部（均选填）：`1=G#` 调号（决定音高，缺省 G#）；`4/4` 拍号；`bpm=95` 速度（也支持 `♩=95`）。
- 音符 token：`[升降][1-7][八度][时值]`
  - 数字 1-7 = 唱名，按 `1=调号` 的大调音阶推算真实音高；
  - `#4`/`b7` 升降半音（可选）；`3'` 高八度 / `3,` 低八度（可选）；
  - 时值（默认 1 拍）：`-` 每根 +1 拍（`5--`=3 拍，独立写 `5 - - -` 也行）；`/2` 八分音符；`/4` 十六分；`.` 附点(1.5 拍)。
- 休止符 `0`（同时值后缀）；小节线 `|` 仅作阅读参考。
- 示例：
  ```
  1=G#
  4/4
  bpm=95
  3 2 1 2 | 3 - - - | #4/2 5/2 6 - | 0 - - - |
  ```

**实现要点**：解析成旋律事件 → `pretty_midi` 写钢琴 MIDI（program=0）→ 复用 `piano_synth.synth_midi_to_wav`（三级降级链：tinysoundfont → fluidsynth → 内置 numpy，简谱旋律干净所以 `clean=False` 关掉碎片清理）→ ffmpeg 转 MP3。`--png` 可同步渲染简谱 PNG（复用 `jianpu_export`）。`melody_to_jianpu.py` 自动估调号/拍速、量化时值到 1/4 拍网格、按 4 拍插小节线。

**诚实边界**：简谱本质是单旋律记谱，所以生成的是**主旋律钢琴版**（无伴奏和弦）——想带伴奏需要额外配和弦声部（未来方向）。转录碎音多时导出的简谱也碎，建议先 `--quantize` 或手工精修 `.jianpu.txt`（这正是把简谱当"源代码"编辑的价值）。

## 可视化预览（v12.1 新增，离线单文件）

技能包内附一个**单文件 HTML 声波动画布** `assets/live-sound-canvas.html`，纯前端、零依赖、不联网，用来给转好的钢琴曲做「听+看」双重预览。它**不是转换流水线的一环**（主脚本不会自动打开它），而是转完后的可选可视化伴侣：

- **怎么用**：双击 `assets/live-sound-canvas.html` 用浏览器打开 → 把转好的 `输出.mp3`（或任意音频）拖进去，即可实时看到**波形 + 频谱动画**。
- **能看什么**：随播放滚动的时域波形、实时频谱（FFT）、播放进度与基础信息（时长/采样率/声道）。适合快速判断「清脆度/糊不糊/动态」而不必反复试听。
- **位置**：`mp3-to-piano/assets/live-sound-canvas.html`（已随本版打包进 zip）。
- **离线**：无任何 CDN/外链引用，断网也能用；文件自包含，可单独拷给别人。
- **进阶**：若想把「转完即看」做成自动闭环（脚本渲染完成后自动生成带音频的 html），属选项 B（接入主流程），本版未默认开启，需要时按该方向扩展即可。

## 进步空间（已知局限与后续方向）

1. **转录层是节奏/音准天花板**：听感上「业余人弹、混杂怪音」来自 basic-pitch 转录误差 + 量化，不在合成/采样层。要根治，需更强转录器或人工修正 MIDI（目前只做软量化，未开放人工修正入口）。
2. **小体积 SF2 踏板无效（已部分缓解）**：UprightPianoKW 这类短采样，CC64 延音踏板不产生延音；已通过自适应探测缓解——渲染器自动判定采样余响，短采样保持踏板+尾巴、长采样切自然衰减。要有真正的"踏板连贯"（长采样自然延音），仍须换大编制长采样 SF2（Salamander Grand 等，见上节指引）。
3. **无转录后质检**：没判断误判鼓点/失真的环节。建议加音符密度/音域统计 + 异常提示（疑似鼓点误判时建议调 `--onset`）。
4. **【L4 未来方向·用户已拍板】demucs 四轨分离提高效果（2026-09 已调研待实施）**：整曲被钢琴化的根治手段。分离出「人声/鼓/贝斯/其他」四轨后分别转录：**钢琴版**=全轨分别转录再合并（钢琴吃复音，素材越全越好）；**筝/小提琴版**=只取人声轨（得到单声部，正好匹配单音乐器——分轨会重新打开筝类这条路）。已实测本机条件与体积（来自 PyPI 元数据，非估算）：
   - **体积**：torch 2.8.0（cp39 win 最后可用版，2.14+ 已无 py3.9 轮子）230.1MB + demucs 4.1.0 本体 0.1MB（不需 torchaudio）+ 依赖约 5-10MB + htdemucs 权重约 80MB ≈ **合计 320MB**。本机无 NVIDIA GPU（纯 CPU）、8 逻辑核，预计 **5-15 倍实时**（257 秒的歌约 20-60 分钟，**此为估算未实测**）。
   - **实施纪律**：先切 40 秒片段实测速度+听分轨质量，再决定跑不跑全曲；**分轨≠转录更准**，它只是把"按轨选素材"的选择权交出来；若分轨后仍四轨合并转录，复音问题一点没解决。
   - demucs 解决不了：节奏/时值精度、和弦识别与编配、演奏表情——它减少错误，但不产生正确。
5. **`--min-note-len` 已暴露（v7）**：快歌装饰音/grace note 会被 basic-pitch 默认 ~127ms 阈值静默丢弃导致「丢音」；现已暴露为 `--min-note-len`（默认 0.045s）可微调。
6. **单文件、无批量**：一次一个文件，缺 `--dir` 批量 + 进度条。
7. **合成器可玩性**：数学合成路径未做音色选择（三角钢琴/电钢/八音盒）与力度分层；真实采样路径已支持任意 `.sf2` 切换。
8. **输出格式**：目前只 mp3，可加 wav/flac 无损选项。

## 局限

- 转录质量取决于原曲：人声旋律、清晰和声效果好；重度失真、强节奏鼓点、复杂编曲会有误判。
- 默认合成器是物理建模"电钢琴"音色，非真实采样；想要真实钢琴请用 `--soundfont`。
- 不分离人声/乐器——整曲频谱被钢琴化，人声旋律也会变成钢琴音符（这正是"钢琴翻弹"的常见听感）。如需只保留伴奏/只保留人声旋律，可先用 demucs 分离再分别转录（进阶用法，本 skill 未内置）。
