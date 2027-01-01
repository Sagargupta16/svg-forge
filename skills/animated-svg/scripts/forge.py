#!/usr/bin/env python3
"""Generate self-contained animated SVGs for READMEs, docs and the web (stdlib only).

Kinds: tiles, hero, marquee, chart, bars, flow, loader, typing, divider, badge, banner,
heading, timeline, stats, streak, logos, breakdown, radar, calendar, card, quote, ring,
skyline. Every kind with text also has a phone layout (--device phone or both).

Every file is standalone: SMIL and CSS animation only, no script, no foreignObject, no
external fonts, images or links, system font stacks, role="img" with <title> and <desc>,
and ids plus CSS class names prefixed so several files can be inlined in one page. The same
input gives the same bytes (UTF-8, LF, trailing newline).

Timing presets:
  micro    120-300 ms one-shot feedback
  short    0.4-1.2 s one-shot entrance, 60-120 ms stagger, whole entrance under ~1.5 s
  medium   3-6 s seamless loop (mechanism scenes, pulses, packets on a path)
  long     8-20 s storyboard loop of 3-6 beats on one shared clock
  ambient  20-60 s drift or marquee, set by --speed in px/s (default 40)

Examples:
  python forge.py --kind flow --timing long --data pipeline.json --out flow.svg
  python forge.py --kind tiles --data '[{"value": "42", "label": "repos"}]' --out tiles.svg
  python forge.py --kind hero --theme both --accent "#a78bfa" --out hero.svg
  python forge.py --kind loader --variant dots --once --out dots.svg
  python forge.py --kind flow --data "push -> build -> unit, e2e -> deploy" --out ci.svg
  python forge.py --kind timeline --variant vertical --data career.json --out career.svg
  python forge.py --kind calendar --data contributions.json --out calendar.svg
  python forge.py --kind stats --theme both --device both --data stats.json --out stats.svg
  python forge.py --kind breakdown --variant donut --data languages.json --out langs.svg
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import itertools
import json
import math
import re
import sys
import textwrap
from collections.abc import Callable
from dataclasses import astuple, dataclass, field, replace
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.parsers import expat

import sizes
import themes

SVG_NS = "http://www.w3.org/2000/svg"
DEFAULT_ACCENT = themes.DEFAULT_ACCENT
EASE_OUT = "0.22 1 0.36 1"  # entrances: quick start, soft landing
EASE_IN_OUT = "0.45 0 0.25 1"  # line draws, bar growth and sliders: even pace
ELLIPSIS = "…"


class ForgeError(Exception):
    """Bad options or data; the CLI prints the message and exits 2."""


# ---------------------------------------------------------------- timing presets


@dataclass(frozen=True)
class Preset:
    """A timing preset: the range one cycle may take, and how one-shot entrances are paced."""

    name: str
    lo: float  # shortest cycle or entrance, seconds
    hi: float  # longest
    base: float  # what a kind gets when it has no content-driven target
    loop: bool  # loops unless --once
    item: float = 0.0  # one-shot: one item's entrance
    stagger: float = 0.0  # one-shot: delay between items
    total: float = 0.0  # one-shot: cap on the whole entrance

    def fit(self, seconds: float) -> float:
        return round(min(max(seconds, self.lo), self.hi), 3)


PRESETS: dict[str, Preset] = {
    "micro": Preset("micro", 0.12, 0.3, 0.24, False, item=0.18, stagger=0.02, total=0.3),
    "short": Preset("short", 0.4, 1.2, 0.6, False, item=0.45, stagger=0.09, total=1.5),
    "medium": Preset("medium", 3.0, 6.0, 4.8, True),
    "long": Preset("long", 8.0, 20.0, 12.0, True),
    "ambient": Preset("ambient", 20.0, 60.0, 30.0, True),
}
DEFAULT_SPEED = 40.0  # px/s for marquee scroll and ambient drift


@dataclass(frozen=True)
class Clock:
    """One shared timeline. Every animation starts at 0 and places its beats with keyTimes."""

    dur: float
    loop: bool

    @property
    def exit(self) -> float:
        """Fraction of a looping cycle spent fading the finished state out (see veil)."""
        return min(0.08, 0.45 / self.dur)

    def sub(self, target: float) -> Clock:
        """A faster clock that divides this one evenly, so its beats never drift."""
        return Clock(round(self.dur / max(1, round(self.dur / target)), 4), self.loop)

    def timing(self) -> dict[str, str]:
        out = {"dur": f"{num(self.dur, 3)}s"}
        out.update({"repeatCount": "indefinite"} if self.loop else {"fill": "freeze"})
        return out


# ---------------------------------------------------------------- theme tokens


@dataclass(frozen=True)
class Theme:
    name: str
    bg: str  # card background, close to GitHub's page color for the theme
    wash: str  # top-left tint of the card gradient
    card: str  # raised panels and tiles
    ink: str  # headline text
    text: str  # body text
    dim: str  # labels
    border: str  # card outline
    panel: str  # node and track fill
    panel_stroke: str  # node and track outline
    grid: str  # background texture
    ok: str
    warn: str
    muted: str
    shine: float  # peak opacity of the white shine sweep
    mode: str = "dark"  # dark or light: the page the theme is made for
    transparent: bool = False  # paint no background; the page shows through


# Mid grey at low alpha reads on both GitHub themes; used by the transparent kinds.
NEUTRAL = "rgba(127,127,127,0.3)"
TEXT_MIN = themes.TEXT_MIN  # small text, WCAG 1.4.3
MARK_MIN = themes.UI_MIN  # strokes, dots, bars and large text, WCAG 1.4.11
GITHUB_PAGES = (themes.GITHUB_DARK_PAGE, themes.GITHUB_LIGHT_PAGE)
# Kinds that paint no background of their own: as a single file their marks must read on
# both GitHub pages. badge paints its own opaque pill instead.
BARE = frozenset({"loader", "divider"})


def is_dark(theme: Theme) -> bool:
    """The one place that decides between dark and light styling."""
    return theme.mode == "dark"


def composite(color: str, under: str) -> str:
    """color (hex or rgba) painted over the opaque color under, as #rrggbb."""
    fg, bg = themes.parse_color(color), themes.parse_color(under)
    a = fg[3]
    return themes.format_color((*(fg[i] * a + bg[i] * (1 - a) for i in range(3)), 1.0))


def ground(color: str, under: str) -> str:
    """composite() without rounding: what a renderer (and validate_svg) works out in floats,
    so a color tuned against it passes there too. Opaque results stay #rrggbb."""
    fg, bg = themes.parse_color(color), themes.parse_color(under)
    a = fg[3]
    rgb = [round(fg[i] * a + bg[i] * (1 - a), 4) for i in range(3)]
    if all(v.is_integer() for v in rgb):
        return themes.format_color((*rgb, 1.0))
    return "rgb(" + ",".join(f"{v:.4f}".rstrip("0").rstrip(".") for v in rgb) + ")"


def text_grounds(theme: Theme) -> tuple[str, ...]:
    """Opaque colors small text sits on in a framed kind: bg, wash, and the card over each.

    A transparent theme paints neither: its bg is the page it is made for.
    """
    pages = [theme.bg] if theme.transparent else [theme.bg, theme.wash]
    out = [*pages, *(ground(theme.card, p) for p in pages)]
    return tuple(dict.fromkeys(out))


def page_grounds(card: str = "rgba(0,0,0,0)") -> tuple[str, ...]:
    """Both GitHub pages, and card over each."""
    out = [*GITHUB_PAGES, *(ground(card, p) for p in GITHUB_PAGES)]
    return tuple(dict.fromkeys(out))


def mark_grounds(theme: Theme) -> tuple[str, ...]:
    """Where marks must reach 3:1: the text grounds, plus both GitHub pages when transparent."""
    if not theme.transparent:
        return text_grounds(theme)
    return tuple(dict.fromkeys([*text_grounds(theme), *page_grounds(theme.card)]))


@lru_cache(maxsize=8192)
def tune(color: str, text: tuple[str, ...] = (), marks: tuple[str, ...] = ()) -> str:
    """color at the nearest HLS lightness that reaches 4.5:1 on every text ground and 3:1 on
    every mark ground (unchanged when it already does). When no lightness reaches both, the
    text grounds win."""
    needs = [(g, TEXT_MIN) for g in text] + [(g, MARK_MIN) for g in marks]
    try:
        return themes.ensure_contrast_all(color, needs)
    except themes.ThemeError:
        return themes.ensure_contrast_all(color, [(g, TEXT_MIN) for g in text])


def fade(color: str, k: float) -> str:
    """color with its alpha multiplied by k (an opacity attribute folded into the paint)."""
    r, g, b, a = themes.parse_color(color)
    return themes.format_color((r, g, b, a * k))


def tinted(grounds: tuple[str, ...], tints: tuple[str, ...]) -> tuple[str, ...]:
    """Each ground with the tints painted over it in order."""
    out = []
    for base in grounds:
        for tint in tints:
            base = ground(tint, base)
        out.append(base)
    return tuple(dict.fromkeys(out))


def theme_map(theme: Theme) -> dict[str, Any]:
    return {
        "bg": theme.bg,
        "card": theme.card,
        "mode": theme.mode,
        "transparent": theme.transparent,
    }


@lru_cache(maxsize=4096)
def accent_ink(hexcolor: str, theme: Theme, marks: tuple[str, ...] | None = None) -> str:
    """The color as ink: themes.accent_ink (forge's lightness clamp, 3:1 on bg and card), then
    3:1 on every mark ground (default: mark_grounds(theme))."""
    ink = themes.accent_ink(hexcolor, theme_map(theme))
    return tune(ink, marks=mark_grounds(theme) if marks is None else marks)


# forge draws these tokens as small text, so they need 4.5:1, not the 3:1 themes guarantees
TEXT_TOKENS = ("ink", "text", "dim", "muted", "ok", "warn")


def theme_from(spec: dict[str, Any]) -> tuple[Theme, list[str]]:
    """A Theme from a themes.get_theme() dict, with every text token at 4.5:1 where forge
    draws it; returns the theme and the notes (themes' adjustments plus forge's)."""
    base = Theme(
        **{k: spec[k] for k in themes.TOKENS},
        mode=spec["mode"],
        transparent=spec["transparent"],
    )
    notes = [f"{base.name}: {n}" for n in spec.get("notes", [])]
    grounds = text_grounds(base)
    marks = tuple(g for g in mark_grounds(base) if g not in grounds)
    changed = {}
    for token in TEXT_TOKENS:
        old = getattr(base, token)
        # ink and text cannot read on both pages; labels and status colors keep 3:1 there
        new = tune(old, grounds, marks if token not in ("ink", "text") else ())
        if new != old:
            changed[token] = new
            notes.append(f"{base.name}: {token} {old} -> {new} as text, to reach 4.5:1")
    return replace(base, **changed), notes


@lru_cache(maxsize=256)
def load_theme(
    spec: str, accent: str | None = None, mode: str | None = None
) -> tuple[Theme, str, tuple[str, ...]]:
    """(Theme, accent hex, notes) for a theme spec: a preset, dark or light, auto:<hex> or
    #hex, or a palette .json path. accent replaces the theme's own; mode picks its dark or
    light variant."""
    try:
        spec_dict = themes.get_theme(spec, accent=accent, mode=mode)
    except themes.ThemeError as exc:
        raise ForgeError(f"--theme: {exc}") from exc
    theme, notes = theme_from(spec_dict)
    return theme, spec_dict["accent"], tuple(notes)


THEMES: dict[str, Theme] = {name: load_theme(name)[0] for name in ("dark", "light")}


MONO = "'JetBrains Mono','SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace"
SANS = "'Segoe UI',Inter,-apple-system,BlinkMacSystemFont,Helvetica,Arial,sans-serif"
FONT_PRESETS = {
    "sans": SANS,
    "mono": MONO,
    "serif": "Georgia,'Times New Roman',Times,serif",
    "system": "system-ui,-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif",
}
FONT_STACK = re.compile(r"[A-Za-z0-9 ,'\"._-]{1,200}")
HEX = re.compile(r"#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})")


@dataclass(frozen=True)
class Palette:
    ink: str  # accent for strokes and marks: 3:1 on everything it is drawn on
    deep: str  # darker shade for fills and rails
    text: str = ""  # accent as small text: 4.5:1 on bg, wash and card


def parse_color(value: object, what: str = "--accent") -> str:
    """Return #rrggbb (lowercase) for #rgb or #rrggbb input, else raise ForgeError."""
    m = HEX.fullmatch(str(value).strip())
    if not m:
        raise ForgeError(f"{what} must be a hex color like #60a5fa or #6af, got {value!r}")
    h = m.group(1).lower()
    return "#" + (h if len(h) == 6 else "".join(ch * 2 for ch in h))


def _hls(hexcolor: str) -> tuple[float, float, float]:
    return themes.hls(themes.parse_color(hexcolor))


def _hex(h: float, light: float, sat: float) -> str:
    return themes.format_color(themes.from_hls(h, light, sat))


def palette(accent: str, theme: Theme, text: tuple[str, ...], marks: tuple[str, ...]) -> Palette:
    """The accent as marks (3:1 on the mark grounds) and as small text (4.5:1 on the text
    grounds, keeping 3:1 on the marks), plus a deeper shade for fills."""
    h, light, sat = _hls(accent)
    ink = accent_ink(accent, theme, marks)
    return Palette(ink=ink, deep=_hex(h, light - 0.15, sat * 0.9), text=tune(ink, text, marks))


alpha = themes.rgba  # a hex color at alpha a, as rgba(r,g,b,a)
mix = themes.mix  # the solid #rrggbb t of the way from hex color a to hex color b


# ---------------------------------------------------------------- text measurement

# Average advance per character as a fraction of the font size for the default stacks
# (Segoe UI / Inter / Helvetica for sans, JetBrains Mono / Consolas / Menlo for mono),
# rounded up so estimates run a little wide and text never spills out of its box.
# Px per character before letter-spacing, at common sizes:
#   mono  8.5 px -> 5.3   9 px -> 5.6   11 px -> 6.8   13 px -> 8.1
#   sans  12 px -> 6.7   18 px -> 10.1
#   bold  26 px -> 15.6  (sans 800, digits and mixed case)
#   caps  10 px -> 7.0   (sans uppercase)
# The mono class adds MONO_LS px of letter-spacing per character on top.
EM = {"mono": 0.62, "sans": 0.56, "bold": 0.6, "caps": 0.7}
MONO_LS = 1.2


def text_width(text: str, size: float, face: str = "sans", spacing: float = 0.0) -> float:
    return len(text) * (size * EM[face] + spacing)


def fit(text: str, max_w: float, size: float, face: str = "sans", spacing: float = 0.0) -> str:
    """Return text, cut with an ellipsis when its estimated width passes max_w."""
    if text_width(text, size, face, spacing) <= max_w:
        return text
    per = size * EM[face] + spacing
    keep = max(int(max_w / per) - 1, 1)
    return text[:keep].rstrip() + ELLIPSIS


def shrink(
    text: str, max_w: float, size: float, face: str, floor: float, spacing: float = 0.0
) -> tuple[str, float]:
    """Step the font size down to floor until text fits, then truncate what still does not."""
    while size > floor and text_width(text, size, face, spacing) > max_w:
        size -= 1
    return fit(text, max_w, size, face, spacing), size


def snug(text: str, max_w: float, size: float, face: str = "sans", spacing: float = 0.0) -> str:
    """fit(), or "" when not even one character and the ellipsis fit in max_w."""
    if text_width(text, size, face, spacing) <= max_w:
        return text
    if max_w < 2 * (size * EM[face] + spacing):
        return ""
    return fit(text, max_w, size, face, spacing)


def wrap(
    text: str,
    max_w: float,
    size: float,
    face: str = "sans",
    spacing: float = 0.0,
    lines: int = 3,
) -> list[str]:
    """Greedy word wrap into at most `lines` lines that each fit max_w.

    A word wider than a line is cut with an ellipsis; text left over after the last line
    ends that line with an ellipsis; a lone last word pulls the previous word down when
    both fit, so a paragraph never ends on a widow.
    """
    out: list[list[str]] = [[]]
    for word in text.split():
        trial = " ".join([*out[-1], word])
        if out[-1] and text_width(trial, size, face, spacing) > max_w:
            out.append([])
        out[-1].append(word)
    rows = [" ".join(row) for row in out if row]
    if len(rows) > lines:  # the rest spans two lines or more, so fit() ends it with an ellipsis
        rows = [*rows[: lines - 1], fit(" ".join(rows[lines - 1 :]), max_w, size, face, spacing)]
    elif len(out) > 1 and len(out[-1]) == 1 and len(out[-2]) > 2:
        moved = " ".join([out[-2][-1], out[-1][0]])
        if text_width(moved, size, face, spacing) <= max_w:
            rows[-2:] = [" ".join(out[-2][:-1]), moved]
    return [fit(row, max_w, size, face, spacing) for row in rows]


# ---------------------------------------------------------------- layout at any size

FONT_FLOOR = 7.0  # px; smaller text stops reading on a phone
# Phone layouts. A desktop README card (840 px) shows at about 0.37x in a phone's 308 px
# README column, so every label turns to texture. A phone layout is drawn 320 px wide with
# text at PHONE_TEXT or more, and a <picture> swaps in the desktop card from DESKTOP_MIN px.
# The default is GitHub's: its README column is 383 to 626 px wide from a 768 px to a
# 1011 px window, where a desktop card would still shrink to 0.46-0.75x. Other pages pass
# their own with --breakpoint.
PHONE_W = 320
PHONE_TEXT = 10.5
DESKTOP_MIN = 1012
DESKTOP_MEDIA = f"(min-width: {DESKTOP_MIN}px)"
DEVICES = ("desktop", "phone")
MIN_EDGE = 8  # px for --width and --height; a divider or a bar loader is thinner than a canvas
FLOW_MIN_NODE = 44  # px; a narrower flow node cannot hold even a three-letter label
BAR_ROW_MIN = 18.0  # px; a bars row needs its 9 px label plus the 6 px track


def clamp(value: float, lo: float, hi: float) -> float:
    return min(max(value, lo), hi)


def scaled(size: float, s: float, floor: float = FONT_FLOOR) -> float:
    """A font size or stroke at layout scale s: never under floor (or under the base size when
    that is smaller), never over three times the base."""
    return round(clamp(size * s, min(floor, size), size * 3), 2)


def layout_scale(w: float, base_w: float, h: float | None, need: Callable[[float], float]) -> float:
    """Scale for a kind designed base_w wide: follow the width, then shrink until the content
    height need(s) fits a fixed --height."""
    s = clamp(w / base_w, 0.5, 3.0)
    if h is not None:
        for _ in range(4):
            got = need(s)
            if got <= h + 0.01:
                break
            s = max(0.2, s * h / got)
    return s


# Control characters XML 1.0 forbids are dropped; dashes from U+2012 to U+2015 become "-".
_CLEAN: dict[int, str | None] = {cp: None for cp in (*range(9), 11, 12, *range(14, 32))}
_CLEAN.update({0xFFFE: None, 0xFFFF: None, 9: " ", 10: " ", 13: " "})
_CLEAN.update(dict.fromkeys(range(0x2012, 0x2016), "-"))


def clean(text: str) -> str:
    out = "".join(ch for ch in text.translate(_CLEAN) if not 0xD800 <= ord(ch) <= 0xDFFF)
    return re.sub(r" {2,}", " ", out)


# ---------------------------------------------------------------- svg builder


def num(value: float, places: int = 2) -> str:
    """Fixed-precision number without trailing zeros, so output bytes are stable."""
    text = f"{value:.{places}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def esc(text: object) -> str:
    """Escape text content; every interpolated string goes through here or el()."""
    return html.escape(clean(str(text)), quote=True)


def el(name: str, *children: str, **attrs: object) -> str:
    """One element. Keyword names map class_ -> class and font_size -> font-size."""
    head = [name]
    for key, value in attrs.items():
        if value is None:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = num(value)
        head.append(f'{key.rstrip("_").replace("_", "-")}="{html.escape(str(value), quote=True)}"')
    tag = " ".join(head)
    return f"<{tag}>{''.join(children)}</{name}>" if children else f"<{tag}/>"


def fmt(value: object) -> str:
    if isinstance(value, tuple):
        return " ".join(fmt(v) for v in value)
    if isinstance(value, (int, float)):
        return num(value, 3)
    return str(value)


def keyed(frames: list[tuple[float, object]], clock: Clock) -> tuple[str, str]:
    """keyTimes and values for (cycle fraction, value) frames.

    On a looping clock, a timeline that ends away from where it started is sent home in
    the last third of the exit window, while veil() keeps the layer hidden. A final frame
    placed at 1.0 opts out: the value then jumps back as the next cycle begins.
    """
    pts: list[tuple[float, str]] = []
    for t, v in frames:
        point = (round(min(max(float(t), 0.0), 1.0), 4), fmt(v))
        if pts and point[0] < pts[-1][0]:
            point = (pts[-1][0], point[1])
        if not pts or point != pts[-1]:
            pts.append(point)
    if pts[0][0] > 0:
        pts.insert(0, (0.0, pts[0][1]))
    first, (end, last) = pts[0][1], pts[-1]
    if clock.loop and last != first and end < 1:
        home = round(max(end, 1 - clock.exit / 3), 4)
        if home > end:
            pts.append((home, last))
        pts.append((1.0, first))
    elif end < 1:
        pts.append((1.0, last))
    return ";".join(num(t, 4) for t, _ in pts), ";".join(v for _, v in pts)


def _mode(times: str, ease: bool | str, discrete: bool) -> dict[str, str]:
    if discrete:
        return {"calcMode": "discrete"}
    if ease:
        curve = ease if isinstance(ease, str) else EASE_OUT
        return {"calcMode": "spline", "keySplines": ";".join([curve] * times.count(";"))}
    return {}


def animate(
    attr: str,
    frames: list[tuple[float, object]],
    clock: Clock,
    *,
    ease: bool | str = False,
    discrete: bool = False,
) -> str:
    times, values = keyed(frames, clock)
    return el(
        "animate",
        attributeName=attr,
        values=values,
        keyTimes=times,
        **_mode(times, ease, discrete),
        **clock.timing(),
    )


def move(
    kind: str,
    frames: list[tuple[float, object]],
    clock: Clock,
    *,
    ease: bool | str = False,
    additive: str | None = None,
) -> str:
    """animateTransform of the given type (translate, scale, rotate) over the clock."""
    times, values = keyed(frames, clock)
    return el(
        "animateTransform",
        attributeName="transform",
        type=kind,
        values=values,
        keyTimes=times,
        additive=additive,
        **_mode(times, ease, False),
        **clock.timing(),
    )


def ride(path: str, a: float, b: float, clock: Clock) -> str:
    """animateMotion carrying its parent along path between cycle fractions a and b."""
    return el(
        "animateMotion",
        path=path,
        keyPoints="0;0;1;1",
        keyTimes=f"0;{num(a, 4)};{num(b, 4)};1",
        calcMode="linear",
        **clock.timing(),
    )


def window(a: float, b: float, ramp: float) -> list[tuple[float, object]]:
    """Opacity frames: hidden, visible from a to b with ramp-long fades, hidden again."""
    return [(0, 0), (a, 0), (a + ramp, 1), (b - ramp, 1), (b, 0)]


def rise(clock: Clock, begin: float, dur: float, dy: float = 10.0) -> str:
    """Fade in while sliding up dy px, from begin for dur seconds."""
    a, b = begin / clock.dur, (begin + dur) / clock.dur
    return animate("opacity", [(0, 0), (a, 0), (b, 1)], clock, ease=True) + move(
        "translate", [(0, (0, dy)), (a, (0, dy)), (b, (0, 0))], clock, ease=True
    )


def veil(clock: Clock) -> str:
    """Fade a built-up layer out at the end of each loop so its reset is never seen."""
    if not clock.loop:
        return ""
    e = clock.exit
    return el(
        "animate",
        attributeName="opacity",
        values="1;1;0;0",
        keyTimes=f"0;{num(1 - e, 4)};{num(1 - e / 3, 4)};1",
        **clock.timing(),
    )


# ---------------------------------------------------------------- render context


@dataclass
class Art:
    """What a kind returns: canvas size, accessible text and markup."""

    width: float
    height: float
    title: str
    desc: str
    body: list[str] = field(default_factory=list)
    defs: list[str] = field(default_factory=list)
    css: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Ctx:
    kind: str
    theme: Theme
    pal: Palette
    preset: Preset
    loop: bool
    speed: float
    width: float | None
    height: float | None
    title: str | None
    desc: str | None
    data: Any
    variant: str | None
    prefix: str
    sans: str
    reduced: str
    text_on: tuple[str, ...] = ()  # opaque colors small text sits on (see text_grounds)
    marks_on: tuple[str, ...] = ()  # opaque colors marks must reach 3:1 on
    phone: bool = False  # a phone layout: PHONE_W wide, text at PHONE_TEXT or more

    def fs(self, size: float) -> float:
        """A font size, raised to PHONE_TEXT on a phone layout."""
        return max(size, PHONE_TEXT) if self.phone else size

    def id(self, name: str) -> str:
        return f"{self.prefix}{name}"

    def url(self, name: str) -> str:
        return f"url(#{self.prefix}{name})"

    def cls(self, name: str) -> str:
        return f"{self.prefix}{name}"

    @property
    def one_shot(self) -> bool:
        return not self.preset.loop

    def cycle(self, target: float, distance: float | None = None) -> Clock:
        """Loop clock: target seconds fitted to the preset, or distance / speed for ambient."""
        p = self.preset
        if p.name == "ambient":
            return Clock(p.fit(distance / self.speed if distance else p.base), self.loop)
        return Clock((p if p.loop else PRESETS["medium"]).fit(target), self.loop)

    def entrance(self, n: int, item: float | None = None) -> tuple[Clock, list[float], float]:
        """Clock, begin times and duration for n staggered one-shot entrances."""
        p = self.preset if self.one_shot else PRESETS["short"]
        dur = min(p.item if item is None else item, p.total)
        start = 0.1 if p.name == "short" else 0.0
        stagger = p.stagger
        if n > 1:
            stagger = min(stagger, max(0.0, (p.total - start - dur) / (n - 1)))
        total = round(start + dur + stagger * (n - 1), 3)
        clock = (
            Clock(PRESETS["medium"].fit(total + 2.4), True) if self.loop else Clock(total, False)
        )
        return clock, [round(start + i * stagger, 3) for i in range(n)], dur

    def tone(self, name: object) -> str:
        """A tone (accent, ok, warn, muted or a hex) as a mark color: 3:1 where it is drawn."""
        if name in (None, "", "accent"):
            return self.pal.ink
        if name in ("ok", "warn", "muted"):
            return tune(getattr(self.theme, str(name)), marks=self.marks_on)
        return accent_ink(parse_color(name, "tone"), self.theme, self.marks_on)

    def legible(self, color: str, *tints: str) -> str:
        """color as small text over the given tints (painted in order on each text ground):
        the nearest lightness that reaches 4.5:1 on all of them."""
        return tune(color, tinted(self.text_on, tints))

    def mark(self, color: str, *tints: str) -> str:
        """color as a mark over the given tints on each mark ground: 3:1 on all of them."""
        return tune(color, marks=tinted(self.marks_on, tints))


def spec_of(c: Ctx, list_key: str) -> dict[str, Any]:
    """The kind's data as a dict; a bare JSON list becomes {list_key: list}."""
    raw = SAMPLES[c.kind] if c.data is None else c.data
    if isinstance(raw, list):
        return {list_key: raw}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        return {list_key: [raw]}
    raise ForgeError(f"--data for {c.kind} must be a JSON object or list")


def need_list(value: object, what: str, limit: int, least: int = 1) -> list[Any]:
    if not isinstance(value, list) or len(value) < least:
        raise ForgeError(f"{what} must be a JSON list with at least {least} item(s)")
    if len(value) > limit:
        raise ForgeError(f"{what} takes at most {limit} items, got {len(value)}")
    return value


def text_of(value: object, what: str, limit: int = 160) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ForgeError(f"{what} must be text, got {value!r}")
    return clean(str(value)).strip()[:limit]


