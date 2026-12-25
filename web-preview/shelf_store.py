"""Local shelf storage: private catalog plus separately owned immutable file indexes."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass, replace as fields_replace
from itertools import zip_longest
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

from docx_reader import DocxDocument, MixedReader
from docx_text import MAX_PARAGRAPHS, selected_bytes
from local_manual import NODE_NAME, canonical, create_only, fixed_windows_path, read_markdown
from pdf_reader import PdfDocument
from pdf_text import MAX_PDF_LINES, MAX_PDF_PAGES, PageSpan, selected_pdf_bytes
from thin_reader import ERRORS, Document
from wenju import DB_NAME, connect_readonly, count_index, digest, existing_database, need, split, verified_status

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
DEFAULT_HOME = ROOT / "shelf-data"
CATALOG = "shelf.sqlite3"
MAX_ITEMS = 12
MAX_RECEIPT = 20_000
ALL = "all"
KINDS = {".docx": "docx", ".pdf": "pdf", ".md": "markdown"}
HEX_ID = re.compile(r"[0-9a-f]{32}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
REPLACEMENT = re.compile(r"replace:([0-9a-f]{32}):([0-9]{1,19}):([0-9a-f]{32})\Z", re.ASCII)
UNDO = re.compile(r"undo:([0-9a-f]{32}):([0-9]{1,19}):([0-9a-f]{32}):([0-9a-f]{32})\Z", re.ASCII)


class ShelfError(ValueError):
    """A local shelf error safe to display."""


def is_id(value) -> bool:
    return isinstance(value, str) and bool(HEX_ID.fullmatch(value))


def replacement_scope(version: tuple[str, int], ident: str) -> str:
    """Bind an explicitly chosen old ID to the roster the user selected from."""
    need(is_id(version[0]) and type(version[1]) is int and 0 <= version[1] < 10**19 and is_id(ident),
         "invalid_replacement_scope")
    return f"replace:{version[0]}:{version[1]}:{ident}"


def _valid_text(value, maximum, optional=False) -> bool:
    return (isinstance(value, str) and (optional or bool(value)) and len(value) <= maximum
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


@dataclass(frozen=True)
class Item:
    ident: str
    name: str
    kind: str
    note: str
    sha: str
    status: str

    @property
    def label(self) -> str:
        extra = f" · {self.note}" if self.note else ""
        return f"{self.name}{extra} · {self.ident[:8]}"

    def packet(self) -> dict:
        return {"id": self.ident, "name": self.name, "format": self.kind, "note": self.note,
                "label": self.label, "content_fingerprint": self.sha[:12], "status": self.status}


@dataclass(frozen=True)
class UndoChoice:
    token: str
    current: Item
    retained: Item

    @property
    def label(self):
        return f"将 {self.current.label} 撤回为 {self.retained.label}"

    def packet(self):
        return {"selection":self.token,"current":self.current.packet(),"retained":self.retained.packet()}


@dataclass(frozen=True)
class Change:
    state: str
    message: str
    item: Item | None = None
    previous_id: str | None = None


def _item(row) -> Item:
    item = Item(row["id"], row["name"], row["kind"], row["note"], row["sha"], row["state"])
    need(is_id(item.ident) and item.kind in KINDS.values()
         and _valid_text(item.name, 220) and _valid_text(item.note, 80, optional=True)
         and bool(SHA.fullmatch(item.sha)) and item.status in {"active", "removed", "held", "undo_cleanup"}, "bad_shelf_item")
    return item


def _recognize(staged: Path, upload_root: Path):
    need(staged.is_absolute() and ".." not in staged.parts and staged.is_relative_to(upload_root),
         "shelf_upload_outside_selected_cache")
    kind = KINDS.get(staged.suffix.casefold())
    if kind == "docx":
        source, data = selected_bytes(staged)
    elif kind == "pdf":
        source, data = selected_pdf_bytes(staged)
    elif kind == "markdown":
        source, data = read_markdown(staged)
    else:
        raise ShelfError("请选择 DOCX、有文字层的 PDF 或 UTF-8 Markdown。")
    return kind, source.name, digest(data)


def _record(item: Item, doc: Document) -> dict:
    record = {"version": 1, "id": item.ident, "kind": item.kind, "name": item.name,
              "note": item.note, "sha": item.sha}
    if isinstance(doc, DocxDocument):
        record.update(index_sha=doc.index_sha, paragraph_count=doc.paragraph_count)
    elif isinstance(doc, PdfDocument):
        record.update(index_sha=doc.index_sha, pages=[[p.number, p.state, p.first, p.last] for p in doc.pages])
    return record


SCHEMA = """
PRAGMA user_version=2;
CREATE TABLE shelf_state (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    identity TEXT NOT NULL CHECK(length(identity)=32),
    revision INTEGER NOT NULL CHECK(revision>=0)
);
CREATE TABLE shelf_items (
    id TEXT PRIMARY KEY CHECK(length(id)=32),
    kind TEXT NOT NULL CHECK(kind IN ('docx','pdf','markdown')),
    name TEXT NOT NULL,
    note TEXT NOT NULL,
    sha TEXT NOT NULL CHECK(length(sha)=64),
    receipt_sha TEXT NOT NULL CHECK(length(receipt_sha)=64),
    state TEXT NOT NULL CHECK(state IN ('active','removed','held','undo_cleanup'))
);
CREATE UNIQUE INDEX unique_ready_snapshot ON shelf_items(kind, name, sha) WHERE state='active';
CREATE UNIQUE INDEX single_undo_snapshot ON shelf_items(state) WHERE state='held';
CREATE TABLE undo_slot (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    current_id TEXT NOT NULL CHECK(length(current_id)=32),
    saved_id TEXT NOT NULL CHECK(length(saved_id)=32),
    current_receipt TEXT NOT NULL CHECK(length(current_receipt)=64),
    saved_receipt TEXT NOT NULL CHECK(length(saved_receipt)=64),
    CHECK(current_id<>saved_id)
);
"""


class ShelfStore:
    """A managed profile. The public launcher uses only a candidate-local path."""

    def __init__(self, home: Path = DEFAULT_HOME):
        home = home.absolute()
        need(home == DEFAULT_HOME or (home.is_relative_to(RUNS) and home != RUNS),
             "shelf_forbidden_workspace")
        self.home = fixed_windows_path(home, last_may_be_missing=True)
        self.items = self.home / "items"
        self.receipts = self.home / "receipts"
        self.drafts = self.home / "drafts"
        self.empty_upload = self.home / "empty-upload"
        self.catalog = self.home / CATALOG
        if not self.home.exists():
            self.home.mkdir()
        need(self.home.is_dir(), "expected_shelf_directory")
        fixed_windows_path(self.catalog, last_may_be_missing=True)
        if not self.catalog.exists():
            # Never turn an unrecognized folder into an owned deletion root.
            need(not any(self.home.iterdir()), "unknown_existing_shelf_directory")
            for child in (self.items, self.receipts, self.drafts, self.empty_upload):
                child.mkdir()
            with closing(sqlite3.connect(self.catalog, timeout=5)) as db, db:
                db.executescript(SCHEMA)
                db.execute("INSERT INTO shelf_state VALUES(1,?,0)", (uuid4().hex,))
        for child in (self.items, self.receipts, self.drafts, self.empty_upload):
            need(fixed_windows_path(child).is_dir(), "incomplete_shelf_directory")
        with self.tx() as db:
            need(db.execute("PRAGMA user_version").fetchone()[0] == 2, "unknown_shelf_schema_use_a_new_profile")
            self.version(db)

    @contextmanager
    def tx(self, *, write=False):
        path = fixed_windows_path(self.catalog)
        need(path.is_file(), "missing_shelf_catalog")
        with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, timeout=6)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with db:
                yield db

    @staticmethod
    def version(db) -> tuple[str, int]:
        row = db.execute("SELECT identity, revision FROM shelf_state WHERE singleton=1").fetchone()
        need(row is not None and is_id(row[0]) and type(row[1]) is int and row[1] >= 0,
             "invalid_shelf_identity")
        return row[0], row[1]

    @staticmethod
    def rows(db, *, active=True):
        query = ("SELECT * FROM shelf_items WHERE state='active' ORDER BY rowid" if active else
                 "SELECT * FROM shelf_items WHERE state IN ('removed','undo_cleanup') ORDER BY rowid")
        return list(db.execute(query))

    @staticmethod
    def row(db, ident, *, active=True):
        need(is_id(ident), "invalid_shelf_item_id")
        query = ("SELECT * FROM shelf_items WHERE id=? AND state='active'" if active else
                 "SELECT * FROM shelf_items WHERE id=? AND state IN ('removed','undo_cleanup')")
        return db.execute(query,(ident,)).fetchone()

    @classmethod
    def _slot(cls, db):
        stored = db.execute("SELECT * FROM undo_slot WHERE singleton=1").fetchone()
        held = db.execute("SELECT * FROM shelf_items WHERE state='held'").fetchone()
        if stored is None:
            need(held is None,"unexpected_held_snapshot")
            return None
        need(held is not None and held["id"]==stored["saved_id"] and held["receipt_sha"]==stored["saved_receipt"]
             and bool(SHA.fullmatch(held["receipt_sha"])), "retained_snapshot_identity_changed")
        live = cls.row(db,stored["current_id"])
        need(live is not None and live["receipt_sha"]==stored["current_receipt"] and
             bool(SHA.fullmatch(live["receipt_sha"])), "undo_current_snapshot_identity_changed")
        return live,held

    @staticmethod
    def _undo_for(version, slot):
        if slot is None:
            return None
        live,held=map(_item,slot)
        token=f"undo:{version[0]}:{version[1]}:{live.ident}:{held.ident}"
        need(UNDO.fullmatch(token) is not None,"invalid_undo_token")
        return UndoChoice(token,live,held)

    def listing_with_undo(self):
        with self.tx() as db:
            version=self.version(db)
            return (version,tuple(map(_item,self.rows(db))),tuple(map(_item,self.rows(db,active=False))),
                    self._undo_for(version,self._slot(db)))

    def prepare_undo(self, ident):
        if not is_id(ident):
            return None
        with self.tx() as db:
            choice=self._undo_for(self.version(db),self._slot(db))
            return choice.token if choice is not None and choice.current.ident==ident else None

    @staticmethod
    def _release_slot(db, slot):
        if slot is None:
            return None
        previous=_item(slot[1])
        need(db.execute("UPDATE shelf_items SET state='undo_cleanup' WHERE id=? AND state='held'",
                        (previous.ident,)).rowcount==1, "previous_retained_snapshot_changed")
        need(db.execute("DELETE FROM undo_slot WHERE singleton=1").rowcount==1, "undo_slot_changed")
        return fields_replace(previous,status="undo_cleanup")

    @staticmethod
    def _older_cleanup_pending(db):
        return db.execute("SELECT 1 FROM shelf_items WHERE state='undo_cleanup' LIMIT 1").fetchone() is not None


    def versioned_listing(self) -> tuple[tuple[str, int], tuple[Item, ...], tuple[Item, ...]]:
        with self.tx() as db:
            return (self.version(db), tuple(map(_item, self.rows(db))),
                    tuple(map(_item, self.rows(db, active=False))))

    def listing(self) -> tuple[tuple[Item, ...], tuple[Item, ...]]:
        _, files, pending = self.versioned_listing()
        return files, pending

    def reader(self) -> MixedReader:
        return MixedReader(self.empty_upload, self.items)

    def document(self, row) -> Document:
        item = _item(row)
        need(item.status == "active", "removed_shelf_item")
        receipt = fixed_windows_path(self.receipts / (item.ident + ".json"))
        need(receipt.is_file(), "missing_shelf_item_receipt")
        with receipt.open("rb") as f:
            raw = f.read(MAX_RECEIPT + 1)
        need(0 < len(raw) <= MAX_RECEIPT and digest(raw) == row["receipt_sha"], "shelf_item_receipt_changed")
        data = json.loads(raw.decode("utf-8"))
        need(type(data) is dict and data.get("version") == 1 and data.get("id") == item.ident
             and data.get("kind") == item.kind and data.get("name") == item.name
             and data.get("note") == item.note and data.get("sha") == item.sha, "shelf_item_receipt_mismatch")
        path = fixed_windows_path(self.items / item.ident)
        need(path.parent == self.items and path.is_dir(), "missing_owned_item_index")
        args = (path, item.name, item.sha)
        if item.kind == "markdown":
            return Document(*args)
        index_sha = data.get("index_sha")
        need(isinstance(index_sha, str) and bool(SHA.fullmatch(index_sha)), "bad_shelf_index_hash")
        if item.kind == "docx":
            count = data.get("paragraph_count")
            need(type(count) is int and 0 < count <= MAX_PARAGRAPHS, "bad_shelf_paragraph_count")
            return DocxDocument(*args, index_sha, count)
        pages = data.get("pages")
        need(type(pages) is list and 0 < len(pages) <= MAX_PDF_PAGES, "bad_shelf_pdf_pages")
        for number, span in enumerate(pages, 1):
            need(type(span) is list and len(span) == 4 and type(span[0]) is int and span[0] == number
                 and span[1] in {"indexed", "no_text", "not_searchable"}
                 and all(type(x) is int and 0 <= x <= MAX_PDF_LINES for x in span[2:]),
                 "bad_shelf_pdf_page_span")
        return PdfDocument(*args, index_sha, tuple(PageSpan(*p) for p in pages))

    @staticmethod
    def _duplicate(db, kind, name, sha):
        return db.execute("SELECT * FROM shelf_items WHERE kind=? AND name=? AND sha=? AND state='active'",
                          (kind, name, sha)).fetchone()

    def add(self, staged_file: str | None, upload_root: Path, note: str | None = None) -> Change:
        if not staged_file:
            return Change("not_added", "先选一份资料，再点加入。")
        try:
            note = (note or "").strip()
            if not _valid_text(note, 80, optional=True):
                return Change("not_added", "备注最多 80 字，请使用普通单行文字。")
            upload_root = fixed_windows_path(upload_root)
            need(upload_root.is_dir() and not (upload_root.is_relative_to(self.home)
                 or self.home.is_relative_to(upload_root)), "shared_shelf_and_upload_paths")
            kind, display, sha = _recognize(Path(staged_file), upload_root)
            with self.tx() as db:
                prior = self._duplicate(db, kind, display, sha)
                if prior is not None:
                    return Change("duplicate", "同名且内容相同，已在资料夹里，没有重建索引或覆盖备注。", _item(prior))
                if len(self.rows(db)) >= MAX_ITEMS:
                    return Change("not_added", f"目前最多保留 {MAX_ITEMS} 份。先移除一份再加入。")
            with TemporaryDirectory(dir=fixed_windows_path(self.drafts), prefix="build-") as tmp:
                draft = fixed_windows_path(Path(tmp) / "built", last_may_be_missing=True)
                need(draft.parent.parent == self.drafts, "shelf_draft_outside_profile")
                draft.mkdir()
                incoming = MixedReader(upload_root, draft).select(staged_file)
                if incoming.document is None:
                    return Change("not_added", incoming.message)
                doc = incoming.document
                need(doc.sha == sha and doc.name == display and doc.library.parent == draft
                     and is_id(doc.library.name), "input_changed_while_importing")
                item = Item(doc.library.name, doc.name, kind, note, sha, "active")
                receipt = canonical(_record(item, doc))
                moved = False
                try:
                    with self.tx(write=True) as db:
                        prior = self._duplicate(db, kind, display, sha)
                        if prior is not None:
                            return Change("duplicate", "同名且内容相同，已在资料夹里。", _item(prior))
                        if len(self.rows(db)) >= MAX_ITEMS:
                            return Change("not_added", f"目前最多保留 {MAX_ITEMS} 份。先移除一份再加入。")
                        src = fixed_windows_path(doc.library)
                        dest = fixed_windows_path(self.items / item.ident, last_may_be_missing=True)
                        need(src.parent == draft and src.is_dir() and dest.parent == self.items and not dest.exists(),
                             "bad_shelf_local_move")
                        src.rename(dest)
                        moved = True
                        create_only(self.receipts / (item.ident + ".json"), receipt)
                        db.execute("INSERT INTO shelf_items VALUES(?,?,?,?,?,?,'active')",
                                   (item.ident, item.kind, item.name, item.note, item.sha, digest(receipt)))
                        db.execute("UPDATE shelf_state SET revision=revision+1 WHERE singleton=1")
                except ERRORS:
                    if moved:
                        try:
                            self._purge_owned(item)
                        except ERRORS:
                            return Change("not_added", "没有加入；未能清理此次隔离构建。没有动原文件。")
                    raise
                return Change("added", f"{incoming.message} 已保存在本机资料夹，原文件没改动。", item)
        except ShelfError as exc:
            return Change("not_added", str(exc))
        except ERRORS as exc:
            # Format parsers supply carefully written safe messages; ordinary filesystem
            # and SQLite exceptions never expose absolute paths in UI/CLI.
            from docx_text import DocxError
            from pdf_text import PdfError
            if isinstance(exc, (DocxError, PdfError)):
                return Change("not_added", f"导入失败：{exc}")
            return Change("not_added", "未加入资料。请检查文件类型、大小和本机目录。原文件没有被修改。")

    def prepare_replacement(self, ident: str | None) -> str | None:
        """Capture the current roster for an explicit CLI ID before staging the new file."""
        if not is_id(ident):
            return None
        with self.tx() as db:
            return replacement_scope(self.version(db), ident) if self.row(db, ident) is not None else None

    @staticmethod
    def _stale_replacement() -> Change:
        return Change("replacement_scope_changed",
                      "资料夹已变化，本次没有替换。请刷新后重新选要替换的旧资料。")

    def _verify_incoming_replacement(self, row) -> None:
        """Before publication, confirm the installed new snapshot and actual SQLite index agree."""
        self._assert_bound_index(row)

    def _assert_bound_index(self,row, *, inspect_content=False):
        document = self.document(row)
        reader = self.reader()
        if isinstance(document, DocxDocument):
            index, profile, parsed = reader._bound_docx(document)
            lines = parsed.index_lines
        elif isinstance(document, PdfDocument):
            index, profile, lines = reader._bound_pdf(document)
        else:
            index, profile, lines = reader._bound_snapshot(document)
        if not inspect_content:
            need(count_index(index, profile)["passages"] > 0, "replacement_index_did_not_open")
            return

        # An old retained index might have been damaged while hidden.
        # Check the actual passages and posting frequencies against these
        # already-bound original lines, not just the index's metadata.
        with closing(connect_readonly(existing_database(index))) as con:
            con.execute("BEGIN")
            stats=verified_status(con,profile)
            tracked=con.execute("SELECT name,line_count FROM documents").fetchall()
            need(tracked==[(NODE_NAME,len(lines))],"undo_index_document_mismatch")
            saved=con.execute("SELECT first_line,last_line,body,digest,token_count,id,filename "
                              "FROM passages ORDER BY first_line")
            posting_total=0
            for expected,stored in zip_longest(split(lines),saved):
                need(expected is not None and stored is not None,"undo_index_passage_count_mismatch")
                first,last,body,counts=expected
                pin=digest(body)
                ident=digest(f"{profile.revision}/{NODE_NAME}:{first}-{last}:{pin}")
                need(stored==(first,last,body,pin,sum(counts.values()),ident,NODE_NAME),
                     "undo_index_excerpt_mismatch")
                actual=con.execute("SELECT term,frequency FROM postings WHERE passage_id=? LIMIT ?",
                                   (ident,len(counts)+1)).fetchall()
                need(len(actual)==len(counts) and dict(actual)==counts,"undo_index_frequency_mismatch")
                posting_total+=len(actual)
            need(posting_total==stats["postings"] and posting_total>0,"undo_index_postings_mismatch")

    def _replacement_after_error(self, old: Item, incoming: Item) -> str:
        # An exception during commit has uncertain outcome. Never purge the
        # new snapshot when the catalog might already point at it.
        try:
            with self.tx(write=True) as db:
                live = self.row(db, incoming.ident)
                if live is not None:
                    if _item(live) == incoming and self.row(db, old.ident) is None:
                        return "published"
                    return "unknown"
                if db.execute("SELECT 1 FROM shelf_items WHERE id=?",(incoming.ident,)).fetchone() is not None:
                    return "unknown"
                self._purge_owned(incoming)
            return "unpublished"
        except ERRORS:
            return "unknown"

    def _cleanup_marked(self, item: Item | None) -> bool:
        if item is None:
            return True
        try:
            with self.tx(write=True) as db:
                marked = self.row(db,item.ident,active=False)
                if marked is None:
                    return db.execute("SELECT 1 FROM shelf_items WHERE id=?",(item.ident,)).fetchone() is None
                need(_item(marked)==item and item.status in {"removed","undo_cleanup"},
                     "no_longer_marked_for_cleanup")
                self._purge_owned(item)
                db.execute("DELETE FROM shelf_items WHERE id=? AND state=?",(item.ident,item.status))
            return True
        except ERRORS:
            return False

    def _retire_replaced(self, old: Item, incoming: Item, earlier: Item | None, extra_cleanup: bool) -> Change:
        cleaned=self._cleanup_marked(earlier)
        if not cleaned or extra_cleanup:
            return Change("replaced_cleanup_pending",
                          "新版索引已生效，旧版不再参与检索。最近一次可撤回；有更早的本机数据待清理。原文件没改动。",
                          incoming,old.ident)
        return Change("replaced","新版索引已生效，旧版不再参与检索。仅保留本次可撤回的旧快照，两份原文件没改动。",
                      incoming,old.ident)

    def replace(self, selection: str | None, staged_file: str | None, upload_root: Path,
                note: str | None = None) -> Change:
        chosen = REPLACEMENT.fullmatch(selection) if isinstance(selection, str) else None
        if chosen is None:
            return Change("not_replaced", "请明确选择要替换的一份旧资料。不能按文件名猜测。")
        if not isinstance(staged_file, str) or not staged_file:
            return Change("not_replaced", "请先选新文件；没有替换旧索引。")
        identity, display_rev, old_id = chosen.groups()
        expected = (identity, int(display_rev))
        committed = None
        try:
            if note is not None and not isinstance(note, str):
                return Change("not_replaced", "备注应为普通单行文字；没有替换旧索引。")
            note = (note or "").strip()
            if not _valid_text(note, 80, optional=True):
                return Change("not_replaced", "备注最多 80 字；没有替换旧索引。")
            with self.tx() as db:
                if self.version(db) != expected:
                    return self._stale_replacement()
                old_row = self.row(db, old_id)
                if old_row is None:
                    return self._stale_replacement()
                old, old_proof = _item(old_row), old_row["receipt_sha"]

            upload_root = fixed_windows_path(upload_root)
            need(upload_root.is_dir() and not (upload_root.is_relative_to(self.home)
                 or self.home.is_relative_to(upload_root)), "shared_replacement_upload_paths")
            kind, display, source_sha = _recognize(Path(staged_file), upload_root)
            with TemporaryDirectory(dir=fixed_windows_path(self.drafts), prefix="replace-",
                                    ignore_cleanup_errors=True) as tmp:
                draft = fixed_windows_path(Path(tmp) / "built", last_may_be_missing=True)
                need(draft.parent.parent == self.drafts, "replacement_draft_outside_profile")
                draft.mkdir()
                incoming = MixedReader(upload_root, draft).select(staged_file)
                if incoming.document is None:
                    return Change("not_replaced", f"{incoming.message} 没有替换旧索引。")
                doc = incoming.document
                if isinstance(doc, PdfDocument):
                    indexed = len(doc.physical_pages("indexed"))
                    if indexed < len(doc.pages):
                        return Change("not_replaced",
                                      f"新版 PDF 只索引了 {indexed}/{len(doc.pages)} 页；本次没有替换旧索引。"
                                      "可以先加入新版，分别核对两份资料。")
                need(doc.sha == source_sha and doc.name == display and doc.library.parent == draft
                     and is_id(doc.library.name) and doc.library.name != old_id, "replacement_input_changed")
                item = Item(doc.library.name, doc.name, kind, note, source_sha, "active")
                receipt = canonical(_record(item, doc))
                moved = False
                earlier = None
                try:
                    # Old and new visibility change in one catalog transaction.
                    # The old index is never removed before publication commits.
                    with self.tx(write=True) as db:
                        current = self.row(db, old_id)
                        if (self.version(db) != expected or current is None or _item(current) != old
                                or current["receipt_sha"] != old_proof):
                            return self._stale_replacement()
                        duplicate = self._duplicate(db, kind, display, source_sha)
                        if duplicate is not None:
                            if duplicate["id"] == old_id:
                                return Change("replacement_unchanged", "同名同内容，不需要替换；保留已有索引。", old)
                            return Change("not_replaced",
                                          "这份新文件已作为另一条资料入库，没有合并它们，也没替换所选旧索引。")
                        if self._older_cleanup_pending(db):
                            return Change("not_replaced",
                                          "请先清理上一次遗留的旧快照，再换版。当前索引未改动。")
                        slot = self._slot(db)
                        self._assert_bound_index(current)
                        src = fixed_windows_path(doc.library)
                        dest = fixed_windows_path(self.items / item.ident, last_may_be_missing=True)
                        record = fixed_windows_path(self.receipts / (item.ident + ".json"), last_may_be_missing=True)
                        need(src.parent == draft and src.is_dir() and dest.parent == self.items
                             and record.parent == self.receipts and not dest.exists() and not record.exists()
                             and db.execute("SELECT 1 FROM shelf_items WHERE id=?",(item.ident,)).fetchone() is None,
                             "unsafe_replacement_publish")
                        src.rename(dest)
                        moved = True
                        create_only(record, receipt)
                        db.execute("INSERT INTO shelf_items VALUES(?,?,?,?,?,?,'active')",
                                   (item.ident, item.kind, item.name, item.note, item.sha, digest(receipt)))
                        self._verify_incoming_replacement(self.row(db, item.ident))
                        earlier = self._release_slot(db,slot)
                        need(db.execute("UPDATE shelf_items SET state='held' WHERE id=? AND state='active'",
                                        (old_id,)).rowcount == 1, "lost_replacement_target")
                        db.execute("INSERT INTO undo_slot VALUES(1,?,?,?,?)",
                                   (item.ident,old_id,digest(receipt),old_proof))
                        db.execute("UPDATE shelf_state SET revision=revision+1 WHERE singleton=1")
                except ERRORS:
                    settled = self._replacement_after_error(old, item) if moved else "unpublished"
                    if settled == "unpublished":
                        return Change("not_replaced", "新版没能完成本机索引核对，本次没有替换旧索引。")
                    if settled == "unknown":
                        return Change("replacement_needs_refresh", "无法确认替换结果，请刷新资料夹核对。原文件没改动。")
                committed = old, item
            effect = self._retire_replaced(old,item,earlier,Path(tmp).exists())
            return fields_replace(effect, message=f"{effect.message} {incoming.message}")
        except ShelfError as exc:
            return Change("not_replaced", f"{exc} 没有替换旧索引。")
        except ERRORS:
            if committed is not None:
                old, item = committed
                return Change("replaced_cleanup_pending",
                              "新版索引已提交；有本机临时数据待清理。请刷新确认，原文件没改动。",
                              item, old.ident)
            return Change("not_replaced", "没有替换旧索引。请核对新文件类型、大小或本机目录；原文件没改动。")

    def _undo_after_error(self, current: Item, saved: Item) -> str:
        try:
            with self.tx() as db:
                live = self.row(db,saved.ident)
                slot = self._slot(db)
                if (live is not None and _item(live)==fields_replace(saved,status="active")
                        and self.row(db,current.ident) is None and slot is None):
                    return "undone"
                if slot is not None and _item(slot[0])==current and _item(slot[1])==saved:
                    return "unchanged"
                return "unknown"
        except ERRORS:
            return "unknown"

    def undo_replacement(self, selection: str | None) -> Change:
        wanted = UNDO.fullmatch(selection) if isinstance(selection,str) else None
        if wanted is None:
            return Change("undo_not_available","请先明确选中最近一次换版。")
        expected = (wanted[1],int(wanted[2]))
        current = saved = None
        try:
            with self.tx(write=True) as db:
                if self.version(db)!=expected:
                    return Change("undo_scope_changed","资料夹已变化，本次没撤回。请刷新后重新选。")
                slot = self._slot(db)
                if slot is None:
                    return Change("undo_not_available","没有可撤回的最近一次换版。")
                current,saved = map(_item,slot)
                if (current.ident,saved.ident)!=(wanted[3],wanted[4]):
                    return Change("undo_scope_changed","所选的不是当前可撤回的换版，本次未改资料。")
                duplicate=self._duplicate(db,saved.kind,saved.name,saved.sha)
                if duplicate is not None and duplicate["id"]!=current.ident:
                    return Change("undo_not_available","待恢复的文件已另行加入；本次不合并也不撤回。")
                self._assert_bound_index(slot[0])
                need(db.execute("UPDATE shelf_items SET state='removed' WHERE id=? AND state='active'",
                                (current.ident,)).rowcount==1, "undo_current_item_changed")
                need(db.execute("UPDATE shelf_items SET state='active' WHERE id=? AND state='held'",
                                (saved.ident,)).rowcount==1, "undo_saved_item_changed")
                self._assert_bound_index(self.row(db,saved.ident),inspect_content=True)
                need(db.execute("DELETE FROM undo_slot WHERE singleton=1").rowcount==1,"undo_slot_changed")
                db.execute("UPDATE shelf_state SET revision=revision+1 WHERE singleton=1")
        except ERRORS:
            result = self._undo_after_error(current,saved) if current is not None and saved is not None else "unknown"
            if result == "unchanged":
                return Change("undo_failed","未能安全核对换版索引，本次没撤回；当前生效索引未改动。")
            if result == "unknown":
                return Change("undo_needs_refresh","无法确认撤回结果。请刷新资料夹核对，原文件没改动。")
        old_active=fields_replace(saved,status="active")
        if not self._cleanup_marked(fields_replace(current,status="removed")):
            return Change("undone_cleanup_pending","已撤回，旧快照重新生效；新版不参与检索，有本机索引待清理。原件没改动。",
                          old_active,current.ident)
        return Change("undone","已撤回最近一次换版，旧版恢复检索。本次撤回已用完，两份原件没改动。",
                      old_active,current.ident)

    def remove(self, ident: str | None) -> Change:
        if not is_id(ident):
            return Change("not_removed", "先明确选择要移除的一份资料。")
        retired=None
        try:
            with self.tx(write=True) as db:
                row = self.row(db, ident)
                pending = row is None
                row = self.row(db, ident, active=False) if pending else row
                if row is None:
                    return Change("not_removed", "这份资料已不存在或是仅供撤回的旧快照。")
                item = _item(row)
                if not pending:
                    slot=self._slot(db)
                    if slot is not None and slot[0]["id"]==ident:
                        if self._older_cleanup_pending(db):
                            return Change("not_removed","请先清理更早的待清理快照，再移除这份；本次未改动。")
                        retired=self._release_slot(db,slot)
                    db.execute("UPDATE shelf_items SET state='removed' WHERE id=?", (ident,))
                    db.execute("UPDATE shelf_state SET revision=revision+1 WHERE singleton=1")
            marked = item if pending else fields_replace(item,status="removed")
            clean_current=self._cleanup_marked(marked)
            clean_retired=self._cleanup_marked(retired)
            if not clean_current or not clean_retired:
                return Change("cleanup_pending","已从检索中移除；有本机索引未能安全清理，可重试。未修改原文件。",item)
            return Change("removed","已移除这份资料的本机索引与快照，原文件未修改。",item)
        except ERRORS:
            return Change("not_removed","资料夹无法完成操作。请刷新看看是否仍在检索列表，原文件未修改。")

    def _purge_owned(self, item: Item) -> None:
        """Remove only a known snapshot layout; never recurse into unknown data."""
        need(is_id(item.ident) and item.kind in KINDS.values(), "unsafe_shelf_cleanup_target")
        target = fixed_windows_path(self.items / item.ident, last_may_be_missing=True)
        record = fixed_windows_path(self.receipts / (item.ident + ".json"), last_may_be_missing=True)
        need(target.parent == self.items and record.parent == self.receipts, "unsafe_shelf_cleanup_path")
        prefix = () if item.kind == "markdown" else ("sqlite-library",)
        expected_dirs = {prefix + ("source",), prefix + ("index",)}
        expected_files = {prefix + ("profile.json",), prefix + ("ready.json",), prefix + ("source", NODE_NAME)}
        expected_files.update(prefix + ("index", name) for name in
                              (DB_NAME, DB_NAME+"-journal", DB_NAME+"-wal", DB_NAME+"-shm"))
        if prefix:
            expected_dirs.add(prefix)
            expected_files.update({("extracted.md",), ("original." + item.kind,)})
        files, folders = [], []
        if target.exists():
            need(target.is_dir(), "unexpected_shelf_item_root")
            def inspect(directory):
                for child in directory.iterdir():
                    checked = fixed_windows_path(child)
                    names = checked.relative_to(target).parts
                    if names in expected_dirs and checked.is_dir():
                        inspect(checked)
                        folders.append(checked)
                    else:
                        need(names in expected_files and checked.is_file(), "unexpected_shelf_item_entry")
                        files.append(checked)
            inspect(target)
        if record.exists():
            need(record.is_file(), "unexpected_shelf_receipt_node")
        for child in files:
            fixed_windows_path(child).unlink()
        for child in folders:
            fixed_windows_path(child).rmdir()
        if target.exists():
            fixed_windows_path(target).rmdir()
        if record.exists():
            fixed_windows_path(record).unlink()
