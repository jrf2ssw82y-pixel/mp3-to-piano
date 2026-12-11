#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""出版级五线谱渲染（verovio WASM + resvg，v13.0 新增）。

为什么不用 verovio Python wheel：wheel 只带字形描述 xml/css，缺 Bravura/
Leipzig/Liberation 字体本体，setResourcePath 恒返回 False，无法渲染。
官方便携的 WASM 版把字体内嵌在 JS 里，node 直接跑即可，零字体配置。

依赖（可选，缺失时调用方降级到 numpy 示意谱）：
  - node（本机已装 v22）
  - assets/verovio/verovio-toolkit-wasm.js（随技能包分发，约 7.4MB）
  - pip install resvg-py（纯静态 wheel，约 1.2MB）
"""
import os
import subprocess
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_ASSETS = os.path.normpath(os.path.join(_HERE, '..', 'assets', 'verovio'))
_JS = os.path.join(_ASSETS, 'verovio-toolkit-wasm.js')


def available():
    """检查 verovio 渲染链是否可用。"""
    if not os.path.isfile(_JS):
        return False, "缺 assets/verovio/verovio-toolkit-wasm.js"
    try:
        subprocess.run(['node', '--version'], capture_output=True,
                       timeout=10, check=True)
    except Exception as e:
        return False, "node 不可用: %s" % e
    try:
        import resvg_py  # noqa: F401
    except ImportError:
        return False, "未装 resvg-py（pip install resvg-py）"
    return True, ""


def inject_octave_dots(svg, dots, cursor=None):
    """在 verovio SVG 里给简谱数字注入高低八度圆点（v13.1）。

    dots 是与 <g class="syl"> 出现顺序一一对应的八度点数列表：
      >0 数字上方点（高八度），<0 数字下方点（低八度），0 不点。
    每个 syl 的 <text x y><tspan font-size>N</tspan> 提供定位。
    返回注入后的 SVG 字符串。
    """
    import re
    # 匹配 syl 组里的 text 及其首个 tspan（数字），保留文本与字号
    pat = re.compile(
        r'(<g[^>]*class="syl"[^>]*>\s*<text x="(-?\d+)" y="(-?\d+)"[^>]*>)'
        r'(.*?)(</text>)', re.S)
    idx = cursor if cursor is not None else [0]

    def repl(m):
        x, y, inner = int(m.group(2)), int(m.group(3)), m.group(4)
        fs_m = re.search(r'font-size:\s*([\d.]+)px|font-size="([\d.]+)px"',
                         inner)
        fs = float(fs_m.group(1) or fs_m.group(2)) if fs_m else 405.0
        n = idx[0]
        idx[0] += 1
        d = dots[n] if n < len(dots) else 0
        if not d:
            return m.group(0)
        cx = x + fs * 0.27          # 数字中心（字符宽约 0.54em）
        circles = ''
        step = fs * 0.24
        cnt = min(abs(d), 3)
        for k in range(cnt):
            if d > 0:
                cy = y - fs - fs * 0.14 - k * step   # 上方：数字顶再往上
            else:
                cy = y + fs * 0.24 + k * step        # 下方：基线往下
            r = max(14.0, fs * 0.10)
            circles += ('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="#000000"/>'
                        % (cx, cy, r))
        return m.group(1) + inner + circles + m.group(5)

    out = pat.sub(repl, svg)
    return out


def render_musicxml_to_png(xml_path, out_png, width=1400, timeout=180,
                           dots=None):
    """把 MusicXML 渲染为出版级五线谱 PNG（多页纵向拼接）。

    v13.1：dots 为简谱八度点数组（按 syl 顺序），传入则在数字上/下方画圆点。
    未传时自动查找 xml 同名的 .dots.json。
    返回 (out_png, page_count)。失败时抛 RuntimeError。
    """
    ok, why = available()
    if not ok:
        raise RuntimeError("verovio 渲染不可用: " + why)

    if dots is None:
        side = os.path.splitext(xml_path)[0] + '.dots.json'
        if os.path.isfile(side):
            import json
            with open(side, encoding='utf-8') as f:
                dots = json.load(f)

    import json
    # 把 XML 复制到纯 ASCII 临时名，规避 Windows 中文路径在 node 侧的编码问题
    with tempfile.TemporaryDirectory(prefix='verovio_') as tmp:
        ascii_xml = os.path.join(tmp, 'score.musicxml')
        with open(xml_path, encoding='utf-8') as _f:
            with open(ascii_xml, 'w', encoding='utf-8') as _o:
                _o.write(_f.read())
        script = os.path.join(tmp, 'render.js')
        # verovio module 异步初始化但非 thenable：等 onRuntimeInitialized
        js = r'''
const fs = require('fs');
const v = require(%s);
const mod = v.module;
function boot() {
  const tk = new v.toolkit(mod);
  const xmlPath = %s;
  const ok = tk.loadData(fs.readFileSync(xmlPath, 'utf8'));
  if (!ok) { console.error('LOAD_FAIL'); process.exit(2); }
  const n = tk.getPageCount();
  const outDir = %s;
  for (let p = 1; p <= n; p++) {
    fs.writeFileSync(outDir + '/p' + p + '.svg', tk.renderToSVG(p));
  }
  console.log('PAGES=' + n);
}
if (mod._vrvToolkit_constructor) boot(); else mod.onRuntimeInitialized = boot;
''' % (json.dumps(_JS.replace('\\', '/')),
       json.dumps(ascii_xml.replace('\\', '/')),
       json.dumps(tmp.replace('\\', '/')))
        with open(script, 'w', encoding='utf-8') as f:
            f.write(js)
        r = subprocess.run(['node', script], capture_output=True,
                           text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError("verovio 渲染失败: %s" %
                               (r.stderr[:300] or r.stdout[:300]))
        pages = 0
        for line in r.stdout.splitlines():
            if line.startswith('PAGES='):
                pages = int(line.split('=', 1)[1])
        if pages < 1:
            raise RuntimeError("verovio 未生成任何页面")

        import resvg_py
        from PIL import Image
        imgs = []
        dot_cursor = [0]  # 跨页累积 syl 索引
        for p in range(1, pages + 1):
            svg_path = os.path.join(tmp, 'p%d.svg' % p)
            with open(svg_path, encoding='utf-8') as f:
                svg = f.read()
            if dots:
                svg = inject_octave_dots(svg, dots, dot_cursor)
            png = resvg_py.svg_to_bytes(svg_string=svg, width=width,
                                        background='white')
            img_path = os.path.join(tmp, 'p%d.png' % p)
            with open(img_path, 'wb') as f:
                f.write(png)
            imgs.append(Image.open(img_path).convert('RGB'))

        gap = 20
        total_h = sum(im.height for im in imgs) + gap * (len(imgs) - 1)
        canvas = Image.new('RGB', (width, total_h), 'white')
        y = 0
        for im in imgs:
            canvas.paste(im, (0, y))
            y += im.height + gap
        canvas.save(out_png, 'PNG', optimize=True)
    return out_png, pages


def render_midi_to_png(midi_path, out_png, title=None, composer=None,
                       jianpu=False, **kw):
    """MIDI → MusicXML → 出版级五线谱 PNG 的便捷入口。

    jianpu=True 时在每个音符下方标注首调简谱数字并画高低八度圆点。
    """
    import score_export
    with tempfile.TemporaryDirectory(prefix='vrvxml_') as tmp:
        xml = os.path.join(tmp, 'score.musicxml')
        dots = os.path.join(tmp, 'score.dots.json')
        score_export.midi_to_musicxml(midi_path, xml, title=title,
                                      composer=composer, jianpu=jianpu,
                                      dots_path=dots if jianpu else None)
        return render_musicxml_to_png(xml, out_png, **kw)


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser(description='MusicXML/MIDI → 出版级五线谱 PNG')
    ap.add_argument('input', help='.musicxml / .xml / .mid')
    ap.add_argument('-o', '--output', required=True, help='输出 PNG 路径')
    ap.add_argument('--width', type=int, default=1400, help='PNG 宽度')
    ap.add_argument('--title', default=None)
    ap.add_argument('--composer', default=None)
    ap.add_argument('--jianpu', action='store_true',
                    help='在每个音符下方标注简谱数字(1-7)+高低八度圆点')
    a = ap.parse_args()
    low = a.input.lower()
    if low.endswith(('.mid', '.midi')):
        _out, _pages = render_midi_to_png(a.input, a.output, title=a.title,
                                          composer=a.composer, width=a.width,
                                          jianpu=a.jianpu)
    else:
        _side = os.path.splitext(a.input)[0] + '.dots.json'
        _dots = None
        if os.path.isfile(_side):
            import json
            with open(_side, encoding='utf-8') as _f:
                _dots = json.load(_f)
        _out, _pages = render_musicxml_to_png(a.input, a.output, width=a.width,
                                              dots=_dots)
    print('已导出:', _out, '页数:', _pages)
