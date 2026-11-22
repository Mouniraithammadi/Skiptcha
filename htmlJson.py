"""
htmlJson.py - CSS-selector extraction and HTML -> JSON conversion.

html -> json format (tag is always the FIRST key, attributes follow as sibling keys):

    <div class="user"><h2>Mounir</h2><p>Web Developer</p></div>
 -> {"div": [{"h2": "Mounir"}, {"p": "Web Developer"}], "class": "user"}

Rules
  * text-only element      -> {"h2": "Mounir"}
  * element with children  -> {"div": [child, child, ...]}
  * mixed text + elements  -> {"p": ["Hello", {"b": "world"}, "!"]}   (strings stay in the list)
  * empty element          -> {"br": ""}   /   {"img": "", "src": "a.png"}
  * an attribute named like its own tag is stored as "@name" so the tag key never collides
  * script/style/noscript/template and comments are skipped
"""
from __future__ import annotations

from typing import Any, Optional

import soupsieve
from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString, PreformattedString

SKIP_TAGS = frozenset({"script", "style", "noscript", "template"})
MAX_DEPTH = 200


class SelectorError(ValueError):
    """The CSS selector is not valid."""


def make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:  # lxml missing -> built-in parser
        return BeautifulSoup(html, "html.parser")


def validate_selector(selector: str) -> None:
    try:
        soupsieve.compile(selector)
    except soupsieve.SelectorSyntaxError as e:
        raise SelectorError(f"Invalid CSS selector {selector!r}: {e}") from None
    except Exception as e:
        raise SelectorError(f"Unsupported CSS selector {selector!r}: {e}") from None


def has_selector(html: str, selector: str) -> Optional[bool]:
    """True/False if the selector matches; None if it is not plain CSS
    (e.g. Playwright 'text=' syntax) and cannot be checked without a browser."""
    try:
        return make_soup(html).select_one(selector) is not None
    except Exception:
        return None


def _clean(text: str) -> str:
    return " ".join(str(text).split())


def node_to_json(tag: Tag, *, attrs: bool = True, depth: int = 0) -> dict:
    children: list = []
    if depth < MAX_DEPTH:
        for c in tag.children:
            if isinstance(c, Tag):
                if c.name in SKIP_TAGS:
                    continue
                children.append(node_to_json(c, attrs=attrs, depth=depth + 1))
            elif isinstance(c, NavigableString) and not isinstance(c, PreformattedString):
                t = _clean(c)
                if t:
                    children.append(t)
    else:  # absurdly deep markup: flatten to text instead of blowing the stack
        t = _text_of(tag)
        if t:
            children.append(t)

    if not children:
        value: Any = ""
    elif len(children) == 1 and isinstance(children[0], str):
        value = children[0]
    else:
        value = children

    out: dict = {tag.name: value}
    if attrs:
        for k, v in tag.attrs.items():
            if isinstance(v, (list, tuple)):
                v = " ".join(str(x) for x in v)
            out[f"@{k}" if k == tag.name else k] = v
    return out


def _text_of(node: Tag) -> str:
    parts = []
    for s in node.strings:
        if isinstance(s, PreformattedString):
            continue
        if s.parent is not None and s.parent.name in SKIP_TAGS:
            continue
        t = s.strip()
        if t:
            parts.append(t)
    return " ".join(parts)


def _doc_to_json(soup: BeautifulSoup, attrs: bool) -> Any:
    root = soup.find("html")
    if root is not None:
        return node_to_json(root, attrs=attrs)
    kids = [node_to_json(c, attrs=attrs) for c in soup.children
            if isinstance(c, Tag) and c.name not in SKIP_TAGS]
    return {"document": kids}


def extract(html: str, selector: Optional[str] = None, *, as_json: bool = False,
            as_text: bool = False, attrs: bool = True) -> dict:
    """
    Returns {"matches": int|None, "html": str, "data": ..., "text": str}
      selector given -> html = outer HTML of all matches joined by newlines,
                        data = LIST of json objects (one per match)
      no selector    -> html = the original html, data = one json object for the page
    "data" / "text" are only present when asked for.
    """
    soup = make_soup(html)
    out: dict = {"matches": None, "html": html}

    if selector:
        try:
            nodes = soup.select(selector)
        except Exception as e:
            raise SelectorError(f"Invalid CSS selector {selector!r}: {e}") from None
        out["matches"] = len(nodes)
        out["elements"] = [str(n) for n in nodes]
        out["html"] = "\n".join(str(n) for n in nodes)
        if as_json:
            out["data"] = [node_to_json(n, attrs=attrs) for n in nodes]
        if as_text:
            out["text"] = "\n".join(t for t in (_text_of(n) for n in nodes) if t)
    else:
        if as_json:
            out["data"] = _doc_to_json(soup, attrs)
        if as_text:
            out["text"] = _text_of(soup)
    return out
