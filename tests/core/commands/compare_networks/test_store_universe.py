from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from andrea.core.commands.compare_networks.store import (
    edge_variability,
    write_comparison_store,
)


def _domain(
    *, sources: list[str] | None = None, targets: list[str] | None = None
) -> dict:
    genes = ["G1", "G2", "G3", "isolated"]
    return {
        "scope": "evaluated" if sources is not None else "dataset",
        "gene_ids": genes,
        "source_ids": genes if sources is None else sources,
        "target_ids": genes if targets is None else targets,
        "allow_self_edges": False,
    }


def _network(source_id: str, tool_id: str, level: str) -> dict:
    return {
        "network_id": f"{source_id}:{tool_id}:{level}",
        "source_id": source_id,
        "run_id": source_id,
        "tool_id": tool_id,
        "catalog_tool_id": tool_id,
        "context": "global",
        "level": level,
        "n_genes": "4",
        "n_edges": "1",
    }


def _edge(network: dict, source: str, target: str, score: float) -> dict:
    return {
        "network_id": network["network_id"],
        "edge_key": f"{source}|{target}",
        "source": source,
        "target": target,
        "sign": "",
        "score": score,
    }


class ComparisonStoreUniverseTests(unittest.TestCase):
    def _write(
        self, path: Path, networks: list[dict], edges: list[dict], domains: dict
    ) -> None:
        write_comparison_store(
            path,
            network_index=networks,
            edge_scores=edges,
            distances=[],
            distance_coordinates=[],
            evaluation_metrics=[],
            source_universes=domains,
        )

    def _explore(self, path: Path, networks: list[dict], level: str) -> dict:
        payload = edge_variability(
            path,
            selected_networks=[
                {key: network[key] for key in ("source_id", "tool_id", "context")}
                for network in networks
            ],
            limit=100,
        )
        return next(result for result in payload["levels"] if result["level"] == level)

    def test_isolated_genes_empty_network_and_reported_zero_survive_exploration(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "comparison.sqlite"
            networks = [
                _network("s1", "a", "directed"),
                _network("s1", "b", "directed"),
            ]
            networks[1]["n_edges"] = "0"
            self._write(
                path,
                networks,
                [_edge(networks[0], "G1", "G2", 0.0)],
                {"s1": _domain()},
            )
            result = self._explore(path, networks, "directed")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["common_genes"], 4)
            self.assertEqual(result["comparable_edges"], 1)
            self.assertIsNotNone(result["rows"][0]["raw"][0])
            self.assertIsNone(result["rows"][0]["raw"][1])
            with sqlite3.connect(path) as connection:
                payload = connection.execute(
                    "SELECT comparison_universe FROM source_domains WHERE source_id = 's1'"
                ).fetchone()[0]
            self.assertEqual(json.loads(payload), _domain())

    def test_cross_source_topology_projects_each_domain_before_intersection(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "comparison.sqlite"
            domains = {
                "s1": _domain(sources=["G1"], targets=["G2"]),
                "s2": _domain(sources=["G2"], targets=["G1"]),
            }
            topology = [
                _network("s1", "a", "topology"),
                _network("s2", "b", "topology"),
            ]
            directed = [
                _network("s1", "a", "directed"),
                _network("s2", "b", "directed"),
            ]
            self._write(
                path,
                topology + directed,
                [
                    _edge(topology[0], "G1", "G2", 0.9),
                    _edge(topology[1], "G1", "G2", 0.5),
                    _edge(directed[0], "G1", "G2", 0.9),
                    _edge(directed[1], "G2", "G1", 0.5),
                ],
                domains,
            )
            self.assertEqual(
                self._explore(path, topology, "topology")["comparable_edges"], 1
            )
            self.assertEqual(
                self._explore(path, directed, "directed")["comparable_edges"], 0
            )

    def test_cross_source_candidates_are_checked_against_every_declared_domain(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "comparison.sqlite"
            networks = [
                _network("s1", "a", "directed"),
                _network("s2", "b", "directed"),
            ]
            self._write(
                path,
                networks,
                [
                    _edge(networks[0], "G1", "G2", 0.9),
                    _edge(networks[0], "G1", "G3", 0.5),
                    _edge(networks[1], "G1", "G2", 0.2),
                    _edge(networks[1], "G2", "G3", 0.4),
                ],
                {
                    "s1": _domain(sources=["G1"], targets=["G2", "G3"]),
                    "s2": _domain(sources=["G1", "G2"], targets=["G2"]),
                },
            )
            result = self._explore(path, networks, "directed")
            self.assertEqual(result["common_genes"], 4)
            self.assertEqual(result["comparable_edges"], 1)
            self.assertEqual(result["rows"][0]["raw"][0]["target"], "G2")

    def test_store_requires_declared_source_universes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "Missing comparison universe.*s1"):
                self._write(
                    Path(tmp) / "comparison.sqlite",
                    [_network("s1", "a", "directed")],
                    [],
                    {},
                )


if __name__ == "__main__":
    unittest.main()
