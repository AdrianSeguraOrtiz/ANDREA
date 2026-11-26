# SynTReN Integration Decisions

Phase 3 status: executable wrapper, Dockerfile, catalog SimulatorSpec, smoke-test matrix, generate-data execution and infer-network preflight handoff are validated. The active spec is `andrea/catalog_simulation_data_tools/simulators/syntren/simulatorspec.json`.

## Evidence Reviewed

- `papers/1471-2105-7-43.txt`: SynTReN generates synthetic transcriptional regulatory networks and corresponding microarray-like expression datasets from source-network topology, nonlinear regulatory functions, external conditions and noise.
- `repo/syntren1.2release/doc/RELEASE NOTES.txt`: version 1.2 dated 2007-06-08; expression output is genes by conditions; `_unnormalized_dataset.txt` is preferred; CLI supports user external-input files and concentration-series experiments.
- `repo/syntren1.2release/doc/additional documentation.html`: documents `NetworkGeneratorCLI`, `IniSettings`, generated filenames and sample ini files.
- `repo/syntren1.2release/data/samples/*.ini`: documents task switches, source SIF, externals file, noise and sampling controls.
- `repo/syntren1.2release/data/samples/externalsFile.txt`: predefined external input table with `Regulators` plus one column per experiment/condition.
- `repo/syntren1.2release/data/sourceNetworks/*.sif`: native source topology format uses regulator, interaction token and target.
- `repo/syntren1.2release/LICENSE-AGREEMENT.TXT`: academic-use license; non-academic use requires contacting authors.
- Local jar inspection: `SynTReN.jar` contains `NetworkGeneratorCLI` and `IniSettings`.
- Official paper supplement `https://static-content.springer.com/esm/art%3A10.1186%2F1471-2105-7-43/MediaObjects/12859_2005_782_MOESM3_ESM.zip`: public but its `SynTReN.jar` lacks the CLI class.
- Archived official site `https://web.archive.org/web/20191023060930/http://bioinformatics.intec.ugent.be/kmarchal/SynTReN/index.html`: lists version 1.2 and `syntren1.2release.zip`; the ZIP itself was not retrievable from Wayback.
- Softpedia page `https://www.softpedia.com/get/Science-CAD/SynTReN.shtml`: independently lists filename `syntren1.2release.zip` and Java requirement, but is not treated as an official install source.
- Runtime probes: OpenJDK 17 fails with bundled XStream 1.2.1; OpenJDK 8 plus XStream 1.4.7, xmlpull 1.1.3.1 and xpp3_min 1.1.4c executes the SynTReN 1.2 CLI successfully.

## Installation And Version

- Chosen Docker route: recover the exact release from a pinned, previously published ANDREA image and verify `SynTReN.jar` checksum (see scientific audit below).
- Rationale: no live official package, public repository, tag or commit could be found. The official supplement is public but does not contain the headless CLI needed by ANDREA.
- Runtime dependency patch: the container uses OpenJDK 8 and places XStream 1.4.7 plus xmlpull/xpp3 ahead of the bundled XStream 1.2.1 on classpath. This is a compatibility fix for XML deserialization; the simulator execution remains SynTReN's public Java CLI/API.
- Checksums:
  - SynTReN local jar: `1830a5d10c909b135040181b22470aac84ffb6f1ffc085f91089c92f728b8f5a`.
  - XStream 1.4.7: `7f8039c0ee7284f9c2a9554b5e2bc20bf26b74b37f690633a75ff1993136f364`.
  - xmlpull 1.1.3.1: `34e08ee62116071cbb69c0ed70d15a7a5b208d62798c59f2120bb8929324cb63`.
  - xpp3_min 1.1.4c: `bfc90e9e32d0eab1f397fb974b5f150a815188382ac41f372a7149d5bc178008`.
- Docker image: `adriansegura99/simulator_syntren:1.0.0`.

## Public Inputs

- `syntren_source_network_sif`: required when `source_network.preset=custom_sif`. This is SynTReN's three-token SIF format, not the generic ANDREA signed regulatory TSV.
- `syntren_externals_table`: required when `external_inputs.fixed_source=custom_table`. This is the upstream externals file used with `externalInputValues=FROM_EXTERNALS_FILE`.

Not exposed:

- Pre-generated GeneNetwork XML. Although SynTReN can separate network generation and expression generation, XML is an internal native artifact for the current wrapper and is not a stable ANDREA input contract yet.
- GUI execution.

