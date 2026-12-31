#!/usr/bin/env python3
"""Draw the two animated pictures of the README, each as dark, light and phone files.

    python scripts/build_pictures.py

Run it again when forge.py, validate_svg.py, frames.py or a skill name changes. It runs the
command that the pictures show, has the validator check the result, and reads names, sizes,
counts and messages from that run, so a picture cannot say something else than the code.
The terminal lines are what `claude plugin install` printed in a terminal on 2026-12-31
(Claude Code 2.1.358); piped into a file, the same lines start with "Successfully".
"""

from __future__ import annotations

import html
import json
import math
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "readme"

THEMES = {
    "dark": {
        "canvas": "#0b1012",
        "paper": "#12191d",
        "edge": "rgba(255,255,255,.13)",
        "bar": "rgba(255,255,255,.15)",
        "text": "#eef2f5",
        "dim": "#9ba8b2",
        "accent": "#60a5fa",
        "tint": "rgba(96,165,250,.14)",
        "done": "#4ade80",
        "bad": "#f87171",
    },
    "light": {
        "canvas": "#f4f6f8",
        "paper": "#ffffff",
        "edge": "rgba(11,16,18,.16)",
        "bar": "rgba(11,16,18,.13)",
        "text": "#10181d",
        "dim": "#56636d",
        "accent": "#2563eb",
        "tint": "rgba(37,99,235,.09)",
        "done": "#15803d",
        "bad": "#b91c1c",
    },
}

SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans',Helvetica,Arial,sans-serif"
MONO = "ui-monospace,SFMono-Regular,'SF Mono',Menlo,Consolas,'Liberation Mono',monospace"

Box = tuple[float, float, float, float]


# ------------------------------------------------------------------------ one picture


