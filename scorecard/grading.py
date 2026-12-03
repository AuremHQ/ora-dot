"""Deterministic-first grading rules (contract v1 §10).

- A deterministic check, when present, is primary and wins over any
  judge score — a favourable judge can never override a failed
  deterministic check (or rescue a passed one).
- A local-model judge is a secondary signal ONLY, and only when Teji
  has spot-checked the judgement (``spot_checked=True``). A judge-only
  grade without a spot-check is refused (ValueError).
- The implementer of a feature can never grade their own feature:
  ``grader_id == implementer_id`` raises PermissionError.
- The judge must never be the model under test: a judge digest equal
  to the outcome's model digest raises ValueError.
"""

JUDGE_PASS_THRESHOLD = 0.5


def grade(task, outcome, *, grader_id, implementer_id, judge=None,
          spot_checked=False):
    """Grade one task outcome.

    Returns ``{"verdict": bool, "primary": "deterministic" | "judge",
    "secondary_only": bool}``. ``verdict`` is True when the task passes.
    """
    if grader_id == implementer_id:
        raise PermissionError(
            "implementers never grade their own feature: "
            f"grader {grader_id!r} == implementer {implementer_id!r}"
        )
    outcome = dict(outcome or {})
    model_digest = outcome.get("model_digest")
    if judge is not None and model_digest:
        judge_digest = judge.get("digest") if isinstance(judge, dict) else None
        if judge_digest and judge_digest == model_digest:
            raise ValueError(
                "judge must not be the model under test: "
                f"judge digest {judge_digest!r} == model digest"
            )

    deterministic = outcome.get("deterministic")
    if deterministic is not None:
        # Deterministic is primary; a judge score cannot override it.
        return {
            "verdict": bool(deterministic),
            "primary": "deterministic",
            "secondary_only": False,
        }

    if judge is not None:
        if not spot_checked:
            raise ValueError(
                "judge-only grade refused: Teji has not spot-checked "
                "this judgement (spot_checked=False)"
            )
        score = outcome.get("judge_score")
        if score is None:
            raise ValueError("judge grade needs a judge_score in the outcome")
        return {
            "verdict": float(score) >= JUDGE_PASS_THRESHOLD,
            "primary": "judge",
            "secondary_only": True,
        }

    raise ValueError(
        "nothing to grade: no deterministic result and no judge supplied"
    )
