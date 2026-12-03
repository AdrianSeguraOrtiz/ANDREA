# Installation

ANDREA is distributed as a Python package and executes simulator/inference
wrappers through Docker when a workflow needs to run external tools.

## Requirements

- Python 3.11, 3.12 or 3.13 (`>=3.11,<3.14`)
- Linux on x86-64 (`linux/amd64`) for the published catalog images
- Docker CLI and access to a running Docker daemon for `generate-data` and
  `infer-network` executions

The CLI can inspect reports and validate many schemas without Docker, but
running wrappers requires a working Docker installation.

## PyPI Installation

Install the latest published version:

```sh
python -m pip install --upgrade ANDREA
andrea --help
```

These guides describe 0.2.0. To install this release specifically, or upgrade
from 0.1.0, use the following command once 0.2.0 is available on PyPI:

```sh
python -m pip install --upgrade "ANDREA==0.2.0"
andrea --version
```

The fixed source tag provides an alternative to PyPI installation:

```sh
python -m pip install "ANDREA @ git+https://github.com/AdrianSeguraOrtiz/ANDREA.git@v0.2.0"
andrea --version
```

## Development Installation

```sh
git clone https://github.com/AdrianSeguraOrtiz/ANDREA.git
cd ANDREA
python -m pip install -e ".[dev]"
andrea --help
```

When working inside the repository, the equivalent Makefile shortcut is:

```sh
make install-dev-deps
```

## Docker Images

Wrapper Docker images are not bundled in the wheel. Catalog specs record the
image expected for each simulator or inference tool. ANDREA uses that image
when it is already present locally and pulls it when missing. Images are not
automatically rebuilt or refreshed when a tag already exists locally.

The 0.2.0 catalog contains 24 inference tools and eight simulators, each with a
`cost.json` profile. The published images target `linux/amd64`; their exact
references and digests are recorded in the
[0.2.0 image lock](releases/0.2.0-images.json). Building images from `wrappers/`
is a developer operation, separate from normal package execution.

## Verifying An Installation

```sh
andrea --help
andrea generate-data --help
andrea infer-network --help
andrea evaluate-inference --help
andrea compare-networks --help
```

Developer validation and release checks are documented in
[development.md](development.md) and [release.md](release.md).
