# GeneSPIDER2 Integration Decisions

The active simulator contract is
`andrea/catalog_simulation_data_tools/simulators/genespider2/simulatorspec.json`.

## Upstream And Packaging

- Simulator id: `genespider2`
- Public project: `GeneSPIDER2`
- Implementation URL: `https://bitbucket.org/sonnhammergrni/genespider`
- Pinned commit: `0ac785abf89dbf65cb01132da703d0e75196abc2`
- Docker image: `adriansegura99/simulator_genespider2:1.1.0`
- Publications:
  - `https://doi.org/10.1093/nargab/lqae121`
  - `https://doi.org/10.1039/c7mb00058h`
- First author: `Mateusz Garbulowski`

Evidence paths:

- `wrappers/simulation_data_tools/simulators/genespider2/repo/genespider/README.md`
- `wrappers/simulation_data_tools/simulators/genespider2/additional_files/GeneSPIDER.html`
- `wrappers/simulation_data_tools/simulators/genespider2/papers/lqae121.txt`
- `wrappers/simulation_data_tools/simulators/genespider2/repo/genespider/+datastruct/scalefree2.m`
- `wrappers/simulation_data_tools/simulators/genespider2/repo/genespider/+datastruct/noise.m`
- `wrappers/simulation_data_tools/simulators/genespider2/repo/genespider/+datastruct/scdata.m`
- `wrappers/simulation_data_tools/simulators/genespider2/repo/genespider/+datastruct/simts.m`
- `wrappers/simulation_data_tools/simulators/genespider2/repo/genespider/+datastruct/@Network/Network.m`

Packaging decision:

- GeneSPIDER2 is MATLAB-only. Octave is not compatible with the pinned source because the public API uses MATLAB `arguments` blocks, tables/groupcounts and Statistics Toolbox distributions.
- The checked-in application was compiled from `run_genespider2.m` with MATLAB Compiler; the Dockerfile does not compile it. The final container installs MATLAB Runtime R2026a Update 3 from MathWorks and runs the compiled binary; no MATLAB license is needed at runtime.
- The container also clones the pinned upstream repository for audit/provenance, but runtime execution does not depend on the local evidence `repo/` directory.
- The wrapper executes public upstream functions from the compiled package: `datastruct.scalefree2`, `datastruct.noise`, `datastruct.scdata` and `datastruct.Network`. Time series retain the pinned `datastruct.simts` linear recurrence with the numerical-step correction described below.

## Claimed Capabilities

| Capability | `data_axes` | Truth | Required/fixed extras |
| --- | --- | --- | --- |
| Bulk perturbational | `rna_expression`, `bulk`, `perturbations`, `perturbational` | `global` native | `column_descriptors`, `interventions` |
| Bulk time-series | `rna_expression`, `bulk`, `timepoints`, `time_series` | `global` native | `column_descriptors`, `interventions` |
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

- `network_source`: `scalefree2` or `input_tsv`.
- `num_genes`, `average_degree`.
- `network.scalefree2_alpha`, `network.activation_probability`.
- `perturbation.replicates_per_gene`, `perturbation.strength`.
- `bulk.snr`, `bulk.snr_model`.
- `single_cell.snr`, `single_cell.control_snr`, `single_cell.snr_model`, `single_cell.raw_counts`, `single_cell.right_tail`, `single_cell.negbin_prob`, `single_cell.dispersion`, `single_cell.n_clusts`, `single_cell.logbase`, `single_cell.ds_min`, `single_cell.ds_max`.
- `time_series.time_points`, `time_series.perturbed_gene_index`, `time_series.perturbation_strength`, `time_series.input_noise_std`.
- `grouping.method=kmeans_expression`.

Design mapping:

- Bulk perturbational and single-cell perturbational build `P = -strength * repmat(eye(num_genes), 1, replicates_per_gene)` and pass it to GeneSPIDER2.
- Bulk perturbational computes `X = Net.G * P` and calls `datastruct.noise`.
- Bulk time-series resolves one perturbation vector `p` in MATLAB and advances the pinned linear recurrence with a positive rate-scaled Euler step; native times are exported by the same calculation.
- Single-cell perturbational calls `datastruct.scdata(A, P, ...)`. Output may be
  raw counts or signed log-fold changes depending on `raw_counts`; it is not
  always non-negative RNA counts. The native `n_clusts` does not export cell
  labels; ANDREA's groups are a separate seeded clustering of expression.

