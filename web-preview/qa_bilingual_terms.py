"""A small audited bilingual terminology bridge, not a translator or embeddings."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

from qa_markdown_context import FENCE, STOP, _fenced, markdown_span

# Domain-generic operating and software terms only. No question IDs,
# file names, expected answers, prices or numeric answers are stored here.
TERMS=(
    ("默认",("默认",),("by default","default","defaults"),False),
    ("只读",("只读",),("read-only","read only"),False),
    ("网络不活动",("网络不活动","网络空闲无活动"),("network inactivity","lack of network activity"),True),
    ("证书包",("证书包","CA证书包"),("ca bundle","certificate bundle","certificate authority bundle"),True),
    ("连接池",("连接池",),("connection pool",),True),
    ("空闲超时",("空闲超时",),("idle timeout",),True),
    ("超时",("超时",),("timeout","timed out"),True),
    ("待机",("待机",),("standby",),True),
    ("清洁周期",("清洁周期","清洗周期"),("cleaning interval","cleaning schedule"),True),
    ("冷却时间",("冷却时间","冷却时长"),("cooldown period","cooldown duration","cooling time"),True),
    ("校准",("校准",),("calibration","calibrate"),True),
    ("进纸盒",("进纸盒","进纸托盘"),("paper tray","feed tray","input tray"),True),
    ("出纸盒",("出纸盒","出纸托盘"),("output tray","output bin"),True),
    ("状态灯",("状态灯","状态指示灯"),("status light","status led","status indicator"),True),
)
_REASON_GUARD=re.compile(r"分别|对比|比较|区别|而不是|而非|还是|并非|不是|不支持|不需要|不允许|禁止|没有|排除|至少|至多|大于|小于|改成|改为|清除|重设|取消|禁用|开启|关闭|退出|清空|删除|或者|并且|同时")
_HAN=re.compile(r"[\u3400-\u9fff]")
_NUMBER_LIMIT=re.compile(r"\d+(?:\.\d+)?\s*(?:秒|毫秒|分钟|小时|摄氏度|次|%)")


@dataclass(frozen=True)
class Bridge:
    labels: tuple[str, ...]
    seed_lines: tuple[int, ...]


def _exact_en(fragment,phrase):
    return bool(re.search(r"(?<![a-z0-9_])"+re.escape(phrase)+r"(?![a-z0-9_])",fragment))


def find_bridge(lines, question, *, required_codes=()):
    """Use only a same-block exact co-occurrence of all recognized concepts.

    The stricter branch is intentionally absent for comparative, negative,
    numeric-constraint, or unsupported wording; normal search remains available.
    """
    q=unicodedata.normalize("NFKC",question).casefold()
    if not _HAN.search(q) or _REASON_GUARD.search(q) or _NUMBER_LIMIT.search(q):
        return None
    present=[]
    for label,zh,en,topic in TERMS:
        if any(word.casefold() in q for word in zh):
            present.append((label,en,topic))
    if any(x[0]=="空闲超时" for x in present):
        present=[x for x in present if x[0]!="超时"]
    if not 2<=len(present)<=4 or not any(x[2] for x in present):
        return None
    codes=tuple(x.casefold() for x in required_codes)
    candidates=[]
    seen=set()
    fence=_fenced(lines)
    for i,row in enumerate(lines,1):
        # Any candidate must first contain one known English term. This also
        # avoids scanning contiguous spans for completely unrelated lines.
        lowered=unicodedata.normalize("NFKC",row).casefold()
        if not any(_exact_en(lowered,p) for _,several,_ in present for p in several):
            continue
        if i-1 in fence or not row.strip() or STOP.match(row) or FENCE.match(row) or row.startswith(("    ","\t")):
            continue
        span=markdown_span(lines,i,fenced_rows=fence)
        first,last=span or (i,i)
        originals=lines[first-1:last]
        if len("\\n".join(originals).encode("utf-8"))>700 or any(
                unicodedata.category(ch).startswith("C") for row in originals for ch in row):
            continue
        block=unicodedata.normalize("NFKC"," ".join(originals)).casefold()
        if (first,last) in seen or not all(any(_exact_en(block,p) for p in several) for _,several,_ in present):
            continue
        if any(not _exact_en(block,code) for code in codes):
            continue
        seen.add((first,last))
        candidates.append(i)
        if len(candidates)>2:
            # Don't choose arbitrarily among a long list of possible sections.
            return None
    return Bridge(tuple(x[0] for x in present),tuple(candidates)) if candidates else None