def num(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def wrap(text: str, width: int) -> list[str]:
    lines = [""]
    for word in text.split():
        if lines[-1] and len(lines[-1]) + 1 + len(word) > width:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    return lines


def say(x: float, y: float, text: str, kind: str = "", anchor: str = "") -> str:
    """One text. kind: m mono, b bold, d dim, a accent, and the size classes of write()."""
    label = f' class="{kind}"' if kind else ""
    place = f' text-anchor="{anchor}"' if anchor else ""
    return f'<text{label} x="{num(x)}" y="{num(y)}"{place}>{html.escape(text)}</text>'


def pair(x: float, y: float, kind: str, first: str, second: str, kinds: tuple[str, str]) -> str:
    """Two texts in one line, the second right behind the first in every font."""
    return (
        f'<text class="{kind}" x="{num(x)}" y="{num(y)}">'
        f'<tspan class="{kinds[0]}">{html.escape(first)}</tspan>'
        f'<tspan class="{kinds[1]}" dx="7">{html.escape(second)}</tspan></text>'
    )


class Picture:
    """Opens on its finished state, clears it, and builds it again on one clock."""

    def __init__(self, ident: str, theme: str, phone: bool, clock: float, clear: float) -> None:
        self.ident = ident
        self.theme = theme
        self.color = THEMES[theme]
        self.phone = phone
        self.file = f"-{theme}{'-phone' if phone else ''}"
        self.width = 340 if phone else 880
        self.clock = clock
        self.clear = clear
        self.parts: list[str] = []

    def add(self, *parts: str) -> None:
        self.parts.extend(parts)

    def track(self, name: str, points: list[tuple], jump: bool = False) -> str:
        """One attribute over the whole loop. It holds a value or eases to the next one."""
        points = [*points, (self.clock, points[-1][1])]
        times = ";".join(num(at / self.clock) for at, _ in points)
        values = ";".join(
            " ".join(map(num, value)) if isinstance(value, tuple) else num(value)
            for _, value in points
        )
        mode = 'calcMode="discrete"'
        if not jump:
            eases = ["0 0 1 1" if a[1] == b[1] else ".3 .7 .2 1" for a, b in pairwise(points)]
            mode = f'calcMode="spline" keySplines="{";".join(eases)}"'
        return (
            f'<animate attributeName="{name}" dur="{num(self.clock)}s" '
            f'repeatCount="indefinite" keyTimes="{times}" values="{values}" {mode}/>'
        )

    def enter(self, at: float, content: str) -> str:
        """There at rest, gone at the clear, in again at its beat."""
        points = [
            (0, 1),
            (self.clear, 1),
            (self.clear + 0.3, 0),
            (at, 0),
            (at + 0.3, 1),
        ]
        return f'<g opacity="1">{self.track("opacity", points)}{content}</g>'

    def carry(self, leave: float, start: Box, place: Box, content: str) -> str:
        """Like enter, but it travels with the frame from one box to its own place."""
        gone, way = self.clear + 0.3, (start[0] - place[0], start[1] - place[1])
        shown = [
            (0, 1),
            (self.clear, 1),
            (gone, 0),
            (leave, 0),
            (leave + 0.3, 1),
        ]
        moves = [(0, (0, 0)), (gone, (0, 0)), (gone + 0.01, way), (leave, way)]
        moves.append((leave + 0.6, (0, 0)))
        slide = self.track("transform", moves).replace(
            "<animate ", '<animateTransform type="translate" ', 1
        )
        return f'<g opacity="1">{self.track("opacity", shown)}{slide}{content}</g>'

    def typed(self, name: str, box: Box, beat: Box, count: int, content: str, stays: bool) -> str:
        """Uncovers a line character by character. beat: start, end, gone, back."""
        x, y, width, height = box
        start, end, gone, back = beat
        steps = [
            (start + (end - start) * i / count, width * i / count) for i in range(1, count + 1)
        ]
        clip = [(0, width), (back, 0), *steps] if stays else [(0, 0), *steps, (gone, 0)]
        shown = [(0, 1), (gone, 1), (gone + 0.3, 0), (back, 0), (back + 0.02, 1)]
        fade = self.track("opacity", shown) if stays else ""
        ident = f"{self.ident}-{name}"
        return (
            f'<clipPath id="{ident}"><rect x="{num(x)}" y="{num(y)}" '
            f'width="{num(clip[0][1])}" height="{num(height)}">'
            f"{self.track('width', clip, jump=True)}</rect></clipPath>"
            f'<g clip-path="url(#{ident})"><g opacity="1">{fade}{content}</g></g>'
        )

    def frame(self, stops: list[tuple[float, Box]]) -> str:
        """The one blue frame: it fades in at the first stop and moves to the others."""
        rest, gone = stops[-1][1], self.clear + 0.3
        shown = stops[0][0]
        moves = self.track(
            "opacity",
            [(0, 1), (self.clear, 1), (gone, 0), (shown - 0.3, 0), (shown, 1)],
        )
        for i, name in enumerate(("x", "y", "width", "height")):
            points = [(0, rest[i]), (gone, rest[i]), (gone + 0.01, stops[0][1][i])]
            for (_, before), (at, box) in pairwise(stops):
                points += [(at - 0.6, before[i]), (at, box[i])]
            if len({value for _, value in points}) > 1:
                moves += self.track(name, points)
        return self.box(rest, 6, "tint", f'{self.color["accent"]}" stroke-width="1.5', moves)

    def box(self, box: Box, radius: float, fill: str, stroke: str = "", inside: str = "") -> str:
        x, y, width, height = map(num, box)
        return (
            f'<rect x="{x}" y="{y}" width="{width}" height="{height}" '
            f'rx="{num(radius)}" fill="{self.color[fill]}" '
            f'stroke="{stroke or self.color["edge"]}"'
            f"{f'>{inside}</rect>' if inside else '/>'}"
        )

    def line(self, path: str, color: str = "edge", width: float = 1, fill: str = "none") -> str:
        return (
            f'<path d="{path}" fill="{self.color.get(fill, fill)}" '
            f'stroke="{self.color[color]}" stroke-width="{width}" '
            'stroke-linecap="round" stroke-linejoin="round"/>'
        )

    def check(self, x: float, y: float) -> str:
        return self.line(f"M{num(x)} {num(y)}l3.6 3.8 7-8", "done", 2.2)

    def sheet(self, box: Box) -> str:
        """A page with its corner turned down."""
        x, y, width, height = box
        edge = f"M{num(x)} {num(y)}h{num(width - 14)}l14 14v{num(height - 14)}h-{num(width)}z"
        fold = f"M{num(x + width - 14)} {num(y)}v14h14"
        return self.line(edge, fill="paper") + self.line(fold)

    def bars(self, x: float, y: float, *widths: float, gap: float = 9) -> str:
        """Lines of text too small to read."""
        return "".join(
            f'<rect x="{num(x)}" y="{num(y + i * gap)}" width="{num(width)}" '
            f'height="3" rx="1.5" fill="{self.color["bar"]}"/>'
            for i, width in enumerate(widths)
        )

    def panel(self, box: Box, head: float, pad: float, title: str, where: str) -> str:
        """A paper card with a title on the left and its place on the right."""
        x, y, width, _ = box
        low = y + head / 2 + 5
        return (
            self.box(box, 10, "paper")
            + self.line(f"M{num(x)} {num(y + head + 0.5)}h{num(width)}")
            + say(x + pad, low, title, "t b")
            + say(x + width - pad, low, where, "s d", "end")
        )

    def write(self, name: str, height: float, title: str, about: str, sizes: dict) -> None:
        """sizes: class name to font size in px. about: the whole story in words."""
        width, color, ident = self.width, self.color, self.ident
        size = "".join(f".{key}{{font-size:{value}px}}" for key, value in sizes.items())
        body = "\n".join(self.parts)
        text = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
            f'height="{num(height)}" viewBox="0 0 {width} {num(height)}" role="img" '
            f'aria-labelledby="{ident}-t {ident}-d">\n'
            f'<title id="{ident}-t">{html.escape(title)}</title>\n'
            f'<desc id="{ident}-d">{html.escape(about)}</desc>\n'
            f"<style>svg{{font-family:{SANS};fill:{color['text']}}}"
            f".m{{font-family:{MONO}}}.d{{fill:{color['dim']}}}"
            f".a{{fill:{color['accent']}}}.e{{fill:{color['bad']}}}.b{{font-weight:600}}{size}</style>\n"
            f"{self.box((0.5, 0.5, width - 1, height - 1), 14, 'canvas')}\n"
            f"{body}\n</svg>\n"
        )
        OUT.mkdir(parents=True, exist_ok=True)
        path = OUT / f"{name}{self.file}.svg"
        path.write_bytes(text.encode("utf-8"))
        print(f"{path.name}: {len(text.encode('utf-8')) / 1024:.1f} KB")


# ---------------------------------------------------------------------------- install


