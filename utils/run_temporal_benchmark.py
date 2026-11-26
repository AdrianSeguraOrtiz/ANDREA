#!/usr/bin/env python3
"""Bounded temporal diversity pilot: generate -> infer -> evaluate -> compare.

Run from the Osaka checkout: .venv/bin/python utils/run_temporal_benchmark.py
Nine datasets: three 30-gene topologies (Ecoli, Yeast, native FFLatt) crossed
with GNW, GeneSPIDER2 and GeneSNAKE; 12 observations in each of three series.
Native topology preparation runs inside the catalog Docker images; all four
ANDREA stages use its public CLI. No local simulator clones or previous outputs
are needed. Topology, signs and known regulator lists are shared across engines;
kinetic coefficients, native model_time coordinates and noise are not equated.
These regulator-enriched modules are smaller than real bulk transcriptomes.

GNW uses three distinct DREAM4 perturbations, GeneSPIDER2 three process-noise
realizations of one distributed input, and GeneSNAKE three measurement-noise
replicates of one deterministic trajectory. They are NOT equivalent biological
replicates. There is one realization per topology/engine. GeneSPIDER2 observes
five slow time constants; GeneSNAKE slows native rates to resolve transients.
GeneSNAKE's nominal SNR does not equal response-to-noise ratio across networks.
The Yeast source is unsigned: its regulatory signs are assigned by native GNW.
Only known TFs (a favorable assumption), expression and column metadata reach
inference; there are no truth-derived edge priors or accuracy-based selections.

Design evidence: https://pmc.ncbi.nlm.nih.gov/articles/PMC5614221/ (8 points,
3 independent experiments); https://pmc.ncbi.nlm.nih.gov/articles/PMC6016767/
(10 points, 3 sets of plants). Twelve regular points are a bounded pilot choice,
not a claim that all real experiments have this design or longitudinal sampling.

Catalog defaults are used except explicit seeds and lagged SWING.
Results are stratified by simulator and metric level; undirected methods retain
not_applicable directed metrics. Logs, normal ANDREA reports/HTML views, global
metrics and every tool's status are retained, including failures and timeouts.

--generate-only stops after generating and validating all nine datasets.
--smoke uses the same panel with reduced inference parameters; its scores are
integration diagnostics. Each inference task has a 1800 s limit, inside the
global budget (12 h by default, maximum 24 h); exhaustion retains partial results
and returns a nonzero status, not a claim of a complete comparison. No images,
catalog defaults, cost files or core implementation are changed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
SIMULATORS = ("genenetweaver", "genespider2", "genesnake")
TOOLS = ("dyngenie3", "swing", "bixgboost", "pfbnet", "nimce", "hstxgb",
         "greynet", "genie3", "grnboost2", "tigress", "aracne3", "clr", "pidc", "ppcor")
AXES = dict(measurement="rna_expression", resolution="bulk", column_kind="timepoints",
            experimental_design="time_series")
TOPOLOGIES = ("ecoli30", "yeast30", "fflatt30")


def load(path):
    return json.loads(Path(path).read_text())


def dump(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")


def write_csv(path, fields, rows):
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def artifact(directory, pattern):
    paths = list(directory.glob(pattern))
    if len(paths) != 1:
        raise RuntimeError(f"Expected one {pattern} under {directory}, found {len(paths)}")
    return paths[0]


def owned_containers(root):
    """Ownership is a resolved bind mount inside this invocation's fresh root."""
    ids = subprocess.check_output(["docker", "ps", "-aq"], text=True, timeout=10).split()
    if not ids:
        return []
    result = subprocess.run(["docker", "inspect", *ids], capture_output=True, text=True, timeout=10)
    # A concurrent --rm container may disappear between ps and inspect.
    containers = json.loads(result.stdout or "[]")
    if result.returncode and not containers and "No such object" not in result.stderr:
        raise RuntimeError(f"Cannot inspect Docker ownership: {result.stderr.strip()}")
    return [c["Id"] for c in containers if any(
        m.get("Type") == "bind" and Path(m["Source"]).resolve().is_relative_to(root.resolve())
        and m.get("Destination") in {"/io", "/io/out", "/work/out", "/work/request", "/work/inputs"}
        for m in c.get("Mounts", []))]


