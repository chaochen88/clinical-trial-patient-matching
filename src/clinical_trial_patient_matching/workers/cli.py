"""Application commands; a new worker process can resume any saved run."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from clinical_trial_patient_matching.assessment.engine import Trial
from clinical_trial_patient_matching.infrastructure.environment import (
    load_environment as load_environment,
)
from clinical_trial_patient_matching.infrastructure.review_store import ReviewStore
from clinical_trial_patient_matching.patients.profiles import Profile
from clinical_trial_patient_matching.review.workflow import (
    ReviewSubmission,
    execute_run,
    initial_review_state,
    review_runtime,
)


def main():
    load_environment()
    delegates = {
        "import-patients": "clinical_trial_patient_matching.patients.ingestion",
        "import-trial": "clinical_trial_patient_matching.trials.importer",
        "screen": "clinical_trial_patient_matching.application.batch",
    }
    if len(sys.argv) > 1 and sys.argv[1] in delegates:
        from importlib import import_module

        module = import_module(delegates[sys.argv.pop(1)])
        module.main()
        return
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Initialize screening and review storage")
    for command in delegates:
        commands.add_parser(command, help="Run " + command.replace("-", " "))
    create = commands.add_parser("create")
    create.add_argument("--profile", type=Path, required=True)
    create.add_argument("--trial", type=Path, required=True)
    create.add_argument("--assessment-time", type=datetime.fromisoformat, required=True)
    create.add_argument("--time-basis", choices=("calendar",), default="calendar")
    worker = commands.add_parser("worker")
    worker.add_argument("--run-id")
    worker.add_argument("--langfuse", action="store_true")
    status = commands.add_parser("status")
    status.add_argument("run_id")
    submit = commands.add_parser("submit")
    submit.add_argument("run_id")
    submit.add_argument("--file", type=Path, required=True)
    cancel = commands.add_parser("cancel")
    cancel.add_argument("run_id")
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8010)
    commands.add_parser("export-scores")
    args = parser.parse_args()
    store = ReviewStore()
    if args.command == "init":
        store.setup()
        from clinical_trial_patient_matching.workers.screening_jobs import (
            CoordinatorStore,
        )

        CoordinatorStore(store).setup()
        with review_runtime(store):
            pass
        print("Application tables and PostgreSQL checkpoints initialized.")
    elif args.command == "create":
        profile = Profile.model_validate_json(args.profile.read_text(encoding="utf-8"))
        trial = Trial.model_validate_json(args.trial.read_text(encoding="utf-8"))
        print(
            store.create(
                initial_review_state(
                    profile, trial, args.assessment_time, args.time_basis
                )
            )
        )
    elif args.command == "worker":
        from clinical_trial_patient_matching.infrastructure.observability import (
            ReviewTelemetry,
        )

        telemetry = ReviewTelemetry(store) if args.langfuse else None
        if args.run_id:
            runs = [args.run_id]
        else:
            with store.connection() as conn:
                runs = [
                    r["run_id"]
                    for r in conn.execute(
                        "SELECT run_id FROM screening.runs WHERE status IN ('running'"
                        ",'waiting_review','failed') ORDER BY created_at"
                    ).fetchall()
                ]
        for run_id in runs:
            execute_run(store, run_id, telemetry=telemetry)
            row = store.get(run_id)
            print(
                json.dumps(
                    {
                        "run_id": run_id,
                        "status": row["status"],
                        "report_version": row["report_version"],
                    }
                )
            )
    elif args.command == "status":
        row = store.get(args.run_id)
        row.pop("initial_state")
        print(json.dumps(row, indent=2, default=str))
    elif args.command == "submit":
        submission = ReviewSubmission.model_validate_json(
            args.file.read_text(encoding="utf-8")
        )
        print(json.dumps(store.submit(args.run_id, submission)))
    elif args.command == "cancel":
        store.cancel(args.run_id)
        print("Cancelled; partial work retained.")
    elif args.command == "serve":
        import os
        import threading

        import uvicorn

        from clinical_trial_patient_matching.api.app import create_app
        from clinical_trial_patient_matching.workers.queue_worker import (
            serve as consume,
        )

        if os.getenv("SCREENING_ENV") != "production":
            if args.host != "127.0.0.1":
                parser.error("Public binding requires production access controls")
            threading.Thread(target=consume, args=(store,), daemon=True).start()
        uvicorn.run(create_app(store), host=args.host, port=args.port)
    elif args.command == "export-scores":
        from clinical_trial_patient_matching.infrastructure.observability import (
            ReviewTelemetry,
            export_scores,
        )

        telemetry = ReviewTelemetry(store)
        print(f"Exported {export_scores(store, telemetry.client)} scores")


if __name__ == "__main__":
    main()
