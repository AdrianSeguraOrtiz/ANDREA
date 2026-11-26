# dyngen Integration Decisions

Status: migrated to the semantic simulator contract.

## Upstream Target

- Simulator id: `dyngen`
- Public project: `https://github.com/dynverse/dyngen`
- Installation route: CRAN package `dyngen`
- Pinned package version: `1.1.1`
- Docker image: `adriansegura99/simulator_dyngen:1.0.0`
- Wrapper entrypoint: public R API `dyngen::initialise_model()` followed by `dyngen::generate_dataset(format="list")`
- Runtime does not depend on the local `repo/` checkout.

## Evidence Used

- Upstream source: `wrappers/simulation_data_tools/simulators/dyngen/repo/dyngen/`
- Paper text: `wrappers/simulation_data_tools/simulators/dyngen/papers/41467_2021_Article_24152.txt`
- Wrapper: `wrappers/simulation_data_tools/simulators/dyngen/run_simulator.R`
- Catalog spec: `andrea/catalog_simulation_data_tools/simulators/dyngen/simulatorspec.json`

## Claimed Semantic Capabilities

All claimed capabilities use:

- `data_axes.measurement=rna_expression`
- `data_axes.resolution=single_cell`
- `data_axes.column_kind=cells`

| Experimental design | Truth requirements | Public contexts emitted | Required extras |
| --- | --- | --- | --- |
| `trajectory` | `["global"]` | `global` | none |
| `trajectory` | `["global", "group"]` | `global`, `group:<id>` | `groups` |
| `trajectory` | `["global", "group", "column"]` | `global`, `group:<id>`, `column:<id>` | `groups` |
| `time_series` | `["global"]` | `global` | `column_descriptors` |
| `time_series` | `["global", "group"]` | `global`, `group:<id>` | `groups`, `column_descriptors` |
| `time_series` | `["global", "group", "column"]` | `global`, `group:<id>`, `column:<id>` | `groups`, `column_descriptors` |
| `perturbational` | `["global"]` | `global` | `column_descriptors`, `interventions` |
| `perturbational` | `["global", "group"]` | `global`, `group:<id>` | `groups`, `column_descriptors`, `interventions` |
| `perturbational` | `["global", "group", "column"]` | `global`, `group:<id>`, `column:<id>` | `groups`, `column_descriptors`, `interventions` |

Unclaimed capabilities:

- Bulk, pseudo-bulk and spatial axes are not claimed because the wrapper emits single-cell RNA expression columns only.
- Column truth without cumulative group truth is not claimed. ANDREA treats the `global+group+column` capability as cumulative.
- Custom backbone/input-file simulation is not exposed yet; only the serializable parameter surface implemented by the wrapper is claimed.

## Truth Context Decisions

- `global` is native. It comes from `model$feature_network` / `dataset$regulatory_network`, which is the simulator regulatory graph used to generate the dataset.
- `group` is derivable. The wrapper derives `groups.tsv` from `milestone_percentages`, then aggregates `dataset$regulatory_network_sc` within each exported group. Active group edges require `mean(abs(strength)) >= 0.1`; `score` is mean absolute strength and `sign` comes from the mean signed strength.
- `column` is native upstream state normalized by ANDREA. dyngen emits `dataset$regulatory_network_sc` when cellwise GRN computation/storage is enabled; the wrapper writes one public `context=column:<expression_column_id>` network per expression column.

Required upstream switches:

