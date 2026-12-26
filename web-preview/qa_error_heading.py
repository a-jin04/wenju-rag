"""Find an exact error heading, then bounded cause/action prose from that section."""
from __future__ import annotations

import re
import unicodedata

from qa_markdown_context import _fenced, blockable

HEAD = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
ERROR_CONTEXT = re.compile(r"报错|报警|故障|错误(?:代码|消息)?|提示|出现|弹出|显示|(?i:\berror\b|\breports?\b|\bshows?\b)")
WORDS_AFTER_ERROR = re.compile(r"(?i)^[\s\"'\x60:：『「《“‘]*(?P<words>[a-z][a-z0-9]+(?:[ \t]+[a-z][a-z0-9]+){2,6})")
ERROR_CODE = re.compile(r"(?i)(?<![a-z0-9_-])(?:err[-_]?\d{2,6}|e[-_]?\d{2,5})(?![a-z0-9_-])")
QUOTED = re.compile(r'[\x60"“「]([a-zA-Z][a-zA-Z0-9]+(?:\s+[a-zA-Z][a-zA-Z0-9]+){2,6})[\x60"”」]')
DISPUTED = re.compile(r"区别|对比|还是|而不是|或是|不要|并非|不支持|分别")
CAUSE = re.compile(r"(?i)\b(?:cause|because|due to|since|cannot|doesn.t support|does not support|"
                   r"can happen when|occurs when)\b|原因|由于|未连接|未插入|不供电|不支持")
ACTION = re.compile(r"(?i)^(?:[-*+]\s*)?(?:\*\*[a-z -]+\*\*[:：]\s*)?"
                    r"(?:change|check|set|allow|switch|turn|unplug|reconnect|replace|wait|use)\b|"
                    r"^(?:[-*+]\s*)?(?:检查|确认|改用|调整|重新连接|更换|等待|关闭|开启)")


def _norm(s):
    return " ".join(unicodedata.normalize("NFKC",s).casefold().split())


def _in_slug(slug,text):
    return re.search(r"(?<![a-z0-9_-])"+re.escape(slug)+r"(?![a-z0-9_-])",_norm(text)) is not None


def exact_error_section(lines,question,*,typed_codes=()):
    """One unambiguous heading in the already selected document, or none."""
    q=unicodedata.normalize("NFKC",question)
    if DISPUTED.search(q):
        return ()
    trigger=ERROR_CONTEXT.search(q)
    if trigger is None:
        return ()
    codes={x.casefold() for x in ERROR_CODE.findall(q)}
    if set(typed_codes)-codes:
        return ()  # Do not discard a device/model identifier to get a match.
    quotes={_norm(x) for x in QUOTED.findall(q)}
    phrase=WORDS_AFTER_ERROR.match(q[trigger.end():])
    if phrase and not quotes:
        quotes.add(_norm(phrase.group("words")))
    all_names=codes|quotes
    if len(all_names)!=1:
        return ()
    marker=next(iter(all_names))
    fenced=_fenced(lines)
    heads=[(i,m[2]) for i,text in enumerate(lines)
           if i not in fenced and (m:=HEAD.match(text))]
    matches=[(i,h) for i,h in heads if _in_slug(marker,h)]
    if len(matches)!=1:
        return ()
    start,_=matches[0]
    end=min([i for i,_ in heads if i>start]+[len(lines),start+33])
    found_cause=found_action=None
    for i in range(start+1,end):
        text=lines[i].strip()
        if i in fenced or not blockable(lines[i]) or not text:
            continue
        if found_cause is None and CAUSE.search(text):
            found_cause=i+1
        if found_action is None and ACTION.search(text):
            found_action=i+1
        if found_cause and found_action:
            break
    # A heading or repeated error alone is not evidence of a cause or remedy.
    return tuple(sorted({x for x in (found_cause,found_action) if x is not None}))
