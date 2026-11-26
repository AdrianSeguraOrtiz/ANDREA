# GeneSPIDER2 Integration Decisions

The active simulator contract is
`andrea/catalog_simulation_data_tools/simulators/genespider2/simulatorspec.json`.

## Upstream And Packaging

- Simulator id: `genespider2`
- Public project: `GeneSPIDER2`
- Implementation URL: `https://bitbucket.org/sonnhammergrni/genespider`
- Pinned commit: `0ac785abf89dbf65cb01132da703d0e75196abc2`
- Docker image: `adriansegura99/simulator_genespider2:1.2.0`
- Publications:
  - `https://doi.org/10.1093/nargab/lqae121`
  - `https://doi.org/10.1039/c7mb00058h`
- First author: `Mateusz Garbulowski`

Source evidence in the pinned upstream repository:

- `README.md`
- `+datastruct/scalefree.m`
- `+datastruct/scalefree2.m`
- `+datastruct/noise.m`
- `+datastruct/scdata.m`
- `+datastruct/simts.m`
- `+datastruct/@Network/Network.m`

Packaging decision:

- GeneSPIDER2 is MATLAB-only. Octave is not compatible with the pinned source because the public API uses MATLAB `arguments` blocks, tables/groupcounts and Statistics Toolbox distributions.
- The checked-in application was compiled from `run_genespider2.m` with MATLAB Compiler; the Dockerfile does not compile it. The final container installs MATLAB Runtime R2026a Update 3 from MathWorks and runs the compiled binary; no MATLAB license is needed at runtime.
- The container also clones the pinned upstream repository for audit/provenance, but runtime execution does not depend on the local evidence `repo/` directory.
- The wrapper executes public upstream functions from the compiled package: `datastruct.scalefree2`, `datastruct.scalefree`, `datastruct.noise`, `datastruct.scdata`, `datastruct.simts` and `datastruct.Network`. No simulator source or numerical recurrence is patched.
- Image `1.2.0` isolates these changes from the image referenced by the paper and replication package on `main`. Earlier image tags must not be retagged or overwritten. The upstream simulator commit is unchanged; this is a new wrapper release.

## Claimed Capabilities

| Capability | `data_axes` | Truth | Required/fixed extras |
| --- | --- | --- | --- |
| Bulk perturbational | `rna_expression`, `bulk`, `perturbations`, `perturbational` | `global` native | `column_descriptors`, `interventions` |
| Bulk time-series | `rna_expression`, `bulk`, `timepoints`, `time_series` | `global` native | `column_descriptors` |
| Single-cell perturbational | `rna_expression`, `single_cell`, `cells`, `perturbational` | `global` native | `column_descriptors`, `interventions` |
| Single-cell perturbational grouped | `rna_expression`, `single_cell`, `cells`, `perturbational` | `global` native, `group` derivable | `groups`, `column_descriptors`, `interventions` |

Truth semantics:

- `A(target, regulator)` non-zero, non-diagonal values become public edges with `source=regulator`, `target=target`.
- `score=abs(A[target, regulator])`.
- `sign=+` for positive activation and `sign=-` for negative repression.
- `context=global` is native because every selected GeneSPIDER2 mode consumes one fixed upstream GRN matrix.
- `context=group:<id>` is derivable for the grouped single-cell capability: the wrapper derives public groups by deterministic expression clustering and duplicates the fixed global GRN for every observed group. This is fixed-GRN group truth, not group-specific rewiring.
- `column` truth is not claimed. GeneSPIDER2 does not emit perturbation-, timepoint- or cell-specific GRNs.

## Parameters And Bindings

Public parameter surface:

- `network_source`: `scalefree2`, `scalefree` or `input_tsv`. `scalefree` uses the native defaults `pin=0.5`, `pout=0.3`, `rank_check=true`; its seed size `2*round(average_degree)` must not exceed `num_genes`. Full rank does not guarantee stable dynamics. Image `1.2.0` defaults to `scalefree` so the native rank check avoids the zero simts step of singular generated matrices; `scalefree2` remains an explicit option, with no automatic fallback between generators.
- `num_genes`, `average_degree`.
- `network.scalefree2_alpha`, `network.activation_probability`.
- `perturbation.replicates_per_gene`, `perturbation.strength`.
- `bulk.snr`, `bulk.snr_model`.
- `single_cell.snr`, `single_cell.control_snr`, `single_cell.snr_model`, `single_cell.raw_counts`, `single_cell.right_tail`, `single_cell.negbin_prob`, `single_cell.dispersion`, `single_cell.n_clusts`, `single_cell.logbase`, `single_cell.ds_min`, `single_cell.ds_max`.
- `time_series.time_points`, `time_series.perturbed_gene_index`, `time_series.perturbation_strength`, `time_series.input_noise_std`, `time_series.input_vectors`, `time_series.input_noise_by_gene`, `time_series.replicates_per_condition`, `time_series.observation_steps`.
- `grouping.method=kmeans_expression`.

Design mapping:

