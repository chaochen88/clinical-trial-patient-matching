# Setup and data import

Use WSL 2/Linux, Pixi and Docker with PostgreSQL 16. Commands run from the project
root. The supported application sources are Synthea FHIR R4 and AACT PostgreSQL.

## Environment

```bash
pixi install --locked
cp .env.example .env
```

Copy the example only for a new installation. Preserve existing credentials and
database URLs. Configure:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Application jobs, reports, reviews and checkpoints |
| `TEST_DATABASE_URL` | Separate integration-test database |
| `AACT_DATABASE_URL` | Read-only connection to the AACT trial database |
| `SCREENING_DATA_DIR` | Runtime data directory; defaults to the workspace `data/` |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Optional narrative interpretation |
| `LANGFUSE_*` | Optional synthetic-data tracing |

Relative data paths resolve from the source workspace. Use an absolute data path
for an installed application outside the checkout. Existing local database
values were preserved when their environment keys were renamed.

## Databases

```bash
docker compose up -d screening-db aact-postgres
pixi run init-db
```

The new application database is exposed on localhost:5433 and AACT on
localhost:5432. A fresh application volume also creates `screening_tests`.
Existing volumes are preserved; initialization scripts do not rerun on an
existing PostgreSQL volume. Create a separate test database manually if needed.

AACT requires a loaded `ctgov` schema. Mount a downloaded AACT dump through
`AACT_DUMP_DIR` or the configured compose volume, and restore it into `aact` using
`pg_restore -U postgres -d aact --no-owner /dump/<dump-file>` inside the AACT
container. Do not restore a dump over the application database. The application
queries `ctgov.studies` and `ctgov.eligibilities` with read-only transactions.

## Synthea patient import

```bash
pixi run import-patients /path/to/synthea-fhir.zip   --assessment-time 2021-01-13T23:59:59-05:00   --encoder-revision <40-character-commit>   --reranker-revision <40-character-commit>
```

A JSON bundle, a directory of JSON bundles, or normalized profiles are also
accepted. The assessment cutoff and immutable model revisions are mandatory.
Choose revisions for the configured MiniLM encoder and MS MARCO reranker; both
model snapshots are loaded on the first retrieval. Import itself makes no model
or network calls.

Import publishes a new `data/patients/` collection and refuses to replace an
existing collection. Use a new runtime data directory for a replacement dataset.
Prepared Synthea profiles, index/configuration files and trial snapshots from the
existing workspace have already been retained in the new application paths.
Original data and historical database records have not been deleted.

## Trial snapshots

The main workflow reads AACT directly. For reproducible rule-based screening,
import a reviewed Trial JSON or registry snapshot:

```bash
pixi run import-trial --nct-id NCT03926806
# Or import a reviewed snapshot:
pixi run import-trial /path/to/trial.json
```

A raw registry snapshot produces source-linked unresolved criteria. It does not
silently create reviewed executable rules. Import refuses to overwrite an
existing trial snapshot. Review and version changes explicitly.

## Run and verify

```bash
pixi run start
pixi run check
pixi run test
```

Open http://localhost:8010. Search AACT, choose the candidate limit and start
screening. Deterministic rules work without external credentials. Unsupported
criteria remain unresolved; live interpretation is an explicit option.

`GET /health` checks the HTTP service; `GET /ready` checks application database
connectivity. Screening progress and reports persist in PostgreSQL; per-run
artifacts are under `data/runs/coordinator/`. Resume review jobs with
`pixi run worker`. The web interface inspects screening results; use review
endpoints or CLI commands for versioned correction and acceptance.

`pixi run test-unit`, `test-integration` and `test-end-to-end` run individual test
categories. PostgreSQL tests skip if `TEST_DATABASE_URL` is absent and reject
using the application database as a test database. The server binds to localhost;
hosted authentication and organization-scoped access are not implemented.
