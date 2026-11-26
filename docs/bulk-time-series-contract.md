# Observed bulk expression and column metadata

All observations use one canonical `expression.tsv`: genes in rows and
observations in columns. Time courses and stationary samples may share this
matrix only when their gene identifiers, measurement scale and preprocessing
are scientifically compatible. Shape validation cannot establish that biological
compatibility.

The single standardized extra `column_descriptors.tsv` describes every
expression column exactly once. Row order is irrelevant; `column` joins by the
exact expression-column identifier. No names are decoded to infer series,
replicate identity or time. `tf_list.txt` remains an optional regulator list.
There is no separate stationary-expression matrix or separate time/replicate
metadata input.

## Stable input format and method requirements

`column_descriptors` has one generic InputSpec for every dataset: an identifier
column followed by one or more metadata columns. Dataset selectors do not
change its required headers or validation profile. The normalized temporal
field names below retain the same meanings and types wherever they appear;
their presence is not globally required.

Requesting dynGENIE3, SWING, BiXGBoost, PFBNet, NIMCE, BINGO, HSTXGB or GreyNet requires the metadata needed to
interpret that method's observations:

| Field | Meaning |
| --- | --- |
| `column` | Exact expression-column identifier. |
| `observation_type` | `time_series` or `steady_state`. |
| `series_id` | Independent longitudinal course; required for temporal rows and empty for stationary rows. |
| `condition` | Experimental condition. |
| `replicate` | Biological unit identity, distinct from series and technical measurement. |
| `observation_id` | Biological observation identity. |
| `technical_replicate` | Technical measurement identity for that observation. |
| `timepoint` | Finite observed sampling coordinate for temporal rows; empty for stationary rows. |
| `time_unit` | Coordinate unit for temporal rows; empty for stationary rows. |
| `sampling_design` | `longitudinal` or `independent_samples` for temporal rows; empty for stationary rows. |

All applicable identities must be nonempty. Stationary samples have no invented
zero time or artificial series. Technical measurements of one observation are
not additional biological visits. Current dynGENIE3 and SWING integrations
reject technical duplicate observations and independent destructive sampling.
No automatic averaging, imputation, interpolation or transformation occurs.

Intervention metadata uses optional `perturbation`, `target`, `dose` and `control`
columns in this same table. A nonempty `target` identifies an expression gene;
controls or interventions affecting a vector of genes do not invent a single
target. The existing `interventions.tsv` stores intervention definitions. There
is no second normalized per-observation perturbation-design input.
These optional fields describe actual perturbational simulation experiments;
none of dynGENIE3, SWING, BiXGBoost, the admitted PFBNet workflow, NIMCE, BINGO, HSTXGB or GreyNet
requires them. KO/KD handling is deliberately outside PFBNet's, BINGO's and HSTXGB's
admitted inference scope.
Optional `intervention_timepoint` and `intervention_time_unit` describe onset,
separately from the observed sampling coordinate. dyngen exports its native
post-burn-in onset fraction with unit `simulation_fraction`; this is not an
observed bulk time or a pseudotime substitute. Controls leave onset fields empty.

scGeneRAI aligns supplied descriptors and passes complete columns as categorical
model inputs. Normalized fields containing non-applicable empty values are
omitted from its conditioning table and recorded in `raw/descriptor_selection.json`
and the execution log. Arbitrary categorical fields with missing values still
fail, as does a supplied table with no usable descriptor. A temporal metadata
table is not necessarily a scientifically appropriate set of covariates.

## Manifest and runtime

No separate temporal declaration or GUI toggle is needed. Selectors do not
insert inputs or display a special temporal panel. The ordinary Add Input
picker lists each input's required/optional tool relations from the ToolSpecs.
Dataset axes do not change the InputSpec or trigger scientific interpretation
of every descriptor table.
When a temporal method is requested, its scientific facts come from
`column_descriptors.tsv`. Its time-series rows must state one consistent unit
and sampling design. The axes cannot establish longitudinal pairing:
independent samples must be labelled explicitly. Stationary rows leave their
series, time, unit and sampling design empty.

`column_metadata.py` supplies the temporal parser and summary used for the
requested run and by the temporal wrappers. `bulk_temporal.py` checks exact joins,
finite expression values, identities, series boundaries and sampling geometry
for that request. Transitions exist only within longitudinal temporal series,
never between courses or stationary observations. Text describing origin,
normalization, transformation or source is not an additional required inference
input. General dataset notes may document scientific preparation when useful.

A ToolSpec declares its accepted sampling designs, technical-measurement policy,
minimum visits and selected `observation_types` in `temporal_requirements`.
These requirements are checked for the requested run, separately from catalog
filtering. Role selection determines effective input dimensions, provenance
and the wrapper's model data. dynGENIE3 selects both roles and maps the temporal
blocks to native `TS_data`/`time_points`, and stationary columns to `SS_data`.
SWING selects temporal columns before its optional z-score; it requires aligned,
complete regular grids and at least `window_width + max_lag` visits per course.
Stationary columns never enter its fitting or scaling.
NIMCE also selects only temporal columns. Its native MATLAB functions run under
Octave on equal-length regular courses with a common sampling interval, with no
windows crossing courses. Window and lag parameters retain the pinned source's
limitations; detailed settings and pruning behavior are recorded in its
[integration decisions](../wrappers/inference_tools/tools/nimce/integration_decisions.md).

