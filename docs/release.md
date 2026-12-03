# ANDREA release procedure

## 0.2.0 source and publication

The release contains expanded calibration, corrected simulation planning and
resource enforcement, numerical integration fixes, seed-controlled SynTReN and
responsive inference run cards, and evaluation matching by input-content
fingerprint without requiring equal dataset identifiers. Read
[changelog.md](changelog.md) for changes and migration notes. Registry image
identities are frozen in [releases/0.2.0-images.json](releases/0.2.0-images.json).
The Python package version and Docker integration versions are independent.

Version 0.2.0 consolidates all work since 0.1.0, including changes previously
prepared with source version 0.2.1. The release source is identified by `v0.2.0`.
Package-index publication is a separate step; a Git tag does not imply PyPI
availability. Record the exact clean source commit used to build and verify
the release artifacts. The historical
[0.2.1 image lock](releases/0.2.1-images.json) remains unchanged, and the current
0.2.0 lock uses the same verified image identities.

All 32 `cost.json` files pass strict provenance checks and contain 186 profiles:
86 inference profiles and 100 simulator profiles. Coverage follows the declared
compatible configuration and dimension grids; it does not establish prediction
accuracy for arbitrary inputs or hardware. Image tags vary by integration; use
the image lock rather than inferring a container version from the package version.
Do not rebuild an image merely to publish an already validated local image.
Keep the original measurement versions, image IDs and receipt hashes intact.

Source commits/tags, registry images and PyPI publication are separate steps.
Retain the exact checked wheel and source distribution until package-index
publication; avoid rebuilding them between verification and upload.

## Verify a release

Run from the source checkout with development and release dependencies installed:

```sh
make validate-generation-catalog
make validate-inference-catalog
make validate-release-costs
python wrappers/inference_tools/scripts/validate_tool_costs.py \
  --require --require-provenance --require-coverage
make test-all
```

The strict cost validator checks the configured profile matrix, three successful
repetitions per point, resolved parameters, fixture recipes, and measured Docker
build inputs. Documentation and version-only changes do not invalidate a cost
profile. Changing wrappers, method parameters or scientific inputs requires
revalidation and, where affected, new calibration.

Integration checks must also cover actual generation, inference, evaluation
and comparison, including native group/column, emulated and aggregated modes,
and external tools. API tests do not replace browser checks of the four GUIs.
When an unchanged component's earlier evidence is retained, record its source
identity and the scope of that evidence.

For the three seeded integrations, the reusable regression command is:

```sh
python wrappers/inference_tools/scripts/validate_seed_reproducibility.py \
  --results-dir release-logs/seed-regression-new
```

This exercises repeated and changed seeds in fresh containers. Representative
full-parameter runs and cost calibration are separate checks. Identical results
on arbitrary hardware are not guaranteed.

## Images and calibration

Build and smoke-test affected images only when integration sources change.
Publish an already verified image by its intended tag and confirm that a pull by
registry digest returns the same image ID. Preserve its calibration receipts.

Inspect calibration workloads before running them:

```sh
make benchmark-tool-costs ARGS="--catalog-images --plan-only --repeats 3 --threads 1,2,4,8 --ram-gb 8,32 --max-cpu 8 --max-ram-gb 32"
make benchmark-simulator-costs ARGS="--catalog-images --plan-only --repeats 3 --threads 1,2,4,8 --ram-gb 8,32 --max-cpu 8 --max-ram-gb 32"
```

Baseline recipes include small fixtures and fast-training configurations. They
are not evidence for arbitrary sizes or full-training defaults. Baseline and
representative recipes cover independent size and resource axes where supported.
Use the coverage workflow in
[the inference calibration guide](../wrappers/inference_tools/cost_profiles/README.md)
to prepare pinned inputs and resume compatible successful points. Simulator
extensions and native dimension checks are documented in
[the simulator calibration guide](../wrappers/simulation_data_tools/cost_profiles/README.md).

Keep calibration observations separate from independent timing validation.
Unmeasured transfers use `cost_profile_extrapolated` or a fallback, and neither
establishes a runtime upper bound or validated memory prediction.

Regenerate catalog figures after a spec correction:

```sh
make render-doc-assets ARGS="--catalogs-only --output-dir release-logs/catalog-figures"
```

## Build from the final commit

Commit the intended source, tests, specifications, calibration files and generic
documentation. Keep local logs and private materials outside version control.
Build from a clean snapshot of that commit:

```sh
python -m build --outdir dist
python -m twine check dist/*
```

Install both the wheel and source distribution into fresh environments for
Python 3.11, 3.12 and 3.13, outside the checkout. Check dependency consistency,
CLI entry points, all four GUI resources, catalogs and package data. Run the
installed core/CLI/GUI tests and compare packaged files with the frozen source.

Assign `v0.2.0` to the clean commit used for the checked artifacts. Confirm that
the published tag resolves to that commit, and preserve the artifact SHA-256
values, image digests and verification receipts locally.
A version-only promotion must document equivalence to its tested candidate;
it must not relabel historical executions as new-version measurements.

## Package-index publication

Only publish when the intended release artifacts and accompanying materials
are finalized. Set the paths below to the exact wheel and source distribution
that passed verification. Compare their SHA-256 values with the saved receipts
before uploading. Supply credentials through the normal Twine authentication
setup.

```sh
ANDREA_WHEEL="/absolute/path/to/verified/andrea-0.2.0-py3-none-any.whl"
ANDREA_SDIST="/absolute/path/to/verified/andrea-0.2.0.tar.gz"
sha256sum "$ANDREA_WHEEL" "$ANDREA_SDIST"
python -m twine check "$ANDREA_WHEEL" "$ANDREA_SDIST"
```

Upload those two existing files to TestPyPI:

```sh
python -m twine upload --non-interactive --repository-url https://test.pypi.org/legacy/ "$ANDREA_WHEEL" "$ANDREA_SDIST"
```

Check installation from TestPyPI in a clean environment before the final upload:

```sh
make smoke-testpypi PACKAGE_VERSION=0.2.0
python -m twine upload --non-interactive --repository-url https://upload.pypi.org/legacy/ "$ANDREA_WHEEL" "$ANDREA_SDIST"
make smoke-pypi PACKAGE_VERSION=0.2.0
```

Use the direct Twine commands above for publication. The Makefile targets
`publish-testpypi-full` and `publish-pypi-full` rebuild the distributions and
must not be used to upload already verified artifacts. Do not regenerate
profiles or overwrite checked artifacts during publication.
The wheel contains the catalog, schemas, GUIs and orchestration code; Docker
images are distributed separately through their recorded registry digests.