## Claimed Capabilities

### Bulk Observational Samples

- Axes: `measurement=rna_expression`, `resolution=bulk`, `column_kind=samples`, `experimental_design=observational`.
- Truth requirements: `global`.
- Upstream switches: `createGeneNetwork=true`, `generateExpressionData=true`, `externalInputValues=RANDOMIZED`, `fixedExternals=false`.
- Scenario binding: `external_inputs.mode=randomized`.
- Public truth:
  - `global`: native topology exported from generated GeneNetwork XML through `GeneNetwork.toSIF()`.
  - `group`: unavailable.
  - `column`: unavailable.
- Extras: `enrichment_background`, `prior_grn`, `tf_list`.

### Bulk Perturbational External-Input Conditions

- Axes: `measurement=rna_expression`, `resolution=bulk`, `column_kind=perturbations`, `experimental_design=perturbational`.
- Truth requirements: `global`.
- Upstream switches: `createGeneNetwork=true`, `selectSubnetwork=false`, `fixedExternals=true`, `generateExpressionData=true`, `externalInputValues=FROM_EXTERNALS_FILE`.
- Scenario bindings: `external_inputs.mode=from_file`, `subnetwork.enabled=false`.
- Public truth:
  - `global`: native topology exported from generated GeneNetwork XML through `GeneNetwork.toSIF()`.
  - `group`: unavailable.
  - `column`: unavailable.
- Extras: `column_descriptors`, `interventions`, `enrichment_background`, `prior_grn`, `tf_list`.

## Truth Context Audit

- `global`: native topological truth. The wrapper exports the generated GeneNetwork XML to SIF with a small Java helper that calls SynTReN's `GeneNetwork.fromXMLFile()` and `GeneNetwork.toSIF()`, then writes `truth/networks.csv` with `context=global`, `evidence=simulated_truth`, `score=1.0`.
- `group`: unavailable. SynTReN does not emit group-specific GRNs.
- `column`: unavailable. External conditions alter expression values but do not rewire the regulatory network per expression column.

Score/sign semantics:

- SynTReN's generated SIF export writes generated edges with token `un` in the verified route.
- Public truth therefore uses `sign=?` for SynTReN edges. Internal activation/repression choices influence expression generation but are not exposed as a stable signed GRN artifact by the public API route.
- `prior_grn.tsv` is topological and uses positive `score=1.0` for exported non-self edges.

## Parameter Surface

Exposed serializable parameters:

- `source_network.preset`: bundled source SIF or `custom_sif`.
- `subnetwork.enabled`, `subnetwork.method`, `subnetwork.num_nodes`, `subnetwork.num_background_nodes`.
- `interactions.use_edge_types_from_sif`, `interactions.percent_activators`, `interactions.interaction_category`, `interactions.higher_order_probability`.
- `external_inputs.mode`: scenario-controlled.
- `external_inputs.fixed_source`: bundled concentration-series table or custom externals table.
- `external_inputs.num_externals`, `external_inputs.num_correlated_externals`, `external_inputs.correlation_noise`.
- `sampling.burn_in`, `sampling.num_experiments`, `sampling.samples_per_experiment`.
- `noise.biological`, `noise.input`, `noise.experimental`.
- `expression_variant`: `unnormalized` or `max_expr_1`.

Intentionally wrapper-owned:

- `randomSeed`: mapped from ANDREA run seed.
- `outputdir`, `GeneNetworkXMLFile`, `NetworkSIFFile`, `externalsFile`: resolved under `/work`.
- `createGeneNetwork`, `generateExpressionData`, `fixedExternals`: derived from selected capability and wrapper contract.
- Thread controls: upstream exposes none.

## Output Normalization

Wrapper writes directly under `/work/out/`:

- `expression.tsv`: SynTReN genes by conditions matrix normalized to ANDREA TSV.
- `truth/networks.csv`: global topological truth with `sign=?`.
- `truth/gene_universe.txt`: exact expression genes.
- Required extra: `extras/tf_list.txt`.
- Optional extras:
  - `extras/enrichment_background.txt`
  - `extras/prior_grn.tsv`
  - `extras/column_descriptors.tsv` for perturbational runs
  - `extras/interventions.tsv` for perturbational runs
