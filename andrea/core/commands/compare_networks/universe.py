"""Declared candidate domains shared by all network-comparison views."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ComparisonUniverse:
    """Dataset genes and the directed candidates before level projection.

    Topology projects each domain to unordered pairs. In particular, intersecting
    two topology domains must test each domain independently: their admissible
    orientations may differ even when they contain the same unordered pair.
    """

    gene_ids: frozenset[str]
    source_ids: frozenset[str]
    target_ids: frozenset[str]
    allow_self_edges: bool
    scope: str

    @classmethod
    def from_dict(
        cls, payload: Any, *, label: str = "comparison universe"
    ) -> ComparisonUniverse:
        if not isinstance(payload, dict):
            raise ValueError(f"{label} must be an object")
        identifiers: dict[str, frozenset[str]] = {}
        for field in ("gene_ids", "source_ids", "target_ids"):
            values = payload.get(field)
            if (
                not isinstance(values, list)
                or not values
                or not all(
                    isinstance(value, str) and bool(value) and value == value.strip()
                    for value in values
                )
                or len(set(values)) != len(values)
            ):
                raise ValueError(
                    f"{label}.{field} must be a non-empty array of unique "
                    "gene identifiers without surrounding whitespace"
                )
            identifiers[field] = frozenset(values)
        for field in ("source_ids", "target_ids"):
            if not identifiers[field] <= identifiers["gene_ids"]:
                raise ValueError(f"{label}.{field} must be a subset of gene_ids")
        if not isinstance(payload.get("allow_self_edges"), bool):
            raise ValueError(f"{label}.allow_self_edges must be a boolean")
        scope = payload.get("scope")
        if not isinstance(scope, str) or scope not in {"dataset", "evaluated"}:
            raise ValueError(f"{label}.scope must be 'dataset' or 'evaluated'")
        return cls(
            **identifiers,
            allow_self_edges=payload["allow_self_edges"],
            scope=scope,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "gene_ids": sorted(self.gene_ids),
            "source_ids": sorted(self.source_ids),
            "target_ids": sorted(self.target_ids),
            "allow_self_edges": self.allow_self_edges,
            "scope": self.scope,
        }

    def allows(self, source: str, target: str, level: str) -> bool:
        if level not in {"topology", "directed", "signed"}:
            raise ValueError(f"Unknown comparison level: {level}")
        if source not in self.gene_ids or target not in self.gene_ids:
            return False
        if source == target and not self.allow_self_edges:
            return False
        forward = source in self.source_ids and target in self.target_ids
        return forward or (
            level == "topology"
            and target in self.source_ids
            and source in self.target_ids
        )
