# ANDREA

**Automated Network Discovery, Reproducible Evaluation and Analysis**

ANDREA is a catalog-driven platform for generating benchmark expression
datasets, running gene regulatory network (GRN) inference tools, evaluating
inferred networks against reference truth and comparing networks across tools,
contexts and runs. It exposes the same workflows through a command-line
interface and local browser GUIs, while keeping public artifacts as plain JSON,
CSV, SQLite and ZIP files.

<p align="center">
  <img src="https://raw.githubusercontent.com/AdrianSeguraOrtiz/ANDREA/v0.2.0/docs/assets/andrea_overview.png" alt="ANDREA workflow overview" width="92%">
</p>

## What ANDREA Provides

- A standardized catalog of simulator and inference-tool integrations, with
  compatibility rules, parameter schemas, Docker wrappers and provenance
  metadata.
- Four interoperable workflows:
  `generate-data -> infer-network -> evaluate-inference -> compare-networks`.
- Strict handoff bundles so outputs from one command can be consumed directly
  by the next one.
- Context-aware handling of global, group-level and column-level network
  outputs, including emulated and aggregated execution strategies where
  appropriate.
- Cost-aware planning and execution orchestration for Dockerized simulator and
  inference wrappers.
- Evaluation reports and interactive comparison views for distance maps,
  metric overlays and edge-level differences.
- Support for temporary external Docker inference tools that follow ANDREA's
  standard container contract.

## Installation

Install the latest version published on PyPI:

```sh
python -m pip install ANDREA
```

This README describes ANDREA 0.2.0, which supports Python 3.11, 3.12 and 3.13.
To install this release specifically, or upgrade from 0.1.0, use the following
command once 0.2.0 is available on PyPI:

```sh
python -m pip install --upgrade "ANDREA==0.2.0"
```

Alternatively, install the 0.2.0 source directly from its release tag:

```sh
python -m pip install "ANDREA @ git+https://github.com/AdrianSeguraOrtiz/ANDREA.git@v0.2.0"
```

For a development checkout:

```sh
git clone https://github.com/AdrianSeguraOrtiz/ANDREA.git
cd ANDREA
python -m pip install -e ".[dev]"
```

Docker is required for workflows that execute simulator or inference wrappers.
See [docs/installation.md](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/installation.md) for the full setup notes.

## Quick Start

Inspect the CLI:

```sh
andrea --help
andrea generate-data --help
andrea infer-network --help
andrea evaluate-inference --help
andrea compare-networks --help
```

Open the local GUIs:

```sh
andrea gui generate-data
andrea gui infer-network
andrea gui evaluate-inference
andrea gui compare-networks
```

The GUIs are local browser applications. ZIP bundles are mainly intended for
GUI handoff; CLI and Python users can usually pass report JSON paths directly.

## Workflows

| Command | Purpose | Key outputs |
|---|---|---|
| `generate-data` | Build synthetic benchmark datasets from simulator catalogs. | `expression.tsv`, `truth/networks.csv`, manifests and analysis bundles. |
| `infer-network` | Run catalog or external Docker inference tools against standardized datasets. | Per-run networks, merged normalized networks, graph exports and run reports. |
| `evaluate-inference` | Score inferred networks against simulator or user-provided truth. | Metric tables, pairing tables, `evaluation_report.json` and visual summaries. |
| `compare-networks` | Compare networks across tools, sources, parameters and contexts. | Distance tables, coordinates, `comparison.sqlite`, edge differences and reports. |

See [docs/workflows.md](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/workflows.md) for the workflow contracts and
[docs/gui.md](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/gui.md), [docs/cli.md](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/cli.md) and
[docs/core.md](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/core.md) for GUI, command-line and Python usage.

## Documentation

- [Installation](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/installation.md)
- [Workflow contracts](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/workflows.md)
- [GUI guide](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/gui.md)
- [CLI guide](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/cli.md)
- [Core Python guide](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/core.md)
- [Catalogs and coverage](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/catalogs.md)
- [Release notes and migration](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/changelog.md)
- [External Docker tools](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/external-docker-tools.md)
- [Full documentation index](https://github.com/AdrianSeguraOrtiz/ANDREA/blob/v0.2.0/docs/README.md)