- Bulk perturbational and single-cell perturbational build `P = -strength * repmat(eye(num_genes), 1, replicates_per_gene)` and pass it to GeneSPIDER2.
- Bulk perturbational computes `X = Net.G * P` and calls `datastruct.noise`.
- Bulk time-series calls the unchanged `datastruct.simts(A,p,tids,stdp,false)` for every condition and replicate on one shared `A`. The wrapper exports selected existing states with the original simulator time coordinates; it does not interpolate or change the integrator.
- Single-cell perturbational calls `datastruct.scdata(A, P, ...)`. Output may be
  raw counts or signed log-fold changes depending on `raw_counts`; it is not
  always non-negative RNA counts. The native `n_clusts` does not export cell
  labels; ANDREA's groups are a separate seeded clustering of expression.

Not exposed:

- `threads`, workers or cores as simulator params. `runtime_resources.threads` maps to MATLAB `maxNumCompThreads`.
- `datastruct.large_scalefree` and `datastruct.stabilize`. Their vendored CVX/stabilization dependencies are not included in the verified compiled package. The capability exists upstream, but ANDREA does not claim it until a portable CVX/runtime packaging route is proven.
- `randomNet`, `smallworld`, `optimalP*`, `dataRunParameters` and GeneSPIDER inference methods. They are outside the selected simulator contract.
- Arbitrary steady-state perturbation matrices `P`. The existing per-gene design remains in bulk/single-cell perturbational modes. Temporal `input_vectors` expose constant native `simts` inputs through parameters, without adding an inference input type.
- Arbitrary initial states, time-varying temporal inputs, a replacement solver, a custom integration step or extra measurement noise. These are not controls offered by the native `simts` interface.

Conditional inputs:

- `regulatory_network` is required when `network_source=input_tsv`.
- Reused input spec: `andrea/catalog_simulation_data_tools/input_specs/regulatory_network.json`.
- Wrapper mapping: `effect` becomes `A[target, regulator]`; `num_genes` must match the unique gene count. All declared gene IDs, including those in zero-effect rows, are retained and sorted lexicographically. Duplicate regulator-target pairs are rejected. Explicit diagonal coefficients, including zero, are preserved; only missing diagonals receive the documented default `-1`. Diagonal coefficients affect simulation but are excluded from public non-self regulatory truth.

## Extras

Standardized extras are derived by the wrapper from native outputs:

- `interventions`: derived from generated perturbation metadata.
- `column_descriptors`: one aligned table for perturbation columns/cells and time-series metadata; the latter reads the time grid exported by the MATLAB calculation itself.
- `groups`: deterministic expression clustering for grouped single-cell runs.
- `column_phenotypes`, `cluster_identities`: derived from `groups`.
- `enrichment_background`: expression gene universe.
- `prior_grn`: truth-derived oracle prior.
- `prior_grn_by_group`: duplicated fixed-GRN prior per derived group.
- `tf_list`: genes with at least one outgoing public truth edge.

Not claimed:

- `pseudotime`, `lineage_tree`, `spatial_coordinates`, `chromatin_accessibility`, `chromatin_regions`, `cell_cell_interactions`.

## Output Normalization

- `expression.tsv`: rows are public gene IDs; columns are perturbation IDs, timepoint IDs or cell IDs depending on `data_axes.column_kind`.
- `truth/networks.csv`: `source,target,score,sign,evidence,context`.
- `truth/gene_universe.txt`: exact expression row universe.
- `extras/`: only requested/effective standardized extras are written.
- `native/`: selected native GeneSPIDER2/MATLAB outputs copied from raw upstream artifacts and listed in `simulator-output-manifest.json`.
- `provenance/raw/`: original request, resolved params, MATLAB request, compiled MATLAB logs, raw upstream matrices, `.mat` snapshots and session info.
- `simulator-output-manifest.json`: points to all normalized outputs and native outputs.

These outputs are sufficient for `generate-data` to build `dataset-manifest.json` for `infer-network` and `ground-truth-manifest.json` for `evaluate-inference`.

## Runtime Resources

- `runtime_resources.threading.supported=true`.
- `default_threads=1`, `max_threads=64`.
- The MATLAB entrypoint calls `maxNumCompThreads(runtime_resources.threads)` before invoking GeneSPIDER2 functions.
- No simulator-level worker count or MATLAB `parpool` is exposed.

## Validation Matrix

Smoke configs:

- `genespider2_bulk_perturbational_global.json`
- `genespider2_bulk_time_series_global.json` (shared input DAG, two input conditions, two stochastic replicates, per-gene noise and selected native observations)
- `genespider2_bulk_time_series_scalefree.json` (native full-rank network generator and scalar single-gene input/noise path)
- `genespider2_single_cell_perturbational_global.json`
- `genespider2_single_cell_perturbational_grouped.json`
- `genespider2_single_cell_custom_network.json`

The matrix covers every declared semantic capability, every declared standardized extra, required truth context families (`global`, `group:`) and the conditional `regulatory_network` input path.