@dataclass
class Install:
    """Left: what is typed, what it prints, what is there now. Right: one ask."""

    lines: list[tuple[str, str]]  # ("run", command), ("ok", output), ("out", output)
    lands: str  # what the list below the output is
    items: list[tuple[str, str]]  # name, a few words
    pick: int  # the item that the ask uses
    request: str
    chip: str  # what happens to the picked item: "skill loaded", "tool called"
    answer: list[tuple[str, str]]  # kind, text. kinds: b, d, ok, gap, row (name, tab, size)
    prompt: str = "$"
    title: str = "Install once"
    where: str = "your terminal"
    then: str = "Then just ask"
    agent: str = "your agent"
    about: str = field(default="", kw_only=True)
    art: Callable[[Picture, Box], str] | None = None  # a picture on top of the answer
    crop: dict[bool, Box] = field(default_factory=dict)  # by phone: the part that shows
    clock: float = 12
    few: int = 9  # items that a phone lists


def install(data: Install, theme: str, phone: bool, name: str = "install") -> None:
    if phone:
        x, y, width, ax, awidth, pad = 10, 10, 320, 10, 320, 14
        head, mono, small, row, field_h, space, line = 36, 11, 11, 20, 32, 12, 18
        sizes = {"t": 14, "s": 11, "c": 11, "n": 11, "r": 12.5, "k": 11}
    else:
        x, y, width, ax, awidth, pad = 20, 20, 412, 446, 414, 16
        head, mono, small, row, field_h, space, line = 40, 13, 12, 23, 34, 16, 21
        sizes = {"t": 15, "s": 12.5, "c": 13, "n": 12, "r": 13.5, "k": 12.5}
    items = data.items[: data.few] if phone else data.items
    char = 0.6 * mono
    columns = int((width - 2 * pad - 2 * char) / char)

    # The beats: every line of the terminal, the list, the ask, the answer.
    rows, at = [], 1.4
    for kind, text in data.lines:
        parts = wrap(text, columns)
        if kind == "run":
            took = min(max(len(text) / 30, 0.8), 2.2)
            rows.append((kind, parts, at, at + took))
            at += took + 0.35
        else:
            if len(parts) > 1:  # what is in brackets goes to the second line
                parts = text.replace(" (", "\n(").split("\n")
            rows.append((kind, parts, at, at))
            at += 0.35
    listed, picked = at + 0.1, at + 1.2
    ask = picked + 0.4
    sent = ask + min(max(len(data.request) / 26, 0.8), 1.6) + 0.2
    chosen, answered = sent + 0.9, sent + 1.3
    pic = Picture(name[:2], theme, phone, data.clock, 0.9)
    # Everything between the clear and the answer keeps the pace that the clock leaves.
    pace = (data.clock - 3.4 - 1.3) / (answered - 1.3)

    def beat(at: float) -> float:
        return 1.3 + (at - 1.3) * pace

    rows = [(kind, parts, beat(start), beat(end)) for kind, parts, start, end in rows]
    listed, picked, ask, sent, chosen, answered = map(
        beat, (listed, picked, ask, sent, chosen, answered)
    )

    # The terminal.
    ink, low = x + pad, y + head + (24 if phone else 29)
    under, last = [], (0.0, 0.0, 0.0, 0.0)
    for i, (kind, parts, start, end) in enumerate(rows):
        if kind == "run":
            if i:
                low += 6
            under.append(say(ink, low, data.prompt, "m c a"))
            total = sum(map(len, parts))
            for j, part in enumerate(parts):
                took = (end - start) * len(part) / total
                under.append(
                    pic.typed(
                        f"c{i}{j}",
                        (ink + 2 * char - 1, low - mono - 2, len(part) * char + 14, 20),
                        (start, start + took, 0.9, 1.2),
                        len(part),
                        say(ink + 2 * char, low, part, "m c b"),
                        stays=True,
                    )
                )
                start += took
                low += row
        else:
            mark = pic.check(ink, low - 0.34 * mono) if kind == "ok" else ""
            texts = "".join(
                say(ink + 2 * char + 3, low + j * (row - 3), part, "m c d")
                for j, part in enumerate(parts)
            )
            under.append(pic.enter(start, mark + texts))
            last = (
                ink - 6,
                low - mono - 3,
                width - 2 * pad + 12,
                (row - 3) * len(parts) + 5,
            )
            low += (row - 3) * len(parts) + 4
    top = low - 4

    # The answer.
    ay = 0.0 if phone else y
    left, right = ax + pad - 2, ax + awidth - pad + 2
    wide = min(len(data.request) * (6.3 if phone else 6.9) + 28, right - left)
    pitch = 24 if phone else 27
    list_h = 30 + pitch * len(items)
    note_h = sum(8 if kind == "gap" else line for kind, _ in data.answer) + 18
    end = top + list_h + 12
    inset = 6 if phone else 8
    _, _, seen, tall = data.crop[phone]
    art_h = (right - left - 2 * inset) * tall / seen
    note_h += art_h + inset
    if phone:
        ay = end + 10
    bubble: Box = (right - wide, ay + head + space, wide, field_h)
    chip: Box = (left, bubble[1] + field_h + space, 0, field_h - 5)
    note_y = chip[1] + chip[3] + space
    done = note_y + note_h + space + field_h + 12
    if not phone:
        end = done = max(end, done)
    field_y = done - 12 - field_h
    note_h = field_y - space - note_y
    list_h = end - 12 - top
    pitch = min((list_h - 34) / len(items), pitch + 8)

    pic.add(
        pic.panel((x, y, width, end - y), head, pad, data.title, data.where),
        pic.panel((ax, ay, awidth, done - ay), head, pad, data.then, data.agent),
    )
    shelf: Box = (ink - 6, top, width - 2 * pad + 12, list_h)
    names = max(len(item) for item, _ in items) * 0.6 * small + 14
    spots = [
        (ink - 1, top + 27 + pitch * i, width - 2 * pad + 2, pitch - 2) for i in range(len(items))
    ]
    chip_w = (len(items[data.pick][0]) * 0.6 + len(data.chip) * 0.52) * small + 48
    chip = (*chip[:2], min(chip_w, right - left), chip[3])
    stops = [(rows[-1][3] + 0.3, last), (picked, spots[data.pick]), (chosen, chip)]
    cards = pic.box(shelf, 8, "canvas") + say(ink + 6, top + 18, data.lands, "s d")
    words = "".join(
        say(ink + 8, spot[1] + pitch / 2 + 3, item, "m n b")
        + say(ink + 8 + names, spot[1] + pitch / 2 + 3, text, "s d")
        for spot, (item, text) in zip(spots, items, strict=True)
    )
    pic.add(pic.enter(listed, cards), pic.frame(stops), *under)
    pic.add(pic.enter(listed, words))

    base = field_y + field_h / 2 + 4.6
    hint = [(0, 1), (ask - 0.02, 1), (ask, 0), (sent, 0), (sent + 0.3, 1)]
    icon_x, icon_y = chip[0] + 11, chip[1] + chip[3] / 2
    icon = f"M{num(icon_x)} {num(icon_y - 6.5)}h6l4 4v9h-10zm6 0v4h4"
    pic.add(
        pic.box((left, field_y, right - left, field_h), field_h / 2, "canvas"),
        f'<g opacity="1">{pic.track("opacity", hint)}'
        f"{say(left + 16, base, 'Ask for anything', 'r d')}</g>",
        pic.typed(
            "ask",
            (left + 12, field_y + 2, right - left - 24, field_h - 4),
            (ask, sent - 0.2, sent, 0),
            len(data.request),
            say(left + 16, base, data.request, "r"),
            stays=False,
        ),
        pic.enter(
            sent,
            pic.box(bubble, 12, "canvas")
            + say(
                bubble[0] + bubble[2] / 2,
                bubble[1] + field_h / 2 + 4.6,
                data.request,
                "r",
                "middle",
            ),
        ),
        pic.carry(
            chosen - 0.6,
            (ink + 8, spots[data.pick][1] + pitch / 2 + 3, 0, 0),
            (icon_x + 18, icon_y + 4.4, 0, 0),
            pic.line(icon, "accent", 1.3)
            + pair(
                icon_x + 18,
                icon_y + 4.4,
                "k",
                items[data.pick][0],
                data.chip,
                ("m b", "d"),
            ),
        ),
    )
    reply = pic.box((left, note_y, right - left, note_h), 8, "canvas")
    reply += data.art(pic, (left + inset, note_y + inset, right - left - 2 * inset, art_h))
    low = note_y + inset + art_h + 24
    for kind, text in data.answer:
        if kind == "gap":
            low += 8
            continue
        mark = pic.check if kind in ("ok", "row") else None
        if mark:
            reply += mark(left + 13, low - 4)
        if kind == "row":
            text, size = text.split("\t")
            reply += say(right - 13, low, size, "s d", "end")
        look = {"b": "k b", "d": "k d", "row": "m n"}.get(kind, "k")
        reply += say(left + (31 if mark else 13), low, text, look)
        low += line
    pic.add(pic.enter(answered, reply))
    pic.write(name, done + (10 if phone else 20), f"{data.title}, then ask", data.about, sizes)