def number_of(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ForgeError(f"{what} must be a finite number, got {value!r}")
    return float(value)


def frame(c: Ctx, art: Art, *, rx: float = 14, solid: bool = False) -> None:
    """Card background: theme gradient (or solid bg) with a hairline border; a transparent
    theme draws the border only."""
    fill = "none" if c.theme.transparent else c.theme.bg
    if not solid and not c.theme.transparent:
        art.defs.append(
            el(
                "linearGradient",
                el("stop", offset=0, stop_color=c.theme.wash),
                el("stop", offset=0.6, stop_color=c.theme.bg),
                id=c.id("bg"),
                x1=0,
                y1=0,
                x2=0.6,
                y2=1,
            )
        )
        fill = c.url("bg")
    art.body.append(
        el(
            "rect",
            x=0.5,
            y=0.5,
            width=art.width - 1,
            height=art.height - 1,
            rx=rx,
            fill=fill,
            stroke=c.theme.border,
        )
    )


def heading(c: Ctx, art: Art, text: str, x: float = 20, y: float = 28, size: float = 10) -> None:
    size = c.fs(size)
    label = fit(text.upper(), art.width - 2 * x, size, "mono", MONO_LS)
    art.body.append(
        el("text", esc(label), class_=c.cls("m"), x=x, y=y, fill=c.pal.text, font_size=size)
    )


def mono(c: Ctx, text: str, x: float, y: float, fill: str, size: float, **extra: object) -> str:
    return el("text", esc(text), class_=c.cls("m"), x=x, y=y, fill=fill, font_size=size, **extra)


def sans(
    c: Ctx, text: str, x: float, y: float, fill: str, size: float, cls: str = "s", **extra: object
) -> str:
    return el("text", esc(text), class_=c.cls(cls), x=x, y=y, fill=fill, font_size=size, **extra)


def paced(
    c: Ctx,
    n: int,
    distance: float,
    *,
    item: float | None = None,
    share: float = 0.1,
    cap: float = 0.9,
) -> tuple[Clock, list[float], float]:
    """Clock, begin times and duration for n staggered entrances on any preset.

    One-shot presets use entrance(). Loop presets build up in the first third of one cycle
    (each item takes share of it, at most cap seconds), hold, then veil() fades the layer.
    """
    if c.one_shot:
        return c.entrance(n, item)
    clock = c.cycle(c.preset.base, distance=distance)
    step = min(0.06, 0.3 / max(n - 1, 1))
    begins = [round((0.04 + i * step) * clock.dur, 3) for i in range(n)]
    return clock, begins, round(min(share * clock.dur, cap), 3)


def regular(c: Ctx, art: Art) -> None:
    """Add the regular-weight sans class (cls "r") for secondary lines."""
    art.css.append(f".{c.cls('r')}{{font-family:{c.sans};font-weight:400}}")


# ---------------------------------------------------------------- glyphs


def _ring(cx: float, cy: float, r: float) -> str:
    """A circle as a path, so a glyph is one path."""
    arc = f"a{num(r)} {num(r)} 0 1 0"
    return f"M{num(cx - r)} {num(cy)}{arc} {num(2 * r)} 0{arc} {num(-2 * r)} 0"


# Small line icons in a 16 by 16 box, drawn for this generator: (stroked path, filled path).
# Stroke width is GLYPH_STROKE box units, so a 16 px glyph has a 1.5 px line.
GLYPHS: dict[str, tuple[str, str]] = {
    "star": ("", "M8 1.4l1.95 4.2 4.55.5-3.4 3.1 1 4.5L8 11.4l-4.1 2.3 1-4.5-3.4-3.1 4.55-.5z"),
    "fork": (
        _ring(4, 3.2, 1.6)
        + _ring(12, 3.2, 1.6)
        + _ring(8, 12.8, 1.6)
        + "M4 4.8V6a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2V4.8M8 8v3.2",
        "",
    ),
    "commit": (_ring(8, 8, 2.6) + "M1 8h4.4M10.6 8H15", ""),
    "pull": (
        _ring(4, 3.2, 1.6)
        + _ring(4, 12.8, 1.6)
        + _ring(12, 12.8, 1.6)
        + "M4 4.8v6.4M12 11.2V6.2a2 2 0 0 0-2-2H7.4M9 2.6 7.4 4.2 9 5.8",
        "",
    ),
    "issue": (_ring(8, 8, 6), _ring(8, 8, 1.3)),
    "flame": (
        "M8 14.8c-2.9 0-4.9-2.1-4.9-4.9 0-2.6 1.8-4 2.6-6.4.5 1.6 1.4 2.4 2.3 2.6C8.3 4 8.5 2.6 "
        "9.3 1.2c1.4 2 3.6 4.4 3.6 8 0 3.4-2 5.6-4.9 5.6z",
        "",
    ),
    "check": ("M3 8.6l3.2 3.2L13 4.8", ""),
    "clock": (_ring(8, 8, 6) + "M8 4.4V8l2.6 1.6", ""),
    "eye": ("M1.4 8S4 3.6 8 3.6 14.6 8 14.6 8 12 12.4 8 12.4 1.4 8 1.4 8z" + _ring(8, 8, 2), ""),
    "code": ("M5.6 4 1.6 8l4 4M10.4 4l4 4-4 4", ""),
    "repo": (
        "M3 2.4h9.6v10.4H4.4A1.4 1.4 0 0 0 3 14.2zM3 14.2v-11.8M5.4 12.8v2.8l1.3-.9 1.3.9v-2.8",
        "",
    ),
    "calendar": ("M2.4 3.6h11.2v10H2.4zM2.4 6.6h11.2M5.4 2v3M10.6 2v3", ""),
    "trophy": (
        "M4.6 2.2h6.8v4a3.4 3.4 0 0 1-6.8 0zM4.6 3.6H2.4a2.2 2.2 0 0 0 2.4 2.6M11.4 3.6h2.2"
        "a2.2 2.2 0 0 1-2.4 2.6M8 9.6v2.4M5.2 14h5.6M6 12h4v2H6z",
        "",
    ),
    "heart": (
        "M8 13.6S1.8 9.8 1.8 5.6A3.2 3.2 0 0 1 8 4.2a3.2 3.2 0 0 1 6.2 1.4c0 4.2-6.2 8-6.2 8z",
        "",
    ),
    "bolt": ("", "M9.2 1.2 3 9h4.2L6.6 14.8 13 7H8.8z"),
}
GLYPH_STROKE = 1.5


def glyph(name: str, x: float, y: float, size: float, color: str) -> str:
    """Glyph `name` drawn size px square with its top-left corner at (x, y), in color."""
    stroked, filled = GLYPHS[name]
    k = size / 16
    parts = []
    if stroked:
        parts.append(
            el(
                "path",
                d=stroked,
                fill="none",
                stroke=color,
                stroke_width=GLYPH_STROKE,
                stroke_linecap="round",
                stroke_linejoin="round",
            )
        )
    if filled:
        parts.append(el("path", d=filled, fill=color))
    return el("g", *parts, transform=f"translate({num(x)} {num(y)}) scale({num(k, 4)})")


# ---------------------------------------------------------------- kinds


def kind_tiles(c: Ctx) -> Art:
    """Stat tiles in a grid: staggered entrance one-shot, or a spotlight cycling the tiles."""
    spec = spec_of(c, "items")
    items = []
    for i, raw in enumerate(need_list(spec.get("items"), "tiles items", 16)):
        if not isinstance(raw, dict):
            raise ForgeError(f"tiles item {i} must be an object with value and label")
        items.append(
            {
                "value": text_of(raw.get("value", ""), f"tiles item {i} value", 24),
                "label": text_of(raw.get("label", ""), f"tiles item {i} label", 60),
                "tone": raw.get("tone"),
            }
        )
    desc = "; ".join(f"{t['value']} {t['label']}" for t in items)
    n = len(items)
    cols = int(number_of(spec.get("cols", min(n, 4)), "tiles cols"))
    if not 1 <= cols <= 8:
        raise ForgeError("tiles cols must be between 1 and 8")
    title = c.title or (text_of(spec["title"], "tiles title") if spec.get("title") else "")
    w = c.width or 840
    pad, gap = 16, 12
    more = 0  # tiles left off a phone layout, counted on a "+N more" line
    label_lines: list[list[str]] = []
    if c.phone:
        # Two columns, values in full at 18 px bold or more: one column when a value needs
        # more room than half the card. Past 8 tiles the rest goes to the "+N more" line.
        pad, gap = 14, 10
        more, items = max(0, n - 8), items[:8]
        n = len(items)
        cols = min(cols, 2, n)
        half = (w - 2 * pad - gap) / 2 - 32
        if cols == 2 and any(text_width(t["value"], 18, "bold") > half for t in items):
            cols = 1
    rows = math.ceil(n / cols)
    top = pad + (28 if title else 0)
    tw = (w - 2 * pad - (cols - 1) * gap) / cols
    if c.phone:
        label_lines = [
            wrap(t["label"].upper(), tw - 32, c.fs(8.5), "mono", MONO_LS, lines=2) or [""]
            for t in items
        ]
        natural = 80.0 + 13 * (max(len(lines) for lines in label_lines) - 1)
        more_h = 22 if more else 0
        need = top + rows * natural + (rows - 1) * gap + more_h + pad
        th = natural + max(0.0, (c.height or 0) - need) / rows
        h = max(c.height or 0, need)
    else:
        th = (
            80.0
            if c.height is None
            else max(48.0, (c.height - top - pad - (rows - 1) * gap) / rows)
        )
        h = c.height or top + rows * th + (rows - 1) * gap + pad
    art = Art(w, h, title or "Stat tiles", desc)
    frame(c, art)
    if title:
        heading(c, art, title, x=pad + 4, y=pad + 14)
    if c.one_shot:
        clock, begins, item = c.entrance(n + (1 if more else 0))
    else:
        clock, begins, item = c.cycle(c.preset.base, distance=w), [], 0.0
    layer = []
    for i, t in enumerate(items):
        x = pad + (i % cols) * (tw + gap)
        y = top + (i // cols) * (th + gap)
        color = c.tone(t["tone"])
        lit = () if c.one_shot else (alpha(color, 0.06),)  # the spotlight passes over the text
        value_ink = c.legible(c.theme.ink, c.theme.card, *lit)
        label_ink = c.legible(c.theme.dim, c.theme.card, *lit)
        if c.phone:
            lines = label_lines[i]
            off = y + (th - 80.0 - 13 * (len(lines) - 1)) / 2  # the block centered in the tile
            value, size = shrink(t["value"], tw - 32, 26.0, "bold", 18)
            marks = [
                el("rect", x=x, y=off + 17.6, width=3, height=27.2, rx=1.5, fill=color),
                el(
                    "text",
                    esc(value),
                    class_=c.cls("b"),
                    x=x + 18,
                    y=off + 42.4,
                    fill=value_ink,
                    font_size=size,
                ),
                *(
                    mono(c, line, x + 18, off + 64 + 13 * k, label_ink, c.fs(8.5))
                    for k, line in enumerate(lines)
                ),
            ]
        else:
            value, size = shrink(t["value"], tw - 32, min(26.0, th * 0.34), "bold", 13)
            label = fit(t["label"].upper(), tw - 32, 8.5, "mono", MONO_LS)
            marks = [
                el("rect", x=x, y=y + th * 0.22, width=3, height=th * 0.34, rx=1.5, fill=color),
                el(
                    "text",
                    esc(value),
                    class_=c.cls("b"),
                    x=x + 18,
                    y=y + th * 0.53,
                    fill=value_ink,
                    font_size=size,
                ),
                mono(c, label, x + 18, y + th * 0.8, label_ink, 8.5),
            ]
        inner = [
            el(
                "rect",
                x=x,
                y=y,
                width=tw,
                height=th,
                rx=12,
                fill=c.theme.card,
                stroke=c.theme.border,
            ),
            *marks,
        ]
        if c.one_shot:
            layer.append(el("g", rise(clock, begins[i], item), *inner))
            continue
        layer.extend(inner)
        a, b = i / n, (i + 1) / n
        ramp = min((b - a) / 3, 0.35 / clock.dur)
        layer.append(
            el(
                "rect",
                animate("opacity", window(a, b, ramp), clock),
                x=x + 0.5,
                y=y + 0.5,
                width=tw - 1,
                height=th - 1,
                rx=11.5,
                fill=alpha(color, 0.06),
                stroke=color,
                stroke_width=1.2,
                opacity=0,
            )
        )
    if more:
        y = top + rows * th + (rows - 1) * gap + 17
        line = mono(c, f"+{more} MORE", pad + 4, y, c.legible(c.theme.dim), c.fs(8.5))
        layer.append(el("g", rise(clock, begins[-1], item), line) if c.one_shot else line)
    art.body.append(el("g", veil(clock) if c.one_shot else "", *layer))
    return art


def rotating(c: Ctx, lines: list[str], clock: Clock, **attrs: object) -> list[str]:
    """Lines taking turns on one clock; on a one-shot clock the last line stays.

    Static renderers see one line: the first when looping, the last when played once.
    """
    n = len(lines)
    if n == 1:
        return [el("text", esc(lines[0]), **attrs)]
    out = []
    ramp = min(0.04, 1 / (4 * n))
    poster = 0 if clock.loop else n - 1
    for i, text in enumerate(lines):
        a, b = i / n, (i + 1) / n
        frames: list[tuple[float, object]] = [(a, 0), (a + ramp, 1)]
        if clock.loop or i < n - 1:
            frames += [(b - ramp, 1), (b, 0)]
        hidden = None if i == poster else 0
        out.append(
            el("text", esc(text), animate("opacity", frames, clock), **attrs, opacity=hidden)
        )
    return out


def kind_hero(c: Ctx) -> Art:
    """Title, rotating taglines, a status pill and a node constellation with packets."""
    spec = spec_of(c, "taglines")
    title = c.title or text_of(spec.get("title", "Hello"), "hero title", 60)
    kicker = text_of(spec.get("kicker", ""), "hero kicker", 40)
    taglines = [text_of(t, "hero tagline", 90) for t in spec.get("taglines", [])][:6]
    status = text_of(spec.get("status", ""), "hero status", 40)
    meta = text_of(spec.get("meta", ""), "hero meta", 40)
    nodes = [text_of(t, "hero node", 8) for t in spec.get("nodes", [])][:8]
    w = c.width or 840
    h = c.height or 250
    show_nodes = len(nodes) >= 2 and w >= 560 and not c.phone
    left = w * 0.6 if show_nodes else w - 80
    if c.phone:
        # One column: kicker, the title (shrunk, then wrapped), taglines wrapped to two lines,
        # the status pill and the meta line on rows of their own. No constellation: its node
        # labels would be texture at this width. spots holds baselines (pill: its top).
        x0, room = 24, w - 48
        if text_width(title, 22, "bold") <= room:
            name, size_title = shrink(title, room, 40.0, "bold", 22)
            title_lines = [name]
        else:  # the largest size that holds it whole on two lines, else three at 22 px
            size_title, title_lines = 22.0, wrap(title, room, 22, "bold", lines=3)
            for size in range(40, 21, -1):
                lines = wrap(title, room, size, "bold", lines=2)
                if " ".join(lines) == title:
                    size_title, title_lines = float(size), lines
                    break
        tag_lines = [wrap(t, room, 15, "sans", lines=2) or [""] for t in taglines]
        meta_lines = wrap(meta.upper(), room, c.fs(10), "mono", MONO_LS, lines=2)
        spots: dict[str, list[float]] = {}
        y = 26.0  # ink bottom of the blocks placed so far
        if kicker:
            spots["kicker"] = [y + 8]
            y += 24
        spots["title"] = [y + size_title * (0.72 + 1.1 * k) for k in range(len(title_lines))]
        y = spots["title"][-1] + size_title * 0.2
        if tag_lines:  # played once, only the first tagline is shown
            rows = len(tag_lines[0]) if c.one_shot else max(map(len, tag_lines))
            spots["tag"] = [y + 23 + 20 * k for k in range(rows)]
            y = spots["tag"][-1] + 4
        if status:
            spots["pill"] = [y + 16]
            y += 44
        if meta_lines:
            spots["meta"] = [y + 22 + 15 * k for k in range(len(meta_lines))]
            y = spots["meta"][-1] + 2
        need = math.ceil(y + 24)
        h = max(c.height or 0, need)
        lift = (h - need) / 2  # a taller --height centers the stack
        spots = {k: [v + lift for v in vs] for k, vs in spots.items()}
    desc = ". ".join(x for x in (kicker, title, *taglines, status, meta) if x)
    art = Art(w, h, title, desc)
    p = c.theme
    art.defs += [
        el(
            "pattern",
            el("path", d="M24 0H0V24", fill="none", stroke=p.grid, stroke_width=1),
            id=c.id("grid"),
            width=24,
            height=24,
            patternUnits="userSpaceOnUse",
        ),
        el(
            "linearGradient",
            el("stop", offset=0, stop_color=c.pal.ink, stop_opacity=0),
            el("stop", offset=0.5, stop_color=c.pal.ink, stop_opacity=0.1),
            el("stop", offset=1, stop_color=c.pal.ink, stop_opacity=0),
            id=c.id("scan"),
            x1=0,
            x2=1,
        ),
        el("clipPath", el("rect", x=1, y=1, width=w - 2, height=h - 2, rx=18), id=c.id("card")),
    ]
    frame(c, art, rx=18)
    one = c.one_shot
    clock = c.cycle(max(len(taglines), 1) * 3.0, distance=w * 1.5)
    backdrop = [el("rect", width=w, height=h, fill=c.url("grid"))]
    if not one:
        scan = clock.sub(7.0)
        backdrop.append(
            el(
                "rect",
                move("translate", [(0, (0, 0)), (1, (w + 400, 0))], scan),
                x=-200,
                y=0,
                width=200,
                height=h,
                fill=c.url("scan"),
            )
        )
    art.body.append(el("g", *backdrop, clip_path=c.url("card")))

    parts: list[list[str]] = []
    if c.phone:
        if kicker:
            label = fit(kicker.upper(), room, c.fs(11), "mono", 2)
            parts.append([mono(c, label, x0, spots["kicker"][0], c.pal.text, c.fs(11))])
        parts.append(
            [
                el(
                    "text",
                    esc(line),
                    class_=c.cls("b"),
                    x=x0 - 2,
                    y=y,
                    fill=p.ink,
                    font_size=size_title,
                    letter_spacing=-1,
                )
                for line, y in zip(title_lines, spots["title"], strict=True)
            ]
        )
        if tag_lines:
            tag_attrs = {"class_": c.cls("s"), "x": x0, "fill": p.text, "font_size": 15}
            tags = []
            for k, y in enumerate(spots["tag"]):
                # each row takes turns on the shared clock, so a tagline's two lines move
                # together; a one-line tagline leaves its second row empty
                row = [lines[k] if k < len(lines) else "" for lines in tag_lines]
                if one:
                    tags.append(el("text", esc(row[0]), **tag_attrs, y=y))
                else:
                    tags += rotating(c, row, clock, **tag_attrs, y=y)
            parts.append(tags)
    else:
        s = h / 250
        x0 = 44
        size_title = min(58.0, h * 0.23)
        name, size_title = shrink(title, left - x0 - 12, size_title, "bold", 22)
        if kicker:
            parts.append(
                [mono(c, fit(kicker.upper(), left - x0, 11, "mono", 2), x0, 62 * s, c.pal.text, 11)]
            )
        parts.append(
            [
                el(
                    "text",
                    esc(name),
                    class_=c.cls("b"),
                    x=x0 - 4,
                    y=118 * s,
                    fill=p.ink,
                    font_size=size_title,
                    letter_spacing=-1,
                )
            ]
        )
        tag_attrs = {"class_": c.cls("s"), "x": x0, "y": 152 * s, "fill": p.text, "font_size": 18}
        fitted = [fit(t, left - x0 - 8, 18, "sans") for t in taglines]
        if fitted:
            if one:
                parts.append([el("text", esc(fitted[0]), **tag_attrs)])
            else:
                parts.append(rotating(c, fitted, clock, **tag_attrs))
    if status:
        size = c.fs(10)
        if c.phone:
            pill_y = spots["pill"][0]
            dot_y = pill_y + 14
            label = fit(status.upper(), room - 46, size, "mono", MONO_LS)
            pill_w = text_width(label, size, "mono", MONO_LS) + 46
        else:
            pill_y, label = 176 * s, status.upper()
            dot_y = pill_y + 14  # the pill stays 28 tall at any canvas height
            pill_w = text_width(label, 10, "mono", 1.0) + 46
        pulse = not one
        dot = el("circle", cx=x0 + 18, cy=dot_y, r=4, fill=p.ok)
        if pulse:
            dot = el(
                "circle",
                animate("opacity", [(0, 1), (0.5, 0.35), (1, 1)], clock.sub(1.8)),
                cx=x0 + 18,
                cy=dot_y,
                r=4,
                fill=p.ok,
            )
        pill = [
            el(
                "rect",
                x=x0,
                y=pill_y,
                width=pill_w,
                height=28,
                rx=14,
                fill=alpha(p.ok, 0.08),
                stroke=alpha(p.ok, 0.35),
            ),
            dot,
            mono(
                c,
                label,
                x0 + 30,
                pill_y + 18,
                c.legible(p.ok, alpha(p.ok, 0.08)),
                size,
                letter_spacing=1,
            ),
        ]
        if meta and not c.phone:
            meta_x = x0 + pill_w + 16
            room = left - meta_x
            pill.append(
                mono(c, fit(meta.upper(), room, 10, "mono", 1.0), meta_x, pill_y + 18, p.dim, 10)
            )
        parts.append(pill)
    if meta and c.phone:
        parts.append(
            [
                mono(c, line, x0, y, p.dim, c.fs(10))
                for line, y in zip(meta_lines, spots["meta"], strict=True)
            ]
        )
    if show_nodes:
        parts.append(constellation(c, nodes, left, w, h, clock, one))

    if one:
        ent, begins, item = c.entrance(len(parts))
        group = [el("g", rise(ent, begins[i], item), *part) for i, part in enumerate(parts)]
        art.body.append(el("g", veil(ent), *group))
    else:
        art.body += [x for part in parts for x in part]
    return art


def constellation(
    c: Ctx, nodes: list[str], left: float, w: float, h: float, clock: Clock, one: bool
) -> list[str]:
    """Hub (first node) ringed by the rest, with packets riding out along the spokes."""
    p = c.theme
    cx, cy = left + (w - left) / 2, h / 2
    rx, ry = min((w - left) / 2 - 30, 150), h / 2 - 46
    ring = nodes[1:]
    m = len(ring)
    pos = [
        (
            cx + rx * math.cos(-math.pi / 2 + 2 * math.pi * k / m + 0.35),
            cy + ry * math.sin(-math.pi / 2 + 2 * math.pi * k / m + 0.35),
        )
        for k in range(m)
    ]
    out = []
    links = [((cx, cy), q) for q in pos]
    if m >= 3:
        links += [(pos[k], pos[(k + 1) % m]) for k in range(m)]
    for (x1, y1), (x2, y2) in links:
        out.append(el("line", x1=x1, y1=y1, x2=x2, y2=y2, stroke=p.panel_stroke, stroke_width=1))
    if not one:
        lane = clock.sub(2.4)
        for k, (x2, y2) in enumerate(pos):
            a = 0.5 * k / m
            path = f"M{num(cx)} {num(cy)} L{num(x2)} {num(y2)}"
            out.append(
                el(
                    "circle",
                    animate("opacity", window(a, a + 0.5, 0.06), lane),
                    ride(path, a, a + 0.5, lane),
                    r=2.6,
                    fill=c.pal.ink,
                    opacity=0,
                )
            )
    breathe = clock.sub(3.0)
    for k, (label, (x, y)) in enumerate(zip(nodes, [(cx, cy), *pos], strict=True)):
        hub = k == 0
        r = 22 if hub else 17
        anim = ""
        if not one:
            a = (k % 4) / 8
            anim = animate("r", [(0, r), (a, r), (a + 0.5, r + 1.5), (1, r)], breathe)
        out.append(
            el(
                "circle",
                anim,
                cx=x,
                cy=y,
                r=r,
                fill=alpha(c.pal.deep, 0.18) if hub else p.card,
                stroke=c.pal.ink if hub else p.panel_stroke,
                stroke_width=1.3,
            )
        )
        text = fit(label.upper(), 2 * r - 6, 8.5, "mono", 0.6)
        ink = c.legible(c.pal.ink, alpha(c.pal.deep, 0.18)) if hub else c.legible(p.text, p.card)
        out.append(
            mono(
                c,
                text,
                x,
                y + 3,
                ink,
                8.5,
                text_anchor="middle",
                letter_spacing=0.6,
            )
        )
    return out


def kind_marquee(c: Ctx) -> Art:
    """Rows of text chips scrolling seamlessly at a constant speed (rows alternate direction)."""
    spec = spec_of(c, "items")
    rows_raw = spec.get("rows") or [spec.get("items")]
    rows = [
        [text_of(t, "marquee item", 40) for t in need_list(r, "marquee row", 60)]
        for r in need_list(rows_raw, "marquee rows", 3)
    ]
    w = c.width or 840
    # a phone layout keeps the same chips: at 320 px they show near 1:1, above PHONE_TEXT
    chip_h, row_gap, pad, gap, size = 28, 12, 14, 10, c.fs(11)
    h = c.height or pad * 2 + len(rows) * chip_h + (len(rows) - 1) * row_gap
    flat = [t for r in rows for t in r]
    art = Art(w, h, c.title or "Marquee", "Scrolling list: " + ", ".join(flat))
    p = c.theme
    frame(c, art, solid=True)
    art.defs += [
        el("clipPath", el("rect", x=1, y=1, width=w - 2, height=h - 2, rx=13), id=c.id("win")),
        el(
            "linearGradient",
            el("stop", offset=0, stop_color=p.bg),
            el("stop", offset=0.07, stop_color=p.bg, stop_opacity=0),
            el("stop", offset=0.93, stop_color=p.bg, stop_opacity=0),
            el("stop", offset=1, stop_color=p.bg),
            id=c.id("fade"),
            x1=0,
            x2=1,
        ),
    ]
    layer = []
    for r, items in enumerate(rows):
        color = c.pal.ink if r % 2 == 0 else c.tone("muted")
        ink = c.legible(color, alpha(color, 0.08))
        chips = []
        for t in items:
            label = fit(t, 216, size, "mono", MONO_LS)
            chips.append((label, text_width(label, size, "mono", MONO_LS) + 26))
        span = sum(cw + gap for _, cw in chips)
        reps = max(1, math.ceil(w / span))
        chips, span = chips * reps, span * reps
        y = pad + r * (chip_h + row_gap)
        copies = 1 if c.one_shot else 2
        seq = []
        x = 0.0
        for label, cw in chips * copies:
            seq.append((x, label, cw))
            x += cw + gap
        if c.one_shot:
            seq = [s for s in seq if s[0] < w]
        drawn = [
            el(
                "g",
                el(
                    "rect",
                    x=cx + 0.5,
                    y=y + 0.5,
                    width=cw - 1,
                    height=chip_h - 1,
                    rx=(chip_h - 1) / 2,
                    fill=alpha(color, 0.08),
                    stroke=alpha(color, 0.35),
                ),
                mono(c, label, cx + cw / 2, y + chip_h / 2 + 4, ink, size, text_anchor="middle"),
            )
            for cx, label, cw in seq
        ]
        if c.one_shot:
            clock, begins, item = c.entrance(len(drawn))
            drawn = [el("g", rise(clock, begins[i], item, dy=6), d) for i, d in enumerate(drawn)]
            layer.append(el("g", veil(clock), *drawn, transform=f"translate({pad} 0)"))
            continue
        seconds = span / c.speed
        clock = Clock(
            round(seconds if c.preset.name == "ambient" else c.preset.fit(seconds), 3), c.loop
        )
        start, end = (0, -span) if r % 2 == 0 else (-span, 0)
        layer.append(el("g", move("translate", [(0, (start, 0)), (1, (end, 0))], clock), *drawn))
    art.body.append(el("g", *layer, clip_path=c.url("win")))
    if not p.transparent:  # edge fade into the card; a transparent theme has no card color
        art.body.append(
            el("rect", x=0.5, y=0.5, width=w - 1, height=h - 1, rx=14, fill=c.url("fade"))
        )
    return art


def fmt_value(v: float) -> str:
    if abs(v) >= 1000:
        return f"{v / 1000:.1f}k".replace(".0k", "k")
    return num(v, 0 if abs(v) >= 100 else 1)


def kind_chart(c: Ctx) -> Art:
    """Line chart that draws itself in, the area under it, and a marked peak."""
    spec = spec_of(c, "values")
    values = [
        number_of(v, "chart value") for v in need_list(spec.get("values"), "chart values", 400, 2)
    ]
    labels = [text_of(t, "chart label", 16) for t in spec.get("labels", [])]
    title = c.title or (text_of(spec["title"], "chart title") if spec.get("title") else "")
    peak_word = text_of(spec.get("peak", "PEAK"), "chart peak", 12)
    unit = text_of(spec.get("unit", ""), "chart unit", 6)
    w = c.width or 600
    h = c.height or (220 if c.phone else 240)
    lo, hi = min(values), max(values)
    span = hi - lo or 1.0
    axis = c.fs(8)  # axis label size
    if c.phone:  # the y axis gutter fits its two labels (low and high) at PHONE_TEXT
        ticks = [fmt_value(lo + span * frac) + unit for frac in (0, 1)]
        x0, x1 = 16, w - 20 - max(text_width(t, axis, "mono", MONO_LS) for t in ticks)
        y0, y1 = (56 if title else 30), h - (34 if labels else 22)
    else:
        x0, x1 = 24, w - 58
        y0, y1 = (58 if title else 30), h - (34 if labels else 22)
    n = len(values)
    pts = [
        (x0 + (x1 - x0) * i / (n - 1), y1 - (y1 - y0) * (v - lo) / span)
        for i, v in enumerate(values)
    ]
    line = "M" + " L".join(f"{num(x)} {num(y)}" for x, y in pts)
    length = sum(math.dist(a, b) for a, b in itertools.pairwise(pts)) * 1.02 + 2
    area = f"{line} L{num(x1)} {num(y1)} L{num(x0)} {num(y1)} Z"
    peak = values.index(hi)
    px, py = pts[peak]
    lx, ly = pts[-1]
    first, last = fmt_value(values[0]) + unit, fmt_value(values[-1]) + unit
    desc = f"Line chart of {n} points from {first} to {last}, peak {fmt_value(hi)}{unit}."
    art = Art(w, h, title or "Line chart", desc)
    p = c.theme
    frame(c, art)
    if title:
        heading(c, art, title, x=x0, y=y0 - 26)
    art.defs.append(
        el(
            "linearGradient",
            el("stop", offset=0, stop_color=c.pal.ink, stop_opacity=0.26),
            el("stop", offset=1, stop_color=c.pal.ink, stop_opacity=0),
            id=c.id("area"),
            x1=0,
            y1=0,
            x2=0,
            y2=1,
        )
    )
    line_ink = c.mark(c.pal.ink, alpha(c.pal.ink, 0.26))  # the line runs along the area's top
    for frac in (0, 0.5, 1):
        y = y1 - (y1 - y0) * frac
        art.body.append(el("line", x1=x0, y1=y, x2=x1, y2=y, stroke=p.grid if frac else p.border))
        if c.phone and frac == 0.5:  # fewer ticks on a phone: the middle line goes unlabelled
            continue
        tick = fmt_value(lo + span * frac) + unit
        art.body.append(mono(c, tick, x1 + 8, y + axis * 0.375, p.dim, axis))
    if labels:
        ends = labels[0], labels[-1]
        if c.phone:  # the two end labels share the axis, the shorter one first
            room = x1 - x0 - 16
            wa, wb = (text_width(t, axis, "mono", MONO_LS) for t in ends)
            ends = (
                fit(ends[0], max(room / 2, room - wb), axis, "mono", MONO_LS),
                fit(ends[1], max(room / 2, room - wa), axis, "mono", MONO_LS),
            )
        art.body.append(mono(c, ends[0], x0, h - 14, p.dim, axis))
        art.body.append(mono(c, ends[1], x1, h - 14, p.dim, axis, text_anchor="end"))
    if c.one_shot:
        start = 0.1 if c.preset.name == "short" else 0.0
        draw = 1.1 if c.preset.name == "short" else 0.24
        total = start + draw + 0.3
        clock = Clock(PRESETS["medium"].fit(total + 2.4), True) if c.loop else Clock(total, False)
    else:
        clock = c.cycle(c.preset.base, distance=length)
        start, draw = 0.04 * clock.dur, 0.46 * clock.dur
    d = clock.dur
    a, b = start / d, (start + draw) / d
    label = f"{peak_word} {fmt_value(hi)}{unit}"
    peak_size = c.fs(9)
    lw = text_width(label, peak_size, "mono", MONO_LS)
    tx, anchor = (px - 8, "end") if px - 8 - lw >= 12 else (px + 8, "start")
    if c.phone and anchor == "start" and tx + lw > w - 12:  # no room either side: stay inside
        tx = max(12, w - 12 - lw)
    show = [(0, 0), (b, 0), (min(b + 0.25 / d, 1), 1)]
    ring_cls = None
    if clock.loop:
        ring = clock.sub(2.2)
        ring_cls = c.cls("ring")
        art.css.append(
            f".{ring_cls}{{animation:{ring_cls} {num(ring.dur, 3)}s ease-out infinite;"
            "transform-origin:center;transform-box:fill-box}"
            f"@keyframes {ring_cls}{{0%{{opacity:.9;transform:scale(1)}}"
            "100%{opacity:0;transform:scale(2.6)}}"
        )
    built = [
        el(
            "path",
            animate("opacity", [(0, 0), (b - 0.05, 0), (b + 0.1, 1)], clock),
            d=area,
            fill=c.url("area"),
        ),
        el(
            "path",
            animate(
                "stroke-dashoffset",
                [(0, num(length)), (a, num(length)), (b, 0)],
                clock,
                ease=EASE_IN_OUT,
            ),
            d=line,
            fill="none",
            stroke=line_ink,
            stroke_width=2,
            stroke_linejoin="round",
            stroke_linecap="round",
            stroke_dasharray=num(length),
            stroke_dashoffset=0,
        ),
        el(
            "g",
            animate("opacity", show, clock),
            el(
                "circle",
                class_=ring_cls,
                cx=px,
                cy=py,
                r=5,
                fill="none",
                stroke=line_ink,
                stroke_width=1.5,
            ),
            el("circle", cx=lx, cy=ly, r=3.5, fill=line_ink),
            mono(c, label, tx, py - 10, c.pal.text, peak_size, text_anchor=anchor),
        ),
    ]
    art.body.append(el("g", veil(clock), *built))
    return art


def kind_bars(c: Ctx) -> Art:
    """Labelled progress bars that grow from zero, staggered."""
    spec = spec_of(c, "items")
    unit = text_of(spec.get("unit", "%"), "bars unit", 6)
    items = []
    for i, raw in enumerate(need_list(spec.get("items"), "bars items", 12)):
        if not isinstance(raw, dict):
            raise ForgeError(f"bars item {i} must be an object with label and value")
        value = number_of(raw.get("value", 0), f"bars item {i} value")
        top = number_of(raw.get("max", 100), f"bars item {i} max")
        if top <= 0:
            raise ForgeError(f"bars item {i} max must be above 0")
        shown = (
            f"{fmt_value(value)}/{fmt_value(top)}" if "max" in raw else f"{fmt_value(value)}{unit}"
        )
        items.append(
            {
                "label": text_of(raw.get("label", ""), f"bars item {i} label", 40),
                "frac": min(max(value / top, 0.0), 1.0),
                "shown": shown,
                "tone": raw.get("tone"),
            }
        )
    title = c.title or (text_of(spec["title"], "bars title") if spec.get("title") else "")
    desc = "; ".join(f"{t['label']} {t['shown']}" for t in items)
    n = len(items)
    w = c.width or 600
    top_y = 50 if title else 22
    size = c.fs(9)  # labels and values
    more = 0  # bars left off a phone layout, counted on a "+N more" line
    rows: list[tuple[float, list[str], float]] = []  # (label baseline, label lines, track y)
    if c.phone:
        # Labels wrap to two lines beside the right-aligned value; past 8 bars the rest goes
        # to the "+N more" line. A taller --height spreads the rows.
        pad = 16
        tw = w - 2 * pad
        more, items = max(0, n - 8), items[:8]
        n = len(items)
        labels = []
        for t in items:
            room = tw - text_width(t["shown"], size, "mono", MONO_LS) - 12
            labels.append(wrap(t["label"].upper(), room, size, "mono", MONO_LS, lines=2) or [""])
        steps = [38.0 + 14 * (len(lines) - 1) for lines in labels]
        need = top_y + sum(steps) + 4 + (24 if more else 0)
        spread = max(0.0, (c.height or 0) - need) / n
        y = top_y + 13
        for lines, step in zip(labels, steps, strict=True):
            rows.append((y, lines, y + 14 * (len(lines) - 1) + 8))
            y += step + spread
        h = max(c.height or 0, need)
    else:
        row = 36.0
        if c.height is not None:  # a fixed canvas packs the rows instead of drawing past its edge
            room = (c.height - top_y - 4) / n
            if room < BAR_ROW_MIN:
                fits = int((c.height - top_y - 4) // BAR_ROW_MIN)
                raise ForgeError(
                    f"bars at --height {num(c.height)} fit at most {fits} item(s), got {n}; "
                    "raise the height or drop items"
                )
            row = clamp(room, BAR_ROW_MIN, 36.0)
        h = c.height or top_y + n * row + 4
        pad = 24
        tw = w - 2 * pad
        for i, t in enumerate(items):
            y = top_y + i * row + 12
            rows.append((y, [fit(t["label"].upper(), tw * 0.7, 9, "mono", MONO_LS)], y + 7))
    art = Art(w, h, title or "Progress bars", desc)
    p = c.theme
    frame(c, art)
    if title:
        heading(c, art, title, x=pad, y=30)
    if c.one_shot:
        clock, begins, item = c.entrance(n, item=0.9 if c.preset.name == "short" else None)
    else:
        clock = c.cycle(c.preset.base, distance=tw)
        step = min(0.06, 0.3 / max(n - 1, 1))
        begins = [(0.04 + i * step) * clock.dur for i in range(n)]
        item = 0.3 * clock.dur
    fills = []
    track = fade(p.panel_stroke, 0.5)
    for i, (t, (y, lines, bar_y)) in enumerate(zip(items, rows, strict=True)):
        color = c.mark(c.tone(t["tone"]), track)
        for k, line in enumerate(lines):
            art.body.append(mono(c, line, pad, y + 14 * k, p.dim, size))
        art.body.append(mono(c, t["shown"], pad + tw, y, p.text, size, text_anchor="end"))
        art.body.append(
            el("rect", x=pad, y=bar_y, width=tw, height=6, rx=3, fill=p.panel_stroke, opacity=0.5)
        )
        if t["frac"] <= 0:
            continue
        a, b = begins[i] / clock.dur, (begins[i] + item) / clock.dur
        grow = move("scale", [(0, (0, 1)), (a, (0, 1)), (b, (1, 1))], clock, ease=EASE_IN_OUT)
        fills.append(
            el(
                "g",
                el(
                    "rect",
                    grow,
                    width=tw * t["frac"],
                    height=6,
                    rx=3,
                    fill=color,
                ),
                transform=f"translate({num(pad)} {num(bar_y)})",
            )
        )
    if more:
        art.body.append(mono(c, f"+{more} MORE", pad, h - 15, c.legible(p.dim), size))
    art.body.append(el("g", veil(clock), *fills))
    return art


@dataclass
class Node:
    id: str
    label: str
    tone: object
    rank: int = 0
    x: float = 0.0
    y: float = 0.0
    fx: float | None = None
    fy: float | None = None


def cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
) -> list[tuple[float, float]]:
    pts = []
    for i in range(49):
        t = i / 48
        u = 1 - t
        pts.append(
            (
                u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0],
                u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1],
            )
        )
    return pts


def flow_graph(spec: dict[str, Any]) -> tuple[list[Node], list[tuple[str, str, str]]]:
    nodes: list[Node] = []
    seen: set[str] = set()
    for i, raw in enumerate(need_list(spec.get("nodes"), "flow nodes", 12, 2)):
        if isinstance(raw, dict):
            nid = text_of(raw.get("id", raw.get("label", "")), f"flow node {i} id", 40)
            label = text_of(raw.get("label", nid), f"flow node {i} label", 40)
            fx = number_of(raw["x"], "flow node x") if "x" in raw else None
            fy = number_of(raw["y"], "flow node y") if "y" in raw else None
            node = Node(nid, label, raw.get("tone"), fx=fx, fy=fy)
        else:
            nid = text_of(raw, f"flow node {i}", 40)
            node = Node(nid, nid, None)
        if not nid or nid in seen:
            raise ForgeError(f"flow node ids must be unique and non-empty, got {nid!r}")
        seen.add(nid)
        nodes.append(node)
    edges = []
    for i, raw in enumerate(need_list(spec.get("edges", []), "flow edges", 16, 0)):
        if isinstance(raw, dict):
            raw = [raw.get("from"), raw.get("to"), raw.get("label", "")]
        if not isinstance(raw, list) or len(raw) not in (2, 3):
            raise ForgeError(f"flow edge {i} must be [from, to] or [from, to, label]")
        a, b = text_of(raw[0], "edge from"), text_of(raw[1], "edge to")
        label = text_of(raw[2], "edge label", 24) if len(raw) == 3 else ""
        if a not in seen or b not in seen or a == b:
            raise ForgeError(
                f"flow edge {i} must join two different known nodes, got {a!r} -> {b!r}"
            )
        edges.append((a, b, label))
    return nodes, edges


# `->`, `-->` or a labelled `-[label]->`; the label may hold anything but square brackets
FLOW_ARROW = re.compile(r"\s*-+(?:\[([^\[\]]*)\]-+)?>\s*")


def flow_order(names: list[str], edges: list[tuple[str, str]]) -> list[str]:
    """Names ordered so every edge points forward where it can, ties kept in written order.

    A cycle is cut at its first-written node, so the edge that closes it becomes a return arc.
    """
    left = list(names)
    out: list[str] = []
    while left:
        pick = next((n for n in left if not any(b == n and a in left for a, b in edges)), left[0])
        out.append(pick)
        left.remove(pick)
    return out


def parse_flow_text(text: str) -> dict[str, Any]:
    """Flow data from a text spec such as `push -> build -> unit, e2e -> deploy`.

    `->` joins steps, a comma lists parallel branches (every node of one step links to every
    node of the next), `-[label]->` labels those edges. Statements end at a newline or `;`,
    and a line starting with # is a comment. Nodes are laid out in flow order, so an edge back
    to an earlier step is drawn as a return arc.
    """
    names: list[str] = []
    edges: dict[tuple[str, str], str] = {}
    for statement in re.split(r"[\n;]", text):
        line = clean(statement).strip()
        if not line or line.startswith("#"):
            continue
        parts = FLOW_ARROW.split(line)
        groups: list[list[str]] = []
        for segment in parts[0::2]:
            group = []
            for raw in segment.split(","):
                name = raw.strip()
                if not name:
                    raise ForgeError(
                        f"flow text {line!r} has an empty step; write steps like a -> b, c -> d"
                    )
                if set(name) & set("<>[]"):
                    raise ForgeError(
                        f"flow text {line!r}: {name!r} is not a step name; "
                        "join steps with -> or -[label]->"
                    )
                name = name[:40]
                group.append(name)
                if name not in names:
                    names.append(name)
            groups.append(group)
        for (src, dst), label in zip(itertools.pairwise(groups), parts[1::2], strict=True):
            for a in src:
                for b in dst:
                    if a == b:
                        raise ForgeError(f"flow text {line!r} joins {a!r} to itself")
                    edges.setdefault((a, b), (label or "").strip()[:24])
    if len(names) < 2:
        raise ForgeError("flow text needs at least 2 steps, like 'build -> deploy'")
    if len(names) > 12:
        raise ForgeError(f"flow text names {len(names)} steps; flow takes at most 12")
    if len(edges) > 16:
        raise ForgeError(f"flow text makes {len(edges)} edges; flow takes at most 16")
    return {
        "nodes": flow_order(names, list(edges)),
        "edges": [[a, b, label] for (a, b), label in edges.items()],
    }


