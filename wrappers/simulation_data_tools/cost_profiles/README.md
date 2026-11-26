# Simulator Cost Benchmark Profiles

Optional per-simulator profile configs for
`wrappers/simulation_data_tools/scripts/benchmark_costs.py`.

Each file is named `<simulator_id>.json`. A profile config declares which
scientific/runtime combinations are worth benchmarking. In this directory,
“profile” means a benchmark combination, not an old canonical simulator profile.
Each combination is defined by semantic axes (`data_axes`), requested truth
context families (`truth_requirements`), requested extras, inputs, params and
runtime resources. The script expands each selected benchmark profile across the
requested size, thread and RAM matrix.

Before running a full benchmark, inspect the resolved matrix with:

```bash
make benchmark-simulator-costs ARGS="--plan-only"
```

To refresh selected profiles without replacing other measurements, repeat
`--profile` for the profiles to run and pass `--merge-existing`. This mode
requires at least one explicit profile. An incomplete matrix is not persisted,
any existing entry for that profile is preserved, and the command exits
non-zero.

For resumable measurements with normalized-output and actual-dimension checks,
use the companion runner to extend an existing `cost.json`. For example:

```bash
python wrappers/simulation_data_tools/scripts/extend_cost_profiles.py \
  --profile boolode:representative_size_grid \
  --threads 1 --ram-gb 8 --repeats 3 \
  --results-dir release-logs/simulator-size-calibration
```

Add `--plan-only` to inspect the matrix first. Repeating the command reuses
successful observations only when their recipes, images, inputs, resources and
output hashes still match. Failed or interrupted attempts remain available for
inspection and are not silently retried. A selected profile is published only
after its complete matrix succeeds; unrelated profiles remain unchanged. To
retain an older resource matrix, add a distinct profile rather than replacing
its identity with a different matrix.

The extension plan is JSON with semantic modes, resolved base parameters,
dimension mappings, profile hashes, resources, total run allocations and a
sequential timeout budget. `--plan-only` requires no Docker and performs no
measurement or evidence write. Execution freezes `plan.json` before measuring;
changed plans require a new results directory. The timeout allocation counts all
repetitions before verified reuse and excludes setup/output/native validation;
it is not an observed ETA. Complete aggregate profiles are reused only after
their retained individual receipts and output inventories are verified again.
Missing evidence does not authorize reuse of an aggregate timing.

For a simulator with no `cost.json`, plan every registered profile with the
same resumable runner:

```bash
python wrappers/simulation_data_tools/scripts/extend_cost_profiles.py \
  --simulator SIMULATOR_ID --threads 1,2,4,8 --ram-gb 8,32 --repeats 3 \
  --timeout 1800 --results-dir release-logs/simulator-calibration --plan-only
```

This runner measures the current catalog image by immutable ID and checks the
exported data and observed dimensions. Remove `--plan-only` when the exact
catalog images and requested resources are available. The runner defaults to
one observation at a time. Pass `--concurrency 0` to run independent
observations together. Each measurement and its native validation use a
CPU set reserved by the inference cost runner's shared resource broker. When
running both campaigns, use the same `--resource-state-dir`, CPU and RAM
limits and headroom. Set `--max-concurrent-jobs 4` on all coordinators to admit
at most four measurements across both campaigns. The broker accounts for memory reservations and keeps
other measurements off sibling hardware threads. Queue time and output
validation are outside the measured simulation time. The runner retains
timeout, OOM and error observations in the evidence
and resumes at unrecorded slots. A full simulator campaign writes its cost
atomically after every registered profile passes coverage.

The `representative_size_grid` profiles hold out an intermediate sample count
for independent validation. Model or input networks with a fixed gene universe
vary only their supported column dimension. Unless explicitly declared as a
requested budget (see dyngen below), `cells` means actual exported expression
columns, including samples, perturbations or timepoints. In the
short BoolODE recipes, one unsampled trajectory produces seven columns; its
mapping therefore uses a multiplier of seven. Checkpoint demonstrations in
GRouNdGAN measure generation from the embedded model, not model training or
biological realism.

