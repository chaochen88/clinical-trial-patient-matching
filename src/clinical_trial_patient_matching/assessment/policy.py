"""Predicate-to-screening translation for current assessment-format results.

`met` means the literal predicate is true, including for exclusions. Historical
formats with other semantics must be migrated explicitly before using this API.
Verification is separate: a decisive narrative result still needs review.
"""

POLICY_VERSION = "predicate-screening-v1"


def screening_outcome(result):
    """Return criterion satisfaction, without treating unknowns as clearance."""
    if result["processing_status"] != "complete":
        return "unknown"
    status, kind = result["status"], result["criterion_type"]
    if kind not in {"inclusion", "exclusion"}:
        raise ValueError("Unknown criterion type")
    if status in {"met", "not_met"}:
        passed = status == ("not_met" if kind == "exclusion" else "met")
        return "pass" if passed else "fail"
    if status not in {"unknown", "not_applicable"}:
        raise ValueError("Unknown predicate status")
    return status