def cleanup(root):
    ids = owned_containers(root)
    if ids:
        subprocess.run(["docker", "rm", "-f", *ids], check=False, capture_output=True, timeout=20)
    if owned_containers(root):
        raise RuntimeError("Benchmark containers remain after cleanup.")


def run_command(command, *, root, deadline, log, timeout=None):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Global benchmark deadline reached.")
    env = dict(os.environ, TMPDIR=str(root / ".tmp"), PYTHONUNBUFFERED="1")
    log.parent.mkdir(parents=True, exist_ok=True)
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {' '.join(map(str, command))}\n  log: {log}", flush=True)
    with log.open("w") as handle:
        child = subprocess.Popen(command, cwd=PROJECT, env=env, stdout=handle,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = child.wait(timeout=min(remaining, timeout or remaining))
        except BaseException:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(child.pid, sig)
                except ProcessLookupError:
                    pass
                try:
                    child.wait(timeout=3)
                    if sig == signal.SIGKILL:
                        break
                except subprocess.TimeoutExpired:
                    pass
            raise
    if code:
        raise RuntimeError(f"CLI exited with {code}; see {log}")


def tool_runs(smoke, cores):
    overrides = {"swing": {"window_width": 7, "min_lag": 1, "max_lag": 2}}
    if smoke:
        overrides.update(dyngenie3={"ntrees": 20}, swing={"window_width": 5, "min_lag": 1, "max_lag": 1, "n_trees": 20},
                         pfbnet={"iter_num": 20}, hstxgb={"iter_num": 20},
                         genie3={"regressor_kwargs": {"n_estimators": 20}}, tigress={"nsplit": 10})
    runs = []
    for tool in TOOLS:
        spec = load(PROJECT / f"andrea/catalog_inference_tools/tools/{tool}/toolspec.json")
        params = {"seed": 1729} if "seed" in spec["params"] else {}
        params.update(overrides.get(tool, {}))
        threading = spec["runtime_resources"]["threading"]
        threads = min(2, cores, threading.get("max_threads") or 2) if threading["supported"] else 1
        runs.append(dict(run_id=tool, tool_id=tool, params=params,
                         execution={"mode": "series_aggregated" if tool == "greynet" else "global"},
                         resources={"threads": threads, "ram_gb": 4, "timeout_seconds": 1800}))
    return {"runs": runs}


def prepare_networks(root, deadline, cores):
    """Use upstream topology APIs in the installed images, without editing them."""
    images = {sim: load(PROJECT / f"andrea/catalog_simulation_data_tools/simulators/{sim}/simulatorspec.json")["docker_image"]
              for sim in SIMULATORS}
    image_log = root / "networks" / "image-ids.log"
    run_command(["docker", "image", "inspect", "--format", "{{json .Id}}", *images.values()],
                root=root, deadline=deadline, log=image_log, timeout=30)
    image_ids = dict(zip(images, (json.loads(line) for line in image_log.read_text().splitlines()), strict=True))
    topologies = []
    for index, name in enumerate(TOPOLOGIES):
        directory = root / "networks" / name
        directory.mkdir(parents=True)
        seed = 3101 + index

        def native(simulator, entrypoint, arguments, label):
            command = ["docker", "run", "--rm", "--cpus", str(min(2, cores)), "--memory", "4g",
                       "--pids-limit", "256", "--user", f"{os.getuid()}:{os.getgid()}",
                       "-v", f"{directory}:/work/out", "-w", "/tmp", "--entrypoint", entrypoint,
                       images[simulator], *arguments]
            dump(directory / f"{label}-command.json", command)
            run_command(command, root=root, deadline=deadline, log=directory / f"{label}.log", timeout=600)

        native("genenetweaver", "python", ["-c",
               "from pathlib import Path; import re; "
               "s=Path('/opt/genenetweaver/sandbox/settings.txt').read_text(); "
               f"s,n=re.subn(r'(?m)^randomSeed\\s*=.*$', 'randomSeed = {seed}', s); "
               "assert n==1; Path('/work/out/settings.txt').write_text(s)"], "settings")
        java = ["-Djava.awt.headless=true", "-Duser.home=/tmp", "-Xmx2g", "-jar",
                "/opt/genenetweaver/gnw-3.1.2b.jar"]
        common = ["-c", "/work/out/settings.txt", "--output-path", "/work/out"]
        if name == "fflatt30":
            native("genesnake", "python", ["-c",
                "import csv,random,numpy as np,genesnake as gs\n"
                "np.random.seed(3103);random.seed(3103)\n"
                "a=gs.grn.make_FFLATTnetwork(NETWORK_SIZE=30,SPARSITY=2.328,RANDOM_SEED=3103,"
                "FFL_ENRICHED=1,NO_CYCLES=0,OTHER_MOTIF_DEPLETION=1,SHUFFLED=0,"
                f"N_CORES_TO_USE={min(2, cores)},self_loops=False,edge_bias=0.62)\n"
                "a.to_csv('/work/out/native_weighted_matrix.tsv',sep='\\t')\n"
                "with open('/work/out/fflatt30-native.tsv','w',newline='') as f:\n"
                " w=csv.writer(f,delimiter='\\t')\n"
                " for source in a.index:\n"
                "  for target in a.columns:\n"
                "   value=float(a.loc[source,target])\n"
                "   if source!=target and value:w.writerow([source,target,'+' if value>0 else '-'])\n"], "native")
            native("genenetweaver", "java", java + ["--transform", *common, "--input-net",
                "/work/out/fflatt30-native.tsv", "--input-net-format", "0", "--network-name", name,
                "--output-net-format", "4"], "transform")
        else:
            source = ("ecoli_transcriptional_network_regulonDB_6_7.tsv" if name == "ecoli30"
                      else "yeast_transcriptional_network_Balaji2006.tsv")
            selection = ["--seed", "crp"] if name == "ecoli30" else ["--scc-seed", "20"]
            native("genenetweaver", "java", java + ["--extract", *common, "--input-net",
                f"/opt/genenetweaver/src/ch/epfl/lis/networks/{source}", "--input-net-format", "0",
                "--network-name", name, "--subnet-size", "30", "--num-subnets", "1", *selection,
                "--rat-selection", "20", "--min-num-regulators", "20", "--output-net-format", "4"], "extract")
        sbml = artifact(directory, "*.xml")
        native("genenetweaver", "java", java + ["--transform", *common, "--input-net",
               f"/work/out/{sbml.name}", "--input-net-format", "4", "--output-net-format", "0"], "export")
        with sbml.with_suffix(".tsv").open() as handle:
            edges = [row for row in csv.reader(handle, delimiter="\t") if row[0] != row[1]]
        genes = sorted({gene for source, target, _ in edges for gene in (source, target)})
        if len(genes) != 30 or any(sign not in {"+", "-"} for _, _, sign in edges):
            raise RuntimeError(f"Unexpected native graph: {name}")
        indegree = {gene: sum(t == gene for _, t, _ in edges) for gene in genes}
        outdegree = {gene: sum(s == gene for s, _, _ in edges) for gene in genes}
        visited, frontier = set(), {genes[0]}
        while frontier:
            visited |= frontier
            frontier = {g for s, t, _ in edges if s in frontier or t in frontier for g in (s, t)} - visited
        # Kahn's ordering leaves cyclic vertices (and their downstream targets).
        pending, order = indegree.copy(), [g for g in genes if not indegree[g]]
        for source in order:
            for s, target, _ in edges:
                if s == source:
                    pending[target] -= 1
                    if pending[target] == 0:
                        order.append(target)
        regulators = sum(degree > 0 for degree in outdegree.values())
        if (len(visited) != 30 or regulators < 3 or not 0 < len(edges) < regulators * 29
                or len({(s, t) for s, t, _ in edges}) != len(edges)
                or (name == "yeast30" and len(order) == 30)):
            raise RuntimeError(f"Native topology fails connectivity, regulator, candidate or cycle checks: {name}")
        targets = [gene for gene in genes if not indegree[gene]]
        for gene in sorted(genes, key=lambda g: (-outdegree[g], g)):
            if len(targets) >= 8:
                break
            if gene not in targets:
                targets.append(gene)
        # Explicit stable native linear coefficients, preserving every off-diagonal sign.
        scale = 0.8 / max(indegree.values())
        matrix = -np.eye(len(genes))
        for source, target, sign in edges:
            matrix[genes.index(target), genes.index(source)] = scale * (1 if sign == "+" else -1)
        eigenvalues = np.linalg.eigvals(matrix)
        dt = 0.1 * float(np.min(np.abs(eigenvalues)))
        slow_rate = -float(np.max(eigenvalues.real))
        if slow_rate <= 0 or np.max(np.abs(1 + dt * eigenvalues)) >= 1:
            raise RuntimeError(f"Unstable native GeneSPIDER2 dynamics: {name}")
        stride = math.ceil(5 / slow_rate / (11 * dt))
        shared, weighted = directory / "shared_signed_network.tsv", directory / "genespider2_weighted_network.tsv"
        for path, weight in ((shared, 1), (weighted, scale)):
            with path.open("w", newline="") as handle:
                writer = csv.writer(handle, delimiter="\t")
                writer.writerow(["target", "regulator", "effect"])
                writer.writerows((t, s, weight if sign == "+" else -weight) for s, t, sign in edges)
                if path == weighted:
                    writer.writerows((gene, gene, -1) for gene in genes)
        topology = dict(name=name, seed=seed, genes=genes, edges=edges, targets=targets, stride=stride,
                        sbml=str(sbml), shared_network=str(shared), weighted_network=str(weighted),
                        genespider2=dict(offdiagonal_scale=scale, native_dt=dt, slow_rate=slow_rate),
                        images=images, image_ids=image_ids, n_regulators=regulators, has_cycles=len(order) < 30,
                        sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (sbml, shared, weighted)})
        dump(directory / "topology.json", topology)
        topologies.append(topology)
    return topologies