def flow_rows(
    c: Ctx, nodes: list[Node], ranks: int, w: float, top: float, nh: float, back: bool
) -> tuple[float, float, dict[str, float], list[tuple[float, float]]]:
    """The top to bottom phone layout of kind_flow: place the nodes one rank per row, a rank
    too wide for the card wrapped onto more rows, and return the card height, the x the
    return arcs bend toward, each node's width and the (top, bottom) of each gap between
    rows. Fixed positions swap axes: x runs down the rows, y across them."""
    pad, gap, lf = 16, 10, c.fs(9)
    avail = w - 2 * pad - (24 if back else 0)  # return arcs keep a lane on the right

    def need(node: Node) -> float:
        return text_width(node.label.upper(), lf, "mono", MONO_LS) + 16

    pref = min(max(max(need(n) for n in nodes) + 14, 88), avail - gap)  # the desktop width
    lines: list[list[Node]] = []
    for r in range(ranks):
        rank = [n for n in nodes if n.rank == r]
        most = max(1, int(avail // (min(max(need(n) for n in rank), avail - gap) + gap)))
        per = math.ceil(len(rank) / math.ceil(len(rank) / most))
        lines += [rank[i : i + per] for i in range(0, len(rank), per)]
    pitch, least = nh + 32, nh + 24  # row to row; the gap holds an edge label
    h = c.height or top + (len(lines) - 1) * pitch + nh + 20
    if c.height is not None and len(lines) > 1:
        pitch = (c.height - top - nh - 20) / (len(lines) - 1)
        if pitch < least:
            more = math.ceil(top + (len(lines) - 1) * least + nh + 20)
            raise ForgeError(
                f"flow on a phone stacks {len(lines)} rows and needs a height of at least "
                f"{more}, got {num(c.height)}; drop --height or put more steps in a row"
            )
    widths: dict[str, float] = {}
    for i, line in enumerate(lines):
        step = avail / len(line)
        for j, node in enumerate(line):
            widths[node.id] = min(pref, step - gap)
            node.x, node.y = pad + step * (j + 0.5), top + nh / 2 + i * pitch
    for node in nodes:
        if node.fx is not None:
            node.y = top + nh / 2 + clamp(node.fx, 0.0, 1.0) * (len(lines) - 1) * pitch
        if node.fy is not None:
            nw = widths[node.id]
            node.x = pad + nw / 2 + clamp(node.fy, 0.0, 1.0) * (avail - nw)
    gaps = [(top + nh + i * pitch, top + (i + 1) * pitch) for i in range(len(lines) - 1)]
    return h, w - 10, widths, gaps


def flow_label_spot(
    nodes: list[Node],
    widths: dict[str, float],
    v: Node,
    end: tuple[float, float],
    pts: list[tuple[float, float]],
    is_back: bool,
    gaps: list[tuple[float, float]],
    w: float,
    size: float,
    text_w: float,
) -> tuple[float, float, str, float]:
    """Where an edge label goes in the top to bottom flow: x, baseline, anchor and the width
    it may take. A forward label sits beside the arrow head, on the side the edge does not
    come from. A return label sits left of its arc in a row gap: the one nearest the middle
    of the arc whose rows leave the label clear of their nodes."""
    pad = 16
    if is_back:
        lo, hi = min(p[1] for p in pts), max(p[1] for p in pts)
        mid = (lo + hi) / 2
        inside = [g for g in gaps if lo < g[0] and g[1] < hi] or gaps or [(mid, mid)]
        spots = []
        for g0, g1 in sorted(inside, key=lambda g: abs((g[0] + g[1]) / 2 - mid)):
            gy = (g0 + g1) / 2
            x = min(pts, key=lambda p: abs(p[1] - gy))[0] - 6
            near = [n for n in nodes if g0 - 30 < n.y < g1 + 30]
            clear = all(n.x + widths[n.id] / 2 < x - text_w - 4 for n in near)
            spots.append((not clear, x, gy + size * 0.35))
        _, x, y = min(spots, key=lambda s: s[0])
        return x, y, "end", x - pad
    row = [n.x for n in nodes if n is not v and abs(n.y - v.y) < 1]
    y = end[1] - 5
    if pts[0][0] > end[0] + 0.5:  # the edge comes in from the right: label on the left
        x = end[0] - 7
        return x, y, "end", x - max([pad, *(nx + 6 for nx in row if nx < v.x)])
    x = end[0] + 7
    return x, y, "start", min([w - pad, *(nx - 6 for nx in row if nx > v.x)]) - x


def kind_flow(c: Ctx) -> Art:
    """Nodes joined by paths with packets riding them: pipeline or architecture diagram.

    List nodes in flow order. Edges to a later node are forward and set the columns (longest
    path); an edge to an earlier node is a return arc drawn under the diagram. On a loop clock
    the diagram plays as a storyboard: one beat per column, packets travel into each column,
    its nodes light up, return arcs run last, then everything fades and the loop restarts.
    Text data (a string) is a spec for parse_flow_text().

    On a phone the columns stay when every label fits them at the phone text size; when they
    do not, the diagram turns top to bottom: one rank per row (a crowded rank wraps onto
    more rows), labels beside the arrow heads, return arcs down the right side, and fixed
    x and y positions swap axes. The storyboard plays the same either way.
    """
    spec = parse_flow_text(c.data) if isinstance(c.data, str) else spec_of(c, "nodes")
    nodes, edges = flow_graph(spec)
    index = {n.id: i for i, n in enumerate(nodes)}
    by_id = {n.id: n for n in nodes}
    forward = [e for e in edges if index[e[0]] < index[e[1]]]
    back = [e for e in edges if index[e[0]] > index[e[1]]]
    for node in nodes:
        for a, b, _ in forward:
            if b == node.id:
                node.rank = max(node.rank, by_id[a].rank + 1)
    ranks = max(n.rank for n in nodes) + 1
    title = c.title or (text_of(spec["title"], "flow title") if spec.get("title") else "")
    w = c.width or 840
    pad, nh = (16 if c.phone else 24), 30
    lf, ef = c.fs(9), c.fs(8)  # node and edge label sizes
    top = 52 if title else 24
    lanes = (w - 2 * pad) / ranks
    longest = max(text_width(n.label.upper(), lf, "mono", MONO_LS) for n in nodes)
    nw = min(max(longest + 30, 88), 176, lanes - 22)
    down = c.phone and (
        lanes - 22 < FLOW_MIN_NODE
        or longest > nw - 16
        or any(
            text_width(lab.upper(), ef, "mono", MONO_LS) > lanes - nw - 6 for _, _, lab in forward
        )
    )
    if down:
        h, arc_x, widths, gaps = flow_rows(c, nodes, ranks, w, top, nh, bool(back))
    else:
        if c.phone:  # as tall as the fullest column needs
            most = max(sum(n.rank == r for n in nodes) for r in range(ranks))
            h = c.height or top + most * (nh + 26) + (54 if back else 22)
        else:
            h = c.height or 260
        bottom = h - (54 if back else 22)
        if lanes - 22 < FLOW_MIN_NODE:
            least = math.ceil(2 * pad + ranks * (FLOW_MIN_NODE + 22))
            raise ForgeError(
                f"flow with {ranks} columns needs a width of at least {least}, got {num(w)}; "
                "widen the canvas or put fewer steps in a row"
            )
        for r in range(ranks):
            col = [n for n in nodes if n.rank == r]
            for k, node in enumerate(col):
                node.x = pad + lanes * (r + 0.5)
                node.y = top + (bottom - top) * (k + 0.5) / len(col)
        for node in nodes:
            if node.fx is not None:
                node.x = pad + nw / 2 + min(max(node.fx, 0.0), 1.0) * (w - 2 * pad - nw)
            if node.fy is not None:
                node.y = top + nh / 2 + min(max(node.fy, 0.0), 1.0) * (bottom - top - nh)
        widths, arc_x, gaps = {n.id: nw for n in nodes}, 0.0, []
    desc = "Flow: " + "; ".join(f"{a} to {b}" + (f" ({lab})" if lab else "") for a, b, lab in edges)
    art = Art(
        w,
        h,
        title or "Flow diagram",
        desc if edges else "Flow: " + ", ".join(n.label for n in nodes),
    )
    p = c.theme
    frame(c, art)
    if title:
        heading(c, art, title, x=pad, y=32)
    art.defs.append(
        el(
            "marker",
            el(
                "path",
                d="M1 1L7 4L1 7",
                fill="none",
                stroke=p.panel_stroke,
                stroke_width=1.3,
                stroke_linecap="round",
                stroke_linejoin="round",
            ),
            id=c.id("arrow"),
            viewBox="0 0 8 8",
            refX=7,
            refY=4,
            markerWidth=8,
            markerHeight=8,
            markerUnits="userSpaceOnUse",
            orient="auto",
        )
    )
    routes = []  # (edge, d, length, mid, is_back)
    edge_labels = []
    arc_y = h - 16
    for a, b, label in edges:
        u, v = by_id[a], by_id[b]
        is_back = (a, b, label) in back
        if down and is_back:  # out of the right side, down the side lane, into the right side
            q0, q3 = (u.x + widths[a] / 2, u.y), (v.x + widths[b] / 2 + 3, v.y)
            q1, q2 = (arc_x, u.y), (arc_x, v.y)
        elif down:
            q0, q3 = (u.x, u.y + nh / 2), (v.x, v.y - nh / 2 - 2)
            my = (q0[1] + q3[1]) / 2
            q1, q2 = (q0[0], my), (q3[0], my)
        elif is_back:
            q0, q3 = (u.x, u.y + nh / 2), (v.x, v.y + nh / 2 + 3)
            q1, q2 = (u.x, arc_y), (v.x, arc_y)
        else:
            q0, q3 = (u.x + widths[a] / 2, u.y), (v.x - widths[b] / 2 - 2, v.y)
            mx = (q0[0] + q3[0]) / 2
            q1, q2 = (mx, q0[1]), (mx, q3[1])
        if down and not is_back and abs(q0[0] - q3[0]) < 0.5:
            d = f"M{num(q0[0])} {num(q0[1])} V{num(q3[1])}"
            pts = [q0, q3]
        elif not down and abs(q0[1] - q3[1]) < 0.5 and not is_back:
            d = f"M{num(q0[0])} {num(q0[1])} H{num(q3[0])}"
            pts = [q0, q3]
        else:
            d = "M{} {} C{} {} {} {} {} {}".format(*(num(v) for v in (*q0, *q1, *q2, *q3)))
            pts = cubic(q0, q1, q2, q3)
        length = sum(math.dist(s, t) for s, t in itertools.pairwise(pts)) * 1.02 + 2
        if len(pts) == 2:
            mid = (q0[0], (q0[1] + q3[1]) / 2) if down else ((q0[0] + q3[0]) / 2, q0[1])
        else:
            mid = pts[len(pts) // 2]
        routes.append(((a, b, label), d, length, mid, is_back))
        if not label:
            continue
        text = label.upper()
        if down:
            full = text_width(text, ef, "mono", MONO_LS)
            spot = flow_label_spot(nodes, widths, v, q3, pts, is_back, gaps, w, ef, full)
            x, y, anchor, room = spot
            text = snug(text, room, ef, "mono", MONO_LS)
            if text:
                edge_labels.append(mono(c, text, x, y, p.dim, ef, text_anchor=anchor))
            continue
        if c.phone:  # centered on the edge: keep it inside the card
            text = snug(text, 2 * min(mid[0] - pad, w - pad - mid[0]), ef, "mono", MONO_LS)
        if text:
            edge_labels.append(mono(c, text, mid[0], mid[1] - 7, p.dim, ef, text_anchor="middle"))

    one = c.one_shot
    beats = ranks + (1 if back else 0) + 1
    if one:
        clock, begins, item = c.entrance(ranks + (1 if back else 0))
    else:
        beat_s = {"medium": 1.0, "long": 2.4}.get(c.preset.name, 2.4)
        clock = c.cycle(beats * beat_s, distance=sum(r[2] for r in routes) or w)
        begins, item = [], 0.0
    bl = 1 / beats
    d_s = clock.dur

    def lit_at(node: Node) -> float:
        if one:
            return (begins[node.rank] + item) / d_s
        return (0.3 if node.rank == 0 else node.rank + 0.85) * bl

    def travel(edge: tuple[str, str, str], is_back: bool) -> tuple[float, float]:
        u, v = by_id[edge[0]], by_id[edge[1]]
        if one:
            if is_back:
                return begins[-1] / d_s, (begins[-1] + item) / d_s
            return (begins[u.rank] + item * 0.5) / d_s, (begins[v.rank] + item * 0.5) / d_s
        if is_back:
            return (ranks + 0.05) * bl, (ranks + 0.85) * bl
        return (u.rank + 1.05) * bl, (v.rank + 0.85) * bl

    base_edges, traces, packets = [], [], []
    ramp = min(0.1 * bl, 0.25 / d_s)
    for edge, d, length, _, is_back in routes:
        a, b = travel(edge, is_back)
        stroke = {"fill": "none", "stroke_width": 1.3}
        if is_back:
            stroke["stroke_dasharray"] = "4 4"
        if one:
            base_edges.append(
                el(
                    "g",
                    animate("opacity", [(0, 0), (a, 0), (a + ramp, 1)], clock),
                    el(
                        "path",
                        animate(
                            "stroke-dashoffset", [(0, num(length)), (a, num(length)), (b, 0)], clock
                        ),
                        d=d,
                        stroke=p.panel_stroke,
                        marker_end=c.url("arrow"),
                        **{**stroke, "stroke_dasharray": num(length)},
                        stroke_dashoffset=0,
                    ),
                )
            )
        else:
            base_edges.append(
                el("path", d=d, stroke=p.panel_stroke, marker_end=c.url("arrow"), **stroke)
            )
            color = c.tone(by_id[edge[1]].tone) if not is_back else p.warn
            traces.append(
                el(
                    "path",
                    animate(
                        "stroke-dashoffset", [(0, num(length)), (a, num(length)), (b, 0)], clock
                    ),
                    d=d,
                    fill="none",
                    stroke=color,
                    stroke_width=1.6,
                    stroke_linecap="round",
                    stroke_dasharray=num(length),
                    stroke_dashoffset=0,
                )
            )
            packets.append(
                el(
                    "circle",
                    animate("opacity", window(a, b, ramp), clock),
                    ride(d, a, b, clock),
                    r=3.6,
                    fill=color,
                    opacity=0,
                )
            )

    node_base, overlays, node_labels = [], [], []
    for node in nodes:
        nw = widths[node.id]
        x, y = node.x - nw / 2, node.y - nh / 2
        color = c.tone(node.tone)
        strong = node.tone not in (None, "", "muted")
        fill = alpha(color, 0.12) if strong else p.card
        rect = el(
            "rect",
            x=x,
            y=y,
            width=nw,
            height=nh,
            rx=6,
            fill=fill,
            stroke=alpha(color, 0.8) if strong else p.panel_stroke,
            stroke_width=1.2,
        )
        label = fit(node.label.upper(), nw - 16, lf, "mono", MONO_LS)
        lit = () if one else (alpha(color, 0.16),)  # the node lights up under its label
        ink = c.legible(color if strong else p.text, fill, *lit)
        text = mono(c, label, node.x, node.y + 3.5 * lf / 9, ink, lf, text_anchor="middle")
        if one:
            r0 = begins[node.rank]
            node_base.append(el("g", rise(clock, r0, item, dy=6), rect, text))
            continue
        node_base.append(rect)
        node_labels.append(text)
        t = lit_at(node)
        overlays.append(
            el(
                "rect",
                animate("opacity", [(0, 0), (t, 0), (t + ramp, 1)], clock),
                x=x,
                y=y,
                width=nw,
                height=nh,
                rx=6,
                fill=alpha(color, 0.16),
                stroke=color,
                stroke_width=1.4,
            )
        )
    if one:
        art.body.append(el("g", veil(clock), *base_edges, *edge_labels, *node_base))
    else:
        art.body += base_edges + edge_labels + node_base
        art.body.append(el("g", veil(clock), *traces, *overlays))
        art.body += node_labels + packets
    return art


LOADER_TURN = {"micro": 0.6, "short": 0.9, "medium": 1.2, "long": 2.0, "ambient": 4.0}


def _swell(a: float, b: float, rest: float, peak: float) -> list[tuple[float, object]]:
    """Frames that sit at rest, reach peak halfway through [a, b] and settle back by b."""
    return [(0, rest), (a, rest), ((a + b) / 2, peak), (b, rest), (1, rest)]


def _hop(a: float, b: float, rest: float, apex: float) -> list[tuple[float, object]]:
    """Frames for one parabolic hop over [a, b]: rest, up to apex halfway, back down to rest."""
    frames: list[tuple[float, object]] = [(0, rest), (a, rest)]
    for k in range(1, 8):
        u = k / 8
        frames.append((a + (b - a) * u, rest + (apex - rest) * 4 * u * (1 - u)))
    return [*frames, (b, rest), (1, rest)]


def _loader_spinner(c: Ctx, turn: float) -> Art:
    w = c.width or 48
    h = c.height or w
    r = min(w, h) / 2 - 6
    circ = 2 * math.pi * r
    if c.preset.name == "ambient":
        turn = max(1.0, circ / c.speed)
    spin, breathe = Clock(turn, c.loop), Clock(round(turn * 2, 3), c.loop)
    art = Art(w, h, c.title or "Loading", "Animated spinner loader")
    cx, cy = w / 2, h / 2
    short, long_ = circ * 0.18, circ * 0.62
    art.body += [
        el("circle", cx=cx, cy=cy, r=r, fill="none", stroke=NEUTRAL, stroke_width=4),
        el(
            "g",
            move("rotate", [(0, (0, cx, cy)), (1, (360, cx, cy))], spin),
            el(
                "circle",
                animate(
                    "stroke-dasharray",
                    [
                        (0, f"{num(short)} {num(circ)}"),
                        (0.5, f"{num(long_)} {num(circ)}"),
                        (1, f"{num(short)} {num(circ)}"),
                    ],
                    breathe,
                ),
                cx=cx,
                cy=cy,
                r=r,
                fill="none",
                stroke=c.pal.ink,
                stroke_width=4,
                stroke_linecap="round",
                stroke_dasharray=f"{num(short)} {num(circ)}",
            ),
        ),
    ]
    return art


def _loader_dots(c: Ctx, turn: float) -> Art:
    w = c.width or 72
    h = c.height or 24
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated three-dot loader")
    r = min(h / 2 - 3, w / 12)
    for i in range(3):
        a = i * 0.18
        art.body.append(
            el(
                "circle",
                animate(
                    "opacity",
                    [(0, 0.3), (a, 0.3), (a + 0.2, 1), (a + 0.42, 0.3), (1, 0.3)],
                    clock,
                ),
                animate(
                    "r",
                    [
                        (0, r * 0.7),
                        (a, r * 0.7),
                        (a + 0.2, r),
                        (a + 0.42, r * 0.7),
                        (1, r * 0.7),
                    ],
                    clock,
                ),
                cx=w / 2 + (i - 1) * w / 4,
                cy=h / 2,
                r=r * 0.7,
                fill=c.pal.ink,
                opacity=0.3,
            )
        )
    return art


def _loader_bar(c: Ctx, turn: float) -> Art:
    w = c.width or 240
    h = c.height or 8
    seg = w * 0.32
    ink = c.mark(c.pal.ink, NEUTRAL)  # the segment runs over the grey track
    clock = Clock(round(turn * 1.4, 3), c.loop)
    art = Art(w, h, c.title or "Loading", "Animated indeterminate progress bar")
    art.defs.append(el("clipPath", el("rect", width=w, height=h, rx=h / 2), id=c.id("track")))
    art.body += [
        el("rect", width=w, height=h, rx=h / 2, fill=NEUTRAL),
        el(
            "g",
            el(
                "rect",
                move(
                    "translate",
                    [(0, (-(w + seg) / 2, 0)), (1, ((w + seg) / 2, 0))],
                    clock,
                    ease=EASE_IN_OUT,
                ),
                x=(w - seg) / 2,
                width=seg,
                height=h,
                rx=h / 2,
                fill=ink,
            ),
            clip_path=c.url("track"),
        ),
    ]
    return art


def _loader_pulse(c: Ctx, turn: float) -> Art:
    """A hub with two rings that expand and fade, one after the other."""
    w = c.width or 48
    h = c.height or w
    s = min(w, h)
    hub, near, far = s * 0.08, s * 0.12, s * 0.44
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated pulsing rings loader")
    art.body.append(el("circle", cx=w / 2, cy=h / 2, r=hub, fill=c.pal.ink))
    for start in (0.0, 0.5):
        end = start + 0.48
        art.body.append(
            el(
                "circle",
                animate(
                    "r",
                    [(0, near), (start, near), (end, far), (end + 0.02, near)],
                    clock,
                    ease=True,
                ),
                animate("opacity", [(0, 0), (start, 0), (start + 0.06, 1), (end, 0)], clock),
                cx=w / 2,
                cy=h / 2,
                r=far * 0.6,
                fill="none",
                stroke=c.pal.ink,
                stroke_width=s / 16,
                opacity=0.35,
            )
        )
    return art


def _loader_orbit(c: Ctx, turn: float) -> Art:
    """Three dots on one track, each going round at its own speed (1, 2 and 3 laps a cycle).

    The start angles are not evenly spread (100 and 140 degrees apart), so the three never
    meet at one spot; any two cross now and then."""
    w = c.width or 48
    h = c.height or w
    cx, cy = w / 2, h / 2
    s = min(w, h)
    r = s * 0.375
    ink = c.mark(c.pal.ink, NEUTRAL)  # the dots ride over the grey track
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated three-dot orbit loader")
    art.body.append(
        el("circle", cx=cx, cy=cy, r=r, fill="none", stroke=NEUTRAL, stroke_width=s / 24)
    )
    for laps, start, size in ((1, -90, 0.075), (2, 10, 0.062), (3, 150, 0.05)):
        angle = math.radians(start)
        art.body.append(
            el(
                "g",
                move("rotate", [(0, (0, cx, cy)), (1, (360 * laps, cx, cy))], clock),
                el(
                    "circle",
                    cx=cx + r * math.cos(angle),
                    cy=cy + r * math.sin(angle),
                    r=s * size,
                    fill=ink,
                ),
            )
        )
    return art


def _loader_bars(c: Ctx, turn: float) -> Art:
    """Five equalizer bars that stretch and brighten one after the other."""
    w = c.width or 48
    h = c.height or w
    s = min(w, h)
    bar, gap, count = s * 0.1, s * 0.09, 5
    short, tall = s * 0.2, s * 0.8
    left = (w - (count * bar + (count - 1) * gap)) / 2
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated equalizer bars loader")
    for i in range(count):
        a = i * 0.1
        art.body.append(
            el(
                "rect",
                animate("height", _swell(a, a + 0.5, short, tall), clock, ease=EASE_IN_OUT),
                animate(
                    "y",
                    _swell(a, a + 0.5, (h - short) / 2, (h - tall) / 2),
                    clock,
                    ease=EASE_IN_OUT,
                ),
                animate("opacity", _swell(a, a + 0.5, 0.35, 1), clock, ease=EASE_IN_OUT),
                x=left + i * (bar + gap),
                y=(h - short) / 2,
                width=bar,
                height=short,
                rx=bar / 2,
                fill=c.pal.ink,
                opacity=0.35,
            )
        )
    return art


def _loader_wave(c: Ctx, turn: float) -> Art:
    """Five dots that rise and fall in a travelling wave."""
    w = c.width or 72
    h = c.height or 32
    dot = min(h / 8, w / 18)
    pitch, lift = dot * 3, dot * 2
    left = (w - 4 * pitch) / 2
    low, high = h / 2 + lift / 2, h / 2 - lift / 2
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated wave of dots loader")
    for i in range(5):
        a = i * 0.1
        art.body.append(
            el(
                "circle",
                animate("cy", _swell(a, a + 0.6, low, high), clock, ease=EASE_IN_OUT),
                animate("opacity", _swell(a, a + 0.6, 0.4, 1), clock, ease=EASE_IN_OUT),
                cx=left + i * pitch,
                cy=low,
                r=dot,
                fill=c.pal.ink,
                opacity=0.4,
            )
        )
    return art


def _loader_ring(c: Ctx, turn: float) -> Art:
    """A quarter arc with round caps (90 degrees end to end) turning on a faint track."""
    w = c.width or 48
    h = c.height or w
    cx, cy = w / 2, h / 2
    s = min(w, h)
    r, thick = s * 0.375, s / 12
    circ = 2 * math.pi * r
    ink = c.mark(c.pal.ink, NEUTRAL)  # the arc runs over the grey track
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated spinning ring loader")
    art.body += [
        el("circle", cx=cx, cy=cy, r=r, fill="none", stroke=NEUTRAL, stroke_width=thick),
        el(
            "g",
            move("rotate", [(0, (0, cx, cy)), (1, (360, cx, cy))], clock),
            el(
                "circle",
                cx=cx,
                cy=cy,
                r=r,
                fill="none",
                stroke=ink,
                stroke_width=thick,
                stroke_linecap="round",
                stroke_dasharray=f"{num(circ / 4 - thick)} {num(circ)}",
            ),
        ),
    ]
    return art


def _loader_blocks(c: Ctx, turn: float) -> Art:
    """A 2 by 2 grid of squares that light up clockwise."""
    w = c.width or 48
    h = c.height or w
    s = min(w, h)
    side, gap = s * 0.3125, s * 0.125
    left, top = (w - 2 * side - gap) / 2, (h - 2 * side - gap) / 2
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated four-block loader")
    for i, (col, row) in enumerate(((0, 0), (1, 0), (1, 1), (0, 1))):
        a = i * 0.2
        art.body.append(
            el(
                "rect",
                animate(
                    "opacity",
                    [
                        (0, 0.25),
                        (a, 0.25),
                        (a + 0.08, 1),
                        (a + 0.24, 1),
                        (a + 0.4, 0.25),
                        (1, 0.25),
                    ],
                    clock,
                ),
                x=left + col * (side + gap),
                y=top + row * (side + gap),
                width=side,
                height=side,
                rx=side * 0.2,
                fill=c.pal.ink,
                opacity=0.25,
            )
        )
    return art


def _loader_clock(c: Ctx, turn: float) -> Art:
    """A clock face whose short hand turns once a cycle and long hand four times."""
    w = c.width or 48
    h = c.height or w
    cx, cy = w / 2, h / 2
    s = min(w, h)
    face = s * 0.4
    near, far = face * 0.78, face * 0.9
    ticks = "".join(
        f"M{num(cx + dx * near)} {num(cy + dy * near)}L{num(cx + dx * far)} {num(cy + dy * far)}"
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0))
    )
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated clock loader")
    art.body += [
        el("circle", cx=cx, cy=cy, r=face, fill="none", stroke=NEUTRAL, stroke_width=s / 24),
        el(
            "path",
            d=ticks,
            fill="none",
            stroke=NEUTRAL,
            stroke_width=s / 24,
            stroke_linecap="round",
        ),
    ]
    for reach, thick, laps in ((0.5, s / 16, 1), (0.78, s / 24, 4)):
        art.body.append(
            el(
                "line",
                move("rotate", [(0, (0, cx, cy)), (1, (360 * laps, cx, cy))], clock),
                x1=cx,
                y1=cy,
                x2=cx,
                y2=cy - face * reach,
                stroke=c.pal.ink,
                stroke_width=thick,
                stroke_linecap="round",
            )
        )
    art.body.append(el("circle", cx=cx, cy=cy, r=s / 16, fill=c.pal.ink))
    return art


def _loader_bounce(c: Ctx, turn: float) -> Art:
    """Three dots that hop one after the other, each with a shadow that shrinks as it rises."""
    w = c.width or 56
    h = c.height or 40
    dot = min(h / 10, w / 14)
    pitch, floor = dot * 3.5, h * 0.8
    rest, apex = floor - dot, floor - dot - h * 0.4
    wide, narrow = dot * 1.2, dot * 0.6
    ink = c.mark(c.pal.ink, NEUTRAL)  # a resting dot touches its shadow
    clock = Clock(turn, c.loop)
    art = Art(w, h, c.title or "Loading", "Animated three-dot bounce loader")
    for i in range(3):
        a = i * 0.16
        art.body.append(
            el(
                "ellipse",
                animate("rx", _hop(a, a + 0.6, wide, narrow), clock),
                cx=w / 2 + (i - 1) * pitch,
                cy=floor + dot * 0.4,
                rx=wide,
                ry=dot * 0.3,
                fill=NEUTRAL,
            )
        )
    for i in range(3):
        a = i * 0.16
        art.body.append(
            el(
                "circle",
                animate("cy", _hop(a, a + 0.6, rest, apex), clock),
                cx=w / 2 + (i - 1) * pitch,
                cy=rest,
                r=dot,
                fill=ink,
            )
        )
    return art


LOADER_VARIANTS: dict[str, Callable[[Ctx, float], Art]] = {
    "spinner": _loader_spinner,
    "dots": _loader_dots,
    "bar": _loader_bar,
    "pulse": _loader_pulse,
    "orbit": _loader_orbit,
    "bars": _loader_bars,
    "wave": _loader_wave,
    "ring": _loader_ring,
    "blocks": _loader_blocks,
    "clock": _loader_clock,
    "bounce": _loader_bounce,
}


def kind_loader(c: Ctx) -> Art:
    """Loading indicator, one of LOADER_VARIANTS on a LOADER_TURN clock. Loops unless --once."""
    spec = spec_of(c, "variant") if c.data is not None else {}
    variant = c.variant or spec.get("variant", "spinner")
    if isinstance(variant, list):
        variant = variant[0] if variant else "spinner"
    if not isinstance(variant, str) or variant not in LOADER_VARIANTS:
        names = list(LOADER_VARIANTS)
        raise ForgeError(
            f"loader variant must be {', '.join(names[:-1])} or {names[-1]}, got {variant!r}"
        )
    return LOADER_VARIANTS[variant](c, LOADER_TURN[c.preset.name])


def kind_typing(c: Ctx) -> Art:
    """Terminal window that types each command, then shows its output lines."""
    spec = spec_of(c, "lines")
    prompt = text_of(spec.get("prompt", "$"), "typing prompt", 8)
    cmds: list[tuple[str, list[str], object]] = []
    for i, raw in enumerate(need_list(spec.get("lines"), "typing lines", 8)):
        if isinstance(raw, dict):
            outs = raw.get("out", [])
            outs = [outs] if isinstance(outs, str) else need_list(outs, "typing out", 6, 0)
            cmd = text_of(raw.get("cmd", ""), f"typing line {i} cmd", 120)
            cmds.append((cmd, [text_of(o, "typing out", 120) for o in outs], raw.get("tone")))
        else:
            cmds.append((text_of(raw, f"typing line {i}", 120), [], None))
    window_title = c.title or text_of(spec.get("title", "terminal"), "typing title", 40)
    w = c.width or 640
    fs = 13.0
    cw = fs * EM["mono"]
    pad, line_h = (16 if c.phone else 20), 21
    cmd_x = pad + (len(prompt) + 1) * cw

    def screen_lines(text: str, room: float) -> list[str]:
        """The text's screen lines: one, cut to fit, on desktop; on a phone, wrapped at
        spaces. A word longer than a line breaks mid-word, from where the line has room."""
        if not c.phone:
            return [fit(text, room, fs, "mono")]
        per = max(int(room // cw), 4)
        out = [""]
        for word in text.split(" "):
            trial = f"{out[-1]} {word}" if out[-1] else word
            if out[-1] and len(trial) > per and (len(word) <= per or len(out[-1]) > per - 4):
                out.append("")
                trial = word
            while len(trial) > per:
                out[-1], trial = trial[:per], trial[per:]
                out.append("")
            out[-1] = trial
        return out

    rows = []  # (y, typed lines, lines of each output, tone)
    y = 62.0
    for cmd, outs, tone in cmds:
        typed = screen_lines(cmd, w - cmd_x - pad)
        pieces = [screen_lines(o, w - 2 * pad - 16) for o in outs]
        rows.append((y, typed, pieces, tone))
        y += line_h * (len(typed) + sum(map(len, pieces))) + 8
    h = c.height or y + 4
    art = Art(w, h, window_title, "Terminal: " + "; ".join(f"{prompt} {cmd}" for cmd, _, _ in cmds))
    p = c.theme
    tcls = c.cls("t")
    art.css.append(f".{tcls}{{font-family:{MONO};font-size:{num(fs)}px;white-space:pre}}")
    art.defs.append(
        el("clipPath", el("rect", x=0.5, y=0.5, width=w - 1, height=h - 1, rx=12), id=c.id("win"))
    )
    art.body += [
        el(
            "rect",
            x=0.5,
            y=0.5,
            width=w - 1,
            height=h - 1,
            rx=12,
            fill="none" if p.transparent else p.bg,
            stroke=p.border,
        ),
        el(
            "g",
            el("rect", width=w, height=34, fill=p.card),
            el("line", x1=0, y1=34, x2=w, y2=34, stroke=p.border),
            clip_path=c.url("win"),
        ),
    ]
    for i, color in enumerate((NEUTRAL, NEUTRAL, p.ok)):
        art.body.append(el("circle", cx=20 + i * 18, cy=17, r=5.5, fill=color))
    art.body.append(
        mono(
            c,
            fit(window_title, w - 160, c.fs(10), "mono", MONO_LS),
            w / 2,
            21,
            p.dim,
            c.fs(10),
            text_anchor="middle",
        )
    )

    # the natural pace in seconds, scaled to the preset afterwards
    cps = c.speed / cw if c.preset.name == "ambient" else 38.0
    t = 0.3
    plan = []  # (prompt_at, type_start, type_end, out_times)
    for _, typed, outs, _ in rows:
        start = t + 0.12
        end = start + sum(map(len, typed)) / cps
        out_times = [end + 0.15 + j * 0.1 for j in range(len(outs))]
        plan.append((t, start, end, out_times))
        t = (out_times[-1] if out_times else end) + 0.35
    total = t
    if c.one_shot:
        scale = min(1.0, (c.preset.total - 0.05) / total)
        length = total * scale + 0.05
        clock = (
            Clock(PRESETS["medium"].fit(length + 2.4), True)
            if c.loop
            else Clock(round(length, 3), False)
        )
    else:
        hold = {"medium": 1.6, "long": 2.4}.get(c.preset.name, 4.0)
        clock = c.cycle(total + hold, distance=sum(len(s) for r in rows for s in r[1]) * cw)
        scale = min(1.0, (clock.dur - hold) / total)
    d = clock.dur

    def f(sec: float) -> float:
        return sec * scale / d

    shown = []
    cur_x: list[tuple[float, object]] = [(0, cmd_x)]
    cur_y: list[tuple[float, object]] = [(0, rows[0][0] - 12)]
    for i, ((y, typed, outs, tone), (at, start, end, out_times)) in enumerate(
        zip(rows, plan, strict=True)
    ):
        shown.append(
            el(
                "text",
                esc(prompt),
                animate("opacity", [(0, 0), (f(at), 1)], clock, discrete=True),
                class_=tcls,
                x=pad,
                y=y,
                fill=c.legible(p.ok),
            )
        )
        per = (end - start) / max(sum(map(len, typed)), 1)
        cur_y.append((f(at), y - 12))
        mark = len(cur_x)
        done = 0  # characters typed on the lines above
        for j, cmd in enumerate(typed):  # a wrapped command types on, line by line
            ly = y + line_h * j
            widths: list[tuple[float, object]] = [(0, 0), (f(start + done * per), 0)]
            for k in range(1, len(cmd) + 1):
                widths.append((f(start + (done + k) * per), k * cw))
                cur_x.append((f(start + (done + k) * per), cmd_x + k * cw))
            widths[-1] = (widths[-1][0], w - cmd_x)
            if j:  # the cursor drops to this line with its first character
                cur_y.append((f(start + (done + 1) * per), ly - 12))
            clip = f"c{i}" if j == 0 else f"c{i}-{j}"
            art.defs.append(
                el(
                    "clipPath",
                    el(
                        "rect",
                        animate("width", widths, clock, discrete=True),
                        x=cmd_x,
                        y=ly - 15,
                        width=w - cmd_x,
                        height=20,
                    ),
                    id=c.id(clip),
                )
            )
            shown.append(
                el("text", esc(cmd), class_=tcls, x=cmd_x, y=ly, fill=p.ink, clip_path=c.url(clip))
            )
            done += len(cmd)
        cur_x.insert(mark, (f(at), cmd_x))
        color = c.legible(c.tone(tone) if tone else p.text)
        line = len(typed)
        for lines, ot in zip(outs, out_times, strict=True):
            show = animate("opacity", [(0, 0), (f(ot), 1)], clock, discrete=True)
            texts = [
                el(
                    "text",
                    esc(out),
                    show if len(lines) == 1 else "",
                    class_=tcls,
                    x=pad + 16,
                    y=y + line_h * (line + k),
                    fill=color,
                )
                for k, out in enumerate(lines)
            ]
            line += len(lines)
            # a wrapped output line shows all at once, on one animation
            shown += texts if len(lines) == 1 else [el("g", show, *texts)]
    blink = c.cls("cur")
    count = "infinite" if clock.loop else "4"
    art.css.append(
        f".{blink}{{animation:{blink} 1.05s steps(1) {count}}}"
        f"@keyframes {blink}{{50%{{opacity:0}}}}"
    )
    cur_x.sort(key=lambda fr: fr[0])
    shown.append(
        el(
            "g",
            el(
                "rect",
                animate("x", cur_x, clock, discrete=True),
                animate("y", cur_y, clock, discrete=True),
                x=cur_x[-1][1],
                y=cur_y[-1][1],
                width=cw * 0.9,
                height=15,
                fill=c.pal.ink,
            ),
            class_=blink,
        )
    )
    art.body.append(el("g", veil(clock), *shown))
    return art


def kind_divider(c: Ctx) -> Art:
    """Hairline divider with a center dot and a light pulse sweeping across it."""
    w = c.width or 840
    h = c.height or 14
    y = h / 2
    art = Art(w, h, c.title or "Divider", "Decorative animated divider")
    ink = c.pal.ink
    art.defs.append(
        el(
            "linearGradient",
            el("stop", offset=0, stop_color=ink, stop_opacity=0),
            el("stop", offset=0.5, stop_color=ink),
            el("stop", offset=1, stop_color=ink, stop_opacity=0),
            id=c.id("pulse"),
            x1=0,
            x2=1,
        )
    )
    if c.one_shot:
        clock, begins, item = c.entrance(2, item=0.8 if c.preset.name == "short" else None)
        half = w / 2
        sides = [
            el(
                "line",
                animate(
                    "stroke-dashoffset",
                    [
                        (0, num(half)),
                        (begins[0] / clock.dur, num(half)),
                        ((begins[0] + item) / clock.dur, 0),
                    ],
                    clock,
                    ease=True,
                ),
                x1=half,
                y1=y,
                x2=x2,
                y2=y,
                stroke=NEUTRAL,
                stroke_width=1,
                stroke_dasharray=num(half),
                stroke_dashoffset=0,
            )
            for x2 in (0, w)
        ]
        b = (begins[1] + item) / clock.dur
        dot = el(
            "circle",
            animate("r", [(0, 0), (begins[1] / clock.dur, 0), (b, 2.5)], clock, ease=True),
            cx=half,
            cy=y,
            r=2.5,
            fill=ink,
        )
        art.body.append(el("g", veil(clock), *sides, dot))
        return art
    seg = min(220.0, w * 0.3)
    clock = c.cycle(3.6 if c.preset.name == "medium" else 10.0, distance=w + seg)
    art.body += [
        el("line", x1=0, y1=y, x2=w, y2=y, stroke=NEUTRAL, stroke_width=1),
        el("circle", cx=w / 2, cy=y, r=2.5, fill=ink),
        el(
            "rect",
            move("translate", [(0, (0, 0)), (1, (w + seg, 0))], clock),
            x=-seg,
            y=y - 1,
            width=seg,
            height=2,
            fill=c.url("pulse"),
        ),
    ]
    return art


def kind_badge(c: Ctx) -> Art:
    """Two-part pill badge (label and value) with a status dot and a shine sweep."""
    spec = spec_of(c, "value") if not isinstance(c.data, str) else {"value": c.data}
    value = spec.get("value", "")
    if isinstance(value, list):
        value = value[0] if value else ""
    value = text_of(value, "badge value", 40)
    label = text_of(spec.get("label", ""), "badge label", 40)
    dot = bool(spec.get("dot", True))
    color = c.tone(spec.get("tone"))
    h = c.height or 28
    size, padx = 11, 12
    lw = text_width(label.upper(), size, "mono", MONO_LS) + 2 * padx if label else 0
    vw = text_width(value.upper(), size, "mono", MONO_LS) + 2 * padx + (12 if dot else 0)
    w = c.width or math.ceil(lw + vw)
    if c.width:
        lw = min(lw, w * 0.5)
        vw = w - lw
    p = c.theme
    art = Art(
        w,
        h,
        c.title or (f"{label}: {value}" if label else value),
        f"Badge: {label} {value}".strip(),
    )
    art.defs += [
        el("clipPath", el("rect", width=w, height=h, rx=h / 2), id=c.id("pill")),
        el(
            "linearGradient",
            el("stop", offset=0, stop_color="#ffffff", stop_opacity=0),
            el("stop", offset=0.5, stop_color="#ffffff", stop_opacity=p.shine),
            el("stop", offset=1, stop_color="#ffffff", stop_opacity=0),
            id=c.id("shine"),
            x1=0,
            x2=1,
        ),
    ]
    one = c.one_shot
    if one:
        clock, begins, item = c.entrance(2)
        sweep = (begins[1] / clock.dur, (begins[1] + item) / clock.dur)
    else:
        clock = c.cycle(4.5 if c.preset.name == "medium" else 10.0, distance=w + 80)
        sweep = (0.0, min(0.35, 1.6 / clock.dur))
    ty = h / 2 + 4
    if p.transparent:  # the page shows through: text is tuned to the theme's own page
        label_fill, value_fill = p.card, alpha(color, 0.14)
        label_ink, value_ink = c.legible(p.dim, label_fill), c.legible(color, value_fill)
        dot_ink = color
    else:  # an opaque pill carries its own contrast onto any page, dark or light
        label_fill = composite(p.card, p.bg)
        value_fill = composite(alpha(color, 0.14), p.bg)
        label_ink, value_ink = tune(p.dim, (label_fill,)), tune(color, (value_fill,))
        dot_ink = tune(color, marks=(value_fill,))
    inner = [
        el("rect", width=lw, height=h, fill=label_fill),
        el("rect", x=lw, width=vw, height=h, fill=value_fill),
        el(
            "rect",
            move(
                "translate",
                [(0, (0, 0)), (sweep[0], (0, 0)), (sweep[1], (w + 80, 0)), (1, (w + 80, 0))],
                clock,
                additive="sum",
            ),
            x=-50,
            y=0,
            width=30,
            height=h,
            fill=c.url("shine"),
            transform="skewX(-20)",
        ),
    ]
    vx = lw + padx + (12 if dot else 0)
    parts = [
        el("g", *inner, clip_path=c.url("pill")),
        el(
            "rect",
            x=0.5,
            y=0.5,
            width=w - 1,
            height=h - 1,
            rx=(h - 1) / 2,
            fill="none",
            stroke=alpha(color, 0.45),
        ),
    ]
    if label:
        parts.append(
            mono(
                c,
                fit(label.upper(), lw - 2 * padx + 2, size, "mono", MONO_LS),
                padx,
                ty,
                label_ink,
                size,
            )
        )
    parts.append(
        mono(
            c,
            fit(value.upper(), vw - (vx - lw) - padx + 2, size, "mono", MONO_LS),
            vx,
            ty,
            value_ink,
            size,
        )
    )
    if dot:
        pulse = "" if one else animate("opacity", [(0, 1), (0.5, 0.35), (1, 1)], clock.sub(1.8))
        parts.append(el("circle", pulse, cx=lw + padx + 3, cy=h / 2, r=3.2, fill=dot_ink))
    if one:
        enter = animate(
            "opacity",
            [(0, 0), (begins[0] / clock.dur, 0), ((begins[0] + item) / clock.dur, 1)],
            clock,
            ease=True,
        )
        art.body.append(el("g", veil(clock), el("g", enter, *parts)))
    else:
        art.body += parts
    return art


# ---------------------------------------------------------------- banner and heading

# Text region insets per variant, in layout px: (from the edge the shape hugs, from the far
# edge). The shape hugs the top of a header and the bottom of a footer.
BANNER_INSETS = {
    "wave": (56, 14),
    "waving": (16, 50),
    "slice": (16, 16),
    "rounded": (16, 26),
    "cylinder": (26, 26),
    "speech": (24, 40),
}


def titled_spec(c: Ctx, list_key: str | None = None) -> dict[str, Any]:
    """The data of a kind whose bare string is its title: a dict, {"title": s} for a string,
    {list_key: list} for a list. With no --data, --title alone replaces the sample."""
    if c.data is None:
        return {"title": c.title} if c.title else SAMPLES[c.kind]
    if isinstance(c.data, str):
        return {"title": c.data}
    if isinstance(c.data, list) and list_key:
        return {list_key: c.data}
    if isinstance(c.data, dict):
        return c.data
    raise ForgeError(f"--data for {c.kind} must be a JSON object or a title string")


def rows_of(
    text: str, room: float, size: float, face: str, lines: int, floor: float
) -> tuple[list[str], float]:
    """text wrapped into at most `lines` rows of room px at the largest size from size down
    to floor that keeps every word; a row not even one character fits in is dropped."""
    spacing = MONO_LS if face == "mono" else 0.0
    whole = " ".join(text.split())
    rows = wrap(text, room, size, face, spacing, lines)
    while size > floor and " ".join(rows) != whole:
        size = max(floor, size - 1)
        rows = wrap(text, room, size, face, spacing, lines)
    return [r for r in rows if text_width(r, size, face, spacing) <= room + 0.01], size


def one_size(
    texts: list[str], room: float, size: float, face: str, floor: float
) -> tuple[list[str], float]:
    """Texts that take turns in one place share a size: the largest from size down to floor
    at which the widest fits room; each is then cut to room ("" when nothing fits)."""
    spacing = MONO_LS if face == "mono" else 0.0
    while size > floor and max(text_width(t, size, face, spacing) for t in texts) > room:
        size = max(floor, size - 1)
    return [snug(t, room, size, face, spacing) for t in texts], size


def layered(c: Ctx, color: str, tints: tuple[str, ...], text: bool = True) -> str:
    """color tuned to read on the plain grounds and under every combination of the tint
    layers (4.5:1 as text, 3:1 as a mark), so it holds wherever a drifting layer passes."""
    base = c.text_on if text else c.marks_on
    combos = (combo for k in range(len(tints) + 1) for combo in itertools.combinations(tints, k))
    grounds = tuple(dict.fromkeys(g for combo in combos for g in tinted(base, combo)))
    return tune(color, grounds) if text else tune(color, marks=grounds)


def kind_heading(c: Ctx) -> Art:
    """Numbered section header: a number eyebrow, the title and an accent rule that draws in
    under it, on the theme bg as a full canvas with no frame border. Made to ship as a
    --theme both pair, one per README section.

    Data: {"number": "01", "title": "Projects", "subtitle": "What ships next"}, or a bare
    title string. An integer number is zero-padded to two digits; the eyebrow reads
    "01 / WHAT SHIPS NEXT". Default 840 by 64. The phone layout (320 wide) wraps the
    eyebrow and the title onto two lines each.
    """
    spec = titled_spec(c)
    raw = spec.get("number", "")
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = f"{raw:02d}"
    number = text_of(raw, "heading number", 8)
    title = c.title or text_of(spec.get("title", ""), "heading title", 80)
    subtitle = text_of(spec.get("subtitle", ""), "heading subtitle", 80)
    if not title:
        raise ForgeError("heading needs a title")
    eyebrow = " / ".join(x for x in (number, subtitle.upper()) if x)
    base_w = PHONE_W if c.phone else 840
    w = c.width or base_w

    def lay(s: float, rows: int) -> dict[str, Any]:
        x0 = 18 * s
        room = w - x0 - 12 * s
        ef, tf = c.fs(scaled(11, s)), c.fs(scaled(24, s, 12))
        brow, ef = rows_of(eyebrow, room, ef, "mono", rows, c.fs(scaled(9, s)))
        head, tf = rows_of(title, room, tf, "bold", rows, c.fs(scaled(16, s, 10)))
        y = 14 * s
        brow_y = [y + 0.75 * ef + i * 1.5 * ef for i in range(len(brow))]
        if brow:
            y = brow_y[-1] + 0.25 * ef + 3 * s
        head_y = [y + 0.75 * tf + i * 1.2 * tf for i in range(len(head))]
        if head:
            y = head_y[-1] + 0.25 * tf
        rule = y + 8 * s
        return {
            "x0": x0,
            "ef": ef,
            "tf": tf,
            "brow": list(zip(brow, brow_y, strict=True)),
            "head": list(zip(head, head_y, strict=True)),
            "bar": (12 * s, (head_y[-1] - 4 * s) if head else rule - 8 * s),
            "rule": rule,
            "need": rule + 4 * s,
        }

    rows = 2 if c.phone else 1
    s = layout_scale(w, base_w, c.height, lambda k: lay(k, rows)["need"])
    if c.height is not None and not c.phone:  # a tall canvas: let the title wrap
        rows = max((r for r in (1, 2, 3) if lay(s, r)["need"] <= c.height), default=1)
    m = lay(s, rows)
    h = c.height or m["need"]
    oy = max(0.0, (h - m["need"]) / 2)
    desc = f"Section heading: {' '.join(x for x in (number, title) if x)}"
    art = Art(w, h, title, desc + (f". {subtitle}" if subtitle else ""))
    p = c.theme
    if not p.transparent:
        art.body.append(el("rect", width=w, height=h, fill=p.bg))
    top, low = m["bar"]
    if low > top:
        art.body.append(
            el(
                "rect",
                x=0,
                y=oy + top,
                width=max(4 * s, 2),
                height=low - top,
                rx=max(2 * s, 1),
                fill=c.mark(c.pal.deep),
            )
        )
    ry = oy + m["rule"]
    stroke = max(2 * s, 1.5)
    art.body.append(
        el("line", x1=0, y1=ry, x2=w, y2=ry, stroke=p.panel_stroke, stroke_width=max(s, 1))
    )
    widest = max((text_width(t, m["tf"], "bold") for t, _ in m["head"]), default=0.0)
    end = round(min(w - 8 * s, m["x0"] + widest + 28 * s), 2)
    brow = [mono(c, t, m["x0"], oy + y, c.pal.text, m["ef"]) for t, y in m["brow"]]
    head = [sans(c, t, m["x0"], oy + y, p.ink, m["tf"], "b") for t, y in m["head"]]
    groups = [g for g in (brow, head) if g]
    if c.one_shot:
        clock, begins, item = c.entrance(len(groups) + 1)
        start, draw = begins[-1], item
        layer = [el("g", rise(clock, begins[i], item, dy=6 * s), *g) for i, g in enumerate(groups)]
    else:
        clock = c.cycle(c.preset.base, distance=w)
        start, draw = 0.04 * clock.dur, min(0.3 * clock.dur, 1.2)
        art.body += [t for g in groups for t in g]
        layer = []
    a, b = start / clock.dur, (start + draw) / clock.dur
    r = max(2.6 * s, 1.5)
    layer += [
        el(
            "line",
            animate(
                "stroke-dashoffset", [(0, num(end)), (a, num(end)), (b, 0)], clock, ease=EASE_IN_OUT
            ),
            x1=0,
            y1=ry,
            x2=end,
            y2=ry,
            stroke=c.pal.ink,
            stroke_width=stroke,
            stroke_dasharray=num(end),
            stroke_dashoffset=0,
        ),
        el(
            "circle",
            animate("cx", [(0, 0), (a, 0), (b, end)], clock, ease=EASE_IN_OUT),
            animate("r", [(0, 0), (a, 0), (min(a + 0.05, b), r)], clock),
            cx=end,
            cy=ry,
            r=r,
            fill=c.pal.ink,
        ),
    ]
    art.body.append(el("g", veil(clock), *layer))
    return art


@dataclass(frozen=True)
class Band:
    """Where a banner shape is drawn: the canvas, the layout scale, the edge the shape hugs
    and the clock its layers drift on (they hold still on a one-shot entrance)."""

    w: float
    h: float
    s: float
    footer: bool
    clock: Clock
    drift: bool
    enter: tuple[float, float] = (0.0, 1.0)  # one-shot: cycle fractions the shape builds in

    def y(self, v: float) -> float:
        """A height measured from the edge the shape hugs: the top of a header, the bottom
        of a footer."""
        return round(self.h - v if self.footer else v, 2)


def wave_curve(
    x0: float, x1: float, y: float, amp: float, period: float
) -> tuple[tuple[float, float], list[tuple[tuple[float, float], ...]]]:
    """A sine-like wave around y from x0 to x1, snapped out to whole half periods with the
    phase pinned to x = 0 (crest first): its start and one cubic per half period."""
    half = period / 2
    k0, k1 = math.floor(x0 / half), math.ceil(x1 / half)
    lift = amp / 0.75  # a cubic with both handles at lift peaks at 0.75 of it
    out = []
    for k in range(k0, k1):
        x = k * half
        up = -lift if k % 2 == 0 else lift
        out.append(((x + half / 3, y + up), (x + 2 * half / 3, y + up), (x + half, y)))
    return (k0 * half, y), out


def cubic_length(p0: tuple[float, float], seg: tuple[tuple[float, float], ...]) -> float:
    pts = [p0, *seg]
    prev, total = p0, 0.0
    for i in range(1, 25):
        t = i / 24
        q = tuple(
            (1 - t) ** 3 * pts[0][j]
            + 3 * (1 - t) ** 2 * t * pts[1][j]
            + 3 * (1 - t) * t**2 * pts[2][j]
            + t**3 * pts[3][j]
            for j in (0, 1)
        )
        total += math.dist(prev, q)
        prev = q
    return total


def curve_d(
    start: tuple[float, float],
    segs: list[tuple[tuple[float, float], ...]],
    dx: float = 0.0,
    dy: float = 0.0,
    move: bool = True,
) -> str:
    """Path data for wave_curve() output, shifted by (dx, dy); without move, no leading M."""
    head = f"M{num(start[0] + dx)} {num(start[1] + dy)}" if move else ""
    return head + "".join(
        "C" + " ".join(f"{num(x + dx)} {num(y + dy)}" for x, y in seg) for seg in segs
    )


def drifting(band: Band, frames: list[tuple[float, object]], *parts: str) -> str:
    """A layer group that follows translate frames on the band's clock while it loops."""
    motion = move("translate", frames, band.clock, ease=EASE_IN_OUT) if band.drift else ""
    return el("g", motion, *parts)


def banner_wave(c: Ctx, band: Band) -> tuple[list[str], tuple[str, ...]]:
    """The readme-kit footer: a faint wave with an accent stretch and a dot riding along it,
    off one edge and on at the other; played once, the accent draws the wave in."""
    s, w = band.s, band.w
    y = band.y(34 * s)
    period = max(w / 2, 160 * s)
    seg = 110 * s
    reach = seg + 16 * s  # past both edges, so the dot and the stretch wrap unseen
    start, segs = wave_curve(-reach, w + reach, y, 12 * s, period)
    d = curve_d(start, segs)
    parts = [el("path", d=d, fill="none", stroke=c.theme.panel_stroke, stroke_width=1.2 * s)]
    lengths = [cubic_length((segs[i - 1][2] if i else start), sg) for i, sg in enumerate(segs)]
    total = sum(lengths)
    ink, width, r = c.pal.ink, max(2 * s, 1.5), max(3.5 * s, 2)
    # the dot rests on the half-period node nearest the middle: what a static frame shows
    mid = min(range(len(segs) + 1), key=lambda i: abs(start[0] + i * period / 2 - w / 2))
    mx, my = start[0] + mid * period / 2, y
    if not band.drift:  # one-shot: the accent draws the wave in, the dot lands at the end
        a, b = band.enter
        draw = [(0, num(total)), (a, num(total)), (b, 0)]
        parts += [
            el(
                "path",
                animate("stroke-dashoffset", draw, band.clock, ease=EASE_IN_OUT),
                d=d,
                fill="none",
                stroke=ink,
                stroke_width=width,
                stroke_dasharray=num(total),
                stroke_dashoffset=0,
            ),
            el(
                "circle",
                animate("r", [(0, 0), (b - 0.1 * (b - a), 0), (b, r)], band.clock),
                cx=mx,
                cy=my,
                r=r,
                fill=ink,
            ),
        ]
        return parts, ()
    clock = band.clock.sub(4.0)
    at = sum(lengths[:mid])
    parts += [
        el(
            "path",
            animate("stroke-dashoffset", [(0, num(seg)), (1, num(-total))], clock),
            d=d,
            fill="none",
            stroke=ink,
            stroke_width=width,
            stroke_linecap="round",
            stroke_dasharray=f"{num(seg)} {num(total + seg)}",
            stroke_dashoffset=num(seg - at),
        ),
        el(
            "circle",
            el("animateMotion", path=curve_d(start, segs, -mx, -my), **clock.timing()),
            cx=mx,
            cy=my,
            r=r,
            fill=ink,
        ),
    ]
    return parts, ()


def banner_waving(c: Ctx, band: Band) -> tuple[list[str], tuple[str, ...]]:
    """Three filled wave layers from the hugged edge to just short of the far one, each
    drifting one wavelength per loop (the middle one the other way), with an accent line on
    the front edge; the text sits on the filled part, clear of the edges."""
    s, w, h = band.s, band.w, band.h
    dur = band.clock.dur
    parts, tints = [], []
    # (gap to the far edge, amplitude, opacity, drift px/s, direction), back to front
    layers = ((18, 9, 0.1, 18, -1), (28, 8, 0.14, 26, 1), (38, 7, 0.2, 34, -1))
    for i, (gap, amp, opacity, speed, way) in enumerate(layers):
        period = clamp(speed * s * dur, 120 * s, 520 * s)
        start, segs = wave_curve(0, w + period, band.y(h - gap * s), amp * s, period)
        end = segs[-1][2][0]
        edge = band.y(-1)
        area = f"M0 {num(edge)}L{num(start[0])} {num(start[1])}" + curve_d(start, segs, move=False)
        area += f"L{num(end)} {num(edge)}Z"
        tint = alpha(c.pal.ink, opacity)
        tints.append(tint)
        shapes = [el("path", d=area, fill=tint)]
        if i == len(layers) - 1:
            line = layered(c, c.pal.ink, tuple(tints), text=False)  # it runs on its own layer
            shapes.append(
                el(
                    "path",
                    d=curve_d(start, segs),
                    fill="none",
                    stroke=line,
                    stroke_width=max(1.5 * s, 1),
                )
            )
        frames: list[tuple[float, object]] = [(0, (0, 0)), (1, (-period, 0))]
        if way > 0:
            frames = [(0, (-period, 0)), (1, (0, 0))]
        motion = move("translate", frames, band.clock) if band.drift else ""
        parts.append(el("g", motion, *shapes))
    return parts, tuple(tints)


def banner_slice(c: Ctx, band: Band) -> tuple[list[str], tuple[str, ...]]:
    """Two diagonal slices from the hugged edge, deep on the left and shallow on the right,
    that sway against each other."""
    s, w, h = band.s, band.w, band.h
    reach = 12 * s
    back, front = alpha(c.pal.ink, 0.1), alpha(c.pal.ink, 0.16)
    out = []
    for tint, (left, right), sway, clock in (
        (back, (1.02, 0.36), 6 * s, band.clock),
        (front, (0.74, 0.06), -7 * s, band.clock.sub(band.clock.dur / 2)),
    ):
        far, near = band.y(-reach), (band.y(left * h), band.y(right * h))
        pts = [(-reach, far), (w + reach, far), (w + reach, near[1]), (-reach, near[0])]
        shape = el("polygon", points=" ".join(f"{num(x)},{num(y)}" for x, y in pts), fill=tint)
        frames: list[tuple[float, object]] = [(0, (0, 0)), (0.5, (0, sway)), (1, (0, 0))]
        motion = move("translate", frames, clock, ease=EASE_IN_OUT) if band.drift else ""
        out.append(el("g", motion, shape))
    return out, (back, front)


def banner_rounded(c: Ctx, band: Band) -> tuple[list[str], tuple[str, ...]]:
    """A panel that hangs from the hugged edge with round far corners, two soft orbs drifting
    inside it."""
    s, w, h = band.s, band.w, band.h
    rx = min(22 * s, (h - 12 * s) / 2)
    y0 = -rx if not band.footer else 12 * s
    panel = {"x": 14 * s, "y": y0, "width": w - 28 * s, "height": h - 12 * s + rx, "rx": rx}
    tint, orb_a, orb_b = (alpha(c.pal.ink, a) for a in (0.08, 0.05, 0.045))
    clip = c.id("panel")
    orbs = [
        drifting(
            band,
            [(0, (0, 0)), (0.5, (0.12 * w, band.y(0.1 * h) - band.y(0))), (1, (0, 0))],
            el("circle", cx=0.14 * w, cy=band.y(0.1 * h), r=0.8 * h, fill=orb_a),
        ),
        drifting(
            band,
            [(0, (0, 0)), (0.5, (-0.14 * w, band.y(0) - band.y(0.1 * h))), (1, (0, 0))],
            el("circle", cx=0.9 * w, cy=band.y(1.05 * h), r=0.62 * h, fill=orb_b),
        ),
    ]
    return [
        el("clipPath", el("rect", **panel), id=clip),
        el("rect", **panel, fill=tint, stroke=alpha(c.pal.ink, 0.35)),
        el("g", *orbs, clip_path=c.url("panel")),
    ], (tint, orb_a, orb_b)


def banner_cylinder(c: Ctx, band: Band) -> tuple[list[str], tuple[str, ...]]:
    """A capsule with an end face, and a sheen that rolls along it from the hugged side."""
    s, w, h = band.s, band.w, band.h
    ch = h - 24 * s
    body = {"x": 14 * s, "y": 12 * s, "width": w - 28 * s, "height": ch, "rx": ch / 2}
    tint, sheen = alpha(c.pal.ink, 0.1), alpha(c.pal.ink, 0.14)
    clip, glow = c.id("tube"), c.id("sheen")
    bw = max(0.22 * w, 80 * s)
    sweep: list[tuple[float, object]] = [(0, (0, 0)), (1, (w + bw, 0))]
    if band.footer:
        sweep = [(0, (w + bw, 0)), (1, (0, 0))]
    roll = band.clock.sub(5.0)
    motion = move("translate", sweep, roll) if band.drift else ""
    face = w - 14 * s - ch / 2
    ink = c.pal.ink
    fade = el(
        "linearGradient",
        el("stop", offset=0, stop_color=ink, stop_opacity=0),
        el("stop", offset=0.5, stop_color=ink, stop_opacity=0.14),
        el("stop", offset=1, stop_color=ink, stop_opacity=0),
        id=glow,
        x1=0,
        x2=1,
    )
    return [
        el("defs", el("clipPath", el("rect", **body), id=clip), fade),
        el("rect", **body, fill=tint, stroke=alpha(c.pal.ink, 0.35)),
        el(
            "ellipse",
            cx=face,
            cy=h / 2,
            rx=ch * 0.22,
            ry=ch / 2,
            fill="none",
            stroke=alpha(c.pal.ink, 0.35),
        ),
        el(
            "g",
            el("rect", motion, x=-bw, y=12 * s, width=bw, height=ch, fill=c.url("sheen")),
            clip_path=c.url("tube"),
        ),
    ], (tint, sheen)


def banner_speech(c: Ctx, band: Band) -> tuple[list[str], tuple[str, ...]]:
    """A speech bubble with its tail toward the far edge (the content), over a fainter copy
    that sways behind it."""
    s, w, h = band.s, band.w, band.h
    tail = 16 * s
    x0, x1 = 14 * s, w - 14 * s
    t0, t1 = 10 * s, h - 10 * s - tail  # from the hugged edge
    r = min(18 * s, (t1 - t0) / 2)
    tx = x0 + max(0.12 * w, r + 4 * s)

    def p(x: float, t: float) -> str:
        return f"{num(x)} {num(band.y(t))}"

    d = (
        f"M{p(x0 + r, t0)}H{num(x1 - r)}Q{p(x1, t0)} {p(x1, t0 + r)}V{num(band.y(t1 - r))}"
        f"Q{p(x1, t1)} {p(x1 - r, t1)}H{num(tx + 26 * s)}L{p(tx + 4 * s, t1 + tail)}"
        f"L{p(tx, t1)}H{num(x0 + r)}Q{p(x0, t1)} {p(x0, t1 - r)}V{num(band.y(t0 + r))}"
        f"Q{p(x0, t0)} {p(x0 + r, t0)}Z"
    )
    back, front = alpha(c.pal.ink, 0.06), alpha(c.pal.ink, 0.1)
    rest = (8 * s, band.y(7 * s) - band.y(0))
    swing = (-6 * s, band.y(10 * s) - band.y(0))
    motion = ""
    if band.drift:
        motion = move("translate", [(0, rest), (0.5, swing), (1, rest)], band.clock, ease=True)
    shadow = el(
        "path", motion, d=d, fill=back, transform=f"translate({num(rest[0])} {num(rest[1])})"
    )
    edge = layered(c, c.pal.ink, (back,), text=False)
    return [
        shadow,
        el("path", d=d, fill=front, stroke=edge, stroke_width=max(1.5 * s, 1)),
    ], (back, front)


BANNER_SHAPES: dict[str, Callable[[Ctx, Band], tuple[list[str], tuple[str, ...]]]] = {
    "wave": banner_wave,
    "waving": banner_waving,
    "slice": banner_slice,
    "rounded": banner_rounded,
    "cylinder": banner_cylinder,
    "speech": banner_speech,
}


def kind_banner(c: Ctx) -> Art:
    """Header or footer banner: a kicker, a title and lines that take turns under it, over a
    shape from --variant. wave (default) is a faint wave with a dot riding it; waving,
    slice, rounded, cylinder and speech are tinted shape layers that drift on a seamless
    loop. The shape hugs the top of a header and the bottom of a footer, and every text
    color reaches 4.5:1 under any mix of its layers.

    Data: {"kicker": "Open source", "title": "Northwind", "subtitle": "Inventory for small
    shops", "lines": ["Works offline", "MIT licensed"], "section": "header"}; a bare string
    is the title, a bare list the lines. The subtitle leads the lines; with no title the
    lines take the title's place (the footer look). Default 840 by 160 for a header and 840
    by 150 for a footer; the phone layout (320 wide) wraps the title and the subtitle onto
    two lines each.
    """
    spec = titled_spec(c, "lines")
    kicker = text_of(spec.get("kicker", ""), "banner kicker", 40)
    title = c.title or text_of(spec.get("title", ""), "banner title", 60)
    subtitle = text_of(spec.get("subtitle", ""), "banner subtitle", 90)
    lines = [
        text_of(t, "banner line", 90)
        for t in need_list(spec.get("lines", []), "banner lines", 6, 0)
    ]
    lines = [t for t in lines if t]
    section = spec.get("section", "header")
    if section not in ("header", "footer"):
        raise ForgeError(f"banner section must be header or footer, got {section!r}")
    variant = c.variant or "wave"
    if variant not in BANNER_SHAPES:
        raise ForgeError(
            f"banner variant must be one of {', '.join(BANNER_SHAPES)}, got {variant!r}"
        )
    if title:
        head, tail = [title], [t for t in (subtitle, *lines) if t]
    else:
        head, tail = lines or [subtitle], [subtitle] if lines and subtitle else []
    head = [t for t in head if t]
    if not head:
        raise ForgeError("banner needs a title, a subtitle or lines")
    footer = section == "footer"
    base_w = PHONE_W if c.phone else 840
    base_h = 150 if footer else 160
    w = c.width or base_w
    edge_in, far_in = BANNER_INSETS[variant]
    side = {"cylinder": 14 + 0.3 * base_h, "rounded": 34, "speech": 34}.get(variant, 28)
    big = (24 if footer else 26) if c.phone else (30 if footer else 34)

    def lay(s: float, rows: int) -> dict[str, Any]:
        room = w - 2 * side * s
        kf, hf, tf = c.fs(scaled(10, s)), c.fs(scaled(big, s, 14)), c.fs(scaled(16, s))
        low = c.fs(scaled(11 if c.phone else 12, s))  # the tail shrinks to this first
        kick = [snug(kicker.upper(), room, kf, "mono", MONO_LS)] if kicker else []
        kick = [k for k in kick if k]
        if len(head) > 1:
            heads, hf = one_size(head, room, hf, "bold", c.fs(scaled(18, s, 10)))
            heads = [[t] for t in heads if t]
        else:
            got, hf = rows_of(head[0], room, hf, "bold", rows, c.fs(scaled(18, s, 10)))
            heads = [got] if got else []
        if len(tail) > 1:
            tails, tf = one_size(tail, room, tf, "sans", low)
            tails = [[t] for t in tails if t]
        elif tail:
            got, tf = rows_of(tail[0], room, tf, "sans", rows, low)
            tails = [got] if got else []
        else:
            tails = []
        y, ys = 0.0, {}
        if kick:
            ys["kick"] = [0.75 * kf]
            y = kf + 10 * s
        if heads:
            ys["head"] = [y + 0.75 * hf + i * 1.12 * hf for i in range(len(heads[0]))]
            y = ys["head"][-1] + 0.25 * hf
        if tails:
            y += 9 * s
            ys["tail"] = [y + 0.75 * tf + i * 1.4 * tf for i in range(len(tails[0]))]
            y = ys["tail"][-1] + 0.25 * tf
        return {
            "kf": kf,
            "hf": hf,
            "tf": tf,
            "kick": kick,
            "heads": heads,
            "tails": tails,
            "ys": ys,
            "block": y,
            "need": (edge_in + far_in) * s + y,
        }

    rows = 2 if c.phone else 1
    s = layout_scale(w, base_w, c.height, lambda k: lay(k, rows)["need"])
    if c.height is not None and not c.phone:
        rows = 2 if lay(s, 2)["need"] <= c.height else 1
    m = lay(s, rows)
    h = c.height or max(round(base_h * s, 2), m["need"])
    top = (far_in if footer else edge_in) * s
    oy = top + max(0.0, (h - m["need"]) / 2)
    texts = [kicker, *head, *tail]
    art = Art(
        w, h, title or head[0], "Banner: " + ". ".join(t.rstrip(".") for t in texts if t) + "."
    )
    p = c.theme
    if not p.transparent:
        art.body.append(el("rect", width=w, height=h, fill=p.bg))

    slots = [k for k in ("kick", "head", "tail") if k in m["ys"]]
    if c.one_shot:
        clock, begins, item = c.entrance(1 + len(slots))
        enter = (begins[0] / clock.dur, (begins[-1] + item) / clock.dur)
    else:
        turns = max(len(m["heads"]), len(m["tails"]), 1)
        clock, begins, item, enter = c.cycle(turns * 3.0, distance=w), [], 0.0, (0.0, 1.0)
    band = Band(w, h, s, footer, clock, drift=not c.one_shot, enter=enter)
    shapes, tints = BANNER_SHAPES[variant](c, band)
    inks = {
        "kick": layered(c, c.pal.text, tints),
        "head": layered(c, p.ink, tints),
        "tail": layered(c, composite(p.text, p.bg), tints),
    }
    turn = {"kick": [m["kick"]], "head": m["heads"], "tail": m["tails"]}
    size = {"kick": m["kf"], "head": m["hf"], "tail": m["tf"]}
    face = {"kick": "m", "head": "b", "tail": "s"}
    groups = []
    for key in slots:
        ys = [oy + y for y in m["ys"][key]]
        attrs = {
            "class_": c.cls(face[key]),
            "x": w / 2,
            "fill": inks[key],
            "font_size": size[key],
            "text_anchor": "middle",
        }
        texts = turn[key]
        if len(texts) > 1 and not c.one_shot:  # one line at a time, on the shared clock
            groups.append(rotating(c, [t[0] for t in texts], clock, **attrs, y=ys[0]))
        else:
            groups.append(
                [el("text", esc(t), **attrs, y=y) for t, y in zip(texts[0], ys, strict=True)]
            )
    if c.one_shot:
        a, b = enter[0], begins[0] / clock.dur + item / clock.dur
        layer = [el("g", animate("opacity", [(0, 0), (a, 0), (b, 1)], clock, ease=True), *shapes)]
        layer += [
            el("g", rise(clock, begins[i + 1], item, dy=6 * s), *g) for i, g in enumerate(groups)
        ]
        art.body.append(el("g", veil(clock), *layer))
    else:
        art.body += shapes
        art.body += [t for g in groups for t in g]
    return art


# ---------------------------------------------------------------- timeline


def timeline_items(spec: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for i, raw in enumerate(need_list(spec.get("items"), "timeline items", 12)):
        if not isinstance(raw, dict):
            raise ForgeError(f"timeline item {i} must be an object with start and title")
        start = text_of(raw.get("start", ""), f"timeline item {i} start", 20)
        title = text_of(raw.get("title", ""), f"timeline item {i} title", 60)
        if not start or not title:
            raise ForgeError(f"timeline item {i} needs a start and a title")
        end = raw.get("end")
        end = "" if end in (None, "") else text_of(end, f"timeline item {i} end", 20)
        current = raw.get("current", False)
        if not isinstance(current, bool):
            raise ForgeError(f"timeline item {i} current must be true or false")
        if end:
            when = f"{start} - {end}"
        else:
            when = f"{start} - now" if current else start
        items.append(
            {
                "when": when,
                "title": title,
                "subtitle": text_of(raw.get("subtitle", ""), f"timeline item {i} subtitle", 80),
                "current": current,
            }
        )
    return items


@dataclass
class Rail:
    """A laid-out timeline: the height it needs, the rail path and each item's geometry."""

    height: float
    path: str
    length: float
    nodes: list[tuple[float, float, float]]  # x, y and fraction along the rail
    labels: list[list[str]]


def timeline_rail(
    c: Ctx,
    items: list[dict[str, Any]],
    title: str,
    w: float,
    s: float,
    subs: bool,
    vertical: bool,
    oy: float = 0.0,
) -> Rail:
    """Lay the timeline out at scale s, shifted down by oy (height excludes the shift)."""
    p = c.theme
    n = len(items)
    pad = 24 * s
    top = oy + pad + (scaled(10, s) + 16 * s if title else 0)
    df, tf, sf = scaled(9, s), scaled(13, s, 8), scaled(11, s)
    r = scaled(6, s, 3)
    nodes: list[tuple[float, float, float]] = []
    labels: list[list[str]] = []
    if c.phone:  # the rail down the left, each item's date over its wrapped title and subtitle
        pad, df, tf, sf, r = 16.0, c.fs(9), c.fs(13), c.fs(11), 6.0
        rx, tx = pad + 10, pad + 28
        room = w - pad - tx
        y = oy + pad + (c.fs(10) + 20 if title else 2)
        ys = []
        for it in items:
            ys.append(y + max(df * 0.5, r))
            day = snug(it["when"].upper(), room, df, "mono", MONO_LS)
            out = [mono(c, day, tx, ys[-1] + df * 0.35, c.pal.text, df)] if day else []
            y = ys[-1] + df * 0.35
            for k, line in enumerate(wrap(it["title"], room, tf, lines=2)):
                y += tf * (1.4 if k == 0 else 1.25)
                out.append(sans(c, line, tx, y, p.ink, tf))
            for k, line in enumerate(wrap(it["subtitle"], room, sf, lines=2) if subs else []):
                y += sf * (1.45 if k == 0 else 1.35)
                out.append(sans(c, line, tx, y, p.dim, sf, "r"))
            labels.append(out)
            y += 0.3 * tf + 14
        y0, y1 = ys[0] - 2 * r, ys[-1] + 2 * r
        nodes = [(rx, yc, (yc - y0) / (y1 - y0)) for yc in ys]
        path = f"M{num(rx)} {num(y0)} V{num(y1)}"
        return Rail(max(y - 14, y1) + pad - oy, path, y1 - y0, nodes, labels)
    if vertical:
        widest = max(text_width(it["when"].upper(), df, "mono", MONO_LS) for it in items)
        date_w = min(widest, w * 0.3)
        rx = pad + date_w + 20 * s  # the date ends 18 * s left of the rail, clear of the halo
        tx = rx + 18 * s
        room = w - pad - tx
        row = max(tf * 1.45 + (sf * 1.5 if subs else 0) + 12 * s, 3.2 * r)
        ys = [top + max(0.5 * tf, 1.9 * r) + k * row for k in range(n)]
        y0, y1 = ys[0] - 2 * r, ys[-1] + 2 * r
        for it, y in zip(items, ys, strict=True):
            nodes.append((rx, y, (y - y0) / (y1 - y0)))
            out = []
            day = snug(it["when"].upper(), date_w, df, "mono", MONO_LS)
            if day:
                out.append(
                    mono(c, day, rx - 18 * s, y + df * 0.35, c.pal.text, df, text_anchor="end")
                )
            name = snug(it["title"], room, tf)
            if name:
                out.append(sans(c, name, tx, y + tf * 0.35, p.ink, tf))
            sub = snug(it["subtitle"], room, sf) if subs else ""
            if sub:
                out.append(sans(c, sub, tx, y + tf * 0.35 + sf * 1.5, p.dim, sf, "r"))
            labels.append(out)
        bottom = ys[-1] + tf * 0.35 + (sf * 1.8 if subs else tf * 0.3)
        path = f"M{num(rx)} {num(y0)} V{num(y1)}"
        return Rail(max(bottom, y1) + pad - oy, path, y1 - y0, nodes, labels)
    lines = [df, df + tf * 1.45, df + tf * 1.45 + sf * 1.45]
    stack = lines[2] + 0.3 * sf if subs else lines[1] + 0.3 * tf
    gap = 16 * s
    slot = (w - 2 * pad) / n
    alternate = n >= 3 and slot < 150 * s
    ry = top + (gap + stack if alternate else 2 * r)
    for k, it in enumerate(items):
        x = pad + slot * (k + 0.5)
        nodes.append((x, ry, (x - pad) / (w - 2 * pad)))
        room = min((2 * slot if alternate else slot) - 14 * s, 2 * (min(x, w - x) - 8 * s))
        base = ry - gap - stack if alternate and k % 2 else ry + gap
        out = []
        day = snug(it["when"].upper(), room, df, "mono", MONO_LS)
        if day:
            out.append(mono(c, day, x, base + lines[0], c.pal.text, df, text_anchor="middle"))
        name = snug(it["title"], room, tf)
        if name:
            out.append(sans(c, name, x, base + lines[1], p.ink, tf, text_anchor="middle"))
        sub = snug(it["subtitle"], room, sf) if subs else ""
        if sub:
            out.append(sans(c, sub, x, base + lines[2], p.dim, sf, "r", text_anchor="middle"))
        labels.append(out)
    path = f"M{num(pad)} {num(ry)} H{num(w - pad)}"
    return Rail(ry + gap + stack + pad - oy, path, w - 2 * pad, nodes, labels)


def kind_timeline(c: Ctx) -> Art:
    """Career or history rail: it draws in, each node arrives as the rail reaches it, and the
    current item pulses while the loop holds.

    Horizontal by default, labels alternating above and below when the rail is dense.
    --variant vertical (the default under 400 px wide or on a canvas taller than wide) runs
    the rail down the left with the text beside each node. A phone layout is always
    vertical: each date sits over its title and subtitle, which wrap onto a second line
    instead of being cut.
    """
    spec = spec_of(c, "items")
    items = timeline_items(spec)
    title = c.title or (text_of(spec["title"], "timeline title") if spec.get("title") else "")
    wide = c.width or 840
    tall = c.height is not None and c.height > wide
    variant = c.variant or ("vertical" if wide < 400 or tall else "horizontal")
    if variant not in ("horizontal", "vertical"):
        raise ForgeError(f"timeline variant must be horizontal or vertical, got {variant!r}")
    vertical = variant == "vertical" or c.phone
    base_w = 560 if vertical else 840
    w = c.width or base_w
    subs = any(it["subtitle"] for it in items)

    def need(k: float) -> float:
        return timeline_rail(c, items, title, w, k, subs, vertical).height

    if c.phone:  # text keeps its phone size, so a short --height drops subtitles, then fails
        s = 1.0
        if c.height is not None and subs and need(s) > c.height:
            subs = False
        if c.height is not None and need(s) > c.height:
            raise ForgeError(
                f"timeline on a phone needs a height of at least {math.ceil(need(s))}, "
                f"got {num(c.height)}; drop --height or list fewer items"
            )
    else:
        s = layout_scale(w, base_w, c.height, need)
        if c.height is not None and subs and need(s) > c.height:
            subs = False  # no room for second lines: drop them before shrinking further
            s = layout_scale(w, base_w, c.height, need)
    lay = timeline_rail(c, items, title, w, s, subs, vertical)
    h = c.height or lay.height
    oy = max(0.0, (h - lay.height) / 2)
    if oy:
        lay = timeline_rail(c, items, title, w, s, subs, vertical, oy)
    desc = "; ".join(
        f"{it['when']} {it['title']}"
        + (f", {it['subtitle']}" if it["subtitle"] else "")
        + (" (current)" if it["current"] else "")
        for it in items
    )
    art = Art(w, h, title or "Timeline", "Timeline: " + desc)
    p = c.theme
    frame(c, art, rx=clamp(14 * s, 6, 24))
    regular(c, art)
    if title:
        hf = scaled(10, s)
        pad = 16 if c.phone else 24 * s
        heading(c, art, title, x=pad, y=oy + pad + c.fs(hf) + (4 if c.phone else 0), size=hf)
    n = len(items)
    if c.one_shot:
        q = c.preset
        start = 0.1 if q.name == "short" else 0.0
        item = round(q.item * 0.8, 3)
        draw = round(max(q.total - start - item - 0.05, 0.1), 3)
        total = round(start + draw + item, 3)
        clock = Clock(PRESETS["medium"].fit(total + 2.4), True) if c.loop else Clock(total, False)
    else:
        clock = c.cycle(4.0 + 0.8 * n, distance=lay.length)
        start = 0.04 * clock.dur
        draw, item = min(0.3 * clock.dur, 2.6), min(0.08 * clock.dur, 0.5)
    d = clock.dur
    ink = c.pal.ink
    r, stroke = scaled(6, s, 3), scaled(2, s, 1.2)
    length = num(lay.length)
    # the rail stops short of each node, so hollow nodes need no fill to hide it
    holes = [el("circle", cx=x, cy=y, r=r, fill="#000") for x, y, _ in lay.nodes]
    art.defs.append(
        el(
            "mask",
            el("rect", width=w, height=h, fill="#fff"),
            *holes,
            id=c.id("rail"),
            maskUnits="userSpaceOnUse",
            x=0,
            y=0,
            width=w,
            height=h,
        )
    )
    rail = c.url("rail")
    art.body.append(
        el("path", d=lay.path, fill="none", stroke=p.panel_stroke, stroke_width=stroke, mask=rail)
    )
    layer = [
        el(
            "path",
            animate(
                "stroke-dashoffset",
                [(0, length), (start / d, length), ((start + draw) / d, 0)],
                clock,
            ),
            d=lay.path,
            fill="none",
            stroke=ink,
            stroke_width=stroke,
            stroke_dasharray=length,
            stroke_dashoffset=0,
            mask=rail,
        )
    ]
    for it, (x, y, pos), texts in zip(items, lay.nodes, lay.labels, strict=True):
        at = round(max(0.0, start + draw * pos - item * 0.25), 3)
        a, b = at / d, (at + item) / d
        if it["current"]:
            pulse = ""
            if clock.loop:
                beat = clock.sub(2.2)
                pulse = animate("r", [(0, r * 1.2), (1, r * 2.8)], beat, ease=True) + animate(
                    "opacity", [(0, 0.8), (1, 0)], beat, ease=True
                )
            dots = [
                el(
                    "circle",
                    pulse,
                    cx=x,
                    cy=y,
                    r=r * 1.8,
                    fill="none",
                    stroke=ink,
                    stroke_width=stroke * 0.75,
                    opacity=0.45,
                ),
                el("circle", cx=x, cy=y, r=r, fill=ink),
            ]
        else:
            dots = [
                el("circle", cx=x, cy=y, r=r, fill="none", stroke=ink, stroke_width=stroke),
                el("circle", cx=x, cy=y, r=r * 0.4, fill=ink),
            ]
        layer.append(el("g", animate("opacity", [(0, 0), (a, 0), (b, 1)], clock, ease=True), *dots))
        if texts:
            layer.append(el("g", rise(clock, at, item, dy=6 * s), *texts))
    art.body.append(el("g", veil(clock), *layer))
    return art


# ---------------------------------------------------------------- stats and streak

CARD_W, CARD_H = 495, 195  # two cards side by side fill an 880 px README row
STREAK_SPAN = 3660  # days; ten years of contributions
STREAK_LABELS = ("Total contributions", "Current streak", "Longest streak")


def glyph_at(name: str, x: float, y: float, size: float, color: str) -> str:
    """glyph() at any size through one matrix(): below 16 px its scale(0.x) reads as
    scale(0) to the poster check in tests/poster.py."""
    k = num(size / 16, 4)
    return el("g", glyph(name, 0, 0, 16, color), transform=f"matrix({k} 0 0 {k} {num(x)} {num(y)})")


def stats_rows(spec: dict[str, Any]) -> list[dict[str, str]]:
    rows = []
    for i, raw in enumerate(need_list(spec.get("rows"), "stats rows", 6)):
        if not isinstance(raw, dict):
            raise ForgeError(f"stats row {i} must be an object with label and value")
        name = raw.get("glyph")
        if name not in (None, "") and (not isinstance(name, str) or name not in GLYPHS):
            raise ForgeError(f"stats row {i} glyph must be one of {', '.join(GLYPHS)}")
        label = text_of(raw.get("label", ""), f"stats row {i} label", 40)
        value = text_of(raw.get("value", ""), f"stats row {i} value", 16)
        if not label or not value:
            raise ForgeError(f"stats row {i} needs a label and a value")
        rows.append({"label": label, "value": value, "glyph": name or ""})
    return rows


def stats_grade(spec: dict[str, Any]) -> tuple[str, float] | None:
    raw = spec.get("grade")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ForgeError("stats grade must be an object with label and value")
    label = text_of(raw.get("label", ""), "stats grade label", 6)
    value = number_of(raw.get("value", 0), "stats grade value")
    if not label:
        raise ForgeError("stats grade needs a label like A+")
    if not 0 <= value <= 1:
        raise ForgeError(f"stats grade value must be between 0 and 1, got {value:g}")
    return label, value


def kind_stats(c: Ctx) -> Art:
    """Summary card: a title, up to six rows of glyph, label and value, and a grade ring on
    the right. The rows enter staggered while the ring draws in to the grade value; values
    are static text shown as given (no count-up).

    Data: {"title": "Open source", "rows": [{"label": "Stars", "value": "1.2k", "glyph":
    "star"}, ...], "grade": {"label": "A+", "value": 0.86}}. A bare list is the rows. glyph
    is one of GLYPHS and optional; without a grade the rows take the full width.
    """
    spec = spec_of(c, "rows")
    rows = stats_rows(spec)
    grade = stats_grade(spec)
    title = c.title or (text_of(spec["title"], "stats title") if spec.get("title") else "")
    n = len(rows)
    glyphs = any(r["glyph"] for r in rows)
    w = c.width or CARD_W

    def lay(s: float) -> dict[str, float]:
        pad = 22 * s
        hf = c.fs(scaled(10, s))
        lf = c.fs(scaled(12.5, s))
        vf = max(c.fs(scaled(13.5, s)), lf * 1.08)
        top = pad + (hf + 16 * s if title else 0)
        step = vf * 1.85
        if not c.phone:  # six rows tighten to keep the card CARD_H tall
            step = clamp((CARD_H * s - top - pad) / n, vf * 1.5, step)
        dia = (max(92 * s, 72) if c.phone else 92 * s) if grade else 0.0
        body = max(n * step, dia)
        return dict(
            pad=pad,
            hf=hf,
            lf=lf,
            vf=vf,
            top=top,
            step=step,
            dia=dia,
            body=body,
            need=top + body + pad,
        )

    s = layout_scale(w, CARD_W, c.height, lambda k: lay(k)["need"])
    m = lay(s)
    h = c.height or max(CARD_H * s, m["need"])
    bw = min(w, CARD_W * s)
    ox, oy = (w - bw) / 2, max(0.0, (h - m["need"]) / 2)
    pad, lf, vf, step, dia = m["pad"], m["lf"], m["vf"], m["step"], m["dia"]
    left, right = ox + pad, ox + bw - pad
    desc = "; ".join(f"{r['label']} {r['value']}" for r in rows)
    if grade:
        desc += f"; grade {grade[0]} ({math.floor(round(grade[1] * 100, 6))}%)"
    art = Art(w, h, title or "Stats", "Stats: " + desc)
    p = c.theme
    frame(c, art, rx=clamp(14 * s, 6, 24))
    if title:
        heading(c, art, title, x=left, y=oy + pad + m["hf"], size=m["hf"])
    clock, begins, item = paced(c, n + 1, distance=w)
    d = clock.dur
    layer = []
    cy = oy + m["top"] + m["body"] / 2
    ends = right
    if grade:
        sw = max(dia * 0.085, 2.0)
        r = dia / 2 - sw / 2
        cx = right - dia / 2 - 8 * s
        ends = cx - dia / 2 - 22 * s
        circ = 2 * math.pi * r
        art.body.append(
            el(
                "circle",
                cx=cx,
                cy=cy,
                r=r,
                fill="none",
                stroke=p.panel_stroke,
                stroke_width=sw,
                opacity=0.6,
            )
        )
        if grade[1] > 0:
            arc = num(circ * grade[1])
            a, b = begins[0] / d, (begins[n] + item) / d
            layer.append(
                el(
                    "circle",
                    animate(
                        "stroke-dashoffset", [(0, arc), (a, arc), (b, 0)], clock, ease=EASE_IN_OUT
                    ),
                    cx=cx,
                    cy=cy,
                    r=r,
                    fill="none",
                    stroke=c.pal.ink,
                    stroke_width=sw,
                    stroke_linecap="round",
                    stroke_dasharray=f"{arc} {num(circ)}",
                    stroke_dashoffset=0,
                    transform=f"rotate(-90 {num(cx)} {num(cy)})",
                )
            )
        size = c.fs(scaled(26, s))
        mark, size = shrink(grade[0], 2 * r - sw - 8 * s, size, "bold", c.fs(FONT_FLOOR))
        if mark:
            label = sans(c, mark, cx, cy + size * 0.35, p.ink, size, "b", text_anchor="middle")
            layer.append(el("g", rise(clock, begins[n], item, dy=4 * s), label))
    gsz = lf * 1.12
    tx = left + (gsz + 9 * s if glyphs else 0)
    y0 = cy - n * step / 2
    for k, row in enumerate(rows):
        mid = y0 + step * (k + 0.5)
        parts = []
        if row["glyph"]:
            parts.append(glyph_at(row["glyph"], left, mid - gsz / 2, gsz, c.pal.ink))
        value = snug(row["value"], ends - tx, vf, "bold")
        if value:
            parts.append(sans(c, value, ends, mid + vf * 0.35, p.ink, vf, "b", text_anchor="end"))
        room = ends - tx - text_width(value, vf, "bold") - 12 * s
        name = snug(row["label"], room, lf)
        if name:
            parts.append(sans(c, name, tx, mid + lf * 0.35, p.text, lf))
        if parts:
            layer.append(el("g", rise(clock, begins[k], item, dy=6 * s), *parts))
    art.body.append(el("g", veil(clock), *layer))
    return art


def streaks(counts: list[float]) -> tuple[int, int, int, int]:
    """Current and longest run of days with a contribution, each with the index it ends on
    (-1 for no run).

    The rule is streaks() from the same author's github-stats-card-action (MIT), so the
    two tools agree: the last day is today, which may still be empty; only an empty
    yesterday breaks the current streak. Of runs that tie for longest, the latest wins.
    """
    longest = run = 0
    longest_end = -1
    for i, count in enumerate(counts):
        run = run + 1 if count else 0
        if run and run >= longest:
            longest, longest_end = run, i
    end = len(counts) - 2 if counts and counts[-1] == 0 else len(counts) - 1
    current = 0
    for count in reversed(counts[: end + 1]):
        if not count:
            break
        current += 1
    return current, end if current else -1, longest, longest_end


def day_text(day: date, year: bool = True) -> str:
    return f"{MONTHS[day.month - 1]} {day.day}" + (f", {day.year}" if year else "")


def span_texts(a: date, b: date) -> list[str]:
    """The date range a to b, longest wording first; the card shows the first that fits."""
    if a == b:
        return [day_text(a), day_text(a, False)]
    start, end = day_text(a, False), day_text(b)
    if a.year == b.year:
        return [f"{start} - {end}", f"{start} - {day_text(b, False)}"]
    month = f"{MONTHS[a.month - 1]} {a.year} - {MONTHS[b.month - 1]} {b.year}"
    short = [f"{start} - {end}"] if (b - a).days < 300 else []  # the year is plain from b
    return [f"{day_text(a)} - {end}", *short, month]


def first_fit(options: list[str], room: float, size: float, face: str = "sans") -> str:
    """The first option that fits room at size, else the last one cut to fit."""
    for text in options:
        if text_width(text, size, face) <= room:
            return text
    return snug(options[-1], room, size, face) if options else ""


def streak_panels(spec: dict[str, Any]) -> list[tuple[str, list[str]]]:
    """(number, range wordings) for total, current and longest, from given numbers or from
    a contributions data set read through calendar_days()."""
    if "days" in spec or "counts" in spec:
        days = calendar_days(spec)
        first, last = min(days), max(days)
        span = (last - first).days + 1
        if span > STREAK_SPAN:
            raise ForgeError(f"streak data spans {span} days; the most is {STREAK_SPAN}")
        counts = [days.get(first + timedelta(days=k), 0.0) for k in range(span)]
        current, current_end, longest, longest_end = streaks(counts)

        def run(length: int, end: int) -> list[str]:
            b = first + timedelta(days=end)
            return span_texts(b - timedelta(days=length - 1), b) if length else []

        return [
            (fmt_count(sum(counts)), span_texts(first, last)),
            (fmt_count(current), run(current, current_end) or span_texts(last, last)),
            (fmt_count(longest), run(longest, longest_end)),
        ]
    if not any(key in spec for key in ("total", "current", "longest")):
        raise ForgeError(
            "streak data needs total, current and longest, or contributions as days: "
            "[{date, count}, ...] or start and counts"
        )
    out = []
    for key in ("total", "current", "longest"):
        if key not in spec:
            raise ForgeError(f"streak data needs {key} next to the other two numbers")
        value = count_of(spec[key], f"streak {key}")
        if key != "total" and not value.is_integer():
            raise ForgeError(f"streak {key} must be a whole number of days, got {value:g}")
        span = spec.get(f"{key}_range")
        span = "" if span in (None, "") else text_of(span, f"streak {key}_range", 40)
        out.append((fmt_count(value), [span] if span else []))
    return out


def kind_streak(c: Ctx) -> Art:
    """Streak card in three panels: total contributions with its date range, the current
    streak as a big number in a ring under a flame (the one highlight), and the longest
    streak with its range. The panels rise in turn, the ring draws in and the flame lands
    in its gap. Under 400 px wide, and on a phone, the current streak sits on top with
    total and longest side by side under it.

    Data: given numbers {"total": 1284, "total_range": "Oct 5, 2025 - Present", "current":
    12, "current_range": "Sep 29 - Oct 10", "longest": 41, "longest_range": "Mar 2 - Apr
    11"} (the ranges are optional text), or contributions in the calendar format ({"days":
    [{"date", "count"}, ...]} or {"start", "counts"}): the streaks then follow streaks(),
    with the last day as today, and the ranges come from the dates.
    """
    spec = spec_of(c, "days")
    panels = streak_panels(spec)
    title = c.title or (text_of(spec["title"], "streak title") if spec.get("title") else "")
    w = c.width or CARD_W
    stacked = c.phone or w < 400
    base_w = PHONE_W if stacked else CARD_W

    def lay(s: float) -> dict[str, float]:
        pad = 20 * s
        hf = c.fs(scaled(10, s))
        nf, lf, rf = c.fs(scaled(26, s)), c.fs(scaled(12, s)), c.fs(scaled(10.5, s))
        dia, flame = 88 * s, 20 * s
        sw = max(dia * 0.075, 2.0)
        top = pad + (hf + 14 * s if title else 0)
        cy = top + flame / 2 + dia / 2 - sw / 2
        label = cy + dia / 2 + 8 * s + lf
        low = label + rf * 1.55 + rf * 0.35  # the bottom of the current streak's range
        rule = low + 14 * s
        num_y = rule + 14 * s + nf * 0.75 if stacked else cy + nf * 0.35
        side = num_y + 8 * s + lf
        bottom = max(low, side + rf * 1.55 + rf * 0.35)
        return dict(
            pad=pad,
            hf=hf,
            nf=nf,
            lf=lf,
            rf=rf,
            dia=dia,
            flame=flame,
            sw=sw,
            top=top,
            cy=cy,
            label=label,
            low=low,
            rule=rule,
            num=num_y,
            side=side,
            need=bottom + pad,
        )

    s = layout_scale(w, base_w, c.height, lambda k: lay(k)["need"])
    m = lay(s)
    h = c.height or max(0 if stacked else CARD_H * s, m["need"])
    bw = min(w, base_w * s)
    ox, oy = (w - bw) / 2, max(0.0, (h - m["need"]) / 2)
    pad, nf, lf, rf, sw = m["pad"], m["nf"], m["lf"], m["rf"], m["sw"]
    left, right = ox + pad, ox + bw - pad
    cy = oy + m["cy"]
    p = c.theme
    (total, total_span), (current, current_span), (longest, longest_span) = panels

    def days(v: str) -> str:
        return f"{v} day" + ("" if v == "1" else "s")

    def told(span: list[str]) -> str:
        return f" ({span[0]})" if span else ""

    desc = (
        f"Streak: {total} contributions{told(total_span)}; current streak {days(current)}"
        f"{told(current_span)}; longest streak {days(longest)}{told(longest_span)}."
    )
    art = Art(w, h, title or "Contribution streak", desc)
    frame(c, art, rx=clamp(14 * s, 6, 24))
    regular(c, art)
    if title:
        heading(c, art, title, x=left, y=oy + pad + m["hf"], size=m["hf"])
    if stacked:  # hairlines between the panels
        col = (right - left) / 2
        xs = [left + col / 2, (left + right) / 2, left + col * 1.5]
        rooms = [col - 8 * s, right - left, col - 8 * s]
        y, end = oy + m["rule"], oy + m["need"] - pad
        rules = [
            f"M{num(left)} {num(y)} H{num(right)}",
            f"M{num(xs[1])} {num(y + 10 * s)} V{num(end)}",
        ]
    else:
        col = (right - left) / 3
        xs = [left + col * (k + 0.5) for k in range(3)]
        rooms = [col - 8 * s] * 3
        y, end = oy + m["top"] + 4 * s, oy + m["low"]
        rules = [f"M{num(left + col * k)} {num(y)} V{num(end)}" for k in (1, 2)]
    for path in rules:
        art.body.append(el("path", d=path, fill="none", stroke=p.border))
    # the ring leaves a gap at the top for the flame: arc and track start just past it
    dia, flame = m["dia"], m["flame"]
    r = dia / 2 - sw / 2
    circ = 2 * math.pi * r
    gap = flame + 5 * s
    arc = num(circ - gap)
    turn = f"rotate({num(-90 + gap / circ * 180, 3)} {num(xs[1])} {num(cy)})"
    ring = {"cx": xs[1], "cy": cy, "r": r, "fill": "none", "stroke_width": sw, "transform": turn}
    art.body.append(
        el(
            "circle",
            **ring,
            stroke=p.panel_stroke,
            stroke_dasharray=f"{arc} {num(circ)}",
            opacity=0.6,
        )
    )
    clock, begins, item = paced(c, 4, distance=w)
    d = clock.dur
    order = (1, 0, 2) if stacked else (0, 1, 2)  # panel by entrance slot: the top one first
    at = {panel: begins[k] for k, panel in enumerate(order)}
    a, b = at[1] / d, (begins[3] + item) / d
    layer = [
        el(
            "circle",
            animate("stroke-dashoffset", [(0, arc), (a, arc), (b, 0)], clock, ease=EASE_IN_OUT),
            **ring,
            stroke=c.pal.ink,
            stroke_linecap="round",
            stroke_dasharray=f"{arc} {num(circ)}",
            stroke_dashoffset=0,
        )
    ]
    for k, (value, span) in enumerate(panels):
        x, room = xs[k], rooms[k]
        parts = []
        if k == 1:
            inner = 2 * r - sw - 10 * s
            text, size = shrink(value, inner, c.fs(scaled(30, s)), "bold", c.fs(FONT_FLOOR))
            num_y, label_y, ink = cy + size * 0.35, oy + m["label"], c.pal.text
        else:
            text, size = shrink(value, room, nf, "bold", c.fs(FONT_FLOOR))
            num_y, label_y, ink = oy + m["num"], oy + m["side"], p.text
        if text:
            parts.append(sans(c, text, x, num_y, p.ink, size, "b", text_anchor="middle"))
        label = snug(STREAK_LABELS[k], room, lf)
        if label:
            parts.append(sans(c, label, x, label_y, ink, lf, text_anchor="middle"))
        when = first_fit(span, room, rf)
        if when:
            y = label_y + rf * 1.55
            parts.append(sans(c, when, x, y, p.dim, rf, "r", text_anchor="middle"))
        if parts:
            layer.append(el("g", rise(clock, at[k], item, dy=6 * s), *parts))
    spark = glyph_at("flame", xs[1] - flame / 2, cy - r - flame / 2, flame, c.pal.ink)
    layer.append(el("g", rise(clock, begins[3], item, dy=4 * s), spark))
    art.body.append(el("g", veil(clock), *layer))
    return art


# ---------------------------------------------------------------- logos

LOGO_BYTES = 64 * 1024  # per logo: the cap validate_svg.py (SV020) puts on a data: URI
LOGO_TAGS = frozenset(
    (
        "g path rect circle ellipse line polyline polygon defs symbol use clipPath mask pattern "
        "linearGradient radialGradient stop text tspan filter feBlend feColorMatrix "
        "feComposite feDropShadow feFlood feGaussianBlur feMerge feMergeNode feMorphology "
        "feOffset"
    ).split()
)
LOGO_SKIP = frozenset({"title", "desc", "metadata"})  # dropped with their content
LOGO_PAINT = frozenset(
    (
        "fill fill-opacity fill-rule stroke stroke-width stroke-linecap stroke-linejoin "
        "stroke-miterlimit stroke-opacity stroke-dasharray opacity clip-rule color style"
    ).split()
)
LOGO_DROP = re.compile(r"class|role|tabindex|focusable|aria-[\w-]*|data-[\w-]*", re.I)
CSS_URL = re.compile(r"url\(\s*(['\"]?)([^'\")]*)\1\s*\)", re.I)
XLINK_NS = "http://www.w3.org/1999/xlink"


@dataclass
class XNode:
    """One element of a parsed logo: local tag name, raw attributes, children and text."""

    tag: str
    attrs: dict[str, str]
    kids: list[XNode | str] = field(default_factory=list)


def read_file(value: object, what: str) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise ForgeError(f"{what} must be a file path")
    try:
        return Path(value).read_bytes()
    except OSError as exc:
        raise ForgeError(f"{what}: cannot read {value} ({exc.strerror or exc})") from exc


def parse_logo(data: bytes, what: str) -> XNode:
    """Parse logo markup with expat into a small tree. DOCTYPE and ENTITY are refused, and
    elements from other namespaces (editor metadata) are dropped with their content."""
    parser = expat.ParserCreate(namespace_separator=" ")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    stack: list[XNode] = []
    roots: list[XNode] = []
    skip = 0

    def refuse(*_args: object) -> None:
        raise ForgeError(f"{what} has a DOCTYPE or ENTITY declaration; refused")

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal skip
        ns, _, tag = name.rpartition(" ")
        if skip or ns not in ("", SVG_NS):
            skip += 1
            return
        node = XNode(tag, attrs)
        (stack[-1].kids if stack else roots).append(node)
        stack.append(node)

    def end(_name: str) -> None:
        nonlocal skip
        if skip:
            skip -= 1
        else:
            stack.pop()

    def chars(text: str) -> None:
        if stack and not skip:
            stack[-1].kids.append(text)

    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        reason = expat.errors.messages[exc.code]
        raise ForgeError(f"{what} is not well-formed XML: {reason}") from exc
    if not roots or roots[0].tag != "svg":
        raise ForgeError(f"{what} is not an SVG file (its root element must be <svg>)")
    return roots[0]


def raw_el(name: str, attrs: dict[str, str], inner: str = "") -> str:
    """An element whose attribute names were checked already; values are cleaned and escaped."""
    head = "".join(f' {k}="{html.escape(clean(v), quote=True)}"' for k, v in attrs.items())
    return f"<{name}{head}>{inner}</{name}>" if inner else f"<{name}{head}/>"


def logo_attrs(attrs: dict[str, str], ids: set[str], prefix: str, what: str) -> dict[str, str]:
    """A logo element's attributes, checked and with every id, url(#) and href="#" prefixed.

    Editor, ARIA and class attributes are dropped; event handlers, scripted or escaped values
    and any reference that leaves the file are refused.
    """
    out: dict[str, str] = {}
    for key, value in attrs.items():
        ns, _, name = key.rpartition(" ")
        if ns == XLINK_NS and name == "href":
            ns = ""
        if ns or LOGO_DROP.fullmatch(name):
            continue
        low = value.lower()
        if name.lower().startswith("on"):
            raise ForgeError(f"{what} has an event handler ({name}); refused")
        if "\\" in value or any(
            bad in low for bad in ("javascript:", "@import", "expression(", "image-set(")
        ):
            raise ForgeError(f"{what} has a scripted or escaped value in {name}; refused")
        if name == "id":
            if value in ids:
                raise ForgeError(f"{what} repeats the id {value!r}")
            ids.add(value)
            value = prefix + value
        elif name == "href":
            if not value.startswith("#"):
                raise ForgeError(
                    f"{what} links outside the file ({value[:60]}); "
                    "only #id references can be inlined"
                )
            value = f"#{prefix}{value[1:]}"
        elif "url(" in low:
            value = CSS_URL.sub(lambda m: local_url(m, prefix, what), value)
            if re.search(rf"url\((?!#{re.escape(prefix)})", value, re.I):
                raise ForgeError(f"{what} has a url() that cannot be inlined in {name}")
        out[name] = value
    return out


def local_url(m: re.Match[str], prefix: str, what: str) -> str:
    ref = m.group(2).strip()
    if not ref.startswith("#"):
        raise ForgeError(f"{what} references {ref[:60]!r}; only url(#id) can be inlined")
    return f"url(#{prefix}{ref[1:]})"


def logo_markup(node: XNode, ids: set[str], prefix: str, what: str) -> str:
    if node.tag in LOGO_SKIP:
        return ""
    if node.tag not in LOGO_TAGS:
        raise ForgeError(
            f"{what} uses <{node.tag}>, which an inlined logo cannot carry "
            "(shapes, gradients, clip paths, masks, filters and text only)"
        )
    inner = []
    for kid in node.kids:
        if isinstance(kid, XNode):
            inner.append(logo_markup(kid, ids, prefix, what))
        elif node.tag in ("text", "tspan"):
            inner.append(esc(kid))
    return raw_el(node.tag, logo_attrs(node.attrs, ids, prefix, what), "".join(inner))


def view_box(attrs: dict[str, str], what: str) -> str:
    raw = attrs.get("viewBox")
    if raw:
        parts = raw.replace(",", " ").split()
    else:
        size = (attrs.get(k, "").strip().removesuffix("px") for k in ("width", "height"))
        parts = ["0", "0", *size]
    try:
        box = [float(v) for v in parts]
    except ValueError:
        box = []
    if len(box) != 4 or not all(map(math.isfinite, box)) or box[2] <= 0 or box[3] <= 0:
        raise ForgeError(f"{what} needs a viewBox (or a width and height in px)")
    return " ".join(num(v, 3) for v in box)


def logo_symbol(source: object, sym: str, prefix: str, what: str) -> str:
    """An SVG logo (file path or inline <svg> markup) as a <symbol> with prefixed ids."""
    what = f"{what} svg"
    if isinstance(source, str) and source.lstrip().startswith("<"):
        data = source.encode("utf-8")
    else:
        data = read_file(source, what)
    if len(data) > LOGO_BYTES:
        raise ForgeError(
            f"{what} is {len(data) / 1024:.0f} KB; inlined SVG logos are capped at 64 KB"
        )
    root = parse_logo(data, what)
    ids: set[str] = set()
    inner = "".join(logo_markup(k, ids, prefix, what) for k in root.kids if isinstance(k, XNode))
    if not inner:
        raise ForgeError(f"{what} has nothing to draw")
    attrs = logo_attrs(root.attrs, ids, prefix, what)
    paint = {k: v for k, v in attrs.items() if k in LOGO_PAINT}
    head = {"id": sym, "viewBox": view_box(attrs, what)}
    fit_mode = attrs.get("preserveAspectRatio", "")
    if re.fullmatch(r"[A-Za-z ]{1,40}", fit_mode):
        head["preserveAspectRatio"] = fit_mode
    return raw_el("symbol", head, raw_el("g", paint, inner) if paint else inner)


def raster_symbol(source: object, sym: str, what: str) -> str:
    """A PNG or WebP logo as a <symbol> holding one data: URI image in a unit box."""
    what = f"{what} image"
    data = read_file(source, what)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        raise ForgeError(f"{what} must be a PNG or WebP file")
    uri = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    if len(uri) > LOGO_BYTES:
        raise ForgeError(
            f"{what} is {len(data) / 1024:.0f} KB; an embedded image is capped at 64 KB "
            "as a data: URI (about 48 KB of PNG or WebP)"
        )
    image = el("image", href=uri, width=1, height=1, preserveAspectRatio="xMidYMid meet")
    return el("symbol", image, id=sym, viewBox="0 0 1 1")


def logo_pill(
    c: Ctx,
    x: float,
    y: float,
    pw: float,
    ph: float,
    size: float,
    entry: tuple[str, str | None, str | None],
) -> list[str]:
    """One rounded pill: the logo (if any) and the label, centered as a group."""
    label, sym, color = entry
    p = c.theme
    icon, gap, edge = ph * 0.5, ph * 0.22, ph * 0.32
    text = snug(label.upper(), pw - 2 * edge - (icon + gap if sym else 0), size, "mono", MONO_LS)
    group = text_width(text, size, "mono", MONO_LS) + (icon + (gap if text else 0) if sym else 0)
    gx = x + (pw - group) / 2
    out = [
        el(
            "rect",
            x=x + 0.5,
            y=y + 0.5,
            width=pw - 1,
            height=ph - 1,
            rx=(ph - 1) / 2,
            fill=alpha(color, 0.08) if color else p.card,
            stroke=alpha(color, 0.4) if color else p.border,
        )
    ]
    if sym:
        tint = color or p.ink
        out.append(
            el(
                "use",
                href=f"#{sym}",
                x=gx,
                y=y + (ph - icon) / 2,
                width=icon,
                height=icon,
                fill=tint,
                color=tint,
            )
        )
        gx += icon + gap
    if text:
        ink = c.legible(color, alpha(color, 0.08)) if color else c.legible(p.text, p.card)
        out.append(mono(c, text, gx, y + ph / 2 + size * 0.36, ink, size))
    return out


LOGO_PHONE_ROWS = 6  # a longer phone wall ends with a "+N more" pill
Logo = tuple[str, str | None, str | None]  # label, symbol id, color


def logo_rows(
    entries: list[Logo], cols: int, half: float, ph: float, size: float, limit: int
) -> list[tuple[bool, list[Logo]]]:
    """The phone rows of a logo wall as (full width, entries): up to cols (1 or 2) half pills
    a row, and a pill whose label does not fit half the row on a full row of its own. A half
    pill that would sit alone pairs with the next one that fits, so the order moves by at
    most one slot. Past limit rows the wall keeps what fits and ends with a "+N more" pill."""

    def fits(entry: Logo) -> bool:
        room = half - 2 * ph * 0.32 - (ph * 0.72 if entry[1] else 0)
        return cols == 2 and text_width(entry[0].upper(), size, "mono", MONO_LS) <= room

    def pack(shown: list[Logo]) -> list[tuple[bool, list[Logo]]]:
        rows: list[tuple[bool, list[Logo]]] = []
        open_row: list[Logo] | None = None
        for entry in shown:
            if not fits(entry):
                rows.append((True, [entry]))
            elif open_row is None:
                open_row = [entry]
                rows.append((False, open_row))
            else:
                open_row.append(entry)
                open_row = None
        return rows

    keep = len(entries)
    rows = pack(entries)
    while len(rows) > limit and keep > 1:
        keep -= 1
        rows = pack([*entries[:keep], (f"+{len(entries) - keep} more", None, None)])
    return rows


def kind_logos(c: Ctx) -> Art:
    """Logo wall: SVG logos inlined as prefixed <symbol>s, PNG or WebP as data: URIs, and text
    pills for entries without a file.

    A balanced grid with a staggered entrance; --timing ambient scrolls one row as a seamless
    marquee at --speed px/s instead. File paths resolve from the current directory. A phone
    layout draws two columns of pills (a label too long for half the row takes all of it)
    in at most LOGO_PHONE_ROWS rows, the last slot saying how many more there are; its
    marquee keeps the desktop pill size.
    """
    spec = spec_of(c, "items")
    entries: list[tuple[str, str | None, str | None]] = []
    symbols: list[str] = []
    for i, raw in enumerate(need_list(spec.get("items"), "logos items", 24)):
        if isinstance(raw, str):
            raw = {"label": raw}
        if not isinstance(raw, dict):
            raise ForgeError(f"logos item {i} must be an object with a label")
        label = text_of(raw.get("label", ""), f"logos item {i} label", 40)
        if not label:
            raise ForgeError(f"logos item {i} needs a label")
        what = f"logos item {i} ({label})"
        svg, image = raw.get("svg"), raw.get("image")
        if svg and image:
            raise ForgeError(f"{what} takes svg or image, not both")
        sym: str | None = c.id(f"logo{i}")
        if svg:
            symbols.append(logo_symbol(svg, c.id(f"logo{i}"), c.id(f"l{i}-"), what))
        elif image:
            symbols.append(raster_symbol(image, c.id(f"logo{i}"), what))
        else:
            sym = None
        entries.append((label, sym, c.tone(raw["color"]) if raw.get("color") else None))
    title = c.title or (text_of(spec["title"], "logos title") if spec.get("title") else "")
    cols = spec.get("cols")
    if cols is not None:
        cols = int(number_of(cols, "logos cols"))
        if not 1 <= cols <= 8:
            raise ForgeError("logos cols must be between 1 and 8")
    w = c.width or 840
    marquee = c.preset.name == "ambient"
    n = len(entries)

    def lay(s: float) -> tuple[float, float, float, float, int, int, float]:
        pad, gap = (14 if marquee else 16) * s, 12 * s
        size = c.fs(scaled(10, s))
        ph = max(44 * s, size * 2.8)
        top = pad + (scaled(10, s) + 18 * s if title else 0)
        if marquee:
            return pad, gap, size, ph, 1, n, top + ph + pad
        if c.phone:
            pad, gap, ph = 14.0, 10.0, 40.0
            top = pad + (scaled(10, s) + 18 * s if title else 0)
            half = (w - 2 * pad - gap) / 2
            rows = len(logo_rows(entries, min(cols or 2, 2), half, ph, size, limit))
            return pad, gap, size, ph, rows, 2, top + rows * (ph + gap) - gap + pad
        most = cols or max(1, int((w - 2 * pad + gap) // (150 * s + gap)))
        rows = math.ceil(n / most)
        return pad, gap, size, ph, rows, math.ceil(n / rows), top + rows * (ph + gap) - gap + pad

    limit = LOGO_PHONE_ROWS
    if c.phone and c.height is not None:  # a short canvas holds fewer rows
        free = c.height - 28 - (28 if title else 0)
        limit = max(1, min(limit, int((free + 10) // 50)))
    s = 1.0 if c.phone else layout_scale(w, 840, c.height, lambda k: lay(k)[-1])
    pad, gap, size, ph, rows, per_row, need = lay(s)
    h = c.height or need
    oy = max(0.0, (h - need) / 2)
    top = oy + pad + (scaled(10, s) + 18 * s if title else 0)
    names = ", ".join(e[0] for e in entries)
    p = c.theme
    rx = clamp(14 * s, 6, 24)
    art = Art(w, h, title or ("Logo marquee" if marquee else "Logo wall"), "")
    frame(c, art, rx=rx, solid=marquee)
    art.defs += symbols
    if title:
        hf = scaled(10, s)
        heading(c, art, title, x=pad + 4 * s, y=oy + pad + hf + 4 * s, size=hf)
    if not marquee:
        art.desc = "Logo wall: " + names
        cw = (w - 2 * pad - (per_row - 1) * gap) / per_row
        spots: list[tuple[float, float, float, Logo]] = []  # x, y, width, entry
        if c.phone:
            for row, (full, line) in enumerate(
                logo_rows(entries, min(cols or 2, 2), cw, ph, size, limit)
            ):
                y = top + row * (ph + gap)
                if full:
                    spots.append((pad, y, w - 2 * pad, line[0]))
                else:
                    x = pad + (2 - len(line)) * (cw + gap) / 2
                    spots += [(x + k * (cw + gap), y, cw, e) for k, e in enumerate(line)]
        else:
            for k, entry in enumerate(entries):
                row, col = divmod(k, per_row)
                x = pad + (per_row - min(per_row, n - row * per_row)) * (cw + gap) / 2
                x += col * (cw + gap)
                spots.append((x, top + row * (ph + gap), cw, entry))
        clock, begins, item = paced(c, len(spots), distance=w)
        pills = []
        for k, (x, y, pw, entry) in enumerate(spots):
            pills.append(
                el(
                    "g",
                    rise(clock, begins[k], item, dy=6 * s),
                    *logo_pill(c, x, y, pw, ph, size, entry),
                )
            )
        art.body.append(el("g", veil(clock), *pills))
        return art
    art.desc = "Scrolling logos: " + names
    edge, icon = ph * 0.32, ph * 0.5
    chips = []
    for entry in entries:
        text = snug(entry[0].upper(), 200 * s, size, "mono", MONO_LS)
        extra = icon + (ph * 0.22 if text else 0) if entry[1] else 0
        chips.append((entry, 2 * edge + text_width(text, size, "mono", MONO_LS) + extra + 1))
    span = sum(pw + gap for _, pw in chips)
    reps = max(1, math.ceil(w / span))
    chips, span = chips * reps, span * reps
    drawn, x = [], pad
    for entry, pw in chips * 2:
        drawn.append(el("g", *logo_pill(c, x, top, pw, ph, size, entry)))
        x += pw + gap
    clock = Clock(round(span / c.speed, 3), c.loop)
    art.defs += [
        el("clipPath", el("rect", x=1, y=1, width=w - 2, height=h - 2, rx=rx - 1), id=c.id("win")),
        el(
            "linearGradient",
            el("stop", offset=0, stop_color=p.bg),
            el("stop", offset=0.07, stop_color=p.bg, stop_opacity=0),
            el("stop", offset=0.93, stop_color=p.bg, stop_opacity=0),
            el("stop", offset=1, stop_color=p.bg),
            id=c.id("fade"),
            x1=0,
            x2=1,
        ),
    ]
    strip = el("g", move("translate", [(0, (0, 0)), (1, (-span, 0))], clock), *drawn)
    art.body.append(el("g", strip, clip_path=c.url("win")))
    if not p.transparent:  # edge fade into the card; a transparent theme has no card color
        art.body.append(
            el("rect", x=0.5, y=top - 6 * s, width=w - 1, height=ph + 12 * s, fill=c.url("fade"))
        )
    return art


# ---------------------------------------------------------------- breakdown and radar

BREAKDOWN_NAMED = 10  # items shown by name; the rest share one Other item
GOLDEN = 0.381966  # 2 - phi: a hue stride of this share of the categories keeps neighbours apart


def breakdown_items(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Items largest first: at most BREAKDOWN_NAMED by name, then one Other item that holds
    the rest and any item the data already calls Other. Each item gets its share of the
    total and a percent label in tenths, rounded by largest remainder so the legend adds up
    to exactly 100%."""
    items: list[dict[str, Any]] = []
    other: float | None = None
    for i, raw in enumerate(need_list(spec.get("items"), "breakdown items", 200)):
        if not isinstance(raw, dict):
            raise ForgeError(f"breakdown item {i} must be an object with label and value")
        label = text_of(raw.get("label", ""), f"breakdown item {i} label", 40)
        if not label:
            raise ForgeError(f"breakdown item {i} needs a label")
        value = count_of(raw.get("value"), f"breakdown item {i} value")
        if label.casefold() == "other":
            other = (other or 0.0) + value
            continue
        color = raw.get("color")
        if color not in (None, ""):
            color = parse_color(color, f"breakdown item {i} color")
        items.append({"label": label, "value": value, "color": color or None})
    items.sort(key=lambda it: -it["value"])  # stable: equal values keep their order
    if len(items) > BREAKDOWN_NAMED:
        other = (other or 0.0) + sum(it["value"] for it in items[BREAKDOWN_NAMED:])
        del items[BREAKDOWN_NAMED:]
    if other is not None:
        items.append({"label": "Other", "value": other, "color": None, "other": True})
    total = sum(it["value"] for it in items)
    if not 0 < total < math.inf:
        raise ForgeError("breakdown values must add up to a finite number above 0")
    exact = [it["value"] * 1000 / total for it in items]
    tenths = [math.floor(v) for v in exact]
    for k in sorted(range(len(items)), key=lambda k: tenths[k] - exact[k])[: 1000 - sum(tenths)]:
        tenths[k] += 1
    for it, t in zip(items, tenths, strict=True):
        it["share"] = it["value"] / total
        it["pct"] = f"{t / 10:.1f}%"
    return items


def category_colors(c: Ctx, items: list[dict[str, Any]]) -> list[str]:
    """One mark color per item: muted grey for Other, an item's own color, else hues spaced
    evenly around the circle from the accent, taken in a stride of about GOLDEN of the
    count so neighbours differ most, every other one a step further from the card. Each is
    tuned to 3:1 wherever marks are drawn."""
    n = sum(1 for it in items if not it.get("other"))
    stride = min(
        (k for k in range(1, n) if math.gcd(k, n) == 1),
        key=lambda k: abs(k - n * GOLDEN),
        default=1,
    )
    h, light, sat = _hls(c.pal.ink)
    lift = 0.08 if is_dark(c.theme) else -0.08
    out = []
    for k, it in enumerate(items):
        if it.get("other"):
            out.append(c.tone("muted"))
        elif it["color"]:
            out.append(c.mark(it["color"]))
        else:
            hue = (h + ((k * stride) % n) / n) % 1
            out.append(c.mark(_hex(hue, light + lift * (k % 2), max(sat, 0.45))))
    return out


def legend_entry(
    c: Ctx, x: float, y: float, col_w: float, lf: float, color: str, it: dict[str, Any]
) -> list[str]:
    """Swatch, label and percent with its baseline at y, inside a col_w wide column."""
    dot, gap = lf * 0.4, lf * 0.6
    pct_w = text_width(it["pct"], lf, "mono", MONO_LS)
    tx = x + 2 * dot + gap
    room = col_w - (tx - x) - gap - pct_w - lf * 0.5
    label = snug(it["label"].upper(), room, lf, "mono", MONO_LS)
    out = [el("circle", cx=x + dot, cy=y - lf * 0.35, r=dot, fill=color)]
    if label:
        out.append(mono(c, label, tx, y, c.theme.text, lf))
        tx += text_width(label, lf, "mono", MONO_LS) + gap
    pct = snug(it["pct"], x + col_w - tx, lf, "mono", MONO_LS)
    if pct:
        out.append(mono(c, pct, tx, y, c.theme.dim, lf))
    return out


def kind_breakdown(c: Ctx) -> Art:
    """Parts of a whole, such as a repository's languages: a heading, the chart and a legend
    of swatch, label and percent per item, each legend entry arriving as the chart reaches
    its item.

    --variant bar (the default) is one stacked bar that grows in from the left; donut and
    pie draw the same shares as a ring or a disc that one clockwise sweep reveals from the
    top, and the donut names its largest item in the middle. Data: {"title", "items":
    [{"label", "value", "color"?}]} or the bare list; a value is any non-negative size
    (bytes, hours, counts). Items show largest first, ten by name and the rest as Other.
    The chart sits beside its legend, or above it on a phone and on a canvas about as tall
    as wide.
    """
    spec = spec_of(c, "items")
    variant = c.variant or "bar"
    if variant not in ("bar", "donut", "pie"):
        raise ForgeError(f"breakdown variant must be bar, donut or pie, got {variant!r}")
    items = breakdown_items(spec)
    colors = category_colors(c, items)
    title = c.title or (text_of(spec["title"], "breakdown title") if spec.get("title") else "")
    n = len(items)
    w = c.width or 495
    bar = variant == "bar"
    stack = bar or c.phone or (c.height is not None and c.height >= 0.8 * w)
    if bar and not c.phone:
        most = 2 if n <= 6 else 3  # rows of two, three once the list runs long
    else:
        most = 1 if n <= 4 and not stack else 2

    def lay(s: float) -> dict[str, float]:
        pad = (16 if c.phone else 22) * s
        hf, lf = c.fs(scaled(10, s)), c.fs(scaled(10, s))
        row = lf + max(11 * s, 0.45 * lf)
        widest = max(
            lf * 2.6
            + text_width(it["label"].upper(), lf, "mono", MONO_LS)
            + text_width(it["pct"], lf, "mono", MONO_LS)
            for it in items
        )
        top = pad + (hf + 14 * s if title else 0)
        dia = 0.0
        if bar:
            room, legend_y = w - 2 * pad, top + 14 * s + 24 * s
        elif stack:
            dia = min((150 if c.phone else 140) * s, w - 2 * pad)
            room, legend_y = w - 2 * pad, top + dia + 20 * s
        else:
            dia = 124 * s
            room, legend_y = w - 2 * pad - dia - 36 * s, 0.0
        cols = max(1, min(most, n, int(room // (widest + 8 * s))))
        rows = math.ceil(n / cols)
        col_w = room / cols if bar else min(room / cols, widest + 28 * s)
        block = rows * row
        if bar or stack:
            need = legend_y + block + pad * 0.8
        else:
            need = top + max(dia, block) + pad
        return {
            "pad": pad,
            "hf": hf,
            "lf": lf,
            "row": row,
            "top": top,
            "dia": dia,
            "legend_y": legend_y,
            "cols": cols,
            "col_w": col_w,
            "block": block,
            "need": need,
        }

    s = layout_scale(w, PHONE_W if c.phone else 495, c.height, lambda k: lay(k)["need"])
    m = lay(s)
    # a desktop card is at least 195 tall at 495 wide, the size of the common stats card
    h = c.height or max(m["need"], 0 if c.phone else 195 * s)
    oy = max(0.0, (h - m["need"]) / 2)
    pad, lf, dia, cols, col_w = m["pad"], m["lf"], m["dia"], int(m["cols"]), m["col_w"]
    top = oy + m["top"]
    if bar:
        legend_x, legend_y = pad, oy + m["legend_y"]
    elif stack:
        cx, cy = w / 2, top + dia / 2
        legend_x, legend_y = (w - cols * col_w) / 2, oy + m["legend_y"]
    else:
        ox = max(0.0, (w - 2 * pad - dia - 36 * s - cols * col_w) / 2)
        cx, cy = pad + ox + dia / 2, top + max(dia, m["block"]) / 2
        legend_x, legend_y = pad + ox + dia + 36 * s, cy - m["block"] / 2
    desc = "; ".join(f"{it['label']} {it['pct']}" for it in items)
    art = Art(w, h, title or "Breakdown", "Breakdown: " + desc)
    p = c.theme
    frame(c, art, rx=clamp(14 * s, 6, 24))
    if title:
        heading(c, art, title, x=pad, y=oy + pad + m["hf"], size=scaled(10, s))
    if c.one_shot:
        q = c.preset
        start = 0.1 if q.name == "short" else 0.0
        item = round(q.item * 0.8, 3)
        draw = round(max(q.total - start - item - 0.05, 0.1), 3)
        total = round(start + draw + item, 3)
        clock = Clock(PRESETS["medium"].fit(total + 2.4), True) if c.loop else Clock(total, False)
    else:
        clock = c.cycle(c.preset.base, distance=w)
        start = 0.04 * clock.dur
        draw, item = min(0.3 * clock.dur, 1.8), min(0.08 * clock.dur, 0.5)
    d = clock.dur
    a, b = start / d, (start + draw) / d
    cums = list(itertools.accumulate((it["share"] for it in items), initial=0.0))
    gap = 2 * s if n > 1 else 0.0
    segs = []
    if bar:
        bx, by, bw, bh = pad, top, w - 2 * pad, 14 * s
        for k, color in enumerate(colors):
            x0 = bx + cums[k] * bw + (gap / 2 if k else 0)
            x1 = bx + cums[k + 1] * bw - (gap / 2 if k < n - 1 else 0)
            if x1 - x0 >= 0.5:
                segs.append(el("rect", x=x0, y=by, width=x1 - x0, height=bh, fill=color))
        reveal = animate("width", [(0, 0), (a, 0), (b, num(bw))], clock)
        art.defs.append(
            el(
                "clipPath",
                el("rect", reveal, x=bx, y=by, width=bw, height=bh, rx=bh / 2),
                id=c.id("bar"),
            )
        )
        chart = el("g", *segs, clip_path=c.url("bar"))
    else:
        r = dia / 2
        thick = max(dia * 0.17, 3.0) if variant == "donut" else r
        rr = r - thick / 2
        circ = 2 * math.pi * rr
        for k, color in enumerate(colors):
            length = items[k]["share"] * circ - gap
            if length < 0.5:
                continue
            turn = -90 + 360 * (cums[k] + gap / 2 / circ)
            segs.append(
                el(
                    "circle",
                    cx=cx,
                    cy=cy,
                    r=rr,
                    fill="none",
                    stroke=color,
                    stroke_width=thick,
                    stroke_dasharray=f"{num(length)} {num(circ)}",
                    transform=f"rotate({num(turn)} {num(cx)} {num(cy)})",
                )
            )
        # one sweep reveals every segment in turn: a mask ring whose dash runs clockwise
        mr = r / 2 + 1
        dash = 2 * math.pi * mr + 1
        sweep = animate("stroke-dashoffset", [(0, num(dash)), (a, num(dash)), (b, 0)], clock)
        art.defs.append(
            el(
                "mask",
                el(
                    "circle",
                    sweep,
                    cx=cx,
                    cy=cy,
                    r=mr,
                    fill="none",
                    stroke="#fff",
                    stroke_width=r + 2,
                    stroke_dasharray=num(dash),
                    stroke_dashoffset=0,
                    transform=f"rotate(-90 {num(cx)} {num(cy)})",
                ),
                id=c.id("sweep"),
                maskUnits="userSpaceOnUse",
                x=cx - r - 2,
                y=cy - r - 2,
                width=dia + 4,
                height=dia + 4,
            )
        )
        chart = el("g", *segs, mask=c.url("sweep"))
    layer = [chart]
    for k, color in enumerate(colors):
        row, col = divmod(k, cols)
        x = legend_x + col * col_w
        y = legend_y + (row + 0.5) * m["row"] + lf * 0.35
        at = round(start + draw * cums[k], 3)
        entry = legend_entry(c, x, y, col_w, lf, color, items[k])
        layer.append(el("g", rise(clock, at, item, dy=4 * s), *entry))
    if variant == "donut":
        hole = dia - 2 * thick
        big, size = shrink(
            items[0]["pct"],
            hole * 0.66,
            c.fs(max(dia * 0.13, FONT_FLOOR)),
            "bold",
            c.fs(FONT_FLOOR),
        )
        sf = c.fs(scaled(8.5, s))
        name = snug(items[0]["label"].upper(), hole * 0.78, sf, "mono", MONO_LS)
        y1 = cy + (size * 0.72 - (sf * 1.5 if name else 0)) / 2
        center = [sans(c, big, cx, y1, p.ink, size, "b", text_anchor="middle")]
        if name:
            center.append(mono(c, name, cx, y1 + sf * 1.5, p.dim, sf, text_anchor="middle"))
        at = round(max(start, start + draw - item * 0.5), 3)
        layer.append(el("g", rise(clock, at, item, dy=4 * s), *center))
    art.body.append(el("g", veil(clock), *layer))
    return art


def radar_axes(spec: dict[str, Any]) -> tuple[list[dict[str, Any]], float, bool]:
    """Axes with their value as a share of max (clamped to 0..1) and as shown text, the max,
    and whether every axis has a compare value (some but not all is an error). Shown values
    share one decimal when any value has a fraction, so 4 reads as 4.0 beside 4.2."""
    top = number_of(spec.get("max", 100), "radar max")
    if top <= 0:
        raise ForgeError("radar max must be above 0")
    rows = []
    for i, raw in enumerate(need_list(spec.get("axes"), "radar axes", 8, 3)):
        if not isinstance(raw, dict):
            raise ForgeError(f"radar axis {i} must be an object with label and value")
        label = text_of(raw.get("label", ""), f"radar axis {i} label", 40)
        if not label:
            raise ForgeError(f"radar axis {i} needs a label")
        value = number_of(raw.get("value"), f"radar axis {i} value")
        was = raw.get("compare")
        rows.append(
            (label, value, None if was is None else number_of(was, f"radar axis {i} compare"))
        )
    paired = [was is not None for _, _, was in rows]
    if any(paired) and not all(paired):
        raise ForgeError("radar compare goes on every axis or on none")
    places = int(not all(float(v).is_integer() for _, *vs in rows for v in vs if v is not None))

    def shown(v: float) -> str:
        return fmt_value(v) if abs(v) >= 1000 else f"{v:.{places}f}"

    axes = [
        {
            "label": label,
            "frac": clamp(value / top, 0.0, 1.0),
            "shown": shown(value),
            "back": None if was is None else clamp(was / top, 0.0, 1.0),
            "was": None if was is None else shown(was),
        }
        for label, value, was in rows
    ]
    return axes, top, all(paired)


def kind_radar(c: Ctx) -> Art:
    """Radar chart of 3 to 8 axes on one shared max: grid rings and spokes, each axis label
    with its value outside the rings, and the value polygon growing from the center before
    its points pop in around the clock.

    Data: {"title", "max": 100, "series"?: [value name, compare name], "axes": [{"label",
    "value", "compare"?}]} or the bare axes list. With compare on every axis a second,
    muted dashed polygon stays drawn underneath for comparison, and a key names both
    series. Labels that would collide are shortened, never overlapped.
    """
    spec = spec_of(c, "axes")
    axes, top_value, paired = radar_axes(spec)
    names = spec.get("series", ["Value", "Compare"])
    if not isinstance(names, list) or len(names) != 2:
        raise ForgeError("radar series must be a list of two names: the value's, the compare's")
    names = [text_of(x, "radar series name", 30) for x in names]
    title = c.title or (text_of(spec["title"], "radar title") if spec.get("title") else "")
    n = len(axes)
    w = c.width or 400
    turns = [-math.pi / 2 + 2 * math.pi * k / n for k in range(n)]

    keys = [x.upper() for x in names]

    def keys_width(labels: list[str], lf: float, s: float) -> float:
        """Two keys, each a 16 px line and its name, 14 px apart."""
        return 2 * 22 * s + 14 * s + sum(text_width(x, lf, "mono", MONO_LS) for x in labels)

    def lay(s: float) -> dict[str, float]:
        pad = (16 if c.phone else 20) * s
        hf, lf = c.fs(scaled(10, s)), c.fs(scaled(9, s))
        gap, lb = 8 * s, lf * 2.3
        title_w = text_width(title.upper(), hf, "mono", MONO_LS) if title else 0.0
        room = w - 2 * pad - (title_w + 24 * s if title else 0)
        inline = paired and keys_width(keys, lf, s) <= room
        top = pad + (hf + 14 * s if title or inline else 0)
        under = lf + 14 * s if paired and not inline else 0.0
        side = max(
            (
                text_width(max(ax["label"].upper(), ax["shown"], key=len), lf, "mono", MONO_LS)
                for ax, t in zip(axes, turns, strict=True)
                if abs(math.cos(t)) > 0.26
            ),
            default=0.0,
        )
        side = min(side, (0.2 if c.phone else 0.24) * w)
        rad = max(min((w - 2 * pad - 2 * (side + gap)) / 2, 99 * s), 6 * s)
        tops = [(rad + gap) * math.sin(t) + (math.sin(t) - 1) / 2 * lb for t in turns]
        up, down = max(rad, -min(tops)), max(rad, max(tops) + lb)
        return {
            "pad": pad,
            "hf": hf,
            "lf": lf,
            "gap": gap,
            "lb": lb,
            "inline": float(inline),
            "top": top,
            "rad": rad,
            "up": up,
            "down": down,
            "need": top + up + down + under + pad,
        }

    s = layout_scale(w, PHONE_W if c.phone else 400, c.height, lambda k: lay(k)["need"])
    m = lay(s)
    h = c.height or max(m["need"], 0 if c.phone else 320 * s)
    oy = max(0.0, (h - m["need"]) / 2)
    pad, hf, lf, gap, rad = m["pad"], m["hf"], m["lf"], m["gap"], m["rad"]
    inline = bool(m["inline"])
    cx, cy = w / 2, oy + m["top"] + m["up"]
    p = c.theme

    def corners(fracs: list[float], x0: float = cx, y0: float = cy) -> list[tuple[float, float]]:
        return [
            (x0 + f * rad * math.cos(t), y0 + f * rad * math.sin(t))
            for f, t in zip(fracs, turns, strict=True)
        ]

    def points(pts: list[tuple[float, float]]) -> str:
        return " ".join(f"{num(x)},{num(y)}" for x, y in pts)

    desc = "; ".join(
        f"{ax['label']} {ax['shown']}" + (f" ({names[1]} {ax['was']})" if paired else "")
        for ax in axes
    )
    art = Art(
        w,
        h,
        title or "Radar chart",
        f"Radar of {n} axes out of {fmt_value(top_value)}"
        + (f", {names[0]} against {names[1]}" if paired else "")
        + ": "
        + desc,
    )
    frame(c, art, rx=clamp(14 * s, 6, 24))
    if title:
        room = w - 2 * pad - (keys_width(keys, lf, s) + 24 * s if inline else 0)
        label = fit(title.upper(), room, hf, "mono", MONO_LS)
        art.body.append(mono(c, label, pad, oy + pad + hf, c.pal.text, hf))
    grid = "".join(
        "M" + " L".join(f"{num(x)} {num(y)}" for x, y in corners([f] * n)) + "Z"
        for f in (0.25, 0.5, 0.75, 1.0)
    )
    grid += "".join(f"M{num(cx)} {num(cy)}L{num(x)} {num(y)}" for x, y in corners([1.0] * n))
    art.body.append(
        el("path", d=grid, fill="none", stroke=p.panel_stroke, stroke_width=max(s, 0.6))
    )
    fill = alpha(c.pal.ink, 0.16)
    layers: list[tuple[str, ...]] = [(), (fill,)]
    muted = c.tone("muted")
    if paired:
        back = alpha(muted, 0.1)
        layers += [(back,), (back, fill)]
        art.body.append(
            el(
                "polygon",
                points=points(corners([ax["back"] for ax in axes])),
                fill=back,
                stroke=muted,
                stroke_width=scaled(1.5, s, 1),
                stroke_dasharray=f"{num(4 * s)} {num(3 * s)}",
                stroke_linejoin="round",
            )
        )
    grounds = tuple(dict.fromkeys(g for t in layers for g in tinted(c.marks_on, t)))
    line = tune(c.pal.ink, marks=grounds)  # 3:1 on the card and through both polygon tints
    for ax, t in zip(axes, turns, strict=True):
        cos, sin = math.cos(t), math.sin(t)
        px, py = cx + (rad + gap) * cos, cy + (rad + gap) * sin
        y1 = py + (sin - 1) / 2 * m["lb"] + 0.75 * lf
        if cos > 0.26:
            anchor, room = None, w - pad - px
        elif cos < -0.26:
            anchor, room = "end", px - pad
        else:
            anchor, room = "middle", min(2 * min(px - pad, w - pad - px), 1.4 * (rad + gap))
        name = snug(ax["label"].upper(), room, lf, "mono", MONO_LS)
        if name:
            art.body.append(mono(c, name, px, y1, p.text, lf, text_anchor=anchor))
        value = snug(ax["shown"], room, lf, "mono", MONO_LS)
        if value:
            art.body.append(mono(c, value, px, y1 + 1.3 * lf, c.pal.text, lf, text_anchor=anchor))
    if paired:
        if inline:  # right-aligned in the heading row
            kx, ky = w - pad - keys_width(keys, lf, s), oy + pad + hf
        else:  # a centered row under the chart, each name shortened to half the width
            room = (w - 2 * pad - 14 * s) / 2 - 22 * s
            keys = [snug(x, room, lf, "mono", MONO_LS) for x in keys]
            kx, ky = (w - keys_width(keys, lf, s)) / 2, cy + m["down"] + 14 * s + 0.75 * lf
        for k, (label, color) in enumerate(zip(keys, (line, muted), strict=True)):
            ly = ky - lf * 0.35
            art.body.append(
                el(
                    "line",
                    x1=kx,
                    y1=ly,
                    x2=kx + 16 * s,
                    y2=ly,
                    stroke=color,
                    stroke_width=scaled(2 if k == 0 else 1.5, s, 1),
                    stroke_dasharray=None if k == 0 else f"{num(4 * s)} {num(3 * s)}",
                )
            )
            if label:
                art.body.append(mono(c, label, kx + 22 * s, ky, p.text, lf))
            kx += 22 * s + text_width(label, lf, "mono", MONO_LS) + 14 * s
    if c.one_shot:
        q = c.preset
        start = 0.1 if q.name == "short" else 0.0
        grow, pop = q.item, round(q.item * 0.6, 3)
        land = start + grow * 0.75
        stagger = min(q.stagger * 0.5, max(0.0, (q.total - land - pop) / max(n - 1, 1)))
        total = round(max(start + grow, land + stagger * (n - 1) + pop), 3)
        clock = Clock(PRESETS["medium"].fit(total + 2.4), True) if c.loop else Clock(total, False)
    else:
        clock = c.cycle(c.preset.base, distance=2 * math.pi * rad)
        start, grow = 0.04 * clock.dur, min(0.25 * clock.dur, 1.4)
        pop = min(0.06 * clock.dur, 0.36)
        land = start + grow * 0.75
        stagger = min(0.07, 0.25 * clock.dur / n)
    d = clock.dur
    grown = move("scale", [(0, 0), (start / d, 0), ((start + grow) / d, 1)], clock, ease=True)
    shape = el(
        "polygon",
        points=points(corners([ax["frac"] for ax in axes], 0.0, 0.0)),
        fill=fill,
        stroke=line,
        stroke_width=scaled(2, s, 1.2),
        stroke_linejoin="round",
    )
    layer = [el("g", el("g", grown, shape), transform=f"translate({num(cx)} {num(cy)})")]
    dot = scaled(3.2, s, 2)
    placed: list[tuple[float, float]] = []
    for k, (x, y) in enumerate(corners([ax["frac"] for ax in axes])):
        if any(math.dist((x, y), q) < 2 * dot + 1 for q in placed):
            continue  # values crowded near the center: one point stands for them
        placed.append((x, y))
        a = (land + k * stagger) / d
        b = (land + k * stagger + pop) / d
        frames = [(0, 0), (a, 0), (a + (b - a) * 0.6, dot * 1.6), (b, dot)]
        layer.append(
            el("circle", animate("r", frames, clock, ease=True), cx=x, cy=y, r=dot, fill=line)
        )
    art.body.append(el("g", veil(clock), *layer))
    return art


# ---------------------------------------------------------------- calendar

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
CAL_BANDS = 10  # diagonal bands the grid reveals in


def date_of(value: object, what: str) -> date:
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    raise ForgeError(f"{what} must be a date like 2026-01-31, got {value!r}")


def count_of(value: object, what: str) -> float:
    n = number_of(value, what)
    if n < 0:
        raise ForgeError(f"{what} must not be negative, got {value!r}")
    return n


def calendar_days(spec: dict[str, Any]) -> dict[date, float]:
    """Counts per day from {days: [{date, count}, ...]} (repeated dates add up) or from
    {start, counts: [...]} (one count per day from start)."""
    days: dict[date, float] = {}
    if "days" in spec:
        for i, raw in enumerate(need_list(spec["days"], "calendar days", 3660)):
            if not isinstance(raw, dict):
                raise ForgeError(f"calendar day {i} must be an object with date and count")
            day = date_of(raw.get("date"), f"calendar day {i} date")
            count = count_of(raw.get("count", 0), f"calendar day {i} count")
            days[day] = days.get(day, 0.0) + count
        return days
    if "counts" in spec:
        start = date_of(spec.get("start"), "calendar start")
        counts = need_list(spec["counts"], "calendar counts", 3660)
        try:
            for i, v in enumerate(counts):
                days[start + timedelta(days=i)] = count_of(v, f"calendar count {i}")
        except OverflowError as exc:
            raise ForgeError("calendar counts run past the year 9999") from exc
        return days
    raise ForgeError("calendar data needs days: [{date, count}, ...] or start and counts")


def fmt_count(v: float) -> str:
    return f"{round(v):,}" if float(v).is_integer() else f"{v:,.1f}"


def kind_calendar(c: Ctx) -> Art:
    """Contribution heatmap: 53 weeks of 7 days, Sunday first, month labels and a Less/More
    legend, revealed in diagonal bands.

    Levels are quartiles of the active days, so one huge day does not wash out the rest. The
    ramp runs from the card color to the theme's ok green, or to the accent with --variant
    accent. A phone layout shows the last 26 weeks (levels, totals and the summary count
    those weeks only), the date span under the heading and the summary wrapped beside the
    legend.
    """
    spec = spec_of(c, "days")
    days = calendar_days(spec)
    variant = c.variant or "green"
    if variant not in ("green", "accent"):
        raise ForgeError(f"calendar variant must be green or accent, got {variant!r}")
    weeks = 26 if c.phone else 53
    last = max(days)
    try:
        first = last - timedelta(days=(last.weekday() + 1) % 7 + (weeks - 1) * 7)
    except OverflowError as exc:
        raise ForgeError(
            f"calendar needs {weeks} weeks before its last day; {last.isoformat()} is too early"
        ) from exc
    counts = [days.get(first + timedelta(days=k), 0.0) for k in range((last - first).days + 1)]
    active = sorted(v for v in counts if v > 0)
    cuts = [active[len(active) * q // 4] for q in (1, 2, 3)] if active else [0.0, 0.0, 0.0]
    p = c.theme
    peak = c.tone("ok") if variant == "green" else c.pal.ink
    # every active level reaches 3:1 on the card (WCAG 1.4.11), the first at the nearest
    # lightness that does; empty days are a faint 8% tint, which reads as texture
    low = tune(mix(p.bg, peak, 0.3), marks=c.marks_on)
    levels = [low, *(tune(mix(low, peak, t), marks=c.marks_on) for t in (1 / 3, 2 / 3)), peak]
    ramp: list[tuple[str, float | None]] = [(p.ink, 0.08), *((v, None) for v in levels)]
    total, best = sum(counts), max(counts)
    best_day = first + timedelta(days=counts.index(best))
    title = c.title or (text_of(spec["title"], "calendar title") if spec.get("title") else "")
    summary = f"{len(active)} active days"
    if active:
        summary += f", best {fmt_count(best)} on {MONTHS[best_day.month - 1]} {best_day.day}"
    w = c.width or 756

    def across(s: float, pad: float, label_w: float, step: float, mf: float) -> list[float]:
        """Grid x, its left and right edges, the legend x and the summary's room before it."""
        gap = step * 3 / 13
        gx = pad + label_w + max(0.0, (w - 2 * pad - label_w) - (weeks * step - gap)) / 2
        right = gx + weeks * step - gap
        more_x = right - text_width("MORE", mf, "mono", MONO_LS) - 6 * s
        legend_x = more_x - (5 * step - gap)
        less_x = legend_x - 6 * s
        room = less_x - text_width("LESS", mf, "mono", MONO_LS) - 12 * s - (gx - label_w)
        return [gx, gx - label_w, right, legend_x, room]

    def lay(s: float) -> tuple[float, float, float, float, float, float, float]:
        pad = 16 if c.phone else 20 * s
        hf, mf = c.fs(scaled(10, s)), c.fs(scaled(8.5, s))
        label_w = max(30 * s, text_width("WED", mf, "mono", MONO_LS) + 6 * s)
        step = min((w - 2 * pad - label_w + 3 * s) / weeks, 13 * s)
        under = mf * 1.6 if c.phone else 0.0  # a phone puts the date span under the heading
        gy = pad + hf + under + 12 * s + mf + 6 * s
        grid_h = 7 * step - step * 3 / 13
        extra = 0.0
        if c.phone:  # the summary wraps beside the legend
            room = across(s, pad, label_w, step, mf)[-1]
            extra = (len(wrap(summary.upper(), room, mf, "mono", MONO_LS, 2)) - 1) * mf * 1.45
        return pad, hf, mf, label_w, step, gy, gy + grid_h + 12 * s + max(step, mf) + pad + extra

    s = 1.0 if c.phone else layout_scale(w, 756, c.height, lambda k: lay(k)[-1])
    pad, hf, mf, label_w, step, gy, need = lay(s)
    h = c.height or need
    oy = max(0.0, (h - need) / 2)
    gap = step * 3 / 13
    cell = step - gap
    gx, left, right, legend_x, room = across(s, pad, label_w, step, mf)
    gy += oy
    desc = (
        f"Contribution calendar from {first.isoformat()} to {last.isoformat()}: "
        f"{fmt_count(total)} contributions on {len(active)} days"
        + (f", busiest {best_day.isoformat()} with {fmt_count(best)}" if active else "")
        + "."
    )
    art = Art(w, h, title or "Contribution calendar", desc)
    frame(c, art, rx=clamp(14 * s, 6, 24))
    hy = oy + pad + hf
    head = snug(
        (title or f"{fmt_count(total)} contributions").upper(),
        (right - left) * (1 if c.phone else 0.62),
        hf,
        "mono",
        MONO_LS,
    )
    if head:
        art.body.append(mono(c, head, left, hy, c.pal.text, hf))
    span = f"{MONTHS[first.month - 1]} {first.year} - {MONTHS[last.month - 1]} {last.year}"
    if c.phone:
        span = snug(span.upper(), right - left, mf, "mono", MONO_LS)
        if span:
            art.body.append(mono(c, span, left, hy + mf * 1.6, p.dim, mf))
    else:
        width = right - left - text_width(head, hf, "mono", MONO_LS) - 16 * s
        span = snug(span.upper(), width, mf, "mono", MONO_LS)
        if span:
            art.body.append(mono(c, span, right, hy, p.dim, mf, text_anchor="end"))
    placed: list[tuple[float, float, int, str]] = []
    month = 0
    for col in range(weeks):
        m = (first + timedelta(weeks=col)).month
        if m == month:
            continue
        month = m
        text = MONTHS[m - 1].upper()
        x = gx + col * step
        tw = text_width(text, mf, "mono", MONO_LS)
        if x + tw > right:
            break
        if placed and x < placed[-1][1] + 4 * s:
            if placed[-1][2] != 0:
                continue
            placed.pop()  # the partial first month gives way to the next full one
        placed.append((x, x + tw, col, text))
    for x, _, _, text in placed:
        art.body.append(mono(c, text, x, gy - 6 * s, p.dim, mf))
    for row, name in ((1, "MON"), (3, "WED"), (5, "FRI")):
        y = gy + row * step + cell / 2 + mf * 0.35
        art.body.append(mono(c, name, gx - 5 * s, y, p.dim, mf, text_anchor="end"))
    bands: list[list[str]] = [[] for _ in range(CAL_BANDS)]
    for k, v in enumerate(counts):
        col, row = divmod(k, 7)
        level = 0 if v <= 0 else 1 + sum(v > cut for cut in cuts)
        bands[(col + row) * CAL_BANDS // (weeks + 6)].append(
            el(
                "rect",
                x=gx + col * step,
                y=gy + row * step,
                width=cell,
                height=cell,
                rx=cell * 0.2,
                fill=ramp[level][0],
                fill_opacity=ramp[level][1],
            )
        )
    bands = [b for b in bands if b]
    clock, begins, item = paced(c, len(bands), distance=w)
    layer = []
    for i, cells in enumerate(bands):
        a, b = begins[i] / clock.dur, (begins[i] + item) / clock.dur
        layer.append(
            el("g", animate("opacity", [(0, 0), (a, 0), (b, 1)], clock, ease=True), *cells)
        )
    art.body.append(el("g", veil(clock), *layer))
    ly = gy + 7 * step - gap + 12 * s + max(step, mf) / 2
    base = ly + mf * 0.35
    less_x = legend_x - 6 * s
    art.body.append(mono(c, "LESS", less_x, base, p.dim, mf, text_anchor="end"))
    for i, (color, opacity) in enumerate(ramp):
        art.body.append(
            el(
                "rect",
                x=legend_x + i * step,
                y=ly - cell / 2,
                width=cell,
                height=cell,
                rx=cell * 0.2,
                fill=color,
                fill_opacity=opacity,
            )
        )
    art.body.append(mono(c, "MORE", right, base, p.dim, mf, text_anchor="end"))
    if c.phone:
        lines = wrap(summary.upper(), room, mf, "mono", MONO_LS, 2)
    else:
        lines = [snug(summary.upper(), room, mf, "mono", MONO_LS)]
    for k, line in enumerate(lines):
        if line:
            art.body.append(mono(c, line, left, base + k * mf * 1.45, p.dim, mf))
    return art


# ---------------------------------------------------------------- card and quote

CARD_BASE = (410.0, 196.0)  # half a README column: two cards sit side by side
QUOTE_BASE = (840.0, 160.0)
SHINE_LEAN = math.tan(math.radians(18))  # the shine band is skewed 18 degrees
# An opening double quote mark, drawn for this generator in a 24 by 18 box: each mark is a
# ball with a tail rising to the upper right.
QUOTE_MARK = (
    "M1 12.5C1 7 4 3 10 1.5l.8 1.9C7.6 4.8 5.8 6.6 5.6 7.6A5 5 0 1 1 1 12.5z"
    "M14 12.5C14 7 17 3 23 1.5l.8 1.9C20.6 4.8 18.8 6.6 18.6 7.6A5 5 0 1 1 14 12.5z"
)


def optional_text(spec: dict[str, Any], key: str, what: str, limit: int) -> str:
    """spec[key] as text, or "" when it is missing or null."""
    value = spec.get(key)
    return "" if value is None else text_of(value, what, limit)


def card_count(value: object, what: str) -> str:
    """A star or fork count as shown: a number (1240 shows as 1.2k, 2500000 as 2.5M) or short
    text as given; "" when missing."""
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        return text_of(value, what, 8)
    n = count_of(value, what)
    if n >= 999_950:
        return f"{n / 1e6:.1f}M".replace(".0M", "M")
    return fmt_value(n)


def card_data(c: Ctx) -> dict[str, Any]:
    spec = spec_of(c, "tags")
    title = c.title or optional_text(spec, "title", "card title", 60)
    if not title:
        raise ForgeError('card needs a title: --data {"title": ...} or --title')
    raw = spec.get("tags")
    tags = [] if raw is None else need_list(raw, "card tags", 30, 0)
    return {
        "title": title,
        "description": optional_text(spec, "description", "card description", 400),
        "status": optional_text(spec, "status", "card status", 16),
        "date": optional_text(spec, "date", "card date", 24),
        "language": optional_text(spec, "language", "card language", 24),
        "stars": card_count(spec.get("stars"), "card stars"),
        "forks": card_count(spec.get("forks"), "card forks"),
        "tags": [t for t in (text_of(x, f"card tag {i}", 24) for i, x in enumerate(tags)) if t],
    }


def card_metrics(c: Ctx, s: float) -> dict[str, float]:
    """Fonts and rows of a project card at layout scale s, with the phone text floor; need is
    the height they take. The rows are fixed, so cards with different data match in height."""
    df, tf = c.fs(scaled(9, s)), scaled(19, s, 9)
    bf, cf, mf = c.fs(scaled(12.5, s)), c.fs(scaled(9, s)), c.fs(scaled(12, s))
    top = 24 * s + df  # date and status baseline
    title = top + 10 * s + tf
    body = title + 9 * s + bf * 1.2  # first summary line
    step = bf * 1.44
    chips = body + 2 * step + 12 * s  # top of the chip row
    chip_h = cf + 11 * s
    meta = chips + chip_h + 10 * s  # top of the language, stars and forks row
    g = max(16 * s, 16.0)  # glyph size: never drawn below its 16 px box
    return {
        "s": s,
        "pad": 22 * s,
        "df": df,
        "tf": tf,
        "bf": bf,
        "cf": cf,
        "mf": mf,
        "top": top,
        "title": title,
        "body": body,
        "step": step,
        "chips": chips,
        "chip_h": chip_h,
        "meta": meta,
        "g": g,
        "need": meta + g + 16 * s,
    }


def card_chips(
    c: Ctx, tags: list[str], x: float, y: float, room: float, size: float, h: float, s: float
) -> list[str]:
    """Tag chips on one row from x; the tags that do not fit give way to a "+N more" chip."""
    if not tags:
        return []
    padx, gap = 6 * s, 6 * s

    def width(text: str) -> float:
        return text_width(text, size, "mono", MONO_LS) + 2 * padx

    n = len(tags)
    for k in range(n, -1, -1):
        labels = tags[:k] + ([f"+{n - k} more"] if k < n else [])
        if sum(map(width, labels)) + gap * (len(labels) - 1) <= room:
            break
    else:
        return []
    out = []
    for i, label in enumerate(labels):
        color = c.pal.ink if i < k else c.tone("muted")
        tint = alpha(color, 0.08)
        cw = width(label)
        out += [
            el(
                "rect", x=x, y=y, width=cw, height=h, rx=h / 2, fill=tint, stroke=alpha(color, 0.35)
            ),
            mono(
                c,
                label,
                x + cw / 2,
                y + h / 2 + size * 0.35,
                c.legible(color, tint),
                size,
                text_anchor="middle",
            ),
        ]
        x += cw + gap
    return out


def card_facts(c: Ctx, d: dict[str, Any], m: dict[str, float], y: float, w: float) -> list[str]:
    """The repo pin row from the left: a language dot and name, then stars and forks with
    their glyphs; whatever no longer fits is left out."""
    s = m["s"]
    g, mf = m["g"], m["mf"]
    base = y + g / 2 + mf * 0.35
    x, right = m["pad"], w - m["pad"]
    out: list[str] = []
    for icon, text in (("dot", d["language"]), ("star", d["stars"]), ("fork", d["forks"])):
        if not text:
            continue
        icon_w = g * 0.62 if icon == "dot" else g
        text = snug(text, right - x - icon_w - 5 * s, mf)
        if not text:
            break
        if icon == "dot":
            out.append(el("circle", cx=x + icon_w / 2, cy=y + g / 2, r=icon_w / 2, fill=c.pal.ink))
        else:
            out.append(glyph(icon, x, y, g, c.theme.dim))
        out.append(sans(c, text, x + icon_w + 5 * s, base, c.theme.text, mf))
        x += icon_w + 5 * s + text_width(text, mf) + 16 * s
    return out


def kind_card(c: Ctx) -> Art:
    """Project or repo card: date and live or source status, title, a three-line summary,
    tag chips (a "+N more" chip stands in for the rest) and the repo pin facts (language,
    stars, forks), with a shine sweeping across on each loop.

    Data: {"title", "description", "status", "date", "language", "stars", "forks",
    "tags": [...]}; only title is required (--title also sets it). status "live" gets a
    pulsing ok dot, any other status is a quiet label. stars and forks take a number (1240
    shows as 1.2k) or short text. Default 410 by 196, so two sit side by side in a README;
    the rows do not move with the data, so a pair always matches in height.
    """
    d = card_data(c)
    w = c.width or CARD_BASE[0]
    s = layout_scale(w, CARD_BASE[0], c.height, lambda k: card_metrics(c, k)["need"])
    m = card_metrics(c, s)
    h = c.height or m["need"]
    oy = max(0.0, (h - m["need"]) / 2)
    p = c.theme
    pad, df = m["pad"], m["df"]
    room = w - 2 * pad
    facts = [
        d["description"],
        d["status"] and f"status {d['status']}",
        d["date"],
        d["language"],
        d["stars"] and f"{d['stars']} stars",
        d["forks"] and f"{d['forks']} forks",
        d["tags"] and "tags " + ", ".join(d["tags"]),
    ]
    art = Art(w, h, d["title"], "; ".join([d["title"], *(f for f in facts if f)]))
    rx = clamp(16 * s, 6, 24)
    frame(c, art, rx=rx)
    regular(c, art)
    one = c.one_shot
    band = 120 * s
    travel = w + band + h * SHINE_LEAN + 8
    loop_clock = None if one else c.cycle(6.0, distance=travel)

    ty = oy + m["top"]
    top = [el("rect", x=0, y=oy + 22 * s, width=3 * s, height=28 * s, rx=1.5 * s, fill=c.pal.ink)]
    status = snug(d["status"].upper(), room * 0.4, df, "mono", MONO_LS)
    used = 0.0
    if status:
        live = d["status"].lower() == "live"
        top.append(mono(c, status, w - pad, ty, p.ok if live else p.dim, df, text_anchor="end"))
        used = text_width(status, df, "mono", MONO_LS)
        if live:
            r = 3.5 * s
            pulse = ""
            if loop_clock is not None:
                pulse = animate("opacity", [(0, 1), (0.5, 0.35), (1, 1)], loop_clock.sub(1.8))
            cx = w - pad - used - 6 * s - r
            top.append(el("circle", pulse, cx=cx, cy=ty - df * 0.35, r=r, fill=c.tone("ok")))
            used += 6 * s + 2 * r
    day = snug(d["date"].upper(), room - used - 12 * s, df, "mono", MONO_LS)
    if day:
        top.append(mono(c, day, pad, ty, c.pal.text, df))
    name, size = shrink(d["title"], room, m["tf"], "bold", c.fs(scaled(13, s)))
    parts = [top, [sans(c, name, pad, oy + m["title"], p.ink, size, "b")]]
    lines = wrap(d["description"], room, m["bf"], lines=3)
    if lines:
        step = m["step"]
        parts.append(
            [
                sans(c, line, pad, oy + m["body"] + j * step, p.text, m["bf"], "r")
                for j, line in enumerate(lines)
            ]
        )
    chips = card_chips(c, d["tags"], pad, oy + m["chips"], room, m["cf"], m["chip_h"], s)
    if chips:
        parts.append(chips)
    pin = card_facts(c, d, m, oy + m["meta"], w)
    if pin:
        parts.append(pin)

    if loop_clock is None:
        clock, begins, item = c.entrance(len(parts))
        a = begins[min(1, len(parts) - 1)] / clock.dur
        b = (begins[-1] + item) / clock.dur
    else:
        clock = loop_clock
        sweep = travel / c.speed if c.preset.name == "ambient" else 3.6
        a = 0.06
        b = a + min(0.85, sweep / clock.dur)
    art.defs += [
        el(
            "linearGradient",
            el("stop", offset=0, stop_color="#ffffff", stop_opacity=0),
            el("stop", offset=0.5, stop_color="#ffffff", stop_opacity=p.shine),
            el("stop", offset=1, stop_color="#ffffff", stop_opacity=0),
            id=c.id("shine"),
            x1=0,
            x2=1,
        ),
        el("clipPath", el("rect", x=1, y=1, width=w - 2, height=h - 2, rx=rx - 1), id=c.id("clip")),
    ]
    shine = el(
        "rect",
        move(
            "translate",
            [(0, (0, 0)), (a, (0, 0)), (b, (travel, 0)), (1, (travel, 0))],
            clock,
            additive="sum",
        ),
        x=-(band + 4),
        y=0,
        width=band,
        height=h,
        fill=c.url("shine"),
        transform="skewX(-18)",
    )
    art.body.append(el("g", shine, clip_path=c.url("clip")))
    if one:
        dy = 6 * s
        group = [
            el("g", rise(clock, begins[i], item, dy=dy), *part) for i, part in enumerate(parts)
        ]
        art.body.append(el("g", veil(clock), *group))
    else:
        art.body += [x for part in parts for x in part]
    return art


def quote_data(c: Ctx) -> list[dict[str, str]]:
    spec = spec_of(c, "quotes")
    if "quotes" in spec:
        raw = need_list(spec["quotes"], "quote quotes", 6)
    elif "text" in spec:
        raw = [spec]
    else:
        raise ForgeError('quote data needs {"text", "author"} or {"quotes": [...]}')
    out = []
    for i, q in enumerate(raw):
        if isinstance(q, str):
            q = {"text": q}
        if not isinstance(q, dict):
            raise ForgeError(f"quote {i} must be text or an object with text and author")
        text = text_of(q.get("text", ""), f"quote {i} text", 400)
        if not text:
            raise ForgeError(f"quote {i} needs text")
        out.append({"text": text, "author": optional_text(q, "author", f"quote {i} author", 60)})
    return out


def quote_metrics(c: Ctx, quotes: list[dict[str, str]], w: float, s: float) -> dict[str, Any]:
    """Fonts, the wrapped rows of each quote and the text block at layout scale s; need is
    the card height (QUOTE_BASE's at scale s, or more when the longest quote needs it)."""
    qf = max(scaled(20, s), 14.0) if c.phone else scaled(20, s)
    af = c.fs(scaled(10, s))
    k = max(2 * s, 1.25 if c.phone else 1.0)  # quote mark scale, never under its own box
    pad, pad_y = 28 * s, 24 * s
    x0 = pad + 24 * k + 20 * s
    rows = [wrap(q["text"], w - x0 - pad, qf, lines=5) for q in quotes]
    lh = qf * 1.45
    count = max(len(r) for r in rows)
    authored = any(q["author"] for q in quotes)
    block = 0.8 * qf + (count - 1) * lh + (14 * s + af * 1.25 if authored else 0.25 * qf)
    block = max(block, 18 * k)
    return {
        "qf": qf,
        "af": af,
        "k": k,
        "pad": pad,
        "x0": x0,
        "rows": rows,
        "lh": lh,
        "count": count,
        "authored": authored,
        "block": block,
        "need": max(QUOTE_BASE[1] * s, block + 2 * pad_y),
    }


def kind_quote(c: Ctx) -> Art:
    """Quote card: a large quote mark, the quote wrapped into up to five lines, the author.

    Data: {"text", "author"} for one quote, or {"quotes": [{"text", "author"}, ...]} (a bare
    list works too) for up to six that take turns on one loop, the first in the still frame
    (the last when played once). author is optional. A single quote, or any quote on a
    one-shot preset (the first only), fades in and holds. Default 840 by 160, taller when
    the longest quote needs more lines.
    """
    quotes = quote_data(c)
    turns = len(quotes) > 1 and not c.one_shot
    shown = quotes if turns else quotes[:1]
    w = c.width or QUOTE_BASE[0]
    s = layout_scale(w, QUOTE_BASE[0], c.height, lambda k: quote_metrics(c, shown, w, k)["need"])
    m = quote_metrics(c, shown, w, s)
    h = c.height or m["need"]
    said = [f"{q['text']} ({q['author']})" if q["author"] else q["text"] for q in shown]
    desc = ("Quotes taking turns: " if turns else "Quote: ") + "; ".join(said)
    art = Art(w, h, c.title or ("Quotes" if turns else "Quote"), desc)
    p = c.theme
    frame(c, art)
    regular(c, art)
    qf, af, lh, x0, pad = m["qf"], m["af"], m["lh"], m["x0"], m["pad"]
    y_top = (h - m["block"]) / 2
    y1 = y_top + 0.8 * qf
    ay = y1 + (m["count"] - 1) * lh + 14 * s + af
    mark = el(
        "path",
        d=QUOTE_MARK,
        fill=c.pal.ink,
        transform=f"translate({num(pad)} {num(y_top)}) scale({num(m['k'], 4)})",
    )
    ruled = all(q["author"] for q in shown)  # a short rule leads the author line
    dash = max(14 * s, 10.0)
    ax = x0 + dash + 8 * s if ruled else x0
    names = [snug(q["author"].upper(), w - ax - pad, af, "mono", MONO_LS) for q in shown]
    rule = []
    if ruled:
        ry, sw = ay - af * 0.35, max(1.5 * s, 1.0)
        rule = [el("line", x1=x0, y1=ry, x2=x0 + dash, y2=ry, stroke=p.dim, stroke_width=sw)]
    slots = [
        {"class_": c.cls("r"), "x": x0, "y": y1 + j * lh, "fill": p.ink, "font_size": qf}
        for j in range(m["count"])
    ]
    name_at = {"class_": c.cls("m"), "x": ax, "y": ay, "fill": p.dim, "font_size": af}
    if turns:
        clock = c.cycle(5.0 * len(shown))
        poster = 0 if clock.loop else len(shown) - 1
        rows = [[r[j] if j < len(r) else "" for r in m["rows"]] for j in range(m["count"])]
        if m["authored"]:
            rows.append(names)
            slots.append(name_at)
        art.body += [mark, *rule]
        for texts, attrs in zip(rows, slots, strict=True):
            made = rotating(c, texts, clock, **attrs)
            # the still frame's quote keeps its empty rows, where the others' lines take turns
            art.body += [e for i, e in enumerate(made) if texts[i] or i == poster]
        return art
    parts = [[mark]] + [[el("text", esc(line), **slots[j])] for j, line in enumerate(m["rows"][0])]
    if names[0]:
        parts.append([*rule, el("text", esc(names[0]), **name_at)])
    clock, begins, item = paced(c, len(parts), distance=w)
    group = [el("g", rise(clock, begins[i], item, dy=6 * s), *part) for i, part in enumerate(parts)]
    art.body.append(el("g", veil(clock), *group))
    return art


# ---------------------------------------------------------------- ring


def ring_items(spec: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for i, raw in enumerate(need_list(spec.get("items"), "ring items", 8)):
        if not isinstance(raw, dict):
            raise ForgeError(f"ring item {i} must be an object with label, value and max")
        value = number_of(raw.get("value", 0), f"ring item {i} value")
        top = number_of(raw.get("max", 100), f"ring item {i} max")
        if top <= 0:
            raise ForgeError(f"ring item {i} max must be above 0")
        frac = clamp(value / top, 0.0, 1.0)
        items.append(
            {
                "label": text_of(raw.get("label", ""), f"ring item {i} label", 40),
                "frac": frac,
                "pct": 100 if frac >= 1 else math.floor(round(frac * 100, 6)),
                "sub": f"{fmt_value(value)} / {fmt_value(top)}" if "max" in raw else "",
                "tone": raw.get("tone"),
            }
        )
    return items


def ring_list(c: Ctx, items: list[dict[str, Any]], title: str, w: float) -> dict[str, float]:
    """kind_ring's phone list: one ring per row, its label (up to two lines) and value beside
    it. A fixed --height shrinks the rings, never the text."""
    pad, gap, dia = 16.0, 12.0, 56.0
    hf, lf, sf = c.fs(10), c.fs(9), c.fs(8.5)
    top = pad + (hf + 16 if title else 0)
    room = w - 2 * pad - dia - 14
    block = max(
        len(wrap(it["label"].upper(), room, lf, "mono", MONO_LS, 2)) * lf * 1.35
        + (sf * 1.5 if it["sub"] else 0)
        for it in items
    )
    n = len(items)
    if c.height is not None:
        dia = clamp((c.height - top - pad - (n - 1) * gap) / n, 24.0, dia)
    row = max(dia, block)
    need = top + n * row + (n - 1) * gap + pad
    keys = ("pad", "gap", "hf", "lf", "sf", "top", "cols", "cell_w", "dia", "row", "need")
    return dict(zip(keys, (pad, gap, hf, lf, sf, top, 1, w - 2 * pad, dia, row, need), strict=True))


def kind_ring(c: Ctx) -> Art:
    """Progress rings that draw in, each value written once as static text (no count-up).

    The arc is plain dash math on a circle (dasharray "arc circumference", dashoffset from
    arc to 0), so it needs neither pathLength nor non-scaling-stroke. With a fixed --height
    the rings wrap into as many rows as gives them the largest size. A phone layout puts
    three or two rings in a row when every label fits under its ring at the phone text
    size, and otherwise one ring per row with its label and value beside it.
    """
    spec = spec_of(c, "items")
    items = ring_items(spec)
    title = c.title or (text_of(spec["title"], "ring title") if spec.get("title") else "")
    n = len(items)
    subs = any(it["sub"] for it in items)
    base_w = clamp(48 + 168 * n, 320, 840)
    w = c.width or base_w

    def lay(s: float, rows: int, fixed: bool) -> dict[str, float]:
        pad, row_gap = (16 if c.phone else 22 * s), 14 * s
        hf, lf, sf = c.fs(scaled(10, s)), c.fs(scaled(9, s)), c.fs(scaled(8.5, s))
        top = pad + (hf + 16 * s if title else 0)
        below = 10 * s + lf * 1.3 + (sf * 1.6 if subs else 0)
        cols = math.ceil(n / rows)
        cell_w = (w - 2 * pad) / cols
        dia = min(cell_w * 0.78, 112 * s)
        if fixed and c.height is not None:
            room = (c.height - top - pad - (rows - 1) * row_gap) / rows - below
            dia = min(cell_w * 0.78, room)
        dia = max(dia, 12.0)
        need = top + rows * (dia + below) + (rows - 1) * row_gap + pad
        return {
            "pad": pad,
            "gap": row_gap,
            "hf": hf,
            "lf": lf,
            "sf": sf,
            "top": top,
            "below": below,
            "cols": cols,
            "cell_w": cell_w,
            "dia": dia,
            "need": need,
        }

    def fits(m: dict[str, float]) -> bool:
        room = m["cell_w"] - 8
        return all(
            text_width(it["label"].upper(), m["lf"], "mono", MONO_LS) <= room
            and text_width(it["sub"].upper(), m["sf"], "mono", MONO_LS) <= room
            for it in items
        )

    listed = False  # one ring per row, text beside it (phone only)
    if c.phone:
        s = 1.0
        grids = [lay(s, math.ceil(n / k), True) for k in sorted({min(n, 3), min(n, 2)})[::-1]]
        m = next((g for g in grids if fits(g)), {})
        listed = not m
        m = m or ring_list(c, items, title, w)
    else:
        s = layout_scale(w, base_w, c.height, lambda k: lay(k, 1, False)["need"])
        rows = 1
        if c.height is not None:
            rows = max(range(1, n + 1), key=lambda r: (round(lay(s, r, True)["dia"], 3), -r))
        m = lay(s, rows, True)
    if c.phone and c.height is not None and m["need"] > c.height + 0.01:
        raise ForgeError(
            f"ring on a phone needs a height of at least {math.ceil(m['need'])}, "
            f"got {num(c.height)}; drop --height or list fewer items"
        )
    h = c.height or m["need"]
    oy = max(0.0, (h - m["need"]) / 2)
    dia, cols, cell_w = m["dia"], int(m["cols"]), m["cell_w"]
    sw = max(dia * 0.085, 2.0)
    r = dia / 2 - sw / 2
    circ = 2 * math.pi * r
    desc = "; ".join(
        f"{it['label']} {it['pct']}%" + (f" ({it['sub']})" if it["sub"] else "") for it in items
    )
    art = Art(w, h, title or "Progress rings", "Progress rings: " + desc)
    p = c.theme
    frame(c, art, rx=clamp(14 * s, 6, 24))
    if title:
        heading(c, art, title, x=m["pad"], y=oy + m["pad"] + m["hf"], size=m["hf"])
    clock, begins, item = paced(
        c,
        n,
        distance=circ * n,
        item=0.9 if c.preset.name == "short" else None,
        share=0.3,
        cap=2.4,
    )
    arcs = []
    for k, it in enumerate(items):
        if listed:
            cx, cy = m["pad"] + dia / 2, oy + m["top"] + k * (m["row"] + m["gap"]) + m["row"] / 2
        else:
            row, col = divmod(k, cols)
            shift = (cols - min(cols, n - row * cols)) * cell_w / 2
            cx = m["pad"] + shift + cell_w * (col + 0.5)
            cy = oy + m["top"] + row * (dia + m["below"] + m["gap"]) + dia / 2
        color = c.tone(it["tone"])
        art.body.append(
            el(
                "circle",
                cx=cx,
                cy=cy,
                r=r,
                fill="none",
                stroke=p.panel_stroke,
                stroke_width=sw,
                opacity=0.6,
            )
        )
        floor = c.fs(FONT_FLOOR)
        value, size = shrink(f"{it['pct']}%", 2 * r - sw - 6, max(dia * 0.22, floor), "bold", floor)
        art.body.append(
            sans(c, value, cx, cy + size * 0.35, p.ink, size, "b", text_anchor="middle")
        )
        if listed:  # label lines, then value / max, centered on the ring
            tx = m["pad"] + dia + 14
            lines = wrap(it["label"].upper(), w - m["pad"] - tx, m["lf"], "mono", MONO_LS, 2)
            sub = snug(it["sub"].upper(), w - m["pad"] - tx, m["sf"], "mono", MONO_LS)
            block = len(lines) * m["lf"] * 1.35 + (m["sf"] * 1.5 if sub else 0)
            y = cy - block / 2 - m["lf"] * 0.35
            for line in lines:
                y += m["lf"] * 1.35
                art.body.append(mono(c, line, tx, y, p.text, m["lf"]))
            if sub:
                art.body.append(mono(c, sub, tx, y + m["sf"] * 1.5, p.dim, m["sf"]))
        else:
            room = cell_w - 8 * s
            label = snug(it["label"].upper(), room, m["lf"], "mono", MONO_LS)
            ly = cy + dia / 2 + 10 * s + m["lf"]
            if label:
                art.body.append(mono(c, label, cx, ly, p.text, m["lf"], text_anchor="middle"))
            sub = snug(it["sub"].upper(), room, m["sf"], "mono", MONO_LS)
            if sub:
                art.body.append(
                    mono(c, sub, cx, ly + m["sf"] * 1.6, p.dim, m["sf"], text_anchor="middle")
                )
        if it["frac"] <= 0:
            continue
        arc = num(circ * it["frac"])
        a, b = begins[k] / clock.dur, (begins[k] + item) / clock.dur
        arcs.append(
            el(
                "circle",
                animate("stroke-dashoffset", [(0, arc), (a, arc), (b, 0)], clock, ease=EASE_IN_OUT),
                cx=cx,
                cy=cy,
                r=r,
                fill="none",
                stroke=color,
                stroke_width=sw,
                stroke_linecap="round",
                stroke_dasharray=f"{arc} {num(circ)}",
                stroke_dashoffset=0,
                transform=f"rotate(-90 {num(cx)} {num(cy)})",
            )
        )
    art.body.append(el("g", veil(clock), *arcs))
    return art


# ---------------------------------------------------------------- skyline

# The 2:1 view of references/isometric.md: azimuth 45 degrees, k = sin(elevation) = 0.5. World x
# and y lie on the ground (x runs right and down on screen, y left and down), z points up.
ISO_C = ISO_S = math.sqrt(0.5)
ISO_K = 0.5
ISO_ZF = math.sqrt(1 - ISO_K * ISO_K)
SKY_CELL = 0.78  # a day's footprint side, as a share of the grid pitch
SKY_ROUND = 0.22  # its corner radius, as a share of the side
SKY_CREASE = 0.12  # the lid crease's inset, as a share of the side
SKY_RISE = (0.0, 0.42, 0.9, 1.45, 2.05)  # block height per level, in pitches
SKY_PROUD = 0.35  # the busiest day stands this much taller than its level
SKY_MARGIN, SKY_SLAB, SKY_SLAB_ROUND = 0.45, 0.5, 0.6  # base slab margin, thickness, corner
SKY_LIFT = 0.45  # how far below its place a band starts its rise, in pitches

Pt = tuple[float, float]
Run = list[tuple[bool, Pt]]  # (is an arc, world point) steps of a ring, clockwise on screen


def iso(x: float, y: float, z: float = 0.0) -> Pt:
    """A world point on screen, in units of the world."""
    return (x - y) * ISO_C, (x + y) * ISO_S * ISO_K - z * ISO_ZF


def sky_ring(x0: float, y0: float, x1: float, y1: float, r: float) -> tuple[Pt, Run, Pt, Run]:
    """A rounded rectangle on the ground: (left extreme, upper run, right extreme, lower run).

    The extremes are where a block's walls stand: the middle of the left and right corner
    arcs. The upper run walks the far edges from the left extreme to the right one, the lower
    run the camera-facing edges back. A circle of radius r projects to an r by r * k ellipse
    with level axes, so every corner is one SVG arc.
    """
    q = r * math.sqrt(0.5)
    left, right = (x0 + r - q, y1 - r + q), (x1 - r + q, y0 + r - q)
    upper = [(True, (x0, y1 - r)), (False, (x0, y0 + r)), (True, (x0 + r, y0))]
    upper += [(False, (x1 - r, y0)), (True, right)]
    lower = [(True, (x1, y0 + r)), (False, (x1, y1 - r)), (True, (x1 - r, y1))]
    lower += [(False, (x0 + r, y1)), (True, left)]
    return left, upper, right, lower


def backwards(start: Pt, run: Run) -> Run:
    """The run walked the other way, from its last point back to start."""
    pts = [start, *(pt for _, pt in run)]
    return [(run[i][0], pts[i]) for i in range(len(run) - 1, -1, -1)]


class IsoPen:
    """One path from world points: an absolute start, then steps between rounded screen points,
    so relative steps never drift."""

    def __init__(self, at: Pt, z: float) -> None:
        self.at = self.screen(at, z)
        self.d = [f"M{num(self.at[0])} {num(self.at[1])}"]

    @staticmethod
    def screen(pt: Pt, z: float) -> Pt:
        x, y = iso(pt[0], pt[1], z)
        return round(x, 2), round(y, 2)

    def to(self, pt: Pt, z: float, arc: float = 0.0, sweep: int = 1) -> IsoPen:
        nxt = self.screen(pt, z)
        dx, dy = num(nxt[0] - self.at[0]), num(nxt[1] - self.at[1])
        if arc:
            self.d.append(f"a{num(arc)} {num(arc * ISO_K)} 0 0 {sweep} {dx} {dy}")
        else:
            self.d.append(f"v{dy}" if dx == "0" else f"l{dx} {dy}")
        self.at = nxt
        return self

    def run(self, steps: Run, z: float, r: float, sweep: int = 1) -> IsoPen:
        for is_arc, pt in steps:
            self.to(pt, z, r if is_arc else 0.0, sweep)
        return self

    def path(self, close: bool = False) -> str:
        return "".join(self.d) + ("z" if close else "")


def sky_block(a: float, r: float, h: float) -> tuple[str, str]:
    """A day's block on an a by a footprint at the origin: (silhouette, lid crease) paths.

    The silhouette is the hull of the lid ring at height h and the foot ring, one closed path;
    the crease is the camera-facing run of the lid ring inset by SKY_CREASE.
    """
    left, upper, right, lower = sky_ring(0, 0, a, a, r)
    hull = IsoPen(left, h).run(upper, h, r).to(right, 0).run(lower, 0, r).path(close=True)
    e = SKY_CREASE * a
    _, _, inner, run = sky_ring(e, e, a - e, a - e, r - e)
    return hull, IsoPen(inner, h).run(run, h, r - e).path()


def sky_tile(a: float, r: float) -> str:
    """An empty day: the foot ring alone, flat on the slab."""
    left, upper, _, lower = sky_ring(0, 0, a, a, r)
    return IsoPen(left, 0).run(upper, 0, r).run(lower, 0, r).path(close=True)


def sky_slab(x1: float, y1: float, m: float, r: float, t: float) -> tuple[str, str]:
    """The base slab under a grid from (0, 0) to (x1, y1): (far outline, front skirt).

    The far outline is the upper run of its top ring, painted before the blocks. The skirt is
    the band of front faces below the top ring's camera-facing run, painted after them: no
    block stands there, and it hides a rising band's foot.
    """
    left, upper, right, lower = sky_ring(-m, -m, x1 + m, y1 + m, r)
    far = IsoPen(left, 0).run(upper, 0, r).path()
    skirt = IsoPen(right, 0).run(lower, 0, r).to(left, -t)
    skirt.run(backwards(right, lower), -t, r, sweep=0)
    return far, skirt.path(close=True)


@dataclass(frozen=True)
class SkyLay:
    """The skyline laid out on a canvas: scale, pitch, origin and where its text goes."""

    s: float
    pad: float
    p: float  # px between days
    ox: float  # the world origin on screen
    oy: float
    height: float
    head: str  # the title as drawn, or ""
    hf: float
    lines: tuple[str, ...]  # the caption: (total, date range) on one baseline, or stacked
    two: bool
    cf: float
    clear: bool  # the text fits its corners, clear of the figure


def kind_skyline(c: Ctx) -> Art:
    """Contribution year as an isometric city: one rounded block per day on a base slab, its
    height set by the day's level, in the line-figure style of references/isometric.md.

    --data takes the calendar shape, {"days": [{"date", "count"}, ...]} or {"start", "counts":
    [...]}. The last 53 weeks show, Sunday first, oldest at the front left; a phone layout shows
    the last 26 weeks at the year's levels. Levels are the calendar's quartiles of the active
    days; the outlines climb from a quiet tint of the theme's ok green, or of the accent with
    --variant accent, to the full tone. Each block is a plate in the card color with its
    silhouette and one crease, painted back to front so nearer blocks hide what stands behind;
    the busiest day stands a little proud and carries the one bright edge. Depth bands rise in,
    oldest first, at most 10 animated groups; on a loop the bright edge pulses while the city
    stands, then the city fades and rises again on the same clock.
    """
    spec = spec_of(c, "days")
    days = calendar_days(spec)
    variant = c.variant or "green"
    if variant not in ("green", "accent"):
        raise ForgeError(f"skyline variant must be green or accent, got {variant!r}")
    last = max(days)
    try:
        start = last - timedelta(days=(last.weekday() + 1) % 7 + 52 * 7)
    except OverflowError as exc:
        raise ForgeError(
            f"skyline needs 53 weeks before its last day; {last.isoformat()} is too early"
        ) from exc
    year = [days.get(start + timedelta(days=k), 0.0) for k in range((last - start).days + 1)]
    active = sorted(v for v in year if v > 0)
    cuts = [active[len(active) * q // 4] for q in (1, 2, 3)] if active else [0.0, 0.0, 0.0]
    weeks = 26 if c.phone else 53
    skip = (53 - weeks) * 7
    first = start + timedelta(days=skip)
    counts = year[skip:]
    total, best = sum(counts), max(counts)
    peak = counts.index(best) if best > 0 else -1
    # (depth, row, col, level, height in pitches); depth is world x + y, growing toward the
    # viewer, so sorting by it paints back to front
    cells = []
    for k, v in enumerate(counts):
        col, row = divmod(k, 7)
        level = 0 if v <= 0 else 1 + sum(v > cut for cut in cuts)
        rise_k = SKY_RISE[level] + (SKY_PROUD if k == peak else 0.0)
        cells.append((row + weeks - 1 - col, row, col, level, rise_k))
    cells.sort()

    # the figure in pitches: its box, and the two long edges text must stay clear of
    a, m, t, rs = SKY_CELL, SKY_MARGIN, SKY_SLAB, SKY_SLAB_ROUND
    r = SKY_ROUND * a
    gx, gy = 6 + a, weeks - 1 + a
    slab_left, _, slab_right, _ = sky_ring(-m, -m, gx + m, gy + m, rs)
    x_lo, x_hi = iso(*slab_left)[0], iso(*slab_right)[0]
    y_hi = iso(gx + m - rs, gy + m - rs, -t)[1] + rs * ISO_K
    y_lo = min(
        iso(rs - m, rs - m)[1] - rs * ISO_K,
        *(iso(row + r, weeks - 1 - col + r, z)[1] - r * ISO_K for _, row, col, _, z in cells),
    )
    tallest = max(z for *_, z in cells)
    far_x, far_y = iso(-m, gy + m, tallest)  # the left corner, raised to the tallest block
    near_x, near_y = iso(gx + m, gy + m, -t)  # the front corner, at the foot of the slab
    slope = ISO_S * ISO_K / ISO_C  # both long edges climb this many px per px to the right
    box_w, box_h = x_hi - x_lo, y_hi - y_lo

    title = c.title or (text_of(spec["title"], "skyline title") if spec.get("title") else "")
    span = f"{MONTHS[first.month - 1]} {first.year} - {MONTHS[last.month - 1]} {last.year}"
    say = (f"{fmt_count(total)} contributions".upper(), span.upper())
    years = f"{first.year} - {last.year}" if first.year != last.year else str(last.year)
    brief = (fmt_count(total), years)  # what a stacked caption falls back to
    w = c.width or 840

    def lay(s: float, top_band: bool, two: bool, low_band: bool) -> SkyLay:
        """The layout at scale s, the title in a band of its own or in the empty top left
        corner, the caption on one line or two, in a band or in the empty bottom right."""
        pad = max(20 * s, 12.0)
        hf, cf = c.fs(scaled(10, s)), c.fs(scaled(8.5, s))
        room = w - 2 * pad
        head = fit(title.upper(), room, hf, "mono", MONO_LS) if title else ""
        rows = 2 if two else 1
        lines = say
        cw = text_width(" ".join(say), cf, "mono", MONO_LS)
        if two:
            picks = (
                full if text_width(full, cf, "mono", MONO_LS) <= room else short
                for full, short in zip(say, brief, strict=True)
            )
            lines = tuple(snug(text, room, cf, "mono", MONO_LS) for text in picks)
            cw = max(text_width(x, cf, "mono", MONO_LS) for x in lines)
        top = hf * 1.25 + 8 * s if head and top_band else 0.0
        low = cf * (1.4 * rows - 0.4) + 8 * s if low_band else 0.0
        p = room / box_w
        if c.height is not None:
            p = min(p, (c.height - 2 * pad - top - low) / box_h)
        p = max(p, 0.05)
        need = 2 * pad + top + low + box_h * p
        h = c.height or need
        oy = pad + top + max(0.0, (h - need) / 2) - y_lo * p
        ox = (w - box_w * p) / 2 - x_lo * p
        gap = 6 * s
        clear = two or cw <= room
        if head and not top_band:  # the title's lower right corner stays above the far edge
            hx = pad + text_width(head, hf, "mono", MONO_LS)
            edge = oy + far_y * p - (hx - ox - far_x * p) * slope
            clear = clear and pad + hf * 1.25 + gap <= edge
        if not low_band:  # the caption's upper left corner stays below the front edge
            cx = w - pad - min(cw, room)
            edge = oy + near_y * p - (cx - ox - near_x * p) * slope
            clear = clear and h - pad - cf * (1.4 * rows - 0.4) - gap >= edge
        return SkyLay(s, pad, p, ox, oy, h, head, hf, lines, two, cf, clear)

    def settle(top_band: bool, two: bool, low_band: bool) -> SkyLay:
        def need(k: float) -> float:
            return lay(k, top_band, two, low_band).height

        return lay(layout_scale(w, 840, c.height, need), top_band, two, low_band)

    plans = [
        (top, two, low) for low in (False, True) for top in (False, True) for two in (False, True)
    ]
    got = next((g for g in (settle(*q) for q in plans) if g.clear), settle(True, True, True))
    p, s, h = got.p, got.s, got.height

    lit = f"; the busiest, {(first + timedelta(days=peak)).isoformat()}, has {fmt_count(best)}"
    desc = (
        f"Contribution skyline from {first.isoformat()} to {last.isoformat()}: "
        f"{fmt_count(total)} contributions on {sum(v > 0 for v in counts)} days, one block "
        f"per day that rises with its level{lit if peak >= 0 else ''}."
    )
    art = Art(w, h, title or "Contribution skyline", desc)
    th = c.theme
    frame(c, art, rx=clamp(14 * s, 6, 24), solid=True)

    # plates repeat the card, outlines climb the level ramp, and one edge is bright
    plate = th.bg
    tone = c.tone("ok") if variant == "green" else c.pal.ink
    quiet = tune(mix(th.bg, tone, 0.3), marks=c.marks_on)
    ramp = [quiet, *(tune(mix(quiet, tone, f), marks=c.marks_on) for f in (1 / 3, 2 / 3)), tone]
    hi = c.mark(th.ink)
    mid = c.mark(composite(th.dim, th.bg))
    lo = th.panel_stroke  # under half opacity: a texture for empty days, not a mark
    pen = {
        "stroke_width": num(clamp(0.06 * p, 0.9, 1.5)),
        "stroke_linejoin": "round",
        "stroke_linecap": "round",
    }

    # Every plate is drawn through <use>. It repeats the card color on purpose, to hide what
    # stands behind it; validate_svg does not follow <use>, and a plate read as a graphic
    # would be 1:1 on the card. The outlines are theme tokens tuned to 3:1, or a texture under
    # half opacity (lo and the creases).
    ap, rp = a * p, r * p
    art.defs.append(el("path", id=c.id("k0"), d=sky_tile(ap, rp), fill=plate, stroke=lo, **pen))
    blocks = [(f"k{level}", level, SKY_RISE[level]) for level in range(1, 5)]
    if peak >= 0:
        level = next(lvl for _, row, col, lvl, _ in cells if row + 7 * col == peak)
        blocks.append(("kp", level, SKY_RISE[level] + SKY_PROUD))
    shapes = {}
    for name, level, z in blocks:
        hull, crease = sky_block(ap, rp, z * p)
        shapes[name] = hull
        stroke = ramp[level - 1]
        art.defs.append(
            el(
                "g",
                el("path", d=hull, stroke=stroke),
                el("path", d=crease, fill="none", stroke=fade(stroke, 0.45)),
                id=c.id(name),
                fill=plate,
                **pen,
            )
        )
    far, skirt = sky_slab(gx * p, gy * p, m * p, rs * p, t * p)
    art.defs.append(el("path", id=c.id("skirt"), d=skirt, fill=plate))

    # depth bands, back to front, each rising in on its own beat: nearest (oldest) first
    n_bands = 10 if weeks == 53 else 8
    bands: list[list[tuple[int, int, int]]] = [[] for _ in range(n_bands)]
    for depth, row, col, level, _ in cells:
        bands[depth * n_bands // (weeks + 6)].append((row, col, level))
    bands = [b for b in bands if b]
    clock, begins, item = paced(c, len(bands), distance=w)
    pulse = ""
    done, stop = (max(begins) + item) / clock.dur + 0.05, 1 - clock.exit - 0.04
    if clock.loop and stop - done > 0.1:
        beats = max(1, round((stop - done) * clock.dur / 2.4))
        step = (stop - done) / beats
        frames: list[tuple[float, object]] = [(0, 1), (done, 1)]
        for j in range(beats):
            frames += [(done + (j + 0.5) * step, 0.2), (done + (j + 1) * step, 1)]
        pulse = animate("stroke-opacity", frames, clock, ease=EASE_IN_OUT)
    layer = []
    for i, band in enumerate(bands):
        parts = []
        for row, col, level in band:
            x, y = iso(row * p, (weeks - 1 - col) * p)
            x, y = num(got.ox + x, 1), num(got.oy + y, 1)
            name = "kp" if row + 7 * col == peak else f"k{level}"
            parts.append(el("use", href=f"#{c.id(name)}", x=x, y=y))
            if name == "kp":  # the bright edge, right above its block in paint order
                parts.append(
                    el(
                        "path",
                        pulse,
                        d=shapes["kp"],
                        transform=f"translate({x} {y})",
                        fill="none",
                        stroke=hi,
                        **pen,
                    )
                )
        begin = begins[len(bands) - 1 - i]
        layer.append(el("g", rise(clock, begin, item, dy=SKY_LIFT * p), *parts))
    at = f"translate({num(got.ox)} {num(got.oy)})"
    art.body.append(el("path", d=far, transform=at, fill="none", stroke=mid, **pen))
    art.body.append(el("g", veil(clock), *layer))
    art.body.append(el("use", href=f"#{c.id('skirt')}", x=num(got.ox), y=num(got.oy)))
    art.body.append(el("path", d=skirt, transform=at, fill="none", stroke=mid, **pen))

    if got.head:
        heading(c, art, got.head, x=got.pad, y=got.pad + got.hf, size=got.hf)
    # the caption: the total in body text, the date range in label text, right-aligned
    right, base, cf = w - got.pad, h - got.pad, got.cf
    count, when = got.lines
    if when:
        art.body.append(mono(c, when, right, base, th.dim, cf, text_anchor="end"))
    if got.two:
        base -= cf * 1.4
    else:
        right -= text_width(" " + when, cf, "mono", MONO_LS)
    if count:
        art.body.append(mono(c, count, right, base, th.text, cf, text_anchor="end"))
    return art


# ---------------------------------------------------------------- registry and samples


@dataclass(frozen=True)
class KindSpec:
    render: Callable[[Ctx], Art]
    timing: str
    about: str
    # None: --size lays the kind out at the canvas (native). A pair (scaled): the kind is
    # drawn at its own layout size, which may grow up to this many times its default width
    # and height toward the canvas shape, then scaled into the canvas by the root viewBox.
    stretch: tuple[float, float] | None = None
    # True: --device phone draws a PHONE_W layout with PHONE_TEXT text. False: the kind has
    # no text or no width to lose (loader, divider), so one file serves every screen.
    phone: bool = False

    @property
    def sizing(self) -> str:
        return "native" if self.stretch is None else "scaled"


KINDS: dict[str, KindSpec] = {
    "tiles": KindSpec(kind_tiles, "short", "stat tiles grid", (3, 2), phone=True),
    "hero": KindSpec(
        kind_hero,
        "long",
        "title, rotating taglines, status pill, node constellation",
        (2, 2.5),
        phone=True,
    ),
    "marquee": KindSpec(
        kind_marquee, "ambient", "seamless strip of text chips at constant px/s", (3, 1), phone=True
    ),
    "chart": KindSpec(
        kind_chart, "short", "line chart that draws in, peak marker", (3, 3), phone=True
    ),
    "bars": KindSpec(kind_bars, "short", "progress bars that grow", (3, 1), phone=True),
    "flow": KindSpec(
        kind_flow,
        "medium",
        "nodes and edges with packets; JSON or text like 'a -> b, c'",
        (3, 3),
        phone=True,
    ),
    "loader": KindSpec(
        kind_loader, "medium", "11 loaders: spinner, dots, bars, ... (--variant)", (1, 1)
    ),
    "typing": KindSpec(kind_typing, "long", "terminal typing lines", (3, 1), phone=True),
    "divider": KindSpec(kind_divider, "medium", "hairline divider with a pulse", (3, 1)),
    "badge": KindSpec(kind_badge, "medium", "label and value pill with a shine sweep", (1, 1)),
    "banner": KindSpec(
        kind_banner,
        "long",
        "header or footer banner: kicker, title, lines taking turns over a drifting shape "
        "(--variant wave, waving, slice, rounded, cylinder, speech)",
        phone=True,
    ),
    "heading": KindSpec(
        kind_heading,
        "medium",
        "numbered section header with an accent rule that draws in; ship as --theme both",
        phone=True,
    ),
    "timeline": KindSpec(
        kind_timeline,
        "long",
        "career or history rail, current item pulses (--variant vertical)",
        phone=True,
    ),
    "stats": KindSpec(
        kind_stats, "short", "summary card: glyph rows and a grade ring that draws in", phone=True
    ),
    "streak": KindSpec(
        kind_streak, "short", "total, current and longest streak; reads calendar data", phone=True
    ),
    "logos": KindSpec(
        kind_logos,
        "short",
        "logo wall of SVG, PNG/WebP or text pills; ambient = marquee",
        phone=True,
    ),
    "breakdown": KindSpec(
        kind_breakdown,
        "short",
        "parts of a whole with a legend: stacked bar, --variant donut or pie",
        phone=True,
    ),
    "radar": KindSpec(
        kind_radar,
        "short",
        "radar of 3 to 8 axes, polygon grows from the center, optional compare",
        phone=True,
    ),
    "calendar": KindSpec(
        kind_calendar, "short", "53-week contribution heatmap (--variant accent)", phone=True
    ),
    "card": KindSpec(
        kind_card,
        "medium",
        "project or repo card: status, summary, tags, language, stars, forks, shine",
        phone=True,
    ),
    "quote": KindSpec(
        kind_quote, "long", "quote card; several quotes take turns, one fades in", phone=True
    ),
    "ring": KindSpec(kind_ring, "short", "progress rings that draw in, static values", phone=True),
    "skyline": KindSpec(
        kind_skyline,
        "short",
        "contribution year as an isometric city, busiest day lit (--variant accent)",
        phone=True,
    ),
}
# Kinds with no card of their own keep a transparent margin when scaled into a canvas.
UNFRAMED = frozenset({"loader", "divider", "badge"})


def sample_counts(days: int = 371) -> list[int]:
    """A repeatable made-up year: busy weekdays, quiet weekends, a few spikes."""
    seed, out = 7, []
    for i in range(days):
        seed = (seed * 1103515245 + 12345) % 2**31
        roll = seed % 100
        weekend = i % 7 in (0, 6)
        if roll < (60 if weekend else 22):
            out.append(0)
        else:
            out.append(1 + roll % (4 if weekend else 11) + (24 if roll > 97 else 0))
    return out


SAMPLE_LOGOS = {
    "Northwind": (
        '<svg viewBox="0 0 24 24"><path d="M3 20L12 4l9 16z" fill="none" stroke="currentColor"'
        ' stroke-width="2" stroke-linejoin="round"/></svg>'
    ),
    "Bluefin": (
        '<svg viewBox="0 0 24 24"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0" stop-color="#22d3ee"/><stop offset="1" stop-color="#6366f1"/>'
        '</linearGradient></defs><circle cx="12" cy="12" r="9" fill="url(#g)"/></svg>'
    ),
    "Quartz": '<svg viewBox="0 0 24 24"><path d="M12 2l9 5v10l-9 5-9-5V7z"/></svg>',
    "Lumen": (
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">'
        '<rect x="3" y="3" width="18" height="18" rx="5"/>'
        '<circle cx="12" cy="12" r="3.5" fill="currentColor" stroke="none"/></svg>'
    ),
}

SAMPLES: dict[str, Any] = {
    "tiles": {
        "items": [
            {"value": "99.9%", "label": "uptime", "tone": "ok"},
            {"value": "1.2k", "label": "stars"},
            {"value": "48", "label": "releases"},
            {"value": "<1s", "label": "build time"},
        ]
    },
    "hero": {
        "kicker": "Animated SVG",
        "title": "svg-forge",
        "taglines": [
            "Self-contained animated SVGs",
            "SMIL and CSS, no script",
            "Renders in READMEs and on the web",
            "Dark and light from one command",
        ],
        "status": "Building in public",
        "meta": "MIT licensed",
        "nodes": ["core", "cli", "api", "docs", "ci", "web"],
    },
    "marquee": [
        "python",
        "typescript",
        "rust",
        "go",
        "docker",
        "kubernetes",
        "terraform",
        "postgres",
        "redis",
        "react",
        "vite",
        "github actions",
    ],
    "chart": {
        "title": "Weekly active users",
        "values": [120, 132, 128, 150, 171, 165, 190, 214, 208, 236, 251, 247],
        "labels": ["W1", "W2", "W3", "W4", "W5", "W6", "W7", "W8", "W9", "W10", "W11", "W12"],
    },
    "bars": {
        "title": "Languages",
        "items": [
            {"label": "Python", "value": 46},
            {"label": "TypeScript", "value": 31},
            {"label": "Shell", "value": 14},
            {"label": "Other", "value": 9, "tone": "muted"},
        ],
    },
    "flow": {
        "title": "CI pipeline",
        "nodes": ["commit", "build", "test", "scan", {"id": "deploy", "tone": "ok"}],
        "edges": [
            ["commit", "build"],
            ["build", "test"],
            ["build", "scan"],
            ["test", "deploy"],
            ["scan", "deploy"],
        ],
    },
    "loader": None,
    "typing": {
        "title": "bash",
        "prompt": "$",
        "lines": [
            {"cmd": "python forge.py --kind flow --out flow.svg", "out": ["wrote flow.svg"]},
            {"cmd": "python validate_svg.py flow.svg", "out": ["flow.svg: ok"], "tone": "ok"},
        ],
    },
    "divider": None,
    "badge": {"label": "build", "value": "passing", "tone": "ok"},
    "banner": {
        "kicker": "Open source inventory",
        "title": "Northwind",
        "lines": [
            "Realtime stock for small shops",
            "Works offline, syncs when back",
            "MIT licensed, self-host in minutes",
        ],
        "section": "header",
    },
    "heading": {"number": "01", "title": "Featured projects", "subtitle": "Built in the open"},
    "timeline": {
        "items": [
            {"start": "2016", "end": "2018", "title": "Support engineer", "subtitle": "Help desk"},
            {"start": "2018", "end": "2021", "title": "Developer", "subtitle": "Payments API"},
            {
                "start": "2021",
                "end": "2024",
                "title": "Senior developer",
                "subtitle": "Platform team",
            },
            {
                "start": "2024",
                "title": "Staff engineer",
                "subtitle": "Developer experience",
                "current": True,
            },
        ]
    },
    "stats": {
        "title": "Open source stats",
        "rows": [
            {"label": "Stars earned", "value": "1.2k", "glyph": "star"},
            {"label": "Commits this year", "value": "864", "glyph": "commit"},
            {"label": "Pull requests", "value": "96", "glyph": "pull"},
            {"label": "Issues opened", "value": "41", "glyph": "issue"},
            {"label": "Contributed to", "value": "18", "glyph": "repo"},
        ],
        "grade": {"label": "A+", "value": 0.86},
    },
    "streak": {
        "total": 1284,
        "total_range": "Oct 5, 2025 - Present",
        "current": 12,
        "current_range": "Sep 29 - Oct 10",
        "longest": 41,
        "longest_range": "Mar 2 - Apr 11",
    },
    "logos": {
        "items": [
            {"label": "Northwind", "svg": SAMPLE_LOGOS["Northwind"], "color": "#38bdf8"},
            {"label": "Bluefin", "svg": SAMPLE_LOGOS["Bluefin"]},
            {"label": "Quartz", "svg": SAMPLE_LOGOS["Quartz"], "color": "#a78bfa"},
            {"label": "Lumen", "svg": SAMPLE_LOGOS["Lumen"], "color": "#f59e0b"},
            {"label": "Tidepool"},
            {"label": "Paperplane"},
        ]
    },
    "breakdown": {
        "title": "Top languages",
        "items": [
            {"label": "Python", "value": 41.8},
            {"label": "TypeScript", "value": 23.6},
            {"label": "Rust", "value": 14.2},
            {"label": "Go", "value": 9.7},
            {"label": "Shell", "value": 6.1},
            {"label": "Dockerfile", "value": 4.6},
        ],
    },
    "radar": {
        "title": "Project health",
        "max": 100,
        "series": ["This release", "Last release"],
        "axes": [
            {"label": "Security", "value": 76, "compare": 58},
            {"label": "Tests", "value": 84, "compare": 66},
            {"label": "Types", "value": 72, "compare": 70},
            {"label": "Docs", "value": 61, "compare": 42},
            {"label": "Speed", "value": 88, "compare": 74},
            {"label": "Uptime", "value": 93, "compare": 90},
        ],
    },
    "calendar": {"start": "2025-10-05", "counts": sample_counts()},
    "card": {
        "title": "Northwind",
        "description": (
            "A tiny job queue for Python services: retries with backoff, cron schedules and "
            "a live dashboard, all on one Postgres table."
        ),
        "status": "live",
        "date": "Mar 2026",
        "language": "Python",
        "stars": 1240,
        "forks": 86,
        "tags": ["python", "postgres", "queue", "cron", "asyncio", "dashboard", "cli"],
    },
    "quote": {
        "quotes": [
            {
                "text": (
                    "Ship the small version first. What people do with it on Tuesday beats "
                    "the plan you wrote on Monday."
                ),
                "author": "Northwind handbook",
            },
            {
                "text": (
                    "A good default is a decision nobody has to make, and nobody has to undo."
                ),
                "author": "Bluefin design notes",
            },
            {
                "text": ("Every alert should say what broke, who it hurts and what to try first."),
                "author": "Quartz on-call guide",
            },
        ]
    },
    "ring": {
        "items": [
            {"label": "Coverage", "value": 87},
            {"label": "Tasks", "value": 18, "max": 24},
            {"label": "Docs", "value": 64, "tone": "ok"},
        ]
    },
    "skyline": {"start": "2025-10-05", "counts": sample_counts()},
}


# ---------------------------------------------------------------- render


def font_stack(value: str | None) -> str:
    if value is None:
        return SANS
    if value in FONT_PRESETS:
        return FONT_PRESETS[value]
    if not FONT_STACK.fullmatch(value) or "url" in value.lower():
        raise ForgeError("--font-stack takes sans, mono, serif, system or a plain font-family list")
    return value


@dataclass(frozen=True)
class Canvas:
    """Root size and viewBox of a scaled kind fitted into a --size canvas."""

    width: float
    height: float
    box: tuple[float, float, float, float]  # x, y, width, height in the kind's own units


def assemble(c: Ctx, art: Art, canvas: Canvas | None = None) -> str:
    p = c.prefix
    css = [
        f".{p}m{{font-family:{MONO};font-weight:700;letter-spacing:{num(MONO_LS)}px}}",
        f".{p}s{{font-family:{c.sans};font-weight:600}}",
        f".{p}b{{font-family:{c.sans};font-weight:800}}",
        *art.css,
    ]
    if c.reduced == "respect":
        css.append(
            f"@media (prefers-reduced-motion: reduce){{.{p}root *{{animation-delay:0s!important;"
            "animation-duration:1ms!important;animation-iteration-count:1!important;"
            "animation-fill-mode:forwards!important}}"
        )
    if canvas is None:
        w, h = num(art.width), num(art.height)
        size = f'width="{w}" height="{h}" viewBox="0 0 {w} {h}"'
    else:
        box = " ".join(num(v, 3) for v in canvas.box)
        size = (
            f'width="{num(canvas.width)}" height="{num(canvas.height)}" viewBox="{box}" '
            'preserveAspectRatio="xMidYMid meet"'
        )
    head = (
        f'<svg xmlns="{SVG_NS}" {size} role="img" '
        f'aria-labelledby="{p}title {p}desc" class="{p}root">'
    )
    parts = [
        head,
        f'<title id="{p}title">{esc(art.title)}</title>',
        f'<desc id="{p}desc">{esc(art.desc[:600])}</desc>',
        f"<style>{html.escape(''.join(css), quote=False)}</style>",
    ]
    if art.defs:
        parts.append("<defs>" + "".join(art.defs) + "</defs>")
    parts += [b for b in art.body if b]
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def draw(c: Ctx) -> Art:
    art = KINDS[c.kind].render(c)
    if c.desc:
        art.desc = clean(c.desc)
    return art


def fit_canvas(c: Ctx, size: object) -> tuple[Ctx, Canvas | None, tuple[int, int]]:
    """The context to draw with for --size, the canvas to scale into (scaled kinds only),
    and the canvas size.

    Native kinds lay out at the canvas. Scaled kinds grow their own layout toward the
    canvas shape (at most KindSpec.stretch times their default width and height); the
    root viewBox then centers and scales the drawing into the canvas without distortion.
    """
    base = draw(c)
    bw, bh = base.width, base.height
    try:
        cw, ch, _ = sizes.resolve_size(size, (bw, bh))
    except sizes.SizeError as exc:
        try:  # a width on a very flat or tall kind: keep the width, clamp the height
            cw, _, _ = sizes.resolve_size(size, (bw, bw))
        except sizes.SizeError:
            raise ForgeError(f"--size: {exc}") from exc
        ch = min(max(round(cw * bh / bw), sizes.MIN_SIDE), sizes.MAX_SIDE)
    spec = KINDS[c.kind]
    if spec.stretch is None:
        return replace(c, width=float(cw), height=float(ch)), None, (cw, ch)
    k = min(cw / bw, ch / bh)
    lw, lh = min(cw / k, bw * spec.stretch[0]), min(ch / k, bh * spec.stretch[1])
    grown = replace(
        c,
        width=round(lw, 2) if lw - bw > 0.5 else None,
        height=round(lh, 2) if lh - bh > 0.5 else None,
    )
    return grown, Canvas(cw, ch, (0.0, 0.0, bw, bh)), (cw, ch)


def letterbox(c: Ctx, art: Art, canvas: Canvas) -> Canvas:
    """Center art in the canvas: a viewBox with the canvas's aspect, the margin painted in
    the theme bg (framed kinds on an opaque theme; the others stay transparent)."""
    aw, ah = art.width, art.height
    k = min(canvas.width / aw, canvas.height / ah)
    vw, vh = canvas.width / k, canvas.height / k
    x, y = -(vw - aw) / 2, -(vh - ah) / 2
    margin = max(vw - aw, vh - ah) * k > 0.5
    if margin and c.kind not in UNFRAMED and not c.theme.transparent:
        art.body.insert(
            0, el("rect", x=x - 1, y=y - 1, width=vw + 2, height=vh + 2, fill=c.theme.bg)
        )
    return replace(canvas, box=(x, y, vw, vh))


def build(
    kind: str,
    *,
    theme: str = "dark",
    mode: str | None = None,
    accent: str | None = None,
    size: object = None,
    pair: bool = False,
    timing: str | None = None,
    loop: bool | None = None,
    speed: float | None = None,
    width: float | None = None,
    height: float | None = None,
    title: str | None = None,
    desc: str | None = None,
    data: Any = None,
    variant: str | None = None,
    reduced_motion: str = "ignore",
    font: str | None = None,
    id_prefix: str | None = None,
    device: str = "desktop",
) -> tuple[str, list[str]]:
    """One SVG document and the notes on colors adjusted for contrast. See render()."""
    if kind not in KINDS:
        raise ForgeError(f"unknown kind {kind!r}; choose from {', '.join(KINDS)}")
    if device not in DEVICES:
        raise ForgeError("--device must be desktop, phone or both (the CLI expands both)")
    phone = device == "phone"
    if phone and not KINDS[kind].phone:
        raise ForgeError(
            f"{kind} has no phone layout: one file reads on every screen, so drop --device"
        )
    if phone and size is not None:
        raise ForgeError(f"--device phone draws the card {PHONE_W} px wide; drop --size")
    if phone and width is None:
        width = float(PHONE_W)
    if theme == "both":
        raise ForgeError("theme both is a dark/light pair; render each with pair=True")
    if mode not in (None, "dark", "light"):
        raise ForgeError("mode must be dark or light (the CLI expands both)")
    timing = timing or KINDS[kind].timing
    if timing not in PRESETS:
        raise ForgeError(f"timing must be one of {', '.join(PRESETS)}")
    if reduced_motion not in ("ignore", "respect"):
        raise ForgeError("--reduced-motion must be ignore or respect")
    if size is not None and (width is not None or height is not None):
        raise ForgeError("--size sets the canvas; drop --width and --height")
    for name, value in (("--width", width), ("--height", height)):
        if value is not None and not MIN_EDGE <= value <= sizes.MAX_SIDE:
            raise ForgeError(f"{name} must be between {MIN_EDGE} and {sizes.MAX_SIDE}")
    if speed is not None and not 0 < speed <= 2000:
        raise ForgeError("--speed must be above 0 and at most 2000 px/s")
    if id_prefix is not None and not re.fullmatch(r"[A-Za-z][\w-]{0,23}", id_prefix):
        raise ForgeError("--id-prefix must start with a letter and use letters, digits, - or _")
    picked = None if accent is None else parse_color(accent)
    th, accent_hex, theme_notes = load_theme(theme, picked, mode)
    notes = list(theme_notes)
    preset = PRESETS[timing]
    looping = (preset.loop or kind == "loader") if loop is None else loop
    # a bare kind shipped as one file may sit on either GitHub page
    both_pages = kind in BARE and not pair and not th.transparent
    text_on = text_grounds(th)
    marks_on = page_grounds() if both_pages else mark_grounds(th)
    pal = palette(accent_hex, th, text_on, marks_on)
    if both_pages and pal.ink != accent_ink(accent_hex, th):
        notes.append(
            f"accent {accent_hex} -> {pal.ink} for marks that reach 3:1 on both GitHub "
            "themes (no dark/light pair asked for)"
        )
    ctx = Ctx(
        kind=kind,
        theme=th,
        pal=pal,
        preset=preset,
        loop=looping,
        speed=speed or DEFAULT_SPEED,
        width=width,
        height=height,
        title=clean(title).strip() if title else None,
        desc=desc,
        data=data,
        variant=variant,
        prefix="sf-",
        sans=font_stack(font),
        reduced=reduced_motion,
        text_on=text_on,
        marks_on=marks_on,
        phone=phone,
    )
    canvas = None
    extras: dict[str, object] = {}
    if phone:
        extras["device"] = device
    if size is not None:
        ctx, canvas, extras["size"] = fit_canvas(ctx, size)
    key = next((name for name, t in THEMES.items() if t == th), None)
    if key is None:
        key, extras["theme"] = th.name, astuple(th)
    if both_pages:
        extras["pages"] = "both"
    seed: list[object] = [kind, key, accent_hex, timing, looping, speed, width, height]
    seed += [title, desc, data, variant]
    if extras:
        seed.append(extras)
    digest = hashlib.sha1(json.dumps(seed, sort_keys=True, default=str).encode()).hexdigest()
    ctx = replace(ctx, prefix=id_prefix or f"sf{digest[:6]}-")
    art = draw(ctx)
    if canvas is not None:
        canvas = letterbox(ctx, art, canvas)
    return assemble(ctx, art, canvas), notes


def render(kind: str, **options: Any) -> str:
    """Return one SVG document as a string. Raises ForgeError on bad options or data.

    theme is a preset (themes.list_themes(); dark and light are the GitHub pair), a family
    (github, catppuccin, solarized, high-contrast, transparent), auto:<hex> or #hex, or a
    palette .json path; mode picks its dark or light variant. accent (hex) replaces the
    theme's own accent. size is WxH, a width or a sizes.py preset (see fit_canvas). pair
    marks the file as one half of a dark/light <picture> pair: loader and divider then tune
    their marks to the theme's page instead of both GitHub pages. The other options are
    the CLI flags of the same name.
    """
    return build(kind, **options)[0]


def load_data(value: str | None, *, text_spec: bool = False) -> Any:
    """Inline JSON (starts with [ { or ") or a path to a JSON file.

    With text_spec (the flow kind) a value holding -> is an inline text spec, and a .txt
    file is read as one; both come back as a string for parse_flow_text().
    """
    if value is None:
        return None
    text = value
    if not value.lstrip().startswith(("[", "{", '"')):
        if text_spec and "->" in value:
            return value
        path = Path(value)
        if not path.is_file():
            raise ForgeError(f"--data is neither inline JSON nor a file: {value}")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise ForgeError(f"--data {value} is not readable UTF-8 text: {exc}") from exc
        if text_spec and path.suffix.lower() == ".txt":
            return text
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ForgeError(f"--data is not valid JSON: {exc}") from exc


def write(path: Path, svg: str) -> bool:
    """Write only when the bytes change; return True when the file was (re)written."""
    data = svg.encode("utf-8")
    if path.is_file() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True


SVG_WIDTH = re.compile(r'<svg\b[^>]*?\swidth="([0-9.]+)"')


def svg_width(svg: str) -> str:
    """The root width of an SVG document in whole px, for an <img> width ("" when unset)."""
    found = SVG_WIDTH.search(svg)
    return str(max(1, round(float(found.group(1))))) if found else ""


def src_url(path: str) -> str:
    """A file path as an attribute URL: a space would end a srcset candidate, so encode it."""
    return html.escape(path.replace(" ", "%20"))


def picture(dark: str, light: str, alt: str) -> str:
    return picture_set({("dark", "desktop"): dark, ("light", "desktop"): light}, alt)


def picture_set(
    paths: dict[tuple[str | None, str], str],
    alt: str,
    width: str | None = None,
    breakpoint: int = DESKTOP_MIN,
) -> str:
    """The <picture> for a set of files keyed (theme or None, device).

    Desktop sources come first, each with (min-width: breakpoint px) when there is a phone
    file too, so a wide window takes them before the phone ones; dark before light. The <img>
    is the phone file (dark when there are two), which also serves viewers without <picture>.
    width sets the <img> width attribute (never a height: images in one row that set both
    stack, github/markup#2045); by default it is 100% for a desktop and phone set, else none.
    """
    both_devices = len({d for _, d in paths}) == 2
    lines = ["<picture>"]
    for device in DEVICES:
        for theme in ("dark", "light", None):
            if (theme, device) not in paths:
                continue
            media = [f"(prefers-color-scheme: {theme})"] if theme else []
            if device == "desktop" and both_devices:
                media.append(f"(min-width: {breakpoint}px)")
            if media:  # a lone phone file has no query: it is the <img> below
                srcset = src_url(paths[(theme, device)])
                lines.append(f'  <source media="{" and ".join(media)}" srcset="{srcset}">')
    keys = [("dark", "phone"), (None, "phone"), ("dark", "desktop"), (None, "desktop")]
    img = next(paths[k] for k in keys if k in paths)
    if width is None:
        width = "100%" if both_devices else ""
    size = f' width="{html.escape(width)}"' if width else ""
    lines.append(f'  <img alt="{html.escape(alt)}" src="{src_url(img)}"{size}>')
    lines.append("</picture>")
    return "\n".join(lines)


def epilog() -> str:
    kinds = "\n".join(
        f"  {k:<8} {v.about} (default timing {v.timing}; --size {v.sizing})"
        for k, v in KINDS.items()
    )

    def para(text: str) -> str:
        return textwrap.fill(text, 92, break_on_hyphens=False)

    return "\n\n".join(
        [
            "kinds:\n" + kinds,
            para(
                "--size takes WxH, a width (the kind's aspect gives the height) or a preset: "
                + ", ".join(sizes.list_sizes())
                + ". native kinds lay out at that canvas. scaled kinds draw their own layout, "
                "grown toward the canvas shape where they can, and the root viewBox scales it "
                "in, centered and never distorted; the margin takes the theme background, "
                "except for badge, divider and loader, which stay transparent."
            ),
            para(
                "--theme takes dark or light (GitHub's), both (the GitHub pair), a preset ("
                + ", ".join(themes.list_themes())
                + "), a family (github, catppuccin, solarized, high-contrast, transparent), "
                "auto:<hex> or #hex for a theme built from one brand color, or a palette .json. "
                "--mode dark or light picks the family's variant; --mode both writes NAME-dark.svg "
                "and NAME-light.svg and prints the <picture> snippet. Text reaches 4.5:1 and "
                "marks 3:1 (WCAG); colors that fall short move to the nearest lightness that "
                "passes, noted on stderr. As single files, divider and loader pick marks that "
                "read on both GitHub pages."
            ),
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="forge.py",
        description="Generate a self-contained animated SVG.",
        epilog=epilog(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--kind", required=True, choices=list(KINDS))
    ap.add_argument("--out", help="output .svg; omit to print to stdout (single theme only)")
    ap.add_argument(
        "--width",
        type=float,
        help=f"canvas width in px, {MIN_EDGE} to {sizes.MAX_SIDE} (kind default otherwise)",
    )
    ap.add_argument(
        "--height",
        type=float,
        help=f"canvas height in px, {MIN_EDGE} to {sizes.MAX_SIDE} (most kinds size to content)",
    )
    ap.add_argument(
        "--size", help="canvas: WxH, a width, or a preset like og, readme, card, icon-128"
    )
    ap.add_argument(
        "--theme",
        help="dark (default), light, both, a preset, a family, auto:<hex>, #hex or a palette .json",
    )
    ap.add_argument(
        "--mode",
        choices=["dark", "light", "both"],
        help="the theme's dark or light variant, or both",
    )
    ap.add_argument("--accent", help="hex accent, #rgb or #rrggbb (default: the theme's own)")
    ap.add_argument(
        "--timing", choices=list(PRESETS), help="timing preset (kind default otherwise)"
    )
    loop = ap.add_mutually_exclusive_group()
    loop.add_argument("--loop", dest="loop", action="store_const", const=True, help="loop forever")
    loop.add_argument(
        "--once", dest="loop", action="store_const", const=False, help="play once and hold"
    )
    ap.add_argument(
        "--speed", type=float, help=f"px/s for marquee and ambient (default {DEFAULT_SPEED:g})"
    )
    ap.add_argument("--title", help="visible heading where the kind has one, and the <title>")
    ap.add_argument("--desc", help="override the generated <desc>")
    ap.add_argument(
        "--data",
        help="inline JSON or a path to a JSON file with the kind's items; flow also takes "
        "a text spec, inline ('a -> b, c -[label]-> d') or a .txt file",
    )
    ap.add_argument(
        "--variant",
        help="loader: spinner, dots, bar, pulse, orbit, bars, wave, ring, blocks, clock or "
        "bounce; banner: wave, waving, slice, rounded, cylinder or speech; breakdown: bar, donut "
        "or pie; timeline: horizontal or vertical; calendar and skyline: green or accent",
    )
    ap.add_argument(
        "--device",
        choices=[*DEVICES, "both"],
        default="desktop",
        help=f"desktop (default), phone ({PHONE_W} px layout, text {PHONE_TEXT:g} px or more), "
        "or both: NAME.svg and NAME-mobile.svg with a <picture> that swaps at --breakpoint",
    )
    ap.add_argument(
        "--breakpoint",
        type=int,
        default=DESKTOP_MIN,
        metavar="PX",
        help=f"viewport width where --device both shows the desktop file (default "
        f"{DESKTOP_MIN}, GitHub's large breakpoint; use your page's own, such as 768)",
    )
    ap.add_argument("--reduced-motion", choices=["ignore", "respect"], default="ignore")
    ap.add_argument("--font-stack", help="sans, mono, serif, system, or a font-family list")
    ap.add_argument("--id-prefix", help="prefix for ids and classes (default: hash of the input)")
    return ap


def plan(theme: str | None, mode: str | None) -> list[tuple[str | None, str, str | None]]:
    """(file suffix, theme spec, mode) for each file the CLI writes."""
    if theme == "both":
        if mode not in (None, "both"):
            raise ForgeError(f"--theme both is the GitHub dark and light pair; drop --mode {mode}")
        return [("dark", "dark", None), ("light", "light", None)]
    if theme in ("dark", "light") and mode not in (None, theme):
        raise ForgeError(
            f"--theme {theme} and --mode {mode} disagree; use --theme github --mode {mode}"
        )
    spec = theme or "github"
    if mode == "both":
        return [("dark", spec, "dark"), ("light", spec, "light")]
    return [(None, spec, mode)]


def file_name(stem: Path, theme: str | None, device: str) -> Path:
    """NAME[-dark|-light][-mobile].svg next to the --out path."""
    parts = [stem.name, *([theme] if theme else []), *(["mobile"] if device == "phone" else [])]
    return stem.with_name("-".join(parts) + ".svg")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    svgs: dict[tuple[str | None, str], str] = {}
    notes: list[str] = []
    try:
        if not PHONE_W < args.breakpoint <= 4096:
            raise ForgeError(
                f"--breakpoint must be wider than the {PHONE_W} px phone file and at most "
                f"4096, got {args.breakpoint}"
            )
        files = plan(args.theme, args.mode)
        devices = list(DEVICES) if args.device == "both" else [args.device]
        if len(files) * len(devices) > 1 and not args.out:
            raise ForgeError(
                "a set of files (--theme both, --mode both or --device both) needs --out"
            )
        data = load_data(args.data, text_spec=args.kind == "flow")
        for (suffix, spec, mode), device in itertools.product(files, devices):
            svgs[(suffix, device)], got = build(
                args.kind,
                theme=spec,
                mode=mode,
                accent=args.accent,
                size=args.size,
                pair=len(files) == 2,
                device=device,
                timing=args.timing,
                loop=args.loop,
                speed=args.speed,
                width=args.width,
                height=args.height,
                title=args.title,
                desc=args.desc,
                data=data,
                variant=args.variant,
                reduced_motion=args.reduced_motion,
                font=args.font_stack,
                id_prefix=args.id_prefix,
            )
            notes += got
    except (ForgeError, themes.ThemeError, sizes.SizeError) as exc:
        print(f"forge.py: error: {exc}", file=sys.stderr)
        return 2
    for note in dict.fromkeys(notes):
        print(f"forge.py: note: {note}", file=sys.stderr)
    if not args.out:
        sys.stdout.buffer.write(next(iter(svgs.values())).encode("utf-8"))
        return 0
    out = Path(args.out)
    if len(svgs) == 1:
        changed = write(out, next(iter(svgs.values())))
        print(
            f"{'wrote' if changed else 'unchanged'} {out.as_posix()} ({out.stat().st_size} bytes)"
        )
        return 0
    stem = out.with_suffix("") if out.suffix == ".svg" else out
    paths = {key: file_name(stem, *key) for key in svgs}
    for key, path in paths.items():
        changed = write(path, svgs[key])
        print(
            f"{'wrote' if changed else 'unchanged'} {path.as_posix()} ({path.stat().st_size} bytes)"
        )
    alt = re.search(r"<title[^>]*>(.*?)</title>", next(iter(svgs.values())))
    shown = {key: path.as_posix() for key, path in paths.items()}
    # a desktop and phone set shows at the desktop file's own width: a 495 px card must not
    # stretch to the column, and GitHub caps a wider image at the column on a phone
    desktop = next((svg for (_, device), svg in svgs.items() if device == "desktop"), "")
    width = svg_width(desktop) if len(devices) == 2 else None
    alt_text = html.unescape(alt.group(1) if alt else "")
    print(picture_set(shown, alt_text, width=width, breakpoint=args.breakpoint))
    return 0


if __name__ == "__main__":
    sys.exit(main())
