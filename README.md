# Clinical trial patient screening

An evidence-backed screening application for **Synthea patients** and **AACT
clinical trials**. Coordinators select a trial, retrieve candidate patients,
review criterion-level evidence, and export screening results.

The application provides a web workspace, background screening jobs, PostgreSQL
persistence, durable review and correction, and a command-line interface.
Deterministic rules are the default. Narrative model interpretation is optional;
missing or conflicting evidence remains unresolved.

## Start

Use the Linux Pixi environment, such as WSL 2 with Docker Desktop.

```bash
pixi install --locked
cp .env.example .env  # For a new installation; preserve an existing configuration.
docker compose up -d screening-db aact-postgres
pixi run init-db
pixi run start
```

Open http://localhost:8010. Load an AACT dump into the AACT database and import
Synthea FHIR data before starting a screening. Existing prepared application data
has been retained under `data/patients/` and `data/trials/`.

See [Setup and data import](docs/runbooks/local-development.md) for the full
procedure and configuration.

## Commands

| Command | Purpose |
|---|---|
| `pixi run start` | Start the coordinator workspace |
| `pixi run init-db` | Initialize screening and review storage |
| `pixi run import-patients --help` | Import Synthea FHIR bundles or a ZIP export |
| `pixi run import-trial --help` | Import a frozen or reviewed trial snapshot |
| `pixi run screen --help` | Screen a prepared patient against a frozen trial |
| `pixi run worker` | Resume durable review workflows |
| `pixi run evaluate --help` | Evaluate the actual assessment engine |

The installed command is `clinical-screening`; `python -m
clinical_trial_patient_matching` provides the same interface.

## Development

```bash
pixi run check
pixi run test
```

Tests are grouped into `unit/`, `integration/`, and `end_to_end/`. PostgreSQL tests
use `TEST_DATABASE_URL`, which must differ from `DATABASE_URL`.

- [Architecture](docs/architecture/overview.md)
- [Product requirements](docs/workflows/product-requirements.md)
- [Screening workflow](docs/workflows/screening.md)
- [Evaluation workflow](docs/workflows/evaluation.md)

Screening supports coordinator review; it does not authorize enrollment. The
current server binds to localhost and has no production authentication layer.
