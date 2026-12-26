"""Small, inspectable local wording fallbacks over the existing SQLite reader.

One recognized phrase may be replaced with a known alternate for lookup only.
The original query, original source bytes, quote and anchor stay unchanged.
This is not semantic validation, reasoning, or text generation.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import re
import unicodedata

from ask import reading_packet
from manual_english_bridge import unique_original
from wenju import need

# Deliberate wording equivalences, not general related keywords or translations.
# Never equate restart with factory reset, status light with power light, or
# connection failure with a password problem. Add new groups only with test data.
ALIAS_GROUPS = (
    ("无响应", "没反应", "没有反应", "无反应"),
    ("重新启动", "重启"),
    ("卡纸", "纸张卡住", "纸卡住"),
    ("无法连接", "连接失败", "连不上"),
    ("保修期限", "保修期"),
)
ALTERNATE_LIMIT = 3
GROUP_BY_PHRASE = {phrase: group for group in ALIAS_GROUPS for phrase in group}
PHRASES = re.compile("|".join(re.escape(phrase) for phrase in sorted(GROUP_BY_PHRASE, key=lambda s: (-len(s), s))))
# Outside a recognized phrase, these signal that swapping words may change intent.
GUARDS = re.compile(
    r"并不是|不等同|是不是|不一样|并没有|不应该|不要|不能|不允许|不需要|不想|不再|"
    r"有没有|而不是|而非|而是|区别|差别|对比|排除|除外|禁止|并非|不是|不会|没有|"
    r"还是|否则|无需|不|未|别"
)
REJECTING_PREFIX = re.compile(
    r"(?:并不是|并非|不是|不属于|不算|不会|从未|并未|未曾|未发生|未出现|没有出现|没有发生)"
    r"(?:出现|发生|处于|进入)?(?:真正的|持续的|所谓的|设备的|单纯的)?\s*$"
)
REJECTING_SUFFIX = re.compile(r"^\s*(?:未发生|尚未发生|从未发生|未出现|没有发生|没有出现)")
MODEL_ID = re.compile(r"(?<![a-z0-9])[a-z]{1,10}[-_]?\d{1,12}[a-z0-9]{0,6}(?![a-z0-9])")
MEASURE = re.compile(r"(?<![0-9])\d+(?:\.\d+)?\s*(?:毫秒|秒钟|秒|分钟|小时|摄氏度|度|℃|°c\b|v\b|%|次)")
BREAK = re.compile(r"[。？！?!；;，,\n]")
# Independent of alias terms. Only a few explicit operating states constrain
# ranking; do not infer a state from arbitrary actions or document meaning.
OPERATING_SCENARIOS = (
    ("待机", ("待机状态", "待机模式", "待机时", "待机中", "待机")),
    ("运行中", ("运行状态", "运行模式", "运行时", "运行中")),
    ("充电中", ("充电过程中", "正在充电", "充电中", "充电时")),
    ("开机后", ("开机完成后", "开机后", "启动完成后")),
    ("关机后", ("关机完成后", "关机后")),
    ("维护模式", ("维护模式",)),
    ("离线模式", ("离线状态", "离线模式", "离线时")),
    ("联机模式", ("联机状态", "联机模式", "联机时")),
)
MODE_KEYS = {phrase: mode for mode, phrases in OPERATING_SCENARIOS for phrase in phrases}
MODE_PHRASES = re.compile("|".join(re.escape(x) for x in sorted(MODE_KEYS, key=lambda x: (-len(x), x))))
MODE_NEGATION = re.compile(r"(?:不在|不处于|并未处于|未处于|未进入|不是|并非处于)\s*$")
MODE_TRANSITION = re.compile(r"(?:退出|离开|脱离|结束)\s*$")
MODE_AFTER_EXIT = re.compile(r"^\s*(?:之后|以后|结束后|后)")
FALLBACK_STATES = {"excerpts_available", "no_citable_excerpt", "execution_failed", "invalid_request"}


@dataclass(frozen=True)
class MatchReason:
    mode: str = "literal"
    query_phrase: str = ""
    source_phrase: str = ""
    matching_words: tuple[str, ...] = ()
    scenario_words: tuple[str, ...] = ()
    scenario_origin: str = ""
    model_origin: str = ""
    model_anchor_line: int | None = None
    bridge_labels: tuple[str,...] = ()

    @property
    def label(self) -> str:
        if self.mode == "procedure_step":
            return "步骤依据：按同一小节的原文编号摘录，未改写。"
        if self.mode == "procedure_word_numbered":
            return "步骤依据：编号来自 Word 自动列表；这一段正文未改写。"
        if self.mode == "procedure_context":
            return "这是所选小节的原文片段，不代表有一套完整步骤。"
        if self.mode == "bilingual_scoped":
            text="本机中英术语核对："+"、".join(self.bridge_labels)+"。原句没有翻译或补写。"
        elif self.mode == "alias":
            text = f"近义词命中：你写「{self.query_phrase}」，原文写「{self.source_phrase}」。只表示找到原文。"
        elif self.query_phrase:
            text = f"原词命中：原文包含「{self.query_phrase}」。"
        elif self.matching_words:
            text = "原词检索：原文命中字词 " + "、".join(f"「{word}」" for word in self.matching_words) + "。"
        else:
            text = "原词检索：本段包含与问题原词匹配的字词。"
        if self.scenario_words:
            text += f" 场景依据（{self.scenario_origin}）：" + "、".join(f"「{x}」" for x in self.scenario_words) + "。"
        if self.model_origin:
            text += f" 型号根据{self.model_origin}核对，摘录没有补写型号。"
        return text

    def packet(self) -> dict:
        return {"mode": self.mode, "query_phrase": self.query_phrase or None,
                "source_phrase": self.source_phrase or None, "matching_words": list(self.matching_words),
                "scenario_words": list(self.scenario_words), "scenario_origin": self.scenario_origin or None,
                "model_origin": self.model_origin or None,"model_anchor_line":self.model_anchor_line,
                "bridge_labels":list(self.bridge_labels),"label": self.label}


@dataclass(frozen=True)
class Selected:
    entry: dict
    reason: MatchReason


@dataclass(frozen=True)
class Lookup:
    state: str
    matches: tuple[Selected, ...] = ()
    weak: bool = False
    note: str = ""


def normalized(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _masked(text: str, phrases: list[re.Match]) -> str:
    chars = list(text)
    for hit in phrases:
        chars[hit.start():hit.end()] = " " * (hit.end() - hit.start())
    return "".join(chars)


def _scenarios(text: str) -> tuple[dict[str, str], set[str]]:
    present: dict[str, str] = {}
    denied: set[str] = set()
    for hit in MODE_PHRASES.finditer(text):
        phrase = hit.group()
        key = MODE_KEYS[phrase]
        left = BREAK.split(text[max(0, hit.start() - 16):hit.start()])[-1]
        right = text[hit.end():hit.end() + 8]
        exited = MODE_TRANSITION.search(left)
        if MODE_NEGATION.search(left) or (exited and MODE_AFTER_EXIT.match(right)):
            denied.add(key)
        elif not exited:
            present.setdefault(key, phrase)
    return present, denied


def _constraints(text: str) -> dict[str, tuple[str, ...]]:
    modes, _ = _scenarios(text)
    return {"model": tuple(dict.fromkeys(MODEL_ID.findall(text))),
            "measure": tuple(dict.fromkeys("".join(s.split()) for s in MEASURE.findall(text))),
            "scenario": tuple(modes)}


def _satisfies(excerpt: str, constraints: dict[str, tuple[str, ...]], headings: tuple[str, ...] = (),
               *, verified_model=False) -> tuple[tuple[str, ...], str] | None:
    available = _constraints(excerpt)
    if not all(set(constraints[key]) <= set(available[key]) for key in (("measure",) if verified_model else ("model", "measure"))):
        return None
    required = constraints["scenario"]
    if not required:
        return (), ""
    asked = set(required)
    line, blocked = _scenarios(excerpt)
    if asked & blocked:
        return None
    if line:
        # An explicitly different (or mixed) state in the same quote takes
        # precedence over a broader chapter heading.
        return (tuple(line[x] for x in required), "原文") if set(line) == asked else None
    # A closer heading naming a different mode takes precedence. Look up
    # only through genuine nesting when the immediate subheading is silent.
    for depth, heading in enumerate(reversed(headings)):
        title, not_title = _scenarios(normalized(heading))
        if title or not_title:
            if set(title) == asked and not asked & not_title:
                return tuple(title[x] for x in required), "所在标题" if depth == 0 else "上级标题"
            return None
    return None


def _occurrences(text: str, phrase: str, *, allow_rejected: bool) -> bool:
    for matched in PHRASES.finditer(text):
        if matched.group() != phrase:
            continue
        if allow_rejected:
            return True
        left = BREAK.split(text[max(0, matched.start() - 24):matched.start()])[-1]
        tail = text[matched.end():matched.end() + 16]
        if not REJECTING_PREFIX.search(left) and not REJECTING_SUFFIX.match(tail):
            return True
    return False


def _packet(index, profile, question, *, keep_line=None) -> dict:
    out = reading_packet(index, question, profile, keep_line=keep_line)
    need(out["state"] in FALLBACK_STATES and out["generated_answer"] is False and out["model_requests"] == 0,
         "invalid_local_lookup_result")
    return out


def _matching_words(entry: dict) -> tuple[str, ...]:
    words = {term.removeprefix("han1:").removeprefix("han2:")
             for term in entry["matched_terms"] if isinstance(term, str)}
    return tuple(sorted(words, key=lambda word: (-len(word), word))[:4])


def _with_model(reason, proof):
    return replace(reason,model_origin=proof.reason,model_anchor_line=proof.anchor_line) if proof and proof.reason else reason


def _any_literal(packet: dict, model_binding=None) -> Lookup:
    return Lookup(packet["state"], tuple(Selected(x, _with_model(MatchReason(matching_words=_matching_words(x)),
                                         model_binding(x) if model_binding else None)) for x in packet["citations"]),
                  bool(packet.get("weak_literal_match")))


def _anchored_entry(entry: dict, phrases: tuple[str, ...], reason_mode: str, typed: str,
                    constraints: dict[str, tuple[str, ...]], section_for_line: Callable[[int], tuple[str, ...]] | None,
                    guards=(), model_proof=None) -> Selected | None:
    exact = normalized(entry["excerpt"])
    headings = section_for_line(entry["line_start"]) if constraints["scenario"] and section_for_line else ()
    fit = _satisfies(exact, constraints, headings,verified_model=model_proof is not None)
    if fit is None:
        return None
    if guards:
        # Require explicit words outside the topic cue, not semantic support.
        context = _masked(exact, list(PHRASES.finditer(exact)))
        if not all(word in context for word in guards):
            return None
    phrase = next((x for x in phrases if _occurrences(exact, x, allow_rejected=bool(guards))), None)
    if not phrase:
        return None
    return Selected(entry, _with_model(MatchReason(reason_mode, typed or phrase, phrase, _matching_words(entry), *fit),model_proof))


def _probe(index, profile, query, phrases, reason_mode, typed, constraints, section_for_line, guards=(), permit=None,model_binding=None
           ) -> tuple[dict, tuple[Selected, ...]]:
    reason_cache = {}

    def choose(entry: dict) -> bool:
        if permit is not None and not permit(entry):
            return False
        key = (entry["file"], entry["line_start"], entry["excerpt_sha256"])
        if key not in reason_cache:
            selected = _anchored_entry(entry, phrases, reason_mode, typed, constraints, section_for_line, guards,
                                       model_binding(entry) if model_binding else None)
            reason_cache[key] = selected.reason if selected else None
        return reason_cache[key] is not None

    packet = _packet(index, profile, query, keep_line=choose)
    selected = []
    for entry in packet["citations"]:
        key = (entry["file"], entry["line_start"], entry["excerpt_sha256"])
        reason = reason_cache.get(key)
        need(reason is not None, "filtered_lookup_returned_unverified_quote")
        selected.append(Selected(entry, reason))
    return packet, tuple(selected)


def identifier_codes(text: str) -> frozenset[str]:
    """Only recognize the existing explicit ASCII code syntax, not arbitrary model names."""
    return frozenset(MODEL_ID.findall(normalized(text)))


def _read_literal_with_fallback(index, profile, original_query: str,
                       *, section_for_line: Callable[[int], tuple[str, ...]] | None = None,
                       require_same_ids: bool = False,
                       evidence_filter: Callable[[str], bool] | None = None,
                       model_context=None) -> Lookup:
    if not 1 <= len(original_query.strip()) <= 500:
        return _any_literal(_packet(index, profile, original_query))

    query = normalized(original_query)
    codes = identifier_codes(query) if require_same_ids else frozenset()
    bind=None
    if len(codes)==1 and model_context is not None:
        def bind(x):
            return model_context.binding(x['line_start'],x['excerpt'],codes)
    def qualifies(entry: dict) -> bool:
        line = entry["excerpt"]
        allow=(bind(entry) is not None) if bind else (not codes or identifier_codes(line)==codes)
        return allow and (evidence_filter is None or evidence_filter(line))
    permit=qualifies if codes or evidence_filter is not None else None
    # The chosen file and its verified structure resolve the model. It must not
    # independently rank an unrelated line as if it answered the topic.
    focus_words=MODEL_ID.sub(' ',query).strip() if bind else ''
    topic=focus_words if any(c.isalnum() for c in focus_words) else original_query
    if bind and topic==original_query and not any(c.isalnum() for c in focus_words):
        return _any_literal(_packet(index,profile,original_query,keep_line=lambda e:qualifies(e) and identifier_codes(e['excerpt'])==codes),bind)
    cues = list(PHRASES.finditer(query))
    if not cues:
        return _any_literal(_packet(index, profile, topic, keep_line=permit),bind)

    guard_words = tuple(dict.fromkeys(GUARDS.findall(_masked(query, cues))))
    exact_terms = tuple(dict.fromkeys(hit.group() for hit in cues))
    constraints = _constraints(query)
    restrained = bool(guard_words or len(exact_terms) != 1 or len(constraints["scenario"]) > 1)
    typed = exact_terms[0]
    original, exact = _probe(index, profile, topic, exact_terms, "literal",
                             "" if restrained else typed, constraints, section_for_line, guard_words, permit,bind)
    if original["state"] in ("invalid_request", "execution_failed"):
        return _any_literal(original)
    if restrained:
        why = ("问题包含否定、限制或比较，本轮没有替换近义词。" if guard_words
               else "问题包含多个使用场景，本轮没有替换近义词。" if len(constraints["scenario"]) > 1
               else "问题包含多个不同表述，本轮没有同时替换近义词。")
        return Lookup("excerpts_available" if exact else "no_citable_excerpt", exact,
                      bool(original.get("weak_literal_match")), why)
    if exact:
        return Lookup("excerpts_available", exact, bool(original.get("weak_literal_match")))

    # Whole-query ranking can favor a generic passage. Check the original cue
    # itself before considering a replacement, with the same hard constraints.
    focus = " ".join((typed, *(constraints["model"] if not bind else ()), *constraints["measure"]))
    if query.strip() != focus:
        concentrated, exact = _probe(index, profile, focus, (typed,), "literal", typed,
                                     constraints, section_for_line, permit=permit,model_binding=bind)
        if concentrated["state"] == "execution_failed":
            return _any_literal(concentrated)
        if exact:
            return Lookup("excerpts_available", exact, bool(concentrated.get("weak_literal_match")))

    group = GROUP_BY_PHRASE[typed]
    alternatives = tuple(x for x in group if x != typed)[:ALTERNATE_LIMIT]
    for alternative in alternatives:
        rewritten = PHRASES.sub(lambda m: alternative if m.group() == typed else m.group(), normalized(topic))
        packet, alternate = _probe(index, profile, rewritten, (alternative,), "alias", typed,
                                   constraints, section_for_line, permit=permit,model_binding=bind)
        if packet["state"] == "execution_failed":
            return _any_literal(packet)
        if alternate:
            return Lookup("excerpts_available", alternate, bool(packet.get("weak_literal_match")),
                          "原词未定位到相符片段，用本机词表补查。")

    if constraints["scenario"]:
        note = "没找到同时符合所问使用场景的原文，没有用其他状态的段落替代。"
    elif any(constraints.values()):
        note = "没找到同时满足型号或数值限定的原文，没有用相近条件替代。"
    else:
        note = "未找到包含原词或已知近义表达、且能定位的原句。"
    return Lookup("no_citable_excerpt", note=note)


def read_with_fallback(index, profile, original_query: str, *, section_for_line=None,
                       require_same_ids=False,evidence_filter=None,model_context=None,
                       english_bridge_lines=None) -> Lookup:
    plain=_read_literal_with_fallback(index,profile,original_query,
        section_for_line=section_for_line,require_same_ids=require_same_ids,
        evidence_filter=evidence_filter,model_context=model_context)
    if (english_bridge_lines is None or plain.state not in {"excerpts_available","no_citable_excerpt"}
            or (plain.state=="excerpts_available" and not plain.weak)):
        return plain
    text=normalized(original_query)
    codes=identifier_codes(text)
    if len(codes)>1:
        return plain
    if not codes and len({c for x in english_bridge_lines for c in identifier_codes(x)})>1:
        # A single file may contain multiple models; without a named selection
        # do not trust a bilingual fallback to choose one of those models.
        return plain
    query=MODEL_ID.sub(" ",text)
    def binding(line,quote):
        return model_context.binding(line,quote,codes) if model_context is not None and codes else None
    def check(line,quote):
        if codes and (binding(line,quote) is None if model_context is not None else identifier_codes(quote)!=codes):
            return False
        return evidence_filter is None or evidence_filter(quote)
    found=unique_original(english_bridge_lines,query,check)
    if found is None:
        return plain
    proof=_packet(index,profile," ".join(found.terms),keep_line=lambda row:
                 row["line_start"]==found.line and row["excerpt"]==found.quote and check(found.line,found.quote))
    if proof["state"]!="excerpts_available" or len(proof["citations"])!=1:
        return plain
    [entry]=proof["citations"]
    reason=MatchReason(mode="bilingual_scoped",matching_words=_matching_words(entry),bridge_labels=found.labels)
    reason=_with_model(reason,binding(found.line,found.quote))
    return Lookup("excerpts_available",(Selected(entry,reason),),False,
                  "仅在你明确选中的资料内，用本机术语表核对英文原文。")

