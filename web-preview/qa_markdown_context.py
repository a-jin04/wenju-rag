"""Bounded, exact Markdown source context for local answer preparation only."""
from __future__ import annotations

import re

FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
LIST = re.compile(r"^ {0,3}(?:[-+*]|\d{1,7}[.)])(?:[ \t]+|$)")
STOP = re.compile(r"^ {0,3}(?:#{1,6}(?:[ \t]+|$)|>|<|\||[=-]{3,}\s*$|\[[^\]]+\]:)")


def _fenced(lines):
    out=set()
    active=None
    for i,line in enumerate(lines):
        marker=FENCE.match(line)
        if active is not None:
            out.add(i)
            if marker and marker[1][0]==active[0] and len(marker[1])>=len(active) and not marker[2].strip():
                active=None
        elif marker:
            active=marker[1]
            out.add(i)
    return out


def blockable(line):
    return bool(line.strip()) and "\t" not in line and not line.startswith("    ") and not STOP.match(line)


def markdown_span(lines,focus,*,max_lines=5,fenced_rows=None):
    """Return the contiguous, bounded physical range for one ordinary source line.

    A list marker can start the range, but another item never extends one.
    A blank, heading, table, indented code, or fenced cell is a hard boundary.
    Nothing is joined across a document, heading, or code fence.
    """
    j=focus-1
    if not 0<=j<len(lines):
        return None
    fence=_fenced(lines) if fenced_rows is None else fenced_rows
    def allowed(i):
        return 0<=i<len(lines) and i not in fence and blockable(lines[i])
    if not allowed(j):
        return None
    low=high=j
    while high-low+1<max_lines and not LIST.match(lines[low]) and allowed(low-1):
        low-=1
    while high-low+1<max_lines and allowed(high+1) and not LIST.match(lines[high+1]):
        high+=1
    return None if low==high else (low+1,high+1)


# Structured spellings such as NO_PROXY, HTTPTransport, response.text and a
# literal keyword argument. Generic prose and vendor names are not "anchors".
WORD = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*")
ASSIGN = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]*)\s*=\s*(?:[0-9]|[A-Za-z_])")


def _structured(value):
    return ("_" in value or "." in value or
            bool(re.search(r"[a-z][A-Z]|[A-Z]{2,}[a-z]", value)))


def _spellings(name):
    last=name.rsplit(".",1)[-1]
    if last!=name and _structured(last):
        return (name.casefold(),last.casefold())
    return (name.casefold(),)


def _occurs(spellings, text):
    text=text.casefold()
    return any(re.search(r"(?<![a-z0-9_])"+re.escape(s)+r"(?![a-z0-9_])",text) for s in spellings)


def named_source_lines(lines,question):
    """Promote an exact named Markdown source, not a guess about its meaning.

    Ordinary prose can carry a distinctive old name directly. A fenced example
    gets linked to its immediate preceding prose only if the example contains
    at least two explicit names/arguments, and that prose repeats one. This does
    not go looking for a merely similar section or across blank paragraph breaks.
    """
    distinct=tuple(dict.fromkeys(_spellings(x) for x in WORD.findall(question) if _structured(x)))[:6]
    if not distinct:
        return ()
    other=tuple(dict.fromkeys((x.casefold(),) for x in ASSIGN.findall(question)))[:3]
    wanted=tuple(dict.fromkeys((*distinct,*other)))
    fence=_fenced(lines)
    candidates=[]
    for i,line in enumerate(lines):
        hits={index for index,s in enumerate(wanted) if _occurs(s,line)}
        named=any(index<len(distinct) for index in hits)
        if not named:
            continue
        if i not in fence and blockable(line):
            candidates.append((len(hits),1,i,(i+1,)))
        elif i in fence and len(hits)>=2 and not FENCE.match(line):
            opener=i
            while opener>0 and opener-i>-20 and (opener-1) in fence and not FENCE.match(lines[opener]):
                opener-=1
            if not FENCE.match(lines[opener]):
                continue
            before=opener-1
            if before>=0 and not lines[before].strip():
                before-=1
            if before<0 or before in fence or not blockable(lines[before]):
                continue
            context=markdown_span(lines,before+1,fenced_rows=fence)
            start,end=context or (before+1,before+1)
            shared=next((n for n in range(start,end+1)
                         if any(_occurs(wanted[a],lines[n-1]) for a in hits)),None)
            if shared is not None:
                candidates.append((len(hits),2,i,(shared,i+1)))
    if not candidates:
        return ()
    candidates.sort(key=lambda x:(-x[0],-x[1],x[2]))
    return candidates[0][3]


def single_exact_definition(lines,question,*,typed_codes=()):
    """Last resort for a clearly named identifier, never a similarly spelled one.

    Only after ordinary retrieval found no citable line. Return one verified
    prose block in the selected file, or none if multiple blocks could define
    it. No guessing about the relationship between several named identifiers.
    """
    if typed_codes or re.search(r"对比|分别|不是|而非|还是|(?:\bversus\b)|(?:\bvs\.?\b)",question,re.I):
        return ()
    names=tuple(dict.fromkeys(_spellings(x) for x in WORD.findall(question) if _structured(x)))
    if len(names)!=1:
        return ()
    fence=_fenced(lines)
    blocks={}
    for pos,line in enumerate(lines):
        if (pos in fence or not blockable(line) or not _occurs(names[0],line) or
                re.match(r"^\s*(?:import |from |>>>|[$] |[A-Za-z_]+\s*=)",line)):
            continue
        # A name repeated alone or as a list of names proves nothing.
        rest=line
        for spelling in names[0]:
            rest=re.sub(re.escape(spelling)," ",rest,flags=re.I)
        ordinary=re.findall(r"[A-Za-z]{2,}|[\u3400-\u9fff]{2,}",rest)
        if len(ordinary)<3 and sum(len(x) for x in ordinary)<9:
            continue
        span=markdown_span(lines,pos+1,fenced_rows=fence) or (pos+1,pos+1)
        blocks.setdefault(span,pos+1)
        if len(blocks)>1:
            return ()
    return tuple(blocks.values())
