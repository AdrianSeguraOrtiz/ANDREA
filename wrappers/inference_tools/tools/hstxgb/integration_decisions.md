# HSTXGB integration decisions

ANDREA integrates the official **E. coli expression-only workflow** from
[HSTXGB](https://github.com/MingqingHuang-SHU/HSTXGB), commit
`689705a91a7f40ea39f15e6f8bdcd706c5c32fa0`. The optional knockout workflow is
excluded under the established project scope, as for PFBNet and BINGO. It is
not pending generator work. No additional normalized input, shared execution
exception or tool-specific catalog selection logic is needed.

## Scientific identity and implementation coverage

Mingqing Huang, Shun Guo, Fengze Jiang, Yingnan Xiong and Xu Chen,
**HSTXGB: a hyperparameter self-tuning XGBoost method integrating pre- and
post-processing for gene regulatory network inference**, Frontiers in Genetics
17:1895515 (2026), DOI
[10.3389/fgene.2026.1895515](https://doi.org/10.3389/fgene.2026.1895515).
The supplied article PDF has SHA-256
`38b8668c35396f8a0a305e30659f9d35d88c6425ffa434289f6ccf586bc5e669`.
Its §2.5.2, equation 8, explicitly allows omitting knockout information;
§3.3.1 and §3.4 evaluate expression-only inference.

The pinned repository packages its implementation in `HSTXGB.zip`. The admitted
source is `Ecoli/PXBNet_Ecoli.py`, SHA-256
`d044cab9f72b1b16d9be0a5ceb0a18be5839c53f8b625b70b2db33f7bda2c7de`.
Names mentioning E. coli identify the supplied example workflow, not a
biological taxonomic restriction. The method is tree-based regression,
with global directed unsigned association scores.

| Upstream entrypoint | Scope in ANDREA | Evidence |
| --- | --- | --- |
| `Ecoli/PXBNet_Ecoli.py:main` | Integrated expression-only algorithm; supports a candidate regulator prefix. | Lines 10–35, 72–160. |
| `Ecoli/Ecoli.py` | Example loading/export only; canonical ANDREA inputs and output replace dataset-specific paths and dimensions. | Three cold/heat/oxidative examples. |
| `dream4/PXBNet_dream4.py:main` | Excluded KO fusion; its different past-only predictors and L2 normalization are not substituted into the admitted workflow. | Lines 11–54, 57–103, 199–234. |
| `*_bak.py` | Excluded fixed-hyperparameter predecessor files; they omit the self-tuning that defines HSTXGB. | Backup `xgboost_weight` implementations. |
| `value_sort.py`, `AUROC_AUPR*.py` | Dataset-specific ranking/evaluation helpers; canonical network export and ANDREA evaluation cover these roles. | Launch instructions in `commands.md`. |

The integrated implementation differs materially from the article's generic
past-only equations. Its `time_series` function sums **k+1 observations including
the current endpoint**, with weights `alpha**k` through `alpha**0`. The same
accumulated matrix supplies candidate predictors and target responses. Native
`main` transposes target-by-regulator split counts and multiplies every regulator
row by its sample variance (`ddof=1`). It does **not** apply L2 normalization.
The wrapper preserves these operations rather than silently rewriting the
published implementation to match the mathematical presentation.

## Inputs and public parameters

Required inputs are the existing genes-by-observations `expression.tsv` and
`column_descriptors.tsv`. Optional `tf_list.txt` lists exact candidate regulator
IDs. All expression genes remain targets; candidates are placed first for the
native prefix API, then original IDs are restored in outputs. At least two
candidates are required because a candidate target excludes itself.

Only `observation_type=time_series` rows enter fitting. Stationary observations
are excluded before accumulation and recorded as unused. Generic intervention
metadata does not activate KO fusion or change the expression-only algorithm.
Each independent longitudinal course must have equal length `T >= 2` and `T > k`, strictly
increasing regular times, a common positive interval and a common time unit.
Origins may differ. Accumulation occurs separately within every course before
pooling; there are `S*(T-k)` training rows, with at least three rows for native
three-fold cross-validation. Technical duplicates of used observations,
independent destructive samples, irregular courses and pseudotime are rejected.
Unused stationary technical observations do not block temporal fitting.

No expression normalization, averaging, resampling, imputation or stationary
supplement is introduced. Input and accumulated values must remain finite at
XGBoost float32 precision. Native constant-target behavior is retained; empty
valid networks are permitted. Catalog compatibility uses existing declarations
and available inputs. Detailed file contents are validated only for requested
execution. There is one global mode and no invented per-column or group mode.

| Native argument/control | ANDREA contract | Default and rationale |
| --- | --- | --- |
| `data`, `num_gene`, `time_points` | Derived from canonical selected temporal observations. | No user dimension overrides. |
| `feature_num` | Derived from optional TF list, otherwise all genes. | Native candidate prefix, not post-hoc edge filtering. |
| `k` | Integer at least zero, with `T > k`. | 2 from supplied examples; zero is the native current-observation-only boundary. |
| `alpha` | Finite temporal decay in `[0,1]`. | 0.49 from the first cold example; heat/oxidative examples use 0.345/0.51. The function has no signature default. Zero and one retain defined native arithmetic. |
| `iter_num` | Positive integer boosting rounds in CV models and final models. | ANDREA defaults to 500 for a lighter initial execution; the supplied examples use 1000, which remains selectable. |
| Hardcoded search/estimator `random_state` | `seed`, integer 0 through 4294967295. | 42 preserves upstream search and CV estimator behavior. Final `xgb.train` retains its separate native seed 0. |
| Search distributions, candidate count and folds | Fixed native algorithm, not additional public knobs. | 20 randomized candidates, three-fold CV, negative mean squared error. |
| Workers/native threads | Common `--threads` resource allocation. | Computational allocation, separate from scientific parameters. |

The eight native distributions are depth `{5,6,7}`, minimum child weight `3`,
learning rate `[0.001,0.002)`, L1 `[0,0.2)`, L2 `0`, split gamma `[0.2,0.3)`,
row subsampling `0.7`, and column subsampling `[0.89,0.91)`. The temporal `alpha`
parameter is distinct from sampled XGBoost L1 `alpha`. Native unshuffled KFold,
CV scoring, refitting and final split-count importance (`get_fscore`) are kept.
Folds operate on pooled accumulated rows; this is the supplied selection
procedure, not an independently held-out temporal predictive assessment.

The 500-round ANDREA default reduces the repeated fitting budget while retaining
all 20 search candidates, three CV folds, best-estimator refitting and final
per-target training. It is an explicit computation/fit tradeoff, not an upstream
recommendation or a claim of equivalent accuracy. With native learning rates
of 0.001–0.002, fewer rounds can underfit or change the inferred network; users
can restore `iter_num=1000` or choose a larger budget. Threads remain an ANDREA
resource allocation and do not alter the requested scientific work count.

## Independent installation and native adaptation

The public repository has no installable distribution or dependency version
pins. `commands.md` prescribes Python 3.10 and pip-installed scientific packages.
The Dockerfile independently downloads the pinned public archive, verifies
archive/module hashes and installs pinned scientific dependencies including
CPU-only XGBoost 2.1.4. This dependency version is an explicit reproducible
integration choice, not a claim to recover the authors' unspecified environment.
The repository has no separate source-code license file; article open access
does not itself establish a standalone code license.

The local `papers/` and `repo/` directories are read-only evidence, excluded from
build contexts and runtime mounts. Standard files remain `Dockerfile`,
`run_tool.py` and this decision document. The unpublished image remains
`adriansegura99/inference-tools_hstxgb:1.0.0`.

Inline, exact-source-guarded patches generalize the fixed three-course
concatenations, repair scalar feature-index conversion for supported NumPy,
and add resource/seed controls and completed-work callbacks. Original source
bytes and patched identities are retained. The accumulation order, candidate
exclusion, search distributions, split counts and variance weighting are
unchanged. Source tests compare the original three-course
path to the adapted path and verify generalized course boundaries separately.

## Resources, progress and output

Cross-validation uses the assigned worker count with one XGBoost thread per
worker. Final per-target models use the assigned native thread count; targets
are processed sequentially. Parent BLAS pools remain serial. Resource receipts
distinguish requested settings from observable pools and container limits.
These controls do not guarantee saturation or speedup on every problem size.

Progress counts completed target models only after native final fitting returns.
Search and model-fitting phases remain visible without pretending that a
candidate search is already complete. Aggregation and export follow all target
fits; failures retain the completed count and never report successful completion.

`network.csv` has the canonical `source,target,score,sign,evidence,context` columns,
with original IDs, `sign=?`, `evidence=association` and `context=global`.
Self edges and zero scores are omitted. Positive split-count/variance scores
retain native scale; they are not calibrated probabilities, regulatory signs,
edge-specific delays or demonstrated causal effects. Method-specific native
matrices, search results, selected data, source/session identities, resource
receipts and progress journal remain auxiliary provenance artifacts.

## Cost design and verification

The executable panel is
[`cost_profiles/hstxgb.json`](../../cost_profiles/hstxgb.json), using the existing
generator, profile resolver and executor. It covers independent gene counts,
timepoints and course counts, public cost-sensitive parameters, optional TF
restriction and the standard CPU/RAM strata with three repetitions and the
1800-second attempt limit. Default profiles use 500 rounds; explicit profiles
retain the authors' 1000-round budget alongside 200 and 2000 rounds. Seeds
control reproducibility rather than adding a fitted cost axis. The fixed
20-candidate/three-fold tuner is part of each attempt.

The Osaka calibration campaign started on 26 November 2026. Its 57 baseline
profiles cover 171 size points and 3,150 planned attempts including selected
eight-thread allocations. One representative profile adds nine attempts, for
3,159 planned attempts. The active catalog uses fallback estimates pending a
complete cost model. Independent validation reserves three cases, including
a 50% TF list at eight threads, with three timings each after forecast freeze.
[Representative profile](../../cost_profiles/representative/hstxgb.json) and [validation workload](../../cost_profiles/validation/osaka.json)

Dedicated wrapper tests cover source guards, parameter domains, exact ID joins,
roles, strict positive intervals including tiny units, TF mapping, original
versus generalized accumulation, native search/final-fit boundaries, output
orientation and failed-progress behavior. Catalog/core tests and the standard
smoke runner cover ordinary availability, parameter routing and native execution.
Shared functional examples are not calibration or biological-accuracy evidence.
