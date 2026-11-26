# Changelog

## 0.3.0 — Osaka (unreleased)

The temporal extension is planned after the `0.2.0` release of the original
framework for CMPB. The first public release, `0.1.0`, accompanied the JSS
submission. The historical source snapshots below record preparation before
Osaka.

- Match inference and truth datasets by their mandatory content fingerprints.
  Preserve different dataset IDs as provenance labels, allowing the existing
  two-ZIP GUI workflow without manual renaming or an extra input file.
- Compare networks over the declared gene and candidate-edge universe, including
  isolated genes. Regenerate comparison inputs from older reports that lack
  this metadata.

### Simulation

- Integrate GeneSNAKE for steady-state and temporal expression using its
  native network generators, perturbation schemes and noise models. Include
  smoke-test configurations and the design of its cost panel.
- Expand GeneSPIDER2's temporal wrapper and ship it under a new simulator
  image tag. Use separate image tags for the other revised wrappers already
  present in the CMPB release.

### Inference tools and normalized data

- Add `series_aggregated`: partition expression and descriptors together by
  trajectory, execute native single-course tasks, and compute a global network
  using the existing equal-weight signed-effect mean. Preserve individual
  networks and require every trajectory to succeed. GreyNet uses this mode;
  other temporal tools retain their native joint `global` execution.
- Report BINGO trajectory-proposal acceptance per chain and phase after sampling.
  Warn when no trajectory move was accepted, without changing scientific
  defaults or catalog classification.
- Allocate unprofiled inference RAM in proportion to assigned threads and share
  spare CPU among eligible automatic tasks after arranging concurrency. Preserve
  explicit resources and measured cost choices; do not assume unmeasured speedup.

- Keep catalog discovery independent of parameter defaults and execution modes.
  Evaluate configuration and conditional-input rules only for requested runs;
  display nonblocking parameter warnings in the GUI run configuration panel.
  Correct BINGO's recommendation to 5,000 total retained network samples,
  allowing independent-chain pooling rather than imposing a per-chain minimum.
- Keep static compatibility warnings in configuration/preflight and preserve
  their origin in the final report, without marking queued tasks as runtime
  issues. Publish wrapper warnings during execution and at individual task
  completion, without waiting for the wave; count each warning once across
  progress, results and report synchronization.

- Integrate GreyNet's pinned grey-association and RF/Xgboost/Lasso/Ridge
  implementations through the standard wrapper and normalized temporal inputs.
  Preserve native formulas and effective learner settings; admit one independent
  course per physical task because upstream supplies no valid replicate fusion.
  Add a single-course subset of the shared functional example and a cost panel
  for physical single-course fits. Allow explicitly justified fixed scientific
  axes in the common temporal cost-coverage validator while retaining three
  levels on every free axis.

- Integrate HSTXGB's pinned official expression-only implementation with native
  randomized XGBoost search, independent course accumulation, optional TF
  candidates and canonical network output. Reuse existing inputs, catalog,
  GUI and resource paths; exclude the distinct DREAM4 knockout workflow.
  Extend the shared functional example and define the cost panel for the
  expression-only workflow.

- Integrate BINGO's pinned Gaussian-process MCMC implementation under Octave
  through existing expression/descriptor inputs and catalog paths. Use the
  authors' lighter approximation (`nstep=3`, `nr_pi=40`) as the catalog default,
  retaining other native defaults, observed irregular independent courses and fixed scientific
  chain work; expose optional regulator and numeric covariate branches with
  runtime validation. Deliberately exclude optional native KO/KD handling,
  consistent with PFBNet. Use the common examples and cost executor for the
  admitted inference modes.

- Correct GeneSPIDER2 time-series stepping on singular networks, export actual
  MATLAB coordinates and make automatic perturbation selection explicit.
  Recompile the runtime application and verify source/binary hashes during
  image builds. Reject entirely degenerate simulator trajectories and block
  NIMCE inputs with constant native copula blocks before inference.

- Integrate NIMCE's pinned native MATLAB functions under Octave with the existing
  expression/descriptor inputs, temporal-only observation selection, native
  parameter warnings, observed progress and canonical directed confidence.
  Reuse the shared temporal example and define its cost panel. Keep the
  unpublished image at `1.0.0`.
- Remove the bulk/timepoints-specific GUI banner and automatic descriptor-input
  insertion. Use the existing Add Input picker and ToolSpec-derived requirements.
- Integrate pinned dynGENIE3, SWING and BiXGBoost implementations through the
  standard wrapper, Docker, specification, smoke and fixture locations. Preserve
  native scientific defaults and document supported parameters, progress,
  resource controls, score meanings and justified exclusions. Unpublished image
  tags remain `1.0.0`.
- Integrate the official PFBNet expression-only workflow, pinned to commit
  `86ec8eb37aa8834645600eaaee51012342ac6324`. Deliberately exclude KO fusion;
  remove variant selection and all KO wrapper paths. Preserve native learner
  settings, optional regulator lists, temporal validation and canonical scores.