def simulation_params(simulator, topology):
    genes, targets = topology["genes"], topology["targets"]
    if simulator == "genenetweaver":
        return dict(network_preset="custom_xml", network_name=topology["name"], solver="ode", expression_variant="normalized",
                    time_series_experiment="dream4_timeseries",
                    steady_state={"maxt_ode": 2000}, time_series={"num_time_series": 3, "maxt": 1100, "dt": 100})
    if simulator == "genesnake":
        return dict(network_source="input_tsv", num_genes=len(genes), time_points=12, draw_pattern="linear",
                    perturbation={"scheme": "targeted", "targets": [targets], "replicates": 3, "effect": 0.5},
                    noise_model="normal", snr=5.0,
                    model_parameters={"max_rna_exp": {"Emin": 0.1, "Emax": 0.1}, "max_prot_exp": {"Emin": 0.1, "Emax": 0.1},
                                      "lambda_RNA": {"Emin": 0.07, "Emax": 0.08}, "lambda_prot": {"Emin": 0.07, "Emax": 0.08}})
    stride = topology["stride"]
    return dict(network_source="input_tsv", num_genes=len(genes),
                time_series={"time_points": 11 * stride, "observation_steps": [i * stride for i in range(12)],
                             "input_vectors": [[-0.5 if gene in targets else 0 for gene in genes]],
                             "replicates_per_condition": 3, "input_noise_std": 0.05})


