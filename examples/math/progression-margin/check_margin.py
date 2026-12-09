"""Check the exact arithmetic used in the finite progression comparison."""
import json
from fractions import Fraction
from math import isqrt


def verify_margin() -> dict[str, str | int]:
    lower = 10**10
    upper = 10**12
    step = 10**4
    min_totient = 2
    # Bennett–Martin–O'Bryant–Rechnitzer, Theorem 1.9.
    psi_error = Fraction(349, 200)

    # For every s in the interval, r <= s + step <= 4s; hence sqrt(r) <= 2sqrt(s).
    assert lower + step <= 4 * lower
    # For q >= 3 the classes 1 and q - 1 are distinct and coprime to q.
    translation_per_sqrt = Fraction(step, min_totient * isqrt(lower))
    coefficient = 2 * psi_error + translation_per_sqrt
    assert coefficient < 4

    # The generic Theorem 1.1 bound alone cannot prove the target at s = r = upper.
    # e^3 > 10 by four terms of its exponential series; log(upper) < 36.
    assert 1 + 3 + Fraction(3**2, 2) + Fraction(3**3, 6) > 10
    assert Fraction(upper, 840 * 36) > 4 * isqrt(upper) + 36

    return {"s_min": lower, "s_max": upper, "q_min": 3, "q_max": 10**4,
            "psi_coefficient": str(psi_error),
            "left_grid_error_coefficient": str(coefficient),
            "margin_coefficient": str(4 - coefficient),
            "minimum_margin_before_log": int((4 - coefficient) * isqrt(lower))}


if __name__ == "__main__":
    print(json.dumps(verify_margin(), sort_keys=True))
