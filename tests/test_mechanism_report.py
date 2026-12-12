"""验证帧级矩阵报表的单位和汇总口径。"""

import unittest

from experiments.mechanism.report import table


class MechanismReport(unittest.TestCase):
    def test_on_time_ratio_is_rendered_as_percentage(self):
        matrix = {
            "continuous-1": {
                "records": [
                    {"condition": "default", "metrics": {"frame_on_time_ratio": 0.75}},
                    {"condition": "default", "metrics": {"frame_on_time_ratio": 1.0}},
                ],
            },
        }

        rendered = table("测试", matrix, "default")

        self.assertIn("| continuous-1 | 87.500 |", rendered)


if __name__ == "__main__":
    unittest.main()
