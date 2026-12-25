"""Local-only, inspectable shelf backups. Never extract an archive into a live profile."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import struct
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo

from docx_reader import DocxDocument, ORIGINAL
from docx_text import MAX_DOCX_BYTES, selected_bytes
from local_manual import MAX_SOURCE_BYTES, NODE_NAME, canonical, create_only, fixed_windows_path, read_markdown
from pdf_reader import PDF_ORIGINAL, PdfDocument
from pdf_text import MAX_PDF_BYTES, selected_pdf_bytes
from shelf_store import CATALOG, DEFAULT_HOME, KINDS, MAX_ITEMS, ROOT, RUNS, ShelfStore, _item, _valid_text
from thin_reader import ERRORS
from wenju import DB_NAME, count_index, need

AREA = "kit"
BACKUPS = "backups"
RESTORED = "r"
FORMAT = "wenju-local-shelf-originals"
VERSION = 1
MANIFEST = "manifest.json"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}\Z", re.ASCII)
SHA = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
FORMAT_SUFFIX = {value: key for key, value in KINDS.items()}
CAP = {"docx": MAX_DOCX_BYTES, "pdf": MAX_PDF_BYTES, "markdown": MAX_SOURCE_BYTES}
MAX_MANIFEST = 48_000
MAX_ARCHIVE = MAX_ITEMS * max(CAP.values()) + 120_000
END = struct.Struct("<4s4H2LH")  # standard one-disk ZIP end record; this format never needs ZIP64
FAILURES = (BadZipFile, EOFError, RuntimeError, NotImplementedError, OverflowError, struct.error, *ERRORS)


@dataclass(frozen=True)
class CopyResult:
    state: str
    message: str
    file_count: int = 0
    archive: Path | None = None
    profile: Path | None = None

    def packet(self) -> dict:
        return {"state": self.state, "message": self.message, "file_count": self.file_count,
                "archive": str(self.archive) if self.archive is not None else None,
                "profile": str(self.profile) if self.profile is not None else None}


@dataclass(frozen=True)
class Entry:
    name: str
    note: str
    kind: str
    sha: str
    size: int

    def packet(self) -> dict:
        return {"name": self.name, "note": self.note, "kind": self.kind, "sha256": self.sha, "size": self.size}


def _backup_error(message="未能完成本机备份；当前资料夹和原件没改动。") -> CopyResult:
    return CopyResult("backup_failed", message)


def _restore_error(message="备份无法完整核对或重建。没有创建可用的新资料夹，现用资料没改动。") -> CopyResult:
    return CopyResult("restore_failed", message)


def _label(text) -> bool:
    return isinstance(text, str) and bool(NAME.fullmatch(text)) and not PureWindowsPath(text).is_reserved()


def _legal_display(name, kind) -> bool:
    if not isinstance(name, str) or kind not in FORMAT_SUFFIX:
        return False
    win = PureWindowsPath(name)
    return (_valid_text(name, 220) and name.isprintable()
            and not any(c in '<>:"/\\|?*' for c in name) and not name.endswith((" ", "."))
            and win.name == name and not win.is_reserved() and win.suffix.casefold() == FORMAT_SUFFIX[kind])


def _zone(home: Path) -> Path:
    """Locate the sibling maintenance area without opening/creating the active shelf."""
    scope = home.absolute()
    need(".." not in scope.parts and (scope == DEFAULT_HOME or scope.is_relative_to(RUNS))
         and scope != RUNS, "backup_profile_outside_candidate")
    # A restored shelf continues using the shared maintenance area of its workbench.
    if scope.parent.name == RESTORED and scope.parent.parent.name == AREA:
        proposed = scope.parent.parent
        parent = fixed_windows_path(proposed.parent)
    else:
        parent = fixed_windows_path(scope.parent)
        proposed = parent / AREA
    need(parent.is_dir() and (parent == ROOT or parent.is_relative_to(RUNS)), "unsafe_maintenance_root")
    return proposed


def blocked_area(home: Path) -> Path:
    return _zone(home)


def _directory(parent: Path, leaf: str) -> Path:
    target = fixed_windows_path(parent / leaf, last_may_be_missing=True)
    need(target.parent == parent, "maintenance_directory_outside_owner")
    target.mkdir(exist_ok=True)
    need(target.is_dir(), "maintenance_not_a_directory")
    return target


def _side(home: Path, name: str) -> Path:
    area = _zone(home)
    return _directory(_directory(area.parent, AREA), name)


def _member(number: int, kind: str) -> str:
    return f"documents/{number:02d}{FORMAT_SUFFIX[kind]}"


def _entry(data, index: int) -> Entry:
    need(type(data) is dict and set(data) == {"name", "note", "kind", "sha256", "size"}, "invalid_backup_entry")
    name, kind, note, pin, size = (data[k] for k in ("name", "kind", "note", "sha256", "size"))
    need(type(kind) is str and kind in CAP and _legal_display(name, kind)
         and _valid_text(note, 80, optional=True) and type(pin) is str and bool(SHA.fullmatch(pin))
         and type(size) is int and 0 < size <= CAP[kind] and 1 <= index <= MAX_ITEMS, "unsafe_backup_metadata")
    return Entry(name, note, kind, pin, size)


def _unique_keys(pairs):
    data = dict(pairs)
    need(len(data) == len(pairs), "duplicate_backup_manifest_key")
    return data


def _strict_members(info: ZipInfo) -> None:
    mode = stat.S_IFMT(info.external_attr >> 16)
    need(not info.is_dir() and mode in (0, stat.S_IFREG)
         and not info.external_attr & 0x410 and info.compress_type == ZIP_STORED
         and not info.flag_bits & ~0x800 and info.file_size == info.compress_size
         and 0 < info.file_size <= max(CAP.values()), "unsafe_backup_member")


def _read(archive: ZipFile, part: ZipInfo, cap: int) -> bytes:
    need(0 < part.file_size <= cap, "backup_member_beyond_limit")
    with archive.open(part, "r") as fh:
        data = fh.read(cap + 1)
    need(len(data) == part.file_size, "backup_member_size_changed")
    return data


def _manifest(archive: ZipFile) -> tuple[Entry, ...]:
    info = archive.infolist()
    need(2 <= len(info) <= MAX_ITEMS + 1 and not archive.comment, "unrecognized_backup_layout")
    table = {}
    for item in info:
        _strict_members(item)
        need(item.filename == item.orig_filename and item.filename not in table, "duplicate_or_truncated_backup_member")
        table[item.filename] = item
    need(MANIFEST in table, "no_backup_manifest")
    data = json.loads(_read(archive, table[MANIFEST], MAX_MANIFEST).decode("utf-8"), object_pairs_hook=_unique_keys)
    need(type(data) is dict and set(data) == {"format", "version", "documents"}
         and data["format"] == FORMAT and type(data["version"]) is int and data["version"] == VERSION
         and type(data["documents"]) is list and 1 <= len(data["documents"]) <= MAX_ITEMS, "unsupported_backup_manifest")
    rows = tuple(_entry(row, i) for i, row in enumerate(data["documents"], 1))
    need(len({(row.kind, row.name, row.sha) for row in rows}) == len(rows), "identical_document_listed_twice")
    expected = {_member(i, row.kind): row.size for i, row in enumerate(rows, 1)}
    need(set(table) == set(expected) | {MANIFEST}, "backup_has_unlisted_entries")
    need(all(table[k].file_size == size for k, size in expected.items()), "backup_sizes_do_not_match_manifest")
    return rows


def _original(archive: ZipFile, number: int, row: Entry) -> bytes:
    data = _read(archive, archive.getinfo(_member(number, row.kind)), row.size)
    need(sha256(data).hexdigest() == row.sha, "backup_document_failed_integrity")
    return data


def _backup_input(file: Path) -> Path:
    path = fixed_windows_path(file)
    need(path.name.endswith(".wenju.zip") and path.is_file()
         and 0 < path.stat().st_size <= MAX_ARCHIVE, "not_a_local_wenju_backup")
    return path


@contextmanager
def _open_local_archive(file: Path):
    path = _backup_input(file)
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and END.size <= info.st_size <= MAX_ARCHIVE,
             "invalid_backup_descriptor")
        # Check the bounded directory before ZipFile constructs its member
        # objects. A valid backup is one disk, no comment, no ZIP64, <=13 files.
        stream.seek(-END.size, os.SEEK_END)
        sig,disk,central_disk,on_disk,entries,length,offset,comment=END.unpack(stream.read(END.size))
        need(sig == b"PK\x05\x06" and not disk and not central_disk and not comment
             and on_disk == entries and 2 <= entries <= MAX_ITEMS + 1
             and 0 < length <= 8192 and offset + length + END.size == info.st_size, "invalid_backup_directory")
        stream.seek(0)
        with ZipFile(stream, "r", allowZip64=False) as archive:
            yield archive


def _stored_original(store: ShelfStore, row) -> tuple[Entry, bytes]:
    item, doc = _item(row), store.document(row)
    need(_legal_display(item.name, item.kind), "backup_display_name_cannot_be_restored")
    engine = store.reader()
    if isinstance(doc, DocxDocument):
        index, profile, _ = engine._bound_docx(doc)
        _, raw = selected_bytes(doc.library / ORIGINAL)
    elif isinstance(doc, PdfDocument):
        index, profile, _ = engine._bound_pdf(doc)
        _, raw = selected_pdf_bytes(doc.library / PDF_ORIGINAL)
    else:
        index, profile, _ = engine._bound_snapshot(doc)
        _, raw = read_markdown(doc.library / "source" / NODE_NAME)
    need(count_index(index, profile)["passages"] > 0 and sha256(raw).hexdigest() == item.sha,
         "backup_source_or_index_not_bound")
    return Entry(item.name, item.note, item.kind, item.sha, len(raw)), raw


def backup(store: ShelfStore, label: str | None = None) -> CopyResult:
    if label is None:
        label = "shelf-" + uuid4().hex[:16]
    if not _label(label):
        return _backup_error("备份名只能用简短的字母、数字、短横线或下划线。")
    try:
        parent = _side(store.home, BACKUPS)
        target = fixed_windows_path(parent / (label + ".wenju.zip"), last_may_be_missing=True)
        if target.exists():
            return _backup_error("同名备份已存在，没有覆盖。请换个名字。")
        with TemporaryDirectory(dir=parent, prefix="pack-", ignore_cleanup_errors=True) as name:
            scratch = Path(name) / "complete.wenju.zip"
            entries = []
            with store.tx() as db, ZipFile(scratch, "x", compression=ZIP_STORED, allowZip64=False) as archive:
                rows = store.rows(db)
                if not rows:
                    return _backup_error("资料夹没有可备份的文件。")
                need(len(rows) <= MAX_ITEMS, "too_many_files_for_backup")
                for i, row in enumerate(rows, 1):
                    meta, data = _stored_original(store, row)
                    entries.append(meta)
                    archive.writestr(_member(i, meta.kind), data)
                archive.writestr(MANIFEST, canonical({"format": FORMAT, "version": VERSION,
                                                      "documents": [row.packet() for row in entries]}))
            # Verify the finished archive, before making its final name visible.
            with _open_local_archive(scratch) as archive:
                verified = _manifest(archive)
                need(tuple(entries) == verified, "backup_roundtrip_manifest_changed")
                for i, row in enumerate(verified, 1):
                    _original(archive, i, row)
            # Windows rename refuses an existing target; never replace a prior backup.
            fixed_windows_path(scratch).rename(target)
        return CopyResult("backup_created", f"本机备份完成：{target.name}。它含原文快照，请当私人文件保存。",
                          len(entries), archive=target)
    except FAILURES:
        return _backup_error()


def restore(home: Path, archive_path: Path, label: str) -> CopyResult:
    if not _label(label):
        return _restore_error("新资料夹名称只能用简短的字母、数字、短横线或下划线。")
    try:
        path = _backup_input(archive_path)
        parent = _side(home, RESTORED)
        dest = fixed_windows_path(parent / label, last_may_be_missing=True)
        if dest.exists():
            return _restore_error("这个恢复目录已存在，不会覆盖或合并。请换个新名字。")
        # SQLite on this Windows installation also needs enough path room
        # for a future import's temporary index, not just for opening a DB.
        longest = (dest / "drafts" / "replace-xxxxxxxx" / "built" / ("a" * 32)
                   / "sqlite-library" / "index" / (DB_NAME + ".building"))
        if len(str(longest)) >= 259:
            return _restore_error("新资料夹路径太长，无法保证以后还能加入资料。请换个短名。")
        work = _zone(home).parent
        staging_root = fixed_windows_path(RUNS if work == ROOT else work)
        with _open_local_archive(path) as archive:
            rows = _manifest(archive)
            with TemporaryDirectory(dir=staging_root, prefix="r-", ignore_cleanup_errors=True) as name:
                staging = Path(name)
                build = ShelfStore(staging / "p")
                inbox = _directory(staging, "in")
                for i, row in enumerate(rows, 1):
                    local = _directory(inbox, f"item-{i}")
                    leaf = fixed_windows_path(local / row.name, last_may_be_missing=True)
                    need(leaf.parent == local, "unexpected_restoration_leaf")
                    create_only(leaf, _original(archive, i, row))
                    done = build.add(str(leaf), inbox, row.note)
                    need(done.state == "added" and done.item is not None and
                         (done.item.name, done.item.kind, done.item.sha, done.item.note) ==
                         (row.name, row.kind, row.sha, row.note), "failed_to_rebuild_a_backup_item")
                with build.tx() as db:
                    loaded = build.rows(db)
                    need(len(rows) == len(loaded) and not build.rows(db, active=False), "restored_profile_is_incomplete")
                    for i, saved in enumerate(loaded):
                        meta, _ = _stored_original(build, saved)
                        need(meta == rows[i], "reopened_profile_does_not_match_backup")
                # Stage and final name are on the same owned disk. Publish only the
                # complete profile; a failed restore never writes to the active shelf.
                fixed_windows_path(build.home).rename(dest)
        return CopyResult("restored", f"已恢复到新的资料夹「{label}」，现用资料夹未更改，也未自动切换。",
                          len(rows), profile=dest)
    except FAILURES:
        return _restore_error()


def existing_restored(home: Path, label: str) -> Path:
    """Explicitly open a previously completed restoration, with no auto-create."""
    need(_label(label), "恢复资料夹名称不符合要求。")
    zone = _zone(home)
    result = fixed_windows_path(zone/RESTORED/label, last_may_be_missing=True)
    need(result.parent == zone/RESTORED and result.is_dir(), "未找到这个已恢复的资料夹。")
    catalog = fixed_windows_path(result/CATALOG)
    need(catalog.is_file(), "这个目录没有完成恢复，未把它当成资料夹。")
    return result


def restore_named(home: Path, archive_name: str | None, label: str | None) -> CopyResult:
    """UI restoration only from its private backup folder; no arbitrary paths or uploads."""
    suffix = ".wenju.zip"
    if (not isinstance(archive_name, str) or not archive_name.endswith(suffix)
            or not _label(archive_name[:-len(suffix)])):
        return _restore_error("请输入备份文件名（例如 shelf-xxxx.wenju.zip），不要输入路径。")
    try:
        zone = _zone(home)
        return restore(home, zone / BACKUPS / archive_name, label or "")
    except FAILURES:
        return _restore_error()