def draw(*pictures) -> None:
    """Every picture as dark, light, dark for phones and light for phones."""
    for theme in THEMES:
        for phone in (False, True):
            for picture in pictures:
                picture(theme, phone)


# ------------------------------------------------------------------------ this repo

SKILL = ROOT / "skills" / "animated-svg"
sys.path.insert(0, str(SKILL / "scripts"))
sys.dont_write_bytecode = True
import forge  # noqa: E402
import frames  # noqa: E402
import validate_svg  # noqa: E402

REQUEST = "make an animated header for my README"
COMMAND = [
    "--kind banner --data banner.json",
    "--theme both --device both --out assets/header.svg",
]
# The header of the starter pack for a project README.
PACK = json.loads((SKILL / "assets" / "packs" / "project.json").read_text(encoding="utf-8"))
DATA = next(card["data"] for card in PACK["cards"] if card["kind"] == "banner")


@dataclass
class Made:
    """One file that forge.py wrote in this run."""

    name: str
    text: str
    size: str
    screen: str
    theme: str


def run_forge() -> list[Made]:
    """Runs the command that the picture shows; the validator has to pass every file."""
    files = []
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "banner.json").write_text(json.dumps(DATA), encoding="utf-8")
        said = subprocess.run(
            [sys.executable, "-B", SKILL / "scripts" / "forge.py", *" ".join(COMMAND).split()],
            cwd=folder,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for name in re.findall(r"^wrote assets/(\S+) ", said, re.M):
            assert f'srcset="assets/{name}"' in said, f"{name} is not in the markup"
            path = Path(folder, "assets", name)
            theme = "dark" if "-dark" in name else "light"
            report = validate_svg.validate_file(path, contrast="error", theme=theme)
            assert (report.errors, report.warnings) == (0, 0), name
            screen = "phone" if "-mobile" in name else "desktop"
            size = f"{path.stat().st_size / 1024:.1f} KB"
            files.append(Made(name, path.read_text(encoding="utf-8"), size, screen, theme))
    assert len(files) == 4
    return sorted(files, key=lambda made: made.screen)


FILES = run_forge()
TIMES = frames.frame_times(*frames.timeline(validate_svg.parse(FILES[2].text)), 6)


def refused(text: str, rule: str) -> str:
    report = validate_svg.validate_text(text.encode(), contrast="error")
    return next(f.message for f in report.findings if (f.rule, f.severity) == (rule, "error"))


# Two files that the validator refuses, with its own words: a card that loads a badge from
# another site (a fixture of the evals), and a title in GitHub's dark text color on nothing.
CARD = (ROOT / "evals" / "fixtures" / "audit-card" / "card.svg").read_text(encoding="utf-8")
TITLE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 840 120" role="img" '
    f'aria-label="{DATA["title"]}"><text x="24" y="70" font-size="16" fill="#c9d1d9">'
    f"{DATA['title']}</text></svg>"
)
REMOTE, SOURCE = refused(CARD, "SV008").split(": ", 1)
PALE, ADVICE = refused(TITLE, "SV022").split(" (", 1)
REFUSED = [
    ("card.svg", "SV008", f"{REMOTE}:", SOURCE),
    ("title.svg", "SV022", PALE, ADVICE.split(" and check")[0]),
]

