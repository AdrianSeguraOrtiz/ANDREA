# GreyNet integration decisions

ANDREA integrates the four regressors in the official
[GreyNet repository](https://github.com/zpliulab/GreyNet), pinned to commit
`3031bc7383167f27a440d829bce3f2c1897015c8`: random forest, XGBoost, Lasso
and Ridge. This is an expression-only method. It introduces no new normalized
input, shared execution exception or catalog-selection behavior.

## Scientific identity and admitted scope

Guangyi Chen and Zhi-Ping Liu, **Inferring causal gene regulatory network via
GreyNet: From dynamic grey association to causation**, Frontiers in
Bioengineering and Biotechnology 10:954610 (2022), DOI
[10.3389/fbioe.2022.954610](https://doi.org/10.3389/fbioe.2022.954610).

The supplied source has three relevant entrypoints:

| Source | Role in ANDREA |
| --- | --- |
| `DyGreyAssociation.py:ASW_GRA` | Adaptive windows and grey association for one temporal course. |
| `Regression.py:Regression` | Lagged, standardized predictors and targets; all four native regression branches. |
| `main.py` | Algorithm composition: multiply regression importance by the thresholded grey association. Dataset paths, fixed dimensions and gold-standard evaluation are replaced by canonical inputs and ANDREA evaluation. |

The paper reports multiple samples in its benchmarks but supplies no replicates
aggregation rule. The public driver computes grey association for the first
21-row course while its regression shifts the complete input table. Applying
that driver to concatenated independent courses would create false lagged pairs
across boundaries. The wrapper therefore admits **one longitudinal course per
physical execution**. The public `series_aggregated` capability delegates
partitioning to ANDREA: expression and descriptors are sliced together by
`series_id`, each complete course is inferred independently, and native unsigned
edge scores are averaged with equal weight per course. Missing native edges
represent zero. This is an ANDREA aggregate, not a native joint fit or a claim
that distinct conditions are biological replicates. All child networks remain
available; a failed child prevents a complete aggregate. Expression values and
sampling times are never averaged, and no cross-course lag is introduced.

The paper mentions prior TF selection for its HCC experiment, but the published
regression code has no candidate-regulator interface. All expression genes are
candidate regulators and targets, with self predictors excluded. A TF list is
not exposed as an input or applied as post-hoc filtering. Gold-standard files,
benchmark evaluation, plotting and dataset-specific preprocessing are outside
inference. Knockout data is not part of this implementation.

## Native mathematics and implementation differences

The wrapper preserves the pinned executable algorithm, including differences
from the mathematical presentation:

- `adaptive_sliding_window` computes an entropy and then applies
  `-H * log2(H)` to initialize its entropy history. Later steps use the direct
  entropy. The window update divides by the entropy ratio; the paper's
  equation 6 instead presents multiplication.
- `GRA` calculates a standardized `data_trans` array but evaluates association
  using raw expression. The unused calculation is not substituted into the
  algorithm. No expression rescaling, imputation or clipping is added.
- Grey association is averaged across its native adaptive windows, then
  thresholded to a binary mask. The final score is the regression importance
  multiplied by that mask, not by the continuous grey association.
- Each regression target uses the other genes at earlier row positions.
  Predictors and shifted targets are standardized with native `zscore`.
  Lasso and Ridge return absolute coefficients; all four branches produce
  unsigned directed association strengths.

Undefined native arithmetic is reported as an execution validation error.
Entropy singularities, overflowing exponentials, non-finite grey coefficients
and constant shifted predictor/target vectors are not repaired with epsilons,
replacement values or a different scientific formula.

## Inputs and public parameters

Required files are the existing genes-by-observations `expression.tsv` and
`column_descriptors.tsv`. Only columns marked `time_series` enter fitting;
stationary observations are excluded beforehand. The selected course must be
longitudinal, contain at least four observations, have strictly increasing
regular times in one unit, and contain no technical duplicates. At least two
genes are required. Shifted regression needs at least two observation pairs.
Time coordinates determine ordering and validate sampling; the algorithm uses
row lags rather than elapsed-time interpolation.

| Parameter | Contract and default |
| --- | --- |
| `regressor` | `RF` (default), `Xgboost`, `Lasso` or `Ridge`, matching the native branch names. |
| `grey_threshold` | Finite value in `[0,1]`; default `0.4` from `main.py`. Values at or above the threshold pass the mask. |
| `max_win` | Integer at least 3; default 15 from `ASW_GRA`. |
| `win_len` | Zero selects native automatic `int(0.66*T)`; otherwise an integer at least 3. The resolved automatic value must also be at least 3, so defaults require at least five observations. |
| `lag` | Positive integer; default 1 from `Regression.data_process`. At least two rows must remain after shifting. |
| `rho` | Finite distinguished coefficient in `[0,1]`; default 0.5 from `gra_cal`. Zero is admitted only when the native arithmetic remains finite. |
| `seed` | Integer from 0 through 4294967295; default 0 is an explicit reproducibility control introduced by ANDREA. Native RF has no fixed seed. |

`numpoint` is derived from the selected course length, and `iteration` is zero;
these are not independent scientific inputs. Native NumPy slicing is retained
when an explicit initial window exceeds the available observations. The
source's order of maximum/minimum window checks is preserved, including
`max_win < win_len`; this occurs with native defaults on longer courses.
Resource allocation uses the ordinary `--threads` interface, separate from
scientific parameters.

Learner settings remain native: RF uses 1000 trees and `max_features='sqrt'`;
Lasso uses alpha 0.01, Ridge alpha 1, and both use `max_iter=1000` and
`normalize=True`. XGBoost retains the actual source constructor, including
`lr`, `ntrees`, `bylevel` and `bytree`. These names are not recognized controls
in the pinned backend and therefore do not imply a learning rate of 0.0001,
1000 trees or 0.6 feature fractions. The selected XGBoost 2.1.4 backend uses
100 trees, learning rate 0.3 and full feature fractions, together with the
recognized native `max_depth=3` and `subsample=0.8`. Effective backend settings
are recorded for each target.
Silently translating them to different parameter names would change the
published executable algorithm. Internal learner settings are not advertised
as additional public knobs.

Catalog compatibility follows existing declared metadata and input availability.
File contents are validated for requested execution, not to filter the catalog.
Only `series_aggregated` is exposed publicly, as the default mode. Its physical
children use the wrapper's existing `global` interface. No special GUI input
path or additional normalized file is introduced.

## Independent installation and adaptation

The repository contains no installable package, dependency version pins or
standalone source-code license file. The Dockerfile downloads source from the
public pinned commit and verifies hashes; it never copies the local clone or
paper into the image. Scikit-learn 1.1.3 retains the native linear estimators'
`normalize=True` API; CPU-only XGBoost 2.1.4 supplies the boosting branch.
These pinned dependencies are an explicit reproducible integration environment,
not a reconstruction of an unspecified author environment. The unpublished
image remains `adriansegura99/inference-tools_greynet:1.0.0`.

Exact-source-guarded inline patches remove the unused import of missing
`Evaluation`, forward the public parameters to native helpers and add seed,
resource and completed-target callbacks. No grey formula, regression
normalization, coefficient transformation or masking rule is replaced.
Internal safe aliases prevent the native serialized gene-pair representation
from colliding when original gene IDs contain punctuation; original IDs are
restored exactly in exported results. Original and adapted source identities
remain in run provenance.

## Resources, progress, output and cost design

Target models run sequentially. RF and XGBoost use the assigned worker/thread
budget; linear estimators use the same bounded native resource allocation.
Progress follows completed grey-association targets and fitted regression
targets, then aggregation and export. A failed phase never reports successful
completion. Requested limits and observable runtime settings are recorded
without claiming every model saturates its allocated CPUs.

`network.csv` uses the canonical
`source,target,score,sign,evidence,context` format, with `sign=?`,
`evidence=association` and `context=global`. Self edges and zero scores are
omitted; a valid empty network is allowed. Scores are native association
strengths, not probabilities, regulatory signs or established causal effects.
Native matrices and implementation/resource/progress receipts are auxiliary
outputs, not new normalized file types.

The executable [cost panel](../../cost_profiles/greynet.json) uses existing
generation and execution components. It covers one-course inputs, independent
gene and timepoint sizes, all four regressors, the public cost-sensitive
parameters and selected eight-thread allocations in addition to the standard
CPU/RAM strata. The Osaka campaign started on 26 November 2026. It schedules
4,068 baseline attempts across 74 profiles and 222 size points, plus nine
attempts on one representative profile. These 4,077 planned attempts use
three repetitions and a 1,800-second limit per attempt.
[Representative profile](../../cost_profiles/representative/greynet.json)

Timing covers the single-course physical wrapper operation. The ordinary
planner estimates a multi-course request from its individual trajectory tasks
and resource schedule. The active catalog uses fallback estimates pending a
complete cost model. Two independent validation cases reserve three timings
each for the single-course child, after its forecasts are frozen.
[Validation workload](../../cost_profiles/validation/osaka.json)
