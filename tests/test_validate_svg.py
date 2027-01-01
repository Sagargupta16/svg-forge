"""validate_svg.py: each rule fires on a tiny fixture, clean files pass, CLI exit codes."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import validate_svg

NS = 'xmlns="http://www.w3.org/2000/svg"'
NAMED = 'role="img" aria-labelledby="t"'


def svg(body: str = "", root: str = f'{NS} viewBox="0 0 10 10" {NAMED}', title: bool = True) -> str:
    head = '<title id="t">Card</title>' if title else ""
    return f"<svg {root}>{head}{body}</svg>"


def rules(text: str, target: str = "standalone", **kw: object) -> dict[str, str]:
    report = validate_svg.validate_text(text.encode("utf-8"), target=target, **kw)
    return {f.rule: f.severity for f in report.findings}


def anim(attrs: str) -> str:
    """A rect animating x, with the given animate attributes."""
    return f'<rect width="1" height="1"><animate attributeName="x" {attrs}/></rect>'


def animated(n: int) -> str:
    return anim('values="0;1" dur="1s"') * n


DASH = chr(0x2014)
BIG_DATA = "data:image/png;base64," + "A" * (65 * 1024)

WHITE = '<rect width="10" height="10" fill="#ffffff"/>'
WARN = {"contrast": "warn"}  # the contrast rules run only when asked (the CLI default)

# rule -> (fixture, target, extra kwargs, expected severity)
CASES: dict[str, tuple[str, str, dict[str, object], str]] = {
    "SV001": ("<svg", "standalone", {}, "error"),
    "SV002": (
        f'<g {NS} viewBox="0 0 1 1" {NAMED}><title id="t">x</title></g>',
        "standalone",
        {},
        "error",
    ),
    "SV003": (svg(root=f"{NS} {NAMED}"), "standalone", {}, "error"),
    "SV004": (svg(root=f'viewBox="0 0 10 10" {NAMED}'), "standalone", {}, "error"),
    "SV005": (svg("<script>alert(1)</script>"), "standalone", {}, "error"),
    "SV006": (svg('<rect onclick="x()" width="1" height="1"/>'), "standalone", {}, "error"),
    "SV007": (svg("<foreignObject/>"), "standalone", {}, "error"),
    "SV008": (svg('<image href="https://example.com/a.png"/>'), "standalone", {}, "error"),
    "SV009": (svg("<style>@import url(a.css);</style>"), "standalone", {}, "error"),
    "SV010": (svg(root=f'{NS} viewBox="0 0 10 10"', title=False), "standalone", {}, "error"),
    "SV011": (
        svg(root=f'{NS} viewBox="0 0 10 10" role="img" aria-labelledby="t nope"'),
        "standalone",
        {},
        "error",
    ),
    "SV012": (svg('<g id="a"/><g id="a"/>'), "standalone", {}, "error"),
    "SV013": (svg("<!--" + "x" * 3000 + "-->"), "standalone", {"max_kb": 2}, "error"),
    "SV014": (svg(f"<text>a {DASH} b</text>"), "standalone", {}, "error"),
    "SV015": (svg(animated(41)), "standalone", {}, "warn"),
    "SV016": (
        svg(anim('values="0;1" dur="50ms" repeatCount="indefinite"')),
        "standalone",
        {},
        "warn",
    ),
    "SV017": (
        svg(anim('values="0;1;2" keyTimes="0;1" dur="1s"')),
        "standalone",
        {},
        "warn",
    ),
    "SV018": (
        svg(anim('values="0;1" keyTimes="0;1" keySplines="0 0 1 1" dur="1s"')),
        "standalone",
        {},
        "warn",
    ),
    "SV019": (
        svg('<path d="M0 0H9" pathLength="1" vector-effect="non-scaling-stroke"/>'),
        "standalone",
        {},
        "warn",
    ),
    "SV020": (svg(f'<image href="{BIG_DATA}"/>'), "standalone", {"max_kb": 500}, "warn"),
    "SV021": (
        svg(WHITE + '<text x="1" y="5" fill="#cccccc">Hi</text>'),
        "standalone",
        WARN,
        "warn",
    ),
    "SV022": (svg('<text x="1" y="5" fill="#0d1117">Hi</text>'), "standalone", WARN, "warn"),
    "SV023": (svg('<circle cx="5" cy="5" r="2" fill="#0d1117"/>'), "standalone", WARN, "warn"),
    "SV024": (svg('<rect width="-5" height="4"/>'), "standalone", {}, "error"),
}


def test_every_rule_has_a_fixture() -> None:
    assert set(CASES) == set(validate_svg.RULES)


@pytest.mark.parametrize("rule", sorted(CASES))
def test_rule_fires(rule: str) -> None:
    text, target, kw, severity = CASES[rule]

    found = rules(text, target, **kw)

    assert found.get(rule) == severity, found


def test_clean_file_has_no_findings() -> None:
    text = svg(
        "<desc>d</desc>"
        '<defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs>'
        '<rect width="5" height="5" fill="url(#g)">'
        '<animate attributeName="opacity" values="0;1;1" keyTimes="0;0.5;1" '
        'calcMode="spline" keySplines="0 0 1 1;0 0 1 1" dur="2s" repeatCount="indefinite"/></rect>'
        '<image href="data:image/png;base64,AAAA" width="1" height="1"/>'
    )

    report = validate_svg.validate_text(text.encode())

    assert report.findings == []
    assert report.stats["smil"] == 1
    assert report.stats["infinite"] == 1
    assert report.stats["longest_s"] == 2


def test_aria_label_and_aria_hidden_satisfy_accessibility() -> None:
    labelled = svg(root=f'{NS} viewBox="0 0 1 1" role="img" aria-label="Chart"', title=False)
    hidden = svg(root=f'{NS} viewBox="0 0 1 1" aria-hidden="true"', title=False)

    assert rules(labelled) == {}
    assert rules(hidden) == {}


def test_doctype_and_entities_are_refused() -> None:
    bomb = '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaa">]>' + svg("<text>&a;</text>")

    assert rules(bomb) == {"SV001": "error"}


@pytest.mark.parametrize(
    "ref",
    ["http://example.com/a.png", "//cdn.example.com/a.png", "file:///etc/passwd", "logo.png"],
)
def test_external_references_in_href_and_url(ref: str) -> None:
    assert rules(svg(f'<use href="{ref}"/>'))["SV008"] == "error"
    assert rules(svg(f'<rect width="1" height="1" fill="url({ref})"/>'))["SV008"] == "error"
    assert rules(svg(f"<style>.a{{fill:url('{ref}')}}</style>"))["SV008"] == "error"


@pytest.mark.parametrize(
    "css",
    [
        "a{fill:url('http://e.test/a(1).svg#g')}",
        'a{fill:url("http://e.test/it\'s.svg#g")}',
        "a{fill:url(http://e.test/a.svg#g",
        "a{fill:u\\72l(http://e.test/a.svg#g)}",
        '@\\69mport "http://e.test/a.css";',
        'a{background-image:image-set("http://e.test/a.png" 1x)}',
    ],
)
def test_css_that_a_browser_loads_is_an_external_reference(css: str) -> None:
    found = rules(svg(f"<style>{css}</style>"))

    assert found.keys() & {"SV008", "SV009"}


def test_escaped_url_in_an_attribute_and_xml_stylesheet_are_references() -> None:
    attr = svg('<rect width="1" height="1" fill="u\\72l(http://e.test/a.svg#g)"/>')
    sheet = '<?xml-stylesheet href="http://e.test/a.css" type="text/css"?>' + svg()
    local = svg(
        '<style>a{background:image-set("data:image/png;base64,AA" type("image/png"))}</style>'
    )

    assert rules(attr)["SV008"] == "error"
    assert rules(sheet)["SV008"] == "error"
    assert rules(local) == {}


REMOTE = "http://e.test/a.png"
XHTML = 'xmlns="http://www.w3.org/1999/xhtml"'


@pytest.mark.parametrize(
    "css",
    [
        f'a{{b:image-set(/*;*/"{REMOTE}" 1x)}}',
        f'a{{b:image-set("data:,;" 1x, "{REMOTE}" 2x)}}',
        f'a{{content:"\\22 ";b:image-set("{REMOTE}" 1x);c:"\\22 "}}',
        f'a{{--u:"{REMOTE}";b:image-set(var(--u) 1x)}}',
        "a{b:-webkit-image-set(attr(x) 1x)}",
        "a{b:image(env(x))}",
        "a{b:image-set(--mine() 1x)}",
        f'a{{b:image("{REMOTE}")}}',
        f'a{{b:cross-fade("{REMOTE}" 50%, red)}}',
        f'a{{b:src("{REMOTE}")}}',
        "a{b:src(var(--u))}",
        f"a{{b:\\75rl({REMOTE})}}",
        f'a{{content:"\\"";b:url({REMOTE})}}',
        "a{b:url(data:text/html,x)}",
    ],
)
def test_comments_strings_and_variables_hide_no_css_reference(css: str) -> None:
    assert rules(svg(f"<style>{css}</style>")) == {"SV008": "error"}


@pytest.mark.parametrize(
    "css", ['@ImPoRt/**/"a.css";', '/**/@import/*;*/"a.css";', '@\\69 mport "a.css";']
)
def test_import_is_found_in_any_spelling(css: str) -> None:
    assert rules(svg(f"<style>{css}</style>")) == {"SV009": "error"}


@pytest.mark.parametrize("first", ["url(&#160;&quot;#)", "url(&#8195;'#)"])
def test_only_css_whitespace_may_stand_before_a_quoted_url(first: str) -> None:
    css = f"color:{first};background:url({REMOTE})"

    assert rules(svg(f"<style>svg{{{css}}}</style>")) == {"SV008": "error"}
    assert rules(svg(f'<g style="{css}"/>')) == {"SV008": "error"}


def test_a_hash_named_url_is_not_a_url() -> None:
    css = f'a{{x:#url(#a");c:");background:url({REMOTE})}}'

    assert rules(svg(f"<style>{css}</style>")) == {"SV008": "error"}
    assert rules(svg("<style>a{fill:url(#url);stroke:#fade}#url{x:y}</style>")) == {}


@pytest.mark.parametrize("first", ["none/*", "none'", "none&quot;", "url(#a"])
def test_each_item_of_animated_values_is_its_own_css(first: str) -> None:
    def mask(values: str) -> str:
        return svg(f'<g><animate attributeName="mask" values="{values}" dur="1s"/></g>')

    assert rules(mask(f"{first};url({REMOTE})")) == {"SV008": "error"}
    assert rules(mask("none;url(#a);url(data:image/png;base64,AA)")) == {}


def test_unclosed_functions_are_read_in_linear_time() -> None:
    start = time.perf_counter()

    assert rules(svg(f"<style>{'var(' * 25_000}</style>"), max_kb=200) == {}
    assert len(validate_svg.css_loads("src(" + "a(var(--b))" * 3 + ")var(--c)")) == 3
    assert time.perf_counter() - start < 5  # 0.1 s; over a minute when it is quadratic


def test_css_look_alikes_load_nothing() -> None:
    css = (
        f'/* @import "a.css"; url({REMOTE}) */'
        f'a::after{{content:"@import url({REMOTE}) image-set(var(--u))"}}'
        "a{fill:var(--u);background:linear-gradient(var(--a),red),url(#g)}"
        '@font-face{font-family:x;src:url(data:application/font-woff2;base64,AA) format("woff2")}'
    )

    assert rules(svg(f"<style>{css}</style>")) == {}


@pytest.mark.parametrize("href", ["data:text/css,a%7B%7D", "&#100;ata:text/css,a", "#x"])
def test_every_xml_stylesheet_line_is_reported(href: str) -> None:
    text = f'<?xml-stylesheet type="text/css" href="{href}"?>' + svg()

    assert rules(text) == {"SV008": "error"}
    assert rules(text, target="web") == {"SV008": "warn"}


@pytest.mark.parametrize(
    "body",
    [
        f'<iframe {XHTML} srcdoc="&lt;script&gt;alert(1)&lt;/script&gt;"/>',
        f'<object {XHTML} data="http://e.test/"/>',
        '<h:meta xmlns:h="http://www.w3.org/1999/xhtml" http-equiv="refresh" content="0;url=x"/>',
        f"<metadata><p {XHTML}><b>x</b></p></metadata>",
    ],
)
def test_html_elements_are_refused(body: str) -> None:
    assert rules(svg(body)) == {"SV007": "error"}
    assert rules(svg(body), target="web") == {"SV007": "warn"}


def test_html_in_foreign_object_adds_no_finding_but_its_script_does() -> None:
    def found(inner: str, target: str) -> list[tuple[str, str]]:
        text = svg(f"<foreignObject><div {XHTML}>{inner}</div></foreignObject>")
        report = validate_svg.validate_text(text.encode(), target=target)
        return [(f.rule, f.severity) for f in report.findings]

    assert found("<p>x</p>", "web") == [("SV007", "warn")]
    assert found("<p>x</p>", "standalone") == [("SV007", "error")]
    assert found("<script/>", "web") == [("SV005", "error"), ("SV007", "warn")]


def test_editor_metadata_is_not_html() -> None:
    body = (
        '<metadata xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:RDF/></metadata>'
        '<s:namedview xmlns:s="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" s:zoom="1"/>'
        '<g xmlns:i="http://www.inkscape.org/namespaces/inkscape" i:label="Layer 1"/>'
    )

    assert rules(svg(body)) == {}


@pytest.mark.parametrize(
    "body",
    [
        '<a href="data:text/html,x"/>',
        '<use href="data:image/svg+xml,x#a"/>',
        '<use href="#a"><set attributeName="href" to="data:image/svg+xml,x#a"/></use>',
        '<a href="#x" ping="http://e.test/"/>',
        '<image href="&#160;#x"/>',
    ],
)
def test_data_documents_and_pings_are_references(body: str) -> None:
    assert rules(svg(body)) == {"SV008": "error"}


def test_data_svg_shown_as_an_image_passes() -> None:
    body = (
        '<image href="data:image/svg+xml,x"><set attributeName="href" to="data:image/svg+xml,y"/>'
        '</image><style>a{b:url("data:image/svg+xml,x")}</style>'
    )

    assert rules(svg(body)) == {}


def test_declared_encoding_must_match_the_bytes() -> None:
    declared = '<?xml version="1.0" encoding="gbk"?>'

    assert rules(declared + svg(f"<desc>{chr(0xE9)}</desc>")) == {"SV001": "error"}
    assert rules(declared + svg()) == {}


def test_xlink_href_and_javascript_urls() -> None:
    xlink = 'xmlns:xlink="http://www.w3.org/1999/xlink"'
    text = svg(
        '<a xlink:href="javascript:alert(1)"><use xlink:href="https://e.x/s.svg#i"/></a>',
        root=f'{NS} {xlink} viewBox="0 0 1 1" {NAMED}',
    )

    found = rules(text)

    assert found["SV006"] == "error"
    assert found["SV008"] == "error"


def test_animated_href_values_are_references() -> None:
    image = svg(
        '<image width="1" height="1" href="#x">'
        '<animate attributeName="href" to="https://e.x/p" dur="1s"/></image>'
    )
    link = svg('<a href="#"><set attributeName="href" to="javascript:alert(1)"/></a>')
    split = svg('<a href="java&#10;script:alert(1)"/>')

    assert rules(image)["SV008"] == "error"
    assert rules(link)["SV006"] == "error"
    assert rules(split, target="web")["SV006"] == "error"


def test_remote_font_face_is_flagged() -> None:
    css = "<style>@font-face{font-family:x;src:url(https://fonts.example/x.woff2)}</style>"

    assert rules(svg(css))["SV009"] == "error"


def test_web_target_relaxes_remote_refs_and_foreign_object() -> None:
    body = '<image href="https://example.com/a.png"/><foreignObject/>'
    root = f'viewBox="0 0 10 10" {NAMED}'

    found = rules(svg(body, root=root), target="web")

    assert found == {"SV008": "warn", "SV007": "warn", "SV004": "warn"}
    assert rules(svg('<image href="file:///a.png"/>'), target="web")["SV008"] == "error"


def test_size_warns_above_half_the_budget() -> None:
    text = svg("<!--" + "x" * 1400 + "-->")

    assert rules(text, max_kb=2)["SV013"] == "warn"


def test_keytimes_must_run_from_zero_to_one() -> None:
    bad = svg(anim('values="0;1" keyTimes="0.2;1" dur="1s"'))
    discrete = svg(anim('values="0;1" keyTimes="0;0.5" calcMode="discrete" dur="1s"'))

    assert rules(bad)["SV017"] == "warn"
    assert "SV017" not in rules(discrete)


def test_keypoints_count_must_match_keytimes() -> None:
    text = svg(
        '<circle r="1"><animateMotion path="M0 0H9" keyPoints="0;1" keyTimes="0;0.5;1" '
        'calcMode="linear" dur="1s"/></circle>'
    )

    assert rules(text)["SV017"] == "warn"


def test_css_animation_inventory() -> None:
    css = (
        "<style>.spin{animation:spin 1.2s linear infinite}"
        "@keyframes spin{to{transform:rotate(360deg)}}</style>"
        '<rect class="spin" width="1" height="1"/><rect class="spin" width="1" height="1"/>'
    )

    report = validate_svg.validate_text(svg(css).encode())

    assert report.stats["keyframes"] == 1
    assert report.stats["animated_elements"] == 2
    assert report.stats["infinite"] == 1
    assert report.stats["longest_s"] == 1.2


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("4.8s", 4.8),
        ("120ms", 0.12),
        ("1min", 60.0),
        ("00:01:02.5", 62.5),
        ("02:30", 150.0),
        ("3", 3.0),
    ],
)
def test_clock_values(value: str, expected: float) -> None:
    assert validate_svg.seconds(value) == pytest.approx(expected)


def test_cli_exit_codes_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / "good.svg"
    warn = tmp_path / "warn.svg"
    bad = tmp_path / "bad.svg"
    good.write_text(svg(), encoding="utf-8")
    warn.write_text(svg(animated(41)), encoding="utf-8")
    bad.write_text(svg("<script/>"), encoding="utf-8")

    assert validate_svg.main([str(good), str(warn)]) == 0
    capsys.readouterr()
    assert validate_svg.main([str(tmp_path), "--json"]) == 1

    results = {Path(r["file"]).name: r for r in json.loads(capsys.readouterr().out)}
    assert results["bad.svg"]["ok"] is False
    assert results["bad.svg"]["findings"][0]["rule"] == "SV005"
    assert results["warn.svg"]["ok"] is True and results["warn.svg"]["warnings"] == 1
    assert set(results["good.svg"]) == {
        "file",
        "target",
        "ok",
        "errors",
        "warnings",
        "findings",
        "stats",
    }


def test_missing_file_is_an_error(tmp_path: Path) -> None:
    assert validate_svg.main([str(tmp_path / "nope.svg")]) == 1
