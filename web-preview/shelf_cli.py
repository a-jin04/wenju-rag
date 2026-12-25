"""Wenju's local shelf: add, list, explicitly scoped search, and remove."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from shelf import Shelf, add_file, replace_file
from shelf_backup import backup, restore
from shelf_store import ALL, DEFAULT_HOME, ShelfStore, is_id
from thin_reader import ERRORS


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=DEFAULT_HOME,
                        help="默认是此候选的 shelf-data；测试目录必须放在候选 runs 内。")
    parser.add_argument("--json", action="store_true", help="用 JSON 输出（放在操作名之前）。")
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("list")
    add = actions.add_parser("add")
    add.add_argument("--file", type=Path, required=True)
    add.add_argument("--note", help="可选备注，例如不同型号或版本，用于区分同名文件。")
    remove = actions.add_parser("remove")
    remove.add_argument("--id", required=True, help="只能使用 list 中某份资料的完整 ID。")
    swap = actions.add_parser("replace", help="新文件索引成功才替换选定旧资料，不删原件。")
    swap.add_argument("--id", required=True, help="要替换的旧资料的完整 ID，不能用文件名。")
    swap.add_argument("--file", type=Path, required=True, help="明确选定的新文件。")
    swap.add_argument("--note", help="新版备注（可选）。")
    un = actions.add_parser("undo", help="撤回同一资料夹最近一次换版，只恢复本机快照。")
    un.add_argument("--id", required=True, help="有撤回选项时，填当前生效新版的完整 ID，而不是旧文件名。")
    query = actions.add_parser("search")
    group = query.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true")
    group.add_argument("--id")
    query.add_argument("--query", required=True)
    steps = actions.add_parser("steps", help="从一份资料摘已有编号和结尾的操作步骤。")
    steps.add_argument("--id", required=True, help="只用 list 中一份资料的完整 ID。")
    steps.add_argument("--query", required=True)
    steps.add_argument("--section", help="只填同一问题刚返回的相关小节选择值；不接受自由指定标题。")
    pack = actions.add_parser("backup", help="将选定本机资料夹备份成私人 ZIP，不复制 SQLite 或缓存。")
    pack.add_argument("--name", help="备份短名，省略则自动生成。")
    load = actions.add_parser("restore", help="从明确选定的本机备份重建一个新的资料夹。")
    load.add_argument("--archive", type=Path, required=True, help="选定的 .wenju.zip 本机文件。")
    load.add_argument("--name", required=True, help="新资料夹短名，不覆盖已有目录。")
    arg = parser.parse_args()

    try:
        # A restore must not create or otherwise open the existing profile.
        store = ShelfStore(arg.home) if arg.command != "restore" else None
        if arg.command in {"backup", "restore"}:
            outcome = (backup(store, arg.name) if arg.command == "backup"
                       else restore(arg.home, arg.archive, arg.name))
            payload = outcome.packet()
        elif arg.command == "list":
            _,items,pending,undo = store.listing_with_undo()
            payload = {"state": "ready", "message": f"本机资料夹共有 {len(items)} 份可检索资料。",
                       "items": [x.packet() for x in items], "cleanup_pending": [x.packet() for x in pending],
                       "undo_available": undo.packet() if undo is not None else None}
        elif arg.command in {"search", "steps"}:
            scope = ALL if getattr(arg, "all", False) else arg.id if is_id(arg.id) else None
            payload = Shelf(store).packet(scope,arg.query,steps=arg.command == "steps",
                                         section=getattr(arg,"section",None))
        else:
            if arg.command == "add":
                outcome = add_file(store, arg.file, arg.note)
            elif arg.command == "replace":
                outcome = replace_file(store,arg.id,arg.file,arg.note)
            elif arg.command == "undo":
                outcome = store.undo_replacement(store.prepare_undo(arg.id))
            else:
                outcome = store.remove(arg.id)
            payload = {"state": outcome.state, "message": outcome.message,
                       "item": outcome.item.packet() if outcome.item is not None else None}
            if outcome.previous_id is not None:
                payload["previous_id"] = outcome.previous_id
    except ERRORS:
        payload = {"state": "execution_failed", "message": "没有打开本机资料夹，请检查候选目录。"}
    if arg.json:
        payload.update(model_requests=0, sent_externally=False)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(payload["message"])
        if payload.get("archive"):
            print(f'本机备份：{payload["archive"]}')
        if payload.get("profile"):
            print(f'新资料夹：{payload["profile"]}')
        if payload.get("item"):
            print(f'{payload["item"]["label"]}  ID: {payload["item"]["id"]}')
        if payload.get("undo_available"):
            undo=payload["undo_available"]
            print(f'可撤回：{undo["current"]["label"]} → {undo["retained"]["label"]}')
            print(f'撤回时使用当前新版 ID：{undo["current"]["id"]}')
        for item in payload.get("items", []):
            print(f'{item["label"]}  ID: {item["id"]}')
        for item in payload.get("cleanup_pending", []):
            print(f'待清理（不会参与检索）: {item["label"]}  ID: {item["id"]}')
        for file in payload.get("files", []):
            print(f'\n{file["item"]["label"]}：{file["message"]}')
        for option in payload.get("section_options",[]):
            print(f'{option["title"]} · {option["item"]["label"]} · {option["anchor"]}')
            print(f'{option["relation"]}；选择值：{option["choice"]}')
        for cite in payload.get("citations", []):
            print(f'\n{cite["label"]}\n{cite["match"]["label"]}\n{cite["context"]}')
    return 0 if payload["state"] in {"ready", "added", "duplicate", "removed",
                                     "excerpts_available", "no_citable_excerpt",
                                     "replaced", "replaced_cleanup_pending", "replacement_unchanged",
                                     "backup_created", "restored", "section_options",
                                     "undone", "undone_cleanup_pending"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