def validate_dataset(case, topology):
    manifest = Path(case["dataset_manifest"])
    payload = load(manifest)
    with (manifest.parent / payload["dataset"]["expression_matrix"]).open() as handle:
        header, *rows = list(csv.reader(handle, delimiter="\t"))
    expression = np.array([row[1:] for row in rows], dtype=float)
    if (expression.shape != (30, 36) or sorted(row[0] for row in rows) != topology["genes"]
            or not np.isfinite(expression).all() or (np.ptp(expression, axis=1) == 0).any()):
        raise RuntimeError(f"Invalid 30-gene, 36-column expression: {case['dataset_id']}")
    with (manifest.parent / payload["extras"]["column_descriptors"]).open() as handle:
        descriptors = list(csv.DictReader(handle, delimiter="\t"))
    if ([r["column"] for r in descriptors] != header[1:] or
            any(r["observation_type"] != "time_series" or r["time_unit"] != "model_time" for r in descriptors)):
        raise RuntimeError("Temporal descriptors do not match expression.")
    series = {r["series_id"] for r in descriptors}
    times = [np.array([float(r["timepoint"]) for r in descriptors if r["series_id"] == s]) for s in sorted(series)]
    if (len(times) != 3 or any(t.shape != (12,) or not np.isfinite(t).all() or
            not (np.diff(t) > 0).all() or not np.allclose(np.diff(t), np.diff(t)[0]) or
            not np.allclose(t, times[0]) for t in times)):
        raise RuntimeError("Expected three series with twelve common, regular native observations.")
    truth = Path(case["ground_truth_manifest"]).parent / "truth"
    with (truth / "networks.csv").open() as handle:
        edges = sorted([r["source"], r["target"], r["sign"]] for r in csv.DictReader(handle))
    if sorted((truth / "gene_universe.txt").read_text().splitlines()) != topology["genes"] or edges != sorted(topology["edges"]):
        raise RuntimeError(f"{case['dataset_id']} differs from its shared signed topology.")


