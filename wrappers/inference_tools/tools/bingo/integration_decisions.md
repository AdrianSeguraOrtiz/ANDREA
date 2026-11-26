# BINGO integration decisions

BINGO uses the original MATLAB sampler under GNU Octave. The adapter maps the
existing expression and column-descriptor inputs to the native data structure,
reports actual MCMC progress and exports the ordinary canonical network. It does
not rewrite the estimator or introduce a normalized input type, execution mode,
compatibility reader or per-tool executor. Follow the
[common integration workflow](../../../../docs/INTEGRATION_WORKFLOW.md).

The wrapper has the standard `Dockerfile`, `run_tool.py` and this decision log.
The user's ignored `papers/` and `repo/` directories are scientific evidence,
not installation or runtime dependencies. The unpublished image remains
`adriansegura99/inference-tools_bingo:1.0.0`; fixes do not increment that tag.

## Scientific identity and independent installation

Atte Aalto, Lauri Viitasaari, Pauliina Ilmonen, Laurent Mombaerts and Jorge
Gonçalves, **Gene regulatory network inference from sparsely sampled noisy
data**, Nature Communications 11, 3493 (2020), DOI
[10.1038/s41467-020-17217-1](https://doi.org/10.1038/s41467-020-17217-1).
The supplied `papers/article.txt` has SHA-256
`da23f027899cd1cae7c12cd54df07b7e0b3c8ed5047a769fc3a2171e4a6baede`.

The official [AtteAalto/BINGO repository](https://github.com/AtteAalto/BINGO)
provides MATLAB source and examples, rather than a published package-manager
library. The integration pins the requested commit
`2197418790ebd183fbac9ace724322044a220846`. Its public archive has SHA-256
`812e145a68027865b7fbdcd79407f051133b0f500e440e7aa1564239f45908bf`.
The tracked MIT license identifies copyright 2019 Atte Aalto. Docker downloads
and verifies the public archive; it never copies or mounts the local clone.

The image uses the shared pinned Python base
`sha256:e41613d42d4891e4930f79523f93f81bbc7632584ec65e36ab055f41a800b41e`,
NumPy 1.26.4, Debian Octave `9.4.0-1` and OpenBLAS pthread
`0.3.29+ds-3`. The NumPy wheel SHA-256 is
`666dbfb6ec68962c033a450943ded891bed2d54e6755e35e5835d63f4f6931d5`.
BINGO uses base linear algebra and random sampling; it needs no Octave statistics
package, MATLAB installation, compiled proprietary executable or local checkout.
Running this source under Octave does not establish byte-for-byte equivalence
with an untested proprietary MATLAB release.

| Original source | SHA-256 |
| --- | --- |
| `BINGO_files/BINGO.m` | `77712453a2011082c0d80cdff8f66b91702937f7f96b186f41142f8f978119fc` |
| `BINGO_files/BINGO_init.m` | `9b7b8bcf00d3ce0eda9c335e1d2f3ab74d642440060ae5fbd700a1b48aada1b9` |
| `BINGO_files/match_check.m` | `36732ca2b95dc3063f708919df51e87b7370860a62cf32ce39b243f358fa5742` |
| `BINGO_files/missing_data_interpolation.m` | `3456176c0b392c865e164624e04fcb1a5d850e2166c038b376b388e76aefa65a` |
| `BINGO_files/missing_data_sampler.m` | `92b8343a66434f833c3a4cab7cfa1c5e75add6c0dbe62c543b4c4c3b0c20d891` |

## Native method and public parameters

The model is a continuous-time Gaussian-process dynamical system with latent
expression trajectories, positive degradation/basal-transcription parameters,
measurement noise and process noise. MCMC alternates network/hyperparameter and
trajectory proposals. The output is a posterior inclusion frequency, conditional
on the model and finite-chain sampling; it is neither an edge sign nor proof of
a causal effect. The closest existing catalog family is `regression`, reflecting
the Gaussian-process functional model, with Bayesian/MCMC keywords recording
the inference machinery. No new family is introduced.

`BINGO_init(data)` builds the initial state and `BINGO(data,state,parameters)`
performs sampling. ANDREA uses the authors' documented lighter approximation,
`nstep=3` and `nr_pi=40`, as its defaults, explicitly authorized during development.
The pinned initializer uses 4 and 50; those values remain available explicitly
and have a dedicated cost-panel branch. The coarser latent grid and smaller GP
approximation reduce work without changing the sampler implementation. This
does not establish equivalent accuracy or convergence, or equal runtime to other
methods. Other actual pinned-code defaults are retained, including `etraj=0.1`;
the README's `0.06` differs from the initializer. The native main
example discards 3000 burn-in iterations and collects for 10000 iterations.
Every tenth topology is retained. The README recommends at least 5000 retained
samples and explicitly permits pooling independent chains. The integrated total
is `chains * its / 10`; 50000 sampling iterations are needed for a single chain,
not for every chain. The authors do not specify a minimum per chain. A successful
short run is a functional check and does not demonstrate convergence.

The configuration-panel rule warns for a single chain below that recommendation.
For multiple chains, the parameter help states the total-sample formula and the
runtime diagnostic checks that total exactly. This preserves the existing
comparison-only rule language rather than adding arithmetic or a tool-specific
core exception. Parameter warnings never determine catalog eligibility.

| Public control | Default and mapping | Domain / scientific consequence |
| --- | --- | --- |
| `burn_in` | 3000 discarded iterations per chain | Nonnegative multiple of 10. Zero explicitly skips burn-in, with a warning. |
| `its` | 10000 retained-phase iterations per chain | Positive multiple of 10, at least 10. Native thinning is fixed at 10; this is not a user parameter. The authors recommend at least 5000 retained samples in total across the requested chains; no per-chain minimum is attributed to them. |
| `nstep` | 3 native subdivisions per observed interval; upstream default 4 | Authors' suggested lighter grid. Positive integer. The native initializer stores this as a local variable, not a `parameters` field. It must be set before constructing the latent trajectory. At 1, the method reaches the documented discrete-time GPDM limit and emits a warning. |
| `nr_pi` | 40 GP pseudoinputs; upstream default 50 | Authors' suggested lighter approximation. Positive integer, likewise initialized before creating the state. More pseudoinputs increase approximation capacity and matrix costs. |
| `Theur` | 1 | Positive finite temperature. Any value other than 1 changes the posterior target through the native heuristic and emits a warning. |
| `link_pr` | `null` preserves native odds `1/G` | Positive finite scalar or `G` by `(G+U)` matrix of prior odds `p/(1-p)`. Rows follow expression targets; columns follow expression sources then `external_input_columns`. Default implied probability is `1/(G+1)`, not `1/G`. |
| `etraj` | 0.1 | Finite Crank-Nicolson step in `[0,1]`. Zero freezes this proposal component. Below the authors' recommended 0.05 emits a warning. |
| `egamma` | 0.1 | Nonnegative finite GP-magnitude step; the native proposal additionally scales by observed quadratic variation. |
| `ea`, `eb` | 0.005 each | Nonnegative finite degradation/basal-transcription proposal steps. |
| `ebeta` | 0.125 | Finite in `[0,1]`, as required by native `sqrt(1-ebeta^2)`. |
| `er`, `eq` | 0.0001, 0.0002 | Nonnegative finite measurement/process-noise proposal steps. Zero steps explicitly freeze their proposal components. |
| `chains` | 1 | Positive integer, independent MCMC work count. Every chain receives the requested `burn_in` and `its`; the total retained sample count is `chains * its / 10`. CPU allocation does not change those counts. |
| `external_input_columns` | Empty list | Explicit unique names of numeric fields already present in `column_descriptors`. Finite values are passed as native input trajectories without invented encodings or scaling. |
| `seed` | 0 | ANDREA reproducibility extension, integer in `0..2^32-1`. Zero-based chain `c` uses `(seed+c) mod 2^32` before native initialization. |

Parameters `nstep` and `nr_pi` are exposed by guarded replacement of their
initializer assignments; changing them after initialization would leave native
state dimensions inconsistent. Progress hooks observe completed iterations and
do not change arithmetic, proposal order or RNG calls. Other native equations,
priors, proposal bounds, thinning and loop order remain unchanged.

## Existing normalized inputs and observation selection

Required files are the ordinary `expression.tsv` and `column_descriptors.tsv`.
Every expression column has one exact descriptor row under the existing generic
InputSpec. Temporal metadata retains the stable shared meanings. Only
`observation_type=time_series` enters BINGO; stationary observations remain valid
parts of the dataset but are excluded from fitting and recorded as unused.

Each selected biological course becomes a separate native `data.ts` cell, with
all genes in expression row order and observations ordered by time. Actual
coordinates become the corresponding `data.Tsam` cell. Courses may have unequal
lengths, irregular intervals, different origins and different sampling rates;
each needs at least two strictly increasing finite timepoints in a consistent
observed-time unit. No derivative estimate, equal grid, resampling, interpolation
of missing expression or cross-course transition is introduced. Selected
technical duplicate observations and independent destructive samples are
unsupported. No automatic averaging occurs.

The authors assume comparable measurements and a common underlying dynamical
system across pooled courses. Changes in initial state can be represented by
separate courses. Unmodelled changes in the regulatory mechanism are not made
scientifically interchangeable merely by assigning a condition label. Neither
this requirement nor detailed file contents select tools in the catalog; they
are requested-run scientific checks and documented assumptions.

Every gene must have nondegenerate pooled expression range and positive
within-course variation in the retained data. A gene differing between courses
but constant within every course initializes native `gamma=q=0` and is invalid.
Numerically constant genes are rejected before sampling rather than silently
removed, jittered or normalized. Validation is relative to float64 precision,
not an invented absolute expression threshold.

### Optional regulator restriction

The existing `tf_list.txt` narrows expression-gene sources through native
`data.sure`: all non-TF source columns are fixed absent, while every expression
gene remains a possible target. This is a restriction during fitting, not a mask
applied after inference. Native self interactions remain available for allowed
TF sources; canonical export omits self edges. The TF list must leave a free
topology entry for every modeled target row. Otherwise the upstream sampler can
call `randi(0)`, so such requests are rejected before native execution.

### Optional external trajectories

`external_input_columns` selects exact existing numeric descriptor fields, such
as a measured dose or environmental covariate. Explicit selection of `timepoint`
is also valid when deliberately modeling known time-dependent forcing `f(x,t)`;
the adapter does not add it automatically. These metadata columns
already belong to the generic descriptor InputSpec. There is no new normalized
file, required header, GUI panel or automatic transformation of categorical
conditions into inputs. Values must be finite for every selected temporal
observation. An input must have within-course variation or a genuine contrast
between courses; an everywhere-constant input contains no identifying signal.

Native `data.input` has one `U` by visits matrix per course. Its extra output
columns describe covariate-to-gene effects. Those effects and their exact input
names remain auxiliary results; public `network.csv` contains only edges between
original expression genes. A regulator source list does not turn external
covariates into genes or change that output contract.

## Deliberate exclusions and retained source behavior

| Native or discussed capability | Decision and reason |
| --- | --- |
| Finite ordinary temporal data | Fully mapped through existing normalized inputs. Irregular sampling and unequal courses remain supported. |
| External-input trajectories | Exposed by explicit selection of existing numeric descriptor fields. Their inferred effects remain auxiliary. |
| Whole-course KO/KD | Optional in the original sampler and deliberately outside ANDREA's admitted scope, consistent with PFBNet. There is no public KO parameter, intervention adapter or KO calibration branch; ordinary temporal inference requires no intervention annotations. |
| Optional TF candidates | Reuses the registered TF list and native fixed-absence mechanism, with a free-candidate guard. |
| Scalar/matrix soft prior | Exposed as native `link_pr` parameter, retaining odds semantics and exact target/source order. |
| Arbitrary positive/negative hard prior table | Not exposed as `prior_grn`. That existing file's signed regulatory score does not mean native known presence/absence. No misleading reinterpretation or redundant input type is introduced. |
| Missing expression measurements | Native `data.missing` exists, but shared expression validation requires finite values. This integration does not silently widen that shared contract or encode missing data as zero. |
| Steady-state constraints | Discussed in the paper's Supplementary Note 5, but absent from the selected public sampler. Stationary observations are excluded, not represented as fabricated temporal observations. |
| Pseudotime | README describes a required modification that is absent from the pinned implementation; not advertised as executable. |
| Checkpoint/state input and resume | Native state is an auxiliary output. No standardized state input exists and no tool-specific resume executor is introduced. Chains and sample pooling are supported within one logical run. |
| Demo loading, plots and gold standards | Reference demonstrations, not algorithm inputs or inference functionality. |

Native normalization divides each gene by the pooled dynamic range **without
subtracting its minimum**, contrary to the README's statement that data are
moved to `[0,1]`. The initializer also begins the maximum at zero and minimum at
100000, retaining its unusual extrema behavior for entirely negative values or
values entirely above 100000. The wrapper preserves these equations and does
not claim an alternative centering or normalization. Low-expression noisy genes
can be amplified; the authors recommend selecting appropriately expressed genes
before inference.

The native `xstore` average divides by `its/10`, although the retained counter is
`floor(its/10)`. Requiring multiples of 10 preserves a correct native average
without patching this arithmetic. Native fine-time coordinates are relative to
the beginning of each course; any auxiliary labeling must retain that fact or
explicitly restore the original course origin.

## Resources, progress, posterior pooling and outputs

The authors explicitly document parallel execution of independent MCMC chains,
followed by summing link counts and dividing by the total retained count. With
`C=chains` and `P` assigned threads, the wrapper uses
`workers=min(C,P)` concurrent Octave workers. Each worker receives
`floor(P/workers)` BLAS/OpenMP threads before startup, bounded by the pinned
OpenBLAS maximum of 128. Remaining chains wait in the same bounded worker pool.
The Python adapter keeps NumPy BLAS serial. Resource receipts distinguish
assigned budgets, worker count, per-worker limits, affinity and observed native
threads. These limits do not guarantee saturation or speedup.

`chains` remains an explicit scientific work count: giving more CPU never adds
chains, burn-in iterations or retained samples automatically. Seeds depend on
chain index rather than scheduling. Raw outputs, logs, states and diagnostics
are kept per chain and pooled deterministically in chain order:

`posterior = sum(chain_link_counts) / sum(chain_retained_counts)`.

Progress counts actual completed native iterations over the requested burn-in
and retained phases and chains. Input validation, state initialization,
sampling, export and completion remain separate stages. Completion counters
measure executed work, not time, mixing, effective sample size or biological
validity. Acceptance diagnostics can reveal failed exploration, but no
convergence claim follows from a run merely ending successfully.

Native `Plink(target,source)` divided by `chain` gives the probability estimate
for `source -> target`. The canonical export maps that orientation to the six
existing network fields with original public gene IDs, global context, no sign
and non-self expression-gene edges. It does not label the score as a signed
regulatory strength. Full native matrices, counts, posterior trajectory means,
states, acceptance statistics, external-input effects, metadata selection,
input/source/patch identities, resource receipts and stdout are ordinary
method-specific auxiliary artifacts under `provenance`.

After sampling, the wrapper reports accepted joint latent-trajectory/process-noise
proposals per chain and phase in `provenance/resolved.json` and warns through the
ordinary progress diagnostics when a phase attempted proposals but accepted none.
The warning records observed sampler immobility; it does not classify catalog
eligibility, change parameters or discard the available native output. A completed
run, including one with positive acceptance, does not establish convergence.
There is one trajectory proposal per iteration, so `acctraj / iterations` is its
observed acceptance fraction. Native `acctop` records accepted topology changes
but not the number of topology proposals; those raw counts are retained without
presenting a misleading topology acceptance probability.

## Functional checks and calibration scope

The common smoke runner uses the shared complete bulk time-series expression
and descriptor data through fixture links. An optional TF-list link reuses the
same regulator list. No duplicate scientific input dataset is needed for this
method. Short smoke variants explicitly set burn-in 20, retained phase 20,
`nstep=2` and `nr_pi=4`, covering baseline execution, TF restrictions, independent
chains, heuristic temperature, scalar prior odds, the discrete-time/single-
pseudoinput boundary, alternate proposal steps and a changed seed. An empty
export is allowed for these very short chains and is not called an inference
accuracy result. Additional bounded native checks cover irregular/ragged
courses, numeric identifiers, covariates, TF/matrix priors, minimum parameter
values and invalid data. Pristine-versus-patched comparisons verify native
initialization, topology counts, sampler state and trajectory means with a
fixed seed. Resource checks query the native OpenBLAS pool, including concurrent
chains, and compare deterministic pooling under different worker allocations.
This establishes neither hardware-independent reproducibility nor convergence.

A bounded check on the ten-gene GeneNetWeaver dataset with ten courses of 21
observations used seed 0, one native thread, 200 burn-in and 1000 sampling
iterations, retaining `nstep=4`, `nr_pi=50` and `Theur=1`. The wrapper and pristine
pinned source produced identical normalized data, final sampler state, parameters,
link counts and trajectory means; acceptance statistics matched except for wall
timestamps. Neither `etraj=0.1` nor the README's suggested `0.06` or `0.05` accepted
a trajectory proposal in either phase. These short checks reproduce the observed
immobility in upstream sampling for these inputs; they do not justify changing a
proposal-step default, increasing heuristic temperature or claiming that a longer chain will
converge. The runtime diagnostic exposes this limitation while preserving native
results and parameters.

The Osaka calibration campaign started on 26 November 2026. BINGO's baseline
has 134 profiles and 396 size points, giving 7,254 planned attempts across the
base and selected eight-thread allocations with three repetitions. Two
representative profiles add 12 attempts on uniform and mixed-course fixtures,
for 7,266 planned attempts. The common executor applies a 1,800-second limit
to each attempt. The baseline varies iterations, chain count, pseudoinput
count, latent subdivisions, optional inputs, genes, courses and observed visits.
[Baseline](../../cost_profiles/bingo.json) and [representative profiles](../../cost_profiles/representative/bingo.json)

This is the full finite panel for the admitted scope. KO/KD inference is an
intentional exclusion, not a pending calibration branch or a planned extension
to the shared synthetic generator.

The active catalog uses the ordinary fallback pending a complete cost model.
The frozen validation workload reserves four cases, including a mixed-course
fixture and an eight-thread fit with a 50% TF list. Each has three timed
repetitions after the cost model and forecasts are frozen.
[Validation workload](../../cost_profiles/validation/osaka.json)
