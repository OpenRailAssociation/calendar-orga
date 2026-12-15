# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

import pytest

from calendarorga.markup import from_plain, sanitize, to_plain


def test_sanitize_keeps_the_allowed_formatting():
    html = (
        '<div><strong>a</strong> <em>b</em> <a href="https://x.org">c</a></div><ul><li>d</li></ul>'
    )
    out = sanitize(html)
    assert "<strong>a</strong>" in out
    assert "<em>b</em>" in out
    assert '<a href="https://x.org" rel="noopener noreferrer">c</a>' in out
    assert "<ul><li>d</li></ul>" in out


@pytest.mark.parametrize(
    "evil",
    [
        "<script>alert(1)</script>",
        '<img src=x onerror="alert(1)">',
        '<a href="javascript:alert(1)">x</a>',
        '<a href="data:text/html,hi">x</a>',
        '<div onclick="alert(1)" style="x:y">x</div>',
        "<h1>x</h1>",
    ],
)
def test_sanitize_removes_dangerous_or_unknown_markup(evil):
    out = sanitize(evil)
    for bad in ("script", "onerror", "javascript:", "data:", "onclick", "style", "<img", "<h1"):
        assert bad not in out


def test_to_plain_demo():
    html = '<div><strong>Join</strong> <a href="https://x.org">here</a></div>'
    assert to_plain(sanitize(html)) == "Join here (https://x.org)"


def test_to_plain_link_with_url_as_text_is_not_repeated():
    assert to_plain('<a href="https://x.org">https://x.org</a>') == "https://x.org"


def test_to_plain_lists_and_blank_lines():
    html = (
        "<div>Intro</div><div><br></div><div><br></div><div><br></div>"
        "<ul><li>one<ul><li>nested</li></ul></li><li>two</li></ul>"
        "<ol><li>first</li><li>second</li></ol><div>End<br>line</div>"
    )
    assert to_plain(html) == (
        "Intro\n\n- one\n  - nested\n- two\n\n1. first\n2. second\n\nEnd\nline"
    )


def test_to_plain_decodes_entities_and_empty():
    assert to_plain("<div>a &amp; b &lt;c&gt;</div>") == "a & b <c>"
    assert to_plain("") == ""


def test_from_plain_escapes_links_and_breaks_lines():
    out = from_plain("a <b> & https://x.org/p?q=1, ok\nnext")
    assert "&lt;b&gt;" in out
    assert "&amp;" in out
    assert (
        '<a href="https://x.org/p?q=1" rel="noopener noreferrer">https://x.org/p?q=1</a>, ok' in out
    )
    assert "<br>next" in out
    assert "<b>" not in out
