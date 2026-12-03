# Developer Notes

This page collects repository-maintenance commands that are useful for ANDREA
developers but intentionally kept out of the top-level README.

## Development Setup

```sh
python -m pip install -e ".[dev]"
```

The equivalent Makefile shortcut is `make install-dev-deps`.

Docker is required for wrapper builds, wrapper smoketests and full workflow
executions that launch simulator or inference containers.

## Catalog Validation

Run schema and catalog checks before publishing catalog changes:

```sh
make validate-generation-catalog
make validate-inference-catalog
```

Release checks additionally verify cost-profile provenance against the current
specifications, image references and container build inputs:

```sh
make validate-release-costs
```

This reads the 32 catalog cost files without launching containers. Integration
procedures are documented in the
[inference-tool playbook](../wrappers/inference_tools/TOOL_INTEGRATION_PLAYBOOK.md)
and [simulator playbook](../wrappers/simulation_data_tools/SIMULATOR_INTEGRATION_PLAYBOOK.md).

Run wrapper smoketests when Docker images are available and the check is not
too expensive for the current change:

```sh
make run-simulator-smoketests
make run-tool-smoketests
```

Wrapper-specific helpers are also available:

```sh
make verify-simulator SIMULATOR="<simulator_id>"
make verify-tool TOOL="<tool_id>"
```

## Documentation Assets

Regenerate README and documentation assets with:

```sh
make render-doc-assets
```

The overview requires Pillow, CairoSVG, the Cairo library and DejaVu Sans fonts.
Install the Python rendering dependencies into the interpreter used by Make:

```sh
python -m pip install Pillow CairoSVG
make render-doc-assets PYTHON=python
```

LaTeX is not required. To regenerate only the overview, use
`make render-doc-assets PYTHON=python ARGS="--overview-only"`. To regenerate only
the catalog figures and page, using the Python standard library, run
`make render-doc-assets ARGS="--catalogs-only"`.

This target renders:

- `docs/assets/andrea_overview.png` and its editable SVG from
  `scripts/doc_assets/build_andrea_overview.py`, with counts read from the catalogs;
- simulator and inference-tool coverage figures from catalog specs;
- `docs/catalogs.md` from catalog metadata, including generated tables.

The generated coverage figures read tracked catalog and input specs. They do
not read `cost.json`, so they can be regenerated while long-running cost
profiling jobs are still in progress.

GUI screenshots under `docs/assets/gui_*.png` are static documentation assets.
Refresh them manually when the local GUIs change substantially.

## Runtime Profiling

Reports can include additive `runtime_profile` entries. Existing outputs can be
summarized without rerunning full benchmarks:

```sh
python scripts/profile_andrea_runtime.py inferred_networks evaluations comparisons
```

Use this to compare before/after runtime behavior when optimizing commands.

## Package Checks

Local package checks are:

```sh
make build-package
make check-package
make smoke-wheel
```

`smoke-wheel` installs the built wheel into a temporary virtual environment and
checks that the `andrea` command starts. Full release steps are documented in
[release.md](release.md).

Export the catalog figures directly from reviewed specs:

```sh
make render-doc-assets ARGS="--catalogs-only --output-dir release-logs/catalog-figures"
```

This writes SVG and PDF figures plus a SHA-256 manifest of the specs, input
contracts and rendering sources. Inference
grouping comes from `ToolSpec.method_family`; keywords never override it.
Simulator flows are derived from executable data axes and truth-context origins,
including combinations of native and wrapper-derived truth.

Keep local experiment outputs in ignored workspaces or outside the repository.
Only reusable software, catalog assets and general documentation belong in
version control.

Validate seed control in the three seeded neural wrappers after rebuilding
their catalog images:

```sh
python wrappers/inference_tools/scripts/validate_seed_reproducibility.py \
  --results-dir release-logs/seed-regression-new
```

This runs fresh containers with identical and changed seeds, and checks both
one-worker and two-worker execution. DigNet/PLaNet must also preserve their
output when the worker count changes. The small fixtures are regression checks;
representative full-parameter runs and fresh cost calibration remain separate.