- `native/`: requested native-facing files: raw datasets, generated SIF/XML, resolved externals table and resolved ini.
- `provenance/raw/`: request snapshot, resolved params, resolved ini, input copies, raw SynTReN output, exported SIF, command logs, Java/session info and checksums.
- `simulator-output-manifest.json`.

ID rules:

- Gene IDs match across expression, truth, gene universe, prior GRN, TF list and enrichment background.
- Perturbation column IDs match across expression and perturbation design.
- Interventions use regulator IDs only when the regulator is present in the expression gene universe.

## Runtime Resources

- Threading support: `supported=false`, `default_threads=1`, `max_threads=1`.
- Evidence: reviewed ini/CLI docs expose no thread or worker control.
- ANDREA mapping: run with `runtime_resources.threads=1`; wrapper rejects other values.

## Capabilities Not Claimed

- Single-cell, spatial, pseudo-bulk, trajectory and differentiation: not supported by reviewed SynTReN outputs.
- Bulk time-series: not claimed; concentration series are external-input perturbational conditions, not temporal measurements with timepoint metadata.
- Group/column truth: not claimed because SynTReN has one fixed generated TRN per run.
- Signed GRN truth: not claimed because the verified public export path preserves topology but not stable signed edge labels.
- XML input: deferred until it is useful as a stable public input, not just an internal native artifact.

## Smoke-Test Matrix

Implemented smoke configs:

1. `syntren_bulk_observational_global.json`
   - Bundled E. coli source network, randomized externals.
   - Proves observational capability, global truth, `enrichment_background`, `prior_grn`, `tf_list`, and all native output IDs.
2. `syntren_bulk_perturbational_global.json`
   - Bundled E. coli source network and bundled externals table.
   - Proves perturbational capability, `column_descriptors`, `interventions`, global truth and native outputs.
3. `syntren_custom_inputs_perturbational_global.json`
   - Mounted `syntren_source_network_sif` and `syntren_externals_table`.
   - Proves both conditional input specs and public ID consistency.

Negative behavior implemented in wrapper:

- Rejects `runtime_resources.threads != 1`.
- Rejects scenario-controlled `external_inputs.mode` mismatches.
- Rejects perturbational runs with `subnetwork.enabled=true`.
- Rejects missing `syntren_source_network_sif` or `syntren_externals_table` when their params require them.

## Validation

- `python -m py_compile wrappers/simulation_data_tools/simulators/syntren/run_simulator.py`: passed.
- `make validate-simulatorspecs ARGS="--simulator syntren"`: passed.
- `make validate-simulator-smoketest-configs ARGS="--simulator syntren"`: passed.
- `make validate-simulation-input-specs`: passed for all 11 simulation input specs.
- `docker build -f wrappers/simulation_data_tools/simulators/syntren/Dockerfile -t adriansegura99/simulator_syntren:1.0.0 .`: passed.
- `make run-simulator-smoketests ARGS="--simulator syntren --skip-build"`: passed.
- `make verify-simulator SIMULATOR=syntren`: passed; rebuilds the image and runs the full SynTReN smoke matrix.
- `.venv/bin/python -m pytest tests/wrappers/simulation_data_tools/test_generate_data_schemas.py tests/wrappers/simulation_data_tools/test_simulatorspecs.py tests/wrappers/simulation_data_tools/test_input_specs.py tests/core/commands/generate_data/test_semantic_model.py tests/core/commands/generate_data/test_bootstrap.py tests/core/commands/generate_data/test_generate_data.py tests/cli/test_generate_data_cli.py tests/gui/test_generate_data_server.py -q`: 109 passed.
- `andrea generate-data execute` with bulk observational SynTReN generated `/tmp/andrea_syntren_phase3/benchmarks/syntren_phase3_observational_20260623T151258Z`.
- `andrea generate-data execute` with bulk perturbational SynTReN generated `/tmp/andrea_syntren_phase3/benchmarks/syntren_phase3_perturbational_20260623T151302Z`.
- `andrea infer-network preflight --dataset-manifest <generated dataset-manifest.json> --tools-params <genie3 tools params>`: passed for both generated SynTReN dataset manifests with `genie3__01` selected and no run issues.

## Scientific audit, 2026-09-29

