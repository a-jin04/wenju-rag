"""Small, literal feature guard for the local shelf; no answer or semantic inference."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

DASHES = str.maketrans({c: "-" for c in "‐‑‒–—−"})


def _latin(body: str) -> str:
    # ASCII word limits intentionally allow a Chinese neighbor, e.g. 支持App.
    return r"(?<![a-z0-9])(?:" + body + r")(?![a-z0-9])"


_FEATURES = tuple((label, re.compile(pattern)) for label,pattern in (
    ("蓝牙", "蓝牙|" + _latin(r"bluetooth")),
    ("Wi-Fi", _latin(r"wi[ -]?fi")),
    ("双面打印", r"双面(?:自动|手动)?打印|" + _latin(r"duplex[ -]+print(?:ing)?|two[ -]+sided[ -]+print(?:ing)?")),
    ("手机 App", r"手机应用|" + _latin(r"app")),
    ("远程操作", r"远程(?:开关|控制|操控|唤醒)"),
    ("USB-C", _latin(r"usb\s*[- ]?\s*c|type\s*[- ]\s*c")),
    ("USB-A", _latin(r"usb\s*[- ]?\s*a|type\s*[- ]\s*a")),
    ("USB", _latin(r"usb")),
    ("定时", r"定时"),
))


def _mentioned(text: str) -> frozenset[str]:
    text = unicodedata.normalize("NFKC", text).casefold().translate(DASHES)
    return frozenset(label for label,pattern in _FEATURES if pattern.search(text))


def requested_features(query: str) -> tuple[str, ...]:
    """Use only explicit written labels, not inferred features or product names."""
    found = _mentioned(query)
    if "USB-C" in found or "USB-A" in found:
        # A spelling USB-C naturally also matches the broad label USB. The
        # precise question must not become an ordinary unconstrained USB ask.
        found -= {"USB"}
    return tuple(label for label,_ in _FEATURES if label in found)


def original_mentions_features(line: str, required: tuple[str, ...]) -> bool:
    """Require all asked markers in one actual excerpt; never infer support."""
    return set(required) <= _mentioned(line)


def feature_note(features: tuple[str, ...]) -> str:
    if not features:
        return ""
    terms = "、".join(f"「{label}」" for label in features)
    return f" 只引用原句明确提到{terms}的内容；没找到这样的原句，不等于不支持。"



# Only a direct two-feature "supports X and Y?" question. No grammatical
# planning or general decomposition, and no merging across documents.
_JOIN = r"(?:以及|和|及|、)"
_PART = r"""[^?？,，;；、\n]{1,36}?"""
_TWO_FRONT = re.compile(
    rf"^(?P<subject>[^?？,，;；、\n]{{0,64}}?)\s*"
    rf"(?:是否\s*|能否\s*)?支持\s*(?P<a>{_PART})\s*{_JOIN}\s*"
    rf"(?P<b>{_PART})\s*(?:吗|么|呢)?[?？。]?$"
)
_TWO_TAIL = re.compile(
    rf"^(?P<a>{_PART})\s*{_JOIN}\s*(?P<b>{_PART})\s*(?:都\s*)?"
    rf"支持\s*(?:吗|么|呢)?[?？。]?$"
)


@dataclass(frozen=True)
class FeatureQuestion:
    label: str
    query: str


def _whole_feature(phrase: str) -> str | None:
    word = unicodedata.normalize("NFKC", phrase).casefold().translate(DASHES).strip()
    choices = tuple(label for label, pattern in _FEATURES if pattern.fullmatch(word))
    return choices[0] if len(choices)==1 else None


def split_feature_question(query: str) -> tuple[FeatureQuestion, ...]:
    normalized = unicodedata.normalize("NFKC", query).translate(DASHES).strip()
    match = _TWO_FRONT.fullmatch(normalized) or _TWO_TAIL.fullmatch(normalized)
    if match is None:
        return ()
    subject = (match.groupdict().get("subject") or "").strip()
    if (subject.endswith(("不", "并非", "未", "别")) or re.search(r"对比|而不是|不要|不用|不是|不要搜|哪些型号", subject)
            or requested_features(subject)):
        return ()
    words = (match.group("a").strip(), match.group("b").strip())
    first, second = map(_whole_feature, words)
    if first is None or second is None or first == second:
        return ()
    prefix = subject + " " if subject else ""
    return (FeatureQuestion(first, prefix + f"支持{words[0]}吗？"),
            FeatureQuestion(second, prefix + f"支持{words[1]}吗？"))
