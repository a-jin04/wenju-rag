"""Small offline bridge from a Chinese manual question to literal English evidence.

The question is not sent anywhere. A plan describes familiar concepts and
qualifiers, not an answer. An entire source line must fit all of them, and
there must be exactly one eligible original line in the selected document.
"""
from __future__ import annotations
from dataclasses import dataclass
import re, unicodedata

HAN=re.compile(r"[\u3400-\u9fff]")
QUERY_STOP=re.compile(
    r"比较|对比|区别|分别|分别是|同时|并且|并非|而不是|而非|排除|除非|另一个|另外一个|换成|记录以外|"
    r"是否都|哪个更|各自|或是|还是|先后顺序|至少|至多|大于|小于|不小于|不大于|"
    r"(?:\d+(?:\.\d+)?|[一二三四五六七八九十两百]+)\s*(?:秒|分钟|小时|天|度|℃|摄氏度|次|%)"
)
DURATION_ASK=re.compile(r"多久|多长(?:时间)?|多少(?:秒|分钟|小时|天|时间|时长)|几(?:秒|分钟|小时|天)")
MEANING_ASK=re.compile(r"什么意思|是何原因|怎么回事|代表什么|表示什么|说明什么|意味着什么|是什么情况|什么问题|原因是什么|哪儿出了问题|哪里出了问题")
NUMBER_WORD=r"zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred"
DURATION=re.compile(r"(?<![a-z0-9])(?:[0-9]+(?:\.[0-9]+)?|(?:"+NUMBER_WORD+r"))(?:[ -](?:"+NUMBER_WORD+r")){0,4}[ -]?(?:milliseconds?|seconds?|minutes?|hours?|days?|weeks?|ms|sec|min|hrs?)(?![a-z])")
MEANING=re.compile(r"\b(?:means?|indicat(?:e|es|ing)|denotes?|signals?)\b")
TEMP_VALUE=re.compile(r"(?<![0-9])-?[0-9]+(?:\.[0-9]+)?\s*(?:°\s*[cf]|degrees?\s+(?:celsius|fahrenheit)|celsius|fahrenheit)(?![a-z])")
QUALIFIED_EN=re.compile(r"\b(?:if|unless|except|only when|do not confuse|not to be confused|instead of|when enabled|optional setting)\b")
CLAUSE_SWITCH=re.compile(r";|\b(?:whereas|instead|versus|however|alternatively|otherwise)\b")
COLOR_GROUPS=(
  ("红色",("红色","红灯"),("red",)), ("绿色",("绿色","绿灯"),("green",)),
  ("琥珀色",("琥珀色","琥珀灯"),("amber",)), ("橙色",("橙色","橙灯"),("orange",)),
  ("蓝色",("蓝色","蓝灯"),("blue",)), ("白色",("白色","白灯"),("white",)),
  ("黄色",("黄色","黄灯"),("yellow",)), ("紫色",("紫色","紫灯"),("purple","violet")),
)
LIGHT_STATES=(
  ("闪烁",("闪烁","在闪","闪动","闪亮","闪一下","闪灯","闪动的"),
   ("blink","blinks","blinking","flash","flashes","flashing","pulse","pulses","pulsing")),
  ("常亮",("常亮","一直亮","持续亮","稳定亮","一直亮着"),
   ("steady","steadily lit","solid","solidly lit","continuously lit","remains lit","remains on")),
)
CONTROLS=(
 ("侧键",("侧面的按键","侧面的按钮","侧面按钮","侧面按键","侧键","侧钮","侧边按键"),("side key","side button","side switch","side rocker")),
 ("复位针",("复位针","重置针","复位销","重置销","复位孔","重置针孔"),("reset pin","reset pinhole")),
 ("复位键",("复位键","重置键","复位按钮","重置按钮"),("reset button","reset key")),
 ("卡扣",("锁扣","卡扣","闩锁","卡闩"),("latch","release latch")),
 ("拨杆",("拨杆","拨动杆","操作杆","手柄"),("lever","rocker")),
 ("电源键",("电源键","电源按钮","启动键","启动按钮"),("power key","power button","start button","start key")),
 ("按键",("按键","按钮"),("key","button","push button")),
)
GOALS=(
 ("配对",("配对","和主机连上","与主机连上","连接主机","与接收机连接"),("pair","pairing","pairs")),
 ("恢复出厂",("恢复出厂","出厂设置","出厂重置"),("factory reset","factory defaults","factory settings")),
 ("复位",("复位","重置"),("reset","resets")),
 ("校准",("校准","标定"),("calibration","calibrate","calibrates")),
)
@dataclass(frozen=True)
class Group:
    label:str
    terms:tuple[str,...]

@dataclass(frozen=True)
class Plan:
    family:str
    groups:tuple[Group,...]
    rejects:tuple[Group,...]=()

@dataclass(frozen=True)
class Hit:
    line:int
    quote:str
    terms:tuple[str,...]
    labels:tuple[str,...]

def norm(s):return unicodedata.normalize("NFKC",s).casefold()

def group(label,*en):return Group(label,tuple(en))

def selected(q,items,*,first_only=False):
    out=[]
    for label,zh,en in items:
        if any(x in q for x in zh):
            out.append(Group(label,en))
            if first_only:break
    return out

def other_than(items,picked):
    return tuple(Group(label,terms) for label,_,terms in items if label not in {x.label for x in picked})

def english_pattern(phrase):
    escaped=re.escape(phrase).replace(r"\ ",r"[\s-]+")
    return r"(?<![a-z0-9_])"+escaped+r"(?![a-z0-9_])"

