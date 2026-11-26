#!/usr/bin/env python3
"""Pinned GeneSNAKE ODE simulation through ANDREA's existing simulator contract."""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import importlib
import json
import math
import os
import platform
import random
import re
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

UPSTREAM_COMMIT = "87092e52d0ff2d71450a779bcb2981fb99d1aad5"
DEFAULT_PARAMS = {
    "network_source": "fflatt",
    "num_genes": 50,
    "average_degree": 2.328,
    "network": {
        "self_loops": False,
        "fflatt": {
            "edge_bias": 0.6,
            "ffl_enriched": True,
            "no_cycles": True,
            "other_motif_depletion": True,
            "shuffled": False,
        },
        "dag": {"single_component": True, "sign_bias": 0.8},
        "scalefree": {"alpha": 1.2, "activation_probability": 0.62},
    },
    "experiment_type": "ts",
    "time_points": 34,
    "draw_pattern": "linear",
    "include_control": False,
    "perturbation": {
        "scheme": "targeted",
        "effect": 0.5,
        "replicates": 3,
        "experiments": None,
        "noise": 0.0,
        "multipert": 2,
        "targets": [],
        "sign": -1,
    },
    "noise_model": "normal",
    "snr": 5.0,
    "rnaseq_snr": "medium",
    "model_parameters": {
        "start_rna": {"low_exp": 5.0, "high_exp": 10.0},
        "start_prot": {"low_exp": 5.0, "high_exp": 10.0},
        "max_rna_exp": {"Emin": 1.0, "Emax": 1.0},
        "max_prot_exp": {"Emin": 1.0, "Emax": 1.0},
        "hill_coef": {"Emin": 2, "Emax": 4},
        "combinations": {"max_comb": 2, "comb_prob": 0.5},
        "alphas": {"mina": 0.9, "maxa": 1.0},
        "dis_const": {"Emin": 0.5, "Emax": 0.8},
        "lambda_RNA": {"Emin": 0.7, "Emax": 0.8},
        "lambda_prot": {"Emin": 0.7, "Emax": 0.8},
    },
}
EXTRA_KEYS = [
    "groups",
    "column_descriptors",
    "column_phenotypes",
    "cluster_identities",
    "enrichment_background",
    "interventions",
    "lineage_tree",
    "pseudotime",
    "prior_grn",
    "tf_list",
    "prior_grn_by_group",
    "spatial_coordinates",
    "chromatin_accessibility",
    "chromatin_regions",
    "cell_cell_interactions",
]
SUPPORTED_EXTRAS = {
    "column_descriptors",
    "interventions",
    "tf_list",
    "prior_grn",
    "enrichment_background",
}
NATIVE_OUTPUTS = {
    "network_matrix",
    "noise_free_expression",
    "perturbation_matrix",
    "model_state",
}


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(data, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
    )
    temporary.replace(path)


