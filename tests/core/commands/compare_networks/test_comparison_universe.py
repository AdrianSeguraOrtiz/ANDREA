"""Declared candidate universes remain independent of inferred graph density."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from andrea.core.commands.compare_networks import compare_networks
from andrea.core.commands.compare_networks.models import MERGED_NETWORK_REQUIRED_COLUMNS
from andrea.core.commands.compare_networks.store import edge_variability


GENES = ["G1", "G2", "G3", "isolated"]
FINGERPRINT = {"algorithm": "sha256", "value": "a" * 64}


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def make_source(
    root: Path,
    source_id: str,
    edges: dict[str, list[tuple[str, str, float]]],
    *,
    candidates: tuple[list[str], list[str]] | None = None,
    allow_self_edges: bool = False,
) -> dict:
    directory = root / source_id
    directory.mkdir()
    with (directory / "merged_network_normalized.csv").open("w") as handle:
        writer = csv.DictWriter(handle, fieldnames=MERGED_NETWORK_REQUIRED_COLUMNS)
        writer.writeheader()
        for tool_id, rows in edges.items():
            writer.writerows(
                dict(
                    source=source,
                    target=target,
                    score=score,
                    sign="+",
                    evidence="test",
                    context="global",
                    tool_id=tool_id,
                )
                for source, target, score in rows
            )
    report = {
        "run_id": source_id,
        "status": "executed",
        "dataset": {
            "id": "gui_dataset",
            "fingerprint": FINGERPRINT,
            "gene_ids": GENES,
            "genes": len(GENES),
        },
        "tools": {
            "selected": list(edges),
            "completed": list(edges),
            "completed_contexts": {tool: ["global"] for tool in edges},
            "catalog_tool_ids": {tool: tool for tool in edges},
            "tool_origins": {tool: "catalog" for tool in edges},
            "output_capabilities": {
                tool: {
                    "catalog_tool_id": tool,
                    "tool_origin": "catalog",
                    "directed": True,
                    "sign": "signed",
                }
                for tool in edges
            },
        },
        "outputs": {"merged_network_normalized": "merged_network_normalized.csv"},
    }
    write_json(directory / "run_report.json", report)
    source = {"source_id": source_id, "run_report": f"{source_id}/run_report.json"}
    if candidates is not None:
        write_json(
            directory / "evaluation_report.json",
            {
                "inputs": {
                    "inference_run_id": source_id,
                    "inference_dataset_fingerprint": FINGERPRINT,
                    "ground_truth_dataset_id": "different_benchmark_name",
                },
                "ground_truth": {
                    "candidate_space": {
                        "gene_ids": GENES,
                        "source_ids": candidates[0],
                        "target_ids": candidates[1],
                        "allow_self_edges": allow_self_edges,
                    }
                },
                "metrics": [
                    {
                        "tool_id": tool,
                        "context": "global",
                        "level": level,
                        "status": "ok",
                        "n_truth_edges": 2,
                    }
                    for tool in edges
                    for level in ("topology", "directed", "signed")
                ],
            },
        )
        source["evaluation_report"] = f"{source_id}/evaluation_report.json"
    return source


def compare(root: Path, sources: list[dict], name: str = "comparison") -> dict:
    request = root / f"{name}.json"
    write_json(request, {"schema_version": "1.0", "id": name, "sources": sources})
    return compare_networks(request_path=request, output_dir=root / name)


def edges_from_report(root: Path, report: dict, name: str = "comparison") -> list[dict]:
    with (root / name / report["outputs"]["edge_scores_csv"]).open() as handle:
        return list(csv.DictReader(handle))


def test_sparse_or_empty_third_tool_does_not_change_pair_distances(
    tmp_path: Path,
) -> None:
    edges = {
        "a": [("G1", "G2", 1.0), ("G2", "G3", 0.6)],
        "b": [("G1", "G2", 0.4), ("G3", "G2", 1.0)],
    }
    source = make_source(tmp_path, "source", edges, candidates=(GENES, GENES))
    before = compare(tmp_path, [source], "before")
    report_path = tmp_path / "source/run_report.json"
    run = json.loads(report_path.read_text())
    for tool in ("sparse", "empty"):
        run["tools"]["selected"].append(tool)
        run["tools"]["completed"].append(tool)
        run["tools"]["completed_contexts"][tool] = ["global"]
        run["tools"]["catalog_tool_ids"][tool] = tool
        run["tools"]["tool_origins"][tool] = "catalog"
        run["tools"]["output_capabilities"][tool] = {
            "catalog_tool_id": tool,
            "tool_origin": "catalog",
            "directed": True,
            "sign": "signed",
        }
    write_json(report_path, run)
    with (tmp_path / "source/merged_network_normalized.csv").open("a") as handle:
        csv.writer(handle).writerow(["G1", "G2", 1, "+", "test", "global", "sparse"])
    after = compare(tmp_path, [source], "after")
    pair_rows = [
        row
        for row in after["distances"]
        if "::a::" in row["network_a"] and "::b::" in row["network_b"]
    ]
    assert pair_rows == before["distances"]
    assert all(row["n_common_genes"] == 4 for row in pair_rows)
    assert all(row["n_genes"] == 4 for row in after["network_index"])
    assert all(
        row["n_edges"] == 0
        for row in after["network_index"]
        if row["tool_id"] == "empty"
    )


def test_evaluated_candidates_apply_after_topology_projection(tmp_path: Path) -> None:
    source = make_source(
        tmp_path,
        "source",
        {
            "a": [("G2", "G1", 0.8), ("G2", "G3", 1), ("G1", "G3", 0)],
            "b": [("G1", "G2", 0.8), ("G1", "G3", 0)],
        },
        candidates=(["G1"], GENES),
    )
    report = compare(tmp_path, [source])
    rows = edges_from_report(tmp_path, report)
    a_topology = {
        row["edge_key"]
        for row in rows
        if row["tool_id"] == "a" and row["level"] == "topology"
    }
    a_directed = {
        row["edge_key"]
        for row in rows
        if row["tool_id"] == "a" and row["level"] == "directed"
    }
    assert a_topology == {"G1|G2", "G1|G3"}
    assert a_directed == {"G1|G3"}
    overlap = next(
        row
        for row in report["distances"]
        if row["level"] == "topology"
        and row["distance_metric"] == "rank_overlap_distance_at_truth_count"
    )
    assert float(overlap["distance"]) == 0
    assert report["sources"][0]["comparison_universe"]["scope"] == "evaluated"
    # Frozen reports and networks are sufficient to reproduce the comparison.
    frozen_request = tmp_path / "comparison" / report["outputs"]["comparison_request"]
    repeated = compare_networks(
        request_path=frozen_request, output_dir=tmp_path / "repeat"
    )
    assert repeated["distances"] == report["distances"]


@pytest.mark.parametrize(
    "evaluated,allow_self,expected",
    [(False, False, 1), (True, False, 1), (True, True, 2)],
)
def test_self_edges_follow_declared_scope(
    tmp_path: Path, evaluated: bool, allow_self: bool, expected: int
) -> None:
    source = make_source(
        tmp_path,
        "source",
        {"a": [("G1", "G1", 1), ("G2", "G3", 0.5)]},
        candidates=(GENES, GENES) if evaluated else None,
        allow_self_edges=allow_self,
    )
    report = compare(tmp_path, [source])
    assert all(row["n_edges"] == expected for row in report["network_index"])
    assert report["sources"][0]["comparison_universe"]["scope"] == (
        "evaluated" if evaluated else "dataset"
    )


def test_interactive_cross_source_domains_project_before_intersection(
    tmp_path: Path,
) -> None:
    left = make_source(
        tmp_path,
        "left",
        {"a": [("G1", "G2", 0.9), ("G1", "G3", 1)]},
        candidates=(["G1"], GENES),
    )
    right = make_source(
        tmp_path,
        "right",
        {"b": [("G2", "G1", 0.3), ("G2", "G3", 1)]},
        candidates=(["G2"], GENES),
    )
    report = compare(tmp_path, [left, right])
    payload = edge_variability(
        tmp_path / "comparison" / report["outputs"]["comparison_sqlite"],
        selected_networks=[
            {"source_id": "left", "tool_id": "a", "context": "global"},
            {"source_id": "right", "tool_id": "b", "context": "global"},
        ],
        limit=100,
    )
    topology = next(item for item in payload["levels"] if item["level"] == "topology")
    directed = next(item for item in payload["levels"] if item["level"] == "directed")
    assert topology["common_genes"] == 4
    assert [row["edge_key"] for row in topology["rows"]] == ["G1|G2"]
    assert directed["rows"] == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("inference_run_id", "another_run"),
        ("inference_dataset_fingerprint", {"algorithm": "sha256", "value": "b" * 64}),
    ],
)
def test_evaluation_must_belong_to_inference(
    tmp_path: Path, field: str, value: str | dict
) -> None:
    source = make_source(tmp_path, "source", {"a": []}, candidates=(GENES, GENES))
    path = tmp_path / "source/evaluation_report.json"
    report = json.loads(path.read_text())
    report["inputs"][field] = value
    write_json(path, report)
    with pytest.raises(ValueError, match=field):
        compare(tmp_path, [source])


@pytest.mark.parametrize("report_kind", ["run", "evaluation"])
@pytest.mark.parametrize(
    "fingerprint",
    [
        None,
        "sha256:" + "a" * 64,
        {"algorithm": "md5", "value": "a" * 64},
        {"algorithm": "sha256", "value": "invalid"},
    ],
)
def test_comparison_requires_canonical_dataset_fingerprints(
    tmp_path: Path, report_kind: str, fingerprint: object
) -> None:
    source = make_source(tmp_path, "source", {"a": []}, candidates=(GENES, GENES))
    path = tmp_path / "source" / f"{report_kind}_report.json"
    report = json.loads(path.read_text())
    if report_kind == "run":
        report["dataset"]["fingerprint"] = fingerprint
    else:
        report["inputs"]["inference_dataset_fingerprint"] = fingerprint
    write_json(path, report)
    with pytest.raises(ValueError, match="fingerprint"):
        compare(tmp_path, [source])


@pytest.mark.parametrize("gene_ids", [None, [], ["G1", "G1"], [" G1"]])
def test_missing_or_invalid_declared_universe_is_rejected(
    tmp_path: Path, gene_ids: list | None
) -> None:
    source = make_source(tmp_path, "source", {"a": [("G1", "G2", 1)]})
    path = tmp_path / "source/run_report.json"
    report = json.loads(path.read_text())
    report["dataset"]["gene_ids"] = gene_ids
    write_json(path, report)
    with pytest.raises(ValueError, match="gene_ids"):
        compare(tmp_path, [source])


def test_network_cannot_introduce_genes_outside_dataset(tmp_path: Path) -> None:
    source = make_source(tmp_path, "source", {"a": [("G1", "unknown", 1)]})
    with pytest.raises(ValueError, match="outside run_report.dataset.gene_ids"):
        compare(tmp_path, [source])
