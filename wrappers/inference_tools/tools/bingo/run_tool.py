"""Pinned native BINGO posterior inference on independent observed bulk courses."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import io
import json
import math
import os
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

UPSTREAM_COMMIT = "2197418790ebd183fbac9ace724322044a220846"
UPSTREAM_ARCHIVE_SHA256 = (
    "812e145a68027865b7fbdcd79407f051133b0f500e440e7aa1564239f45908bf"
)
UPSTREAM_SOURCES = {
    "BINGO.m": "77712453a2011082c0d80cdff8f66b91702937f7f96b186f41142f8f978119fc",
    "BINGO_init.m": "9b7b8bcf00d3ce0eda9c335e1d2f3ab74d642440060ae5fbd700a1b48aada1b9",
    "disp_stats.m": "a13a42c4657cdeb7d87f2a6a6385b464f40fd12607d7dff80096db8a5f6c9ded",
    "match_check.m": "36732ca2b95dc3063f708919df51e87b7370860a62cf32ce39b243f358fa5742",
    "missing_data_interpolation.m": "3456176c0b392c865e164624e04fcb1a5d850e2166c038b376b388e76aefa65a",
    "missing_data_sampler.m": "92b8343a66434f833c3a4cab7cfa1c5e75add6c0dbe62c543b4c4c3b0c20d891",
}
LICENSE_SHA256 = "5b8e93b14fcddaeab594fccbb53e915fa6f0b4163ed94d35ccdf5dc9c0eb3ec5"
PROGRESS_PREFIX = "ANDREA_BINGO_PROGRESS\t"


def patched_source(name: str, raw: bytes) -> bytes:
    """Expose two existing initialization choices and observe finished iterations."""
    if (
        name not in UPSTREAM_SOURCES
        or hashlib.sha256(raw).hexdigest() != UPSTREAM_SOURCES[name]
    ):
        raise ValueError(f"Unexpected BINGO source: pinned SHA-256 required for {name}")
    patches = {}
    if name == "BINGO_init.m":
        patches = {
            b"function [data,state,parameters]=BINGO_init(data)": b"function [data,state,parameters]=BINGO_init(data,andrea_options)\nif nargin < 2; andrea_options = struct(); end",
            b"nstep = 4;": b"nstep = 4;\nif isfield(andrea_options,'nstep'); nstep = andrea_options.nstep; end",
            b"nr_pi = 50;": b"nr_pi = 50;\nif isfield(andrea_options,'nr_pi'); nr_pi = andrea_options.nr_pi; end",
        }
    elif name == "BINGO.m":
        patches = {
            b"    end\nend\n\nxstore = xstore/(parameters.its/10);": (
                b"    end\n"
                b"    if isfield(parameters,'andrea_phase') && mod(k,10) == 0\n"
                b"        fprintf(1, 'ANDREA_BINGO_PROGRESS\\t%s\\t%d\\t%d\\n', parameters.andrea_phase, k, parameters.its); fflush(1);\n"
                b"    end\nend\n\nxstore = xstore/(parameters.its/10);"
            )
        }
    for old, new in patches.items():
        if raw.count(old) != 1:
            raise ValueError(f"BINGO patch context changed: {name}")
        raw = raw.replace(old, new)
    return raw


def prepare_upstream(*, output_dir: Path, archive_path: Path | None = None) -> dict:
    """Install verified public native functions and their MIT license."""
    raw = (
        Path(archive_path).read_bytes()
        if archive_path is not None
        else urllib.request.urlopen(
            f"https://codeload.github.com/AtteAalto/BINGO/tar.gz/{UPSTREAM_COMMIT}",
            timeout=60,
        ).read()
    )
    if hashlib.sha256(raw).hexdigest() != UPSTREAM_ARCHIVE_SHA256:
        raise ValueError("Unexpected BINGO archive: pinned SHA-256 is required")
    sources, license_bytes = {}, None
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for member in archive.getmembers():
            parts = Path(member.name).parts
            name = parts[-1] if parts else ""
            wanted = (
                len(parts) == 3
                and parts[1] == "BINGO_files"
                and name in UPSTREAM_SOURCES
            )
            is_license = len(parts) == 2 and name == "LICENSE"
            if not (wanted or is_license):
                continue
            if not member.isfile():
                raise ValueError(
                    "Expected regular pinned BINGO source and license files"
                )
            content = archive.extractfile(member).read()
            if is_license:
                if license_bytes is not None:
                    raise ValueError("Duplicate BINGO license")
                license_bytes = content
            elif name in sources:
                raise ValueError("Duplicate pinned BINGO source")
            else:
                sources[name] = content
    if set(sources) != set(UPSTREAM_SOURCES) or license_bytes is None:
        raise ValueError(
            "The pinned BINGO archive lacks required native sources or license"
        )
    if hashlib.sha256(license_bytes).hexdigest() != LICENSE_SHA256:
        raise ValueError("The pinned BINGO license changed")
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    originals = output_dir / "original"
    originals.mkdir(exist_ok=True)
    receipt = {
        "upstream_commit": UPSTREAM_COMMIT,
        "archive_sha256": UPSTREAM_ARCHIVE_SHA256,
        "license_sha256": LICENSE_SHA256,
        "patches": "Optional native nstep/nr_pi initialization arguments and completed-iteration observations only; sampler equations unchanged.",
        "sources": {},
    }
    for name, source in sorted(sources.items()):
        installed = patched_source(name, source)
        (originals / name).write_bytes(source)
        (output_dir / name).write_bytes(installed)
        receipt["sources"][name] = {
            "original_sha256": UPSTREAM_SOURCES[name],
            "installed_sha256": hashlib.sha256(installed).hexdigest(),
        }
    (output_dir / "LICENSE").write_bytes(license_bytes)
    (output_dir / "bingo-source-receipt.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
    return receipt


if __name__ == "__main__" and sys.argv[1:2] == ["--prepare-upstream"]:
    parser = argparse.ArgumentParser(
        description="Prepare verified native BINGO source; no inference"
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--archive", dest="archive_path", type=Path)
    print(
        json.dumps(
            prepare_upstream(**vars(parser.parse_args(sys.argv[2:]))), sort_keys=True
        )
    )
    raise SystemExit(0)


# Python only parses and pools results; numerical parallelism belongs to the
# independently budgeted Octave children, not NumPy's parent process.
for _name in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "BLIS_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ[_name] = "1"

import numpy as np
from _column_metadata import (
    TEMPORAL_COLUMNS,
    load_column_descriptors,
    summarize_temporal_metadata,
)
from _run_tool_common import (
    load_execution_mode,
    load_params,
    validate_runtime_inputs,
    write_progress,
)

DEFAULTS = {
    "burn_in": 3000,
    "its": 10000,
    "nstep": 3,
    "nr_pi": 40,
    "Theur": 1,
    "link_pr": None,
    "etraj": 0.1,
    "egamma": 0.1,
    "ea": 0.005,
    "eb": 0.005,
    "ebeta": 0.125,
    "er": 0.0001,
    "eq": 0.0002,
    "seed": 0,
    "chains": 1,
    "external_input_columns": [],
}
MAX_THREADS = 128


def parse_params(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("BINGO parameters must be a JSON object")
    if set(raw) - set(DEFAULTS):
        raise ValueError(
            f"Unknown BINGO parameters: {sorted(set(raw) - set(DEFAULTS))}"
        )
    params = {**DEFAULTS, **raw}
    for name, minimum, maximum in (
        ("burn_in", 0, None),
        ("its", 10, None),
        ("nstep", 1, None),
        ("nr_pi", 1, None),
        ("chains", 1, None),
        ("seed", 0, 2**32 - 1),
    ):
        value = params[name]
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < minimum
            or maximum is not None
            and value > maximum
        ):
            raise ValueError(
                f"{name} must be an integer from {minimum}"
                + (f" to {maximum}" if maximum is not None else "")
            )
    if params["burn_in"] % 10 or params["its"] % 10:
        raise ValueError(
            "burn_in and its must be multiples of the native thinning interval 10"
        )
    for name in ("Theur", "etraj", "egamma", "ea", "eb", "ebeta", "er", "eq"):
        value = params[name]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            or name == "Theur"
            and value == 0
        ):
            raise ValueError(
                f"{name} must be a finite {'positive' if name == 'Theur' else 'nonnegative'} number"
            )
        if name in {"etraj", "ebeta"} and value > 1:
            raise ValueError(f"{name} must be at most 1")
    odds = params["link_pr"]
    if odds is not None:
        if isinstance(odds, bool) or not isinstance(odds, (int, float, list)):
            raise ValueError(
                "link_pr must be null, positive scalar odds or a positive odds matrix"
            )
        try:
            values = np.asarray(odds, dtype=np.float64)
        except (ValueError, TypeError) as error:
            raise ValueError(
                "link_pr must contain finite positive prior odds"
            ) from error
        if (
            values.ndim not in (0, 2)
            or not values.size
            or not np.isfinite(values).all()
            or np.any(values <= 0)
        ):
            raise ValueError(
                "link_pr must contain finite positive scalar or matrix prior odds"
            )
        if isinstance(odds, list) and any(
            isinstance(item, bool) or not isinstance(item, (int, float))
            for row in odds
            for item in row
        ):
            raise ValueError(
                "link_pr matrix entries must be numeric odds, not booleans or strings"
            )
    names = params["external_input_columns"]
    if (
        not isinstance(names, list)
        or any(
            not isinstance(name, str) or not name or name != name.strip()
            for name in names
        )
        or len(set(names)) != len(names)
    ):
        raise ValueError(
            "external_input_columns must be a list of unique exact metadata column names"
        )
    if set(names) & (set(TEMPORAL_COLUMNS) - {"timepoint"}):
        raise ValueError(
            "external_input_columns must name numeric metadata, not canonical temporal identity fields"
        )
    return params


def parameter_warnings(params: dict) -> list[str]:
    warnings = [
        "MCMC completion does not establish posterior convergence; inspect native per-chain acceptance statistics and compare independent chains."
    ]
    retained_samples = params["chains"] * (params["its"] // 10)
    if retained_samples < 5000:
        warnings.append(
            f"The requested independent chains collect {retained_samples} retained network samples in total, below the upstream recommendation of at least 5000; short runs test functionality and may have unreliable posterior estimates."
        )
    if params["Theur"] != 1:
        warnings.append(
            "Theur differs from 1: native heuristic topology tempering no longer targets the exact posterior claimed for Theur=1."
        )
    if params["etraj"] < 0.05:
        warnings.append(
            "etraj is below the upstream-recommended 0.05 trajectory proposal step; exploration may be slow."
        )
    return warnings


def read_matrix(path: Path):
    with Path(path).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    if not rows or len(rows[0]) < 2:
        raise ValueError("BINGO requires a genes-by-observations expression TSV")
    columns = rows[0][1:]
    if any(not item or item != item.strip() for item in columns) or len(
        set(columns)
    ) != len(columns):
        raise ValueError("Expression columns must be unique exact nonempty identifiers")
    genes, values = [], []
    for number, row in enumerate(rows[1:], 2):
        if not row:
            continue
        if len(row) != len(rows[0]):
            raise ValueError(f"Malformed expression row {number}")
        if not row[0] or row[0] != row[0].strip() or row[0] in genes:
            raise ValueError(
                "Expression genes must be unique exact nonempty identifiers"
            )
        genes.append(row[0])
        values.append([float(value) for value in row[1:]])
    matrix = np.asarray(values, dtype=np.float64)
    if len(genes) < 2 or not np.isfinite(matrix).all():
        raise ValueError(
            "BINGO requires at least two genes and finite expression values"
        )
    return genes, columns, matrix


def _read_regulators(path: Path, genes: list[str]) -> list[str]:
    if not path.is_file():
        return list(genes)
    values = [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    if (
        not values
        or any(value != value.strip() for value in values)
        or len(set(values)) != len(values)
        or not set(values) <= set(genes)
    ):
        raise ValueError("tf_list must contain unique exact expression gene IDs")
    return values


def prepare_data(expression_path: Path, extra_dir: Path, raw_params: dict) -> dict:
    params = parse_params(raw_params)
    genes, columns, expression = read_matrix(expression_path)
    descriptors = load_column_descriptors(
        Path(extra_dir) / "column_descriptors.tsv", columns
    )
    temporal = summarize_temporal_metadata(descriptors)
    if temporal["sampling_design"] != "longitudinal":
        raise ValueError("BINGO requires longitudinal observed bulk time series")
    groups, observations, stationary = {}, set(), []
    for position, column in enumerate(columns):
        row = descriptors[column]
        if row["observation_type"] == "steady_state":
            stationary.append(column)
            continue
        if row["observation_id"] in observations:
            raise ValueError(
                "BINGO does not implicitly average time-series technical replicates"
            )
        observations.add(row["observation_id"])
        groups.setdefault(row["series_id"], []).append(
            (row["timepoint"], position, row)
        )
    series, blocks, inputs = [], [], []
    for series_id, entries in sorted(groups.items()):
        entries.sort(key=lambda value: value[0])
        times = [entry[0] for entry in entries]
        conditions, replicates = (
            {entry[2][name] for entry in entries} for name in ("condition", "replicate")
        )
        if len(conditions) != 1 or len(replicates) != 1:
            raise ValueError(
                "One series must identify one condition and biological replicate"
            )
        if (
            len(times) < 2
            or not np.all(np.isfinite(np.diff(times)))
            or not np.all(np.diff(times) > 0)
        ):
            raise ValueError(
                "Each BINGO course needs at least two strictly increasing finite observed timepoints"
            )
        positions = [entry[1] for entry in entries]
        block = expression[:, positions].copy()
        covariates = []
        for name in params["external_input_columns"]:
            try:
                values = [float(entry[2][name]) for entry in entries]
            except (KeyError, ValueError, TypeError) as error:
                raise ValueError(
                    f"External input {name!r} must be present and numeric for every selected time-series column"
                ) from error
            if not all(math.isfinite(value) for value in values):
                raise ValueError(
                    f"External input {name!r} must contain finite numeric values"
                )
            covariates.append(values)
        blocks.append(block)
        inputs.append(
            np.asarray(covariates, dtype=np.float64).reshape(
                (len(covariates), len(times))
            )
        )
        series.append(
            {
                "series_id": series_id,
                "condition": next(iter(conditions)),
                "replicate": next(iter(replicates)),
                "columns": [columns[index] for index in positions],
                "timepoints": times,
            }
        )
    if not blocks:
        raise ValueError("BINGO requires at least one time series")
    joined = np.concatenate(blocks, axis=1)
    minima, maxima = joined.min(axis=1), joined.max(axis=1)
    scales = np.maximum(np.abs(minima), np.abs(maxima))
    with np.errstate(all="ignore"):
        normalized = [
            np.divide(
                block,
                scales[:, None],
                out=np.zeros_like(block),
                where=scales[:, None] > 0,
            )
            for block in blocks
        ]
        changes = np.sum(
            [np.sum(np.diff(block, axis=1) ** 2, axis=1) for block in normalized],
            axis=0,
        )
    invalid = [
        gene
        for gene, change in zip(genes, changes)
        if not math.isfinite(float(change)) or change <= np.finfo(np.float64).eps ** 2
    ]
    if invalid:
        raise ValueError(
            f"BINGO requires within-course expression variation beyond floating-point precision; constant or numerically degenerate genes: {invalid}"
        )
    # Check the actual native scaling and initialized noise quantities rather
    # than changing extreme values or adding numerical jitter to the data.
    with np.errstate(all="ignore"):
        native_range = np.maximum(maxima, 0) - np.minimum(minima, 1e5)
        scaled = [block / native_range[:, None] for block in blocks]
        durations = [
            course["timepoints"][-1] - course["timepoints"][0] for course in series
        ]
        q = (
            sum(np.sum(np.diff(block, axis=1) ** 2, axis=1) for block in scaled)
            / sum(durations)
            / 20
        )
        gamma = sum(
            np.sum(
                np.diff(block, axis=1) ** 2 / np.diff(course["timepoints"])[None, :],
                axis=1,
            )
            for block, course in zip(scaled, series)
        ) / sum(durations)
    if not np.all(np.isfinite(q) & (q > 0) & np.isfinite(gamma) & (gamma > 0)):
        raise ValueError(
            "BINGO native scaling must produce finite positive initial process noise and covariance for every gene"
        )
    for index, name in enumerate(params["external_input_columns"]):
        values = np.concatenate([block[index] for block in inputs])
        if float(np.min(values)) == float(np.max(values)):
            raise ValueError(
                f"External input {name!r} is constant across all selected courses and cannot identify an input effect"
            )
    regulators = _read_regulators(Path(extra_dir) / "tf_list.txt", genes)
    sure = np.zeros(
        (len(genes), len(genes) + len(params["external_input_columns"])), dtype=np.int64
    )
    for index, gene in enumerate(genes):
        if gene not in regulators:
            sure[:, index] = -1
    odds = params["link_pr"]
    if isinstance(odds, list) and np.asarray(odds).shape != sure.shape:
        raise ValueError(
            f"link_pr matrix must have target-by-source shape {sure.shape}, including external input source columns"
        )
    warnings = []
    if np.any(maxima < 0) or np.any(minima > 1e5):
        warnings.append(
            "Native BINGO scaling initializes extrema at 0 and 1e5; all-negative genes or genes above 1e5 retain that original scaling behavior rather than a corrected min/max transform."
        )
    return {
        "genes": genes,
        "columns": columns,
        "descriptors": descriptors,
        "temporal": temporal,
        "series": series,
        "native_data": blocks,
        "external_inputs": inputs,
        "sure": sure,
        "regulators": regulators,
        "unused_steady_state_columns": stationary,
        "warnings": warnings,
    }


def _write_json(path: Path, payload) -> None:
    Path(path).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def octave_string(value: str | Path) -> str:
    value = str(value)
    if any(character in value for character in ("\x00", "\r", "\n")):
        raise ValueError("Octave paths cannot contain NUL or line breaks")
    return "'" + value.replace("'", "''") + "'"


def verify_installed_sources(upstream_dir: Path) -> dict:
    root = Path(upstream_dir)
    receipt = json.loads(
        (root / "bingo-source-receipt.json").read_text(encoding="utf-8")
    )
    if (
        receipt.get("upstream_commit") != UPSTREAM_COMMIT
        or receipt.get("archive_sha256") != UPSTREAM_ARCHIVE_SHA256
        or receipt.get("license_sha256") != LICENSE_SHA256
        or set(receipt.get("sources", {})) != set(UPSTREAM_SOURCES)
    ):
        raise ValueError(
            "Installed BINGO source receipt does not match the pinned implementation"
        )
    if hashlib.sha256((root / "LICENSE").read_bytes()).hexdigest() != LICENSE_SHA256:
        raise ValueError("Installed BINGO MIT license differs from the pinned source")
    for name, expected in UPSTREAM_SOURCES.items():
        original = (root / "original" / name).read_bytes()
        installed = patched_source(name, original)
        if (root / name).read_bytes() != installed or receipt["sources"][name] != {
            "original_sha256": expected,
            "installed_sha256": hashlib.sha256(installed).hexdigest(),
        }:
            raise ValueError(
                f"Installed BINGO source differs from its verified parameter/observation patch: {name}"
            )
    return receipt


def write_driver(
    path: Path,
    *,
    upstream_dir: Path,
    chain_dir: Path,
    data: dict,
    params: dict,
    seed: int,
    threads: int,
) -> None:
    """Generate a native invocation; expression IDs never enter executable code."""
    lines = [
        f"addpath({octave_string(upstream_dir)});",
        f"rng({seed}, 'twister');",
        "data = struct(); data.ts = {}; data.Tsam = {};",
    ]
    for index, course in enumerate(data["series"], 1):
        lines += [
            f"data.ts{{{index}}} = load('-ascii', {octave_string(chain_dir / f'series-{index:04d}.tsv')});",
            f"data.Tsam{{{index}}} = load('-ascii', {octave_string(chain_dir / f'times-{index:04d}.tsv')}); data.Tsam{{{index}}} = data.Tsam{{{index}}}(:)';",
        ]
        if params["external_input_columns"]:
            lines.append(
                f"data.input{{{index}}} = load('-ascii', {octave_string(chain_dir / f'inputs-{index:04d}.tsv')});"
            )
    lines += [
        f"data.sure = load('-ascii', {octave_string(chain_dir / 'sure.tsv')});",
        f"options = struct('nstep', {params['nstep']}, 'nr_pi', {params['nr_pi']});",
        "[data,state,parameters] = BINGO_init(data,options);",
    ]
    for name in ("Theur", "etraj", "egamma", "ea", "eb", "ebeta", "er", "eq"):
        lines.append(f"parameters.{name} = {float(params[name])!r};")
    if params["link_pr"] is not None:
        lines.append(
            f"parameters.link_pr = load('-ascii', {octave_string(chain_dir / 'prior-odds.tsv')});"
        )
    lines += [
        f"resources = struct('pid', getpid(), 'seed', {seed}, 'octave_version', version(), 'blas_version', version('-blas'), 'blas_config', __octave_config_info__('BLAS_LIBS'), 'requested_threads', {threads}, 'OPENBLAS_NUM_THREADS', getenv('OPENBLAS_NUM_THREADS'), 'OMP_NUM_THREADS', getenv('OMP_NUM_THREADS'), 'cpu_status', fileread('/proc/self/status'));",
        f"fid=fopen({octave_string(chain_dir / 'resources-native.json')},'w'); fprintf(fid,'%s\\n',jsonencode(resources)); fclose(fid);",
        "burn_stats = struct();",
    ]
    if params["burn_in"]:
        lines += [
            f"parameters.its = {params['burn_in']}; parameters.andrea_phase = 'burn_in';",
            "[~,burn_samples,~,state,burn_stats] = BINGO(data,state,parameters);",
        ]
    lines += [
        f"parameters.its = {params['its']}; parameters.andrea_phase = 'sampling';",
        "[Plink,chain,xstore,state,stats] = BINGO(data,state,parameters);",
        "if any(~isfinite(Plink(:))) || any(~isfinite(xstore(:))) || chain < 1; error('BINGO returned nonfinite posterior output or no retained samples'); end",
        f"dlmwrite({octave_string(chain_dir / 'link-counts.tsv')}, Plink, '\\t', 'precision',17);",
        f"dlmwrite({octave_string(chain_dir / 'posterior.tsv')}, Plink/chain, '\\t', 'precision',17);",
        f"dlmwrite({octave_string(chain_dir / 'trajectory-mean.tsv')}, xstore, '\\t', 'precision',17);",
        f"save('-mat7-binary',{octave_string(chain_dir / 'native-state.mat')},'data','state','parameters','Plink','chain','xstore','stats','burn_stats');",
        f"summary = struct('retained_samples',chain,'seed',{seed},'sampling_iterations',{params['its']},'burn_in_iterations',{params['burn_in']},'sampling_statistics',stats,'burn_in_statistics',burn_stats);",
        f"fid=fopen({octave_string(chain_dir / 'summary.json')},'w'); fprintf(fid,'%s\\n',jsonencode(summary)); fclose(fid);",
    ]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def sampling_diagnostics(summaries: list[dict]) -> tuple[list[dict], list[str]]:
    """Describe observed trajectory moves, without claiming MCMC convergence.

    Native ``acctraj`` counts accepted joint trajectory/process-noise proposals,
    one of which is attempted each iteration. ``acctop`` instead counts accepted
    topology changes; its proposal count is not recorded, so it cannot supply a
    topology acceptance probability.
    """
    diagnostics, warnings = [], []
    for chain, summary in enumerate(summaries, 1):
        phases = {}
        for phase, iterations_key, statistics_key in (
            ("burn_in", "burn_in_iterations", "burn_in_statistics"),
            ("sampling", "sampling_iterations", "sampling_statistics"),
        ):
            iterations = summary[iterations_key]
            if iterations == 0:
                continue
            accepted = summary[statistics_key]["acctraj"]
            if (
                isinstance(accepted, bool)
                or not isinstance(accepted, (int, float))
                or not math.isfinite(accepted)
                or accepted != int(accepted)
                or not 0 <= accepted <= iterations
            ):
                raise ValueError("Native BINGO returned invalid trajectory acceptance counts")
            phases[phase] = {
                "trajectory_proposals": iterations,
                "accepted_trajectory_proposals": int(accepted),
                "trajectory_acceptance_fraction": accepted / iterations,
            }
            if accepted == 0:
                warnings.append(
                    f"BINGO chain {chain}: no joint latent-trajectory/process-noise "
                    f"proposal was accepted during {phase} (0/{iterations}). "
                    "The latent trajectory remained at its phase-start state; "
                    "the exported network must not be interpreted as evidence of "
                    "MCMC convergence. Review trajectory proposal settings and "
                    "sampling diagnostics before interpreting the posterior."
                )
        diagnostics.append({"chain": chain, "seed": summary["seed"], "phases": phases})
    return diagnostics, warnings


def export_network(path: Path, matrix, genes: list[str]) -> int:
    values = np.asarray(matrix, dtype=np.float64)
    if (
        values.ndim != 2
        or values.shape[0] != len(genes)
        or values.shape[1] < len(genes)
        or not np.isfinite(values).all()
        or np.any(values < 0)
        or np.any(values > 1)
    ):
        raise ValueError(
            "Native BINGO must return finite target-by-source posterior probabilities in [0,1]"
        )
    edges = [
        (source, target, float(values[i, j]))
        for i, target in enumerate(genes)
        for j, source in enumerate(genes)
        if i != j and values[i, j] > 0
    ]
    edges.sort(key=lambda value: (-value[2], value[0], value[1]))
    with Path(path).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["source", "target", "score", "sign", "evidence", "context"])
        writer.writerows(
            (source, target, repr(score), "?", "association", "global")
            for source, target, score in edges
        )
    return len(edges)


def _resource_observation(pid: int) -> dict:
    observation = {"native_pid": pid, "observed_monotonic_ns": time.monotonic_ns()}
    proc = Path("/proc") / str(pid)
    try:
        observation.update(
            {
                "process_thread_count": len(list((proc / "task").iterdir())),
                "cpu_affinity": sorted(os.sched_getaffinity(pid)),
                "loaded_blas_libraries": sorted(
                    {
                        line.split()[-1]
                        for line in (proc / "maps").read_text().splitlines()
                        if "libopenblas" in line or "libblas" in line
                    }
                ),
                "process_thread_count_basis": "Observed process tasks including auxiliary threads; not a native BLAS API query.",
            }
        )
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        observation["observation_unavailable"] = (
            "Native process exited before its /proc snapshot completed."
        )
    return observation


def run(
    *,
    input_path,
    params_path,
    extra_dir,
    output_dir,
    threads: int,
    upstream_dir=Path("/app/bingo"),
    octave_executable="octave-cli",
):
    input_path, params_path, extra_dir, output_dir, upstream_dir = map(
        Path, (input_path, params_path, extra_dir, output_dir, upstream_dir)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    provenance = output_dir / "provenance"
    provenance.mkdir(exist_ok=True)
    completed, total, last_percent, warnings = 0, None, 0, []
    lock, processes, stop = threading.Lock(), {}, threading.Event()

    def progress(phase, message, percent, *, status="running", error=None):
        nonlocal last_percent
        last_percent = max(last_percent, percent)
        write_progress(
            output_dir / "progress.json",
            status=status,
            phase=phase,
            message=message,
            percent=last_percent,
            completed=completed,
            total=total,
            error=error,
            warnings=warnings,
        )
        event = json.loads((output_dir / "progress.json").read_text())
        event["observed_monotonic_ns"] = time.monotonic_ns()
        with (provenance / "progress-events.jsonl").open(
            "a", encoding="utf-8"
        ) as handle:
            handle.write(json.dumps(event, allow_nan=False) + "\n")

    def terminate_children():
        stop.set()
        with lock:
            active = list(processes.values())
        for process in active:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    progress("validate", "Validating BINGO temporal inputs", 0)
    try:
        validate_runtime_inputs(
            input_path=input_path,
            params_path=params_path,
            extra_dir=extra_dir,
            threads=threads,
            required_paths=[extra_dir / "column_descriptors.tsv"],
        )
        if (
            isinstance(threads, bool)
            or not isinstance(threads, int)
            or threads > MAX_THREADS
        ):
            raise ValueError(
                f"BINGO supports 1 to {MAX_THREADS} assigned threads, matching the pinned OpenBLAS backend's intrinsic limit"
            )
        load_execution_mode(params_path, supported_modes={"global"})
        params = parse_params(load_params(params_path))
        data = prepare_data(input_path, extra_dir, params)
        warnings = parameter_warnings(params) + data["warnings"]
        receipt = verify_installed_sources(upstream_dir)
        workers = min(params["chains"], threads)
        native_threads = max(1, threads // workers)
        total = params["chains"] * (params["burn_in"] + params["its"])
        counts = [{"burn_in": 0, "sampling": 0} for _ in range(params["chains"])]
        seeds = [(params["seed"] + index) % 2**32 for index in range(params["chains"])]
        serializable = {
            name: value
            for name, value in data.items()
            if name not in {"native_data", "external_inputs", "sure", "warnings"}
        }
        resolved = {
            **serializable,
            "params": params,
            "warnings": warnings,
            "source_receipt": receipt,
            "native_scoring_orientation": "target rows, gene sources then external input source columns",
            "posterior_pooling": "Sum link counts and retained sample counts across a fixed user-requested number of independent chains.",
            "normalization": "Unchanged native pooled gene-range division, including original extrema initialization; no wrapper centering, imputation or averaging.",
            "steady_state_handling": "Excluded before native initialization and inference.",
            "resources": {
                "assigned_threads": threads,
                "parallel_chain_workers": workers,
                "threads_per_native_chain": native_threads,
                "maximum_native_threads_total": workers * native_threads,
                "python_native_threads": 1,
                "chains": params["chains"],
                "chain_seeds": seeds,
            },
            "input_sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (
                    input_path,
                    params_path,
                    extra_dir / "column_descriptors.tsv",
                    *(
                        [extra_dir / "tf_list.txt"]
                        if (extra_dir / "tf_list.txt").is_file()
                        else []
                    ),
                )
            },
        }
        _write_json(provenance / "resolved.json", resolved)
        _write_json(
            provenance / "session.json",
            {
                "python": sys.version,
                "numpy": np.__version__,
                "upstream_commit": UPSTREAM_COMMIT,
                "octave_executable": octave_executable,
                "source_receipt": receipt,
                "resources": resolved["resources"],
            },
        )
        chain_dirs = []
        for index in range(params["chains"]):
            chain_dir = provenance / f"chain-{index + 1:04d}"
            chain_dir.mkdir(exist_ok=True)
            chain_dirs.append(chain_dir)
            for number, (block, course, external) in enumerate(
                zip(data["native_data"], data["series"], data["external_inputs"]), 1
            ):
                np.savetxt(
                    chain_dir / f"series-{number:04d}.tsv",
                    block,
                    delimiter="\t",
                    fmt="%.17g",
                )
                np.savetxt(
                    chain_dir / f"times-{number:04d}.tsv",
                    np.asarray(course["timepoints"])[None, :],
                    delimiter="\t",
                    fmt="%.17g",
                )
                if params["external_input_columns"]:
                    np.savetxt(
                        chain_dir / f"inputs-{number:04d}.tsv",
                        external,
                        delimiter="\t",
                        fmt="%.17g",
                    )
            np.savetxt(chain_dir / "sure.tsv", data["sure"], delimiter="\t", fmt="%d")
            if params["link_pr"] is not None:
                np.savetxt(
                    chain_dir / "prior-odds.tsv",
                    (
                        np.asarray(params["link_pr"]).reshape((1, 1))
                        if np.asarray(params["link_pr"]).ndim == 0
                        else params["link_pr"]
                    ),
                    delimiter="\t",
                    fmt="%.17g",
                )
            write_driver(
                chain_dir / "run-bingo.m",
                upstream_dir=upstream_dir.resolve(),
                chain_dir=chain_dir.resolve(),
                data=data,
                params=params,
                seed=seeds[index],
                threads=native_threads,
            )
        environment = os.environ.copy()
        environment.update(
            {
                name: str(native_threads)
                for name in (
                    "OPENBLAS_NUM_THREADS",
                    "OMP_NUM_THREADS",
                    "MKL_NUM_THREADS",
                    "BLIS_NUM_THREADS",
                    "VECLIB_MAXIMUM_THREADS",
                    "NUMEXPR_NUM_THREADS",
                )
            }
        )
        progress("inference", "Sampling native BINGO independent chains", 5)

        def run_chain(index):
            nonlocal completed
            if stop.is_set():
                raise RuntimeError("BINGO chain cancelled after another chain failed")
            folder = chain_dirs[index]
            with (folder / "native.log").open("w", encoding="utf-8") as log:
                process = subprocess.Popen(
                    [
                        octave_executable,
                        "--quiet",
                        "--no-gui",
                        "--no-history",
                        str((folder / "run-bingo.m").resolve()),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=environment,
                    bufsize=1,
                    start_new_session=True,
                )
                with lock:
                    processes[index] = process
                try:
                    if stop.is_set():
                        raise RuntimeError(
                            "BINGO chain cancelled after another chain failed"
                        )
                    for line in process.stdout:
                        log.write(line)
                        log.flush()
                        if stop.is_set():
                            raise RuntimeError(
                                "BINGO chain cancelled after another chain failed"
                            )
                        if not line.startswith(PROGRESS_PREFIX):
                            continue
                        fields = line.strip().split("\t")
                        if len(fields) != 4 or fields[1] not in {"burn_in", "sampling"}:
                            raise ValueError(
                                "Invalid native BINGO completion observation"
                            )
                        phase, local, size = fields[1], int(fields[2]), int(fields[3])
                        expected = (
                            params["burn_in"] if phase == "burn_in" else params["its"]
                        )
                        with lock:
                            if (
                                size != expected
                                or local != counts[index][phase] + 10
                                or local > expected
                                or phase == "sampling"
                                and counts[index]["burn_in"] != params["burn_in"]
                            ):
                                raise ValueError(
                                    "Inconsistent native BINGO completion observations"
                                )
                            counts[index][phase] = local
                            completed += 10
                            if local == 10 or local == size or local % 1000 == 0:
                                with (provenance / "resources-inference.jsonl").open(
                                    "a", encoding="utf-8"
                                ) as resources:
                                    resources.write(
                                        json.dumps(
                                            {
                                                **_resource_observation(process.pid),
                                                "chain": index + 1,
                                                "phase": phase,
                                                "completed": completed,
                                            }
                                        )
                                        + "\n"
                                    )
                            progress(
                                phase,
                                f"Chain {index + 1}/{params['chains']}: completed {local}/{size} native {phase} iterations",
                                5 + 85 * completed // total,
                            )
                    returncode = process.wait()
                    if returncode:
                        tail = "\n".join(
                            (folder / "native.log")
                            .read_text(encoding="utf-8")
                            .splitlines()[-20:]
                        )
                        raise RuntimeError(
                            f"Native BINGO chain {index + 1} exited with status {returncode}: {tail}"
                        )
                    if counts[index] != {
                        "burn_in": params["burn_in"],
                        "sampling": params["its"],
                    }:
                        raise ValueError(
                            "Native BINGO returned without every completed iteration observation"
                        )
                    summary = json.loads(
                        (folder / "summary.json").read_text(encoding="utf-8")
                    )
                    link_counts = np.loadtxt(
                        folder / "link-counts.tsv", delimiter="\t", ndmin=2
                    )
                    retained = summary["retained_samples"]
                    shape = (
                        len(data["genes"]),
                        len(data["genes"]) + len(params["external_input_columns"]),
                    )
                    if (
                        retained != params["its"] // 10
                        or link_counts.shape != shape
                        or not np.isfinite(link_counts).all()
                        or np.any(link_counts < 0)
                        or np.any(link_counts > retained)
                        or np.any(link_counts != np.floor(link_counts))
                    ):
                        raise ValueError(
                            "Native BINGO returned invalid retained samples or target-by-source link counts"
                        )
                    return link_counts, int(retained), summary
                finally:
                    if process.poll() is None:
                        try:
                            os.killpg(process.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                        try:
                            process.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            os.killpg(process.pid, signal.SIGKILL)
                            process.wait()
                    with lock:
                        processes.pop(index, None)

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        try:
            futures = {
                executor.submit(run_chain, index): index
                for index in range(params["chains"])
            }
            results = {}
            for future in concurrent.futures.as_completed(futures):
                results[futures[future]] = future.result()
        except BaseException:
            terminate_children()
            raise
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
        if completed != total:
            raise ValueError(
                "BINGO completed without all requested native chain iterations"
            )
        ordered = [results[index] for index in range(params["chains"])]
        diagnostics, sampling_warnings = sampling_diagnostics(
            [result[2] for result in ordered]
        )
        warnings.extend(sampling_warnings)
        progress(
            "export",
            "Pooling native posterior counts and exporting directed gene confidence",
            95,
        )
        pooled = sum((result[0] for result in ordered), np.zeros_like(ordered[0][0]))
        retained = sum(result[1] for result in ordered)
        posterior = pooled / retained
        np.savetxt(
            provenance / "pooled-link-counts.tsv", pooled, delimiter="\t", fmt="%.17g"
        )
        np.savetxt(
            provenance / "pooled-posterior.tsv", posterior, delimiter="\t", fmt="%.17g"
        )
        resolved.update(
            {
                "retained_samples": retained,
                "native_chain_summaries": [result[2] for result in ordered],
                "sampling_diagnostics": diagnostics,
                "network_edge_count": export_network(
                    output_dir / "network.csv", posterior, data["genes"]
                ),
            }
        )
        _write_json(provenance / "resolved.json", resolved)
        progress("done", "BINGO posterior network exported", 100, status="completed")
        return resolved
    except Exception as error:
        terminate_children()
        progress(
            "failed", "BINGO failed", last_percent, status="failed", error=str(error)
        )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--params", required=True, type=Path)
    parser.add_argument("--extra", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--threads", required=True, type=int)
    args = parser.parse_args()
    run(
        input_path=args.input,
        params_path=args.params,
        extra_dir=args.extra,
        output_dir=args.output_dir,
        threads=args.threads,
    )


if __name__ == "__main__":
    main()
