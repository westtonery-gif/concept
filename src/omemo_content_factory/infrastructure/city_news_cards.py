"""Original procedural studio and source-anchored city-news cards."""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import TypeAlias

from PIL import Image, ImageDraw, ImageFont

from omemo_content_factory.application.city_news import MARK, Beat, NewsScript

WIDTH, HEIGHT = 720, 1280
BG = "#0e1e2b"
PANEL = "#152d3c"
PAPER = "#eff8f6"
DIM = "#a9c5c7"
ACCENT = "#75e0bd"
TEAL = "#35b6b9"
WARN = "#ffb36b"

Point: TypeAlias = tuple[int, int]
Box: TypeAlias = tuple[int, int, int, int]


class Studio:
    """Generate an offline illustration, never a photo or released brand asset."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.img = Image.new("RGB", (WIDTH, HEIGHT), BG)
        self.draw = ImageDraw.Draw(self.img)

    def label(
        self, xy: Point, text: str, size: int, color: str = PAPER, anchor: str = "lt"
    ) -> None:
        font = ImageFont.truetype(str(self.path), size)
        self.draw.text(xy, text, font=font, fill=color, anchor=anchor)

    def heading(self, text: str) -> None:
        lines = textwrap.wrap(text, width=22, break_long_words=False)
        size = 43
        for line in lines:
            while ImageFont.truetype(str(self.path), size).getlength(line) > 592 and size > 22:
                size -= 1
        for index, line in enumerate(lines):
            self.label((63, 209 + index * (size + 8)), line, size)

    def chrome(self, script: NewsScript, beat: Beat) -> None:
        self.draw.rectangle((0, 0, WIDTH, 13), fill=ACCENT)
        self.draw.rounded_rectangle((56, 71, 664, 153), radius=25, fill=PANEL)
        self.draw.ellipse((76, 96, 95, 115), fill=ACCENT)
        self.label((112, 90), script.city.display_name.upper(), 26)
        self.label((112, 125), "ГОРОДСКИЕ НОВОСТИ  /  ОФЛАЙН-ПИЛОТ", 15, DIM)
        self.draw.rounded_rectangle((56, 175, 664, 183), 4, fill=PANEL)
        progress = int(608 * beat.range_ms[1] / script.planned_duration_ms)
        self.draw.rounded_rectangle((56, 175, 56 + progress, 183), 4, fill=TEAL)
        self.draw.rounded_rectangle((56, 1095, 664, 1146), 18, fill="#233945")
        self.label((360, 1120), MARK, 22, ACCENT, "mm")
        self.label((360, 1170), "КОНЦЕПТ  /  ИЛЛЮСТРАЦИЯ", 15, DIM, "mm")

    def backdrop(self) -> None:
        self.draw.rounded_rectangle((56, 382, 664, 872), 39, fill=PANEL)
        self.draw.ellipse((154, 398, 566, 810), fill="#1b4148")
        self.draw.ellipse((192, 436, 528, 772), outline="#327264", width=3)
        for i, height in enumerate([77, 132, 95, 163, 106, 143, 92, 116, 72]):
            x = 70 + 65 * i
            y = 847 - height
            self.draw.rounded_rectangle((x, y, x + 47, 847), 8, fill="#1d525a")
            for wx in (x + 9, x + 26):
                for wy in range(y + 17, 837, 24):
                    self.draw.rectangle((wx, wy, wx + 6, wy + 8), fill="#4a8d83")

    def presenter(self, visual: str) -> None:
        self.backdrop()
        self.draw.rounded_rectangle((174, 692, 546, 853), 78, fill="#2c8a83")
        self.draw.polygon(((243, 704), (360, 820), (472, 704)), fill="#123d49")
        self.draw.rounded_rectangle((307, 656, 413, 739), 28, fill="#c98265")
        for x in (232, 456):
            self.draw.ellipse((x, 558, x + 32, 620), fill="#c98265")
        self.draw.rounded_rectangle((252, 465, 470, 704), 85, fill="#eaa781")
        self.draw.pieslice((228, 422, 492, 619), 180, 360, fill="#203647")
        self.draw.rounded_rectangle((239, 494, 480, 522), 12, fill="#203647")
        self.draw.rounded_rectangle((268, 526, 452, 536), 5, fill="#4b302d")
        for x in (300, 410):
            self.draw.ellipse((x, 552, x + 13, 577), fill="#162a3b")
        if visual == "host_intro":
            self.draw.arc((327, 604, 395, 651), 0, 180, fill="#793f45", width=5)
        else:
            self.draw.arc((332, 611, 392, 641), 3, 175, fill="#793f45", width=5)
        self.draw.rounded_rectangle((150, 814, 570, 861), 14, fill="#0b2531")
        self.label((360, 837), "ИЛЛЮСТРАЦИЯ ВЕДУЩЕГО", 18, ACCENT, "mm")

    def date_card(self, text: str) -> None:
        self.backdrop()
        self.draw.rounded_rectangle((143, 478, 577, 768), 27, fill="#0f2432")
        self.draw.rounded_rectangle((143, 478, 577, 517), 12, fill=TEAL)
        self.draw.ellipse((308, 548, 412, 652), outline=ACCENT, width=6)
        self.draw.line((359, 565, 359, 601, 385, 612), fill=ACCENT, width=5)
        self.label((360, 694), text, 30, PAPER, "mm")
        self.label((360, 735), "МЕСТНОЕ ВРЕМЯ", 16, DIM, "mm")

    def schematic(self, script: NewsScript, active: str) -> None:
        self.draw.rounded_rectangle((56, 382, 664, 872), 39, fill=PANEL)
        self.label((82, 405), "СЕВЕР СВЕРХУ ↑", 20, ACCENT)
        self.label((82, 837), "УСЛОВНАЯ СХЕМА · НЕ ДЛЯ НАВИГАЦИИ", 17, DIM)
        rect = script.schematic.building_rect
        left, top = self.project((rect[0], rect[1]))
        right, bottom = self.project((rect[2], rect[3]))
        self.draw.rounded_rectangle(
            (left, top, right, bottom), 10, fill="#254353", outline="#769998", width=4
        )
        self.label(((left + right) // 2, (top + bottom) // 2), "ЗДАНИЕ", 20, DIM, "mm")
        for anchor in script.schematic.anchors:
            x, y = self.project(anchor.xy)
            selected = active == anchor.id
            color = TEAL if selected else "#819798"
            self.draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill=color, outline=PAPER, width=2)
            line_y = y - 40 if y <= (top + bottom) / 2 else y + 35
            self.label((360, line_y), anchor.label, 25, PAPER if selected else DIM, "mm")

    @staticmethod
    def project(p: tuple[float, float]) -> Point:
        return (int(88 + p[0] * 544), int(467 + p[1] * 338))


def frame(script: NewsScript, beat: Beat, font: Path, output: Path) -> None:
    studio = Studio(font)
    studio.chrome(script, beat)
    studio.heading(beat.overlay)
    if beat.visual.startswith("schematic:"):
        studio.schematic(script, beat.visual.split(":", 1)[1])
    elif beat.visual == "date_card":
        studio.date_card(beat.overlay)
    else:
        studio.presenter(beat.visual)
    studio.img.save(output, format="PNG", optimize=True)
