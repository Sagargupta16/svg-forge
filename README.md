<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark) and (min-width: 1012px)" srcset="docs/hero-dark.svg">
  <source media="(prefers-color-scheme: light) and (min-width: 1012px)" srcset="docs/hero-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/hero-dark-mobile.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/hero-light-mobile.svg">
  <img alt="svg-forge: animated SVGs for any page, app or README. 23 kinds, any size, any theme, phone and desktop layouts, contrast checked." src="docs/hero-dark-mobile.svg" width="840">
</picture>

[![CI](https://github.com/Sagargupta16/svg-forge/actions/workflows/ci.yml/badge.svg)](https://github.com/Sagargupta16/svg-forge/actions/workflows/ci.yml)
![Version](https://img.shields.io/badge/version-0.4.1-2563eb)
![License](https://img.shields.io/badge/license-MIT-2563eb)

</div>

A Claude Code plugin that designs, draws and checks animated SVGs. You get self-contained files that move wherever an image can be shown: on a web page, in an app, on a docs site, in a GitHub README. For places that take no SVG (slides, email, link previews) it makes a poster PNG, and for web apps it builds React + Motion scenes.

<p>
<picture>
  <source media="(max-width: 1011px) and (prefers-color-scheme: dark)" srcset="docs/readme/install-dark-phone.svg">
  <source media="(max-width: 1011px)" srcset="docs/readme/install-light-phone.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/install-dark.svg">
  <img src="docs/readme/install-light.svg" width="880" alt="Left, a terminal: claude plugin install svg-forge --marketplace Sagargupta16/svg-forge adds the marketplace and the plugin. Now in Claude Code: the skills animated-svg, motion-scene and svg-audit, the svg-designer agent, and scripts that draw, check, show and shrink files. Right, Claude Code: asked to make an animated header for my README, it loads the animated-svg skill. Back comes a header with a moving wave and the title Bluefin, as header-dark.svg, header-light.svg, header-dark-mobile.svg and header-light-mobile.svg, 2.8 to 3.1 KB each, with 0 errors and 0 warnings from validate_svg.py, and the picture markup for README.md.">
</picture>
</p>

```bash
claude plugin install svg-forge --marketplace Sagargupta16/svg-forge
```

Then ask for what you need: "an animated header for my README", "a cover scene that shows how this tool works". The header at the top of this page was made with it; open the page on a phone and it swaps to a layout drawn for that width.

**[How it works](#how-it-works) | [What's inside](#whats-inside) | [Other ways to use it](#install) | [Kinds, sizes and themes](#kinds-sizes-and-themes) | [Gallery](#gallery) | [What GitHub allows](#what-github-allows-in-one-paragraph)**

## How it works

<p>
<picture>
  <source media="(max-width: 1011px) and (prefers-color-scheme: dark)" srcset="docs/readme/how-it-works-dark-phone.svg">
  <source media="(max-width: 1011px)" srcset="docs/readme/how-it-works-light-phone.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/readme/how-it-works-dark.svg">
  <img src="docs/readme/how-it-works-light.svg" width="880" alt="Five steps. 1, your ask and your data: make an animated header for my README, and banner.json. 2, forge.py writes four files from one command: dark and light, desktop and phone. 3, all four pass the 24 rules of validate_svg.py with 0 errors and 0 warnings. Two other files are refused there: card.svg by SV008, image href points outside the file, and title.svg by SV022, text Bluefin is 1.54:1 on GitHub light, needs 4.5:1. 4, the agent looks at 6 moments of the motion that frames.py puts on one sheet. 5, only then comes the markup to paste into README.md, one source for each theme and screen.">
</picture>
</p>

1. **A script draws, not the model.** The agent writes your request down as a small JSON file and `forge.py` draws from it, so the same input gives the same bytes. When no kind fits, the agent draws by hand from a starter file, and that file goes through the same gate.
2. **The validator refuses what would break in silence.** In a README image GitHub runs no script and loads nothing from another site, and pale text is gone on its white page (an error with `--strict-contrast`, which the skill uses, else a warning). Every rule has an id and a message that says what is wrong ([all rules](skills/animated-svg/scripts/validate_svg.py)).
3. **A file that passes can still look wrong.** An agent cannot watch a loop, so `frames.py` puts moments of it on one PNG and the agent reads that: entrances, overlaps, and whether the last frame leads back into the first.
4. **The markup comes last**: one `<picture>` with a source for each theme and screen.

It packages what actually worked (and what broke) while building animated README cards, project cover scenes and diagrams: the rules, the gotchas with their fixes, a generator, and a validator that catches the mistakes that make an SVG silently stop animating.

## What's inside

| Part | Use it for |
| --- | --- |
| [`animated-svg`](skills/animated-svg/SKILL.md) skill | Standalone `.svg` files for pages, apps, docs and READMEs: headers, banners and section headings, stats, streak and project cards, diagrams, loaders, badges, marquees. Covers what GitHub's image proxy allows, a SMIL and CSS cookbook, timing, design, isometric line figures, safe optimization, gotchas and accessibility. |
| [`motion-scene`](skills/motion-scene/SKILL.md) skill | Animated illustrations inside a React app with Motion: cover art, card scenes, mechanism diagrams. Research, build and verify modes, plus a copy-in TypeScript kit. |
| [`svg-audit`](skills/svg-audit/SKILL.md) skill | Ranked findings for an existing SVG or scene: render-target safety, accessibility, motion quality, weight. Reports first, fixes on request. |
| [`svg-designer`](agents/svg-designer.md) agent | End to end: studies the subject, storyboards, builds, validates and iterates until it reads at the size it is shown. |
| [`forge.py`](skills/animated-svg/scripts/forge.py) | Generator: 23 kinds ([the list](skills/animated-svg/references/kinds.md)) at any size, in 15 theme presets or a theme built from one brand color, with 5 timing presets and 11 loaders. Text kinds also draw a 320 px phone layout (`--device both`). Every color is tuned to WCAG contrast; output is deterministic and escaped. |
| [`pack.py`](skills/animated-svg/scripts/pack.py) | One JSON file in, a whole README's cards out: every card in one theme and accent, plus `snippet.md` with the markup in order. Starter packs for a [profile](skills/animated-svg/assets/packs/profile.json) and a [project](skills/animated-svg/assets/packs/project.json). |
| [`themes.py`](skills/animated-svg/scripts/themes.py) and [`sizes.py`](skills/animated-svg/scripts/sizes.py) | GitHub, Nord, Dracula, Catppuccin, Tokyo Night, Gruvbox, Solarized, One Dark, high-contrast and transparent themes, `auto:<hex>` brand themes and palette files; 15 size presets from `favicon-32` to `youtube-banner`. |
| [`validate_svg.py`](skills/animated-svg/scripts/validate_svg.py) | Validator: rules SV001 to SV024 for GitHub safety, accessibility (including WCAG contrast on both GitHub themes), ids, size and animation sanity. |
| [`frames.py`](skills/animated-svg/scripts/frames.py) | Renders an animation's timeline as a PNG contact sheet (headless Chrome, Edge or Chromium), so an agent can see the timing, overlaps and loop seam. `--poster` writes one clean PNG of the finished frame for slides, email and link previews. |
| [`optimize_svg.py`](skills/animated-svg/scripts/optimize_svg.py) | An animation-safe minifier that checks its output before writing, plus an [SVGO config](skills/animated-svg/assets/svgo.config.mjs) that keeps animations intact. |

## Install

<details open>
<summary><b>Claude Code, as a plugin</b></summary>

```bash
claude plugin install svg-forge --marketplace Sagargupta16/svg-forge
```

This one line needs Claude Code 2.1.292 or later. Inside a session, these two do the same:

```
/plugin marketplace add Sagargupta16/svg-forge
/plugin install svg-forge@svg-forge
```

The skills load by themselves when a request fits. To call one by name, type `/svg-forge:animated-svg`, `/svg-forge:motion-scene` or `/svg-forge:svg-audit`.

</details>

<details>
<summary><b>Codex, Grok Build (formerly Cursor), GitHub Copilot and other agents</b></summary>

```bash
npx skills add Sagargupta16/svg-forge
```

It asks which skills and which agents you want, and puts the skill folders into your project. The scripts are inside `animated-svg`, so they come along and work from there.

| Agent | Add this to skip the question | The skills land in | Call one by name |
| --- | --- | --- | --- |
| [Codex](https://learn.chatgpt.com/docs/build-skills) | `-a codex` | `.agents/skills/` | `$animated-svg` |
| [Grok Build](https://docs.grok.com/build/agents-window/skills) | `-a grok` | `.agents/skills/` | type `/` and pick it |
| [GitHub Copilot](https://docs.github.com/en/copilot/concepts/customizations/agent-skills) | `-a github-copilot` | `.agents/skills/` | `/animated-svg` |
| Claude Code, without the plugin | `-a claude-code` | `.claude/skills/` | `/animated-svg` |

- `--skill animated-svg` takes only that one. `svg-audit` reads the other two, so take all three when you want it.
- The `svg-designer` agent does not come along; only the Claude Code plugin has it.
- The copies for Claude Code and Codex were tested here: every script ran from both kinds of folder. How each agent calls a skill comes from its own documentation.

</details>

<details>
<summary><b>The scripts alone, without an agent</b></summary>

They are plain Python 3.12+ scripts with no dependencies. Only `frames.py` needs something more: Chrome, Edge or Chromium.

```bash
git clone https://github.com/Sagargupta16/svg-forge
cd svg-forge
python skills/animated-svg/scripts/forge.py --kind flow --timing long --data "push -> build -> test -> deploy" --theme both --out pipeline.svg
python skills/animated-svg/scripts/forge.py --kind ring --theme nord --size og --data examples/data/goals.json --out goals.svg
python skills/animated-svg/scripts/validate_svg.py goals.svg --strict-contrast
python skills/animated-svg/scripts/frames.py goals.svg
python skills/animated-svg/scripts/pack.py skills/animated-svg/assets/packs/profile.json --out-dir assets/cards
```

`forge.py --help` lists every option.

</details>

<details>
<summary><b>Update or remove it</b></summary>

```bash
# the Claude Code plugin
claude plugin marketplace update svg-forge
claude plugin update svg-forge@svg-forge      # then restart Claude Code
claude plugin uninstall svg-forge@svg-forge

# copies made with npx skills
npx skills update
npx skills remove animated-svg motion-scene svg-audit
```

</details>

## Where it runs

Anywhere an image shows. Browsers play SMIL and CSS animation inside `<img>`, `<picture>` and CSS backgrounds and block script there, so one forge file works on a landing page, in a React or Vue app, on a docs site, on npm and PyPI, and in a README. Inline it when you want hover or the page's own theme switch. Where a surface takes no SVG, `frames.py --poster` gives a PNG of the finished frame: link previews, slides, email. Each surface with its sources: [where-it-runs.md](skills/animated-svg/references/where-it-runs.md).

## Phone and desktop

An 840 px card in a phone's README column, about 308 px wide, shows at about 0.37x, so its labels turn to texture. `--device both` writes a second file drawn 320 px wide with no text under 10.5 px: tiles in two columns, flows and timelines top to bottom, calendars on the last 26 weeks, long labels wrapped. The printed `<picture>` shows the phone file and swaps in the desktop one from 1012 px, GitHub's large breakpoint, or from your own page's width with `--breakpoint`; with `--theme both` that is four files and four sources, like the header above. Details: [github-readme.md](skills/animated-svg/references/github-readme.md) section 3b.

## Kinds, sizes and themes

`--size` takes a preset (`readme`, `card`, `og`, `linkedin-banner`, `square`, `story`, `icon-128` and more), a width or `WxH`, for every kind. Thirteen kinds lay out at that canvas; the other ten scale their layout in without distortion ([themes-and-sizes.md](skills/animated-svg/references/themes-and-sizes.md)). `--theme` takes `dark`, `light` or `both` (GitHub's pair with a `<picture>` snippet), any preset, `auto:#ff6b6b` for a brand color, or a palette JSON; `--mode both` writes the dark and light pair for any family that has one. Text always reaches 4.5:1 and marks 3:1, and any color that had to move is reported.

<details>
<summary><b>The 23 kinds</b></summary>

| Kind | What it draws |
| --- | --- |
| **Stats and data** | |
| `tiles` | a grid of stat tiles; looping turns it into a spotlight |
| `stats` | a summary card: glyph rows and a grade ring |
| `streak` | total, current and longest contribution streak |
| `chart` | a line chart that draws in, with the peak marked |
| `bars` | labelled progress bars that grow |
| `breakdown` | parts of a whole: stacked bar, donut or pie, with a legend |
| `radar` | 3 to 8 axes, with an optional second series to compare |
| `ring` | progress rings |
| `calendar` | a contribution heatmap of 53 weeks |
| `skyline` | the contribution year as an isometric city |
| **Headers, cards and identity** | |
| `hero` | title, taglines that take turns, status pill, a small network |
| `banner` | header or footer banner over a drifting shape, in six variants |
| `heading` | a numbered section heading with a rule that draws in |
| `card` | project card: status, summary, tags, language, stars, forks |
| `quote` | one quote, or several that take turns |
| `badge` | a label and value pill |
| `logos` | a logo wall, or a strip that scrolls |
| `marquee` | text chips that scroll at a constant speed |
| `divider` | a thin line with a pulse |
| **Diagrams and stories** | |
| `flow` | boxes and arrows with packets on the way, from JSON or text like `a -> b, c` |
| `timeline` | career or history, across or down |
| `typing` | a terminal that types |
| **Small marks** | |
| `loader` | 11 variants: `spinner`, `dots`, `bar`, `pulse`, `orbit`, `bars`, `wave`, `ring`, `blocks`, `clock`, `bounce` |

All but `badge`, `divider` and `loader` have a phone layout. The data each one takes is in [kinds.md](skills/animated-svg/references/kinds.md).

</details>

<details>
<summary><b>The 15 size presets</b></summary>

| Preset | Size | For |
| --- | --- | --- |
| `readme` | 880 wide | full-width README image |
| `readme-half` | 430 wide | two README images side by side |
| `card` | 400x200 | small stat or link card |
| `og` | 1280x640 | GitHub repository social preview |
| `banner-wide` | 1500x500 | X (Twitter) profile header |
| `linkedin-banner` | 1584x396 | LinkedIn profile background |
| `youtube-banner` | 2560x1440 | YouTube channel banner |
| `square` | 1080x1080 | square social post |
| `story` | 1080x1920 | 9:16 story or reel cover |
| `slide-16x9` | 1920x1080 | slide or video frame |
| `icon-512` | 512x512 | web app icon |
| `icon-128` | 128x128 | browser extension store icon |
| `icon-64` | 64x64 | small app or list icon |
| `favicon-32` | 32x32 | favicon |
| `avatar-460` | 460x460 | profile picture |

At icon sizes the labels of the ten scaled kinds are too small to read, so take one of the other thirteen there, or a mark without labels. `python skills/animated-svg/scripts/sizes.py --list` prints this table.

</details>

<details>
<summary><b>The 15 theme presets, and your own</b></summary>

| `--theme` | What you get |
| --- | --- |
| `github-dark`, `github-light` | GitHub's two pages; `dark` and `light` for short, `both` for the pair |
| `nord`, `dracula`, `tokyo-night`, `gruvbox-dark`, `one-dark` | dark only |
| `catppuccin-mocha`, `catppuccin-latte` | the `catppuccin` family, dark and light |
| `solarized-dark`, `solarized-light` | the `solarized` family |
| `high-contrast-dark`, `high-contrast-light` | the `high-contrast` family |
| `transparent-dark`, `transparent-light` | no background: the page shows through |
| `auto:#ff6b6b` | a theme built from one brand color, dark and light |
| `my-palette.json` | your own colors on top of a preset ([an example](skills/animated-svg/assets/palettes/ember.json)) |

`--accent "#rrggbb"` changes the accent of any of them. `python skills/animated-svg/scripts/themes.py --list` prints the presets.

</details>

## Timing presets

| Preset | Length | For |
| --- | --- | --- |
| `micro` | 120 to 300 ms, once | hover, press and toggle feedback |
| `short` | 0.4 to 1.2 s, once | staggered entrances that hold their final frame |
| `medium` | 3 to 6 s loop | mechanism scenes, pulses, packets on a path (default) |
| `long` | 8 to 20 s loop | storyboards of 3 to 6 beats on one shared clock |
| `ambient` | set by speed (px/s) | slow drift and marquees |

Entrances are poster-safe: an SVG's static attributes hold the finished frame, so link previews and PNG exports never show blank tiles. Motion is on by default; `--reduced-motion respect` adds an opt-in `prefers-reduced-motion` block for CSS animations.

## Gallery

Every example is generated and reproducible byte for byte; the commands are in [examples/README.md](examples/README.md).

| | |
| --- | --- |
| <img src="examples/flow-storyboard.svg" alt="flow, long storyboard"> | <img src="examples/tiles-spotlight.svg" alt="tiles with a spotlight"> |
| `flow`, long: 8-beat storyboard with a return arc | `tiles`, medium: spotlight cycling the tiles |
| <img src="examples/chart-loop.svg" alt="chart that draws in"> | <img src="examples/marquee-rows.svg" alt="two marquee rows"> |
| `chart`, medium: draws, holds, fades, repeats | `marquee`, ambient: two rows in opposite directions |
| <img src="examples/typing-medium.svg" alt="typing terminal"> | <img src="examples/bars-loop.svg" alt="bars that grow"> |
| `typing`, medium: terminal lines | `bars`, long: value and max labels |
| <img src="examples/timeline-career.svg" alt="career timeline"> | <img src="examples/calendar-green.svg" alt="contribution calendar"> |
| `timeline`, long: the rail draws in, the current role pulses | `calendar`, short: quartile levels, so one busy day does not flatten the rest |
| <img src="examples/ring-goals-dark.svg" alt="progress rings"> | <img src="examples/logos-wall.svg" alt="logo wall"> |
| `ring`, short: progress rings with value and max labels | `logos`, short: inline SVG logos, a PNG and text pills |
| <img src="examples/banner-header.svg" alt="header banner with drifting waves"> | <img src="examples/heading-section-dark.svg" alt="numbered section heading"> |
| `banner`, long: wave layers drift under lines that take turns | `heading`, medium: numbered section header, the rule draws in |
| <img src="examples/stats-card-dark.svg" alt="stats card with a grade ring"> | <img src="examples/streak-card.svg" alt="contribution streak card"> |
| `stats`, short: six glyph rows and a grade ring | `streak`, short: total, current and longest streak |
| <img src="examples/breakdown-languages.svg" alt="language breakdown bar"> | <img src="examples/radar-skills.svg" alt="radar chart with a compare series"> |
| `breakdown`, short: stacked bar and legend (or donut, pie) | `radar`, medium: the polygon grows over a compare series |
| <img src="examples/card-northwind.svg" alt="project card"> | <img src="examples/quote-rotating-dark.svg" alt="rotating quotes"> |
| `card`, medium: status, summary, tags, stars and forks | `quote`, long: three quotes take turns |
| <img src="examples/skyline-year.svg" alt="contribution year as an isometric city"> | <img src="examples/streak-card-mobile.svg" alt="streak card phone layout"> |
| `skyline`, short: the year as an isometric line city | the streak card's phone file: stacked, 320 px, no text under 10.5 px |

Eleven loaders, each one `--variant`:

<p align="center">
<picture><img src="examples/loader-spinner-ambient.svg" alt="spinner"></picture> <picture><img src="examples/loader-dots.svg" alt="dots"></picture> <picture><img src="examples/loader-bar.svg" alt="bar"></picture> <picture><img src="examples/loader-pulse.svg" alt="pulse"></picture> <picture><img src="examples/loader-orbit.svg" alt="orbit"></picture> <picture><img src="examples/loader-bars.svg" alt="bars"></picture> <picture><img src="examples/loader-wave.svg" alt="wave"></picture> <picture><img src="examples/loader-ring.svg" alt="ring"></picture> <picture><img src="examples/loader-blocks.svg" alt="blocks"></picture> <picture><img src="examples/loader-clock.svg" alt="clock"></picture> <picture><img src="examples/loader-bounce.svg" alt="bounce"></picture>
</p>

Starter files for every kind live in [skills/animated-svg/assets/templates/](skills/animated-svg/assets/templates/). `python scripts/preview.py` builds a local gallery of everything on GitHub's dark and light backgrounds.

## What GitHub allows, in one paragraph

GitHub sanitizes inline `<svg>` in Markdown, so an SVG animates only when it is referenced as an image. Through the image proxy, inline `<style>`, CSS `@keyframes`, SMIL and `data:` URIs work; scripts, `<foreignObject>`, external fonts and external images do not. `prefers-color-scheme` inside the file follows the OS rather than GitHub's theme and fails on WebKit, so ship a `<picture>` pair (`forge.py --theme both` prints the snippet). Sources and the rest of the rules are in [github-readme.md](skills/animated-svg/references/github-readme.md).

## Development

```bash
python scripts/check.py
python -m pytest -q
ruff check .
ruff format --check .
npx -y @sagargupta1610/skillcheck@0.2.5 lint skills
```

Evals: `evals/` holds a `claude plugin eval` suite (13 cases). Run `claude plugin eval . --scaffold --allow-tools Write Edit`; add `Bash` on Linux, macOS or WSL2.

The two pictures at the top come from `python scripts/build_pictures.py`. It runs the generator and the validator and draws what they return, so run it again after a change to either.

See [CONTRIBUTING.md](CONTRIBUTING.md) for adding a kind (with its phone layout), a validator rule or skill content, and [SECURITY.md](SECURITY.md) for reporting issues.

## License

[MIT](LICENSE)