The additional mode-specific `*_size_grid` profiles cover dropout, technical
noise, differentiation, perturbations and spatial outputs independently. Their
gene and column axes vary independently where the native simulator permits it;
a fixed network or perturbation table retains its actual supported dimensions.
These grids supplement existing measurements instead of relabelling them.

The extension runner records `benchmark_config.dimension_semantics` and the
verified output dimensions of each repeat in the runtime point's feature vector.
For dyngen, the gene coordinate is the **requested gene budget**: the native
simulator may allocate additional TFs to populate its backbone modules. The
runner checks the actual TF count plus the requested targets and housekeeping
genes against the exported expression matrix. It never asserts that a budget
of 50 produced exactly 50 genes. Dyngen assigns each cell to its highest-membership
native milestone. A bifurcating backbone can therefore export more than two
groups. Its profiles set both group and population counts to zero (unspecified
at planning time), including when grouped truth or outputs are requested.
Each observation with a groups file retains the actual number of distinct
exported groups in `validation.observed_groups`.

Dyngen snapshot profiles also declare `cells: requested_cell_budget`. In native
dyngen 1.1.1, a branch with only one available simulation step contributes no
sampled cells, without reallocating its share. The runner reconstructs this
allocation from the saved native model in the measured immutable image and
checks the exported expression against `dataset.rds`, outside the timed run.
Every repeat records the requested, expected and observed cell counts, omitted
cells and uncovered branches. Undersampling warnings are retained in costs and
plans. A valid cost measurement of that request does **not** establish full
requested cell coverage or biological adequacy. No cells are fabricated, no
seed is retried until a preferred result appears, and unexplained dimension
mismatches still fail validation. Synchronised dyngen experiments and all other
simulators retain exact exported-column validation.

After a reviewed validation-only change to the extension runner, explicit
`--revalidate-from-runner SHA256` can preserve successful observations. It
requires unchanged execution identities and output inventories, reruns current
validation and archives each original receipt. Failed measurements cannot be
reused through this option. The runner fingerprint includes its native R
validation script.

Simulator ETA remains a conservative scheduling budget based on measured p90
durations. Plans additionally expose `eta_provenance.runtime_estimates` with
`typical_seconds` (measured medians) and `planning_seconds`. Three repetitions
do not establish a calibrated 90% prediction interval. Mandatory extras count
as the same workload whether requested explicitly or supplied automatically.
Interpolation requires matching recipes/resources and measured geometric
support. Bounded affine extrapolation may use two nearby points on a measured
axis when startup and marginal costs are nonnegative; it remains explicitly
uncalibrated. Otherwise the planner reports a scheduling heuristic.

By default the benchmarker requests sizes `50x20`, `100x40`, `200x80`, threads
`1,2,4,8`, RAM limits `8,16,32,64` GB, one repeat and a per-run timeout of
1800 seconds. Thread values are filtered against each simulator's
`runtime_resources.threading` contract, so serial simulators are benchmarked
only with `threads=1`. RAM values and CPU counts are also capped by host-level
`--max-ram-gb` and `--max-cpu`.

If a run exceeds `--timeout`, the benchmarker classifies it as `timeout` and
explicitly removes the Docker container before continuing.

The size matrix uses `GENESxCELLS`. `dimension_params` tells the benchmarker how
to map those dimensions to simulator params. Use a string when one param controls
the dimension, a weighted object when total genes are split across multiple
params, or `{"fixed": N}` when an upstream bundle/model has a fixed public gene
or column count and no simulator parameter can change it.

Example:

```json
{
  "cost_relevant_params": ["num_cells", "tree_preset"],
  "dimension_params": {
    "cells": "num_cells",
    "genes": "num_genes"
  },
  "input_source_params": ["grn_source", "tree_preset"],
  "profiles": [
    {
      "id": "single_cell_cells_trajectory_global_default",
      "data_axes": {
        "measurement": "rna_expression",
        "resolution": "single_cell",
        "column_kind": "cells",
        "experimental_design": "trajectory"
      },
      "truth_requirements": {
        "contexts": ["global"]
      },
      "requested_extras": ["tf_list"],
      "param_overrides": {"tree_preset": "phyla1"}
    }
  ]
}
```

