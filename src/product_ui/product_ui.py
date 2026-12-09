"""Presentation layer for the fixed Kotaemon/Gradio demo."""
from functools import wraps
import inspect
from pathlib import Path


ASSETS = Path(__file__).resolve().parent
PRODUCT_NAME = "文据"
HEADER = """
<header class="wenju-header">
  <div class="wenju-brand">
    <span class="wenju-mark" aria-hidden="true"><i></i></span>
    <span class="wenju-wordmark">文据</span>
  </div>
  <p class="wenju-tagline">技术文档问答工作台</p>
</header>
"""

LIMIT_MESSAGE = "当前演示会话的请求次数或预算已达上限。请查看会话账本，再决定是否新开演示会话。"


def _caused_by_limit(error, limit_error):
    while error is not None:
        if isinstance(error, limit_error):
            return True
        error = error.__cause__
    return False


def _show_budget_errors(chat, limit_error, visible_error):
    @wraps(chat)
    def wrapped(*args, **kwargs):
        try:
            return (yield from chat(*args, **kwargs))
        except Exception as exc:
            if _caused_by_limit(exc, limit_error):
                raise visible_error(LIMIT_MESSAGE) from exc
            raise

    return wrapped


def install():
    import gradio as gr
    from budget_core import DemoBudgetLimitError
    from ktem import main

    if gr.__version__ != "4.39.0":
        return f"skipped: Gradio {gr.__version__}"

    app = main.App
    original_make = app.make
    original_ui = app.ui
    if getattr(original_make, "_wenju_product", False):
        return "applied"
    if "css=self._css" not in inspect.getsource(original_make):
        return "skipped: unexpected Kotaemon Blocks construction"
    if "HelpPage(self)" not in inspect.getsource(original_ui):
        return "skipped: unexpected Kotaemon help entry"

    css = (ASSETS / "wenju.css").read_text(encoding="utf-8")
    guide = (ASSETS / "guide.md").read_text(encoding="utf-8")
    favicon = ASSETS / "favicon.png"
    if not favicon.is_file():
        return "skipped: missing local favicon"

    class ProductHelpPage:
        def __init__(self, _app):
            gr.Markdown(guide, elem_id="wenju-guide")

    def product_ui(self):
        gr.HTML(HEADER, elem_id="wenju-header")
        original_ui(self)
        self.chat_page.chat_panel.chatbot.placeholder = (
            "<div class='wenju-empty-chat'><strong>从技术文档找答案</strong>"
            "<p>选择要查的文档，然后输入你的问题。</p>"
            "<p>例如：HTTPX 中 ConnectTimeout 和 ReadTimeout 有什么区别？</p></div>"
        )

    def product_make(self):
        self.app_name = PRODUCT_NAME
        self._theme = gr.themes.Soft(
            primary_hue="blue", neutral_hue="slate", spacing_size="sm",
            radius_size="md",
            font=("Inter", "Segoe UI", "Microsoft YaHei UI", "sans-serif"),
            font_mono=("Cascadia Mono", "Consolas", "monospace"),
        )
        self._css = f"{self._css}\n{css}"
        # The upstream floating badge overlaps the product header.
        self._js = self._js.replace("main_parent.appendChild(version_node);", "", 1)
        self._favicon = str(favicon)
        return original_make(self)

    main.HelpPage = ProductHelpPage
    app.ui = product_ui
    product_make._wenju_product = True
    app.make = product_make
    # The OpenAI SDK can wrap the guard error in APIConnectionError.
    if inspect.isgeneratorfunction(main.ChatPage.chat_fn):
        main.ChatPage.chat_fn = _show_budget_errors(
            main.ChatPage.chat_fn, DemoBudgetLimitError, gr.Error,
        )
    original_title = main.ChatPage.check_and_suggest_name_conv

    @wraps(original_title)
    def suggest_title(self, chat_history):
        try:
            return original_title(self, chat_history)
        except Exception as exc:
            if not _caused_by_limit(exc, DemoBudgetLimitError):
                raise
            gr.Warning(LIMIT_MESSAGE + "本次保留现有会话名称。")
            return gr.update(), False

    main.ChatPage.check_and_suggest_name_conv = suggest_title
    return "applied"
