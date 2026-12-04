"""Execute event notebooks without changing source files or accepting partial retrieval."""

import argparse
import ast
import json
from pathlib import Path
import sys


NOTEBOOKS = {
    1: "01-foundry-iq/part1-standard-foundry-iq-kb.ipynb",
    2: "02-web-iq/part2-search-mcp-kb.ipynb",
    3: "03-fabric-iq/part3-fabric-iq-to-kb.ipynb",
    5: "05-combined-iq/part5-except-workiq-kb.ipynb",
}
SOURCES = {
    1: {"hrdocs-knowledge-source", "healthdocs-knowledge-source"},
    2: {"healthdocs-knowledge-source", "web-knowledge-source"},
    3: {"hrdocs-knowledge-source", "fabric-ontology-knowledge-source"},
    5: {
        "hrdocs-knowledge-source", "healthdocs-knowledge-source",
        "fabric-ontology-knowledge-source", "web-knowledge-source",
    },
}
COMPARISONS = {
    1: {"ignite-reasoning-comparison": ("reasoning", "reasoning_comparison")},
    2: {
        "ignite-scope-comparison": ("scope", "scope_comparison"),
        "ignite-auto-comparison": ("auto", "auto_comparison"),
    },
}


def verify_comparison(kind: str, payload) -> dict:
    if kind == "reasoning":
        if (not isinstance(payload, list) or len(payload) != 2
                or [row.get("effort") for row in payload] != ["low", "medium"]):
            raise RuntimeError("Both low and medium comparison results are required.")
        if any(not row.get("answer") or not row.get("reference_count")
               or not row.get("search_activity_count") for row in payload):
            raise RuntimeError("Reasoning comparison is missing answers, citations or query evidence.")
        return {"kind": kind, "status": "passed", "efforts": ["low", "medium"]}
    if kind == "scope":
        if not isinstance(payload, dict) or set(payload) != {"open", "scoped"}:
            raise RuntimeError("Both open and scoped Web IQ results are required.")
        if payload["scoped"].get("scope_applied") is not True:
            raise RuntimeError("Actual Web IQ Scope application was not verified.")
    elif kind == "auto":
        if not isinstance(payload, dict) or set(payload) != {"web", "lite", "advanced"}:
            raise RuntimeError("Web, Auto lite and Auto advanced results are all required.")
    else:
        raise ValueError("Unknown workshop comparison type.")
    if any(not row.get("evidence_count") or not row.get("citation_count") or not row.get("source_urls")
           for row in payload.values()):
        raise RuntimeError("Web IQ comparison is missing evidence or cited source URLs.")
    return {"kind": kind, "status": "passed", "modes": list(payload)}


def verify_retrieval(payload: dict, expected: set[str], *, also_queried: set[str] | frozenset[str] = frozenset()) -> dict:
    activities = payload.get("activity") or []
    references = payload.get("references") or []
    if any(activity.get("error") for activity in activities):
        raise RuntimeError("Retrieval contains a source error.")
    source_by_id = {activity["id"]: activity.get("knowledgeSourceName") for activity in activities}
    queried = set(source_by_id.values())
    referenced = {source_by_id.get(reference.get("activitySource")) for reference in references}
    missing_queries = (expected | also_queried) - queried
    missing_references = expected - referenced
    if missing_queries or missing_references:
        raise RuntimeError(
            f"Missing queried sources: {sorted(missing_queries)}. "
            f"Missing referenced sources: {sorted(missing_references)}."
        )
    answer = "\n".join(
        content.get("text", "")
        for message in payload.get("response") or []
        for content in message.get("content") or []
    )
    if not answer.strip():
        raise RuntimeError("Retrieval did not return an answer.")
    return {
        "status": "passed",
        "sources": sorted(expected),
        "reference_count": len(references),
        "answer_characters": len(answer),
    }


def retrieves_result(source: str) -> bool:
    tree = ast.parse(source)
    return any(
        isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "result" for target in node.targets)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr == "retrieve"
        for node in ast.walk(tree)
    )