Conditional simulator inputs are explicit. If a profile sets a parameter value
that activates `simulatorspec.extra_inputs.conditional_required`, the profile must provide
that input in its `inputs` object.

Use `input_source_params` for params that define which upstream data source is
used. Those values are copied into `benchmark_config.input_profile.input_source_modes`.

The reusable input-file contract itself lives in
`andrea/catalog_simulation_data_tools/input_specs/`; cost profiles only decide
which declared simulator inputs are present for a benchmarked configuration.

Generated `cost.json` runtime points include a `feature_vector` with flat
semantic fields intended for planner models:

- `expression_profile`: copied from `data_axes.resolution`.
- `column_kind`: copied from `data_axes.column_kind`.
- `experimental_design`: copied from `data_axes.experimental_design`.
- `truth_context_families`: copied from `truth_requirements.contexts`.
- `extras`, `requested_extras` and `effective_extras`.

Every benchmarked profile must include `tf_list` in `effective_extras`, and the
container must produce `extras/tf_list.txt`. Measurements made without that
candidate-regulator artifact must be rerun; they must not be relabelled.

`validate_simulator_costs.py` checks that those fields stay synchronized with
the benchmark config and measured runtime point.

For release calibration, use `--catalog-images --repeats 3 --results-dir PATH`.
This measures the current catalog image by immutable local ID without rebuilding.
Per-simulator evidence directories retain inputs, outputs, stdout/stderr, raw
measurements, resolved configuration and hardware/source/image provenance.
Filtered cost writes require `--merge-existing`; unselected profiles are preserved.
The provenance validator determines whether retained historical measurements
match the current specs/images; do not assume they all require remeasurement.
Timings from tiny or demonstration input bundles characterize those bundles only;
particularly, GRouNdGAN toy bundles are untrained smoke fixtures, not biological
validation or a calibrated model of training on real expression data.

## Current simulator calibration panels

Dyngen's bifurcating default panel keeps the native automatic TF count and
includes the default 32 trajectories, 50 targets, 50 housekeeping genes and
1,000 requested cells. Its gene budget counts the explicitly requested targets
and housekeeping genes. Automatic TFs are included in the observed dimension.
The GRouNdGAN toy panel includes the default 100 cells and library size 1,000.
The SynTReN observational panel includes the default 200 genes, 10 observations
and burn-in of 1,000.

GeneNetWeaver includes the built-in steady-state and temporal defaults plus
custom temporal fixtures with 10, 100 and 200 genes. The
`CalibrationModules100.xml` and `CalibrationModules200.xml` fixtures repeat
the checked-in 10-gene model with disjoint gene identifiers. Each module retains
its original reactions and their kinetic parameters. The profiles measure
these fixed networks at a fixed integration horizon with 11 or 21 observations
and varying numbers of trajectories. The custom 10-gene panel uses 21
observations per trajectory.

GeneSPIDER2 includes the 50/100/200-gene generated-network grid, a six-course
profile and two fixed custom networks with observation selection. The 100-gene
TSV repeats eleven disjoint nine-gene blocks of the checked-in regulatory
network and adds one terminal gene. The 9-gene fixture exercises two explicit
input conditions. The 100-gene fixture measures the automatic single-condition
path. The custom profiles cover the workload of their declared fixtures. A
separate grouped single-cell `scalefree2` profile retains the CMPB measurements'
workloads of 12 genes and 48, 96 or 192 columns in a crossed gene/column grid.

The GRouNdGAN perturbational toy4, toy20 and toy50 profiles include six actual
expression columns. The old CMPB request parameter `generation.num_cells=6`
generates six control/perturbed pairs, so the same workload is registered at
twelve exported columns. Both workloads are registered in the Osaka panel.

GeneSNAKE's free gene and sample axes have crossed dimension points. Its
diagonal perturbation panels choose shared column counts that are divisible by
the number of genes. The custom network panels keep their fixed gene axis.

