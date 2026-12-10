# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser benchmark's own arithmetic: finding the CPU throttle that stands in for a phone."""
import unittest

from k2c import webbench


class ThrottleTest(unittest.TestCase):
    def test_a_proportional_throttle_is_the_ratio_of_the_scores(self):
        asked = []

        def score(rate):
            asked.append(rate)
            return 3500 / rate

        self.assertEqual(webbench.settle_throttle(score, 3500, 1250), (2.8, 1250.0))
        self.assertEqual(asked, [2.8], "one measurement confirms the first guess")

    def test_a_throttle_that_overshoots_is_corrected_by_what_it_scores(self):
        for target in (1250, 420):
            rate, reached = webbench.settle_throttle(lambda r: 3500 / r ** 1.25, 3500, target)
            self.assertLess(rate, 3500 / target, "less throttle than the plain ratio")
            self.assertAlmostEqual(reached / target, 1.0, delta=0.04)

    def test_a_host_no_faster_than_the_class_is_not_throttled(self):
        def score(rate):
            raise AssertionError("nothing to measure")

        self.assertEqual(webbench.settle_throttle(score, 1000, 1250), (1.0, 1000))

    def test_the_search_ends_even_when_the_scores_jump_about(self):
        scores = iter([900, 1700, 800, 1800, 950, 1600])
        rate, reached = webbench.settle_throttle(lambda r: next(scores), 3500, 1250, rounds=5)
        self.assertGreaterEqual(rate, 1.0)
        self.assertEqual(reached, 950, "the last measurement taken is the one reported")

    def test_the_plain_ratio_is_still_there_for_a_caller_without_a_calibration(self):
        self.assertEqual(webbench.throttle_for(3500, webbench.CLASSES["mid"]), 2.8)
        self.assertEqual(webbench.throttle_for(3500, webbench.CLASSES["desktop"]), 1.0)


if __name__ == "__main__":
    unittest.main()