- `trajectory` capabilities bind `experiment_params.kind=snapshot` and `simulation_params.num_knockdown_simulations=0`.
- `time_series` capabilities bind `experiment_params.kind=synchronised` and `simulation_params.num_knockdown_simulations=0`; the wrapper exports `extras/column_descriptors.tsv` from `dataset$cell_info$timepoint_group`.
- `perturbational` capabilities bind `experiment_params.kind=snapshot`, `simulation_params.num_knockdown_simulations=4`, `knockdown_params.num_genes=1`, `knockdown_params.multiplier=0.0` and `knockdown_params.timepoint=0.5`; the wrapper exports `extras/column_descriptors.tsv` and `extras/interventions.tsv` from `dataset$cell_info$simulation_i` and `model$simulations$kd_multiplier`.
- `simulation_params.compute_cellwise_grn=true` whenever `group` or `column` truth, `lineage_tree`, `prior_grn_by_group` or `regulatory_network_sc` is requested.
- `generate_dataset(..., store_cellwise_grn=TRUE)` under the same conditions.
- `store_rna_velocity=TRUE` only when the native output `rna_velocity` is requested.

Score/sign semantics:

- `global`: `score=abs(strength)`, `sign` from `effect`.
- `group`: `score=mean(abs(strength))`, `sign` from mean signed strength.
- `column`: `score=abs(strength)`, `sign` from per-column signed strength.
- Self-loops and zero-strength edges are excluded from public truth.

## Extras And Native Outputs

Derivable extras:

- `groups`: hard milestone assignment from maximum `milestone_percentages`.
- `column_phenotypes`: group label plus deterministic milestone order.
- `cluster_identities`: one row per public group.
- `lineage_tree`: derived from `milestone_network` plus group active-edge summaries; root groups are emitted with `parent=__root__`.
- `pseudotime`: deterministic projection of `milestone_percentages` onto an ordered trajectory scale.
- `prior_grn`: oracle global prior from `feature_network`.
- `prior_grn_by_group`: oracle group prior from aggregated cellwise regulatory activity.
- `tf_list`: `feature_info$is_tf`.
- `enrichment_background`: all exported expression genes.
- `column_descriptors`: synchronised experiment `timepoint_group` per expression column for time-series scenarios, or aligned wild-type/control and one-target knockdown metadata for perturbational scenarios.
- `interventions`: one row per dyngen knockdown intervention target.

Native outputs are preserved only when requested; currently this includes `rna_velocity` and `regulatory_network_sc`.

## Inputs, Params And Resources

- No simulator input file is required for the current claimed contract.
- Runtime threading is supported. ANDREA maps assigned `runtime_resources.threads` to `options(Ncpus=threads)` and `dyngen::initialise_model(num_cores=threads)`.
- Thread controls are not exposed as simulator parameters.
- Design-changing controls are bound at capability level with `parameter_bindings`: users cannot turn a trajectory run into a synchronised time-series or perturbational run by editing params.
- Function-valued dyngen hooks are intentionally represented as presets or omitted; arbitrary R callbacks are not accepted through JSON.
- The 12 trajectory, time-series and perturbational cost-profile entries have measured `cost.json` points from the wrapper benchmark runner (`20x10`, `threads=1`, `ram_gb=8`, one repeat per profile).

## Normalized Output Contract

- `expression.tsv`: genes in rows, expression columns in columns.
- `truth/networks.csv`: one table with `source,target,score,sign,evidence,context`.
- `truth/gene_universe.txt`: exact public expression gene universe.
- `extras/`: requested standardized extras only.
- `provenance/raw/`: request snapshot, parameter snapshots, `model.rds`, `dataset.rds`, session info, public ID maps, group derivation tables and `column_networks_index.tsv` for column truth.

The smoke matrix covers trajectory, time-series and perturbational runs across global, group and cumulative column truth, including public ID consistency across expression, truth, gene universe and extras.

## Scientific audit, 2026-09-29

