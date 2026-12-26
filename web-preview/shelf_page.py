"""Gradio component graph for the local shelf; no launch or listener."""
from __future__ import annotations

from pathlib import Path

from docx_reader import citation_reason
from pdf_text import MAX_PDF_BYTES
from shelf import Shelf, collection_scope
from shelf_backup import backup, blocked_area, restore_named
from shelf_answer_page import AnswerPanel
from shelf_copy import quote, steps_from_verified_turn
from shelf_store import ALL, MAX_ITEMS, ShelfStore, replacement_scope
from thin_reader import ERRORS

WAIT = "先明确选择一份资料或全部，再找原文。"
SOURCE = "点一条出处看原句和上下文。"


def make_shelf_page(store: ShelfStore, upload_root: Path, gr, *, answer_exchange=None):
    service = Shelf(store)

    def listing():
        version, items, pending, undo = store.listing_with_undo()
        heading = f"已加入 {len(items)} / {MAX_ITEMS} 份资料。"
        cards = [f"{item.label}（{item.kind}）" for item in items]
        if pending:
            cards.extend(f"待清理：{item.label}（已不参与检索）" for item in pending)
        scope_choices = [(f"全部资料（{len(items)} 份）", collection_scope(version))] if items else []
        scope_choices += [(item.label, item.ident) for item in items]
        removal_choices = [(item.label, item.ident) for item in items]
        removal_choices += [(f"待清理 · {item.label}", item.ident) for item in pending]
        replacement_choices = [(item.label, replacement_scope(version, item.ident)) for item in items]
        undo_choices = [(undo.label,undo.token)] if undo is not None else []
        return "\n".join([heading, *cards]), scope_choices, removal_choices, replacement_choices, undo_choices

    try:
        initial_list, initial_scopes, initial_removals, initial_replacements, initial_undos = listing()
    except ERRORS:
        initial_list, initial_scopes, initial_removals, initial_replacements, initial_undos = "暂时无法读取本机资料夹。", [], [], [], []
    with gr.Blocks(title="文据 · 本机资料夹", analytics_enabled=False, fill_width=True) as page:
        active_turn = gr.State(None)
        gr.Markdown("# 文据 · 本机资料夹\n"
                    "手动加入你选的资料。本机保留导入快照和索引，重开不用重复导入。"
                    "不同文件的出处分开显示；找原文不调用模型，不做 OCR。")
        with gr.Row(equal_height=False):
            with gr.Column(scale=3, min_width=320):
                up = gr.File(label="加入资料：DOCX、文字版 PDF 或 UTF-8 Markdown",
                             file_count="single", type="filepath", file_types=[".docx", ".pdf", ".md"], elem_id="shelf-up")
                note = gr.Textbox(label="同名文件备注（可选）", placeholder="例如 HX-830 版", max_lines=1,
                                  elem_id="shelf-note")
                add = gr.Button("加入资料", elem_id="shelf-add")
                operation = gr.Textbox(label="资料操作", value="选文件后点「加入资料」。",
                                       interactive=False, lines=3, elem_id="shelf-operation")
                cards = gr.Textbox(label="本机已收录", value=initial_list, interactive=False,
                                   lines=3, max_lines=10, elem_id="shelf-cards")
                with gr.Row():
                    removal = gr.Dropdown(label="选择要移除的资料", choices=initial_removals, value=None,
                                          allow_custom_value=False, elem_id="shelf-removal")
                    remove = gr.Button("移除本机索引", elem_id="shelf-remove")
                refresh = gr.Button("刷新资料夹", size="sm", elem_id="shelf-refresh")
                gr.Markdown("移除只清本机资料夹中的快照和索引，不删除原文件。")
                with gr.Accordion("安全替换旧资料", open=False):
                    replace_old = gr.Dropdown(label="要替换哪一份旧资料？", choices=initial_replacements, value=None,
                                              allow_custom_value=False, elem_id="shelf-replace-old")
                    replace_new = gr.File(label="明确选择新文件", file_count="single", type="filepath",
                                          file_types=[".docx", ".pdf", ".md"], elem_id="shelf-replace-new")
                    replace_note = gr.Textbox(label="新版备注（可选）", max_lines=1, elem_id="shelf-replace-note")
                    do_replace = gr.Button("替换这一份的本机索引", elem_id="shelf-replace")
                    gr.Markdown("新文件成功入库才换掉旧索引。失败保留旧索引；两份原文件都不会删。")
                    undo_choice = gr.Dropdown(label="可撤回的最近一次换版", choices=initial_undos,
                                              value=None,allow_custom_value=False,elem_id="shelf-undo-choice")
                    do_undo = gr.Button("撤回这一次换版", elem_id="shelf-undo")
                    gr.Markdown("只可撤回最近一次，恢复其旧快照和原文索引，不改原文件；不会自动替你选择。")
                with gr.Accordion("本机备份与恢复", open=False):
                    pack_name = gr.Textbox(label="备份短名（可留空）", placeholder="例如 daily", max_lines=1,
                                           elem_id="shelf-backup-name")
                    pack_button = gr.Button("备份当前资料夹", elem_id="shelf-backup")
                    pack_result = gr.Textbox(label="本机备份结果", interactive=False, lines=2,
                                             elem_id="shelf-backup-result")
                    unpack_file = gr.Textbox(label="要恢复的备份文件名（不填路径）", max_lines=1,
                                             elem_id="shelf-restore-file")
                    unpack_name = gr.Textbox(label="新资料夹短名", placeholder="例如 restored-december",
                                             max_lines=1, elem_id="shelf-restore-name")
                    unpack_button = gr.Button("恢复成新的资料夹", elem_id="shelf-restore")
                    unpack_result = gr.Textbox(label="恢复结果", interactive=False, lines=2,
                                               elem_id="shelf-restore-result")
                    gr.Markdown("备份含原文快照，仅写本机。恢复不覆盖也不自动切换现用资料夹。")
            with gr.Column(scale=4, min_width=320):
                scope = gr.Dropdown(label="本次查哪份资料？", choices=initial_scopes, value=None,
                                    allow_custom_value=False, elem_id="shelf-scope")
                phrase = gr.Textbox(label="想查什么？", placeholder="例如 HX-830 无响应，或 WY-620 怎么装纸并打印测试页？",
                                    lines=2, elem_id="shelf-query")
                with gr.Row():
                    find = gr.Button("找原文", variant="primary", elem_id="shelf-find")
                    find_card = gr.Button("找操作步骤", elem_id="shelf-find-steps")
                gr.Markdown("找操作步骤要先选一份说明书。原文的型号、编号或结尾不清楚时，只给原文，不拼步骤。")
                status = gr.Textbox(label="检索范围与状态", value=WAIT, interactive=False,
                                    lines=2, max_lines=5, elem_id="shelf-status")
                topic_options = gr.Radio(label="同一份手册里的相关小节（不是步骤答案）",
                                         choices=[],value=None,visible=False,interactive=False,
                                         elem_id="shelf-section-options")
                go_section = gr.Button("核对所选小节的步骤",visible=False,interactive=False,
                                       elem_id="shelf-open-section")
                notes = gr.Textbox(label="每份资料的检索情况", value="", interactive=False,
                                   lines=3, max_lines=8, elem_id="shelf-file-states")
                previews = gr.Textbox(label="原文摘录（按资料分开）", interactive=False,
                                      lines=4, max_lines=9, visible=False, elem_id="shelf-excerpts")
                choices = gr.Radio(label="选择一条出处", choices=[], value=None, visible=False,
                                   interactive=False, elem_id="shelf-results")
                location = gr.Textbox(label="出处", value=SOURCE, interactive=False, elem_id="shelf-location")
                reason = gr.Textbox(label="为什么命中", interactive=False, elem_id="shelf-reason")
                current = gr.Textbox(label="本条原句", interactive=False, lines=2, buttons=["copy"],
                                     elem_id="shelf-current")
                context = gr.Textbox(label="原文上下文", lines=7, max_lines=12,
                                     interactive=False, buttons=["copy"], elem_id="shelf-context")
                copy_source = gr.Textbox(label="复制这条原文和出处", lines=3, max_lines=6, visible=False,
                                         interactive=False, buttons=["copy"], elem_id="shelf-copy-origin")
                copy_card = gr.Textbox(label="复制完整步骤卡和逐条出处", lines=6, max_lines=11, visible=False,
                                       interactive=False, buttons=["copy"], elem_id="shelf-copy-steps")
                answer_panel = AnswerPanel(gr, service, answer_exchange)

        def options(values=(), key=None):
            return gr.update(choices=list(values), value=key, visible=bool(values), interactive=bool(values))

        def copy_box(text=""):
            return gr.update(value=text, visible=bool(text))

        def section_controls(picks=()):
            radio = [(f"{candidate.label}（{candidate.section.relation}）",candidate.section.token)
                     for candidate in picks]
            return options(radio), gr.update(visible=bool(radio),interactive=bool(radio))

        def cleared(message=WAIT, per_file="", picks=()):
            return (None, message, per_file, gr.update(value="", visible=False), options(), SOURCE,
                    "", "", "", copy_box(), copy_box(), *section_controls(picks), *answer_panel.clear())

        def updated(message, old_scope=None, mutation=False):
            try:
                listed, filters, removals, replacements, undos = listing()
            except ERRORS:
                listed, filters, removals, replacements, undos = "暂时无法读取本机资料夹。", [], [], [], []
            preserve = old_scope if old_scope in {row[1] for row in filters} else None
            # An explicit "all" on the old membership must not silently grow
            # to cover content the user has just imported.
            if mutation and isinstance(preserve, str) and preserve.startswith("all:"):
                preserve = None
            hint = (WAIT if preserve is None else
                    "保留刚才选的范围，请再次检索。")
            return (listed, message, gr.update(choices=filters, value=preserve),
                    gr.update(choices=removals, value=None), gr.update(choices=replacements, value=None),
                    gr.update(choices=undos,value=None), *cleared(hint))

        def add_document(path, extra, old_scope):
            result = store.add(path, upload_root, extra)
            reset = result.state in ("added", "duplicate")
            return (*updated(result.message, old_scope, mutation=result.state == "added"),
                    gr.update(value=None) if reset else gr.skip(),
                    gr.update(value="") if reset else gr.skip())

        def replace_document(selection, upload, extra, old_scope):
            # Keep raw selection so stale view tokens reach the store's
            # version check, while the store still validates the upload root.
            uploaded = None
            if isinstance(upload, dict) and isinstance(upload.get("meta"), dict):
                if upload["meta"].get("_type") == "gradio.FileData":
                    uploaded = upload.get("path")
            result = store.replace(selection, uploaded, upload_root, extra)
            changed = result.state in {"replaced", "replaced_cleanup_pending"}
            reset = changed or result.state == "replacement_unchanged"
            return (*updated(result.message, old_scope, mutation=changed),
                    gr.update(value=None) if reset else gr.skip(),
                    gr.update(value="") if reset else gr.skip())

        def undo_replacement(key, old_scope):
            outcome=store.undo_replacement(key)
            return updated(outcome.message,old_scope,mutation=outcome.state in {"undone","undone_cleanup_pending"})

        def remove_document(key, old_scope):
            result = store.remove(key)
            return updated(result.message, old_scope, mutation=result.state in {"removed", "cleanup_pending"})

        def make_backup(label):
            requested = label.strip() if isinstance(label, str) and label.strip() else None
            result = backup(store, requested)
            return result.message + (f"\u0020本机位置：{result.archive}。" if result.archive else "")

        def restore_backup(filename, label):
            result = restore_named(store.home, filename.strip() if isinstance(filename, str) else None,
                                   label.strip() if isinstance(label, str) else None)
            return result.message + (f"\u0020新资料夹位置：{result.profile}。" if result.profile else "")

        def reread_shelf():
            return updated("已刷新本机资料夹，请选择本次检索的范围。")

        def scope_or_query_changed(answer_ticket):
            answer_panel.cancel_pending(answer_ticket)
            return cleared("范围或问题已改，选择「找原文」或「找操作步骤」。")

        def render_result(selected_scope, query, result):
            per_file = "\n".join(f"{f.item.label}：{f.message}" for f in result.files)
            turn = result.turn
            if turn is None:
                return cleared(result.message, per_file, result.sections)
            labels = [(f"【{i + 1}】{ref.label}", turn.choice(i)) for i, ref in enumerate(turn.hits)]
            first = service.source(selected_scope, query, turn, labels[0][1])
            if first.state != "located":
                return cleared(first.label)
            head = turn.hits[0]
            presentation = "\n\n".join(f"{label}\n{hit.citation.excerpt}"
                                       for (label, _), hit in zip(labels, turn.hits))
            return (turn, result.message, per_file, gr.update(value=presentation, visible=True),
                    options(labels, labels[0][1]), first.label, citation_reason(head.turn, head.offset).label,
                    head.citation.excerpt, first.body, copy_box(quote(head)),
                    copy_box(steps_from_verified_turn(turn)), *section_controls(), *answer_panel.clear())

        def find_original(selected_scope, query):
            if selected_scope == ALL:
                return cleared("请刷新后重新选择本次范围。")
            return render_result(selected_scope, query, service.search(selected_scope, query))

        def find_steps(selected_scope, query):
            return render_result(selected_scope, query, service.steps(selected_scope, query))

        def open_section(selected_scope, query, key):
            if key is None:
                result = service.steps(selected_scope,query)
                if result.sections:
                    return cleared("请先选一个相关小节，再核对步骤。",picks=result.sections)
                return render_result(selected_scope,query,result)
            return render_result(selected_scope,query,service.steps(selected_scope,query,choice=key))

        def show_source(selected_scope, query, turn, key):
            if selected_scope == ALL:
                return "请刷新后重新选择本次范围。", "", "", "", copy_box(), copy_box()
            checked = service.source(selected_scope, query, turn, key)
            if checked.state != "located":
                return checked.label, "", "", "", copy_box(), copy_box()
            hit = next((hit for i, hit in enumerate(turn.hits) if turn.choice(i) == key), None)
            if hit is None:
                return "出处已失效。请重新检索。", "", "", "", copy_box(), copy_box()
            return (checked.label, citation_reason(hit.turn, hit.offset).label, hit.citation.excerpt, checked.body,
                    copy_box(quote(hit)), copy_box(steps_from_verified_turn(turn)))

        result_outputs = [active_turn, status, notes, previews, choices, location, reason, current, context,
                          copy_source, copy_card, topic_options, go_section,*answer_panel.outputs]
        menu_outputs = [cards,operation,scope,removal,replace_old,undo_choice,*result_outputs]
        serial = dict(concurrency_id="wenju-shelf-local", concurrency_limit=1,
                      show_progress="hidden", api_visibility="private")
        add.click(add_document, [up, note, scope], [*menu_outputs, up, note], **serial)
        remove.click(remove_document, [removal, scope], menu_outputs, preprocess=False, **serial)
        do_replace.click(replace_document, [replace_old, replace_new, replace_note, scope],
                         [*menu_outputs, replace_new, replace_note], preprocess=False, **serial)
        do_undo.click(undo_replacement,[undo_choice,scope],menu_outputs,preprocess=False,**serial)
        pack_button.click(make_backup, [pack_name], [pack_result], **serial)
        unpack_button.click(restore_backup, [unpack_file, unpack_name], [unpack_result], **serial)
        refresh.click(reread_shelf, [], menu_outputs, **serial)
        page.load(reread_shelf, [], menu_outputs, **serial)
        scope.input(scope_or_query_changed, [answer_panel.ticket], result_outputs, **serial)
        phrase.input(scope_or_query_changed, [answer_panel.ticket], result_outputs, **serial)
        gr.on(triggers=[find.click, phrase.submit], fn=find_original, inputs=[scope, phrase],
              outputs=result_outputs, **serial)
        # Let the shelf report a stale selection without a component-level error.
        find_card.click(find_steps, [scope, phrase], result_outputs, preprocess=False, **serial)
        go_section.click(open_section, [scope,phrase,topic_options],result_outputs,preprocess=False,**serial)
        answer_panel.connect(scope,phrase,serial)
        choices.input(show_source, [scope, phrase, active_turn, choices],
                      [location, reason, current, context, copy_source, copy_card],
                      preprocess=False, **serial)
    page.max_file_size = MAX_PDF_BYTES
    page.allowed_paths = []
    page.blocked_paths = [str(store.home), str(blocked_area(store.home))]
    return page
