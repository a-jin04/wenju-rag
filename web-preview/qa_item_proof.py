"""Deterministic per-part anchors for bounded parameter lists and named outline relations."""
from __future__ import annotations

from collections import Counter
import re
import unicodedata

from qa_bound_proof import MAX_SPAN_LINES, ProofPlan, ProofRange, original_excerpt
from qa_markdown_context import _fenced, markdown_span

# A small term vocabulary for interpreting labels, not for predicting results.
# Any unrecognized condition is kept as missing, never silently dropped.
_CONCEPTS = {
    "maximum": ("最大", "最高", "maximum", "max"),
    "minimum": ("最小", "最低", "minimum", "min"),
    "connections": ("连接", "connections", "connection"),
    "keepalive": ("keep-alive", "keep alive", "keepalive", "保活"),
    "idle": ("空闲", "idle"),
    "expiry": ("过期", "expiry", "expiration"),
    "timeout": ("超时", "timeout", "time-out"),
    "delay": ("延迟", "delay"),
    "workers": ("工作线程", "工作进程", "workers", "worker"),
    "threads": ("线程", "threads", "thread"),
    "tasks": ("任务", "tasks", "task"),
    "requests": ("请求", "requests", "request"),
    "queue": ("队列", "queue"),
    "cache": ("缓存", "cache"),
    "capacity": ("容量", "capacity"),
    "buffer": ("缓冲区", "缓冲", "buffer", "buffers"),
    "batch": ("批次", "批", "batch"),
    "size": ("大小", "size"),
    "retry": ("重试", "retry", "retries"),
    "heartbeat": ("心跳", "heartbeat"),
    "interval": ("间隔", "周期", "interval", "period"),
    "limit": ("限制", "限额", "limit"),
}
_MODIFIERS = {"maximum", "minimum", "keepalive", "idle"}
_STOP_WORDS = {
    "的", "时间", "时长", "数量", "个数", "数", "参数", "配置项", "值", "默认", "是多少",
    "是什么", "多久", "多少", "请问", "是", "number", "numbers", "count", "counts",
    "time", "duration", "parameter", "parameters", "value", "values", "the", "default",
}
_TOKEN_MAP = {term: name for name, terms in _CONCEPTS.items() for term in terms}
_WORD_PATTERN = re.compile(
    "|".join(re.escape(x) if not x.isascii() else
             r"(?<![a-z0-9])" + re.escape(x) + r"(?![a-z0-9])"
             for x in sorted(set(_TOKEN_MAP) | _STOP_WORDS, key=lambda s: (-len(s), s))),
    re.I,
)
_STRUCTURED_NAME = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*"
_ID = re.compile(rf"^\s*\x60?(?P<term>{_STRUCTURED_NAME})\x60?\s*$")
_PARAM_LINE = re.compile(rf"^ {{0,3}}[-+*] +\x60(?P<key>{_STRUCTURED_NAME})\x60"
                         r"\s*[,：:—–-]\s*\S")
_DEFAULT_VALUE = re.compile(
    r"(?i)\bdefault(?:s)?\b(?:\s+to\s+|\s*[=:：]\s*|\s+)\x60?"
    r"(?:-?(?:[0-9]+(?:\.[0-9]+)?)|true|false|none|null|[\"'][A-Za-z0-9_-]{1,35}[\"'])"
    r"(?![a-z0-9_])|\b默认(?:值)?(?:为|是|[=:：])?\s*\x60?-?[0-9]+(?:\.[0-9]+)?(?![a-z0-9_])"
)
_DEFAULT_SCOPE = re.compile(r"(?:过去|旧版|此前|旧默认|其他版本|如果|除非|可能|不是|并非|(?i:\b(?:not|formerly|unless|previously|if)\b))")
_ZH_PARAMS = re.compile(
    r"^(?P<context>.*?)默认(?:的|值为)?(?P<parts>[^?？。\n]{3,175}?)"
    r"(?:的默认值)?(?:分别|各)(?:是|为|有)?(?:多少|什么|多久|几(?:个|秒|分钟)?)"
    r"\s*[?？。]?\s*$", re.I,
)
_EN_PARAMS = re.compile(
    r"^(?:what\s+are|show|list)\s+(?:the\s+)?(?:respective\s+)?default\s+"
    rf"(?:values?\s+(?:for|of)\s+)?(?P<parts>[^?？\n]{{3,175}}?)"
    rf"(?:\s+(?:in|on)\s+\x60?(?P<owner>{_STRUCTURED_NAME})\x60?)?"
    r"(?:\s+respectively)?\s*[?？]?\s*$", re.I,
)
_ZH_SEPARATOR = re.compile(r"、|，|,|以及|和|与|及")
_EN_SEPARATOR = re.compile(r"\s*,\s*(?:and\s+)?|\s+and\s+|\s*;\s*")
_CONTEXTS = {
    "连接池": ("connection pool", "连接池"),
    "工作队列": ("work queue", "worker queue", "工作队列"),
    "缓存": ("cache", "缓存"),
    "调度器": ("scheduler", "调度器"),
}
_REL_ZH = re.compile(
    r"^(?P<parts>.*?)\s*(?:这(?:几|三|两)个)?(?:之间)?(?:的)?"
    r"(?:是什么(?:继承|层级)?关系|有什么(?:继承|层级)关系|(?:继承|层级)关系(?:是|是什么|如何)?)"
    r"\s*[?？。]?\s*$"
)
_REL_EN = re.compile(r"^(?:what\s+is\s+|show\s+)?(?:the\s+)?(?:inheritance\s+|hierarchical\s+)?"
                     r"(?:relationship|hierarchy)\s+(?:between|among|of)\s+(?P<parts>[^?？\n]+)\s*[?？]?\s*$", re.I)