- Fold per-observation intervention metadata into `column_descriptors.tsv` and
  remove the separate normalized perturbation-design contract. Update all five
  affected simulator writers/specs, shared schemas, manifests, GUI help and
  examples. Preserve intervention definitions and genuine native artifacts.
  scGeneRAI records omission of normalized fields with non-applicable empties
  while retaining complete categorical descriptors and rejecting arbitrary gaps.
- Unify observed bulk inputs into `expression.tsv` and `column_descriptors.tsv`,
  including compatible temporal/stationary roles, independent series,
  biological/technical identities and observed sampling coordinates. Remove
  separate timepoint, replicate and stationary-expression inputs and public
  temporal declarations without adding development compatibility readers.
- Keep one stable descriptor InputSpec and the established catalog-filtering
  model. Apply scientific temporal checks to requested methods. Update affected
  simulator writers, specifications, manifests and generated-data handoff to the
  same format; preserve other methods' descriptor behavior.
- Preserve binary64 network weights in canonical exports. Keep informative native
  diagnostics and saved models as auxiliary artifacts. Optimize SWING edge
  aggregation with equivalent scores and output bytes; make per-tree RF tracing
  diagnostic-only.

### Cost calibration and orchestration

- Use the shared numeric ETA estimator for temporal tools, pooling compatible
  profile measurements across genes, independent series, visits and stationary
  samples. Retain calibrated interpolation only with measured geometric support;
  label extrapolation explicitly and keep the ordinary parameter/input fallback.
  Preserve all calibration measurements and provenance.
- Keep declarative panels independent of host capacity. Add atomic shared CPU/RAM
  reservations, bounded concurrency within profiles, exact Docker resource
  limits and a single checkpoint writer to the common cost executor. Ordinary
  `infer-network` execution is unchanged by this mechanism.
- Retain the 1,800-second native timeout. Record terminal failures separately
  from successful timings and pending work; do not infer timeouts or prune
  unattempted sizes. Verify owned-container cleanup before releasing resources.
- Verify retained observation identities, source/image/input provenance and
  reviewed executor transitions before reuse. Reconcile dynGENIE3 through the
  existing shared driver: its full 68-profile panel retains 3,348 successful
  measurements and passes strict provenance, attempt and coverage validation.
- Start Osaka calibration on 26 November 2026 for BINGO, BiXGBoost, GreyNet,
  HSTXGB, NIMCE, PFBNet, scGeneRAI and SWING. The frozen inference plan
  contains 27,000 baseline attempts across 481 profiles and 93 representative
  attempts across nine profiles, for 27,093 planned attempts. Reserve 22
  independent prediction-validation cases (66 timings) for after calibration
  and the forecast freeze. The active catalog still uses fallback estimates for
  all eight tools.
- Use measurements of the current SWING and BiXGBoost implementations for
  their Osaka cost models. Include expression-only PFBNet with both 20% and 50%
  TF subsets at the additional default benchmark shapes.
- Include 11 and 21 visits with three and six courses as additional default
  temporal shapes for BiXGBoost, NIMCE, PFBNet, HSTXGB and SWING. Cover restricted
  TF lists at the same shapes where supported and include 11 visits for GreyNet's
  single-course fits.
- Withdraw the six old costs affected by the simulator/scGeneRAI wrapper changes,
  preserving the original files outside the active catalog while the Osaka
  campaign measures the revised images.
  Retain dynGENIE3 after exhaustive offline input-byte/timing-kernel verification;
  update only derived profile fingerprints, keeping all observations, times and
  provenance intact.

### Temporal input examples

- Add a shared small functional example alongside the existing inference input
  fixtures: eight genes, two stimulus conditions, three biological courses per
  condition, 21 regular timepoints and six stationary controls in one expression
  matrix (132 columns). Use only the temporal descriptor fields and optional TF
  lists. Provide normal manifests, explicit quick run
  settings and CLI/GUI instructions for all four temporal integrations and
  their supported inference backends. The data is synthetic, not biological
  evidence or cost calibration.

### Integration procedure

- Exercise the retained dynGENIE3 quality/one-row and SWING native-CV diagnostic
  fixtures through opt-in pytest checks using the existing common Docker runner.
  Keep method-specific scientific cases separate from the shared manual example.
- Accept TXT papers and pinned upstream clones, keep evidence out of image
  contexts, and scaffold inactive candidates. Reuse the common scientific
  decision template and shared calibration tooling.
- Require consultation before changing common behavior or normalized contracts
  outside an integration's authorized scope. Keep functional acceptance,
  calibration-domain coverage, independent prediction accuracy and image
  publication as separate outcomes.

## Historical source snapshot `v0.2.1`

### Integration reliability and reproducibility

- Control SynTReN's auxiliary maximum-expression random stream with the requested
  seed, while preserving its upstream distributions and externally supplied XML
  models. Use simulator image `1.1.1`.
- Repair CeSpGRN covariance projections only when the upstream PSD check fails;
  record each numerical repair. Retry numerically singular PPCOR covariance
  inversions with the Moore-Penrose inverse already used by upstream for singular
  matrices, recording the fallback in the output provenance.
