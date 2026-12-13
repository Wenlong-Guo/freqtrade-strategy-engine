import unittest

from fse.admission import training_method
from fse.spec import ValidationError


class TrainingAdmission(unittest.TestCase):
    def test_coverage_before_dispatch(self):
        def decide(n, observed, budget=80, fixed=False):
            return training_method(
                legal_points=n,
                observations={f"{i:064x}": path for i, path in enumerate(observed)},
                fixed_mechanism=fixed,
                enumeration_limit=3,
                hyperopt_minimum=8,
                authorized_epochs=budget,
                required_epochs=80,
            )

        paths = [f"{i:064x}" for i in range(8)]
        self.assertEqual(decide(0, [], fixed=True)["method"], "fixed")
        self.assertEqual(decide(3, [None] * 3)["method"], "inactive")
        self.assertEqual(decide(8, paths[:1])["method"], "pending_evidence")
        self.assertEqual(decide(8, paths, 79)["method"], "pending_budget")
        self.assertEqual(decide(8, paths)["method"], "hyperopt")
        self.assertEqual(decide(8, paths[:4] * 2)["method"], "screen")
        result = decide(8, paths[:3] * 2 + [None, None])
        self.assertEqual(
            (result["method"], result["duplicates"], result["inactive"]),
            ("enumerate", 3, 2),
        )
        for invalid in ((8, ["invalid"]), (True, []), (0, []), (1, paths)):
            with self.assertRaises(ValidationError):
                decide(*invalid)
