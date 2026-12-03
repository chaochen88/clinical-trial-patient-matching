# Clinical-trial-patient-matching

The Class 4 patient profile workflow, run commands, source review, and limitations
are documented in [Patient profiles](docs/new_syllabus/class4_patient_profiles.md).

Class 5 adds [hybrid patient retrieval and reranking](docs/new_syllabus/class5_retrieval.md).

Class 6 adds [criterion assessment and screening reports](docs/new_syllabus/class6_assessment.md).

Class 8 adds [persistent coordinator review, recovery, and Langfuse evaluation](docs/new_syllabus/class8_review.md).

Class 9 adds [patient-separated evaluation, baseline experiments, and error analysis](docs/new_syllabus/class9_evaluation.md).

The local coordinator workspace starts with `pixi run coordinator` and opens at
http://localhost:8010. Select a prepared trial or search PostgreSQL/AACT, select
the Synthea patient collection and candidate limit, then click **Run screening**.
The page shows real background-job progress, criterion evidence, and a CSV download.
Local rules are the default; live LLM interpretation is an explicit option.
Jobs and partial results persist in PostgreSQL, with artifacts in ignored
`data/coordinator/`. MIMIC is not enabled in this workspace.

[MIMIC-IV cohort preparation](docs/new_syllabus/mimic_bigquery_cohort.md) covers
bounded BigQuery exports and local conversion into patient profiles and search documents.

A robust, reproducible development environment built inside **Windows Subsystem for Linux (WSL)** utilizing **Pixi** for cross-platform package management and **Docker** for containerization.

## 🛠 Prerequisites

Ensure you have the following installed on your host system:
*   [Windows Subsystem for Linux (WSL 2)](https://microsoft.com) - Running **Ubuntu**.
*   [Docker Desktop](https://docker.com) - With WSL 2 backend integration enabled.
*   [Pixi](https://pixi.sh) - Installed natively inside Ubuntu.

## 🚀 Getting Started

### 1. Project Initialization
Initialize your development environment using Pixi:
```bash
pixi init
```

### 2. Adding Dependencies
Add required Python or system packages directly from the `conda-forge` registry:
```bash
pixi add python numpy pandas
```

### 3. Running the Application
Execute your scripts in an isolated, locked environment context:
```bash
pixi run python main.py
```

## 🐋 Docker Integration

Build and run your containerized pipeline seamlessly using the integrated backend:
```bash
# Build the Docker image
docker build -t my-app .

# Run the container
docker run -it --rm my-app
```