- Handle asymmetric sparse ARACNe3 regulons and singleton MINI-EX clustermaps
  without changing pruning thresholds or inference parameters.
- Apply explicit numerical-library thread limits in the affected integration
  images. The complete image identities are recorded in
  [releases/0.2.1-images.json](releases/0.2.1-images.json).

### Calibration and simulation planning

- Expand calibration to 86 inference profiles and 100 simulator profiles across
  all 32 catalog integrations. Vary genes and observations independently where
  supported, preserving fixed dimensions for pretrained models and native input
  requirements. Calibration coverage is distinct from prediction accuracy.
- Resume calibration from successful observations only when their execution
  identity, input hashes and output checks remain compatible. Preserve the
  original measurements, source versions and receipts when reusing points.
- Use `simulator_cost_v2` to match resolved parameters, effective extras, inputs,
  dimensions and resources. Interpolate within measured geometric support and
  identify extrapolations and unmatched configurations explicitly.
- Report typical simulator runtime separately from the conservative planning
  estimate. Neither value guarantees a deadline or predicts peak memory.
- Enforce planned simulator CPU and RAM limits, measure container elapsed time
  independently of progress polling, and clean up owned containers on errors or
  cancellation.
- Record native output-dimension differences, including dyngen gene budgets and
  lineage sampling, instead of treating requested budgets as exact output shapes.

### Interface and documentation

- Keep inference run cards within their available width. Group optional resource
  constraints in an expandable panel and explain automatic CPU/RAM allocation,
  tool limits, affinity and per-task timeouts.
- Update the automatically generated inference and simulator catalog diagrams.
- Isolate standalone JavaScript checks from inherited Node IPC descriptors.

### Migration

- Recreate plans to use the updated catalogs, cost profiles and simulator resource
  validation. Existing result archives and historical calibration receipts retain
  their original identities.
- Results affected by integration changes require revalidation before scientific
  reuse. Fixed seeds and images support repeatability on the validated environment;
  identical results on arbitrary hardware are not guaranteed.
- Python support remains `>=3.11,<3.14`. Package and container versions remain
  independent. The `v0.2.0` source tag is preserved; PyPI publication is a separate
  step using the exact distributions checked for this release.

## Historical source snapshot `v0.2.0`

### Catalog and integration contracts

- Audit the 24 inference tools and eight simulators against their integrated
  implementations. Correct TIGRESS's methodological family and scoring, signed
  scMTNI coefficients, and BoolODE reference-network signs. Integration-specific
  decisions and limitations accompany each wrapper.
- Generate inference catalog groupings from the reviewed `method_family` field.
  Simulator figures distinguish native contexts from wrapper-derived truth.
- Preserve execution modes, information strata and output capabilities in
  plans, run reports, evaluation and comparison. Correct analysis identities
  and resource allocation for native, emulated and aggregated contexts.

### Reproducibility

- Add the public integer `seed` parameter to DigNet, PLaNet and scGeneRAI.
  Its default is 0 and its range is 0 through 4294967295; existing parameter
  files that omit it use the same default.
- Seed DigNet/PLaNet ensemble members independently of worker scheduling.
  Seed scGeneRAI before model initialization and NumPy masking; preserve its
  upstream fixed training/test split.
- Use integration images `1.1.1` for these three tools. Other integration
  images remain at `1.1.0`. See [the image lock](releases/0.2.0-images.json)
  for the exact image identities and registry digests.
- Add Docker regression checks for repeated and changed seeds. Repeatability
  is validated for fixed images, inputs and resources on the tested host;
  arbitrary hardware-independent bitwise determinism is not promised.

### Resource planning

- Use `cost_profile_v3` to match parameters, inputs, contexts and resources.
  Separate measured/interpolated forecasts from size/resource extrapolation
  and fallback estimates; a forecast does not certify a timeout bound.
- Retain complete baseline calibration and representative configurations
  across all inference tools. The 32 cost files contain 155 profiles, with
  strict checks of successful repeats, fixture hashes and build provenance.
- Regenerate both baseline and representative profiles for the three new
  seeded images. Preserve original calibration receipts and package versions.

### Migration

- Recreate plans when adopting updated catalog specifications or image tags;
  archived plans and result files remain unchanged.
- Results affected by integration or scoring fixes must be regenerated before
  scientific reuse. A new image is not interchangeable with its predecessor.
- Recreate evaluation/comparison bundles to apply the corrected analysis
  identity and output-capability rules.
- Legacy cost files remain readable, but release checks require complete
  current profiles. Version-only package promotion does not invalidate an
  unchanged measurement.
- Python support remains `>=3.11,<3.14`. Docker integration versions are
  independent of the Python package version.

The promotion from `0.2.0rc3` changes package version metadata and documentation.
Scientific code, catalog specifications, cost measurements and integration
images remain unchanged. Candidate measurement receipts retain their original
version labels. Publishing the source release and publishing to PyPI are
separate operations.