def progress(out: Path, status: str, phase: str, message: str, **details: Any) -> None:
    payload = {
        "schema_version": "1.0",
        "status": status,
        "phase": phase,
        "message": message,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if details:
        payload["details"] = details
    if status == "completed":
        payload["percent"] = 100
    write_json(out / "progress.json", payload)


def merge_params(base: dict, supplied: dict, prefix: str = "params") -> dict:
    if not isinstance(supplied, dict):
        raise ValueError(f"{prefix} must be an object.")
    unknown = set(supplied) - set(base)
    if unknown:
        raise ValueError(f"Unknown {prefix} fields: {sorted(unknown)}")
    result = copy.deepcopy(base)
    for key, value in supplied.items():
        result[key] = (
            merge_params(base[key], value, f"{prefix}.{key}")
            if isinstance(base[key], dict)
            else value
        )
    return result


def number(
    value: Any,
    name: str,
    minimum: float | None = None,
    maximum: float | None = None,
    *,
    integer: bool = False,
    positive: bool = False,
) -> float | int:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be finite numeric data.")
    if integer and int(value) != value:
        raise ValueError(f"{name} must be an integer.")
    if (
        minimum is not None
        and value < minimum
        or maximum is not None
        and value > maximum
    ):
        raise ValueError(f"{name} is outside its supported range.")
    if positive and value <= 0:
        raise ValueError(f"{name} must be positive.")
    return int(value) if integer else float(value)


def boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be boolean.")
    return value


def normalize_params(raw: dict) -> dict:
    p = merge_params(DEFAULT_PARAMS, raw)
    if p["network_source"] not in {"fflatt", "dag", "random", "scalefree", "input_tsv"}:
        raise ValueError("Unsupported network_source.")
    p["num_genes"] = number(p["num_genes"], "num_genes", 2, integer=True)
    p["average_degree"] = number(p["average_degree"], "average_degree", positive=True)
    n, degree = p["num_genes"], p["average_degree"]
    if p["network_source"] == "dag" and degree > (n - 1) / 2:
        raise ValueError(
            "DAG average_degree must not exceed (num_genes-1)/2; the native sampler cannot realize more edges."
        )
    if p["network_source"] == "random" and not 0 < 2 * round(degree) < n:
        raise ValueError(
            "Random network requires 0 < 2*round(average_degree) < num_genes."
        )
    if p["network_source"] == "scalefree" and not 1 <= degree <= 1 + (n - 1) / 2:
        raise ValueError(
            "Scale-free average_degree includes the intrinsic diagonal and must be in [1,1+(num_genes-1)/2]; native edges cannot use both directions of a pair."
        )
    net = p["network"]
    boolean(net["self_loops"], "network.self_loops")
    for key in ("ffl_enriched", "no_cycles", "other_motif_depletion", "shuffled"):
        boolean(net["fflatt"][key], f"network.fflatt.{key}")
    number(net["fflatt"]["edge_bias"], "network.fflatt.edge_bias", 0, 1)
    boolean(net["dag"]["single_component"], "network.dag.single_component")
    number(net["dag"]["sign_bias"], "network.dag.sign_bias", 0, 1)
    number(net["scalefree"]["alpha"], "network.scalefree.alpha")
    number(
        net["scalefree"]["activation_probability"],
        "network.scalefree.activation_probability",
        0,
        1,
    )
    if p["experiment_type"] not in {"ss", "ts"}:
        raise ValueError("experiment_type must be ss or ts, bound by scenario axes.")
    p["time_points"] = number(p["time_points"], "time_points", 2, 10000, integer=True)
    if p["draw_pattern"] not in {"linear", "log"}:
        raise ValueError("draw_pattern must be linear or log.")
    boolean(p["include_control"], "include_control")
    pert = p["perturbation"]
    if pert["scheme"] not in {"diag", "targeted", "multi", "random", "combined"}:
        raise ValueError(
            "Unsupported perturbation scheme; native all is excluded because its implementation does not preserve the documented design."
        )
    pert["replicates"] = number(
        pert["replicates"], "perturbation.replicates", 1, integer=True
    )
    if pert["experiments"] is not None:
        pert["experiments"] = number(
            pert["experiments"], "perturbation.experiments", 1, integer=True
        )
    pert["multipert"] = number(
        pert["multipert"], "perturbation.multipert", 1, integer=True
    )
    if pert["scheme"] in {"multi", "random", "combined"}:
        minimum = 2 if pert["scheme"] == "multi" else 1
        if not minimum <= pert["multipert"] <= n:
            raise ValueError(
                f"{pert['scheme']} requires {minimum} <= multipert <= num_genes."
            )
    number(pert["noise"], "perturbation.noise", 0)
    if pert["sign"] not in {-1, 1} or isinstance(pert["sign"], bool):
        raise ValueError("perturbation.sign must be -1 or 1.")
    effect = pert["effect"]
    if isinstance(effect, list):
        if len(effect) != 2:
            raise ValueError(
                "perturbation.effect must be a scalar or [minimum,maximum]."
            )
        lo, hi = [number(v, "perturbation.effect", 0, 1) for v in effect]
        if not lo < hi:
            raise ValueError(
                "Effect interval requires minimum < maximum; use a scalar for a fixed effect."
            )
    else:
        lo = hi = number(effect, "perturbation.effect", 0, 1)
    effect_can_be_nonzero = hi > 0.005 if isinstance(effect, list) else hi > 0
    if (
        pert["scheme"] in {"multi", "random"}
        and not effect_can_be_nonzero
        and pert["noise"] <= 0.005
    ):
        raise ValueError(
            "multi/random cannot fill their native design when effect and rounded perturbation noise are always zero."
        )
    if not isinstance(pert["targets"], list):
        raise ValueError(
            "perturbation.targets must be an array of gene IDs or arrays of gene IDs."
        )
    if p["noise_model"] not in {
        "normal",
        "log_normal",
        "normal_with_log_normal",
        "rnaseq",
    }:
        raise ValueError("Unsupported noise_model.")
    number(p["snr"], "snr", positive=True)
    if p["rnaseq_snr"] not in {"very_low", "low", "medium", "high", "very_high"}:
        raise ValueError("Unsupported rnaseq_snr preset.")
    for key, bounds in p["model_parameters"].items():
        if key == "combinations":
            bounds["max_comb"] = number(
                bounds["max_comb"], "combinations.max_comb", 1, integer=True
            )
            number(bounds["comb_prob"], "combinations.comb_prob", 0, 1)
            continue
        low_key, high_key = (
            ("low_exp", "high_exp")
            if key.startswith("start_")
            else (("mina", "maxa") if key == "alphas" else ("Emin", "Emax"))
        )
        low = number(bounds[low_key], f"{key}.{low_key}", 0, integer=key == "hill_coef")
        high = number(
            bounds[high_key], f"{key}.{high_key}", 0, integer=key == "hill_coef"
        )
        strict = key not in {"max_rna_exp", "max_prot_exp"}
        if low > high or strict and low == high:
            raise ValueError(
                f"Invalid generator range for {key}; upper bound must {'exceed' if strict else 'not precede'} lower bound."
            )
        if key == "hill_coef" and low < 2:
            raise ValueError("hill_coef minimum must be >=2; Emax is exclusive.")
        if key == "dis_const" and low <= 0:
            raise ValueError(f"{key} requires positive values for a valid native ODE.")
    return p


def validate_request(request: dict, p: dict) -> tuple[set[str], set[str], int]:
    if (
        request.get("schema_version") != "1.0"
        or request.get("simulator_id") != "genesnake"
    ):
        raise ValueError("Expected current GeneSNAKE simulator-run-request contract.")
    axes = {
        "measurement": "rna_expression",
        "resolution": "bulk",
        "column_kind": (
            "timepoints" if p["experiment_type"] == "ts" else "perturbations"
        ),
        "experimental_design": (
            "time_series" if p["experiment_type"] == "ts" else "perturbational"
        ),
    }
    if request.get("data_axes") != axes:
        raise ValueError(
            "Scenario axes and experiment_type must select the same supported bulk capability."
        )
    if set(request.get("truth_requirements", {}).get("contexts", [])) != {"global"}:
        raise ValueError("GeneSNAKE supports native global regulatory truth only.")
    extras = set(request.get("effective_extras", []))
    if "tf_list" not in extras:
        raise ValueError("effective_extras must include required extra tf_list.")
    if "column_descriptors" not in extras:
        raise ValueError(
            "effective_extras must include required extra column_descriptors."
        )
    if extras - SUPPORTED_EXTRAS:
        raise ValueError(
            f"Unsupported GeneSNAKE extras: {sorted(extras - SUPPORTED_EXTRAS)}"
        )
    outputs = set(request.get("native_outputs", []))
    if outputs - NATIVE_OUTPUTS:
        raise ValueError(
            f"Unsupported native outputs: {sorted(outputs - NATIVE_OUTPUTS)}"
        )
    number(request.get("seed"), "seed", 0, 4294967295, integer=True)
    threads = number(
        request.get("runtime_resources", {}).get("threads", 1),
        "threads",
        1,
        integer=True,
    )
    mounted = request.get("mounted_inputs", {})
    if set(mounted) - {"regulatory_network"}:
        raise ValueError("Unsupported simulator-side input.")
    if p["network_source"] == "input_tsv" and not mounted.get("regulatory_network"):
        raise ValueError("network_source=input_tsv requires regulatory_network.")
    return extras, outputs, threads


def load_input_network(path: Path) -> tuple[list[str], np.ndarray]:
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not {"target", "regulator", "effect"} <= set(reader.fieldnames or []):
            raise ValueError(
                "regulatory_network requires target, regulator and effect columns."
            )
        rows = list(reader)
    genes: list[str] = []
    edges: dict[tuple[str, str], float] = {}
    for row in rows:
        source, target = row["regulator"], row["target"]
        for gene in (source, target):
            if not gene or not gene.strip() or any(c in gene for c in "\t\r\n\0"):
                raise ValueError("Gene IDs must be nonempty single-line values.")
            if gene not in genes:
                genes.append(gene)
        key = source, target
        if key in edges:
            raise ValueError(f"Duplicate regulatory_network edge: {key!r}")
        try:
            weight = float(row["effect"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Network effect must be numeric.") from exc
        if not math.isfinite(weight):
            raise ValueError("Network effects must be finite.")
        edges[key] = weight
    if len(genes) < 2:
        raise ValueError("At least two network genes are required.")
    lookup = {gene: i for i, gene in enumerate(genes)}
    matrix = np.zeros((len(genes), len(genes)))
    for (source, target), value in edges.items():
        matrix[lookup[source], lookup[target]] = value
    return genes, matrix


def create_network(gs: Any, p: dict, request: dict, threads: int):
    import pandas as pd

    n, degree, opts = p["num_genes"], p["average_degree"], p["network"]
    source = p["network_source"]
    if source == "input_tsv":
        genes, matrix = load_input_network(
            Path(request["mounted_inputs"]["regulatory_network"])
        )
        if len(genes) != n:
            raise ValueError(
                "num_genes must match the regulatory_network gene universe."
            )
    else:
        if source == "fflatt":
            ffl = opts["fflatt"]
            network = gs.grn.make_FFLATTnetwork(
                NETWORK_SIZE=n,
                SPARSITY=degree,
                RANDOM_SEED=int(request["seed"]),
                FFL_ENRICHED=int(ffl["ffl_enriched"]),
                NO_CYCLES=int(ffl["no_cycles"]),
                OTHER_MOTIF_DEPLETION=int(ffl["other_motif_depletion"]),
                SHUFFLED=int(ffl["shuffled"]),
                N_CORES_TO_USE=threads,
                self_loops=opts["self_loops"],
                edge_bias=ffl["edge_bias"],
            )
        elif source == "dag":
            network = gs.grn.make_DAG(
                n,
                degree,
                self_loops=opts["self_loops"],
                single_comp=opts["dag"]["single_component"],
                sign_bias=opts["dag"]["sign_bias"],
            )
        elif source == "random":
            network = gs.grn.make_random(n, degree, self_loops=opts["self_loops"])
        else:
            network = gs.grn.make_scalefree(
                n,
                degree,
                alpha=opts["scalefree"]["alpha"],
                pasign=opts["scalefree"]["activation_probability"],
            )
        genes = [str(gene) for gene in network.index]
        if genes != list(network.columns):
            raise ValueError("Native network row and column identities differ.")
        matrix = network.to_numpy(dtype=float)
    if matrix.shape != (n, n) or len(set(genes)) != n or not np.isfinite(matrix).all():
        raise ValueError("Native network dimensions/identifiers/weights are invalid.")
    # Public IDs never enter the native executable Python expressions.
    internal = [f"G{i + 1}" for i in range(n)]
    return genes, matrix, pd.DataFrame(matrix, index=internal, columns=internal)


def perturbation_arguments(
    p: dict, genes: list[str], matrix: np.ndarray
) -> tuple[dict, list]:
    pert = p["perturbation"]
    targets = copy.deepcopy(pert["targets"])
    if pert["scheme"] == "targeted" and not targets:
        outgoing = matrix != 0
        np.fill_diagonal(outgoing, False)
        degrees = outgoing.sum(axis=1)
        if not np.any(degrees):
            raise ValueError(
                "Automatic target selection requires an outgoing regulatory edge; specify targets explicitly for a different design."
            )
        targets = [genes[int(np.argmax(degrees))]]

    def internal_id(gene):
        if not isinstance(gene, str) or gene not in genes:
            raise ValueError(f"Unknown perturbation target: {gene!r}")
        return f"G{genes.index(gene) + 1}"

    native_targets = []
    for condition in targets:
        if isinstance(condition, list):
            if (
                not condition
                or any(not isinstance(x, str) for x in condition)
                or len(set(condition)) != len(condition)
            ):
                raise ValueError(
                    "Target combinations require unique nonempty gene IDs."
                )
            native_targets.append([internal_id(gene) for gene in condition])
        else:
            native_targets.append(internal_id(condition))
    effect = (
        tuple(pert["effect"]) if isinstance(pert["effect"], list) else pert["effect"]
    )
    return {
        "scheme": pert["scheme"],
        "effect": effect,
        "reps": pert["replicates"],
        "exp": pert["experiments"],
        "noise": pert["noise"],
        "multipert": pert["multipert"],
        "targets": native_targets if pert["scheme"] == "targeted" else None,
        "sign": pert["sign"],
    }, targets


class SolverObserver:
    """Observe unchanged native solve_ivp calls; never alter arguments or results."""

    def __init__(self, module: Any, output: Path, experiments: int):
        self.module, self.output, self.experiments = module, output, experiments
        self.original = module.solve_ivp
        self.courses: list[dict] = []
        self.current: dict | None = None
        self.calls = 0

    def __enter__(self):
        self.module.solve_ivp = self.observe
        return self

    def __exit__(self, *_args):
        self.module.solve_ivp = self.original

    def finish(self):
        if self.current is not None:
            self.courses.append(self.current)
            completed = max(0, len(self.courses) - 1)
            progress(
                self.output,
                "running",
                "run_simulator",
                f"Completed {completed}/{self.experiments} native perturbation courses.",
                completed_courses=completed,
                total_courses=self.experiments,
                solver_calls=self.calls,
            )
            self.current = None

    def observe(self, fun, t_span, y0, *args, **kwargs):
        if t_span[0] == 0:
            self.finish()
            self.current = {"times": [float(t_span[0])], "converged": False, "calls": 0}
        if self.current is None:
            raise ValueError("Unexpected native ODE interval sequence.")
        result = self.original(fun, t_span, y0, *args, **kwargs)
        self.calls += 1
        expected = np.asarray(kwargs["t_eval"], dtype=float)
        if (
            not result.success
            or result.y.shape != (len(y0), len(expected))
            or not np.array_equal(result.t, expected)
        ):
            raise RuntimeError(
                f"Native ODE solve failed or returned an incomplete interval: {result.message}"
            )
        if not np.isfinite(result.y).all():
            raise ValueError("Native ODE produced nonfinite states.")
        self.current["times"].extend(float(t) for t in result.t[1:])
        self.current["calls"] += 1
        # Upstream converged requires more than three columns; retain four.
        self.current["converged"] = bool(
            self.module.simulators.converged(result.y[:, -4:])
        )
        return result


def selected_indices(p: dict, native_length: int, native_simulators: Any) -> np.ndarray:
    count = p["time_points"]
    if p["draw_pattern"] == "linear":
        indices = np.unique(
            np.rint(np.linspace(0, native_length - 1, num=count))
        ).astype(int)
    else:
        indices = np.rint(
            np.logspace(
                1,
                native_simulators.find_nth_root(native_length) - 1,
                num=count,
                base=10,
            )
        )
        indices[1], indices[0] = indices[0], 1
        indices = indices.astype(int)
    if (
        len(indices) != count
        or np.any(np.diff(indices) <= 0)
        or indices[0] < 0
        or indices[-1] >= native_length
    ):
        raise ValueError(
            "The native sampling request produces duplicate, missing or unordered timepoints; choose fewer points or linear sampling."
        )
    return indices


def normalize_observations(
    model: Any,
    observer: SolverObserver,
    p: dict,
    genes: list[str],
    native_simulators: Any,
):
    if len(observer.courses) != model.perturbation.shape[1] + 1:
        raise ValueError(
            "Native solver course count differs from the perturbation design."
        )
    temporal = p["experiment_type"] == "ts"
    metadata, expected_native, columns = [], [], []
    for j, (name, course) in enumerate(
        zip(model.perturbation.columns, observer.courses[1:])
    ):
        match = re.fullmatch(r"E(\d+)R(\d+)", str(name))
        if not match:
            raise ValueError(f"Unknown native experiment identity: {name!r}")
        condition_idx, replicate_idx = map(int, match.groups())
        condition, replicate = (
            f"condition_{condition_idx}",
            f"replicate_{replicate_idx}",
        )
        series = f"c{condition_idx}_r{replicate_idx}"
        vector = model.perturbation.iloc[:, j].to_numpy(dtype=float)
        if vector.shape != (len(genes),) or not np.isfinite(vector).all():
            raise ValueError("Native perturbation vector is invalid.")
        affected = np.flatnonzero(vector)
        intervention, target, dose = "control", "", ""
        if len(affected) == 1:
            pos = int(affected[0])
            value = float(vector[pos])
            intervention = (
                "knockout"
                if value == -1
                else ("knockdown" if value < 0 else "overexpression")
            )
            target, dose = genes[pos], abs(value)
        elif len(affected) > 1:
            intervention = "combined"
        indices = (
            selected_indices(p, len(course["times"]), native_simulators)
            if temporal
            else np.array([len(course["times"]) - 1])
        )
        if not temporal and not course["converged"]:
            raise ValueError(
                f"Native steady-state experiment {name} did not pass its convergence criterion within its fixed integration horizon."
            )
        for k, index in enumerate(indices):
            col = f"{series}_t{k + 1}" if temporal else series
            native = f"{name}_T{k + 1}" if temporal else str(name)
            timepoint = float(course["times"][int(index)])
            baseline = not len(affected) or temporal and index == 0
            row = {
                "column": col,
                "observation_type": "time_series" if temporal else "steady_state",
                "series_id": series if temporal else "",
                "condition": condition,
                "replicate": replicate,
                "observation_id": col,
                "technical_replicate": "1",
                "timepoint": timepoint if temporal else "",
                "time_unit": "model_time" if temporal else "",
                "sampling_design": "longitudinal" if temporal else "",
                "perturbation": "control" if baseline else intervention,
                "target": "" if baseline else target,
                "dose": "" if baseline else dose,
                "control": "true" if baseline else "false",
                "intervention_timepoint": "" if baseline else 0,
                "intervention_time_unit": "" if baseline else "model_time",
            }
            metadata.append(row)
            expected_native.append(native)
            columns.append(col)
    if (
        list(model.data.index) != [f"G{i + 1}" for i in range(len(genes))]
        or list(model.data.columns) != expected_native
    ):
        raise ValueError(
            "Native expression order does not match its genes, perturbations and selected times."
        )
    values, noiseless = model.data.to_numpy(
        dtype=float
    ), model.noise_free_data.to_numpy(dtype=float)
    if p["include_control"]:
        if not observer.courses[0]["converged"]:
            raise ValueError(
                "The native initial control did not converge within its fixed horizon; it cannot be exported as a steady-state observation."
            )
        control = model.steady_state_RNA.to_numpy(dtype=float).reshape(-1, 1)
        control_free = model.noise_free_steady_state_RNA.to_numpy(dtype=float).reshape(
            -1, 1
        )
        values, noiseless = np.column_stack([values, control]), np.column_stack(
            [noiseless, control_free]
        )
        columns.append("control_1")
        metadata.append(
            {
                "column": "control_1",
                "observation_type": "steady_state",
                "series_id": "",
                "condition": "control",
                "replicate": "control_1",
                "observation_id": "control_1",
                "technical_replicate": "1",
                "timepoint": "",
                "time_unit": "",
                "sampling_design": "",
                "perturbation": "control",
                "target": "",
                "dose": "",
                "control": "true",
                "intervention_timepoint": "",
                "intervention_time_unit": "",
            }
        )
    if (
        values.shape != (len(genes), len(columns))
        or not np.isfinite(values).all()
        or not np.isfinite(noiseless).all()
    ):
        raise ValueError(
            "Native expression must be finite and match all normalized observations."
        )
    if len(set(columns)) != len(columns) or np.any(values < 0):
        raise ValueError(
            "Native expression has duplicate observations or negative abundances."
        )
    return values, noiseless, columns, metadata


def table(path: Path, fields: list[str], rows, delimiter="\t"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter=delimiter)
        writer.writerow(fields)
        writer.writerows(rows)


def expression_table(
    path: Path, genes: list[str], columns: list[str], data: np.ndarray
):
    table(
        path,
        ["gene", *columns],
        (
            [gene, *[format(float(v), ".17g") for v in row]]
            for gene, row in zip(genes, data)
        ),
    )


def export_outputs(
    out: Path,
    request: dict,
    p: dict,
    extras: set[str],
    requested_native: set[str],
    genes: list[str],
    matrix: np.ndarray,
    model: Any,
    observer: SolverObserver,
    values: np.ndarray,
    noiseless: np.ndarray,
    columns: list[str],
    metadata: list[dict],
):
    raw = out / "provenance" / "raw"
    expression_table(out / "expression.tsv", genes, columns, values)
    # ANDREA evaluates regulation between distinct genes. Native diagonal
    # regulation remains in the model and its exported matrix, as simulated.
    truth_edges = [
        (genes[i], genes[j], 1.0, "+" if matrix[i, j] > 0 else "-")
        for i, j in zip(*np.nonzero(matrix))
        if i != j
    ]
    table(
        out / "truth" / "networks.csv",
        ["source", "target", "score", "sign", "evidence", "context"],
        (
            [s, t, score, sign, "simulated_truth", "global"]
            for s, t, score, sign in truth_edges
        ),
        delimiter=",",
    )
    (out / "truth" / "gene_universe.txt").write_text("\n".join(genes) + "\n")
    expression_table(raw / "network_matrix.tsv", genes, genes, matrix)
    expression_table(raw / "noise_free_expression.tsv", genes, columns, noiseless)
    expression_table(
        raw / "perturbation_matrix.tsv",
        genes,
        list(model.perturbation.columns),
        model.perturbation.to_numpy(),
    )
    table(
        raw / "gene_id_map.tsv", ["public_gene", "native_gene"], zip(genes, model.genes)
    )
    write_json(raw / "column_metadata.json", metadata)
    write_json(raw / "solver_observations.json", observer.courses)
    model.save(str(raw / "model.pickle"))
    paths = {key: None for key in EXTRA_KEYS}
    for key in extras:
        dest = (
            out
            / "extras"
            / (
                f"{key}.txt"
                if key in {"tf_list", "enrichment_background"}
                else f"{key}.tsv"
            )
        )
        if key == "tf_list":
            outgoing = matrix != 0
            np.fill_diagonal(outgoing, False)
            regulators = [gene for gene, row in zip(genes, outgoing) if np.any(row)]
            if not regulators:
                raise ValueError(
                    "Native network has no regulator for the required tf_list."
                )
            dest.write_text("\n".join(regulators) + "\n")
        elif key == "enrichment_background":
            dest.write_text("\n".join(genes) + "\n")
        elif key == "column_descriptors":
            fields = list(metadata[0])
            table(dest, fields, ([row[field] for field in fields] for row in metadata))
        elif key == "prior_grn":
            table(
                dest,
                ["source", "target", "score"],
                ([s, t, 1 if sign == "+" else -1] for s, t, _, sign in truth_edges),
            )
        elif key == "interventions":
            rows = []
            for name, vector in model.perturbation.items():
                for i in np.flatnonzero(vector.to_numpy()):
                    value = float(vector.iloc[i])
                    effect = (
                        "knockout"
                        if value == -1
                        else ("knockdown" if value < 0 else "overexpression")
                    )
                    # Definition IDs distinguish actual per-replicate effects as well.
                    rows.append(
                        [
                            f"{name}_G{i + 1}",
                            genes[i],
                            effect,
                            -1 if value < 0 else 1,
                            abs(value),
                            0,
                            str(name),
                        ]
                    )
            if not rows:
                raise ValueError(
                    "The requested interventions extra requires at least one effective intervention; the native design contains only controls."
                )
            table(
                dest,
                [
                    "intervention",
                    "target",
                    "effect",
                    "sign",
                    "dose",
                    "timepoint",
                    "native_experiment",
                ],
                rows,
            )
        paths[key] = dest.relative_to(out).as_posix()
    native_paths = {}
    file_map = {
        "network_matrix": "network_matrix.tsv",
        "noise_free_expression": "noise_free_expression.tsv",
        "perturbation_matrix": "perturbation_matrix.tsv",
        "model_state": "model.pickle",
    }
    import shutil

    for key in requested_native:
        dest = out / "native" / file_map[key]
        dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(raw / file_map[key], dest)
        native_paths[key] = dest.relative_to(out).as_posix()
    manifest = {
        "schema_version": "1.0",
        "simulator_id": "genesnake",
        "data_axes": request["data_axes"],
        "truth_requirements": request["truth_requirements"],
        "seed": int(request["seed"]),
        "expression": {
            "path": "expression.tsv",
            "genes": len(genes),
            "columns": len(columns),
            "column_kind": request["data_axes"]["column_kind"],
        },
        "extras": paths,
        "native_outputs": native_paths,
        "truth": {
            "gene_universe": "truth/gene_universe.txt",
            "networks": "truth/networks.csv",
        },
        "provenance": {
            "raw_dir": "provenance/raw",
            "notes": f"Unmodified GeneSNAKE ODE at {UPSTREAM_COMMIT}; continuous RNA abundances, native signed structural global truth; no count-data or stochastic biological-replicate claim.",
        },
    }
    write_json(out / "simulator-output-manifest.json", manifest)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--request", type=Path, default=Path("/work/request/simulator-run-request.json")
    )
    parser.add_argument("--output-dir", type=Path, default=Path("/work/out"))
    args = parser.parse_args(argv)
    out = args.output_dir
    for folder in (out, out / "extras", out / "truth", out / "provenance" / "raw"):
        folder.mkdir(parents=True, exist_ok=True)
    raw = out / "provenance" / "raw"
    try:
        progress(out, "running", "validate_request", "Validating GeneSNAKE request.")
        request = json.loads(args.request.read_text())
        write_json(raw / "simulator-run-request.json", request)
        p = normalize_params(request.get("params", {}))
        extras, native, threads = validate_request(request, p)
        write_json(raw / "resolved_params.json", p)
        seed = int(request["seed"])
        random.seed(seed)
        np.random.seed(seed)
        import genesnake as gs
        from threadpoolctl import threadpool_info, threadpool_limits

        sim_module = importlib.import_module("genesnake.data.simulators")
        if p["experiment_type"] == "ts":
            selected_indices(p, 10000, sim_module.simulators)
        progress(
            out,
            "running",
            "prepare_network",
            "Generating/loading the native signed regulatory network.",
        )
        with threadpool_limits(limits=1):
            genes, matrix, network = create_network(gs, p, request, threads)
            progress(
                out,
                "running",
                "prepare_model",
                "Preparing native ODE kinetics and perturbation design.",
            )
            model = gs.GRNmodel.make_model(network, **p["model_parameters"])
            pert_args, targets = perturbation_arguments(p, genes, matrix)
            if any(
                not math.isfinite(float(v)) or float(v) <= 0
                for v in model.parameters.dis_const.values()
            ):
                raise ValueError(
                    "Native rounded dissociation constants must remain positive; increase dis_const bounds."
                )
            model.set_pert(**pert_args)
            if model.perturbation.shape[1] == 0:
                raise ValueError("Native perturbation design contains no experiment.")
            write_json(
                raw / "resolved_design.json",
                {
                    "selected_public_targets": targets,
                    "native_experiments": list(model.perturbation.columns),
                    "requested_experiments": p["perturbation"]["experiments"],
                    "actual_courses": int(model.perturbation.shape[1]),
                },
            )
            write_json(
                raw / "runtime_resources.json",
                {
                    "assigned_threads": threads,
                    "fflatt_motif_workers": (
                        threads if p["network_source"] == "fflatt" else 0
                    ),
                    "ode_parallelism": "serial",
                    "threadpools": threadpool_info(),
                    "python_hash_seed": os.environ.get("PYTHONHASHSEED"),
                },
            )
            progress(
                out,
                "running",
                "run_simulator",
                "Running original GeneSNAKE ODE solver and noise model.",
            )
            with SolverObserver(
                sim_module, out, model.perturbation.shape[1]
            ) as observer:
                model.simulate_data(
                    time_points=p["time_points"],
                    exp_type=p["experiment_type"],
                    draw_pattern=p["draw_pattern"],
                    noise_model=p["noise_model"],
                    SNR=p["rnaseq_snr"] if p["noise_model"] == "rnaseq" else p["snr"],
                )
                observer.finish()
            values, noiseless, columns, metadata = normalize_observations(
                model, observer, p, genes, sim_module.simulators
            )
            progress(
                out,
                "running",
                "package_outputs",
                "Writing normalized expression, metadata and signed global truth.",
            )
            export_outputs(
                out,
                request,
                p,
                extras,
                native,
                genes,
                matrix,
                model,
                observer,
                values,
                noiseless,
                columns,
                metadata,
            )
        write_json(
            raw / "session.json",
            {
                "upstream_commit": UPSTREAM_COMMIT,
                "python": platform.python_version(),
                "numpy": np.__version__,
                "platform": platform.platform(),
                "source_files_sha256": {
                    str(path.relative_to(Path(gs.__file__).parent)): hashlib.sha256(
                        path.read_bytes()
                    ).hexdigest()
                    for path in Path(gs.__file__).parent.rglob("*.py")
                },
            },
        )
        progress(
            out,
            "completed",
            "done",
            "GeneSNAKE dataset exported.",
            genes=len(genes),
            columns=len(columns),
        )
        return 0
    except (Exception, GeneratorExit) as exc:
        (raw / "error.log").write_text(traceback.format_exc())
        progress(out, "failed", "failed", str(exc))
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
