"""Read one selected local DOCX, text-layer PDF or Markdown; no browser, service or model."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from docx_reader import DocxDocument, MixedReader, citation_anchor, citation_reason
from docx_text import DocxError, format_help, selected_bytes
from local_manual import create_only, fixed_windows_path, read_markdown
from pdf_reader import PdfCitation, PdfDocument, PdfImportView
from pdf_text import PdfError, selected_pdf_bytes


def staged_dir(run: Path) -> MixedReader:
    root = fixed_windows_path(run)
    uploads, libraries = root / "upload-cache", root / "libraries"
    uploads.mkdir()
    libraries.mkdir()
    return MixedReader(uploads, libraries)


def stage_selected(reader: MixedReader, file: Path) -> Path:
    source = file.absolute()
    if source.suffix.casefold() == ".docx":
        safe, data = selected_bytes(source)
    elif source.suffix.casefold() == ".md":
        safe, data = read_markdown(source)
    elif source.suffix.casefold() == ".pdf":
        safe, data = selected_pdf_bytes(source)
    else:
        raise DocxError(format_help(source.suffix))
    target = reader.upload_root / safe.name
    create_only(target, data)
    return target


def shown_query(reader: MixedReader, document, query: str) -> dict:
    results = reader.search(document, query)
    packets = {"query": query, "state": results.state, "message": results.message, "citations": []}
    if results.turn is not None:
        for i, cite in enumerate(results.turn.citations):
            source = reader.source(document, results.turn, query, results.turn.choice(i))
            if source.state != "located":
                return {**packets, "state": "execution_failed", "message": source.label, "citations": []}
            item = {"anchor": citation_anchor(cite), "label": source.label,
                    "excerpt": cite.excerpt, "source": source.body,
                    "match": citation_reason(results.turn, i).packet()}
            if isinstance(cite, PdfCitation):
                item["physical_page"] = cite.physical_page
            packets["citations"].append(item)
    return packets


def run(file: Path, questions: list[str]) -> dict:
    data = {"mode": "local_retrieval_only", "model_requests": 0, "sent_externally": False}
    try:
        scratch = fixed_windows_path(ROOT / "runs")
        # Temp files and the search index are only created in this candidate's runs directory.
        with TemporaryDirectory(dir=scratch, prefix="read-") as run_path:
            reader = staged_dir(Path(run_path))
            staged = stage_selected(reader, file)
            selected = reader.select(str(staged))
            if selected.document is None:
                failed = {**data, "state": selected.state, "message": selected.message, "results": []}
                if isinstance(selected, PdfImportView):
                    failed["reason"] = selected.problem
                return failed
            document = selected.document
            kind = "docx" if isinstance(document, DocxDocument) else "pdf" if isinstance(document, PdfDocument) else "markdown"
            answers = [shown_query(reader, document, q) for q in questions]
            states = {item["state"] for item in answers}
            overall = ("execution_failed" if "execution_failed" in states
                       else "invalid_query" if "invalid_query" in states else "ready")
            imported = {"format": kind, "message": selected.message}
            if isinstance(document, PdfDocument):
                imported["coverage"] = document.coverage()
            return {**data, "state": overall, "import": imported, "results": answers}
    except PdfError as exc:
        return {**data, "state": "import_failed", "reason": exc.code, "message": f"导入失败：{exc}", "results": []}
    except DocxError as exc:
        return {**data, "state": "import_failed", "message": f"导入失败：{exc}", "results": []}
    except (OSError, ValueError):
        return {**data, "state": "import_failed", "message": "导入失败：请检查本机文件或候选运行目录。", "results": []}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--query", action="append", required=True, help="Repeat this option for multiple queries.")
    parser.add_argument("--json", action="store_true")
    arg = parser.parse_args()
    result = run(arg.file, arg.query)
    if arg.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif "import" not in result:
        print(result["message"])
    else:
        print(result["import"]["message"])
        for item in result["results"]:
            print(f"\n问题：{item['query']}\n{item['message']}")
            for cite in item["citations"]:
                print(f"\n{cite['label']}\n{cite['match']['label']}\n{cite['source']}")
    return 2 if result["state"] != "ready" or any(
        x["state"] in ("invalid_query", "execution_failed") for x in result["results"]
    ) else 0


if __name__ == "__main__":
    raise SystemExit(main())

