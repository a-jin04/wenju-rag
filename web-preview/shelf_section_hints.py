"""Small, literal heading suggestions. These are not broader answer search."""
from __future__ import annotations

import re

# The user is looking for an operation. A troubleshooting, comparison, or
# specification question must not be turned into a different procedure.
_QUERY_BLOCK = re.compile(r"空白|失败|故障|卡纸|报错|异常|不支持|不要|不想|不能|反复|跳过|"
                          r"为什么|原因|区别|对比|参数|规格|原理|换墨盒|更换硒鼓|复印照片|"
                          r"怎么维修|不打印|不装纸|是否|能否|顺便|还想|分别(?:该|要)?怎么|再问")
_TITLE_BLOCK = re.compile(r"空白|失败|故障|卡纸|报错|异常|不支持|注意事项|警告|参数|规格|"
                          r"原理|错误代码|快速索引|常见问题|复盘|试纸样张|耗材清单|打印质量|另一个版本")
_GROUPS = tuple((label,re.compile(q),re.compile(h)) for label,q,h in (
    ("打印测试页或自检页",
     r"(?:测试页|自检页).{0,8}(?:怎么|如何|怎样|打印|试打|输出)|"
     r"(?:打印(?!机)|试打|输出|怎么打|如何打|怎样打).{0,10}(?:测试页|自检页)|^(?:测试页|自检页)[?？]?$",
     r"(?:打印|试打|输出|印出).{0,5}(?:测试页|自检页)|(?:测试页|自检页).{0,4}(?:打印|试打|输出)"),
    ("装纸或给纸盒加纸",
     r"装纸|加纸|放纸|装入(?:\S{0,2})纸|纸(?:张)?怎么放|纸盒(?:里)?怎么.{0,3}纸",
     r"装纸|加纸|放入(?:\S{0,2})纸|装入(?:\S{0,2})纸|装填纸张|纸张装载"),
    ("连接无线网络",
     r"(?:连|接入|设置|配置|配网).{0,6}(?:无线网络|wi[ -]?fi|无线网)|"
     r"(?:无线网络|wi[ -]?fi|无线网).{0,6}(?:连|接入|设置|配置|配网)",
     r"(?:连|接入|设置|配置|配网).{0,6}(?:无线网络|wi[ -]?fi|无线网)|"
     r"(?:无线网络|wi[ -]?fi|无线网).{0,6}(?:连|接入|设置|配置|配网)"),
    ("清洁进纸托盘",
     r"(?:清洁|清理|擦拭).{0,6}(?:纸盒|进纸托盘)|(?:纸盒|进纸托盘).{0,6}(?:清洁|清理|擦拭)",
     r"(?:清洁|清理|擦拭).{0,6}(?:纸盒|进纸托盘)|(?:纸盒|进纸托盘).{0,6}(?:清洁|清理|擦拭)"),
))


def heading_relation(question: str, title: str) -> str:
    """Match every recognized requested operation to a literal titled operation."""
    if _QUERY_BLOCK.search(question) or _TITLE_BLOCK.search(title):
        return ""
    related = [(label, head) for label, ask, head in _GROUPS if ask.search(question)]
    if not related or any(not head.search(title) for _,head in related):
        return ""
    return "小节标题写到：" + "、".join(label for label,_ in related)