Use the shared simulator spec/config validators and smoke runner for these
cases. Verify generated dataset/truth manifests through `generate-data`, the
ordinary `infer-network` preflight, and the wrapper regression tests. Functional
fixtures do not calibrate costs or establish biological realism.

The Dockerfile runs an existing compiled application; it does not compile
MATLAB source during the Docker build. Recompiling `run_genespider2.m` requires
MATLAB Compiler, while execution needs only the matching MATLAB Runtime.
Upstream source and compiled executable are separate provenance components;
a source pin alone does not establish which executable was built.

## Common column metadata contract

The public column-metadata extra is `column_descriptors.tsv`; all measured
columns remain in `expression.tsv`. For generated bulk time series, the writer
emits `sampling_design=longitudinal`, `model_time` coordinates, native trajectory
identity, a condition constant along each trajectory, explicit simulated
replicate/observation labels and one technical measurement per observation.
Model coordinates are not asserted to be physical elapsed time. Perturbational
samples and sampled cells use generic metadata without a longitudinal claim.
Independent steady-state measurements, when supplied, belong in the same
expression matrix and use `observation_type=steady_state`; their sampling-design,
series and time fields are empty.

## Native time series and compiled source

Every trajectory is obtained by calling the unmodified pinned
`datastruct.simts(A,p,tids,stdp,false)`. That function starts at zero, keeps the
input vector constant and chooses `dt = 0.1 * min(abs(eig(A)))`. The adapter
calculates the same grid to label native states and rejects nonfinite or
nonpositive steps. It does not substitute another step, stabilize the network,
change coefficients or add measurement noise. Singular networks can be
unsuitable, and full rank does not prove numerical stability. Nonfinite or
entirely constant/numerically degenerate public trajectories fail; individual
unresponsive genes remain in the expression universe.

`input_vectors` contains one row per condition, with `num_genes` finite entries
in expression-row order. Generated genes use zero-padded G001, G002, ... IDs;
input-network genes are sorted lexicographically. An empty list uses the
single-gene controls: index zero chooses the gene with the largest outgoing
non-self degree (ties follow expression order); positive indices are one-based
and respected even for disconnected genes. Explicit vectors require index zero
and strength -1, their defaults, so conflicting controls are not silently
ignored. An all-zero-input run requires nonzero native input noise. Noiseless
zero-input controls are also allowed alongside informative conditions.

`input_noise_by_gene` either stays empty to use scalar `input_noise_std`, or
contains one nonnegative native noise deviation per gene; the scalar must then
remain zero. Each condition is passed to `simts` independently
`replicates_per_condition` times. Calls use
`mod(request.seed + one_based_trajectory_index, 2^32)` after generating the
shared network. Identical inputs without noise yield identical trajectories;
these copies do not represent independent noisy measurements.

`observation_steps` is empty for all states `0..time_points`, or specifies at
least two strictly increasing integer state indices in that range. Every native
call still generates all integration steps; selecting observations does not
change the dynamics. Full trajectories, input vectors, native noise, selected
steps and per-trajectory seeds are retained in `bulk_time_series_raw.mat`.

MATLAB exports `time_grid.tsv` with `column,timepoint,condition,replicate,
series_id,step` fields. Condition IDs are `condition_c001`, replicate labels
`r001`, series IDs `c001_r001`, and columns `c001_r001_t000`, with one-based
condition/replicate numbers and zero-based native state numbers. Coordinates
use round-trip precision and `model_time`; Python reads them without repeating
the eigenvalue calculation. The public `perturbation_vectors` native output
has one row per gene and one column per condition.

Canonical `column_descriptors.tsv` contains one longitudinal row per selected
expression column and preserves condition/series/replicate identities.
Single-target conditions can populate scalar target/dose fields. Multi-target
conditions leave these fields empty instead of inventing comma-delimited gene
identifiers; the condition links to its native vector. If `interventions` is
requested, each nonzero condition-gene input has a unique intervention ID and
an explicit condition, rather than duplicating definitions for every observed
timepoint or replicate. No new normalized input type is introduced.

The Python adapter requires compiled `native_api_version=2`; stale binaries
fail instead of falling back to an older numerical path. MATLAB source and
compiled executable hashes are pinned in the Dockerfile and checked at build
time. The hashes there are the authoritative build values; a recompile must
update them together. The new image is `1.2.0`, while published/main image tags
are left intact.

Recompile using MATLAB Compiler from the wrapper directory, with
`GENESPIDER2_HOME` pointing to a checkout of the pinned upstream commit:

```sh
mcc -m -v -d compiled -I "$GENESPIDER2_HOME" run_genespider2.m
```

## Costs

No active `cost.json` is shipped for this wrapper. Earlier measurements do not
calibrate image `1.2.0`; they must not be reused for the expanded/native temporal
path. The existing cost-profile design records the new cost-relevant parameters
and uses native `scalefree` for temporal generated-network profiles. Expanding
and running a calibration campaign remains separate from functional checks;
the present profile design does not claim calibrated coverage of every new
condition, replicate or observation-selection combination.
