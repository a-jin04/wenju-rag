"""Read only directly evidenced Word list numbering; never render or follow links."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
from xml.etree.ElementTree import Element

MAX_DEFINITIONS = 4096
MAX_STYLE_DEPTH = 64
NUMBER_STYLE = re.compile(r"(?:%1[.)、．]|[（(]%1[）)]|第\s*%1\s*步[:：]?)")
FALSE = frozenset({"0", "false", "off"})


@dataclass(frozen=True)
class AutoNumber:
    list_id: int | None
    ordinal: int | None  # None: numbering is present, but not unambiguous


@dataclass(frozen=True)
class _Ref:
    list_id: int | None
    level: int | None
    direct: bool


def _part(node: Element | None, tag: str) -> Element | None:
    matches = node.findall(tag) if node is not None else ()
    return matches[0] if len(matches) == 1 else None


def _n(text: str | None) -> int | None:
    if text is not None and 0 < len(text) <= 9 and text.isascii() and text.isdecimal():
        return int(text)
    return None


def _val(node: Element | None, w: str, tag: str = "val") -> str | None:
    return node.get(w + tag) if node is not None else None


def _starts(root: Element | None, w: str) -> dict[int, int]:
    if root is None or root.tag != w + "numbering" or len(root) > MAX_DEFINITIONS:
        return {}
    abstracts, instances = {}, {}
    for x in root:
        if x.tag not in {w + "num", w + "abstractNum"}:
            continue
        enum = x.tag == w + "num"
        ident = _n(_val(x, w, "numId" if enum else "abstractNumId"))
        where = instances if enum else abstracts
        if ident is None or ident in where:
            return {}
        where[ident] = x

    base_starts = {}
    for ident, x in abstracts.items():
        if (any(k.rsplit("}", 1)[-1] == "restartNumberingAfterBreak" and v not in FALSE
                for k, v in x.attrib.items())
                or x.findall(w + "styleLink") or x.findall(w + "numStyleLink")):
            continue
        levels = {}
        for node in x.findall(w + "lvl"):
            level = _n(_val(node, w, "ilvl"))
            if level is None or level in levels:
                levels = {}
                break
            levels[level] = node
        lvl0 = levels.get(0)
        if lvl0 is None or any(y.findall(w + "pStyle") for y in levels.values()):
            continue
        if (lvl0.findall(w + "lvlRestart") or lvl0.findall(w + "lvlPicBulletId")
                or lvl0.findall(w + "isLgl")
                or _val(_part(lvl0, w + "numFmt"), w) != "decimal"
                or not NUMBER_STYLE.fullmatch(_val(_part(lvl0, w + "lvlText"), w) or "")):
            continue
        first = _n(_val(_part(lvl0, w + "start"), w))
        if first is not None:
            base_starts[ident] = first

    starts = {}
    for ident, x in instances.items():
        abstract_id = _n(_val(_part(x, w + "abstractNumId"), w))
        if ident == 0 or abstract_id not in base_starts:
            continue
        initial = base_starts[abstract_id]
        overrides = x.findall(w + "lvlOverride")
        if overrides:
            only = overrides[0]
            start = _n(_val(_part(only, w + "startOverride"), w))
            if (len(overrides) != 1 or _n(_val(only, w, "ilvl")) != 0
                    or len(only) != 1 or start is None):
                continue
            # A single explicit restart can start a new list, but switching
            # list instances inside one procedure never validates.
            initial = start
        starts[ident] = initial
    return starts


def _ref(ppr: Element | None, w: str, *, direct: bool) -> _Ref | None:
    found = ppr.findall(w + "numPr") if ppr is not None else ()
    if not found:
        return None
    if len(found) != 1:
        return _Ref(None, None, False)
    mark = found[0]
    ident = _n(_val(_part(mark, w + "numId"), w))
    levels = mark.findall(w + "ilvl")
    level = 0 if not levels else _n(_val(levels[0], w)) if len(levels) == 1 else None
    if any(x.tag not in {w + "numId", w + "ilvl"} for x in mark):
        direct = False
    return _Ref(ident, level, direct)


def numbering_marks(body: Element, numbering: Element | None, styles: Element | None, w: str,
                    styles_unreliable: bool = False) -> dict[int, AutoNumber]:
    """Count level-zero occurrences in body order, including empty paragraphs.

    Style-only numbering and any unresolved level/reference can be read as
    plaintext, but do not prove which numbers Word would have displayed.
    """
    starts = _starts(numbering, w)
    st_map: dict[str, Element] = {}
    duplicate_styles = set()
    default_style = None
    defaults = None
    if styles is not None and styles.tag == w + "styles":
        if len(styles) <= MAX_DEFINITIONS:
            for x in styles.findall(w + "style"):
                label = _val(x, w, "styleId")
                if _val(x, w, "type") not in {None, "paragraph"} or not label:
                    continue
                if label in st_map:
                    duplicate_styles.add(label)
                st_map[label] = x
                if _val(x, w, "default") in {"1", "true", "on"}:
                    if default_style is not None:
                        styles_unreliable = True
                    default_style = label
            doc_defaults = _part(styles, w + "docDefaults")
            ppr_defaults = _part(doc_defaults, w + "pPrDefault")
            defaults = _ref(_part(ppr_defaults, w + "pPr"), w, direct=False)
        else:
            styles_unreliable = True
    cache = {}

    def inherited(name: str | None) -> _Ref | None:
        name = name or default_style
        if name in cache:
            return cache[name]
        original = name
        seen = set()
        answer = defaults
        while name:
            if name in seen or name in duplicate_styles or len(seen) >= MAX_STYLE_DEPTH:
                answer = _Ref(None, None, False)
                break
            seen.add(name)
            item = st_map.get(name)
            if item is None:
                break
            applied = _ref(_part(item, w + "pPr"), w, direct=False)
            if applied is not None:
                answer = applied
                break
            name = _val(_part(item, w + "basedOn"), w)
        cache[original] = answer
        return answer

    refs = {}
    unsafe = set()
    unknown_list = styles_unreliable
    for index, paragraph in enumerate((x for x in body if x.tag == w + "p"), 1):
        ppr = _part(paragraph, w + "pPr")
        explicit = _ref(ppr, w, direct=True)
        choice = explicit if explicit is not None else inherited(_val(_part(ppr, w + "pStyle"), w))
        if len(paragraph.findall(w + "pPr")) > 1 or (ppr is not None and ppr.findall(w + "pPrChange")):
            choice = _Ref(choice.list_id if choice else None, None, False)
        if choice is None or choice.list_id == 0:
            continue
        refs[index] = choice
        if choice.list_id is None:
            unknown_list = True
        elif choice.level != 0 or not choice.direct or choice.list_id not in starts:
            unsafe.add(choice.list_id)
    counts: dict[int, int] = defaultdict(int)
    result = {}
    for index, mark in refs.items():
        ident = mark.list_id
        if unknown_list or ident is None or ident in unsafe:
            result[index] = AutoNumber(ident, None)
            continue
        offset = counts[ident]
        counts[ident] += 1
        result[index] = AutoNumber(ident, starts[ident] + offset)
    return result
