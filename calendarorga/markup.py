# SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
#
# SPDX-License-Identifier: Apache-2.0

"""Pure functions for event descriptions: sanitize HTML, derive plain text, upgrade plain text.

The description is edited as HTML (Trix). Calendar clients get the HTML as an alternative to the
plain `DESCRIPTION`. HTML from any source is untrusted and passes through `sanitize()`.

ponytail: the subset is bold, italic, links and lists. Upgrade path: extend `_TAGS` and teach
`to_plain` the new tags (and the editor toolbar in `static/description-editor.js`).
"""

import html
import re
from html.parser import HTMLParser

import nh3

_TAGS = {"div", "p", "br", "strong", "b", "em", "i", "a", "ul", "ol", "li"}
_BLOCKS = {"div", "p", "ul", "ol", "li"}
_SCHEMES = {"http", "https", "mailto", "tel"}
_URL = re.compile(r"https?://[^\s<>\"']+")
_TRAILING = ".,;:!?)"
_LIST_LINE = re.compile(r"^ *(- |\d+\. )")  # keeps the indentation of nested items


def sanitize(markup: str) -> str:
    """The HTML reduced to the allowed formatting; links get `rel="noopener noreferrer"`."""
    return nh3.clean(
        markup,
        tags=_TAGS,
        attributes={"a": {"href"}},
        url_schemes=_SCHEMES,
        link_rel="noopener noreferrer",
    )


class _PlainText(HTMLParser):
    """Collects the text of HTML, with newlines for blocks and `- ` for list items."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._lists: list[list[int]] = []  # per open list: [counter, 1 if ordered else 0]
        self._links: list[tuple[str, int]] = []  # href and index in parts where the text starts

    def _newline(self) -> None:
        self.parts.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Open a block, list item or link."""
        if tag in {"ul", "ol"}:
            if not self._lists:  # a nested list continues right after its parent item
                self._newline()
            self._lists.append([0, int(tag == "ol")])
        elif tag in _BLOCKS - {"ul", "ol", "li"}:
            self._newline()
        elif tag == "li":
            self._newline()
            depth = max(len(self._lists) - 1, 0)
            counter = self._lists[-1] if self._lists else [0, 0]
            counter[0] += 1
            self.parts.append("  " * depth + (f"{counter[0]}. " if counter[1] else "- "))
        elif tag == "br":
            self._newline()
        elif tag == "a":
            self._links.append((dict(attrs).get("href") or "", len(self.parts)))

    def handle_endtag(self, tag: str) -> None:
        """Close a block, list or link."""
        if tag in {"ul", "ol"}:
            if self._lists:
                self._lists.pop()
            if not self._lists:
                self._newline()
        elif tag in _BLOCKS - {"li"}:
            self._newline()
        elif tag == "a" and self._links:
            href, start = self._links.pop()
            text = "".join(self.parts[start:]).strip()
            if href and href not in {text, f"mailto:{text}"}:
                self.parts.append(f" ({href})" if text else href)

    def handle_data(self, data: str) -> None:
        """Text; whitespace runs collapse as in a browser."""
        self.parts.append(re.sub(r"\s+", " ", data))


def to_plain(markup: str) -> str:
    """The text of the HTML: lines for blocks, `- ` for bullets, `text (url)` for links."""
    parser = _PlainText()
    parser.feed(markup)
    parser.close()
    lines = [
        line.rstrip() if _LIST_LINE.match(line) else line.strip()
        for line in "".join(parser.parts).split("\n")
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def from_plain(text: str) -> str:
    """HTML for a plain text: escaped, bare http(s) URLs linked, newlines as `<br>`."""
    out = []
    pos = 0
    for match in _URL.finditer(text):
        url = match.group().rstrip(_TRAILING)
        end = match.start() + len(url)
        out.append(html.escape(text[pos : match.start()]))
        escaped = html.escape(url)
        out.append(f'<a href="{escaped}">{escaped}</a>')
        pos = end
    out.append(html.escape(text[pos:]))
    return sanitize("".join(out).replace("\r", "").replace("\n", "<br>"))
