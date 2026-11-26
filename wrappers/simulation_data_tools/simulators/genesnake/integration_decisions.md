# GeneSNAKE integration decisions

## Scientific identity and source

Thomas Hillerton et al., *GeneSNAKE: a Python package for simulation of gene
regulatory networks and perturbation-induced expression data*, Bioinformatics
Advances 6(1), vbag039 (2026), [DOI](https://doi.org/10.1093/bioadv/vbag039).
The [official tutorial](https://sonnhammer-tutorials.bitbucket.io/genesnake.html)
and [public repository](https://bitbucket.org/sonnhammergrni/genesnake/) describe
installation. The integration fixes commit
`87092e52d0ff2d71450a779bcb2981fb99d1aad5`, LGPL-3.0-or-later.

Source paths below are relative to `src/genesnake/` at that commit. Local
`repo/` and `papers/` are evidence only. The actual implementation determines
supported behavior when paper/tutorial claims differ. The wrapper does not
rewrite equations, numerical integration, graph generation, perturbation or
noise algorithms.

## Scope and default design

Two capabilities use the native nonlinear RNA/protein ODE model: bulk observed
time series and bulk perturbational steady-state endpoints. Both have one fixed
directed, signed GRN per dataset. Conditions and replicas are separate courses
of the same model, not different networks, cell populations, pseudotime or
lineages. Selecting sequencing-like noise does not add single-cell capability.

The default is FFLATT with 50 genes, one targeted condition, three replicas and
34 linearly selected observations. An empty `perturbation.targets` selects the
first gene in public gene order among those with greatest outgoing non-self
regulatory degree. This is an explicit wrapper policy, not a native default.
It avoids silently expanding to one perturbation per gene and replica. The
complete native diagonal design remains available.

The intended use is comparison of temporal inference with observed times,
controlled observation noise and known topology. Endpoint generation also
serves existing bulk inference. Upstream inference, benchmarking and EDA are
outside this simulator wrapper because ANDREA supplies those workflows.

## Native APIs and public parameter mapping

`network_source` selects `fflatt`, `dag`, `random`, `scalefree` or `input_tsv`.
The last reuses the existing normalized `regulatory_network` input with
`target`, `regulator`, `effect`. No new shared input type is introduced.

| Native API / parameters | ANDREA parameter(s) | Mapping and limitations |
| --- | --- | --- |
| FFLATT `NETWORK_SIZE`, `SPARSITY` | `num_genes`, `average_degree` | Native defaults 100 and 2.328; wrapper size default 50. Native motif processing may change actual edge count. |
| FFLATT `self_loops`, `edge_bias` | `network.self_loops`, `network.fflatt.edge_bias` | Native defaults false and 0.6; signing follows native implementation. |
| FFLATT `FFL_ENRICHED`, `NO_CYCLES`, `OTHER_MOTIF_DEPLETION`, `SHUFFLED` | `network.fflatt.ffl_enriched`, `no_cycles`, `other_motif_depletion`, `shuffled` | Native switches retained. Enrichment=true uses the native 0.3 growth fraction. Shuffling uses the native 75% edge-change stopping criterion, not the tutorial's 80%. |
| FFLATT `RANDOM_SEED` | Request `seed` | Seed propagation also covers Python and NumPy. |
| FFLATT `N_CORES_TO_USE` | `runtime_resources.threads` | Resource control, not an algorithm parameter. |
| FFLATT `LOAD`, `OUTPUT` | Not exposed | Explicit JSON fields replace config-file loading. `OUTPUT=adj_list` is fixed because `make_FFLATTnetwork` consumes edge pairs. |
| DAG `nodes`, `degree`, `self_loops` | `num_genes`, `average_degree`, `network.self_loops` | Feasibility requires degree at most `(num_genes-1)/2`. Diagonal self-regulation means the resulting graph is not strictly acyclic. |
| DAG `single_comp`, `sign_bias` | `network.dag.single_component`, `sign_bias` | Native defaults true and 0.8. |
| Random `nodes`, `degree`, `self_loops` | `num_genes`, `average_degree`, `network.self_loops` | Source actually calls `random_regular_graph(2*round(degree), nodes)` and randomly orients its edges; require `0 < 2*round(degree) < nodes`. |
| Random `alpha` | Not exposed | Inert in this commit despite the old preferential-attachment docstring. |
| Scale-free `N`, `S`, `alpha`, `pasign` | `num_genes`, `average_degree`, `network.scalefree.alpha`, `activation_probability` | Native exponent 1.2 and activation probability 0.62. Any finite exponent is forwarded; zero gives uniform attachment and negative values reverse its degree preference. Sparsity includes intrinsic negative diagonal edges; the admitted interval is `[1, 1+(N-1)/2]`. Native initialization retains one off-diagonal seed edge even at S=1. |
| Model `network`, `genes` | Generated graph or `regulatory_network` | Safe internal aliases avoid upstream code-generation name collisions; public IDs are restored. |
| Model `modtype`, `generate_parameters` | Fixed ODE, generated parameters | The linear inverse-network model yields relative changes and is excluded. Arbitrary executable models and state replacement are excluded. |
| `start_rna`, `start_prot`: `low_exp`, `high_exp` | Same keys under `model_parameters` | Native pre-control initialization, truncated-normal defaults 5 and 10. Strictly ordered bounds. |
| `max_rna_exp`, `max_prot_exp`: `Emin`, `Emax` | Same keys under `model_parameters` | Native uniform maximum-transcription/translation generation, defaults 1 and 1. Equal bounds and zero are supported; degenerate settings may remove expression dynamics. |
| `hill_coef`: `Emin`, `Emax` | Same keys under `model_parameters` | Native integer sampling; upper bound exclusive. Defaults 2 and 4 yield 2 or 3. |
| `combinations`: `max_comb`, `comb_prob` | Same keys under `model_parameters` | Defaults 2 and 0.5. Controls active cooperative regulators; native generation still enumerates combinations above this limit before disabling them. |
| `alphas`: `mina`, `maxa` | Same keys under `model_parameters` | Defaults 0.9 and 1.0, strictly ordered truncated-normal bounds. Native cooperation and repression rules remain unchanged. |
| `dis_const`: `Emin`, `Emax` | Same keys under `model_parameters` | Native dissociation constants, defaults 0.5 and 0.8; strictly ordered truncated-normal bounds. Generated constants must remain positive after native rounding. |
| `lambda_RNA`, `lambda_prot`: `Emin`, `Emax` | Same keys under `model_parameters` | Native degradation coefficients, defaults 0.7 and 0.8; strictly ordered nonnegative truncated-normal bounds. Native rounding may produce zero, and stationary convergence is not guaranteed for such a realization. |
| Model `time.time_points`, `time.end_time` | Not exposed | The generated grid is unused by the solver at this commit. |
| Perturbation `scheme` | `perturbation.scheme` | `diag`, `targeted`, `multi`, `random`, `combined`; broken `all` excluded. |
| Perturbation `effect` | `perturbation.effect` | Scalar or strictly ordered `[minimum,maximum]`, forwarded as native scalar/tuple. Default 0.5 means a 50% change in maximal transcription. |
| Perturbation `reps` | `perturbation.replicates` | Native default 3. Condition/replica order comes from actual native columns. |
| Perturbation `exp` | `perturbation.experiments` | Null preserves native default gene count where used; diagonal has one condition per gene and targeted has one per target entry. |
| Perturbation `noise` | `perturbation.noise` | Default 0; native variation in applied strength, distinct from expression noise. |
| Perturbation `multipert` | `perturbation.multipert` | Native default 2; simultaneous targets. Multi requires at least 2; random and combined also admit 1, as the native implementation does. |
| Perturbation `targets` | `perturbation.targets` | Public gene IDs or groups of IDs; empty means the explicit wrapper automatic-target policy. |
| Perturbation `sign` | `perturbation.sign` | Default -1; native reduction/increase of maximal transcription. |
| Simulation `exp_type` | `experiment_type` | Bound to scenario semantics: `ts` or `ss`. |
| Simulation `time_points`, `draw_pattern` | `time_points`, `draw_pattern` | Native defaults 10 and log; wrapper defaults 34 and linear to retain more of the transient on a regular grid. Actual native times are recovered. |
| Simulation `noise_model` | `noise_model` | Canonical `normal`, `log_normal`, `normal_with_log_normal`, `rnaseq`; aliases are not separate knobs. |
| Simulation `SNR` | `snr` or `rnaseq_snr` | Positive numeric default 5 for continuous-noise models; named native sequencing preset, default medium, for rnaseq. |
| Simulation `restart_control` | Not exposed | A new model always computes its initial control; an interactive restart has no additional behavior in this one-run contract. |
| Simulation `end_at_ss` | Not exposed | Public method accepts the argument but fails to forward it to the native ODE function. |
| Wrapper output selection | `include_control` | Optional single native control column, marked steady-state; default false. Does not invent replicated controls. |

The kinetic APIs also accept network/genes metadata, which is derived from the
selected network and cannot be edited independently. Console listing helpers,
save/load helpers and arbitrary internal parameter setters do not add physical
simulation modes. Advanced private noise-helper options and custom executable
callbacks are not public JSON experiment configuration.

## Temporal geometry and normalization

`data/simulators.py:_run_ODE_sim` fixes LSODA with `rtol=1e-8` and one-unit
integration blocks, evaluating 100 states per block. The first state of each
new block is dropped in concatenation. A full temporal course has 10,000
internal states over 0 through 101 native simulation-time units. These units
are not claimed to be hours or minutes and are unrelated to the unused model
`time` parameter.

Native linear sampling is `rint(linspace(0, state_count-1, time_points))`,
followed by deduplication. The default 34 observations divide the full 9,999
index intervals into 33 equal groups of 303, yielding an observed step of
approximately 3.060606 model-time units. The initial ten-point diagnostic
showed most default dynamics occurring within its first few observations;
34 points retain more of that transient without changing native integration
work. This choice does not guarantee recovery accuracy for every network or
kinetic setting. Other requested counts may yield slightly unequal intervals
through rounding. Native log sampling changes its first two selected indices
and generally covers only the early part of the trajectory. The wrapper
publishes the actual selected times, not ordinal labels or an invented span.
Repeated/invalid coordinates must fail rather than be relabeled.

A transparent observer calls the unchanged native `solve_ivp`, checks success,
finite state dimensions and coordinates, and records actual returned times
and final states. It does not alter equations, arguments, tolerances or results.
These observations support temporal metadata, solver/convergence evidence and
progress between completed courses. No fabricated inner-solver progress is
reported.

Each native `E#R#` column is a separate temporal series or endpoint sample.
The existing `column_descriptors` identifies role, series, condition,
biological unit, observation, technical measurement, actual time and native
unit. There are no transitions between independent courses. No new temporal
input or selector-dependent metadata schema is introduced.

The native zero-time state precedes any expression response and is identified
as a baseline control, with no artificial target or dose. Later observations
record the actual intervention and its onset at zero in model-time units,
separately from their sampling times. If `include_control` is requested, one
additional noisy native control is appended as `steady_state`, with empty time
and series fields, only after the observed control states pass the native
convergence criterion. It is not replicated or assigned a synthetic time.

Targeted/multi/random/combined schemes construct a vector per condition and
repeat it across replicas. Their perturbation-noise parameter acts before
repetition. Diagonal design draws strengths separately for each replica.
Identical kinetics and perturbations give identical deterministic dynamics;
differences between those observed replicas principally come from measurement
noise. All courses share one control state and kinetic model. This is not a
simulation of independent heterogeneous cell populations.

## Truth and output meaning

`make_new_ODEmodel.py` defines edges from regulator row to target column.
Global truth retains native directed adjacency and sign. Matrix magnitudes are
not direct kinetic effects: `make_alphas` primarily uses sign and cooperative
structure. Structural truth magnitude is therefore binary, while native
weighted matrices are retained when requested. Self-regulation remains in the
native matrix and ODE dynamics, but public truth/prior tables exclude diagonal
edges as required by ANDREA's existing canonical network contract. The ODE model
has a fixed network; no distinct group/column truth is
claimed merely because there are multiple conditions.

`expression.tsv`, `truth/networks.csv`, `truth/gene_universe.txt` and generated
extras preserve the same public gene IDs. TFs are genes with outgoing
non-self edges. Normalized extras reuse `column_descriptors`, `tf_list`, `prior_grn`,
`enrichment_background` and, when requested, the existing `interventions`
contract. Complete perturbation strengths remain in native provenance; they
are not a new mandatory inference file. Native optional outputs are
`network_matrix`, `noise_free_expression`, `perturbation_matrix`, `model_state`.
ANDREA core retains ownership of dataset/truth manifests and ZIP packaging.

Normal noise is multiplicative Gaussian noise plus the native small additive
term; requested SNR is a native control, not a guarantee about the realized
empirical ratio. Log-normal noise is multiplicative and extreme settings can
produce nonfinite data. The hybrid model retains its native per-column
log-normal factor. RNA-sequencing-like noise includes gene-length/GC sampling,
coverage, negative-binomial variation and zero inflation, with five presets:
very_low, low, medium, high, very_high. Output remains continuous abundance,
not RNA-seq read counts. The paper motivates its observation model using
single-cell sequencing biases; the capability remains bulk ODE expression.

Native noisy expression is floored at 1e-6 and rounded to six decimals. The
wrapper preserves that behavior without additional normalization. Missing or
nonfinite results fail. Native noiseless values remain diagnostic outputs.

## Upstream limitations and exclusions

- `all_pert` calls a degenerate truncated normal at default noise=0, overwrites
  its sign argument and clips negative perturbations to zero. The documented
  mixed-sign all-gene design is excluded rather than rewritten.
- Multi/random fill loops count nonzero perturbations. Requests whose strength
  and rounded perturbation noise are necessarily zero are rejected before they
  can hang native generation. Zero nominal strength with sufficiently large
  nonzero noise remains available; the actual generated vector, not the nominal
  value, determines the reported intervention.
- Combined perturbations may return fewer conditions than requested, or fail
  when no co-regulator combinations exist. Requested and actual dimensions
  must be retained; no synthetic replacement conditions are added.
- `noise_model=None` leaves `noise` undefined in `simulate_data`. `repcor` is
  marked probably nonfunctional by its own docstring. Both routes are excluded;
  the native noiseless artifact is available without pretending those routes
  work.
- Control convergence checking is disabled at this commit, giving fixed-horizon
  initialization. The endpoint warning tests an unreachable time limit. Native
  solver/state observations must distinguish verified convergence from mere
  completion; no guaranteed steady-state claim follows from exit code alone.
- Dense networks can make cooperative-combination enumeration expensive even
  when `max_comb` is small. Native scale-free and DAG generators also require
  mathematically realizable densities to avoid nonterminating fill loops.
- Arbitrary perturbation matrices, loaded model pickles, callbacks and
  interactive re-entry into an existing model are outside this first wrapper.
  The included native designs cover repeated perturbational temporal
  benchmarks without a new shared input type or executable-state protocol.
- The linear relative-change model, upstream GRN inference, benchmarking and
  EDA are outside this simulator integration. No modification of the simulator
  itself is used to recover excluded features.

## Installation, resources and evidence

The official installation is a checkout and `pip install .`; package metadata
0.0.1 is not an independently pinned release. The Dockerfile downloads the
fixed public commit and pins runtime dependencies. Bundled FFLATT assets and
`data/pc_genes_start_end_gc.txt` are required runtime resources obtained from
that public source. No local clone or paper is copied into the build context.
The new unpublished image retains version 1.0.0; published tags and the paper
branch remain unchanged.

Assigned threads map to FFLATT `N_CORES_TO_USE` and native-library limits.
FFLATT loads initial cached motifs, then its final motif count starts native
workers. An additional producer supplies batches and is not an extra
scientific worker. ODE courses are serial; additional CPUs cannot be assumed
to accelerate all phases or graph families. Python, NumPy and interpreter hash
seeds are controlled because native sets affect scale-free/combined ordering.
Reproducibility claims apply to fixed image/resources, not arbitrary machines.

Native image probes with seed 7 and one CPU generated exact 20/25/30/50-gene
FFLATT matrices in about 13 seconds each, with 46/60/71/117 edges respectively.
A separate seed-0 ten-point diagnostic generated a finite 50-by-30 expression
matrix in 14.82 seconds: approximately 13.70 seconds for its graph and 1.12
seconds for model preparation plus three native ODE courses. These are
functional diagnostics, not cost observations. FFLATT's internal
25-node nucleus is not a minimum output size: smaller requests are trimmed by
native code, potentially changing the requested motif/sparsity proportions.

Functional evidence covers capabilities, graph/input branches, public IDs,
perturbation/noise families, temporal coordinates, finite outputs, truth,
repeats, resources and progress. Development commands and receipts
are retained outside the versioned tree in temporary integration storage; this decision log does not
substitute for executable checks.

The initial ten-point Docker request also passed with host UID 1001, networking disabled,
one CPU and 4 GiB RAM: 50 genes and 30 columns in 15.96 seconds. Repeating the
request produced byte-identical expression, truth, descriptors, native network,
noise-free expression and perturbation matrices. Build-time Numba/Matplotlib
caches are removed and their temporary directories permit arbitrary runtime
UIDs; the upstream installation remains unchanged.

Independent native-versus-observed solver checks used four genes, two replicates
and five observations with Gaussian and RNA-seq noise. Expression, noiseless
expression and perturbation arrays were exactly equal, repeated seeds reproduced
them, changing the seed changed expression, and the original solver binding was
restored. Wrapper unit tests additionally reject nonconverged endpoints/controls
and distinguish baseline observations from interventions. These functional
checks do not constitute calibration or biological validation.

Final integration checks passed: 296 simulator/core/catalog tests, with 12
optional tests skipped; four canonical Docker smoke configurations; and seven
additional bounded cases covering all supported graph/input, perturbation and
noise families. The standard `generate-data` pipeline produced the final
50-gene, 102-column default package in approximately 16 seconds with one CPU.
Its manifest passed preflight for dynGENIE3, SWING, BiXGBoost, PFBnet, NIMCE,
BINGO, HSTXGB and GreyNet (series aggregation). A real dynGENIE3 execution
completed on that package. Intermediate generation progress was observed.
These are functional tests, not an accuracy study or cost measurements.

This integration adds the simulator spec, wrapper, tests, cost recipe and
generated catalog figure. It does not change core/GUI implementation, shared
schemas, published images or the paper's main branch. The development image
is built locally; registry publication and cost calibration remain separate.

The declarative recipe in `cost_profiles/genesnake.json` contains 37 profiles
and 182 scientific size points. It covers both semantic capabilities, all five
network sources, the four observation-noise families, RNA-seq preset extremes,
all five supported intervention schemes, optional control export, logarithmic
sampling and a denser network with altered kinetic/combinatorial parameters.
The actual default configuration (50 genes, 34 observations, three replicates)
is included. Generated-network crosses use 25, 50 and 100 genes; temporal
crosses use 5, 10 and 20 observations per course,
with separate 1/3/5-replicate and 1/3/5-condition profiles. The reused custom
network fixture fixes the gene universe at nine genes and varies observations.
Endpoint crosses vary native replicates. `cells` always means total exported
expression columns, including the optional control, with explicit mappings for
systematic gene-wise intervention panels. The native combined scheme is
measured with one requested co-regulator experiment to avoid a variable number
of available combinations. Every profile requests the declared normalized
extras, including the explicitly truth-derived prior.

The standard executor can materialize the complete plan without measurements:

```sh
python wrappers/simulation_data_tools/scripts/benchmark_costs.py \
  --simulator genesnake --catalog-images --threads 1,2,4 --ram-gb 2,8 \
  --repeats 3 --timeout 1800 --plan-only
```

These six resource strata and three repetitions give 3,276 allocations.
Their summed timeout cap is 5,896,800 seconds; it is not an expected duration
and excludes setup, validation and any separately authorized retry. Duration
is unknown until calibration. FFLATT graph generation and ODE simulation do
not share the same parallel scaling; additional threads are measured rather
than presumed faster. The recipe is independent of the machine; operational
CPU/RAM caps remain executor options. A measured profile cannot establish
coverage for arbitrary inputs, every kinetic combination or every resource
allocation outside this bounded design.

Reserve independent validation requests before calibration: default-family
40-gene/15-timepoint/two-replicate and 75-gene/15-timepoint/four-replicate
courses; separate two-condition requests; and a 125-gene/25-timepoint request
for explicitly uncalibrated extrapolation. Use each measured resource stratum
and at least three repetitions, never import these observations into the
training cost file, and retain exact image/configuration/output identities.
The predeclared acceptance targets are median absolute relative error <= 30%
for the estimator's typical-time output and >= 90% planning-budget coverage
over the held-out requests; those finite-sample checks are not a universal
prediction-interval guarantee. Numerical failures remain failure evidence,
never fabricated timings or silent replacement seeds. Native branch
constraints and requested-versus-realized dimensions remain explicit.

The user authorized panel design only: calibration and independent predictive
validation have not run, and no `cost.json` is created. The resolved design is
retained with the untracked integration evidence. Local functional validation
and registry publication are separate states; no image is published by this
integration.