_TREE_ITEM = re.compile(rf"^(?P<indent> *)[-+*] +\x60?(?P<name>{_STRUCTURED_NAME})\x60?\s*$")
_NAME_DISCRIMINATOR = re.compile(r"[a-z][A-Z]|[A-Z]{2}[a-z]|[_\.]")


def _default_intent(question):
    m = _ZH_PARAMS.fullmatch(question) or _EN_PARAMS.fullmatch(question)
    if m is None:
        return None
    parts = tuple(x.strip() for x in (_ZH_SEPARATOR if "context" in m.groupdict() else _EN_SEPARATOR).split(m["parts"]) if x.strip())
    if not 2 <= len(parts) <= 3:
        return None
    context = m.groupdict().get("context") or ""
    owner=m.groupdict().get("owner")
    anchors=tuple(labels for k,labels in _CONTEXTS.items() if k in context)
    return parts, (*anchors, (owner,)) if owner else anchors


def _relation_intent(question):
    m = _REL_ZH.fullmatch(question) or _REL_EN.fullmatch(question)
    if not m:
        return None
    parts = tuple(x.strip() for x in (_ZH_SEPARATOR if _REL_ZH.fullmatch(question) else _EN_SEPARATOR).split(m["parts"]) if x.strip())
    if not 2 <= len(parts) <= 4:
        return None
    names = []
    for p in parts:
        match = _ID.fullmatch(p)
        if match is None or (not _NAME_DISCRIMINATOR.search(match["term"]) and not p.startswith(chr(96))):
            return None
        names.append((p, match["term"]))
    return tuple(names) if len({x[1] for x in names}) == len(parts) else None


def has_item_intent(question):
    return _default_intent(question) is not None or _relation_intent(question) is not None


def _terms(label):
    label = unicodedata.normalize("NFKC", label)
    label = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", label).casefold().replace("_", " ")
    concepts, seen = set(), []
    for match in _WORD_PATTERN.finditer(label):
        if (c := _TOKEN_MAP.get(match[0].casefold())) is not None:
            concepts.add(c)
        seen.extend(range(match.start(),match.end()))
    seen = set(seen)
    remnant = "".join(c for i,c in enumerate(label) if i not in seen)
    return concepts, re.sub(r"[\s\x60().\-]+", "", remnant)


def _below_scope(lines, pos, variants, fence):
    if not variants:
        return True
    # Parameter list may wrap naturally; look back only in the same subsection.
    lo=max(0,pos-16)
    snippets=[]
    for j in range(pos,lo-1,-1):
        if j in fence:
            break
        snippets.append(lines[j].casefold())
        if lines[j].lstrip().startswith("#"):
            break
    sample=" ".join(snippets)
    def present(v):
        needle=v.casefold()
        if not needle.isascii():
            return needle in sample
        return bool(re.search(r"(?<![a-z0-9_.])"+re.escape(needle)+r"(?![a-z0-9_.])", sample))
    return all(any(present(v) for v in terms) for terms in variants)


def _labeled_default(lines, pos, fence, context):
    if pos-1 in fence or not _below_scope(lines,pos-1,context,fence):
        return None
    p = _PARAM_LINE.match(lines[pos-1])
    if p is None:
        return None
    observed = markdown_span(lines, pos, max_lines=5, fenced_rows=fence)
    if observed and observed[0] != pos:
        return None
    _, last = observed or (pos,pos)
    span = ProofRange(pos,last,"parameter_item")
    raw = original_excerpt(lines,span)
    if raw is None or len(_DEFAULT_VALUE.findall(raw)) != 1 or _DEFAULT_SCOPE.search(raw):
        return None
    # If the next physical line is an unconsumed continuation, don't truncate.
    if observed and last-pos+1 == 5 and last < len(lines) and lines[last] and lines[last][0] == " ":
        return None
    return p["key"], span, raw