BINGO also excludes stationary observations, while accepting irregular observed
coordinates, different course lengths and sampling frequencies. Each native
experiment remains separate. Optional numeric covariates are selected explicitly
from the existing generic descriptor fields. Candidate TF lists map
to native network restrictions, not a post-fit output filter. Independent MCMC
chain count is a scientific parameter, held fixed when resource allocations
change; assigned threads control concurrent chains and their native BLAS pools.
See its [integration decisions](../wrappers/inference_tools/tools/bingo/integration_decisions.md)
for native sampler limits and excluded capabilities.

HSTXGB selects temporal observations only, with equal-length regular courses
and a common sampling interval. Its official expression-only implementation
accumulates each course before per-target randomized XGBoost search. Optional
TF lists restrict native predictors; all genes remain targets. Assigned threads
control CV workers and final model fitting without changing the scientific search.
See its [integration decisions](../wrappers/inference_tools/tools/hstxgb/integration_decisions.md)
for the native accumulation semantics and excluded DREAM4 workflow.

GreyNet admits exactly one regular longitudinal course per physical execution.
Its public `series_aggregated` mode asks ANDREA to partition expression and
descriptors together by `series_id`, infer every complete trajectory and average
the resulting scores with equal trajectory weights into `network.csv` with
`context=global`. Individual child networks remain available. All children must
succeed; no expression averaging or cross-course lag is introduced. This
ANDREA aggregate is distinct from the other tools' native joint `global` fits.
The native wrapper still rejects multiple selected series. GreyNet uses the
existing expression and descriptor inputs; stationary observations are unused,
and no native TF-list restriction is exposed. Its four native regression backends
share the same grey-association gate. See its
[integration decisions](../wrappers/inference_tools/tools/greynet/integration_decisions.md)
for numerical requirements and the source/article differences.

Catalog filtering uses declared dataset metadata, unconditional input availability
and dataset-only compatibility rules. Parameter, execution and mixed rules are
deferred to the configured run and never classify the catalog. It does not inspect
descriptor contents to decide which tools are compatible. Ordinary input
format and identifier validation remains separate from that filtering.

When a temporal method is requested, preflight, planning and execution validate
its temporal data from the same normalized files. A catalog-compatible tool
can therefore fail its requested-run validation when required scientific
metadata is missing or unsuitable. Dataset fingerprints hash the files without
a second temporal declaration. Docker receives the matrix at
`/io/expression.tsv` and descriptors at `/io/extra/column_descriptors.tsv`;
`execution.json` selects the execution mode. The GUI displays validated design,
units, series and observation selection for the requested temporal run. It
never asks the user to repeat those scientific facts in form fields.

Simulation writers produce this same table. A time-series simulation request
requires `column_descriptors`; perturbational requests require the same descriptor
table plus intervention definitions. Single-cell trajectory
metadata does not imply a bulk longitudinal course.

## Complete example

The directly usable [dynGENIE3 fixture](../tests/fixtures/bulk_time_series/dyngenie3_complete/dataset-manifest.json)
contains temporal and stationary columns together, their descriptor table,
optional regulator list and ordinary dataset manifest. Its synthetic values
demonstrate the contract; they are not biological evidence or cost measurements. Required
algorithm inputs are `expression.tsv` and `column_descriptors.tsv`. The optional
`tf_list.txt` narrows regulators;
stationary observations are optional rows/columns in the same required inputs.

A [complete small example for the temporal tools](../wrappers/inference_tools/tests/fixtures/bulk_time_series_complete/README.md)
is stored alongside the historical inference expression/TF/group fixtures.
It contains eight genes, two conditions, three biological courses per condition,
21 regular timepoints and six stationary controls: 132 expression columns in
total. Its descriptors contain only the ten temporal fields above.
The shared expression, descriptors and optional TF list
are ordinary registered inputs. Its README supplies quick CLI and GUI settings,
including PFBNet's expression-only workflow and optional SWING/dynGENIE3 backends. These are
synthetic functional data, not a measured dataset or cost calibration.

## Outputs and calibration

The temporal integrations export the catalog's six-field canonical `network.csv` in global
mode. Native window/lag tables, degradation rates, diagnostics and saved models
remain tool-specific auxiliary artifacts under `provenance`, following the
other catalog wrappers. They do not need separate normalized output types.

The [inference calibration guide](../wrappers/inference_tools/cost_profiles/README.md)
describes the declarative panels, coverage gates and common executor. A panel
defines a finite input/parameter/resource domain; it is not a measured cost model.
Measurements are bound
to their actual input contract and immutable image; invalidated timings are not
reused. The common estimator pools compatible profiles with the same execution
mode, consumed inputs, cost-relevant parameters and group configuration. Temporal
sizes use independent gene, series, visits-per-series and stationary-sample axes;
total columns and transitions are derived quantities. An identical temporal
shape is not required, and a time-unit label alone does not select a different
runtime category. Schema, observed-time basis, sampling design and regularity
must remain compatible.

Exact measured points and interpolation supported by complete measured corners
use the ordinary calibrated estimate. Extrapolation, unsupported joint geometry
or a resource mismatch retain a measurement-anchored estimate marked
`cost_profile_extrapolated`, without a calibrated prediction claim. Missing
compatible parameter/input measurements use the same fallback policy as other
catalog tools. Arbitrary parameters, TF counts, temporal shapes and
extrapolation remain unvalidated.
Accuracy checks use frozen cost and estimator snapshots with predefined
error/budget criteria. Full measurement coverage alone does not prove
prediction accuracy.
