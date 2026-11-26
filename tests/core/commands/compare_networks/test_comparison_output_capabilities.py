"""Comparison must not infer direction or sign from CSV row orientation."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from andrea.core.commands.compare_networks import compare_networks


def write_source(tmp_path: Path, *, frozen: bool = True) -> Path:
    source = tmp_path / "source"
    source.mkdir()
    definitions = {
        "undirected_unsigned": (False, "none", "scgenerai", "catalog"),
        "undirected_signed": (False, "signed", "ppcor", "catalog"),
        "directed_unsigned": (True, "none", "genie3", "catalog"),
        "directed_mixed": (True, "mixed", "scmtni", "catalog"),
        "external": (True, "none", "custom_external", "custom"),
    }
    tools = {
        "selected": list(definitions),
        "completed": list(definitions),
        "completed_contexts": {key: ["global"] for key in definitions},
        "catalog_tool_ids": {key: value[2] for key, value in definitions.items()},
        "tool_origins": {key: value[3] for key, value in definitions.items()},
    }
    if frozen:
        tools["output_capabilities"] = {
            key: {
                "directed": directed,
                "sign": sign,
                "catalog_tool_id": catalog_id,
                "tool_origin": origin,
            }
            for key, (directed, sign, catalog_id, origin) in definitions.items()
        }
    report = {
        "run_id": "analysis",
        "dataset": {"id": "sample", "gene_ids": ["G1", "G2", "G3"]},
        "status": "executed",
        "tools": tools,
        "outputs": {"merged_network_normalized": "merged_network_normalized.csv"},
    }
    (source / "run_report.json").write_text(json.dumps(report))
    with (source / "merged_network_normalized.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "source",
                "target",
                "score",
                "sign",
                "evidence",
                "context",
                "tool_id",
            ],
        )
        writer.writeheader()
        for tool, (_, sign, _, _) in definitions.items():
            writer.writerow(
                {
                    "source": "G1",
                    "target": "G2",
                    "score": 0.8,
                    "sign": "+" if sign != "none" else "?",
                    "evidence": "association",
                    "context": "global",
                    "tool_id": tool,
                }
            )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "id": "capabilities",
                "sources": [
                    {"source_id": "sample", "run_report": "source/run_report.json"}
                ],
            }
        )
    )
    return request


def test_comparison_levels_respect_frozen_catalog_and_external_capabilities(tmp_path):
    request = write_source(tmp_path)
    report = compare_networks(request_path=request, output_dir=tmp_path / "out")
    levels = {}
    for row in report["network_index"]:
        levels.setdefault(row["tool_id"], set()).add(row["level"])
    assert levels == {
        "undirected_unsigned": {"topology"},
        "undirected_signed": {"topology"},
        "directed_unsigned": {"topology", "directed"},
        "directed_mixed": {"topology", "directed", "signed"},
        "external": {"topology", "directed"},
    }
    index = {row["network_id"]: row for row in report["network_index"]}
    for row in report["distances"]:
        assert row["level"] in levels[index[row["network_a"]]["tool_id"]]
        assert row["level"] in levels[index[row["network_b"]]["tool_id"]]


def test_comparison_requires_frozen_output_capabilities(tmp_path):
    request = write_source(tmp_path, frozen=False)
    with pytest.raises(ValueError, match="output_capabilities"):
        compare_networks(request_path=request, output_dir=tmp_path / "out")


def test_invalid_present_capabilities_are_rejected(tmp_path):
    request = write_source(tmp_path)
    report_path = tmp_path / "source/run_report.json"
    report = json.loads(report_path.read_text())
    del report["tools"]["output_capabilities"]["external"]
    report_path.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="output_capabilities"):
        compare_networks(request_path=request, output_dir=tmp_path / "out")


def test_successful_empty_networks_are_retained_and_failed_runs_are_excluded(tmp_path):
    request = write_source(tmp_path)
    report_path = tmp_path / "source/run_report.json"
    source_report = json.loads(report_path.read_text())
    source_report["tools"]["completed"].remove("external")
    del source_report["tools"]["completed_contexts"]["external"]
    source_report["tools"]["failed"] = {"external": "execution failed"}
    report_path.write_text(json.dumps(source_report))
    network_path = tmp_path / "source/merged_network_normalized.csv"
    with network_path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        rows = [
            row for row in reader
            if row["tool_id"] not in {"external", "directed_unsigned"}
        ]
    with network_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    report = compare_networks(request_path=request, output_dir=tmp_path / "out")
    assert all(row["tool_id"] != "external" for row in report["network_index"])
    empty_rows = [
        row for row in report["network_index"]
        if row["tool_id"] == "directed_unsigned"
    ]
    assert {row["level"] for row in empty_rows} == {"directed", "topology"}
    assert all(row["n_edges"] == 0 for row in empty_rows)
    assert all(row["n_genes"] == 3 for row in report["network_index"])
    assert all(row["n_common_genes"] == 3 for row in report["distances"])


def test_zero_normalized_reported_edges_are_not_deleted(tmp_path):
    request = write_source(tmp_path)
    network_path = tmp_path / "source/merged_network_normalized.csv"
    with network_path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        rows = list(reader)
    rows[0]["score"] = "0"
    with network_path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    report = compare_networks(request_path=request, output_dir=tmp_path / "out")
    matching = [
        row for row in report["network_index"]
        if row["tool_id"] == rows[0]["tool_id"]
    ]
    assert matching
    assert all(row["n_edges"] == 1 for row in matching)


def test_candidate_domains_are_projected_before_topology_comparison():
    from andrea.core.commands.compare_networks.models import NetworkRow
    from andrea.core.commands.compare_networks.tables import aggregate_rows
    from andrea.core.commands.compare_networks.universe import ComparisonUniverse

    universe = ComparisonUniverse.from_dict({
        "gene_ids": ["G1", "G2", "G3"],
        "source_ids": ["G2"],
        "target_ids": ["G1", "G3"],
        "allow_self_edges": False,
        "scope": "evaluated",
    })
    rows = [NetworkRow("G1", "G2", 0.8, "+", "association", "global", "method")]
    assert aggregate_rows(rows, level="topology", universe=universe) == {
        ("G1", "G2"): 0.8
    }
    assert aggregate_rows(rows, level="directed", universe=universe) == {}
    assert aggregate_rows(rows, level="signed", universe=universe) == {}
    reverse = ComparisonUniverse.from_dict({
        **universe.to_dict(), "source_ids": ["G1"], "target_ids": ["G2"]
    })
    assert universe.allows("G1", "G2", "topology")
    assert reverse.allows("G1", "G2", "topology")
    assert not (universe.source_ids & reverse.source_ids)
