import unittest

from agents.maintainer import drift


class DriftTest(unittest.TestCase):
    def test_rename_deep_through_lists(self):
        spec = {"rules": [{"match_url": "articles", "ops": [
            {"op": "rename_key", "from": "published_date", "to": "publishedDate", "deep": True}]}]}
        data = [{"id": 1, "published_date": "x", "versions": [{"published_date": "y"}]}]
        out = drift.apply(spec, "https://api/v2/articles", data)
        self.assertEqual(out, [{"id": 1, "publishedDate": "x", "versions": [{"publishedDate": "y"}]}])
        self.assertEqual(drift.apply(spec, "https://api/v2/other", {"published_date": 1}), {"published_date": 1})

    def test_scale_set_drop(self):
        spec = {"rules": [{"match_url": "", "ops": [
            {"op": "scale_list", "path": "items", "factor": 1.5},
            {"op": "scale_number", "path": "n", "factor": 1.1},
            {"op": "set", "path": "items.*.size", "value": 0},
            {"op": "drop_key", "key": "license"}]}]}
        out = drift.apply(spec, "u", {"n": 100, "license": {}, "items": [{"size": 5}, {"size": 6}]})
        self.assertEqual(out, {"n": 110, "items": [{"size": 0}, {"size": 0}, {"size": 0}]})

    def test_cases(self):
        self.assertIn("rename-published-date", drift.list_cases("data-repository"))
        self.assertIsNotNone(drift.transform_for("data-repository", "more-items"))
        self.assertIsNone(drift.transform_for("hpa", "more-items"))  # case belongs to another service
        with self.assertRaises(drift.DriftError):
            drift.transform_for("data-repository", "no-such-case")


if __name__ == "__main__":
    unittest.main()