def export_results(root, state):
    """Do not convert missing/unsupported scores into zero or hide failed methods."""
    def read_report(path, case):
        try:
            return load(path)
        except (OSError, json.JSONDecodeError) as exc:
            # A hard deadline can interrupt the CLI while writing its final report.
            case.setdefault("report_errors", {})[str(path)] = str(exc)
            return {}

    scores, statuses = [], []
    for case in state["datasets"]:
        report = read_report(case["run_report"], case) if case.get("run_report") else {}
        tools = report.get("tools", {})
        live = {}
        if case.get("run_report") and case["status"] in {"timeout", "interrupted", "failed"}:
            path = Path(case["run_report"]).parent / "runtime/execution_state.json"
            if path.exists():
                live = read_report(path, case).get("logical_runs", {})
        for tool in TOOLS:
            result = tools.get("results", {}).get(tool, {})
            measurement = result.get("measurement", {})
            status = tools.get("status_by_tool", {}).get(tool, "skipped" if tool in tools.get("skipped", {}) else case["status"])
            progress = live.get(tool, {})
            if status not in {"completed", "completed_with_warnings", "failed", "skipped"} or not report:
                status = progress.get("status", status)
            if case["status"] in {"timeout", "interrupted", "failed"} and status in {"queued", "pending", "running", "planned"}:
                status = case["status"]
            statuses.append(dict(simulator=case["simulator"], topology=case["topology"], dataset=case["dataset_id"], tool=tool,
                status=status,
                reason=result.get("error") or tools.get("skipped", {}).get(tool) or "; ".join(progress.get("errors", [])) or
                       (case.get("error", "") if status not in {"completed", "completed_with_warnings"} else ""),
                resource_reason=result.get("resource_outcome", {}).get("reason"),
                task_wall_seconds=measurement.get("child_wall_time_sum_seconds", measurement.get("wall_time_seconds")),
                cpu_seconds=measurement.get("cpu_time_seconds"), warnings=json.dumps(result.get("warnings", progress.get("warnings", [])))))
        if case.get("evaluation_report"):
            for row in read_report(case["evaluation_report"], case).get("metrics", []):
                if row["context"] == "global":
                    scores.append(dict(row, simulator=case["simulator"], topology=case["topology"], dataset=case["dataset_id"], tool=row["catalog_tool_id"]))
    write_csv(root / "tool_status.csv", ["simulator", "topology", "dataset", "tool", "status", "reason", "resource_reason",
                                       "task_wall_seconds", "cpu_seconds", "warnings"], statuses)
    write_csv(root / "metrics.csv", ["simulator", "topology", "dataset", "tool", "level", "status", "reason", "aupr", "auroc",
                                   "f1_at_truth_count", "epr_at_truth_count", "n_candidates", "n_truth_edges"], scores)
    summary = []
    for simulator in SIMULATORS:
        for tool in TOOLS:
            for level in ("directed", "topology"):
                rows = [r for r in scores if (r["simulator"], r["tool"], r["level"]) == (simulator, tool, level)]
                values = [r for r in rows if r["status"] in {"ok", "partial"} and r.get("aupr") is not None and r.get("auroc") is not None]
                summary.append(dict(simulator=simulator, tool=tool, level=level, n_valid=len(values),
                                    n_planned=len(state["topologies"]), mean_aupr=mean(r["aupr"] for r in values) if values else None,
                                    mean_auroc=mean(r["auroc"] for r in values) if values else None))
    write_csv(root / "summary.csv", ["simulator", "tool", "level", "n_valid", "n_planned", "mean_aupr", "mean_auroc"], summary)
    write_csv(root / "datasets.csv", ["dataset_id", "topology", "simulator", "status", "dataset_manifest", "ground_truth_manifest"], state["datasets"])
    dump(root / "benchmark_report.json", state)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output-dir", type=Path, default=PROJECT / "benchmark_runs")
    parser.add_argument("--max-hours", type=float, default=12, help="Total budget including cleanup; at most 24 h (default 12).")
    parser.add_argument("--max-cores", type=int, default=min(8, len(os.sched_getaffinity(0))))
    parser.add_argument("--max-ram-gb", type=float, default=16)
    parser.add_argument("--smoke", action="store_true", help="Same nine datasets, reduced inference parameters; not scientific results.")
    parser.add_argument("--generate-only", action="store_true", help="Generate and validate all nine datasets without running inference.")
    args = parser.parse_args(argv)
    if not math.isfinite(args.max_hours) or not 0.05 <= args.max_hours <= 24 or args.max_cores < 1 or not math.isfinite(args.max_ram_gb) or args.max_ram_gb < 4:
        parser.error("Require 0.05 <= max-hours <= 24, max-cores >= 1 and max-ram-gb >= 4.")
    start = time.monotonic()
    deadline = start + args.max_hours * 3600 - 120  # Reserve bounded cleanup/report time.
    root = args.output_dir.resolve() / datetime.now(timezone.utc).strftime("temporal_%Y%m%dT%H%M%S_%fZ")
    (root / ".tmp").mkdir(parents=True, exist_ok=False)
    state = dict(status="running", mode="smoke" if args.smoke else "scientific_pilot", topologies=list(TOPOLOGIES),
                 expected_datasets=9, tools=list(TOOLS),
                 config=vars(args) | {"output_dir": str(root)}, datasets=[])
    dump(root / "tools-params.json", tool_runs(args.smoke, args.max_cores))
    (root / "design.txt").write_text(__doc__ + "\n")
    sequence = 0

    def cli(*command, timeout=None):
        nonlocal sequence
        sequence += 1
        run_command([sys.executable, "-m", "andrea", *map(str, command)], root=root, deadline=deadline,
                    log=root / "logs" / f"{sequence:02d}_{command[0]}.log", timeout=timeout)

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt("Benchmark interrupted.")

    previous = signal.signal(signal.SIGTERM, interrupted)
    code = 0
    try:
        for index, topology in enumerate(prepare_networks(root, deadline, args.max_cores)):
            for simulator, suffix, seed, input_key, network, fmt in (
                ("genenetweaver", "gnw", 4101 + index, "gnw_dynamical_network", topology["sbml"], "xml"),
                ("genespider2", "gs2", 4201, "regulatory_network", topology["weighted_network"], "tsv"),
                ("genesnake", "snake", 7101 + index, "regulatory_network", topology["shared_network"], "tsv"),
            ):
                config = root / "configs" / topology["name"] / simulator
                dump(config / "scenario.json", dict(schema_version="1.0", id=f"{topology['name']}_{suffix}", data_axes=AXES,
                     truth_requirements={"contexts": ["global"]}, organism={"taxonomic_group": "synthetic", "ncbi_taxon_id": None},
                     requested_extras=["tf_list", "column_descriptors"], inputs={input_key: {"path": network, "format": fmt}}))
                run = dict(run_id=simulator, simulator_id=simulator, replicates=1, base_seed=seed,
                           params=simulation_params(simulator, topology))
                if simulator == "genesnake":
                    run["native_outputs"] = ["noise_free_expression", "network_matrix", "perturbation_matrix", "model_state"]
                dump(config / "runs.json", {"schema_version": "1.0", "runs": [run]})
                generated = root / "generated" / topology["name"] / simulator
                cli("generate-data", "execute", "--scenario", config / "scenario.json", "--simulator-runs", config / "runs.json",
                    "--output-dir", generated, "--max-parallel-tasks", 1, "--max-cores", min(2, args.max_cores), "--max-ram-gb", 4, timeout=600)
                manifest = artifact(generated, "*/benchmark-manifest.json")
                generated_datasets = load(manifest)["datasets"]
                if len(generated_datasets) != 1:
                    raise RuntimeError(f"Expected one dataset per topology and simulator: {config}")
                dataset = generated_datasets[0]
                case = dict(dataset_id=dataset["dataset_id"], simulator=simulator, topology=topology["name"], status="not_started",
                            dataset_manifest=str(manifest.parent / dataset["dataset_manifest"]),
                            ground_truth_manifest=str(manifest.parent / dataset["ground_truth_manifest"]))
                state["datasets"].append(case)
                validate_dataset(case, topology)
                case["preflight"] = str(root / "preflight" / f"{case['dataset_id']}.json")
                cli("infer-network", "preflight", "--dataset-manifest", case["dataset_manifest"], "--tools-params", root / "tools-params.json",
                    "--output-json", case["preflight"], timeout=120)
                if set(load(case["preflight"])["runs"]["selected"]) != set(TOOLS):
                    raise RuntimeError(f"Not every planned method passed preflight: {case['dataset_id']}")
                case["validated"] = True
                export_results(root, state)

        # Topology-major order: the first three evaluations cover all engines.
        datasets = state["datasets"]
        for case in ([] if args.generate_only else datasets):
            directory = root / "analysis" / case["dataset_id"]
            case["status"] = "running"
            export_results(root, state)
            try:
                cli("infer-network", "execute", "--dataset-manifest", case["dataset_manifest"], "--tools-params", root / "tools-params.json",
                    "--output-dir", directory / "inference", "--max-cores", args.max_cores, "--max-ram-gb", args.max_ram_gb,
                    "--planner", "heuristic", "--output-profile", "canonical")
                case["run_report"] = str(artifact(directory / "inference", "*/run_report.json"))
                cli("evaluate-inference", "--run-report", case["run_report"], "--ground-truth-manifest", case["ground_truth_manifest"],
                    "--output-dir", directory / "evaluation", timeout=600)
                case["evaluation_report"] = str(artifact(directory / "evaluation", "*/evaluation_report.json"))
                request = directory / "comparison-request.json"
                dump(request, dict(schema_version="1.0", id=case["dataset_id"], sources=[dict(source_id=case["dataset_id"],
                     run_report=case["run_report"], evaluation_report=case["evaluation_report"])]))
                cli("compare-networks", "--request", request, "--output-dir", directory / "comparison", timeout=600)
                case["comparison_report"] = str(artifact(directory / "comparison", "*/comparison_report.json"))
                report = load(case["run_report"])["tools"]
                case["status"] = "completed_with_failures" if report["failed"] or report["skipped"] else "completed"
            except RuntimeError as exc:
                case.update(status="failed", error=str(exc))
                partial = list((directory / "inference").glob("*/run_report.json"))
                if len(partial) == 1:
                    case["run_report"] = str(partial[0])
                cleanup(root)
            export_results(root, state)
        state["status"] = "generated" if args.generate_only else ("completed" if all(c["status"] == "completed" for c in datasets) else "incomplete")
        code = int(state["status"] not in {"completed", "generated"})
    except (Exception, KeyboardInterrupt) as exc:
        state.update(status="interrupted" if isinstance(exc, KeyboardInterrupt) else "incomplete", error=str(exc))
        for case in state["datasets"]:
            if case["status"] == "running":
                status = "timeout" if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) else ("interrupted" if isinstance(exc, KeyboardInterrupt) else "failed")
                case.update(status=status, error=str(exc))
                partial = list((root / "analysis" / case["dataset_id"] / "inference").glob("*/run_report.json"))
                if len(partial) == 1:
                    case["run_report"] = str(partial[0])
        code = 1
    finally:
        try:
            cleanup(root)
        except Exception as exc:
            state["cleanup_error"] = str(exc)
            state["status"] = "incomplete"
            code = 1
        state["elapsed_seconds"] = round(time.monotonic() - start, 3)
        export_results(root, state)
        signal.signal(signal.SIGTERM, previous)
    print(f"{state['status']}: {root}\nReview summary.csv, tool_status.csv and benchmark_report.json.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
