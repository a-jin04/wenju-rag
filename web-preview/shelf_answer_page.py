"""The local Gradio answer panel; never a network or credential client."""
from __future__ import annotations

from shelf_answers import AnswerRejected, ShelfAnswers
from thin_reader import ERRORS


class AnswerPanel:
    def __init__(self, gr, shelf, exchange):
        self.gr = gr
        self.service = ShelfAnswers(shelf)
        self.exchange = exchange
        self.is_simulation = getattr(exchange,"offline_simulation",False) is True
        with gr.Accordion("带出处问答 · 可选", open=False, elem_id="shelf-answer-panel"):
            gr.Markdown("默认关闭。开启只允许本机准备预览，不等于同意发送。"
                        "每次只发送预览里的问题和必要片段；文件名、位置、索引、整份文件不发送。"
                        "只有确认后才会在此窗口临时记录待发片段。没有模型或问答失败，仍可查原文。"
                        "已经开始的请求不能撤回。")
            if self.is_simulation:
                gr.Markdown("本次验收含本机模拟状态，页面会与实际问答分别标明。")
            self.switch = gr.Checkbox(label="开启此页面的问答（未确认前不会发送）", value=False, elem_id="answer-enable")
            self.enabled = gr.State(False)
            self.draft = gr.State(None)
            self.ticket = gr.State(None)
            self.checked = gr.State(None)
            self.reviewed_binding = gr.State(None)
            self.prepare_button = gr.Button("准备问答 · 先看本机原文", elem_id="answer-prepare")
            self.status = gr.Textbox(label="问答状态", value="先选一份资料并输入问题。", interactive=False,
                                    lines=2, elem_id="answer-status")
            self.disclosure = gr.Textbox(label="拟使用的原文（文件名和出处只在本机显示）",
                                         visible=False, interactive=False, lines=5,max_lines=11,
                                         elem_id="answer-disclosure")
            self.confirm = gr.Checkbox(label="我确认只使用这次预览里的问题和原文片段",
                                       value=False,visible=False,interactive=False,elem_id="answer-consent")
            with gr.Row():
                self.submit_button = gr.Button("确认并排入本机问答队列",interactive=False,
                                               visible=False,elem_id="answer-submit")
                self.get_button = gr.Button("查看本轮回答",interactive=False,visible=False,elem_id="answer-read")
            self.result = gr.Textbox(label="带出处回答",interactive=False,visible=False,lines=4,max_lines=10,
                                     elem_id="answer-result")
            self.choices = gr.Radio(label="点一条回答出处",choices=[],interactive=False,visible=False,
                                    elem_id="answer-citations")
            self.where = gr.Textbox(label="回答出处",interactive=False,elem_id="answer-where")
            self.context = gr.Textbox(label="回答所引的本机原文上下文",interactive=False,lines=5,
                                      elem_id="answer-context")
        self.outputs = [self.draft,self.ticket,self.checked,self.status,self.disclosure,self.confirm,
                        self.submit_button,self.get_button,self.result,self.choices,self.where,self.context,self.reviewed_binding]

    def frame(self, *, draft=None, ticket=None, answer=None, message="", offer=False, binding=None):
        gr=self.gr
        offered=offer and ticket is None
        selections = [(f"{x.id} · {x.label}",x.id) for x in draft.evidence if answer and x.id in answer.ids()] if draft else []
        return (draft,ticket,answer,message,
                gr.update(value=draft.disclosure() if draft else "",visible=draft is not None),
                gr.update(value=False,visible=offered,interactive=offered),
                gr.update(visible=offered,interactive=offered),
                gr.update(visible=ticket is not None,interactive=ticket is not None),
                gr.update(value=answer.render() if answer else "",visible=bool(selections)),
                gr.update(choices=selections,value=None,visible=bool(selections),interactive=bool(selections)),
                "选择一条出处看本机原文。" if selections else "", "", binding)

    def clear(self):
        return self.frame(message="先选一份资料并准备问答。")

    def cancel_pending(self,ticket):
        if self.exchange is not None and ticket is not None:
            try:
                return self.exchange.cancel(ticket)
            except (AnswerRejected,*ERRORS):
                return "unverified"
        return "nothing"

    def toggle(self, enabled, ticket):
        if enabled is not True:
            state = self.cancel_pending(ticket)
            note = " 已开始的这次请求不能撤回，不会自动重试。" if state=="already_decided" else ""
            if state=="unverified":
                note = " 未能确认旧请求的撤回状态。"
            return (False,*self.frame(message="问答已关闭。仍可用「找原文」。"+note))
        return (True,*self.frame(message="问答预览已开启。准备只在本机查看原文，不会自动发送。"))

    def binding_for(self,draft):
        if self.exchange is None:
            return None
        make = getattr(self.exchange,"offer_binding",None)
        return make(draft) if make is not None else ("local_fixture" if self.exchange.offer(draft) else None)

    def prepare_answer(self, scope, question, enabled, previous_ticket):
        state=self.cancel_pending(previous_ticket)
        if state=="unverified":
            return self.frame(message="尚未核对上一请求的状态，请先用「找原文」。")
        if enabled is not True:
            return self.frame(message="问答默认关闭，未准备发送。可直接「找原文」；要看问答预览，请先开启。")
        prepared = self.service.prepare(scope,question)
        if prepared.draft is None:
            return self.frame(message=prepared.message)
        binding = self.binding_for(prepared.draft)
        if binding is not None:
            normal = getattr(self.exchange,"routes_publicly_documents_one_fixed_provider",False)
            note = " 确认后仅发送所列片段到官方 DeepSeek Flash。" if normal else ""
            return self.frame(draft=prepared.draft,message=prepared.message+note+" 核对后可单独确认。",
                              offer=True,binding=binding)
        return self.frame(draft=prepared.draft,message=prepared.message+" 当前没有可用模型或问答助手未启用；仍可查原文。")

    def request_answer(self, scope, question, draft, consent, enabled, reviewed_binding):
        if enabled is not True or self.exchange is None:
            return self.frame(message="问答未开启或没有可用模型，未发送；仍可查原文。")
        binding=self.binding_for(draft)
        if binding is None or reviewed_binding!=binding or not self.service.check_current(scope,question,draft):
            return self.frame(message="预览失效，或问题、资料与问答助手已经变化。请重新准备；没有排入新请求。")
        if consent is not True:
            return self.frame(draft=draft,message="请先核对并勾选确认；未排队、未发送。",offer=True,binding=binding)
        try:
            safe_submit=getattr(self.exchange,"submit_reviewed",None)
            if safe_submit is not None:
                ticket=safe_submit(self.service,scope,question,draft,reviewed_binding)
            else:
                ticket=self.exchange.submit(self.service,scope,question,draft)
        except (AnswerRejected,*ERRORS):
            return self.frame(message="预览失效或问答助手未就绪；没有排入新请求。")
        return self.frame(draft=draft,ticket=ticket,message="本次预览已确认并记入本机队列。不会自动重试；稍后查看回答。")

    def receive_answer(self, scope, question, draft, ticket, enabled):
        if enabled is not True or self.exchange is None or not self.service.check_current(scope,question,draft) or ticket is None:
            return self.frame(message="本轮问题、范围或资料已变化；不展示旧回答。")
        try:
            if getattr(ticket,"wire_sha256",None)!=draft.wire_sha256:
                return self.frame(message="凭据与本轮预览不一致，不展示回答。")
            result=self.exchange.receive(ticket)
            if result.state == "pending":
                return self.frame(draft=draft,ticket=ticket,message="本机试验尚无回执；不会重复发送。")
            if result.state != "received":
                sim = "本机模拟：" if result.mode == "offline_test_double" else ""
                reason = getattr(result,"reason","")
                if reason == "missing_configuration":
                    return self.frame(draft=draft,message=sim+"缺少问答配置，没有发送资料。仍可用「找原文」；这不是资料不足。")
                if reason == "provider_failure":
                    extra="未发送资料、" if sim else ""
                    return self.frame(draft=draft,message=sim+"问答服务失败，"+extra+"未重试。仍可用「找原文」；这不是资料不足。")
                if result.state=="cancelled":
                    return self.frame(draft=draft,message="未开始的请求已取消，仍可用「找原文」。")
                if result.state=="expired":
                    return self.frame(draft=draft,message="等待问答超时，不会自动重试；仍可用「找原文」。")
                return self.frame(draft=draft,message="回答未通过核对或请求未完成，不会自动重试；可先找原文。")
            answer=self.service.accept(scope,question,draft,result.reply)
        except (AnswerRejected,*ERRORS):
            return self.frame(message="回答或出处没有通过核对，未显示。可先找原文。")
        label = "DeepSeek 带出处回答" if result.mode=="official_deepseek" else "离线替身验收，不是真实模型"
        if answer.state=="insufficient":
            return self.frame(draft=draft,message=f"{label}：没有给出足够依据，不显示回答。请查原文。")
        return self.frame(draft=draft,ticket=ticket,answer=answer,
                          message=f"{label}。已逐字核对引用；点出处核对结论。")

    def open_answer_source(self, scope, question, draft, answer, selected, enabled):
        if enabled is not True:
            return "问答已关闭；请在「找原文」查看原文。",""
        view=self.service.source(scope,question,draft,answer,selected)
        return view.label, view.body

    def connect(self, scope, phrase, serial):
        self.switch.input(self.toggle,[self.switch,self.ticket],[self.enabled,*self.outputs],**serial)
        self.prepare_button.click(self.prepare_answer,[scope,phrase,self.enabled,self.ticket],self.outputs,**serial)
        self.submit_button.click(self.request_answer,[scope,phrase,self.draft,self.confirm,self.enabled,self.reviewed_binding],self.outputs,**serial)
        self.get_button.click(self.receive_answer,[scope,phrase,self.draft,self.ticket,self.enabled],self.outputs,**serial)
        self.choices.input(self.open_answer_source,[scope,phrase,self.draft,self.checked,self.choices,self.enabled],
                           [self.where,self.context],preprocess=False,**serial)
