# NIMCE integration decisions

The catalog integrates the public MATLAB NIMCE implementation through GNU
Octave, preserving the source's estimators, thresholds, loop order and native
limitations. There is no Python rewrite, alternative algorithm, tool-specific
executor, compatibility alias or additional normalized input type. Follow the
[common integration workflow](../../../../docs/INTEGRATION_WORKFLOW.md).

The standard tool files are `Dockerfile`, `run_tool.py` and this decision log.
The user-supplied `papers/` and `repo/` are ignored reference evidence. The image
downloads and verifies public source during construction; it never copies or
mounts the local clone. Source preparation and observation hooks belong in the
wrapper, with dependencies pinned in the Dockerfile. The development image
remains `adriansegura99/inference-tools_nimce:1.0.0`.

## Scientific identity and installation

Haonan Feng, Ruiqing Zheng, Jianxin Wang, Fang-Xiang Wu and Min Li,
**NIMCE: A Gene Regulatory Network Inference Approach Based on Multi Time Delays
Causal Entropy**, IEEE/ACM Transactions on Computational Biology and
Bioinformatics 19(2), 1042–1049 (2022), DOI
[10.1109/TCBB.2020.3029846](https://doi.org/10.1109/TCBB.2020.3029846).
The article was first published online in 2020. The supplied `papers/article.txt`
has SHA-256
`b4ff522812ef2af23f4af343fd626eed83eeaed4be7e9edb14e594aa1bf0a7ff`.

The official repository is [CSUBioGroup/NIMCE](https://github.com/CSUBioGroup/NIMCE),
pinned at the user's commit
`095fdb20aaa4748f31c2d728bec5920f395156be`. The upstream advertises a MATLAB
example rather than an installable package or release. The public source archive
has SHA-256
`d352b634915662e7e197eda9609db1435cffa36c98292a2da77496877c844f83`.
Its README declares MIT and refers to `LICENSE.txt`; that file is absent from
the pinned tracked tree. This records the upstream statement and file inventory
without inventing an additional license file or grant.

The active source files have the following original SHA-256 values:

| Source | SHA-256 |
| --- | --- |
| `NIMCE.m` | `dbc0ffe45f6f9d4a6ba1418a0acbf8b61b43e7abeaf823c209bd595bd1a5f64f` |
| `createTime_lag.m` | `19cfa38ea6632f01227a3e4fb6efe210be6362a805747b79d2c7a1daf94df507` |
| `creatG.m` | `c0fb75c7628f361c33526459d7108d5e96891e8a8b57da2eb9e68d635e2cb0c9` |
| `edgereduce.m` | `d9e6d0621698f6fb4f6902022efd33f8ba755e0cbfd6f1fa5782fd468eaeda9f` |
| `creatGcmi.m` | `08c2fd2028d156f7b26b46bd54df20220f1367e8af7bcd3cc1160ee76580dfa5` |
| `horderkernelcmi.m` | `85930b86fb1808f2cb2fca8eaf5b6181f76000988635f582a8dd1a6334af29aa` |
| `coupla_transform.m` | `bddfe17e348fb62e4b35a1599fbd3030b6c626d537ae39898f07f15bb08d25aa` |
| `ssqd.m` | `45566dfbf0881e88be93d72862090a60b4045af807675d7d4ce7256dd3b7382c` |

The image uses the shared pinned Python base
`sha256:e41613d42d4891e4930f79523f93f81bbc7632584ec65e36ab055f41a800b41e`,
NumPy 1.26.4, Debian Octave `9.4.0-1`, statistics `1.7.3-2`
and OpenBLAS `0.3.29+ds-3`. These are independent image dependencies, not host
packages. The GNU statistics package provides the required `squareform` and
`kmeans`; its documented `Start='uniform'` option is specifically implemented
for MATLAB compatibility. Running original source on Octave does not establish
byte-for-byte equality with an untested proprietary MATLAB release.

## Native API, parameter traceability and retained limitations

The public entrypoint is
`NIMCE(data,timepoint,window_num,time_lag,h,lamda2)`. Native `data` is an
observations-by-genes matrix with equal-length biological courses concatenated
as independent contiguous blocks. `timepoint` is the course length, derived from
validated metadata rather than exposed as a redundant parameter.
The entrypoint has no signature defaults; the supplied `run_main.m` example
uses `window_num=3`, `time_lag=2`, `h=0.45`, `lamda2=0.04` and 21 timepoints.
The wrapper retains those scientific example defaults.

| Parameter | Domain and source behavior |
| --- | --- |
| `window_num` | Integer at least 3. The native lag-window count, default 3. Every course must have at least this many points. |
| `time_lag` | Integer at least 2 and strictly smaller than `window_num`, default 2. These joint constraints prevent unassigned outputs and native out-of-range accesses. |
| `h` | Positive finite Gaussian-kernel width, default 0.45. The article also recommends 0.35 for fewer than 200 data points; ANDREA does not introduce an implicit size-dependent default. |
| `lamda2` | Nonnegative finite causation-entropy filtering threshold, default 0.04. This preserves the upstream spelling. |
| `seed` | Explicit ANDREA reproducibility control for native random initialization, not an additional scientific estimator. The tested image and environment determine reproducibility. |

The argument trace below distinguishes the native entrypoint, fixed internals
and runtime controls. Domain/default details above apply to the exposed values.

| Native surface | ANDREA source | Actual argument / dependency | Exposure and reason | Verification | Cost relevance | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| `data` | `expression_matrix` + `column_descriptors` | Finite numeric matrix transposed and packed into independent equal-length courses | Existing normalized inputs; temporal rows only | Routing, permutation, interval and identifier unit tests; native per-course window comparison | G, S and T axes | `NIMCE.m`, `createTime_lag.m`, upstream README |
| `timepoint` | Validated visits per course | Integer T passed unchanged | Derived; no redundant user parameter | Equal-length/short-series tests; native matrix comparison | T axis | `NIMCE.m`, `run_main.m` |
| `window_num` | Same-named integer parameter | Passed unchanged; T>=W and pooled rows>=2 | Full executable W>=3 domain | Boundary tests, W4/W5 smokes and untouched-source comparisons | Explicit window families | `NIMCE.m`, `createTime_lag.m`, `edgereduce.m` |
| `time_lag` | Same-named integer parameter | Passed unchanged; 2<=lag<W | Full executable domain, with native limitations warned | Invalid lag tests, lag3/lag4 smokes, native comparisons | Explicit lag families | `NIMCE.m`, `edgereduce.m` |
| `h` | Same-named positive float parameter | Same h in TE and CE calls | Exposed; no substituted data-size default | h=0 block, finite/domain tests and h=0.2 native smoke | Explicit bandwidth families | `run_main.m`, `horderkernelcmi.m` |
| `lamda2` | Same-named nonnegative float parameter | Passed unchanged to native pruning | Exposed, retaining upstream spelling | Domain tests and zero-threshold native smoke | Explicit pruning families | `run_main.m`, `creatGcmi.m` |
| Random state | Integer `seed`, default 0, range 0..2^32-1 | `rng(seed,'twister')` before the native call | Explicit reproducibility extension; original example leaves RNG unseeded | Bounds/driver tests, same-seed native repetition and changed-seed execution | Controlled, not a fitted cost axis | `run_main.m`, native random-uniform k-means |
| k-means k / Start / Replicates | Fixed native internals | 2 / uniform / 3 | Not public NIMCE arguments; preserve original threshold construction | Original-source comparison includes the threshold stage | Covered within native branch timings | `edgereduce.m` |
| Low-level automatic h / `ind` | Unexposed helper arguments | Main entrypoint always supplies h; helper uses every observation | Not reachable options of the selected public workflow | Pinned source audit and byte-restoring observation-patch test | No separate branch | `horderkernelcmi.m`, `creatG.m`, `creatGcmi.m` |
| TF/target-specific paths | No extra file | Commented code is not called | Excluded: no working native TF API; no output-only mask advertised as fitting | Extraneous-TF firewall and all-gene tests | No unsupported TF branch | `NIMCE.m`, `creatG.m` |
| BLAS/OpenMP limits | ANDREA `--threads`, 1..128 | Child environment set before Octave initialization; parent NumPy serial | Runtime resource control, outside scientific params | Native CPU1/2/4 and affinity checks; >128 rejected before child launch | Six CPU/RAM strata | Pinned OpenBLAS configuration and resource receipts |
| MAT loading, plotting, Windows export and gold standards | No additional input | Replaced only by normalized IO and canonical export around NIMCE | Demo/evaluation code, not another inference capability | Exact native matrix/CSV orientation and browser workflow | Native inference/export included in future timings | `run_main.m`, `splot.m`, upstream datasets |

All executable public window/delay combinations are retained, with the following
upstream semantics disclosed instead of silently rewriting or narrowing the API:

1. `NIMCE.m` overwrites its preliminary matrix for each matching window pair;
   `edgereduce.m` likewise overwrites the final matrix. The returned pair is
   therefore the last one, `ws=window_num-time_lag`.
2. Transfer entropy always takes two source vectors: delays 1 and `time_lag`.
   It does not concatenate all delays from 1 through `time_lag`. The subsequent
   causation-entropy filter always takes delays 1 and 2, because its source uses
   `window_data{ws+1}` and `window_data{ws+2}`. With `time_lag>2`, the estimator
   and filter therefore use different delay sets. Existing compatibility
   warnings disclose this native behavior; the wrapper does not claim a
   generalized all-delays implementation.
3. Each shifted block has `T-window_num+1` rows. The returned target covers
   zero-based positions `time_lag` through `T-window_num+time_lag`, inclusive.
   A larger `window_num` can discard additional endpoints rather than add
   extra lagged predictors. For the default 3/2, targets are positions 2
   through `T-1`, with both preceding source observations.
4. `creatGcmi.m` constructs `adj_gene_set` as a row vector but takes its row
   count to determine the neighbor loop. Thus it evaluates only the first
   common neighbor. The article describes a maximum over every common neighbor.
   The wrapper preserves the pinned implementation, including its gene-order
   sensitivity, and does not present this as the article's complete neighbor
   search. Its `ce_value` accumulator is also never updated; changing either
   statement would change the scientific implementation.
5. The first low-confidence threshold is computed by the original two-cluster
   k-means over the flattened matrix, including diagonal zeros, using uniform
   initialization and three replicates. It is not a missing user parameter.
   The native rank transform uses two sorts rather than averaged tied ranks;
   no alternate rank/tie policy is substituted.

The published colorectal-cancer discussion and commented separate TF/target
paths do not expose a working TF-restricted entrypoint in this commit. NIMCE
therefore uses all expression genes as regulators and targets, with no invented
`tf_list` feature. Demo MAT files, fixed Windows output paths, plotting and
gold-standard evaluation are reference examples rather than required inputs or
alternative inference modes.

## Normalized inputs and scientific data geometry

The only required inputs are canonical `expression.tsv`, genes by observations,
and `column_descriptors.tsv`, with its established exact ID join and stable
schema. No timepoint, replica, steady-state or perturbation file is introduced.
There are no optional tool-specific inputs. Intervention metadata is neither
required nor consumed by this expression-only estimator.

Only `observation_type=time_series` enters inference. Steady-state expression
columns remain legitimate shared dataset observations, but are excluded and
recorded as unused. Selected temporal courses each identify one biological unit
and condition, are ordered by observed time, have equal length, regular sampling
and one common positive interval in one declared unit. Every interval must be
strictly positive, independently of the regularity tolerance. Absolute origins
may differ. No lag window crosses a course boundary. Independent destructive samples,
pseudotime, unequal or irregular courses and implicit averaging of technical
replicates are unsupported. Unused stationary technical measurements do not
become a temporal geometry failure.

With `S` courses, `T` timepoints and `W=window_num`, the native kernel uses
`L=S*(T-W+1)` effective rows. Require `L>=2`: the native copula transform divides
by `L-1`. Expression values must be finite; negative values are valid because
the native method rank-transforms expression. No wrapper normalization,
centering, resampling, imputation, automatic stationarity conversion or
averaging occurs. Native output must remain finite before canonical export.

Every pooled shifted block passed to the native copula must contain variation
for every gene. Only positions referenced by the selected native transfer-entropy
or causation-entropy calls are checked; unused shifted blocks impose no
restriction. Native block positions run from the latest slice to the earliest,
as defined by `createTime_lag.m`. The native double-sort transform otherwise
assigns distinct ordinal ranks to constant values and can return a dense network without an
expression signal. The wrapper rejects the requested run before launching
Octave when a gene's range, after division by its maximum absolute value, is no
greater than float64 machine epsilon. This detects exact constants and variation
at floating-point precision without imposing an absolute cutoff in expression
units. Tiny but proportionally varying values remain valid; variation between
independent courses also counts when it is present in the pooled block. Unused
steady-state observations cannot supply the missing temporal variation. Genes
are not silently dropped, jittered or normalized, and ordinary nonconstant ties
retain the pinned native ranking with its existing warning.

Ordinary catalog declarations handle bulk/timepoint compatibility, input
availability, minimum gene count and parameter warnings. File content does not
select or filter catalog tools. Detailed temporal geometry is validated only
when a run is explicitly requested. The method is global, directed and unsigned,
with no invented group-native, column-native or condition-specific execution.
It has no species-specific prior or taxonomic hard restriction.

## Resources, progress and normalized outputs

The native gene loops remain sequential. Matrix kernels may use the assigned
OpenBLAS threads; this is not a promise of parallel gene fitting, CPU saturation
or speedup. Container RAM remains a budget rather than a scientific parameter.
The Python adapter keeps NumPy BLAS serial; it passes the assigned limit in the
child environment before starting Octave. The pinned native OpenBLAS reports
`MAX_THREADS=128`, so the ToolSpec and wrapper enforce that intrinsic ceiling.
Kernel construction stores multiple `L`-by-`L` matrices, so working memory grows
quadratically with effective rows, and the source performs additional repeated
work for gene pairs and surviving common-neighbor checks.

Guarded observation hooks report completed target rows in transfer entropy,
completed source rows in causation-entropy pruning and the intervening clustering
phase. There are `2*(window_num-time_lag)*G` completed row partitions, including
native computations whose earlier matrices are later overwritten. Arithmetic
and loop order are unchanged. Counts represent completed work rather than
elapsed-time fractions or ETA guarantees. `resolved.json` records source/input
identities, resolved parameters, selected and unused columns, exact native
geometry and sample offsets. `session.json`, `resources-native.json` and
`resources-inference.jsonl` record software, assigned controls and observations
of the actual Octave process; `progress-events.jsonl` records milestone events.
Provenance also retains native inputs, score matrix, driver and native log.
Failure retains completed counts and never reports successful completion.
Native equivalence checks compare the instrumented and untouched sources in
the same Octave image; they do not establish equivalence with proprietary MATLAB.

`creatG.m` assigns `G(j,i)=mi`, so native rows are regulators and columns are
targets. Canonical `network.csv` preserves these directions and strictly positive
native confidence values, omits self loops and nonpositive weights, and follows the existing
`source,target,score,sign,evidence,context` contract with unsigned sign,
`evidence=association` and `context=global`. These are information-based scores,
not calibrated probabilities, activation/repression signs or demonstrated causal
effects. Auxiliary matrices are method-specific provenance, not additional
normalized network types. A valid empty result is allowed.

## Complete finite cost-panel design; no execution

The declarative recipe is
[`cost_profiles/nimce.json`](../../cost_profiles/nimce.json). It reuses the
existing profile resolver, temporal synthetic generator, coverage validator and
common executor. No generator change, special provider or new execution script
is needed. This is an executable design, not a `cost.json`, submitted campaign,
measurement or prediction-accuracy result.

Every profile crosses independent genes `G=50,100,200`. All fixtures are regular,
longitudinal and contain zero stationary observations; columns equal `S*T`.
Scientific defaults are `window_num=3`, `time_lag=2`, `h=0.45`, `lamda2=0.04`,
`seed=0`. Unmentioned values remain at those defaults.

| Family | Overrides | T | S | Profiles | Size points |
| --- | --- | --- | --- | ---: | ---: |
| defaults | None | 4,8,16 | 1,2,4 | 9 | 27 |
| kernel width | `h=0.2,0.8`, separately | 4,8,16 | 2 | 6 | 18 |
| filtering threshold | `lamda2=0,0.1`, separately | 4,8,16 | 2 | 6 | 18 |
| window count | `window_num=4,5`, each with delay 2 | 8,16,32 | 2 | 6 | 18 |
| nondefault delay pairs | `(window_num,time_lag)=(4,3),(5,4)` | 8,16,32 | 2 | 6 | 18 |
| **Total** | | | | **33** | **99** |

The machine-independent resource panel is threads `1,2,4` crossed with RAM
`8,32 GiB`, six strata and three repetitions: **1782 future container attempts**.
Each attempt retains the standard **1800-second** maximum and the existing
`ok/timeout/oom/error` outcomes. Machine capacity affects executor concurrency,
not the scientific panel. Seed is controlled for reproducibility, not fitted
as an independent runtime axis.

The panel covers selected values of every admitted scientific parameter and
independent growth axes at defaults. It is not the continuous Cartesian product
of parameters. TF restriction, stationary fitting, irregular sampling and
independent-sample pairing are absent because the integrated implementation does
not consume or support them. Other parameter combinations, distributions and
hardware are outside the measured domain; numeric interpolation or extrapolation
must retain the common estimator's evidence and uncertainty policy.

Future validation must use independently seeded held-out matrices and
intermediate gene sizes, separate from calibration and reuse sources. Freeze
source/image/input identities, generated model, estimator predictions and
acceptance criteria before collecting validation timings. Assess completed
finite outcome coverage separately from predictive accuracy; report interpolation
and extrapolation separately. Timeouts are terminal attempted outcomes, never
invented successful finite runtimes. No calibration has been launched and no
cost measurements are created by this integration.

## Verification

The ordinary smoke configuration covers scientific defaults, wider windows,
lags 3 and 4, a different bandwidth, zero CE threshold and seed control.
Wrapper/core tests cover parameter domains, degenerate consumed lag blocks,
positive regular intervals, course boundaries, mixed observation roles,
identifier preservation, resource controls and progress failure paths. Panel
tests materialize the declarative input designs without executing calibration.
The complete bulk example supplies shared expression and descriptors through
fixture links rather than duplicate datasets.

Native equivalence checks compare defaults 3/2, window 4/lag 2 and window 5/lag 4
against untouched functions, including exact per-course window slices and the
returned matrix orientation. Observation hooks preserve arithmetic and loop
order. Input-degeneracy and interval checks run before native inference and do
not change equations on valid input. Resource checks must distinguish actual
BLAS configuration from Octave process task counts, which include auxiliary
threads. Repeated seeds establish reproducibility only in the tested runtime.