CROP = {False: (0, 8, 320, 144), True: (25, 10, 270, 138)}


def phone_file(pic: Picture) -> Made:
    return next(made for made in FILES if (made.screen, made.theme) == ("phone", pic.theme))


def result(pic: Picture, box: Box) -> str:
    """The phone file of the run, as it was written, still moving."""
    x, y, width, height = box
    text = phone_file(pic).text
    body = re.sub(r"<(title|desc)\b.*?</\1>\n?", "", text[text.index(">") + 1 : text.rindex("<")])
    # Two seconds in, so that the first frame of the picture already shows a full header.
    body = re.sub(r"<animate\w*", r'\g<0> begin="-2s"', body)
    left, top, seen, _ = CROP[pic.phone]
    zoom = width / seen
    place = f"translate({num(x - left * zoom)} {num(y - top * zoom)}) scale({num(zoom)})"
    return (
        f'<clipPath id="{pic.ident}-art"><rect x="{num(x)}" y="{num(y)}" '
        f'width="{num(width)}" height="{num(height)}" rx="6"/></clipPath>'
        f'<g clip-path="url(#{pic.ident}-art)"><g transform="{place}">{body.strip()}</g></g>'
        + pic.box(box, 6, "canvas").replace(f'fill="{pic.color["canvas"]}"', 'fill="none"')
    )


INSTALL = Install(
    lines=[
        ("run", "claude plugin install svg-forge --marketplace Sagargupta16/svg-forge"),
        ("ok", "Added marketplace: svg-forge (declared in user settings)"),
        ("ok", "Installed plugin: svg-forge@svg-forge (scope: user)"),
    ],
    lands="Now in Claude Code",
    items=[
        ("animated-svg", "one .svg that moves"),
        ("motion-scene", "a scene in a React app"),
        ("svg-audit", "what is wrong with a file"),
        ("svg-designer", "agent: idea to finished file"),
        ("forge.py", f"draws {len(forge.KINDS)} kinds"),
        ("validate_svg.py", f"checks {len(validate_svg.RULES)} rules"),
        ("frames.py", "the motion as one PNG"),
        ("pack.py", "every card of a README"),
        ("optimize_svg.py", "makes a file smaller"),
    ],
    few=4,
    pick=0,
    agent="Claude Code",
    request=REQUEST,
    chip="skill loaded",
    answer=[
        ("b", "Your header, for dark, light, desktop and phone:"),
        *(("row", f"{made.name}\t{made.size}") for made in FILES),
        ("gap", ""),
        ("ok", "validate_svg.py: 0 errors, 0 warnings"),
        ("d", "And the <picture> markup for your README.md."),
    ],
    art=result,
    crop=CROP,
    about="In a terminal, claude plugin install adds svg-forge: the skills animated-svg, "
    "motion-scene and svg-audit, the svg-designer agent and the scripts they run. Then someone "
    f"asks: {REQUEST}. The animated-svg skill loads. Back comes a header for {DATA['title']} "
    "with a moving wave, as four files: "
    + ", ".join(f"{made.name} ({made.size})" for made in FILES)
    + ". The validator reports 0 errors and 0 warnings.",
)
for item, _ in INSTALL.items:
    assert [*ROOT.glob(f"skills/{item}"), *ROOT.glob(f"agents/{item}.md"), *SKILL.glob(f"*/{item}")]


