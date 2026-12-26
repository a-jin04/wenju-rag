"""Exact, bounded source spans for tightly specified questions, never code execution."""
from __future__ import annotations

import ast
from dataclasses import dataclass
import re
import unicodedata

from qa_markdown_context import FENCE

MAX_SPAN_LINES = 24
MAX_SPAN_BYTES = 700
MAX_FENCE_BYTES = 1600

@dataclass(frozen=True)
class ProofRange:
    first: int
    last: int
    kind: str

@dataclass(frozen=True)
class ProofPlan:
    spans: tuple[ProofRange, ...]
    message: str

    @property
    def ready(self):
        return bool(self.spans)

_KIND_LABELS = {"python_example": "同一段中的代码示例", "parameter_item": "单项参数原文",
                "relation_tree": "原文关系树"}

def range_label(span: ProofRange) -> str:
    kind = _KIND_LABELS[span.kind]
    if span.first == span.last:
        return f"第 {span.first} 行（{kind}）"
    return f"第 {span.first}–{span.last} 行（{kind}）"

def original_excerpt(lines, span: ProofRange):
    if (span.kind not in _KIND_LABELS or not 1 <= span.first <= span.last <= len(lines) or
            span.last - span.first + 1 > MAX_SPAN_LINES):
        return None
    source = lines[span.first-1:span.last]
    if not source[0].strip() or not source[-1].strip():
        return None
    if any(len(row) > 580 or any(unicodedata.category(c).startswith("C") or
                                unicodedata.category(c) in {"Zl", "Zp"} for c in row)
           for row in source):
        return None
    raw = "\n".join(source)
    return raw if len(raw.encode("utf-8")) <= MAX_SPAN_BYTES else None


_CUE = re.compile(r"\b(?:example|sample|snippet|code|show\s+how)\b|示例|例程|代码", re.I)
_AMBIGUOUS = re.compile(r"\b(?:without|rather\s+than|except|unless|only|instead|but|not|neither|either)\b|"
                        r"从不|不要|不允许|除了|仅限|除了|而不是|并非", re.I)
_FLAG = r"(?:[A-Za-z][\w/-]*?/[0-9]{1,3}|[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|\x60[A-Za-z][A-Za-z0-9_]+\x60)"
_TARGET = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*"
_ROLES = {
    "mounted": frozenset({"mount", "mounts", "mounted"}),
    "mapped": frozenset({"map", "mapping", "mappings"}),
    "configured": frozenset({"config", "configuration", "options", "settings"}),
    "registered": frozenset({"registration", "registry", "registrations", "handlers"}),
    "routed": frozenset({"route", "routes", "routing"}),
}
_ENABLED = r"enable|activate|turn\s+on"
_DISABLED = r"disable|deactivate|turn\s+off"
_BOUND_EXAMPLE = re.compile(
    rf"\b(?P<verb>{_ENABLED}|{_DISABLED})\s+(?P<flag>{_FLAG})\s+"
    rf"(?:for|on|in|with)\s+(?:an?\s+|the\s+)?(?P<role>{'|'.join(_ROLES)})\s+"
    rf"\x60?(?P<target>{_TARGET})\x60?(?P<suffix>.*?)$",
    re.I,
)

def code_intent(question):
    """Treat a narrow, explicit switch/object/binding grammar as an assertion."""
    if not _CUE.search(question):
        return None
    match = _BOUND_EXAMPLE.search(question)
    if not match:
        return None
    flag = match["flag"].strip(chr(96)).replace("/", "").casefold()
    if not re.fullmatch(r"[a-z][a-z0-9_]*", flag):
        return None
    return flag, match["target"].casefold(), match["role"].casefold(), (
        re.fullmatch(_ENABLED, match["verb"], re.I) is not None
    ), bool(_AMBIGUOUS.search(question) or not re.fullmatch(r"\s*[?.？]?\s*", match["suffix"]))


