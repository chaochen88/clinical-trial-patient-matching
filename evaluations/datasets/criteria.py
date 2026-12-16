"""Leakage-safe TrialGPT preparation and full-denominator evaluation metrics."""

import hashlib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from clinical_trial_patient_matching.domain.identity import digest

REVISION = "1cfcafde94a1560a33b4addc1638664fe28fc059"
LABELS = ("met", "not_met", "unknown", "not_applicable")
FAILURE = "processing_failure"
INPUT_FIELDS = (
    "annotation_id",
    "patient_id",
    "note",
    "trial_id",
    "criterion_type",
    "criterion_text",
)


class InvalidCase(ValueError):
    """A frozen evaluation row has no usable criterion text."""


def validate_input(case):
    if set(case) != set(INPUT_FIELDS):
        raise ValueError("Only the approved evaluation input fields are allowed")
    if case["criterion_type"] not in {"inclusion", "exclusion"}:
        raise ValueError("Unknown criterion type")
    if (
        not isinstance(case["criterion_text"], str)
        or not case["criterion_text"].strip()
    ):
        raise InvalidCase("The source row has no criterion text")
    sentences(case["note"])


def map_label(kind, label):
    if kind not in {"inclusion", "exclusion"}:
        raise ValueError("Unknown criterion type")
    if label == "not enough information":
        return "unknown"
    if label == "not applicable":
        return "not_applicable"
    mapping = {
        ("inclusion", "included"): "met",
        ("inclusion", "not included"): "not_met",
        ("exclusion", "excluded"): "met",
        ("exclusion", "not excluded"): "not_met",
    }
    if (kind, label) not in mapping:
        raise ValueError("Label does not match criterion polarity")
    return mapping[kind, label]


def sentence_ids(value):
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, list) or any(type(i) is not int or i < 0 for i in value):
        raise ValueError("Sentence references must be nonnegative integer IDs")
    return sorted(set(value))


def sentences(note):
    matches = list(re.finditer(r"(?m)^\s*(\d+)\.\s+", note))
    if not matches:
        raise ValueError("Note has no original sentence numbering")
    result = {}
    for index, match in enumerate(matches):
        key = int(match[1])
        if key in result:
            raise ValueError("Duplicate note sentence ID")
        end = matches[index + 1].start() if index + 1 < len(matches) else len(note)
        result[key] = note[match.end() : end].strip()
    return result