def _part_row(label, row):
    key, span, raw = row
    named = _ID.fullmatch(label)
    if named and (_NAME_DISCRIMINATOR.search(named["term"]) or label.startswith(chr(96))):
        return named["term"] == key
    requested, unknown = _terms(label)
    if not requested or unknown or requested <= _MODIFIERS:
        return False
    actual, residue = _terms(key.rsplit(".",1)[-1])
    if residue:
        return False
    if requested == actual:
        return True
    # An idle expiry may be named keepalive_expiry; demand 'idle' in this very
    # item's explanatory text, not in its heading or a different list item.
    if ("idle" in requested and "keepalive" not in requested and "keepalive" in actual
            and (requested - {"idle"}) == (actual - {"keepalive"})):
        return bool(re.search(r"\bidle\b|空闲", raw, re.I))
    return False


def _parts_status(found, missing):
    return ("已找到：" + ("、".join(found) or "无") + "。未能核对：" + "、".join(missing) +
            "。没有准备待发送问答；请先查原文或分开问。")

def _default_plan(lines, parsed):
    labels, context = parsed
    fence = _fenced(lines)
    rows = [row for i,line in enumerate(lines,1) if _PARAM_LINE.match(line) and
            (row := _labeled_default(lines,i,fence,context)) is not None]
    spans, found, missing = [], [], []
    for label in labels:
        possible = [r[1] for r in rows if _part_row(label,r)]
        if len(possible) == 1 and possible[0] not in spans:
            spans.append(possible[0]);found.append(label)
        else:
            missing.append(label)
    if missing:
        return ProofPlan((), _parts_status(found,missing))
    return ProofPlan(tuple(spans), "逐项核对到：" + "、".join(found) + "。每项出处单独列出。")


def _tree_candidates(rows, names):
    # A contiguous symbol-only Markdown outline. Offsets give real source lines.
    # Accept neither a flat list of names nor relations assembled across roots.
    counter = Counter(name for _,_,name in rows)
    if any(counter[name] != 1 for name in names):
        return None
    step = next((d for _,d,_ in rows if d>0),None)
    if not step or step>8:
        return None
    stack,matches={},[]
    for ln,depth,name in rows:
        if depth % step or (depth and depth-step not in stack):
            return None
        stack={k:v for k,v in stack.items() if k < depth}
        stack[depth] = ln
        if name in names:
            matches.append((ln,tuple(stack.values())))
    if len(matches) != len(names):
        return None
    shared=set.intersection(*(set(p) for _,p in matches))
    if not shared:
        return None
    first=max(shared)
    last=max(n for n,_ in matches)
    return ProofRange(first,last,"relation_tree") if first < last else None


def _relation_plan(lines, parsed):
    label_by_name = {name:label for label,name in parsed}
    needed = set(label_by_name)
    fence = _fenced(lines)
    block, candidates, encountered = [], [], set()
    for pos in range(1,len(lines)+2):
        m = None if pos > len(lines) or pos-1 in fence else _TREE_ITEM.fullmatch(lines[pos-1])
        if m:
            depth,name = len(m["indent"]),m["name"]
            if depth == 0 and block:
                if span := _tree_candidates(block,needed):
                    if original_excerpt(lines,span) is not None:
                        candidates.append(span)
                block=[]
            block.append((pos,depth,name))
            if name in needed:
                encountered.add(name)
        elif block:
            if span := _tree_candidates(block,needed):
                if original_excerpt(lines,span) is not None:
                    candidates.append(span)
            block=[]
    if len(candidates)==1:
        return ProofPlan(tuple(candidates), "已在同一缩进关系树核对：" + "、".join(label_by_name.values()) +
                         "。只提供这棵关系树，不用其他段落拼关系。")
    missing = [label for name,label in label_by_name.items() if name not in encountered]
    if missing:
        return ProofPlan((), _parts_status([label for name,label in label_by_name.items() if name in encountered],
                                           missing) + "名称同现本身也不能证明关系。")
    return ProofPlan((), "找到术语名称，但未能在一棵明确而唯一的关系树核对它们的关系。"
                        "没有准备待发送问答。")


def item_proof(lines, question):
    if parsed := _relation_intent(question):
        return _relation_plan(lines, parsed)
    if parsed := _default_intent(question):
        return _default_plan(lines, parsed)
    return None