def _python_fences(lines):
    start, fence, header = 0, None, None
    for j, row in enumerate(lines):
        m = FENCE.match(row)
        if not m:
            continue
        if fence is None:
            start, fence, header = j + 1, m[1], m[2].strip().casefold()
            continue
        if (m[1][0], m[2].strip()) != (fence[0], "") or len(m[1]) < len(fence):
            continue
        if header in {"python", "python3", "py"} and 0 < j-start <= MAX_SPAN_LINES:
            first, last = start, j
            while first < last and not lines[first].strip():
                first += 1
            while last > first and not lines[last-1].strip():
                last -= 1
            if first < last:
                span = ProofRange(first+1, last, "python_example")
                raw = "\n".join(lines[first:last])
                if len(raw.encode("utf-8")) <= MAX_FENCE_BYTES and original_excerpt(lines, span):
                    yield span, raw
        fence, header = None, None


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted(node.value)
        return parent + "." + node.attr if parent else ""
    return ""


def _value_mark(value):
    if isinstance(value, ast.Constant) and type(value.value) is bool:
        return {value.value}
    return {None}


def _switches(node, flag, bindings, depth=0):
    """Read only literal values and known function arguments inside one binding."""
    if depth > 7:
        return {None}
    if isinstance(node, ast.Name):
        bound = bindings.get(node.id)
        return _switches(bound[0], flag, bound[1], depth+1) if bound is not None else {None}
    if isinstance(node, ast.Call):
        if not _dotted(node.func) or any(k.arg is None for k in node.keywords):
            return {None}
        occurrences = [k.value for k in node.keywords if k.arg.casefold() == flag]
        return _value_mark(occurrences[0]) if len(occurrences) == 1 else ({None} if occurrences else set())
    if isinstance(node, ast.Dict):
        keys = [k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
        if len(keys) != len(node.keys) or len(set(keys)) != len(keys):
            return {None}
        signs = set()
        for key, value in zip(keys, node.values):
            signs.update(_value_mark(value) if key.casefold() == flag else
                         _switches(value, flag, bindings, depth+1))
        return signs
    if isinstance(node, (ast.Tuple, ast.List)):
        return {v for x in node.elts for v in _switches(x, flag, bindings, depth+1)}
    return set() if isinstance(node, ast.Constant) else {None}


def _linked_example(raw, flag, target, role, desired):
    """Do not join independent lines, definitions, sections or files."""
    try:
        statements = ast.parse(raw, mode="exec").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    bindings = {}
    hits = []
    for stmt in statements:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            # Do not infer aliases or execute imports.
            continue
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            dest, value = stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            dest, value = stmt.target.id, stmt.value
        elif isinstance(stmt, ast.Expr):
            if isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                continue
            dest, value = None, stmt.value
        else:
            # Unmodelled rewriting, execution or control flow: not a supported example.
            return False
        if isinstance(value, ast.Call):
            name = _dotted(value.func).casefold()
            matches = name == target or ("." not in target and name.rsplit(".",1)[-1] == target)
            if matches:
                bind_values = [k.value for k in value.keywords if k.arg in _ROLES[role]]
                if len(bind_values) != 1 or any(k.arg is None for k in value.keywords):
                    hits.append({None})
                else:
                    hits.append(_switches(bind_values[0], flag, bindings))
            elif dest is None:
                # Avoid treating a potentially mutating statement as harmless.
                return False
        elif dest is None:
            return False
        if dest is not None:
            if dest in bindings:
                return False
            bindings[dest] = (value, bindings.copy())
    return len(hits) == 1 and hits[0] == {desired}


def code_proof(lines, question):
    intent = code_intent(question)
    if intent is None:
        return None
    flag, target, role, desired, ambiguous = intent
    spans = () if ambiguous else tuple(span for span, raw in _python_fences(lines)
                                       if _linked_example(raw, flag, target, role, desired))
    if len(spans) != 1:
        return ProofPlan((), "没找到一段同时满足开关、对象和挂接条件的可核对代码。"
                              "未准备问答；可以继续用「找原文」核对。")
    return ProofPlan(spans, "已在同一代码段核对开关和实际挂接的对象。")