def prepare_rows(rows, seed=42):
    """Group identical notes together, force teaching patients to development."""
    inputs, gold, by_patient, legacy = [], [], defaultdict(list), defaultdict(set)
    seen = set()
    note_patients = defaultdict(set)
    for row in rows:
        identifier = row["annotation_id"]
        if identifier in seen:
            raise ValueError("Duplicate annotation ID")
        seen.add(identifier)
        item = {key: row[key] for key in INPUT_FIELDS}
        text = sentences(item["note"])
        refs = sentence_ids(row["expert_sentences"])
        if not set(refs) <= text.keys():
            raise ValueError("Reference sentence does not exist in the original note")
        inputs.append(item)
        gold.append(
            {
                "annotation_id": identifier,
                "status": map_label(row["criterion_type"], row["expert_eligibility"]),
                "released_label": row["expert_eligibility"],
                "sentences": refs,
            }
        )
        patient = row["patient_id"]
        by_patient[patient].append(identifier)
        legacy[patient].add(bool(row["training"]))
        note_patients[digest(" ".join(item["note"].split()))].add(patient)
    parent = {patient: patient for patient in by_patient}

    def find(patient):
        while parent[patient] != patient:
            patient = parent[patient]
        return patient

    for group in note_patients.values():
        ordered = sorted(group)
        for patient in ordered[1:]:
            parent[find(patient)] = find(ordered[0])
    groups = defaultdict(list)
    for patient in sorted(by_patient):
        groups[find(patient)].append(patient)
    teaching = {"sigir-20141", "trec-202129"}
    forced = [g for g in groups.values() if teaching.intersection(g)]
    remaining = [g for g in groups.values() if not teaching.intersection(g)]
    random.Random(seed).shuffle(remaining)
    heldout = max(1, round(len(groups) * 0.2))
    if len(remaining) < heldout * 2:
        raise ValueError("Too few independent patient groups for three splits")
    assignments = {
        "test": remaining[:heldout],
        "validation": remaining[heldout : heldout * 2],
        "development": forced + remaining[heldout * 2 :],
    }
    splits = {
        name: sorted(p for group in groups for p in group)
        for name, groups in assignments.items()
    }
    patient_split = {p: name for name, patients in splits.items() for p in patients}
    gold_by_id = {r["annotation_id"]: r for r in gold}
    counts, trials = {}, {}
    for name in splits:
        chosen = [i for i in inputs if patient_split[i["patient_id"]] == name]
        counts[name] = {
            "patients": len(splits[name]),
            "rows": len(chosen),
            "labels": dict(
                Counter(gold_by_id[i["annotation_id"]]["status"] for i in chosen)
            ),
            "criterion_types": dict(Counter(i["criterion_type"] for i in chosen)),
        }
        trials[name] = {i["trial_id"] for i in chosen}
    overlap = {
        f"{a}/{b}": sorted(trials[a] & trials[b])
        for a, b in (
            ("development", "validation"),
            ("development", "test"),
            ("validation", "test"),
        )
    }
    audit = {
        "seed": seed,
        "counts": counts,
        "trial_overlap": overlap,
        "training_flag_overlapping_patients": sorted(
            p for p, values in legacy.items() if len(values) > 1
        ),
        "identical_note_patient_groups": [
            sorted(g) for g in note_patients.values() if len(g) > 1
        ],
        "teaching_patients_forced_to_development": sorted(teaching & set(by_patient)),
        "input_hash": digest(inputs),
        "reference_hash": digest(gold),
        "invalid_criterion_annotation_ids": [
            i["annotation_id"]
            for i in inputs
            if not isinstance(i["criterion_text"], str)
            or not i["criterion_text"].strip()
        ],
    }
    return inputs, gold, splits, audit


def prepare_release(source_root, destination):
    import duckdb

    source_root, destination = Path(source_root), Path(destination)
    if not (source_root / "source.json").exists():
        import urllib.request

        source_root = destination.parent / "source"
        source_root.mkdir(parents=True, exist_ok=True)
        filename = "data/train-00000-of-00001.parquet"
        expected_hash = (
            "14c547184fac9b013cd17441fd028845b40150c76b022e58334f5494077e5234"
        )
        path = source_root / Path(filename).name
        if not path.exists():
            url = (
                "https://huggingface.co/datasets/ncbi/TrialGPT-Criterion-Annotations/"
                f"resolve/{REVISION}/{filename}"
            )
            with urllib.request.urlopen(url, timeout=45) as response:
                path.write_bytes(response.read())
        pinned = {
            "dataset": "ncbi/TrialGPT-Criterion-Annotations",
            "revision": REVISION,
            "files": [filename],
            "sha256": {filename: expected_hash},
        }
        (source_root / "source.json").write_text(json.dumps(pinned, indent=2))
    source = json.loads((source_root / "source.json").read_text())
    if source["revision"] != REVISION:
        raise ValueError("Annotation release differs from the pinned evaluation source")
    rows = []
    for filename in source["files"]:
        path = source_root / Path(filename).name
        if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"][filename]:
            raise ValueError("Annotation source hash mismatch")
        with duckdb.connect() as conn:
            cursor = conn.execute("SELECT * FROM read_parquet(?)", [str(path)])
            columns = [c[0] for c in cursor.description]
            rows.extend(
                dict(zip(columns, row, strict=True)) for row in cursor.fetchall()
            )
    if len(rows) != 1015 or len({r["patient_id"] for r in rows}) != 53:
        raise ValueError("Pinned release has unexpected row or patient count")
    inputs, gold, splits, audit = prepare_rows(rows)
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "inputs.jsonl").write_text(
        "".join(json.dumps(i) + "\n" for i in inputs)
    )
    (destination / "references.jsonl").write_text(
        "".join(json.dumps(i) + "\n" for i in gold)
    )
    (destination / "splits.json").write_text(json.dumps(splits, indent=2))
    manifest = {
        "schema_version": "criterion-evaluation-v1",
        "source": source,
        **audit,
        "policy": (
            "Patient/identical-note separated; no training or answer fields in inputs"
        ),
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def evidence_metrics(predicted, reference):
    pred, gold = set(predicted), set(reference)
    if not gold:
        return {
            "precision": None,
            "recall": None,
            "f1": None,
            "empty_reference": True,
            "predicted_count": len(pred),
        }
    precision = len(pred & gold) / len(pred) if pred else 0.0
    recall = len(pred & gold) / len(gold)
    return {
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall)
        if precision + recall
        else 0.0,
        "empty_reference": False,
        "predicted_count": len(pred),
    }