def small(pic: Picture, box: Box, made: Made, at: float) -> str:
    """The file at one moment: its wave, its dot, and a bar for each text that shows then."""
    x, y, width, height = box
    color, root = THEMES[made.theme], validate_svg.parse(made.text)
    wide = float(root.attrs["width"])
    zoom = width / wide
    middle, swing, turn = y + 34 * zoom, 12 * zoom, width / 2
    half = f"{turn / 2:.1f} 0"
    out = [
        page(pic, box, made.theme),
        f'<path d="M{x:.1f} {middle:.1f}q{turn / 4:.1f} {-2 * swing:.1f} {half}t{half}t{half}'
        f't{half}" fill="none" stroke="{color["dim"]}"/>',
    ]
    for node in root.iter():
        fade = next((child.attrs for child in node.children if child.tag == "animate"), None)
        if node.tag == "animateMotion":
            path = [float(value) for value in re.findall(r"-?[\d.]+", node.attrs["path"])]
            loop = validate_svg.seconds(node.attrs["dur"])
            spot = (wide / 2 + path[0] + (path[-2] - path[0]) * (at % loop) / loop) * zoom
            if 0 <= spot <= width:
                low = middle - swing * math.sin(2 * math.pi * spot / turn)
                dot = f'cx="{x + spot:.1f}" cy="{low:.1f}" r="2.2" fill="{color["accent"]}"'
                out.append(f"<circle {dot}/>")
        elif node.tag == "text" and (fade is None or shows(fade, at)):
            size = float(node.attrs["font-size"])
            long = len("".join(node.text).strip()) * size * 0.54 * zoom
            thick = max(size * 0.6 * zoom, 1.4)
            low = y + float(node.attrs["y"]) * zoom - thick
            out.append(
                f'<rect x="{x + (width - long) / 2:.1f}" y="{low:.1f}" width="{long:.1f}" '
                f'height="{thick:.1f}" rx=".7" fill="{color["text" if size > 20 else "dim"]}"/>'
            )
    return "".join(out)


def page(pic: Picture, box: Box, theme: str) -> str:
    """The outline of a file, and its paper where that differs from the picture's own."""
    x, y, width, height = map(num, box)
    fill = "none" if theme == pic.theme else THEMES[theme]["canvas"]
    return (
        f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="2" '
        f'fill="{fill}" stroke="{pic.color["dim"]}"/>'
    )


def shows(fade: dict[str, str], at: float) -> bool:
    """Whether a text that takes its turn is on at this moment."""
    part = at / validate_svg.seconds(fade["dur"])
    times, values = (list(map(float, fade[key].split(";"))) for key in ("keyTimes", "values"))
    for (start, low), (end, high) in pairwise(zip(times, values, strict=True)):
        if start <= part <= end:
            return low + (high - low) * (part - start) / (end - start) >= 0.5
    return False


def refused_card(pic: Picture, box: Box, name: str) -> str:
    """card.svg: a badge that never loads. title.svg: pale text on a light page."""
    x, y, width, height = box
    if name == "title.svg":
        return page(pic, box, "light") + (
            f'<rect x="{num(x + 8)}" y="{num(y + height / 2 - 2)}" width="{num(width * 0.42)}" '
            'height="4" rx="1" fill="#0b1012" fill-opacity=".16"/>'
        )
    return (
        page(pic, box, pic.theme)
        + pic.bars(x + 7, y + 6, width * 0.3, width * 0.42, width * 0.36, gap=height / 4.5)
        + f'<rect x="{num(x + width * 0.6)}" y="{num(y + 5)}" width="{num(width * 0.32)}" '
        f'height="8" rx="1" fill="none" stroke="{pic.color["bad"]}" stroke-dasharray="2 2"/>'
    )


def stop(pic: Picture, x: float, y: float, passed: bool) -> str:
    """The mark on the gate: a check, or a cross."""
    ring = f'<circle cx="{num(x)}" cy="{num(y)}" r="10" fill="{pic.color[PASS[passed]]}"/>'
    path = f"M{num(x - 4.8)} {num(y + 0.4)}l3.3 3.4 6.3-7.2"
    if not passed:
        path = f"M{num(x - 3.6)} {num(y - 3.6)}l7.2 7.2m0-7.2l-7.2 7.2"
    return ring + pic.line(path, "paper", 2.2)


PASS = {True: "done", False: "bad"}


def draws(pic: Picture, name: str, at: float, box: Box, path: str, down: bool = False) -> str:
    """Lines that grow from the left, or from the top, all at once."""
    x, y, width, height = box
    full, key = (height, "height") if down else (width, "width")
    grow = pic.track(key, [(0, full), (1.2, full), (1.21, 0), (at, 0), (at + 0.5, full)])
    ident = f"{pic.ident}-{name}"
    return (
        f'<clipPath id="{ident}"><rect x="{num(x)}" y="{num(y)}" width="{num(width)}" '
        f'height="{num(height)}">{grow}</rect></clipPath>'
        f'<g clip-path="url(#{ident})">{pic.line(path, "dim", 1.5)}</g>'
    )


# The beats of the second picture, in seconds.
ASK, DRAW, CHECK, REFUSE, LOOK, HAND, CLOCK = 1.6, 4.0, 5.2, 6.7, 8.7, 10.7, 15
RULES = f"{len(validate_svg.RULES)} rules: GitHub, contrast"
MOMENTS = f"the agent looks at {len(TIMES)} moments"


def heading(x: float, y: float, step: str, title: str, about: str = "") -> str:
    return pair(x, y, "t b", step, title, ("d", "")) + (say(x, y + 17, about, "s d") * bool(about))


def asked(pic: Picture, x: float, y: float, width: float, page: Box) -> str:
    """The request, and the page with the data."""
    left, top, *_ = page
    return pic.enter(
        ASK,
        pic.box((x, y, width, page[3]), 12, "canvas")
        + say(x + width / 2, y + page[3] / 2 + 4.6, REQUEST, "r", "middle"),
    ) + pic.enter(
        ASK + 0.4,
        pic.sheet(page)
        + say(left + 9, top + page[3] / 2 - 3, "banner.json", "m n")
        + say(left + 9, top + page[3] / 2 + 12, f"title: {DATA['title']}", "s d"),
    )