def instrument_notebook(notebook, part: int):
    import nbformat

    cells = []
    checks = 0
    comparison_cells = set()
    for cell in notebook.cells:
        if cell.cell_type == "code" and "--repair-existing" in cell.source:
            cell.metadata.setdefault("tags", []).append("skip-execution")
        cells.append(cell)
        comparison = COMPARISONS.get(part, {}).get(cell.get("id"))
        if cell.cell_type == "code" and comparison:
            kind, variable = comparison
            comparison_cells.add(cell.id)
            cells.append(nbformat.v4.new_code_cell(
                "import sys\n"
                "sys.path.insert(0, str(repository_root / 'infra' / 'event'))\n"
                "from verify_notebooks import verify_comparison\n"
                f"comparison_check = verify_comparison({kind!r}, {variable})\n"
                "print('EVENT_COMPARISON_CHECK=' + json.dumps(comparison_check, sort_keys=True))\n"
            ))
        if cell.cell_type != "code" or not retrieves_result(cell.source):
            continue
        expected = SOURCES[part]
        if part == 1 and "file_kb_client.retrieve" in cell.source:
            expected = {"file-docs-knowledge-source"}
        checks += 1
        code = (
            "import sys\n"
            "sys.path.insert(0, str(repository_root / 'infra' / 'event'))\n"
            "from verify_notebooks import verify_retrieval\n"
            f"event_check = verify_retrieval(result.as_dict(), set({sorted(expected)!r}), "
            f"also_queried=set({['hrdocs-knowledge-source'] if part == 2 else []!r}))\n"
            "print('EVENT_RETRIEVAL_CHECK=' + json.dumps(event_check, sort_keys=True))\n"
        )
        cells.append(nbformat.v4.new_code_cell(code))
    if checks != (2 if part == 1 else 1):
        raise RuntimeError(f"Unexpected retrieval shape in Part {part}: {checks} checks.")
    if comparison_cells != set(COMPARISONS.get(part, {})):
        raise RuntimeError(f"Missing required Ignite comparison cells in Part {part}.")
    notebook.cells = cells
    return notebook


def run(root: Path, output: Path, parts: list[int], identity_scope: str) -> int:
    import nbformat
    from nbclient import NotebookClient
    from nbclient.exceptions import CellExecutionError, CellTimeoutError

    class InteractiveNotebookClient(NotebookClient):
        def process_message(self, msg, cell, cell_index):
            if msg.get("msg_type") == "stream":
                text = msg.get("content", {}).get("text", "")
                if "https://" in text and ("코드" in text or "enter the code" in text):
                    print(text, end="", flush=True)
            return super().process_message(msg, cell, cell_index)

    root = root.resolve()
    output = output.resolve()
    if output == root or output in root.parents or output.is_relative_to(root / "labs"):
        raise ValueError("Execution output must not overwrite the workspace or source notebooks.")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    report = {"identity_scope": identity_scope, "parts": {}, "status": "failed"}
    report_path = output / "notebook-report.json"
    for part in parts:
        path = root / "labs" / NOTEBOOKS[part]
        original = path.read_bytes()
        notebook = instrument_notebook(nbformat.read(path, as_version=4), part)
        executed_path = output / f"part{part}-executed.ipynb"
        try:
            InteractiveNotebookClient(
                notebook, timeout=600, kernel_name="python3",
                resources={"metadata": {"path": str(path.parent)}},
            ).execute()
        except (CellExecutionError, CellTimeoutError) as exc:
            report["parts"][str(part)] = {
                "status": "failed", "error_type": type(exc).__name__,
                "evidence": str(executed_path),
            }
            print(f"FAIL Part {part}: {type(exc).__name__}. See private execution evidence.", file=sys.stderr)
            nbformat.write(notebook, executed_path)
            executed_path.chmod(0o600)
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            report_path.chmod(0o600)
            return 1
        finally:
            if path.read_bytes() != original:
                raise RuntimeError(f"Source notebook changed during execution: Part {part}")
        checks = []
        comparisons = []
        for cell in notebook.cells:
            for item in cell.get("outputs", []):
                for line in item.get("text", "").splitlines():
                    if line.startswith("EVENT_RETRIEVAL_CHECK="):
                        checks.append(json.loads(line.split("=", 1)[1]))
                    if line.startswith("EVENT_COMPARISON_CHECK="):
                        comparisons.append(json.loads(line.split("=", 1)[1]))
        if len(checks) != (2 if part == 1 else 1):
            raise RuntimeError(f"Part {part} did not produce the expected retrieval evidence.")
        if {item["kind"] for item in comparisons} != {
            kind for kind, _ in COMPARISONS.get(part, {}).values()
        }:
            raise RuntimeError(f"Part {part} did not execute all required Ignite comparisons.")
        nbformat.write(notebook, executed_path)
        executed_path.chmod(0o600)
        skipped = [index for index, cell in enumerate(notebook.cells)
                   if "skip-execution" in cell.get("metadata", {}).get("tags", [])]
        report["parts"][str(part)] = {"status": "passed", "retrievals": checks,
                                     "comparisons": comparisons,
                                     "skipped_optional_repair_cells": skipped}
        print(f"PASS Part {part}: all required sources returned references and a nonempty answer.")
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        report_path.chmod(0o600)
    report["status"] = "passed"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--parts", type=int, nargs="+", choices=NOTEBOOKS, default=[1, 2, 3, 5])
    parser.add_argument("--identity-scope", choices=["operator", "participant"], required=True)
    args = parser.parse_args()
    return run(args.root, args.output, args.parts, args.identity_scope)


if __name__ == "__main__":
    sys.exit(main())
