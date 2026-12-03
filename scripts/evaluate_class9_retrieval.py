"""Re-score frozen trial-to-patient rankings; never reverse patient-to-trial qrels."""

import argparse
import hashlib
import json
import random
from pathlib import Path

import numpy as np

from clinical_trial_patient_matching.retrieval_evaluation import evaluate
from clinical_trial_patient_matching.search_documents import Judgment


def compare(root, output):
    output.mkdir(parents=True, exist_ok=True)
    reports, hashes = {}, {}
    worksheet = []
    for group in ("engineering", "review"):
        source = root / group
        pool_path, judgment_path = source / "pool.json", source / "judgments.jsonl"
        pool = json.loads(pool_path.read_text())
        judgments = [
            Judgment.model_validate_json(line)
            for line in judgment_path.read_text().splitlines()
        ]
        trials = sorted({j.trial_id for j in judgments})
        results = []
        for trial in trials:
            directory = source / (trial if group == "engineering" else f"{trial}-run")
            path = directory / "shortlist.json"
            ranking = json.loads(path.read_text())
            results.append(evaluate(ranking, judgments, pool))
            hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
            if group == "review":
                worksheet.extend(
                    {
                        "trial_id": trial,
                        "patient_id": patient,
                        "label": next(
                            j.label
                            for j in judgments
                            if j.trial_id == trial and j.patient_id == patient
                        ),
                        "reviewer": "pending",
                        "rationale": "",
                        "frozen_query_path": str(source / f"{trial}-query.json"),
                        "source_profile_path": str(
                            root / "profiles" / f"{patient}.json"
                        ),
                    }
                    for patient in sorted(pool)
                )
        for path in (pool_path, judgment_path):
            hashes[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        means, intervals = {}, {}
        rng = random.Random(42)
        for method in ("lexical", "vector", "fused", "shortlist"):
            means[method], intervals[method] = {}, {}
            for metric in ("recall@10", "ndcg@10"):
                values = [
                    r["comparisons"][method][metric]
                    for r in results
                    if r["comparisons"][method][metric] is not None
                ]
                means[method][metric] = sum(values) / len(values) if values else None
                samples = (
                    [
                        sum(rng.choices(values, k=len(values))) / len(values)
                        for _ in range(1000)
                    ]
                    if values
                    else []
                )
                intervals[method][metric] = (
                    [float(v) for v in np.percentile(samples, [2.5, 97.5])]
                    if samples
                    else None
                )
            means[method]["defined_trials"] = sum(
                r["comparisons"][method]["recall@10"] is not None for r in results
            )
        reports[group] = {
            "trials": results,
            "macro_averages": means,
            "trial_bootstrap_95_percent": intervals,
            "reference_status": "authored_synthetic_not_independent_review"
            if group == "engineering"
            else "unresolved_until_independent_pair_review",
        }
    report = {
        "direction": "trial_to_patients",
        "groups": reports,
        "source_sha256": hashes,
        "reranking_performed_now": False,
        "cache_policy": (
            "Re-score exact frozen ranking artifacts; no new model inference"
        ),
        "latency_origin": (
            "Recorded query-stage latency in source artifacts, "
            "not current re-score time"
        ),
        "judgment_scope": "Worth detailed screening, not enrollment eligibility",
        "tie_policy": "Frozen ranking order; original retriever ties use patient ID",
        "trec_sigir_reproduction": (
            "Not run; original patient-to-trials qrels were not reversed"
        ),
    }
    (output / "retrieval.json").write_text(json.dumps(report, indent=2))
    (output / "pair-review.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in worksheet)
    )
    lines = [
        "# Class 9 trial to patients retrieval evaluation",
        "",
        "Frozen rankings were re-scored on their original fixed patient pools.",
        "Synthetic labels are authored fixtures. Real trial/patient labels "
        "remain unresolved; undefined metrics are not zero.",
        "",
        "| Group | Trial | Method | Recall@10 | nDCG@10 | Judgment coverage |",
        "|---|---|---|---|---|---|",
    ]
    for group, values in reports.items():
        for row in values["trials"]:
            for method, metrics in row["comparisons"].items():
                lines.append(
                    f"| {group} | {row['trial_id']} | {method} | "
                    f"{metrics['recall@10']} | {metrics['ndcg@10']} | "
                    f"{metrics['coverage']:.0%} |"
                )
    lines.extend(
        [
            "",
            "Trial-level 1,000-replicate bootstrap intervals "
            "are saved in retrieval.json.",
            "Only three queries exist per group; "
            "uncertainty estimates are correspondingly limited.",
            "Complete the 60 rows in pair-review.jsonl "
            "before claiming real-cohort recall.",
            "TREC/SIGIR patient-to-trial relevance judgments "
            "were not treated as cohort ground truth.",
        ]
    )
    (output / "retrieval.md").write_text("\n".join(lines) + "\n")
    print(
        json.dumps(
            {
                "output": str(output),
                "real_pair_review_rows": len(worksheet),
                "real_pair_coverage": reports["review"]["trials"][0]["comparisons"][
                    "lexical"
                ]["coverage"],
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/class5"))
    parser.add_argument("--output", type=Path, default=Path("data/class9/retrieval"))
    args = parser.parse_args()
    compare(args.root, args.output)


if __name__ == "__main__":
    main()
