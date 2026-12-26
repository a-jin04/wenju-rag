"""Conservative model attribution using only the verified text of one selected document.

This module never changes an excerpt or supplies a topic match. File names are
not authority. A clear title or structurally bounded section can supply the
model only if its own region does not contain a conflicting identifier.
"""
from __future__ import annotations
from dataclasses import dataclass
import re

from term_lookup import identifier_codes, normalized

FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*$")
NOT_DECLARATION = re.compile(r"对比|比较|兼容|借用|替代|其他型号|其他机型|(?:\b(?:comparison|versus|vs|compatible|compatibility|other models|variants)\b)")
MANUAL_LABEL = re.compile(
    r"手册|指南|操作卡|维护卡|说明书|操作说明|维护说明|快速入门|技术规格|"
    r"\b(?:manual|quick\s+(?:guide|card|reference|start)|installation\s+guide|maintenance\s+(?:guide|card)|"
    r"user\s+guide|service\s+guide|field\s+guide|reference\s+guide|specification)\b"
)
MODEL_LABEL = r"(?:型号|机型|适用型号|model|device\s+model|product\s+model)"

@dataclass(frozen=True)
class Scope:
    line: int
    kind: str
    declared: str | None
    codes: frozenset[str]

@dataclass(frozen=True)
class Binding:
    kind: str
    anchor_line: int

    @property
    def reason(self):
        return {"title":"所选资料标题","section":"当前小节标题","page_title":"当前 PDF 页标题"}.get(self.kind,"")

def _declaration(title:str,kind:str)->tuple[frozenset[str],str|None]:
    s=normalized(title.strip())
    ids=identifier_codes(s)
    if len(ids)!=1 or not s or len(s)>110 or NOT_DECLARATION.search(s):
        return ids,None
    code=next(iter(ids))
    begin=re.escape(code)+r"(?![a-z0-9])"
    explicit=re.match(r"^"+MODEL_LABEL+r"\s*[:：#-]?\s*"+begin,s)
    front=re.match(r"^"+begin,s)
    if s==code or explicit or (front and (kind=="section" or MANUAL_LABEL.search(s))):
        return ids,code
    return ids,None

class ModelContext:
    def __init__(self,lines,headings,unsafe_lines=(),*,root_line=None,allow_global=True,regions=None):
        self.lines=tuple(lines)
        self.explicit=tuple(identifier_codes(x) for x in self.lines)
        self.unsafe=frozenset(unsafe_lines)
        self.root=None
        if root_line is not None:
            kind,title=headings[root_line][1:]
            ids,model=_declaration(title,"title")
            if model:
                self.root=Scope(root_line,"title",model,ids)
        allcodes=frozenset(c for i,line in enumerate(self.explicit,1) if i not in self.unsafe for c in line)
        self.global_consistent=bool(self.root and allow_global and allcodes==self.root.codes)
        active=[]
        by_line=[]
        dirty=set()
        last_region=object()
        for i,codes in enumerate(self.explicit,1):
            if regions is not None:
                region=regions.get(i)
                if region!=last_region:
                    active.clear()
                last_region=region
            if i in headings:
                level,kind,title=headings[i]
                if regions is None:
                    while active and active[-1][0]>=level:
                        active.pop()
                if i==root_line and self.root:
                    node=self.root
                else:
                    values,declared=_declaration(title,kind)
                    node=Scope(i,kind,declared,values) if values or NOT_DECLARATION.search(normalized(title)) else None
                if regions is not None:
                    active.clear()
                active.append((level,node))
            scope=next((node for _,node in reversed(active) if node is not None),None)
            if scope is None and self.global_consistent:
                scope=self.root
            if i not in self.unsafe and scope and scope.declared and codes-frozenset((scope.declared,)):
                dirty.add(scope.line)
            by_line.append(scope)
        self.by_line=tuple(by_line)
        self.contaminated=frozenset(dirty)

    def binding(self,line:int,quote:str,requested:frozenset[str])->Binding|None:
        if type(line) is not int or not 1<=line<=len(self.lines) or quote!=self.lines[line-1] or not requested:
            return None
        explicit=self.explicit[line-1]
        scope=self.by_line[line-1]
        if explicit:
            if explicit!=requested:
                return None
            # A statement explicitly about a different model belongs to neither
            # scope if a verified singleton heading contradicts it.
            if len(requested)==1 and scope and scope.declared and scope.declared not in requested:
                return None
            return Binding("sentence",line)
        if len(requested)!=1 or line in self.unsafe or scope is None or scope.declared not in requested:
            return None
        if scope.line in self.contaminated:
            return None
        if scope.kind=="title" and not self.global_consistent:
            return None
        return Binding(scope.kind,scope.line)

def markdown_model_context(lines):
    headings={}
    unsafe=set()
    fence,n="",0
    first=next((i for i,x in enumerate(lines,1) if x.strip()),None)
    for i,line in enumerate(lines,1):
        f=FENCE.match(line)
        if fence:
            unsafe.add(i)
            if f and f[1][0]==fence and len(f[1])>=n and not f[2].strip():
                fence,n="",0
            continue
        if f:
            fence,n=f[1][0],len(f[1])
            unsafe.add(i)
            continue
        h=HEADING.match(line)
        if h:
            depth=len(h[1])
            text=re.sub(r"[ \t]+#+[ \t]*$","",h[2]).strip()
            headings[i]=(depth,"section",text)
    root=first if first in headings and headings[first][0]==1 else None
    if root:
        _,_,text=headings[root]
        # If the very first H1 happens to be a single explicit model section
        # rather than a document title, allow it locally unless it declares
        # document identity in an established title form.
        if _declaration(text,"title")[1] is None:
            root=None
    return ModelContext(lines,headings,unsafe,root_line=root)

def docx_model_context(parsed):
    lines=parsed.index_lines
    headings={}
    first=next((i for i,x in enumerate(lines,1) if x.strip()),None)
    previous=None
    for i,p in enumerate(parsed.line_to_paragraph,1):
        if p.number!=previous and p.kind=="heading" and p.section_path:
            headings[i]=(len(p.section_path),"section",p.text)
        previous=p.number
    root=first if first and _declaration(lines[first-1],"title")[1] else None
    if root is not None:
        headings[root]=(0,"title",lines[root-1])
    return ModelContext(lines,headings,root_line=root)

def pdf_model_context(lines,pages):
    headings={}
    regions={}
    root=None
    for page in pages:
        if page.state!="indexed":
            continue
        for i in range(page.first,page.last+1):
            regions[i]=page.number
        line=lines[page.first-1]
        ids,declared=_declaration(line,"page_title")
        if declared:
            headings[page.first]=(0,"page_title",line)
            if page.number==1 and _declaration(line,"title")[1]:
                root=page.first
        elif ids or NOT_DECLARATION.search(normalized(line)):
            # A non-title page lead mentioning only the globally declared model
            # is harmless. A different or shared code must stop inheritance.
            root_code=_declaration(headings[root][2],"title")[1] if root else None
            if not root_code or ids!=frozenset((root_code,)) or NOT_DECLARATION.search(normalized(line)):
                headings[page.first]=(0,"page_title",line)
    return ModelContext(lines,headings,root_line=root,allow_global=all(x.state=="indexed" for x in pages),regions=regions)
