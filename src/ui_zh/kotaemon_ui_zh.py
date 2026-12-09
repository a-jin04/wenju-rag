"""Display-only Chinese adaptation for the fixed Kotaemon image.

Loaded by ``src/runtime_guard/sitecustomize.py`` when ``RAG_UI_ZH=1``.
The module patches Gradio component *display* attributes just before the app
launches, and wraps two evidence-rendering helpers.

It never changes setting keys, option values, event handlers, component ids,
prompts, citation markers, model names, file names, or evidence/document text.
Every rewrite is an explicit exact-match lookup; no global string replacement or
DOM translation is performed.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
from pathlib import Path

EXPECTED_GRADIO = "4.39.0"
EXPECTED_RENDER_SHA256 = (
    "b8ff58b95f0e8e10787c17290b739418a1235f6c8257d43b9abb024b8bfdc2f2"
)

_installed = False

# Component labels (checkboxes, accordions, tabs, dropdowns, settings).
LABEL_MAP = {
    # Top-level navigation
    "Chat": "聊天",
    "Files": "文件",
    "Settings": "设置",
    "Help": "帮助",
    "Resources": "资源",
    # Chat / conversation management
    "Chat sessions": "聊天会话",
    "File Collection": "文档库",
    "GraphRAG Collection": "GraphRAG 文档库",
    "LightRAG Collection": "LightRAG 文档库",
    "Index Collections": "索引集合",
    "LLMs": "语言模型",
    "Embeddings": "向量模型",
    "Rerankings": "重排模型",
    "MCP Servers": "MCP 服务",
    "Suggest chat": "智能建议",
    "Share this conversation": "共享此对话",
    "(Enter) to save": "按回车保存",
    "Chat Suggestion": "对话建议",
    "Quick Upload": "快速上传",
    "Feedback": "反馈",
    "Correctness:": "正确性：",
    "Other issue:": "其他问题：",
    "Chat settings": "聊天设置",
    "Information panel": "信息面板",
    "Mindmap (on)": "思维导图（开）",
    "Mindmap (off)": "思维导图（关）",
    # File collection / upload
    "Directory upload": "目录上传",
    "Advanced indexing options": "高级索引选项",
    "Force reindex file": "强制重新索引文件",
    "Upload Files": "上传文件",
    "Use Web Links": "使用网页链接",
    "Input web URLs": "输入网页 URL",
    "Upload result": "上传结果",
    "Upload info": "上传信息",
    "Filter by name:": "按名称筛选：",
    "Chunk type": "分块类型",
    "Advance options": "高级选项",
    "Download": "下载",
    "Download all files": "下载全部文件",
    "Groups": "分组",
    "Group name": "分组名称",
    "Attached files": "关联文件",
    # Settings: retrieval / reasoning
    "General": "通用",
    "Retrieval settings": "检索设置",
    "Reasoning settings": "推理设置",
    "File loader": "文件加载器",
    "LLM for relevant scoring": "相关性评分 LLM",
    "Number of document chunks to retrieve": "检索分块数量",
    "Retrieval mode": "检索模式",
    "Prioritize table": "优先表格",
    "Use MMR": "使用 MMR",
    "Use reranking": "使用重排序",
    "Use LLM relevant scoring": "使用 LLM 相关性评分",
    "Search type": "搜索类型",
    "Language": "回答语言（不切换界面）",
    "Max context length (LLM)": "最大上下文长度（LLM）",
    "Reasoning options": "推理选项",
    "Language model": "语言模型",
    "Citation style": "引用样式",
    "Create Mindmap": "生成思维导图",
    "Create Embeddings Visualization": "生成嵌入可视化",
    "Use Multimodal Input": "使用多模态输入",
    "System Prompt": "系统提示词",
    "QA Prompt (contains {context}, {question}, {lang})": (
        "问答提示词（含 {context}、{question}、{lang}）"
    ),
    "Number of interactions to include": "包含的历史交互数",
    "Maximum message length for context rewriting": "上下文改写最大消息长度",
    "Decompose Prompt": "分解提示词",
    "Tools for knowledge retrieval": "知识检索工具",
    "Maximum number of iterations the LLM can go through": "LLM 最大迭代次数",
    "QA Prompt": "问答提示词",
    "Language model for Planner": "规划器语言模型",
    "Language model for Solver": "求解器语言模型",
    "Highlight Citation": "高亮引用",
    "Planner Prompt": "规划器提示词",
    "Solver Prompt": "求解器提示词",
}

# Static Markdown / HTML display values.
VALUE_MAP = {
    "## Conversations": "## 会话",
    "## Upload Progress": "## 上传进度",
    "(separated by new line)": "（每行一个）",
    "### Reasoning-specific settings": "### 推理专用设置",
    "This will send the current chat and the user settings to help with investigation": (
        "将发送当前对话与用户设置，用于问题排查"
    ),
    "Reasoning method": "推理方式",
    "Model": "模型",
    "Language": "回答语言",
    "Logs": "日志",
    "Selected file: (please select above)": "已选文件：（请在上方选择）",
}

# Text-only buttons (display text; the click handlers are untouched).
BUTTON_MAP = {
    "Delete": "删除",
    "Cancel": "取消",
    "Report": "提交反馈",
    "Upload and Index": "上传并索引",
    "Clear Upload Info and Close": "清除上传信息并关闭",
    "Go to Chat": "前往聊天",
    "Close": "关闭",
    "Delete all files": "删除全部文件",
    "Confirm delete": "确认删除",
    "Confirm Delete": "确认删除",
    "Add": "添加",
    "Save": "保存",
    "Save & Close": "保存并关闭",
    "Test": "测试",
}

PLACEHOLDER_MAP = {
    "Browse conversation": "选择历史会话",
    "Conversation name": "会话名称",
    "Or paste URLs": "或粘贴网址",
    "Type a message, use @WebSearch, or tag a file with @filename": (
        "输入消息；可用 @WebSearch 搜索网页，或用 @文件名 指定文件"
    ),
    "This is the beginning of a new conversation.\n"
    "Start by uploading a file or a web URL. "
    "Visit Files tab for more options (e.g: GraphRAG).": (
        "这是一段新对话的开始。\n"
        "先上传文件或输入网页 URL；更多选项见“文件”页（例如 GraphRAG）。"
    ),
    "More detail (e.g. how wrong is it, what is the correct answer, etc...)": (
        "补充说明（例如错在哪里、正确答案是什么等）"
    ),
    "Directory path...": "目录路径…",
    "Group name": "分组名称",
}

INFO_MAP = {
    "(1) Case-insensitive. (2) Search with empty string to show all files.": (
        "（1）不区分大小写。（2）留空可显示全部文件。"
    ),
}

# Choice display labels only; the underlying values are never modified.
MODE_CHOICES = {
    "Search All": "搜索全部",
    "Search In File(s)": "在所选文件中搜索",
}
CITATION_CHOICES = {
    "citation: highlight": "引用：高亮",
    "citation: inline": "引用：行内",
    "no citation": "无引用",
}
REASONING_CHOICES = {
    "simple": "简单问答",
    "complex": "复杂问答",
    "ReAct": "ReAct 智能体",
    "ReWOO": "ReWOO 智能体",
}
CHUNK_CHOICES = {
    "all": "全部",
    "text": "文本",
    "table": "表格",
    "image": "图片",
    "thumbnail": "缩略图",
}
RETRIEVAL_CHOICES = {
    "vector": "向量检索",
    "text": "全文检索",
    "hybrid": "混合检索",
}
LANGUAGE_CHOICES = {
    "English": "英语",
    "Chinese": "中文",
    "Japanese": "日语",
    "Korean": "韩语",
    "French": "法语",
    "German": "德语",
    "Spanish": "西班牙语",
    "Russian": "俄语",
}

# Static fragments in the evidence panel header / score block. Document text is
# never touched: only the HTML before </summary> and before the evidence-content
# div is rewritten.
EVIDENCE_FRAGMENTS = (
    ("&emsp;Relevance score", "&emsp;相关性得分"),
    ("Vectorstore score:", "向量库得分："),
    ("LLM relevant score:", "LLM 相关性得分："),
    ("Reranking score:", "重排得分："),
    ("(full-text search)", "（全文检索）"),
    (" [score:", " [得分:"),
    ("Text from ", "文本："),
    ("Table from ", "表格："),
    ("Image from ", "图片："),
    ("Thumbnail from ", "缩略图："),
    ("[Preview]", "[预览]"),
)


def _log(message: dict) -> None:
    path = Path(os.environ.get("RAG_UI_ZH_LOG", "/probe/runtime/ui_zh_log.txt"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(message, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass


def _pairs(choices):
    pairs = []
    for item in choices:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            pairs.append((str(item[0]), item[1]))
        else:
            pairs.append((str(item), item))
    return pairs


def _mapped_choices(original_label, pairs):
    labels = {label for label, _ in pairs}
    values = {str(value) for _, value in pairs}
    mapping = None
    if {"all", "select"} <= values and labels & set(MODE_CHOICES):
        mapping = MODE_CHOICES
    elif {"highlight", "inline", "off"} <= values:
        mapping = CITATION_CHOICES
    elif {"simple", "complex", "ReAct", "ReWOO"} <= values:
        mapping = REASONING_CHOICES
    elif {"all", "text", "table", "image", "thumbnail"} <= values:
        mapping = CHUNK_CHOICES
    elif original_label == "Retrieval mode" and {"vector", "text", "hybrid"} <= values:
        mapping = RETRIEVAL_CHOICES
    elif (
        len(values) > 10
        and {"en", "zh"} <= values
        and ({"English", "Chinese"} & labels)
    ):
        mapping = LANGUAGE_CHOICES
    if mapping is None:
        mapping = {label: label for label, _ in pairs}
        mapping["(default)"] = "（默认）"
    changed = 0
    result = []
    for label, value in pairs:
        new_label = mapping.get(label, "（默认）" if label == "(default)" else label)
        if new_label != label:
            changed += 1
        result.append((new_label, value))
    return result, changed


def _translate_evidence_html(html: str) -> str:
    if "</summary>" not in html:
        return html
    head, sep, rest = html.partition("</summary>")
    body, sep2, tail = rest.partition("<div class='evidence-content'>")

    for old, new in EVIDENCE_FRAGMENTS:
        head = head.replace(old, new)
    head = re.sub(r"\[Page (\d+)\]", r"[第 \1 页]", head)
    if not sep2:
        # No evidence-content wrapper: leave the document body untouched.
        return head + sep + rest
    for old, new in EVIDENCE_FRAGMENTS:
        body = body.replace(old, new)
    return head + sep + body + sep2 + tail


def _patch_render() -> tuple[bool, str]:
    try:
        import ktem.utils.render as render
    except Exception as exc:  # module import failure is reported, not fatal
        return False, f"import failed: {type(exc).__name__}: {exc}"

    try:
        source_file = inspect.getfile(render)
        digest = hashlib.sha256(Path(source_file).read_bytes()).hexdigest()
        if digest != EXPECTED_RENDER_SHA256:
            return False, f"render.py sha256 mismatch: {digest}"
    except Exception as exc:
        return False, f"hash check failed: {type(exc).__name__}: {exc}"

    Render = render.Render
    expected_tokens = {
        "collapsible_with_header": ("Render.collapsible(", "Render.preview("),
        "collapsible_with_header_score": ("Relevance score", "evidence-content"),
    }
    for name, tokens in expected_tokens.items():
        original = getattr(Render, name)
        try:
            source = inspect.getsource(original)
        except Exception as exc:
            return False, f"source check failed for {name}: {exc}"
        if not all(token in source for token in tokens):
            return False, f"unexpected source for {name}; skipped"

        def wrapper(*args, _original=original, **kwargs):
            return _translate_evidence_html(_original(*args, **kwargs))

        setattr(Render, name, staticmethod(wrapper))
    return True, "ok"


def _apply_blocks(blocks) -> dict:
    counts = {"label": 0, "value": 0, "placeholder": 0, "info": 0, "choices": 0}
    for component in list(getattr(blocks, "blocks", {}).values()):
        type_name = type(component).__name__
        original_label = getattr(component, "label", None)

        choices = getattr(component, "choices", None)
        if choices:
            pairs = _pairs(choices)
            mapped, changed = _mapped_choices(original_label, pairs)
            if changed:
                component.choices = mapped
                counts["choices"] += changed

        if isinstance(original_label, str):
            new_label = LABEL_MAP.get(original_label)
            if new_label is not None:
                component.label = new_label
                counts["label"] += 1

        value = getattr(component, "value", None)
        if isinstance(value, str):
            if type_name == "Button":
                new_value = BUTTON_MAP.get(value)
            elif type_name in ("Markdown", "HTML"):
                new_value = VALUE_MAP.get(value)
            else:
                new_value = None
            if new_value is not None:
                component.value = new_value
                counts["value"] += 1

        placeholder = getattr(component, "placeholder", None)
        if isinstance(placeholder, str):
            new_placeholder = PLACEHOLDER_MAP.get(placeholder)
            if new_placeholder is not None:
                component.placeholder = new_placeholder
                counts["placeholder"] += 1

        info = getattr(component, "info", None)
        if isinstance(info, str):
            new_info = INFO_MAP.get(info)
            if new_info is not None:
                component.info = new_info
                counts["info"] += 1
    return counts


def install() -> None:
    """Install the display patches once, if the environment asks for them."""
    global _installed
    if _installed:
        return
    if os.environ.get("RAG_UI_ZH", "0") != "1":
        return

    try:
        import gradio as gr
    except Exception as exc:
        _log({"status": "error", "reason": f"gradio import failed: {exc}"})
        return

    if gr.__version__ != EXPECTED_GRADIO:
        _log(
            {
                "status": "skipped",
                "reason": f"gradio {gr.__version__} != {EXPECTED_GRADIO}",
            }
        )
        return

    original_launch = gr.Blocks.launch

    def chinese_launch(self, *args, **kwargs):
        counts = _apply_blocks(self)
        render_ok, render_detail = _patch_render()
        _log(
            {
                "status": "applied",
                "gradio": gr.__version__,
                "components": len(getattr(self, "blocks", {})),
                "counts": counts,
                "evidence_panel": render_ok,
                "evidence_detail": render_detail,
            }
        )
        return original_launch(self, *args, **kwargs)

    chinese_launch._rag_ui_zh = True
    gr.Blocks.launch = chinese_launch
    _installed = True
