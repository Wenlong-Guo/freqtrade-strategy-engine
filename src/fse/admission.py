"""Choose a training method from a frozen audit of normalized execution paths."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .spec import DIGEST, ValidationError


def training_method(
    *,
    legal_points: int,
    observations: Mapping[str, str | None],
    fixed_mechanism: bool,
    enumeration_limit: int,
    hyperopt_minimum: int,
    authorized_epochs: int,
    required_epochs: int,
) -> dict[str, Any]:
    """Classify one design. Map each legal parameter digest to a path digest or None.

    A project supplies normalized keys after accounting for disabled conditions,
    lot sizes, position caps and actual orders. An omitted point is unknown.
    An explicit None means an observed point could not trigger. A fixed design
    has no tunable points. This function never grants or consumes a budget.
    """
    counts = (
        legal_points,
        enumeration_limit,
        hyperopt_minimum,
        authorized_epochs,
        required_epochs,
    )
    if (
        any(type(n) is not int or n < 0 for n in counts)
        or type(fixed_mechanism) is not bool
        or not 0 < enumeration_limit < hyperopt_minimum
        or not required_epochs
        or fixed_mechanism != (legal_points == 0)
        or not isinstance(observations, Mapping)
        or len(observations) > legal_points
    ):
        raise ValidationError("Invalid training design or search policy.")
    paths: set[str] = set()
    triggered = 0
    for key, path in observations.items():
        if (
            not isinstance(key, str)
            or not DIGEST.fullmatch(key)
            or (
                path is not None
                and (not isinstance(path, str) or not DIGEST.fullmatch(path))
            )
        ):
            raise ValidationError(
                "Expected SHA-256 parameter and execution identities."
            )
        if path is not None:
            triggered += 1
            paths.add(path)
    unseen = legal_points - len(observations)
    if fixed_mechanism:
        method = "fixed"
    elif len(paths) >= hyperopt_minimum:
        method = (
            "hyperopt" if authorized_epochs >= required_epochs else "pending_budget"
        )
    elif unseen:
        method = "pending_evidence"
    elif not paths:
        method = "inactive"
    elif len(paths) <= enumeration_limit:
        method = "enumerate"
    else:
        method = "screen"
    return {
        "method": method,
        "legal_points": legal_points,
        "unobserved": unseen,
        "effective_points": len(paths),
        "inactive": len(observations) - triggered,
        "duplicates": triggered - len(paths),
    }