## Separate coverage and prediction acceptance

Follow the shared [integration workflow](../../../docs/INTEGRATION_WORKFLOW.md).
The simulator validator's original capability/extras coverage check does not
test size geometry. The additional opt-in check reports every profile and
resource assignment separately:

```bash
python wrappers/simulation_data_tools/scripts/validate_simulator_costs.py \
  --simulator SIMULATOR_ID --require --require-provenance --require-coverage \
  --coverage-report /path/to/simulator-coverage.json
```

It requires at least three successful repetitions, complete declared point
matrices, three levels on each free size axis with independent crosses, and the
registered recipe sizes. Explicitly fixed dimensions in native model/network
mappings remain fixed. A recipe that delegates its sizes to the benchmark CLI
is assessed against the historical campaign's declared sizes. The report retains
requested-budget semantics; this gate does not claim actual exported dimensions
equal budgets or certify biological adequacy. Current readers cover genes and
total columns only; bulk time series also require evidence for timepoints per
series, independent series/replicates and dynamic parameters.

Geometric support can retain partial points with at least the declared number
of successful repetitions (minimum three); failures remain counted separately
as `failed_repetitions` per resource for reliability review. The benchmark and
extension runners retain their own conservative publication/reuse policies.

Single-size and diagonal profiles can pass schema, semantics and provenance
while failing this stricter geometric acceptance. Custom-network profiles
require explicit metadata for scientifically fixed axes. Do not relabel or
overwrite measurements to make the check pass. A justified exception needs
scientific evidence and a reviewed contract, followed by a suitable
domain-specific coverage check.

Independent prediction validation is a third outcome. Reserve new dimensions
and workloads, freeze predictions/thresholds and the exact estimator/cost
snapshot, retain at least three validation-only timings and do not import them
into calibration. Use the shared
[`validate_cost_predictions.py`](../../validate_cost_predictions.py); its
authoritative manifest contract is available through `--help`, and the
[inference cost guide](../../inference_tools/cost_profiles/README.md#acceptance-of-new-integrations)
describes evidence preparation and limits. The checker verifies artifacts,
disjoint declared receipts/inputs and observed error/budget thresholds by
profile/resource stratum. Provenance review must still establish independence,
complete training membership and the chronology of freezing. Neither a full
grid nor three repeats establishes an extrapolation guarantee or a calibrated
prediction interval.

### Frozen Osaka validation cases

[`validation/osaka.json`](validation/osaka.json) registers 24 interpolations
with four cases per simulator and three independent-of-calibration timings
per case. Every case fixes its seed, size, thread/RAM assignment and resolved
calibration recipe fingerprint. Repeat the same registered input within each
case to measure timing variation. Fixed models and shared resources stay
constant. The seeded request and size differ from the calibration request.
Each case requires an error of at most 30% for the predicted typical duration
against the observed median and all three observed durations within the
scheduling ETA. These gates are assessed per case.

Inspect a case without running it:

```bash
python wrappers/simulation_data_tools/scripts/extend_cost_profiles.py \
  --validation-case genespider2-grouped-scalefree2-columns \
  --results-dir release-logs/genespider2-heldout --plan-only
```

After calibration, derive the predictions from the frozen cost and estimator
artifacts and seal them in the shared prediction plan. Use the case's pinned
calibration recipe fingerprint as its `params_sha256`. The runner computes
`hardware_id` as the SHA-256 of the serialized, sorted `platform`, `cpu_model`,
`logical_cpus`, `host_memory_bytes` and `docker_server` fields from
`measurement-environment.json`. To collect independent timings, replace
`--plan-only` with `--prediction-plan /path/to/sealed-forecast.json` and use
an independent evidence directory. The runner checks the proposed workload,
frozen forecast, source, hardware and immutable image, saves measurements and
leaves the cost catalog untouched. Outcome counts retain timeouts, failures
and successes separately from geometric coverage. Use the resolved request
as primary input evidence and staged model files as shared input evidence
when constructing the manifests for the shared checker.