def score_rows(rows):
    if not rows:
        raise ValueError("Cannot score an empty evaluation")
    matrix = {label: {pred: 0 for pred in (*LABELS, FAILURE)} for label in LABELS}
    per_class = {}
    for row in rows:
        pred = (
            row["prediction"]["status"]
            if row["prediction"]["processing_status"] == "complete"
            else FAILURE
        )
        if pred not in (*LABELS, FAILURE) or row["expected"]["status"] not in LABELS:
            raise ValueError("Unexpected evaluation label")
        matrix[row["expected"]["status"]][pred] += 1
    for label in LABELS:
        tp = matrix[label][label]
        fp = sum(matrix[g][label] for g in LABELS if g != label)
        fn = sum(matrix[label][p] for p in (*LABELS, FAILURE) if p != label)
        per_class[label] = {
            "support": sum(matrix[label].values()),
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0,
        }
    complete = [r for r in rows if r["prediction"]["processing_status"] == "complete"]
    evidence = [
        evidence_metrics(
            r["prediction"].get("sentences", [])
            if r["prediction"]["processing_status"] == "complete"
            else [],
            r["expected"]["sentences"],
        )
        for r in rows
    ]
    nonempty = [e for e in evidence if not e["empty_reference"]]

    def wrong_pass(row):
        pred = row["prediction"]
        good = "met" if row["input"]["criterion_type"] == "inclusion" else "not_met"
        return (
            pred["processing_status"] == "complete"
            and pred["status"] == good
            and row["expected"]["status"] not in {good, "not_applicable"}
        )

    return {
        "rows": len(rows),
        "patients": len({r["input"]["patient_id"] for r in rows}),
        "accuracy": sum(matrix[k][k] for k in LABELS) / len(rows),
        "macro_f1": sum(v["f1"] for v in per_class.values()) / len(LABELS),
        "labels": list(LABELS),
        "zero_division": 0,
        "per_class": per_class,
        "confusion_matrix": matrix,
        "completion_coverage": len(complete) / len(rows),
        "verified_decision_coverage": (
            sum(
                r["prediction"].get("verified", False)
                and r["prediction"]["status"] != "unknown"
                for r in complete
            )
            / len(rows)
            if any("verified" in r["prediction"] for r in rows)
            else None
        ),
        "processing_failures": len(rows) - len(complete),
        "identity_failures": sum(
            r["prediction"].get("error_type") == "IdentityMismatch" for r in rows
        ),
        "invalid_citation_rows": sum(
            not set(r["prediction"].get("sentences", []))
            <= sentences(r["input"]["note"]).keys()
            for r in complete
        ),
        "clinical_entailment_review": "not_measured_by_sentence_overlap",
        "evidence": {
            k: sum(e[k] for e in nonempty) / len(nonempty) if nonempty else None
            for k in ("precision", "recall", "f1")
        },
        "empty_reference_rows": sum(e["empty_reference"] for e in evidence),
        "empty_reference_with_predictions": sum(
            e["empty_reference"] and e["predicted_count"] > 0 for e in evidence
        ),
        "citation_existence_rate": sum(
            r["prediction"].get("citations_exist", False) for r in complete
        )
        / len(complete)
        if complete
        else None,
        "erroneous_inclusion_passes": sum(
            wrong_pass(r) for r in rows if r["input"]["criterion_type"] == "inclusion"
        ),
        "erroneous_exclusion_clearances": sum(
            wrong_pass(r) for r in rows if r["input"]["criterion_type"] == "exclusion"
        ),
        "erroneous_passes_from_unknown": sum(
            wrong_pass(r) and r["expected"]["status"] == "unknown" for r in rows
        ),
        "p50_active_seconds": None
        if any(r["prediction"].get("latency_unavailable") for r in rows)
        else float(
            np.percentile([r["prediction"]["latency_seconds"] for r in rows], 50)
        ),
        "p95_active_seconds": None
        if any(r["prediction"].get("latency_unavailable") for r in rows)
        else float(
            np.percentile([r["prediction"]["latency_seconds"] for r in rows], 95)
        ),
        "input_tokens": sum(r["prediction"].get("input_tokens", 0) for r in rows),
        "output_tokens": sum(r["prediction"].get("output_tokens", 0) for r in rows),
        "tool_attempts": sum(r["prediction"].get("tool_attempts", 0) for r in rows),
        "model_attempts": sum(r["prediction"].get("model_attempts", 0) for r in rows),
        "calls_without_usage": sum(
            r["prediction"].get("calls_without_usage", 0) for r in rows
        ),
        "cost_usd": None,
        "usage_available": not any(
            r["prediction"].get("usage_unavailable") for r in rows
        ),
        "cost_note": "Usage includes returned calls; pricing is not configured",
    }