def command(pic: Picture, x: float, y: float, lines: list[str], char: float, row: float) -> str:
    """The forge.py command, typed line by line."""
    each, start = 1.5 / len(lines), ASK + 0.8
    return "".join(
        pic.typed(
            f"c{i}",
            (x - 1, y + i * row - 12, len(line) * char + 12, 17),
            (start + i * each, start + (i + 0.9) * each, 0.9, 1.25),
            len(line) // 2,
            say(x, y + i * row, line, "m n"),
            stays=True,
        )
        for i, line in enumerate(lines)
    )


def how_wide(pic: Picture) -> None:
    left, gate, sheet, readme, high = 40, 336, 494, 724, 44
    lanes = [194 + high * i for i in range(4)]
    others = [404, 456]
    stops = [
        (ASK, (30, 26, 820, 72)),
        (DRAW, (30, 122, 282, 232)),
        (CHECK, (318, 122, 164, 232)),
        (REFUSE, (30, 360, 820, 124)),
        (LOOK, (485, 122, 212, 232)),
        (HAND, (714, 122, 136, 232)),
    ]
    lines = [f"forge.py {COMMAND[0]}", COMMAND[1]]
    pic.add(
        pic.box((24, 20, 832, 84), 10, "paper"),
        pic.box((24, 116, 832, 374), 10, "paper"),
        pic.frame(stops),
        heading(left, 45, "1", "Your ask and your data"),
        say(474, 45, "what the agent runs", "s d"),
        asked(pic, left, 55, 284, (336, 54, 106, 38)),
        command(pic, 474, 69, lines, 7.2, 18),
        heading(left, 144, "2", "forge.py", "four files from one command"),
        heading(gate - 10, 144, "3", "validate_svg.py", RULES),
        heading(sheet, 144, "4", "frames.py", MOMENTS),
        heading(readme, 144, "5", "README.md", "markup to paste"),
        say(left, 380, "Any other file meets the same rules", "s d"),
        pic.line(f"M{gate} 172V476", "dim", 1.5),
    )
    wire = "".join(
        f"M{num(left + 114 + len(made.name) * 7.2)} {y}H{gate}"
        for made, y in zip(FILES, lanes, strict=True)
    )
    pic.add(draws(pic, "in", CHECK - 0.2, (left, lanes[0] - 4, gate - left, 3 * high + 8), wire))
    for i, (made, y) in enumerate(zip(FILES, lanes, strict=True)):
        size = (92, 17.5) if made.screen == "desktop" else (42, 21)
        picture = small(pic, (left, y - size[1] / 2, *size), made, 1.9)
        pic.add(
            pic.enter(DRAW + 0.2 * i, picture + say(left + 104, y + 4, made.name, "m n")),
            pic.enter(
                CHECK + 0.35 + 0.15 * i,
                stop(pic, gate, y, True) + say(gate + 17, y - 6, "0 errors, 0 warnings", "s"),
            ),
        )
    wire = "".join(f"M{gate + 11} {y}H{sheet - 1}" for y in lanes)
    pic.add(draws(pic, "on", LOOK - 0.3, (gate, lanes[0] - 4, sheet - gate, 3 * high + 8), wire))
    wire = "".join(f"M{sheet + 195} {y}H{readme - 2}" for y in lanes)
    pic.add(draws(pic, "out", HAND - 0.3, (sheet + 194, lanes[0] - 4, 36, 3 * high + 8), wire))
    for i, ((name, rule, what, more), y) in enumerate(zip(REFUSED, others, strict=True)):
        at = REFUSE - 0.1 + 0.35 * i
        wire = pic.line(f"M{num(left + 114 + len(name) * 7.2)} {y}H{gate - 11}", "dim", 1.5)
        pic.add(
            pic.enter(
                at,
                refused_card(pic, (left, y - 15, 92, 30), name)
                + say(left + 104, y + 4, name, "m n")
                + wire,
            ),
            pic.enter(
                at + 0.6,
                stop(pic, gate, y, False)
                + pair(gate + 18, y - 3, "m n", rule, what, ("b e", ""))
                + say(gate + 18, y + 14, more, "m n d" if "://" in more else "s d"),
            ),
        )
    pic.add(pic.box((sheet, 170, 195, 178), 4, "canvas"))
    contact_sheet(pic, (sheet, 170, 195, 178), 2, (80, 40))
    for i, (made, y) in enumerate(zip(FILES, lanes, strict=True)):
        words = say(readme + 6, y + 4.4, f"{made.theme}, {made.screen}", "s b")
        pic.add(pic.enter(HAND + 0.1 + 0.12 * i, words))
    finish(pic, 510, {"t": 15, "s": 12.5, "n": 12, "r": 13.5})


