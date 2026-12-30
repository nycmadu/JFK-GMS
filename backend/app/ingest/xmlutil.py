"""Namespace-blind XML helpers. SWIM schemas revise their namespaces far more often than their names."""

from collections.abc import Iterator
from xml.etree.ElementTree import Element

from defusedxml.ElementTree import fromstring

from ..domain import parse_time


def parse(body: str | bytes) -> Element:
    return fromstring(body)


def local(el: Element) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def child(el: Element | None, *path: str) -> Element | None:
    """Direct-child walk: child(x, "a", "b") is x/a/b."""
    for name in path:
        if el is None:
            return None
        el = next((c for c in el if local(c) == name), None)
    return el


def find(el: Element | None, name: str) -> Element | None:
    """First descendant by local name."""
    return next(iter_named(el, name), None)


def iter_named(el: Element | None, name: str) -> Iterator[Element]:
    if el is not None:
        for d in el.iter():
            if d is not el and local(d) == name:
                yield d


def text(el: Element | None) -> str | None:
    s = (el.text or "").strip() if el is not None else ""
    return s or None


def attr(el: Element | None, name: str) -> str | None:
    if el is None:
        return None
    for k, v in el.attrib.items():
        if k.rsplit("}", 1)[-1] == name:
            return v.strip() or None
    return None


def when(el: Element | None, attribute: str | None = None):
    return parse_time(attr(el, attribute) if attribute else text(el))
