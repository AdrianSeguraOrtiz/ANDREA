#!/usr/bin/env python3
"""Render the ANDREA workflow overview as editable SVG and a 300-dpi PNG.

Uses only tracked catalog specifications and documentation drawing sources.
Rendering requires Pillow, CairoSVG, Cairo and the DejaVu Sans font family.
"""

from pathlib import Path
import argparse
import html
import math

import cairosvg
from PIL import ImageFont

from workflow_palette import (
    PHASE_COLORS, INK, MUTED, NEUTRAL, NEUTRAL_LINE, NEUTRAL_FILL,
    NEUTRAL_FILL_DARK, phase_text, tint,
)

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = ROOT / 'docs/assets'
LINE = NEUTRAL_LINE
BLUE = PHASE_COLORS['comparison']
TEAL = PHASE_COLORS['generation']
PURPLE = PHASE_COLORS['evaluation']
GOLD = PHASE_COLORS['inference']
FONT = 'DejaVuSans.ttf'
BOLD = 'DejaVuSans-Bold.ttf'
MONO = 'DejaVuSansMono.ttf'


class Figure:
    def __init__(self, name, height, description):
        self.name, self.width, self.height = name, 1280, height
        self.texts = []
        self.parts = [f'''<svg xmlns="http://www.w3.org/2000/svg" width="180mm" height="{180*height/1280:.6f}mm" viewBox="0 0 1280 {height}" role="img" aria-labelledby="title desc">
<title id="title">{html.escape(name.replace('-', ' ').title())}</title>
<desc id="desc">{html.escape(description)}</desc>
<defs>
<marker id="arrow" markerWidth="9" markerHeight="9" refX="8.1" refY="4.5" orient="auto" markerUnits="userSpaceOnUse"><path d="M 0 0 L 9 4.5 L 0 9 Z" fill="{MUTED}"/></marker>
<marker id="purpleArrow" markerWidth="9" markerHeight="9" refX="8.1" refY="4.5" orient="auto" markerUnits="userSpaceOnUse"><path d="M 0 0 L 9 4.5 L 0 9 Z" fill="{PURPLE}"/></marker>
</defs>
<rect width="1280" height="{height}" fill="white"/>''']

    def box(self, x, y, w, h, fill='#FFFFFF', stroke=LINE, radius=12, sw=1.8):
        self.parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>')

    def line(self, x1, y1, x2, y2, color=LINE, width=1.4):
        self.parts.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{width}"/>')

    def circle(self, x, y, radius, fill='white', stroke=LINE, sw=2):
        self.parts.append(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>')

    def path(self, points, fill='none', stroke=LINE, sw=2, close=False):
        path = 'M ' + ' L '.join(f'{x} {y}' for x, y in points) + (' Z' if close else '')
        self.parts.append(f'<path d="{path}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}" stroke-linejoin="round"/>')

    def matrix(self, x, y, w=76, h=54, color=TEAL, distance=False):
        shades = [tint(color, amount) for amount in (.94, .80, .55, 0)]
        columns = 4 if distance else 5
        for row in range(4):
            for col in range(columns):
                level = abs(row-col) if distance else (row*3+col*2+row*col)%4
                self.box(x+col*w/columns, y+row*h/4, w/columns, h/4,
                         fill=shades[level], stroke='white', radius=0, sw=1)
        self.box(x,y,w,h,fill='none',stroke=color,radius=0,sw=1.8)

    def network(self, x, y, w=80, h=58, color=TEAL):
        nodes = [(x+0.12*w,y+0.24*h),(x+0.58*w,y+0.13*h),
                 (x+0.90*w,y+0.56*h),(x+0.43*w,y+0.86*h)]
        for a,b in [(0,1),(0,3),(1,2),(1,3),(2,3)]:
            self.line(*nodes[a],*nodes[b],color=color,width=2.6)
        for i,(nx,ny) in enumerate(nodes):
            self.circle(nx,ny,6.5,fill=color if i==1 else 'white',stroke=color,sw=2.2)

    def bars(self, x, y, w=66, h=56, color=PURPLE):
        self.line(x,y,x,y+h,width=2)
        self.line(x,y+h,x+w+5,y+h,width=2)
        for i,scale in enumerate([0.50,0.88,0.68]):
            self.box(x+9+i*19,y+h-h*scale,12,h*scale,fill=color,stroke='none',radius=1,sw=0)

    def scatter(self, x, y, w=80, h=58, color=BLUE):
        self.line(x,y,x,y+h,width=2)
        self.line(x,y+h,x+w,y+h,width=2)
        for dx,dy in [(0.18,0.72),(0.34,0.55),(0.40,0.79),(0.70,0.24),(0.83,0.16),(0.76,0.40)]:
            self.circle(x+dx*w,y+dy*h,4.8,fill=color,stroke='white',sw=1)
        self.parts.append(f'<ellipse cx="{x+w*.32}" cy="{y+h*.68}" rx="{w*.24}" ry="{h*.31}" fill="none" stroke="{color}" stroke-width="1.5" stroke-dasharray="4 4"/>')

    def cargo(self, x, y, w=84, h=54, color=NEUTRAL):
        dx,dy=10,-9
        self.path([(x,y),(x+dx,y+dy),(x+w+dx,y+dy),(x+w,y)],fill=tint(color, .85),stroke=color,close=True)
        self.path([(x+w,y),(x+w+dx,y+dy),(x+w+dx,y+h+dy),(x+w,y+h)],fill=tint(color, .68),stroke=color,close=True)
        self.box(x,y,w,h,fill=tint(color, .95),stroke=color,radius=2,sw=2)
        for i in range(1,8): self.line(x+w*i/8,y+6,x+w*i/8,y+h-6,color=tint(color, .52),width=1.3)
        self.line(x+4,y+8,x+w-4,y+8,color=color,width=1.5)
        self.line(x+4,y+h-8,x+w-4,y+h-8,color=color,width=1.5)

    def cpu(self, x, y, color=NEUTRAL):
        self.box(x+6,y+6,32,32,fill='white',stroke=color,radius=4,sw=2)
        self.box(x+14,y+14,16,16,fill=tint(color, .85),stroke=color,radius=2,sw=1)
        for p in [13,22,31]:
            self.line(x+p,y,x+p,y+6,color=color,width=2)
            self.line(x+p,y+38,x+p,y+44,color=color,width=2)
            self.line(x,y+p,x+6,y+p,color=color,width=2)
            self.line(x+38,y+p,x+44,y+p,color=color,width=2)

    def document(self, x, y, w=46, h=58, color=NEUTRAL):
        self.path([(x,y),(x+w-12,y),(x+w,y+12),(x+w,y+h),(x,y+h)],fill='white',stroke=color,close=True)
        self.path([(x+w-12,y),(x+w-12,y+12),(x+w,y+12)],stroke=color)
        for yy in [24,34,44]: self.line(x+9,y+yy,x+w-9,y+yy,color=color,width=2)

    def arrow(self, points, dashed=False):
        color = PURPLE if dashed else MUTED
        marker = 'purpleArrow' if dashed else 'arrow'
        path = 'M ' + ' L '.join(f'{x} {y}' for x, y in points)
        dash = 'stroke-dasharray="9 7"' if dashed else ''
        self.parts.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="2.7" stroke-linejoin="round" {dash} marker-end="url(#{marker})"/>')

    def text(self, x, y, value, size=21, bold=False, mono=False, color=INK, width=None, anchor='start'):
        color = phase_text(color)
        fontfile = MONO if mono else BOLD if bold else FONT
        font = ImageFont.truetype(fontfile, size=size*4)
        measured = font.getlength(value)/4
        if width is not None:
            assert measured <= width, (self.name, value, measured, width)
        left = x-measured if anchor == 'end' else x-measured/2 if anchor == 'middle' else x
        assert 0 <= left and left+measured <= self.width, (value, left, measured)
        assert size <= y <= self.height, (value, y)
        self.texts.append({'text': value, 'x': x, 'baseline_y': y, 'font_px': size, 'estimated_width_px': round(measured, 3), 'font': fontfile})
        self.parts.append(f'<text x="{x}" y="{y}" font-family="DejaVu Sans{ " Mono" if mono else ""}" font-size="{size}" font-weight="{"bold" if bold else "normal"}" fill="{color}" text-anchor="{anchor}">{html.escape(value)}</text>')

    def save(self, output_dir):
        output_dir.mkdir(parents=True, exist_ok=True)
        svg = '\n'.join(self.parts) + '\n</svg>\n'
        (output_dir / 'andrea_overview.svg').write_text(svg, encoding='utf-8')
        cairosvg.svg2png(
            bytestring=svg.encode(),
            write_to=str(output_dir / 'andrea_overview.png'),
            output_width=math.ceil(180 / 25.4 * 300),
        )


def workflow(*, simulator_count, tool_count):
    f = Figure(
        'andrea-workflow-overview', 594,
        'Horizontal ANDREA workflow, with generation, inference, evaluation and '
        'comparison in one row. Inferred networks can reach comparison directly. '
        'A separate reference-truth path feeds evaluation, whose optional metrics '
        'are shown with a dashed arrow. A shared core exposes API, CLI and GUI; '
        'catalogs, resource planning and provenance support the workflow.'
    )

    # A single interface band identifies the common implementation.
    f.box(16, 12, 1248, 58, fill=NEUTRAL_FILL_DARK, stroke=NEUTRAL)
    f.text(36, 52, 'ANDREA', size=29, bold=True, color=NEUTRAL)
    f.text(220, 50, 'Shared Python core', size=24, color=NEUTRAL)
    for x, w, label in [(795, 195, 'Python API'), (1005, 105, 'CLI'), (1125, 119, 'GUI')]:
        f.box(x, 24, w, 34, fill='white', stroke=LINE, radius=7)
        f.text(x+w/2, 49, label, size=21, bold=True, color=NEUTRAL, anchor='middle')

    # The two entry paths are independent of reference-truth availability.
    f.text(157, 154, 'Scenario + seed', size=22, color=NEUTRAL, anchor='middle')
    f.arrow([(157, 166), (157, 195)])
    f.text(479, 154, 'Own data + extras', size=22, color=NEUTRAL, anchor='middle')
    f.arrow([(479, 166), (479, 195)])

    # This route is intentionally outside Evaluate: comparison needs networks,
    # not evaluation metrics or ground truth.
    f.arrow([(620, 239), (640, 239), (640, 112), (1123, 112), (1123, 195)])
    f.text(881.5, 100, 'Networks for direct comparison', size=21,
           color=MUTED, anchor='middle', width=483)

    cards = [
        (16, TEAL, tint(TEAL, .95), 'Generate', 'generate-data', 'Expression + extras'),
        (338, GOLD, tint(GOLD, .95), 'Infer', 'infer-network', 'Context-aware networks'),
        (660, PURPLE, tint(PURPLE, .95), 'Evaluate', 'evaluate-inference', 'Topology, direction, sign'),
        (982, BLUE, tint(BLUE, .95), 'Compare', 'compare-networks', 'Distances + differences'),
    ]
    for x, color, fill, title, command, output in cards:
        f.box(x, 196, 282, 218, fill=fill, stroke=color, sw=2)
        f.text(x+141, 234, title, size=27, bold=True, color=color, anchor='middle')
        f.text(x+141, 347, command, size=21, mono=True, color=color,
               anchor='middle', width=254)
        f.line(x+14, 363, x+268, 363, color=LINE, width=1)
        f.text(x+141, 394, output, size=21, anchor='middle', width=258)

    # Data and network illustrations remain native vector shapes.
    f.matrix(45, 259, 85, 55, TEAL)
    f.text(157, 296, '+', size=26, bold=True, color=TEAL, anchor='middle')
    f.network(185, 258, 77, 57, TEAL)

    f.cargo(359, 265, 80, 48, NEUTRAL)
    f.arrow([(460, 286), (482, 286)])
    f.network(500, 258, 84, 57, GOLD)

    f.network(686, 259, 77, 57, PURPLE)
    f.bars(818, 258, 79, 57, PURPLE)

    f.matrix(1009, 256, 62, 62, BLUE, distance=True)
    f.scatter(1128, 256, 99, 62, BLUE)

    f.arrow([(299, 296), (337, 296)])
    f.arrow([(621, 296), (659, 296)])
    f.arrow([(943, 296), (981, 296)], dashed=True)

    # Matching reference truth is a distinct input to evaluation.
    f.arrow([(157, 414), (157, 452), (801, 452), (801, 415)])
    f.text(479, 483, 'Reference truth · generated or supplied', size=21,
           color=TEAL, anchor='middle', width=630)
    f.arrow([(1016, 452), (1060, 452)], dashed=True)
    f.text(1073, 459, 'Optional metrics', size=21, color=PURPLE, width=190)

    # One compact common-infrastructure band, without duplicating workflow steps.
    f.box(16, 512, 1248, 66, fill=NEUTRAL_FILL, stroke=LINE)
    for x in [432, 848]:
        f.line(x, 525, x, 565)
    for x, h in [(34, 33), (46, 39), (58, 45)]:
        f.box(x, 565-h, 10, h, fill=tint(NEUTRAL, .85), stroke=NEUTRAL, radius=1, sw=1.5)
    f.text(87, 539, 'Catalogs + contracts', size=22, bold=True, color=NEUTRAL, width=325)
    f.text(87, 566, f'{simulator_count} simulators · {tool_count} tools', size=21, width=325)
    f.cpu(448, 524)
    f.text(508, 539, 'Resource planning', size=22, bold=True, color=NEUTRAL, width=320)
    f.text(508, 566, 'Costs · CPUs · RAM', size=21, width=320)
    f.document(866, 525, 33, 42, NEUTRAL)
    f.text(919, 539, 'Provenance', size=22, bold=True, color=NEUTRAL, width=325)
    f.text(919, 566, 'Seeds · identities · bundles', size=21, width=325)
    return f


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()
    simulator_count = len(list(
        (ROOT / 'andrea/catalog_simulation_data_tools/simulators').glob('*/simulatorspec.json')
    ))
    tool_count = len(list(
        (ROOT / 'andrea/catalog_inference_tools/tools').glob('*/toolspec.json')
    ))
    if not simulator_count or not tool_count:
        parser.error('Both tracked catalogs must contain specifications.')
    workflow(simulator_count=simulator_count, tool_count=tool_count).save(args.output_dir)


if __name__ == '__main__':
    main()
