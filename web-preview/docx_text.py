"""Bounded, read-only extraction of DOCX main-body text using Python stdlib.

No archive extraction, no relationship resolution, no Office process. Paragraph
numbers are ordinals of direct body paragraphs (including empty ones), not pages.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib

from docx_numbering import AutoNumber, numbering_marks
from local_manual import MAX_SOURCE_BYTES, fixed_windows_path
from wenju import tokens

MAX_DOCX_BYTES = 8_000_000
MAX_XML_BYTES = 4_000_000
MAX_TYPES_BYTES = 256_000
MAX_STYLES_BYTES = 1_000_000
MAX_NUMBERING_BYTES = 1_000_000
MAX_REL_BYTES = 128_000
MAX_STYLE_ENTRIES = 4_096
MAX_STYLE_CHAIN = 64
MAX_MEMBERS = 2_000
MAX_PARAGRAPHS = 20_000
MAX_PARAGRAPH_CHARS = 40_000
TYPE_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
MAIN_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
STYLE_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"
NUMBER_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"
REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
LIST_RELATIONS = frozenset({"http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering",
                            "http://purl.oclc.org/ooxml/officeDocument/relationships/numbering"})
WORD_NS = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
DTD = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
ARCHIVE_ERRORS = (ET.ParseError, UnicodeError, zipfile.BadZipFile, RuntimeError, EOFError, OSError,
                  NotImplementedError, struct.error, zlib.error, OverflowError, ValueError)


class DocxError(ValueError):
    """A user-facing error without parser internals or local paths."""


@dataclass(frozen=True)
class Paragraph:
    number: int
    kind: str
    section: str
    text: str
    section_path: tuple[str, ...]

    @property
    def anchor(self) -> str:
        suffix = "（标题）" if self.kind == "heading" else ""
        return f"正文第 {self.number} 段{suffix}"


@dataclass(frozen=True)
class ParsedDocx:
    paragraphs: tuple[Paragraph, ...]
    index_text: bytes
    index_lines: tuple[str, ...]
    line_to_paragraph: tuple[Paragraph, ...]
    omitted: tuple[str, ...]
    style_fallback: bool
    auto_numbers: dict[int, AutoNumber] = field(default_factory=dict)


@dataclass(frozen=True)
class HeadingStyle:
    name: str
    base: str
    outline: int | None


def format_help(suffix: str) -> str:
    kind = suffix.casefold()
    if kind in (".doc", ".docm", ".dotx", ".dotm"):
        return "这一版不读旧版 Word、宏文档或模板。请用 Word 另存为普通、不加密的 .docx。"
    return "暂不读取此文件类型。请选择 .docx、有文字层的 .pdf 或 UTF-8 .md。"


def selected_bytes(path: Path) -> tuple[Path, bytes]:
    if path.suffix.casefold() != ".docx":
        raise DocxError("请选择 .docx 文件。")
    safe = fixed_windows_path(path)
    name = safe.name
    if not (0 < len(name) <= 220 and all(ord(c) >= 32 and ord(c) != 127 and c not in "/\\:" for c in name)):
        raise DocxError("文件名无法用于本机引用，请改用普通文件名。")
    if not safe.is_file():
        raise DocxError("找不到可读取的 DOCX 文件。")
    size = safe.stat().st_size
    if size == 0:
        raise DocxError("文件是空的。请选有正文的 DOCX。")
    if size > MAX_DOCX_BYTES:
        raise DocxError(f"DOCX 大于 8 MB（{size:,} 字节）。请拆分后分别导入。")
    with safe.open("rb") as fh:
        data = fh.read(MAX_DOCX_BYTES + 1)
    if not data:
        raise DocxError("文件是空的。请选有正文的 DOCX。")
    if len(data) > MAX_DOCX_BYTES:
        raise DocxError(f"DOCX 大于 8 MB（{len(data):,} 字节）。请拆分后分别导入。")
    return safe, data


def _bounded_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, cap: int) -> bytes:
    label = "正文 XML" if member.filename == "word/document.xml" else "内部目录"
    if member.is_dir() or member.file_size <= 0:
        raise DocxError(f"DOCX 的{label}为空或无效。请另存为普通 .docx 后重试。")
    if member.file_size > cap:
        tip = "请拆分文档后分别导入。" if label == "正文 XML" else "请另存为普通 .docx 后重试。"
        raise DocxError(f"DOCX 的{label} 解压后超过 {cap:,} 字节。{tip}")
    if member.flag_bits & 1 or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise DocxError("加密或使用不支持压缩格式的 DOCX 无法导入。")
    with archive.open(member) as fh:
        data = fh.read(cap + 1)
    if not 0 < len(data) <= cap:
        raise DocxError("DOCX 解压后的正文超过试用上限，未导入。")
    return data


def _xml(data: bytes) -> ET.Element:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        enc = "utf-16"
    elif data[:4] == b"<\x00?\x00":
        enc = "utf-16-le"
    elif data[:4] == b"\x00<\x00?":
        enc = "utf-16-be"
    else:
        enc = "utf-8-sig"
    text = data.decode(enc)
    if "\x00" in text or DTD.search(text):
        raise DocxError("DOCX 包含不支持的 XML 声明，未导入。")
    return ET.fromstring(text)


def _optional_styles(archive: zipfile.ZipFile, entries: list[zipfile.ZipInfo],
                     types: ET.Element) -> tuple[ET.Element | None, bool]:
    """Read the conventional style part only. Never load relationships or links."""
    name = "word/styles.xml"
    candidates = [info for info in entries if info.filename.casefold() == name]
    if not candidates:
        return None, False
    declared = [element.attrib.get("ContentType") for element in types
                if element.tag == f"{{{TYPE_NS}}}Override" and element.attrib.get("PartName") == "/" + name]
    if len(candidates) != 1 or candidates[0].filename != name or declared != [STYLE_TYPE]:
        return None, True
    try:
        styles = _xml(_bounded_member(archive, candidates[0], MAX_STYLES_BYTES))
    except ARCHIVE_ERRORS:
        # The main document remains usable even when optional metadata is broken.
        return None, True
    return styles, False


def _optional_numbering(archive: zipfile.ZipFile, entries, types: ET.Element) -> ET.Element | None:
    """Only the conventional part proven by one internal main-document link."""
    number_name = "word/numbering.xml"
    rel_name = "word/_rels/document.xml.rels"
    number, rels = ([x for x in entries if x.filename.casefold() == name] for name in (number_name, rel_name))
    if ([x.filename for x in number] != [number_name] or [x.filename for x in rels] != [rel_name]):
        return None
    declared = [x.get("ContentType") for x in types if x.tag == f"{{{TYPE_NS}}}Override"
                and x.get("PartName") == "/" + number_name]
    default = [x.get("ContentType") for x in types if x.tag == f"{{{TYPE_NS}}}Default"
               and x.get("Extension") == "xml"]
    if (declared and declared != [NUMBER_TYPE]) or (not declared and default != [NUMBER_TYPE]):
        return None
    try:
        links = _xml(_bounded_member(archive, rels[0], MAX_REL_BYTES))
        if links.tag != REL_NS + "Relationships":
            return None
        listed = [x for x in links if x.tag == REL_NS + "Relationship" and x.get("Type") in LIST_RELATIONS]
        if len(listed) != 1:
            return None
        link = listed[0]
        ident = link.get("Id")
        if (not ident or sum(x.get("Id") == ident for x in links) != 1
                or link.get("TargetMode", "Internal") != "Internal"
                or link.get("Target") not in {"numbering.xml", "/word/numbering.xml"}):
            return None
        return _xml(_bounded_member(archive, number[0], MAX_NUMBERING_BYTES))
    except ARCHIVE_ERRORS:
        return None  # Plaintext remains usable if optional metadata fails.


def _word_parts(raw: bytes) -> tuple[ET.Element, tuple[str, ...], ET.Element | None, bool, ET.Element | None]:
    if not raw:
        raise DocxError("文件是空的。请选有正文的 DOCX。")
    if len(raw) > MAX_DOCX_BYTES:
        raise DocxError(f"DOCX 大于 8 MB（{len(raw):,} 字节）。请拆分后分别导入。")
    if raw.startswith(b"%PDF-"):
        raise DocxError("文件内容是 PDF，不是 DOCX。改扩展名不会转换文件。")
    if raw.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise DocxError("文件可能是旧版 Word 或加密的 Word。请另存为普通、不加密的 .docx。")
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            names = archive.infolist()
            if len(names) > MAX_MEMBERS:
                raise DocxError("DOCX 内部项目过多，未导入。")
            selected: dict[str, zipfile.ZipInfo] = {}
            wanted = ("[Content_Types].xml", "word/document.xml")
            expected = {part.casefold(): part for part in wanted}
            for item in names:
                key = item.filename.casefold()
                if key in expected:
                    part = expected[key]
                    if item.filename != part or part in selected:
                        raise DocxError("DOCX 内部有歧义的正文或目录，未导入。")
                    selected[part] = item
                if key == "word/vbaproject.bin":
                    raise DocxError("不支持含宏的 Word 文件，请另存为普通 DOCX。")
            if set(selected) != set(wanted):
                raise DocxError("找不到标准 DOCX 正文，请另存为普通 DOCX。")
            types = _xml(_bounded_member(archive, selected[wanted[0]], MAX_TYPES_BYTES))
            declared = [node.attrib.get("ContentType")
                        for node in types
                        if node.tag == f"{{{TYPE_NS}}}Override"
                        and node.attrib.get("PartName") == "/word/document.xml"]
            if types.tag != f"{{{TYPE_NS}}}Types" or declared != [MAIN_TYPE]:
                raise DocxError("只支持普通 DOCX，不支持含宏的 Word 文件或模板。")
            document = _xml(_bounded_member(archive, selected[wanted[1]], MAX_XML_BYTES))
            styles, fallback = _optional_styles(archive, names, types)
            numbering = _optional_numbering(archive, names, types)
            return document, tuple(item.filename.casefold() for item in names), styles, fallback, numbering
    except DocxError:
        raise
    except ARCHIVE_ERRORS:
        raise DocxError("DOCX 无法打开，可能已损坏、加密或不是标准 DOCX。") from None


def _outline(ppr: ET.Element | None, w: str) -> int | None:
    node = ppr.find(w + "outlineLvl") if ppr is not None else None
    value = node.attrib.get(w + "val", "") if node is not None else ""
    if 0 < len(value) <= 3 and value.isascii() and value.isdecimal():
        level = int(value)
        return level if 0 <= level <= 9 else None
    return None


def _bounded_style_value(value: str) -> str:
    # Do not let an overlong unknown ID or name match a valid prefix after truncation.
    return value if 0 < len(value) <= 255 else ""


def _style_map(root: ET.Element | None, namespace: str) -> tuple[dict[str, HeadingStyle], bool]:
    if root is None:
        return {}, False
    w = f"{{{namespace}}}"
    if root.tag != w + "styles":
        return {}, True
    result: dict[str, HeadingStyle] = {}
    conflicting: set[str] = set()
    count = 0
    for node in root:
        if node.tag != w + "style" or node.attrib.get(w + "type", "paragraph") != "paragraph":
            continue
        count += 1
        if count > MAX_STYLE_ENTRIES:
            return {}, True
        style_id = _bounded_style_value(node.attrib.get(w + "styleId", ""))
        if not style_id:
            continue
        if style_id in result or style_id in conflicting:
            conflicting.add(style_id)
            result.pop(style_id, None)
            continue
        name, based_on = node.find(w + "name"), node.find(w + "basedOn")
        result[style_id] = HeadingStyle(
            _bounded_style_value(name.attrib.get(w + "val", "")) if name is not None else "",
            _bounded_style_value(based_on.attrib.get(w + "val", "")) if based_on is not None else "",
            _outline(node.find(w + "pPr"), w),
        )
    return result, bool(conflicting)


def _named_level(value: str) -> int | None:
    name = "".join(value.casefold().split())
    if name in ("title", "标题"):
        return 0
    match = re.fullmatch(r"(?:heading|标题)([1-9])", name)
    return int(match[1]) if match is not None else None


def _by_style(style_id: str, styles: dict[str, HeadingStyle], cache: dict[str, int | None]) -> int | None:
    if style_id in cache:
        return cache[style_id]
    current = style_id
    seen: set[str] = set()
    fallback = None
    while current:
        if current in seen or len(seen) >= MAX_STYLE_CHAIN:
            # A corrupt alias chain is not evidence for an inherited level.
            fallback = _named_level(style_id)
            break
        seen.add(current)
        if fallback is None:
            fallback = _named_level(current)
        entry = styles.get(current)
        if entry is None:
            break
        if entry.outline is not None:
            # OOXML is 0-based and 9 explicitly means body text.
            cache[style_id] = entry.outline + 1 if entry.outline < 9 else None
            return cache[style_id]
        if fallback is None:
            fallback = _named_level(entry.name)
        current = entry.base
    cache[style_id] = fallback
    return fallback


def _heading_level(p: ET.Element, w: str, styles: dict[str, HeadingStyle],
                   cache: dict[str, int | None]) -> int | None:
    ppr = p.find(w + "pPr")
    if ppr is None:
        return None
    direct = _outline(ppr, w)
    if direct is not None:
        return direct + 1 if direct < 9 else None
    style = ppr.find(w + "pStyle")
    if style is None:
        return None
    return _by_style(_bounded_style_value(style.attrib.get(w + "val", "")), styles, cache)


def _text(p: ET.Element, w: str, field_depth: int) -> tuple[str, int]:
    parts: list[str] = []

    def run(r: ET.Element) -> None:
        nonlocal field_depth
        props = r.find(w + "rPr")
        hidden = props is not None and any(
            v.tag in (w + "vanish", w + "webHidden")
            and v.attrib.get(w + "val", "true").lower() not in ("false", "0", "off")
            for v in props
        )
        for node in r:
            if node.tag == w + "fldChar":
                k = node.attrib.get(w + "fldCharType")
                if k == "begin":
                    field_depth += 1
                elif k == "end":
                    field_depth = max(0, field_depth - 1)
            elif hidden or field_depth:
                continue
            elif node.tag == w + "t":
                parts.append(node.text or "")
            elif node.tag == w + "tab":
                parts.append("\t")
            elif node.tag in (w + "br", w + "cr"):
                parts.append("\n")
            elif node.tag == w + "noBreakHyphen":
                parts.append("\u2011")
    for node in p:
        if node.tag == w + "r":
            run(node)
        elif node.tag == w + "hyperlink":
            # Read displayed runs only; never resolve the link or read external data.
            for child in node:
                if child.tag == w + "r":
                    run(child)
    return "".join(parts), field_depth


def parse_docx(raw: bytes) -> ParsedDocx:
    document, members, style_xml, optional_style_failed, numbering = _word_parts(raw)
    ns = next((u for u in WORD_NS if document.tag == f"{{{u}}}document"), None)
    if ns is None:
        raise DocxError("DOCX 正文格式暂不支持。")
    w = f"{{{ns}}}"
    styles, unmapped_styles = _style_map(style_xml, ns)
    style_cache: dict[str, int | None] = {}
    bodies = document.findall(w + "body")
    if len(bodies) != 1:
        raise DocxError("DOCX 正文缺失或结构异常。")
    body = bodies[0]

    def contains(tag: str) -> bool:
        return next(body.iter(w + tag), None) is not None

    omitted = []
    if contains("tbl"):
        omitted.append("表格")
    if any(name.startswith("word/media/") for name in members) or any(
        contains(tag) for tag in ("drawing", "pict", "object")
    ):
        omitted.append("图片或图形")
    if any(name.startswith(("word/header", "word/footer", "word/footnotes", "word/endnotes", "word/comments"))
           for name in members):
        omitted.append("页眉、页脚、注释等非正文内容")
    if any(contains(tag) for tag in
           ("sdt", "altChunk", "txbxContent", "ins", "del", "moveFrom", "moveTo", "fldSimple", "fldChar", "vanish", "webHidden")):
        omitted.append("文本框、字段、修订或隐藏内容")

    paragraphs: list[Paragraph] = []
    lines: list[str] = []
    mapping: list[Paragraph] = []
    headings: list[tuple[int, str]] = []
    number = 0
    field_depth = 0
    for p in body:
        if p.tag != w + "p":
            continue
        number += 1
        if number > MAX_PARAGRAPHS:
            raise DocxError("DOCX 的正文段落过多，未导入。")
        text, field_depth = _text(p, w, field_depth)
        if len(text) > MAX_PARAGRAPH_CHARS:
            raise DocxError("DOCX 有过长的正文段落，未导入。")
        if not text.strip():
            continue
        level = _heading_level(p, w, styles, style_cache)
        if level is not None:
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, " ".join(text.split())[:120]))
        path = tuple(label for _, label in headings)
        paragraph = Paragraph(number, "heading" if level is not None else "paragraph",
                              path[-1] if path else "", text, path)
        paragraphs.append(paragraph)
        physical = text.splitlines()
        lines.extend(physical)
        mapping.extend([paragraph] * len(physical))

    if not paragraphs or not any(tokens(p.text) for p in paragraphs):
        raise DocxError("没有可索引的正文文字。表格、图片、扫描件和文本框暂不读取。可将文字放入普通正文后重试。")
    index_text = ("\n".join(lines) + "\n").encode("utf-8")
    if len(index_text) > MAX_SOURCE_BYTES:
        raise DocxError("DOCX 提取出的纯文字超过 1 MB 试用上限，未导入。")
    if index_text.decode("utf-8").splitlines() != lines or len(lines) != len(mapping):
        raise DocxError("DOCX 段落无法稳定定位，未导入。")
    marks = numbering_marks(body, numbering, style_xml, w, optional_style_failed or unmapped_styles)
    return ParsedDocx(tuple(paragraphs), index_text, tuple(lines), tuple(mapping), tuple(omitted),
                      optional_style_failed or unmapped_styles, marks)

