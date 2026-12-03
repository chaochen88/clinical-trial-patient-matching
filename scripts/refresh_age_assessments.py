"""Reassess saved Class 6 age criteria locally; retain original report files."""

import json
from pathlib import Path

from clinical_trial_patient_matching.assessment import (
    Criterion,
    ScreeningReport,
    Trial,
    aggregate,
    assess,
)
from clinical_trial_patient_matching.extraction import digest
from clinical_trial_patient_matching.patients import Profile


def main():
    root = Path("data/class6")
    changed = 0
    counts = {}
    for index_path, field in (
        (root / "manifest.json", "path"),
        (root / "shortlist/index.json", "report"),
    ):
        if not index_path.exists():
            continue
        index = json.loads(index_path.read_text())
        entries = index["reports"] if isinstance(index, dict) else index
        for entry in entries:
            old = ScreeningReport.model_validate_json(Path(entry[field]).read_text())
            if old.configuration.get("age_policy") == "chronological-age-v1":
                continue
            age_result = next(
                (r for r in old.results if r.criterion_id == "metadata-age"), None
            )
            if not age_result or not age_result.rule:
                continue
            candidates = [
                root / f"{entry.get('case', '')}-profile.json",
                Path("data/class5/profiles") / f"{old.patient_id}.json",
            ]
            profile = None
            for path in candidates:
                if path.exists():
                    value = Profile.model_validate_json(path.read_text())
                    if value.profile_version == old.profile_version:
                        profile = value
                        break
            if profile is None or not any(
                f.concept.casefold() == "age" for f in profile.facts
            ):
                continue
            criteria = [
                Criterion(
                    criterion_id=r.criterion_id,
                    criterion_type=r.criterion_type,
                    predicate=r.predicate,
                    rule=r.rule,
                    applicability=r.applicability_rule,
                    reviewed_mapping=bool(r.rule),
                )
                for r in old.results
            ]
            trial = Trial(
                trial_id=old.trial_id,
                trial_version=old.trial_version,
                source_reference=old.trial_source_reference,
                criteria=criteria,
            )
            criterion = next(c for c in criteria if c.criterion_id == "metadata-age")
            updated_age = assess(
                profile, trial, criterion, old.assessment_time, old.time_basis
            )
            results = [
                updated_age if r.criterion_id == "metadata-age" else r
                for r in old.results
            ]
            overall, conflicts, findings = aggregate(trial, profile, results)
            data = old.model_dump(mode="json")
            data.update(
                results=[r.model_dump(mode="json") for r in results],
                overall=overall,
                conflicts=conflicts,
                eligibility_score=None,
                findings=list(dict.fromkeys([*old.findings, *findings])),
                follow_up=[r.follow_up for r in results if r.follow_up],
                report_key=digest([old.report_key, "chronological-age-v1"]),
                configuration={
                    **old.configuration,
                    "age_policy": "chronological-age-v1",
                    "supersedes_report": old.report_key,
                },
            )
            revised = ScreeningReport.model_validate(data)
            destination = root / "age-reassessment" / f"{revised.report_key}.json"
            destination.parent.mkdir(exist_ok=True)
            destination.write_text(revised.model_dump_json(indent=2))
            entry.setdefault("previous_report", entry[field])
            entry[field] = str(destination)
            if "report_key" in entry:
                entry["report_key"] = revised.report_key
            if "overall" in entry:
                entry["overall"] = revised.overall
            changed += 1
            counts[updated_age.status] = counts.get(updated_age.status, 0) + 1
        if isinstance(index, dict):
            index["age_policy"] = "chronological-age-v1"
            index["manifest_version"] = digest(entries)
        index_path.write_text(json.dumps(index, indent=2))
    print(json.dumps({"reassessed_reports": changed, "age_results": counts}))


if __name__ == "__main__":
    main()