Not exposed:

- `threads`, workers or cores as simulator params. `runtime_resources.threads` maps to MATLAB `maxNumCompThreads`.
- `datastruct.large_scalefree` and `datastruct.stabilize`. These depend on vendored CVX/stabilization code that cannot be packaged cleanly by MATLAB Compiler in this environment. The capability exists upstream, but ANDREA does not claim it until a portable CVX/runtime packaging route is proven.
- Legacy `datastruct.scalefree`, `randomNet`, `smallworld`, `optimalP*`, `dataRunParameters` and GeneSPIDER inference methods. They are outside the selected simulator contract.
- Arbitrary user-provided perturbation matrices. Upstream can consume arbitrary `P`, but ANDREA needs a stricter simulator input spec for gene order, condition labels and semantics before exposing it.

Conditional inputs:

- `regulatory_network` is required when `network_source=input_tsv`.
- Reused input spec: `andrea/catalog_simulation_data_tools/input_specs/regulatory_network.json`.
- Wrapper mapping: `effect` becomes `A[target, regulator]`; `num_genes` must match the unique gene count.

## Extras

Native:

- `column_descriptors` for perturbational modes and the time-series perturbation vector metadata.

Derivable:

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
- `genespider2_bulk_time_series_global.json`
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

## Time-series numerical behavior and compiled source

The pinned `simts` chooses `dt = 0.1 * min(abs(eig(A)))`. A singular
network can make this step zero or near machine precision, producing a flat
trajectory despite finite inputs. The compiled MATLAB entrypoint now preserves
its recurrence and input-noise draws,
`x_next = x + dt * (A*x + p + input_noise_std*randn)`, but uses
`dt = 0.1 / max(norm(A, inf), 1)`. This bounds the update relative to the
network-rate scale without depending on a nonzero smallest eigenvalue. It does
not stabilize the network, modify its weights, change truth or add measurement
noise. Unstable linear models remain unstable; nonfinite trajectories fail.

`time_series.perturbed_gene_index=0` explicitly selects the gene with the most
outgoing non-self regulatory edges, breaking ties by lowest expression-gene
index. Every positive one-based index is respected, including disconnected
genes. Automatic selection fails when no such regulatory edge exists.
Perturbation strength must be nonzero. The actual vector and chosen index are
recorded in native provenance; descriptors and intervention definitions use the
actual gene and distinguish negative knockdown from positive overexpression.

MATLAB writes `time_grid.tsv` with round-trip precision, alongside the native
expression and raw MAT file containing `timestep`, `time_values` and
`selected_gene`. Python validates and reads these coordinates, without a second
eigenvalue calculation. Descriptors preserve their precision. Entirely
constant or numerically degenerate trajectories fail before public expression
or a successful output manifest is written; individual unresponsive genes are
retained because disconnected models are legitimate.

The entrypoint was recompiled with MATLAB Compiler R2026a Update 3 against
upstream commit `0ac785abf89dbf65cb01132da703d0e75196abc2`. Source SHA-256 is
`d938a0ae3551bfbea51c863f594d415173c4ebc55707150f4693aeb2a816ac64`;
compiled executable SHA-256 is
`7f268b08c362df67772d19b0b687d0f7f905bcbcf52aeb4bd03ea521d1da4c33`.
Docker verifies both hashes so source edits cannot silently leave the previous
compiled implementation in use. The existing development image tag is retained.
A future recompile must update both hash arguments in the Dockerfile.

Recompile using MATLAB Compiler from the wrapper directory, with
`GENESPIDER2_HOME` pointing to a checkout of the pinned upstream commit:

```sh
mcc -m -v -d compiled -I "$GENESPIDER2_HOME" run_genespider2.m
```

## Costs

No active `cost.json` is shipped. Earlier measurements preceded the unified
column metadata and numerical time-series correction, so they do not calibrate
the current wrapper. Recalibration remains separate from functional checks.