Sources: [primary paper](https://www.nature.com/articles/s41467-021-24152-2),
[official model workflow](https://dyngen.dynverse.org/articles/getting_started.html),
[backbone semantics](https://dyngen.dynverse.org/reference/backbone.html), and
[CRAN 1.1.1 source archive](https://cran.r-project.org/src/contrib/Archive/dyngen/dyngen_1.1.1.tar.gz).
The installed 1.1.1 namespace was inspected, specifically `generate_dataset`,
`as_list`, `generate_cells`, `generate_experiment`, `simulation_default` and
`initialise_model`, against the wrapper's parameter and output mappings.

`as_list` exports RNA counts as mature plus precursor counts and separately
exposes log2(counts+1), spliced/unspliced counts, protein, velocity and cellwise
GRN state. ANDREA keeps RNA as its primary measurement; it does not claim all
upstream modalities as independent primary benchmark profiles. Global edges use
the kinetic graph and its effect signs; per-cell activity is a different
simulator quantity, and group truth is a thresholded aggregate (mean absolute
activity at least 0.1, including missing sparse activities as zero). Those three
truth layers should not be interpreted as identical edge weights.

Milestone assignment, group order, lineage summaries and pseudotime are wrapper
derivations. Synchronised experiments retain sampled cells and timepoint-group
metadata; a pseudotime projection is not a physical time measurement. Knockdown
metadata is aligned to upstream simulations and fixed by semantic bindings.
Only built-in backbone presets are exposed, not arbitrary R callbacks or custom
backbone files. Setting a seed/resource count defines a configuration, not a
guarantee of byte-identical output across R/package/parallel environments.

The Dockerfile no longer downloads a floating `data_files` branch. It pins the
reference cache to upstream commit `767f1d11fb7fe3706e0431f6197818c3ad50d359`
and archive SHA-256
`7a7e813008330c4ba822278b4e0390bf85dd35169f3e7e2fa4e400159cd5ac9b`.
All 145 extracted files were hash-compared against the existing 1.0.0 image
cache and matched; this pin changes retrieval provenance, not the reference data.

### Executed validation for the audited wrapper

On 2026-09-29 the repository Dockerfile built
`adriansegura99/simulator_dyngen:1.1.0` successfully (local image
`sha256:d4107d91b7e5aaf1aaa24998dd90cd2fe135b14b446e3e21f74c9d158f11f11c`). The wrapper SHA-256 inside
that image matched the current repository file. All **12/12** simulator smoke
configurations passed on this final image, using the repository smoke runner
with at most 2 CPU threads, 8 GiB RAM and a 300-second timeout per fixture.
These checks cover executable contracts and fixture outputs; they do not
calibrate costs or independently validate biological realism.


## Common column metadata contract

The only public column-metadata extra is `column_descriptors.tsv`; all measured columns remain in `expression.tsv`. Synchronised sampled cells retain their upstream `timepoint_group` and the explicit model-bin label `time_unit=model_time_group`. No bulk observed-time declaration or longitudinal series is inferred from sampled cells.

### Cost applicability after unified column metadata

The historical cost measurements describe the wrapper and output contract before intervention annotations were consolidated into `column_descriptors.tsv`. Their original bytes and provenance are archived outside the active catalog. They are not a calibration of the current wrapper; a future recalibration is required before publishing a current cost model. No calibration is launched by this contract update.

Intervention onset uses `intervention_timepoint` and `intervention_time_unit=simulation_fraction` in the column descriptors. The pinned dyngen simulation code multiplies its post-burn-in `total_time` by this fraction before applying the knockdown, then simulates the remainder under knockdown. Wild-type controls have empty intervention onset/unit. This coordinate is distinct from sampled-cell observation time; no `timepoint` is fabricated for perturbational snapshots.

## Osaka image isolation (1.2.0)

The active wrapper uses `adriansegura99/simulator_dyngen:1.2.0`. This image contains the unified column-metadata output contract: temporal or intervention annotations are emitted through `column_descriptors.tsv` instead of the former separate metadata extras. The upstream simulator and dependency versions are unchanged.

The published `1.1.0` image belongs to the `main`/paper release and must remain unchanged in the registry and in the local Docker cache. Historical validation records above retain their original image identities. The active version has no current cost model; prior measurements are not relabelled.
