# Clinical trial patient screening

An evidence-backed screening application for **Synthea patients** and **AACT
clinical trials**. Coordinators select a trial, retrieve candidate patients,
review criterion-level evidence, and export screening results.

The application provides a web workspace, background screening jobs, PostgreSQL
persistence, durable review and correction, and a command-line interface.
Deterministic rules are the default. Narrative model interpretation is optional;
missing or conflicting evidence remains unresolved.

## Deployment

See the [EC2 runbook](deployment/README.md) for Docker, access controls,
database import, backups, and verification. The local server runs a queue
consumer in the background. Production runs the same consumer separately.
Matching requests join active jobs or reuse completed reports. Select **Run
again** to bypass saved results.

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

## Patient assistant

Use the **Patient assistant** panel to select an imported patient and search their
records, or choose **Ask about patient** in screening results to include that
patient's screening evidence. Record viewing works without an AI key. Enable
**Use AI to select relevant records for a cited summary** using the configured
`ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL`. This may incur provider usage charges.

Try "Show me an EHR summary", "What was their latest HbA1c?", or
"Why was this patient excluded?" when a screening run is selected. Answers use
a bounded selection of imported evidence. The model selects source IDs. Python
formats the recorded values, dates, qualifiers and screening outcomes with links
to the sources. Check those sources for relevance and completeness. Questions
are independent and chat history is never stored or sent to the model.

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
development server is restricted to localhost. Use the production stack for hosted access.
