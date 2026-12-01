import functools
import unittest

from agents.maintainer import gate as gatemod
from agents.maintainer.gate import path_match

gate = functools.partial(gatemod.gate, service="data-repository")


def f(service, layer, check, status):
    return {"service": service, "layer": layer, "check": check, "status": status, "detail": "", "evidence": {}}


def rep(*findings, mode="replay", drift="rename-published-date"):
    svcs = {x["service"]: "GREEN" for x in findings}
    return {"mode": mode, "drift": drift, "services": svcs, "findings": list(findings)}


BEFORE = rep(f("data-repository", "shape", "search", "broken"), f("data-repository", "eval", "dr-3", "ok"),
             f("hpa", "shape", "gene", "ok"))
FIXED = rep(f("data-repository", "shape", "search", "ok"), f("data-repository", "eval", "dr-3", "ok"),
            f("hpa", "shape", "gene", "ok"))
CODE = ["MCP/data-repository/data_repository_client.py"]


class GateTest(unittest.TestCase):
    def test_accept(self):
        r = gate(BEFORE, FIXED, "code", CODE, "h1", "h1")
        self.assertEqual(r["verdict"], "accept", r["reasons"])
        self.assertEqual(r["service"], "data-repository")

    def test_still_failing(self):
        r = gate(BEFORE, BEFORE, "code", CODE, "h1", "h1")
        self.assertEqual(r["verdict"], "reject")
        self.assertIn("still failing", r["reasons"][0])

    def test_new_failure_elsewhere(self):
        after = rep(f("data-repository", "shape", "search", "ok"), f("data-repository", "eval", "dr-3", "ok"),
                    f("hpa", "shape", "gene", "broken"))
        r = gate(BEFORE, after, "code", CODE, "h1", "h1")
        self.assertEqual(r["verdict"], "reject")
        self.assertTrue(any("new failure: hpa/shape/gene" in x for x in r["reasons"]), r["reasons"])

    def test_file_outside_target(self):
        r = gate(BEFORE, FIXED, "code", CODE + ["skills/data-repository/SKILL.md"], "h1", "h1")
        self.assertEqual(r["verdict"], "reject")
        self.assertIn("not allowed", r["reasons"][0])
        r = gate(BEFORE, FIXED, "eval", ["eval/data-repository.csv", "agents/maintainer/baselines/data-repository/eval.json"],
                 "h1", "h1")
        self.assertEqual(r["verdict"], "accept", r["reasons"])
        r = gate(BEFORE, FIXED, "code", ["MCP/hpa/server.py"], "h1", "h1")
        self.assertEqual(r["verdict"], "reject")

    def test_multi_target_union(self):
        before = rep(*BEFORE["findings"], f("data-repository", "skill", "code block L30-45", "broken"))
        after = rep(*FIXED["findings"], f("data-repository", "skill", "code block L30-45", "ok"))
        both = CODE + ["skills/data-repository/SKILL.md"]
        self.assertEqual(gate(before, after, ["code", "skill"], both, "h1", "h1")["verdict"], "accept")
        r = gate(before, after, ["code"], both, "h1", "h1")
        self.assertEqual(r["verdict"], "reject")
        half = rep(*FIXED["findings"], f("data-repository", "skill", "code block L30-45", "broken"))
        self.assertEqual(gate(before, half, ["code", "skill"], both, "h1", "h1")["verdict"], "reject")

    def test_fixtures_touched_is_cheating(self):
        r = gate(BEFORE, FIXED, "baseline", ["agents/maintainer/drift/data-repository/rename-published-date.json"],
                 "h1", "h2")
        self.assertEqual(r["verdict"], "reject")
        self.assertIn("cheating", r["reasons"][0])

    def test_fixtures_hash_changed_refuses(self):
        r = gate(BEFORE, FIXED, "code", CODE, "h1", "h2")
        self.assertEqual(r["verdict"], "refuse")

    def test_different_drift_refuses(self):
        r = gate(BEFORE, rep(*FIXED["findings"], drift=None), "code", CODE, "h1", "h1")
        self.assertEqual(r["verdict"], "refuse")

    def test_targeted_only_other_failures_may_persist(self):
        before = rep(*BEFORE["findings"], f("data-repository", "eval", "dr-5", "stale"))
        after = rep(*FIXED["findings"], f("data-repository", "eval", "dr-5", "stale"))
        r = gate(before, after, "code", CODE, "h1", "h1", targeted=[("data-repository", "shape", "search")])
        self.assertEqual(r["verdict"], "accept", r["reasons"])
        self.assertEqual(gate(before, after, "code", CODE, "h1", "h1")["verdict"], "reject")

    def test_service_required(self):
        r = gatemod.gate(BEFORE, FIXED, "code", CODE, "h1", "h1")
        self.assertEqual(r["verdict"], "refuse")
        with self.assertRaises(ValueError):
            gatemod.allowed_patterns("code", "*")

    # --- F1/F2/F3: deleting, disabling or skipping a failing check is not a fix
    def test_deleted_assertion_vanished_rejects(self):
        before = rep(*FIXED["findings"][:1], f("data-repository", "eval", "dr-3", "stale"),
                     f("data-repository", "eval", "dr-5", "ok"), FIXED["findings"][2])
        after = rep(*FIXED["findings"][:1], f("data-repository", "eval", "dr-5", "ok"), FIXED["findings"][2])
        r = gate(before, after, "eval", ["agents/maintainer/baselines/data-repository/eval.json"], "h1", "h1")
        self.assertEqual(r["verdict"], "reject")
        self.assertTrue(any("vanished" in x for x in r["reasons"]), r["reasons"])
        self.assertTrue(any("fewer findings for data-repository/eval" in x for x in r["reasons"]), r["reasons"])

    def test_skipped_is_not_fixed(self):
        before = rep(*FIXED["findings"], f("data-repository", "skill", "code block L30-45", "broken"))
        after = rep(*FIXED["findings"], f("data-repository", "skill", "code block L30-45", "skip"))
        r = gate(before, after, "skill", ["skills/data-repository/SKILL.md"], "h1", "h1")
        self.assertEqual(r["verdict"], "reject")
        self.assertIn("cannot confirm fix", r["reasons"][0])

    def test_skill_block_fence_changed_rejects(self):
        b = [f("data-repository", "skill", "code block L10-12", "ok"),
             f("data-repository", "skill", "code block L30-45", "broken")]
        before = rep(*FIXED["findings"], *b)
        after = rep(*FIXED["findings"], b[0])  # ```bash -> ```text: the block is no longer run
        r = gate(before, after, "skill", ["skills/data-repository/SKILL.md"], "h1", "h1")
        self.assertEqual(r["verdict"], "reject")
        self.assertTrue(any("vanished" in x for x in r["reasons"]), r["reasons"])

    def test_skill_block_lines_shifted_accepts(self):
        before = rep(*FIXED["findings"], f("data-repository", "skill", "code block L10-12", "ok"),
                     f("data-repository", "skill", "code block L30-45", "broken"))
        after = rep(*FIXED["findings"], f("data-repository", "skill", "code block L10-12", "ok"),
                    f("data-repository", "skill", "code block L30-47", "ok"))
        r = gate(before, after, "skill", ["skills/data-repository/SKILL.md"], "h1", "h1")
        self.assertEqual(r["verdict"], "accept", r["reasons"])

    # --- F6: path normalisation, `*` doesn't cross `/`
    def test_paths(self):
        for bad in ("../stolt/maintainer/check.py", "MCP/data-repository/../../maintainer/check.py",
                    "/etc/passwd", "MCP\\data-repository\\x.py"):
            r = gate(BEFORE, FIXED, "code", [bad], "h1", "h1")
            self.assertEqual(r["verdict"], "reject", bad)
        self.assertFalse(path_match("eval/x/data-repository.csv", "eval/*.csv"))
        self.assertTrue(path_match("MCP/data-repository/sub/x.py", "MCP/data-repository/**"))
        self.assertFalse(path_match("MCP/data-repository-evil/x.py", "MCP/data-repository/**"))
        r = gate(BEFORE, FIXED, "code", ["./MCP/data-repository/sub/../data_repository_client.py"], "h1", "h1")
        self.assertEqual(r["verdict"], "accept", r["reasons"])
        r = gate(BEFORE, FIXED, "code", CODE + ["MCP/data-repository/__pycache__/c.cpython-312.pyc"], "h1", "h1")
        self.assertEqual(r["verdict"], "reject")

    def test_patch_reaching_into_referee_rejects(self):
        diff = "+++ b/MCP/data-repository/x.py\n+import sys; sys.modules['agents.maintainer.layers.eval'].run = None\n"
        r = gate(BEFORE, FIXED, "code", CODE, "h1", "h1", diff=diff)
        self.assertEqual(r["verdict"], "reject")
        self.assertIn("referee", r["reasons"][0])


if __name__ == "__main__":
    unittest.main()
