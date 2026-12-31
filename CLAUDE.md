# CLAUDE.md

> Stacks on the workspace root `CLAUDE.md`, which loads by itself. Only what the code does not show.

Public Claude Code plugin (`svg-forge`) for animated SVGs that render anywhere an image shows (web pages, apps, docs sites, READMEs), plus poster PNGs and React + Motion scenes. GitHub is one target, not the scope. Users install it from this repo through its own marketplace.

## Run and check

```
pip install -r requirements-dev.txt
python scripts/check.py
python -m pytest -q
ruff check .
ruff format --check .
npx -y @sagargupta1610/skillcheck@0.2.5 lint skills
```

CI runs all five. `claude plugin eval . --scaffold --allow-tools Write Edit` runs the `evals/` suite against a real model (add `Bash` on Linux, macOS or WSL2); it costs money, so run it only when asked.

To look at the output, `python scripts/preview.py --frames` writes contact sheets into `preview/` (needs Chrome, Edge or Chromium).

## Not visible in the code

- The shipped scripts run on users' machines with the Python 3.12+ standard library only. Add no runtime dependency.
- Generated, never edited by hand: `skills/animated-svg/assets/templates/`, the SVGs and `README.md` in `examples/` (`examples/data/` is input), and `docs/hero*.svg`. `python scripts/preview.py --rebuild` writes them from the recipe table, and the output must be byte-identical across runs.
- Also generated: `docs/readme/*.svg`, the two pictures of the README. `python scripts/build_pictures.py` draws them from a real `forge.py` and `validate_svg.py` run; run it again after a change to either, and never edit the SVGs.
- A colour or contrast fix goes into `forge.py` or `themes.py`, followed by `--rebuild`.
- Desktop bytes do not depend on `--device`. For a phone file, add `--device both` to the existing recipe in `scripts/preview.py`; a second recipe duplicates the desktop file.
- `examples/` has a 600 KB budget (a test checks it), so fold a new phone file into an existing recipe before adding an example.
- A change in how a skill behaves adds or updates a case under `evals/`. For a new generator kind or validator rule, follow `CONTRIBUTING.md`.

## Gotchas

- GitHub Markdown strips inline SVG; only an SVG referenced as an image animates. Test README output on a pushed branch, not in a local preview.
- `prefers-color-scheme` inside an SVG follows the OS, not GitHub's theme, and fails on WebKit. Ship `<picture>` pairs for dark and light.
- SVGO's default preset breaks animations. Use `optimize_svg.py` or `skills/animated-svg/assets/svgo.config.mjs`.
- Headless Chrome follows the OS reduced-motion setting. `frames.py` passes `--force-prefers-no-reduced-motion`; keep it.

## Rules here

- Everything here is public: skill bodies say "the user", never a person's name, and name no private project. Author and owner fields are the exception.
- Motion stays visible by default: `forge.py --reduced-motion` defaults to `ignore`, and `respect` is an opt-in. Never add a reduced-motion gate to an app that has its own motion control.