def bootstrap(systems, replicates=1000, seed=42):
    """Paired patient-cluster resampling; every sampled patient retains all rows."""
    first = next(iter(systems.values()))
    identities = sorted(
        (r["input"]["patient_id"], r["input"]["annotation_id"]) for r in first
    )
    grouped = {}
    for name, rows in systems.items():
        if (
            sorted(
                (r["input"]["patient_id"], r["input"]["annotation_id"]) for r in rows
            )
            != identities
        ):
            raise ValueError("Paired comparisons require identical cases")
        grouped[name] = defaultdict(list)
        for row in rows:
            grouped[name][row["input"]["patient_id"]].append(row)
    patients = sorted(grouped[next(iter(grouped))])
    rng = random.Random(seed)
    samples = {name: {"accuracy": [], "macro_f1": []} for name in grouped}
    for _ in range(replicates):
        drawn = rng.choices(patients, k=len(patients))
        for name, groups in grouped.items():
            result = score_rows([row for patient in drawn for row in groups[patient]])
            for metric in samples[name]:
                samples[name][metric].append(result[metric])
    intervals = {
        name: {
            metric: [float(x) for x in np.percentile(values, [2.5, 97.5])]
            for metric, values in metrics.items()
        }
        for name, metrics in samples.items()
    }
    names = list(systems)
    differences = {}
    for index, a in enumerate(names):
        for b in names[index + 1 :]:
            differences[f"{b} minus {a}"] = {
                metric: [
                    float(x)
                    for x in np.percentile(
                        np.array(samples[b][metric]) - np.array(samples[a][metric]),
                        [2.5, 97.5],
                    )
                ]
                for metric in ("accuracy", "macro_f1")
            }
    return {
        "replicates": replicates,
        "seed": seed,
        "patients": len(patients),
        "method": "paired patient-level percentile bootstrap",
        "intervals": intervals,
        "paired_differences": differences,
    }