def contact_sheet(pic: Picture, box: Box, columns: int, size: tuple[float, float]) -> None:
    """What frames.py shows of the phone file, moment by moment."""
    x, y, width, height = box
    rows = len(TIMES) // columns
    gap, step = (width - columns * size[0]) / (columns + 1), height / rows
    for i, at in enumerate(TIMES):
        left = x + gap + (i % columns) * (size[0] + gap)
        top = y + (i // columns) * step + (step - size[1] - 14) / 2 + 1
        label = say(left + size[0] / 2, top + size[1] + 12, f"{at:.1f} s", "s d", "middle")
        shown = small(pic, (left, top, *size), phone_file(pic), at)
        pic.add(pic.enter(LOOK + 0.2 + 0.22 * i, shown + label))


def how_phone(pic: Picture) -> None:
    left, lanes = 24, [60, 133, 207, 280]
    first, second = COMMAND[1].split(" --out")
    lines = [f"forge.py {COMMAND[0]}", first, f"--out{second}"]
    files, gate, sheet, readme, rest = 194, 306, 394, 600, 680
    stops = [
        (ASK, (16, 16, 308, 164)),
        (DRAW, (16, files + 6, 308, 86)),
        (CHECK, (18, gate, 304, 58)),
        (REFUSE, (16, rest + 6, 308, 176)),
        (LOOK, (18, sheet, 304, 178)),
        (HAND, (18, readme, 304, 62)),
    ]
    pic.add(
        pic.box((10, 10, 320, 176), 10, "paper"),
        pic.box((10, files, 320, rest - files - 8), 10, "paper"),
        pic.box((10, rest, 320, 188), 10, "paper"),
        pic.box((18, gate, 304, 58), 8, "canvas"),
        pic.box((18, sheet, 304, 178), 8, "canvas"),
        pic.box((18, readme, 304, 62), 8, "canvas"),
        pic.frame(stops),
        heading(left, 33, "1", "Your ask and your data"),
        asked(pic, left, 44, 252, (left, 86, 104, 36)),
        command(pic, left, 140, lines, 6.6, 16),
        heading(left, files + 23, "2", "forge.py"),
        say(316, files + 23, "four files from one command", "s d", "end"),
        heading(left + 4, gate + 21, "3", "validate_svg.py"),
        say(314, gate + 21, RULES, "s d", "end"),
        heading(left + 4, sheet + 22, "4", "frames.py"),
        say(314, sheet + 22, MOMENTS, "s d", "end"),
        heading(left + 4, readme + 21, "5", "README.md"),
        say(314, readme + 21, "markup to paste", "s d", "end"),
        say(left, rest + 23, "Any other file meets the same rules", "t b"),
    )
    for name, at, top, low in (
        ("in", CHECK - 0.2, files + 80, gate),
        ("on", LOOK - 0.3, gate + 68, sheet),
        ("out", HAND - 0.3, sheet + 178, readme),
    ):
        wire = "".join(f"M{x} {top}V{low}" for x in lanes)
        pic.add(draws(pic, name, at, (40, top, 260, low - top), wire, down=True))
    said = say(left + 4, gate + 38, "0 errors, 0 warnings in each of them", "s")
    pic.add(pic.enter(CHECK + 0.3, said))
    for i, (made, x) in enumerate(zip(FILES, lanes, strict=True)):
        size = (64, 12.2) if made.screen == "desktop" else (36, 18)
        picture = small(pic, (x - size[0] / 2, files + 45 - size[1] / 2, *size), made, 1.9)
        words = f"{made.theme}, {'wide' if made.screen == 'desktop' else 'phone'}"
        pic.add(
            pic.enter(DRAW + 0.2 * i, picture + say(x, files + 72, words, "s", "middle")),
            pic.enter(CHECK + 0.45 + 0.15 * i, stop(pic, x, gate + 58, True)),
            pic.enter(HAND + 0.1 + 0.12 * i, say(x, readme + 45, words, "s b", "middle")),
        )
    contact_sheet(pic, (left - 2, sheet + 34, 296, 138), 3, (88, 44))
    low = rest + 36
    for i, (name, rule, what, more) in enumerate(REFUSED):
        at = REFUSE - 0.1 + 0.35 * i
        drawn = refused_card(pic, (left, low, 66, 22), name) + say(left + 76, low + 15, name, "m n")
        wire = f"M{num(left + 84 + 6.6 * len(name))} {low + 11}H262"
        words = say(286, low + 15, rule, "m n b e") + say(left, low + 38, what, "s")
        for j, line in enumerate(wrap(more, 50)):
            words += say(left, low + 53 + 15 * j, line, "s d")
        pic.add(
            pic.enter(at, drawn + pic.line(wire, "dim", 1.5)),
            pic.enter(at + 0.6, stop(pic, 272, low + 11, False) + words),
        )
        low += 70
    finish(pic, rest + 198, {"t": 14, "s": 11, "n": 11, "r": 12.5})


def finish(pic: Picture, height: float, sizes: dict) -> None:
    pic.write(
        "how-it-works",
        height,
        "How a file gets into your README",
        f"The request {REQUEST} and a data file go to forge.py, which writes "
        + ", ".join(made.name for made in FILES)
        + ". validate_svg.py checks each one: 0 errors, 0 warnings. It refuses two other files. "
        + " ".join(f"{name}: {rule} {what} {more}." for name, rule, what, more in REFUSED)
        + f" Then the agent looks at {len(TIMES)} moments of the motion on one sheet from "
        "frames.py, and only then the markup for README.md is handed over, with one source for "
        "each theme and screen.",
        sizes,
    )


def how_it_works(theme: str, phone: bool) -> None:
    pic = Picture("how", theme, phone, CLOCK, clear=0.9)
    (how_phone if phone else how_wide)(pic)


def install_once(theme: str, phone: bool) -> None:
    install(INSTALL, theme, phone)


draw(install_once, how_it_works)