def english_match(text,phrase):
    return bool(re.search(english_pattern(phrase),text))

def make_plan(chinese):
    q=norm(chinese)
    if (not HAN.search(q) or QUERY_STOP.search(q) or re.search(r"[a-z0-9]",q)
            or len(q)>230 or q.count("？")+q.count("?")>1):
        return None
    family=[]
    if MEANING_ASK.search(q) and re.search(r"灯|指示|在闪|常亮|持续亮|闪烁",q):
        color=selected(q,COLOR_GROUPS)
        mode=selected(q,LIGHT_STATES)
        if len(color)==1 and len(mode)==1 and not re.search(r"电源灯|电池灯|充电灯|网口灯|端口灯",q):
            family.append(Plan("indicator",tuple(color+mode),other_than(COLOR_GROUPS,color)+other_than(LIGHT_STATES,mode)))
    if DURATION_ASK.search(q):
        if re.search(r"离线(?:记录|日志|数据|历史)|(?:记录|日志|数据|历史).{0,6}离线",q) and re.search(r"保存|存储|留存|记录能|保留",q):
            family.append(Plan("retention",(group("离线","offline","off-line"),
                group("记录","record","records","log","logs","data","history","entries"),
                group("保留时长","retain","retains","retained","keep","kept","store","stores","stored","retention")),
                (group("在线状态","online",),)))
        if re.search(r"按住|长按|保持(?:按住|按下)|压住",q) and not re.search(r"顶部|顶端|背面|后侧|底部|前面|正面|右侧|左侧",q):
            c=selected(q,CONTROLS,first_only=True)
            g=selected(q,GOALS,first_only=True)
            if c and g:
                remains=tuple(x for x in other_than(CONTROLS,c) if x.label!="按键")
                extra=(group("默认","default","by default"),) if "默认" in q else ()
                family.append(Plan("hold",(c[0],g[0],group("按住","hold","held","holding","press and hold"),*extra),
                                   remains+(group("仅轻按","tap","press briefly","brief press"),)))
    if re.search(r"滤网|滤芯|过滤网|过滤器",q) and re.search(r"清洁|清洗|冲洗|水洗|清理|洗",q):
        if re.search(r"水|冲洗|水洗",q):
            qualifiers=[]
            rejects=[]
            if re.search(r"进气|进风",q):
                qualifiers.append(group("进气","intake","inlet"))
                rejects.append(group("排气","outlet","exhaust"))
            elif re.search(r"排气|出风",q):
                qualifiers.append(group("排气","outlet","exhaust"))
                rejects.append(group("进气","intake","inlet"))
            family.append(Plan("water_filter",(group("过滤件","filter","filter element","filter screen"),
                group("清洗","wash","washing","washed","rinse","rinsing","rinsed","clean","cleaning","cleaned"),
                group("用水","water"),*qualifiers),tuple(rejects)))
    if "温度" in q and re.search(r"多少|范围|可以在|推荐|建议",q):
        if re.search(r"存放|存储|储存|保管",q) and not re.search(r"运行|工作",q):
            family.append(Plan("temp",(group("储存","storage","storing","stored"),
                           group("温度","temperature"),),(group("工作","operating","operational"),)))
        elif re.search(r"运行|工作",q) and not re.search(r"存放|存储|储存|保管",q):
            family.append(Plan("temp",(group("工作","operating","operation","operational"),
                           group("温度","temperature"),),(group("储存","storage","stored"),)))
    if len(family)!=1 or re.search(r"与.{0,8}(?:什么|多少)|和.{0,8}(?:什么|多少)|以及|两种|两项",q):
        return None
    return family[0]

def accept(plan,row):
    t=norm(row.strip())
    if (not 8<=len(row)<=580 or len(row.encode("utf-8"))>700 or HAN.search(row) or "|" in row
        or row.lstrip().startswith(("\x60\x60\x60","~~~","#",">")) or row.startswith(("    ","\t"))
        or CLAUSE_SWITCH.search(t) or QUALIFIED_EN.search(t)
        or any(unicodedata.category(ch).startswith("C") for ch in row)):
        return None
    matches=[]
    for g in plan.groups:
        f=next((s for s in g.terms if english_match(t,s)),None)
        if f is None:return None
        matches.append(f)
    unclaimed=t
    # A precise required phrase such as 'side rocker' already accounts for
    # its broad constituent 'rocker'; another mention outside it is a conflict.
    for term in sorted(set(matches),key=len,reverse=True):
        unclaimed=re.sub(english_pattern(term),lambda m:' '*len(m.group()),unclaimed)
    if any(english_match(unclaimed,p) for g in plan.rejects for p in g.terms):
        return None
    if plan.family in {"retention","hold"} and len(DURATION.findall(t))!=1:
        return None
    if plan.family=="indicator":
        sense=MEANING.search(t)
        if not sense or not all(english_match(t[:sense.start()],m) for m in matches):
            return None
    if plan.family=="temp" and not TEMP_VALUE.search(t):
        return None
    return tuple(matches)

def unique_original(lines,query_without_model,permit):
    plan=make_plan(query_without_model)
    if plan is None:return None
    found=None
    fence=None
    for i,row in enumerate(lines,1):
        mark=re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$",row)
        if fence:
            if mark and mark[1][0]==fence[0] and len(mark[1])>=len(fence) and not mark[2].strip():fence=None
            continue
        if mark:
            fence=mark[1]
            continue
        m=accept(plan,row)
        if m is None or not permit(i,row):
            continue
        if found is not None:
            return None
        found=Hit(i,row,m,tuple(g.label for g in plan.groups))
    return found
