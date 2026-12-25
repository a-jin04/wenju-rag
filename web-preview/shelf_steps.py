"""Extract one literal, numbered procedure from one checked local document.

A card is not generated advice: every displayed step is an unchanged source
line, in source order. Doubt about scope, boundaries, or completeness yields
ordinary original-source excerpts, never a best-effort procedure.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import re
from uuid import uuid4

from docx_numbering import AutoNumber
from docx_reader import (DocxDocument, DocxTurn, MD_FENCE, MD_HEADING, MatchedTurn)
from local_manual import NODE_NAME, canonical
from pdf_reader import PdfCitation, PdfDocument, PdfTurn, _span_for
from shelf_features import DASHES
from shelf_section_hints import heading_relation
from term_lookup import MODEL_ID, MatchReason, normalized
from thin_reader import Citation, Document, Turn
from wenju import connect_readonly, digest, existing_database, need, verified_status

MAX_STEPS = 10
MAX_STEP_CHARS = 500
MAX_CONTEXT_REFS = 6
MAX_SECTION_CHOICES = 3
COUNT = r"(?:[0-9]{1,3}|[一二三四五六七八九十]|十一|十二)"
DECL = re.compile(rf"\s*共\s*({COUNT})\s*步[。:]?\s*$")
IN_TITLE = re.compile(rf"(?:\(\s*共\s*({COUNT})\s*步\s*\)|\s+共\s*({COUNT})\s*步)\s*$")
LONG = re.compile(rf"第\s*({COUNT})\s*步\s*(\(\s*最后一步\s*\))?\s*[:.、]\s*(\S.*)")
SHORT = re.compile(r"(?:\(([0-9]{1,3})\)|([0-9]{1,3})(?:\.(?![0-9])|[、)]))\s*(\S.*)")
MODEL_DECL = re.compile(r"^(?:适用|产品|设备)?(?:型号|机型)\s*:\s*(.+)$")
TITLE_PREFIX = re.compile(r"^操作步骤\s*:\s*")
HOW = re.compile(r"^(?:(?:本机|这台|打印机|第一次|首次|初次|应该|要)\s*)*(?:怎么|怎样|如何)\s*")
QUERY_LEAD = re.compile(r"^(?:(?:请问|我想知道)\s*)+")
TOPIC_SUFFIX = re.compile(r"(?:的操作步骤|的步骤|操作步骤|步骤|的方法|方法)$")
BRANCH = re.compile(r"备用(?:步骤|流程)|替代(?:步骤|流程)|另(?:一套|一个版本)|两种(?:做法|流程)|"
                    r"废弃流程|流程已作废|不要按此步骤|以下(?:仅为)?示例|对其他型号|"
                    r"任选(?:一|之一)|二选一|不适用于|(?:跳过|跳至|跳到|跳回|改走|直接进入)\s*(?:第\s*)?"
                    rf"{COUNT}\s*步|从\s*第\s*{COUNT}\s*步开始")
PAPER = re.compile(r"[abc](?:10|[0-9])$")
PAPER_AFTER = re.compile(r"\s*(?:打印纸|复印纸|纸)")
PAPER_BEFORE = re.compile(r"(?:纸型|纸张规格|纸张尺寸|纸规格)\s*:?\s*$")
START = frozenset({"操作步骤如下:", "步骤如下:", "步骤:"})
LAST_TAG = re.compile(r"\( *最后一步 *\)")


@dataclass(frozen=True)
class Row:
    line: int
    text: str
    heading: bool = False
    opaque: bool = False
    level: int = 0
    auto: AutoNumber | None = None


@dataclass(frozen=True)
class Card:
    title: str
    model: str
    count: int
    numbering: str = "typed"

    def packet(self) -> dict:
        base = {"title": self.title, "model": self.model, "step_count": self.count,
                "basis": "按原文编号逐条摘录，未改写。"}
        if self.numbering == "docx_auto":
            base.update(numbering=self.numbering, basis="编号来自 Word 自动列表；正文未改写。")
        return base


@dataclass(frozen=True)
class SectionOption:
    token: str
    line: int
    topic: str
    title: str
    relation: str
    citation: Citation


@dataclass(frozen=True)
class ProcedureResult:
    reason: str
    message: str
    card: Card | None = None
    turn: Turn | None = None
    sections: tuple[SectionOption, ...] = ()
    selected_title: str | None = None


@dataclass(frozen=True)
class Scan:
    reason: str
    message: str
    card: Card | None = None
    lines: tuple[int, ...] = ()
    controls: tuple[int, ...] = ()


def _fail(reason: str, message: str, lines=()) -> Scan:
    return Scan(reason, message, lines=tuple(dict.fromkeys(lines))[:MAX_CONTEXT_REFS])


def _int(word: str) -> int:
    chinese = "零一二三四五六七八九十"
    return int(word) if word.isascii() else (11 if word == "十一" else 12 if word == "十二"
                                             else chinese.index(word))


def _key(title: str) -> str:
    title = TITLE_PREFIX.sub("", normalized(title)).strip()
    title = title.strip("【】 \t").rstrip(":").strip()
    title = TOPIC_SUFFIX.sub("", title)
    return "".join(title.split())


def _codes(text: str) -> frozenset[str]:
    text = normalized(text).translate(DASHES)
    return frozenset(hit[0] for hit in MODEL_ID.finditer(text)
                     if not (PAPER.fullmatch(hit[0]) and
                             (PAPER_AFTER.match(text[hit.end():]) or PAPER_BEFORE.search(text[:hit.start()]))))


def _query(query: str) -> tuple[str, frozenset[str]]:
    clean = QUERY_LEAD.sub("", normalized(query).translate(DASHES).strip())
    codes = _codes(clean)
    if len(codes) == 1:
        # Treat one exact identifier as a model hint only in the subject, never
        # eat an identifier that is actually embedded in the procedure name.
        lead = MODEL_ID.match(clean)
        if lead and lead[0] in codes:
            clean = clean[lead.end():].lstrip(" :：的，,")
    how = HOW.match(clean)
    if how:
        clean = clean[how.end():].rstrip("吗么呢?。 ")
    else:
        clean = clean.rstrip("?。 ")
    topic = _key(clean)
    if not topic or len(topic) > 100 or re.search(r"[;；、,，!?？\n\r]", topic):
        return "", codes
    return topic, codes


def _count(text: str) -> tuple[str, int | None]:
    subject = text.strip()
    found = IN_TITLE.search(subject)
    if found is None:
        return subject, None
    return subject[:found.start()].rstrip(), _int(found[1] or found[2])


def _numbered(text: str) -> tuple[int, bool] | None:
    long = LONG.fullmatch(text)
    if long:
        if BRANCH.search(long[3]) or len(long[3]) > MAX_STEP_CHARS:
            return None
        return _int(long[1]), bool(long[2])
    short = SHORT.fullmatch(text)
    if short and len(short[3]) <= MAX_STEP_CHARS and not BRANCH.search(short[3]):
        return int(short[1] or short[2]), False
    return None


def _markdown(raw: tuple[str, ...]) -> tuple[Row, ...]:
    rows = []
    fence = ""
    length = 0
    comment = False
    for i, text in enumerate(raw, 1):
        mark = MD_FENCE.match(text)
        if fence:
            rows.append(Row(i, text, opaque=True))
            if mark and mark[1][0] == fence and len(mark[1]) >= length and not mark[2].strip():
                fence, length = "", 0
            continue
        if comment or "<!--" in text:
            rows.append(Row(i, text, opaque=True))
            last_open, last_close = text.rfind("<!--"), text.rfind("-->")
            comment = last_open > last_close if last_open >= 0 else last_close == -1
            continue
        if mark:
            fence, length = mark[1][0], len(mark[1])
            rows.append(Row(i, text, opaque=True))
            continue
        header = MD_HEADING.match(text)
        if header:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", header[2]).strip()
            rows.append(Row(i, title, True, level=len(header[1])))
        else:
            # Code indentation, block quotes and raw markup inside a list
            # are not trustworthy procedure structure.
            opaque = text.startswith((" ", "\t")) and bool(text.strip()) or text.lstrip().startswith((">", "<"))
            rows.append(Row(i, text, opaque=opaque))
    return tuple(rows)


def _word(parsed) -> tuple[Row, ...]:
    rows = []
    prior = None
    visible = {p.number for p in parsed.paragraphs}
    multiline = {p.number for p in parsed.paragraphs
                 if p.number in parsed.auto_numbers and len(p.text.splitlines()) != 1}
    blanks = iter((j, mark) for j, mark in parsed.auto_numbers.items() if j not in visible)
    next_blank = next(blanks, None)
    for i, (text, p) in enumerate(zip(parsed.index_lines, parsed.line_to_paragraph), 1):
        while next_blank is not None and next_blank[0] < p.number:
            rows.append(Row(0, "", auto=next_blank[1], opaque=True))
            next_blank = next(blanks, None)
        is_heading = p.kind == "heading"
        mark = parsed.auto_numbers.get(p.number)
        # Multiple visual text lines in one numbered paragraph are not
        # multiple steps. A first-version card must not silently omit them.
        multi = p.number in multiline
        rows.append(Row(i, text, is_heading and p.number != prior,
                        opaque=(is_heading and p.number == prior) or (multi and not is_heading),
                        level=len(p.section_path) if is_heading else 0, auto=mark))
        prior = p.number
    if next_blank is not None:
        rows.append(Row(0, "", auto=next_blank[1], opaque=True))
    for _, mark in blanks:
        rows.append(Row(0, "", auto=mark, opaque=True))
    return tuple(rows)


def _models_for(rows: tuple[Row, ...], ask_codes: frozenset[str]):
    models = []
    for row in rows:
        if row.opaque:
            continue
        match = MODEL_DECL.fullmatch(normalized(row.text).translate(DASHES).strip())
        if match:
            model = match[1].strip()
            if not MODEL_ID.fullmatch(model):
                return "", (), _fail("model_unclear", "资料里的型号声明不止一个或写法不明确。")
            models.append((row.line, model))
    exact_models = {value for _, value in models}
    if not exact_models:
        return "", (), _fail("model_unclear", "正文没写明确的「型号：…」，不能确认这些操作适用于哪一款。")
    if len(exact_models) != 1:
        return "", (), _fail("model_conflict", "这一份资料写了多个型号，不能把其中的步骤混作一个流程。")
    model = next(iter(exact_models))
    if ask_codes and ask_codes != {model}:
        return "", (), _fail("wrong_model", "问题的型号与所选资料正文写的型号不一致；不会用相近型号代替。")
    return model, tuple(line for line,_ in models), None


def _heading(row: Row, kind: str, implicit_topic: str | None = None):
    if row.opaque or not row.text.strip():
        return None
    text = normalized(row.text).strip()
    base, count = _count(text)
    named = row.heading or (kind == "pdf" and (
        count is not None or TITLE_PREFIX.match(text) or text.startswith("【")
        or (implicit_topic is not None and _key(base) == implicit_topic)))
    return (base,count) if named and not LONG.match(text) and not SHORT.match(text) else None


def _analyze(rows: tuple[Row, ...], kind: str, query: str, incomplete: str, *,
             chosen: SectionOption | None = None) -> Scan:
    topic, ask_codes = _query(query)
    if not topic or len(ask_codes) > 1:
        return _fail("not_specific", "请只写一个型号和一个明确的操作名称，例如「WY-620 怎么装纸并打印测试页？」。")
    model, models, problem = _models_for(rows,ask_codes)
    if problem:
        return problem
    if chosen is not None:
        topic = chosen.topic
    titles = []
    for at, row in enumerate(rows):
        scored = _heading(row,kind,topic)
        if scored is not None and _key(scored[0]) == topic:
            titles.append((at,row,*scored))
    if not titles:
        return _fail("title_unclear", "没找到名称一致的操作小节；试试用说明书里写的操作名称。")
    if len(titles) != 1:
        return _fail("duplicate_section", "同一资料里有几个同名操作小节，无法确认应该采用哪一套。")

    at, title, base, inline = titles[0]
    if chosen is not None and title.line != chosen.line:
        return _fail("section_choice_stale", "所选小节已经变化。请重新查找相关小节。")
    anchors = [title.line]
    declarations = [(title.line, inline)] if inline is not None else []
    numbers = []
    malformed = False
    auto_ids: set[int] = set()
    typed = saw_auto = bad_auto = False
    if not any(line < title.line for line in models):
        return _fail("model_unclear", "操作小节之前没有明确的型号声明，不能确认这段步骤适用对象。", anchors)

    for row in rows[at + 1:]:
        text = normalized(row.text).strip()
        if not text and row.auto is None:
            continue
        # Close only at a marked new section, never at a page break. A nested
        # heading is not a safe endpoint inside a possibly unfinished list.
        boundary = not row.opaque and (
            (row.heading and row.level <= title.level) or
            (kind == "pdf" and (TITLE_PREFIX.match(text) or
             (text.startswith("【") and "】" in text))))
        if boundary:
            break
        if row.auto is not None:
            saw_auto = True
            if row.line > 0 and not row.opaque and len(anchors) < MAX_CONTEXT_REFS:
                anchors.append(row.line)
            mark = row.auto
            tags = list(LAST_TAG.finditer(text))
            last = (len(tags) == 1 and (tags[0].start() == 0 or tags[0].end() == len(text)))
            action = LAST_TAG.sub("", text).strip(" :")
            if (mark.list_id is None or mark.ordinal is None or row.opaque or row.heading or not action
                    or (tags and not last) or LONG.match(text) or SHORT.match(text)
                    or BRANCH.search(text) or len(text) > MAX_STEP_CHARS):
                bad_auto = True
                continue
            if _codes(text) - {model}:
                return _fail("other_model_in_step", "小节中的操作出现了另一编号，不能确认是同一型号的整套操作。",
                             (title.line,))
            auto_ids.add(mark.list_id)
            numbers.append((mark.ordinal, row.line, last))
            if len(numbers) > MAX_STEPS:
                return _fail("outside_limit", f"每张步骤卡只支持 2 至 {MAX_STEPS} 步。", anchors)
            continue
        if row.opaque or row.heading:
            malformed = True
            continue
        if MODEL_DECL.fullmatch(text):
            malformed = True
            continue
        parsed = _numbered(text)
        if parsed:
            # Other device-like IDs in a step are a conservative reason not
            # to join a card. Common paper sizes such as A4 are not models.
            other = _codes(text) - {model}
            if other:
                return _fail("other_model_in_step", "小节中的操作出现了另一编号，不能确定是同一型号的整套操作。",
                             anchors)
            value, last = parsed
            typed = True
            numbers.append((value, row.line, last))
            if len(anchors) < MAX_CONTEXT_REFS:
                anchors.append(row.line)
            if len(numbers) > MAX_STEPS:
                return _fail("outside_limit", f"首版每张步骤卡只支持 2 至 {MAX_STEPS} 步。", anchors)
            continue
        count = DECL.fullmatch(text)
        if not numbers and count:
            declarations.append((row.line, _int(count[1])))
            continue
        if not numbers and text in START:
            continue
        malformed = True

    if incomplete:
        return _fail("incomplete_source", incomplete, anchors)
    # A header or a note higher up can switch the reader to another model
    # even if the numbered lines themselves do not repeat the identifier.
    # For the first version, refuse ambiguous extra IDs anywhere visible.
    if any(_codes(row.text) - {model} for row in rows if not row.opaque):
        return _fail("other_identifier_in_document",
                     "正文还有另一编号，无法确认整个小节只适用于所选型号。", (title.line,))
    if saw_auto and (bad_auto or typed or len(auto_ids) != 1):
        return _fail("native_numbering_unclear",
                     "Word 自动编号的格式、层级、空项或重启有歧义，或与手写编号混用；不会拼步骤。", anchors)
    if saw_auto and numbers[0][0] != 1:
        return _fail("native_numbering_not_first",
                     "这段 Word 自动列表不是从第 1 步开始，不能当作完整流程。", anchors)
    if BRANCH.search(normalized(base)) or malformed:
        return _fail("unclear_sequence", "小节里有无法确认为步骤的内容、续行、分支或子标题；不会猜测顺序或忽略这些内容。",
                     anchors)
    explicit_last = [(line, value) for value, line, last in numbers if last]
    declared = declarations + explicit_last
    counts = {value for _, value in declared}
    if not counts:
        return _fail("no_end", "原文没写总步数或明确标记最后一步，无法确认流程是否完整。", anchors)
    if len(counts) != 1 or len(explicit_last) > 1 or (explicit_last and explicit_last[0][0] != numbers[-1][1]):
        return _fail("conflicting_end", "原文的总步数与最后一步标记相互冲突。", anchors)
    total = next(iter(counts))
    found = [value for value, _, _ in numbers]
    if not 2 <= total <= MAX_STEPS:
        return _fail("outside_limit", f"首版每张步骤卡只支持 2 至 {MAX_STEPS} 步。", anchors)
    if len(found) != len(set(found)) or found != sorted(found) or any(not 1 <= value <= total for value in found):
        return _fail("conflicting_numbers", "原文编号有重复、次序相反或超出标明的步数，不能作为同一套步骤。", anchors)
    absent = [str(step) for step in range(1, total + 1) if step not in found]
    if absent:
        first = "、".join(absent)
        return _fail("missing_steps", f"原文标明共 {total} 步，但缺少编号 {first}；不补写。", anchors)
    title_display = IN_TITLE.sub("", title.text).strip()
    # NFKC can turn full-width brackets into ASCII; retain display text other
    # than separating a trailing printed count for the card heading.
    if title_display == title.text and inline is not None:
        title_display = re.sub(r"[（(]\s*共\s*[^）)]+[）)]\s*$", "", title.text).strip()
    card = Card(title_display or title.text, model.upper(), total, "docx_auto" if saw_auto else "typed")
    model_line = next(line for line in models if line < title.line)
    required_lines = (model_line, title.line, *(line for line, _ in declared))
    return Scan("complete", "", card, tuple(line for _, line, _ in numbers), tuple(required_lines))


def _checked_index(index, profile, expected_sha: str, raw: tuple[str, ...], wanted: set[int]) -> None:
    """Read the actual existing SQLite index, checking every anchor to its snapshot."""
    need(bool(wanted), "no_procedure_index_anchors")
    with closing(connect_readonly(existing_database(index))) as db:
        db.execute("BEGIN")
        verified_status(db, profile)
        doc = db.execute("SELECT digest, line_count FROM documents WHERE name=?", (NODE_NAME,)).fetchone()
        need(doc == (expected_sha, len(raw)), "procedure_index_snapshot_mismatch")
        coverage = set()
        for first, last, text, sha in db.execute(
            """SELECT first_line, last_line, body, digest FROM passages
               WHERE filename=? AND first_line<=? AND last_line>=? ORDER BY first_line""",
            (NODE_NAME, max(wanted), min(wanted)),
        ):
            need(type(first) is int and type(last) is int and 1 <= first <= last <= len(raw),
                 "invalid_procedure_index_span")
            checks = {i for i in wanted if first <= i <= last}
            if not checks:
                continue
            need(text == "\n".join(raw[first - 1:last]) and digest(text) == sha,
                 "procedure_index_text_mismatch")
            coverage.update(checks)
        need(coverage == wanted, "procedure_anchor_not_in_sqlite")


def _citation(reader, document, kind, parsed, raw, sha, line):
    original = raw[line-1]
    ref = (line,original,digest(original))
    if kind == "docx":
        return reader._verified_citation(
            {"file":NODE_NAME, "line_start":line, "line_end":line,
             "source_sha256":sha,"excerpt":original,"excerpt_sha256":ref[2]},parsed,document)
    if kind == "pdf":
        return PdfCitation(*ref,_span_for(document,line).number)
    return Citation(*ref)


def _related(reader, document, kind, parsed, raw, rows, sha, index, profile, query, shelf_key, incomplete):
    if incomplete:
        return ()
    topic, ask_codes = _query(query)
    model, models, problem = _models_for(rows,ask_codes)
    if not topic or problem or any(_codes(row.text)-{model} for row in rows if not row.opaque):
        return ()
    question = normalized(query)
    titles = [(row,*value) for row in rows if (value:=_heading(row,kind)) is not None]
    duplicates = {}
    for _,base,_ in titles:
        key = _key(base)
        duplicates[key] = duplicates.get(key,0)+1
    selected = []
    for row,base,_ in titles:
        key = _key(base)
        if (not key or len(key)>100 or duplicates[key]!=1 or BRANCH.search(normalized(base))
                or not any(line<row.line for line in models)):
            continue
        relation=heading_relation(question,base)
        if relation:
            selected.append((row,key,relation))
        if len(selected)==MAX_SECTION_CHOICES:
            break
    if not selected:
        return ()
    _checked_index(index,profile,sha,raw,{line for line in models} | {row.line for row,_,_ in selected})
    return tuple(SectionOption(
        "section:" + digest(canonical([*shelf_key,document.sha,query,row.line,raw[row.line-1]])),
        row.line,key,row.text.strip(),relation,_citation(reader,document,kind,parsed,raw,sha,row.line)
    ) for row,key,relation in selected)


def read_procedure(reader, document: Document, query: str, *,
                   shelf_key: tuple[str,int,str] | None = None,
                   choice: str | None = None) -> ProcedureResult:
    """Bind source/locator types to the existing reader's source-click checks."""
    incomplete = ""
    parsed = None
    if isinstance(document, DocxDocument):
        index, profile, parsed = reader._bound_docx(document)
        raw = parsed.index_lines
        rows = _word(parsed)
        kind, sha = "docx", document.index_sha
        if parsed.omitted:
            incomplete = "DOCX 有未读取的表格、图片或非正文内容，无法确认这是完整步骤；可查看已索引正文。"
    elif isinstance(document, PdfDocument):
        index, profile, lines = reader._bound_pdf(document)
        raw = tuple(lines)
        rows = tuple(Row(i, t) for i, t in enumerate(raw, 1))
        kind, sha = "pdf", document.index_sha
        if any(span.state != "indexed" for span in document.pages):
            incomplete = "PDF 有未读到文字的页面，无法确认步骤是否齐全；只显示可定位的文字原文。"
    else:
        index, profile, lines = reader._bound_snapshot(document)
        raw = tuple(lines)
        rows = _markdown(raw)
        kind, sha = "markdown", document.sha
        if any(row.opaque and row.text.lstrip().startswith("<") and
               not row.text.lstrip().startswith(("<!--", "-->")) for row in rows):
            incomplete = "Markdown 中有无法核对顺序的原始 HTML，无法确认步骤是否齐全。"

    scan = _analyze(rows, kind, query, incomplete)
    sections = (_related(reader,document,kind,parsed,raw,rows,sha,index,profile,query,shelf_key,incomplete)
                if scan.reason=="title_unclear" and shelf_key is not None else ())
    chosen=None
    if choice is not None:
        chosen=next((candidate for candidate in sections if candidate.token==choice),None)
        if chosen is None:
            return ProcedureResult("section_choice_stale","这个小节选择已失效。请在当前手册和问题下重新找操作步骤。")
        scan=_analyze(rows,kind,query,incomplete,chosen=chosen)
    elif sections:
        return ProcedureResult("related_sections","没找到完全一致的操作标题。可先选这份手册的相关小节，再核对是否有完整步骤。",
                               sections=sections)
    title = chosen.title if chosen else None
    if not scan.lines:
        return ProcedureResult(scan.reason,scan.message,selected_title=title)
    _checked_index(index, profile, sha, raw, set((*scan.lines, *scan.controls)))
    citations=[_citation(reader,document,kind,parsed,raw,sha,line) for line in scan.lines]
    nonce = uuid4().hex
    mode = ("procedure_word_numbered" if scan.card.numbering == "docx_auto" else "procedure_step") if scan.card else "procedure_context"
    reasons = (MatchReason(mode=mode),) * len(citations)
    turn_type = {"markdown": MatchedTurn, "docx": DocxTurn, "pdf": PdfTurn}[kind]
    turn = turn_type(document, query, nonce, tuple(citations), reasons)
    return ProcedureResult(scan.reason, scan.message, scan.card, turn, selected_title=title)