Sources: [primary paper](https://doi.org/10.1186/1471-2105-7-43),
[archived official distribution page](https://web.archive.org/web/20191023060930/http://bioinformatics.intec.ugent.be/kmarchal/SynTReN/index.html),
and the installed 1.2 `doc/RELEASE NOTES.txt`, `doc/additional documentation.html`,
`data/samples/*.ini` and `LICENSE-AGREEMENT.TXT`. Source archive limitations are
retained above; the public paper supplement is not silently substituted for 1.2.

The Dockerfile previously depended on an absent, unversioned `repo/` directory.
It now recovers `/opt/syntren` from the already published immutable image
`adriansegura99/simulator_syntren@sha256:a9306fefe4d0f5a9c8cf619aa825fe55362574f6b3edb4e6c481745f266048f4`
via a build stage. The registry manifest was retrieved on 2026-09-29. The native
academic-use license is preserved and the JAR SHA-256 remains verified. This is
portable reconstruction from an archived binary distribution, **not** a clean
upstream source build or a change of license to ANDREA's MIT license. The build
still depends on availability of that published image until an upstream 1.2
archive is restored.

The native matrix is genes by conditions. Randomized externals support the
observational capability; predefined continuous external inputs support the
perturbational capability. A concentration series is not time-series sampling.
Public truth is the same global topology for all columns; the verified SIF route
usually exports unsigned `un` tokens. The parser preserves actual `ac`/`re`
tokens if present but never invents signs for `un`. Perturbation metadata uses
the first external-input column as baseline; reported dose is absolute delta,
not a calibrated biological intervention. Source-gene TF lists and prior networks
are truth-derived oracle inputs. `randomSeed` controls the native RNG and, from
wrapper image 1.1.1, the auxiliary maximum-expression RNG through the ANDREA
launcher. No bounded threading or context-specific regulatory rewiring is claimed.

### Executed validation for the audited wrapper

On 2026-09-29 the repository Dockerfile built
`adriansegura99/simulator_syntren:1.1.0` successfully (local image
`sha256:96599313e251c97ff57678d2adb0ff4ad851e633b98e0f6b215c810a10e1be59`). The wrapper SHA-256 inside
that image matched the current repository file. All **3/3** simulator smoke
configurations passed on this final image, using the repository smoke runner
with at most 2 CPU threads, 8 GiB RAM and a 300-second timeout per fixture.
These checks cover executable contracts and fixture outputs; they do not
calibrate costs or independently validate biological realism.

### Seed control correction (2026-10-19, image 1.1.1)

The SynTReN 1.2 method `GeneNetwork.setRandomMaxExpressionValues` accepts a
seeded `RandomEngine` but ignores it: it constructs an unseeded Commons Math
`RandomDataImpl` and draws `nextExponential(5000.0)` for every node. Three
same-seed runs had identical native XML except for these maximum-expression
values, causing large differences in the public expression matrix.

`SyntrenSeededCLI.java` uses the original generation API, reloads the generated
model, and replaces only these auxiliary draws using `RandomDataImpl.reSeed`
with the requested run seed. It then invokes the original expression simulation
API. The exponential distribution, mean 5000, topology, kinetics, node order and
serialized native RNG states are preserved. The auxiliary stream is independent
of the topology/kinetics stream. Supplied XML models are not altered when native
network creation is disabled. The upstream JAR and its license are unchanged.

The real-container regression test covers observational, built-in perturbational
and custom-input perturbational modes. For each mode it checks three same-seed
runs for exact scientific output identity, a different seed for changed expression,
and the original image for model identity after excluding maximum-expression
values. All three cases passed (15 container runs). Image 1.1.0 measurements and
scientific references must be regenerated for 1.1.1; they are not relabelled.
The legacy 30-node observational cost recipes also now declare the actual 35
output genes, including five background nodes, without changing their inputs.

### Cost applicability after unified column metadata

The historical cost measurements describe the wrapper and output contract before intervention annotations were consolidated into `column_descriptors.tsv`. Their original bytes and provenance are archived outside the active catalog. They are not a calibration of the current wrapper; a future recalibration is required before publishing a current cost model. No calibration is launched by this contract update.

## Osaka image isolation (1.2.0)

The active wrapper uses `adriansegura99/simulator_syntren:1.2.0`. This image contains the unified column-metadata output contract: temporal or intervention annotations are emitted through `column_descriptors.tsv` instead of the former separate metadata extras. The upstream simulator and dependency versions are unchanged.

The published `1.1.1` image belongs to the `main`/paper release and must remain unchanged in the registry and in the local Docker cache. Historical validation records above retain their original image identities. The active version has no current cost model; prior measurements are not relabelled.
