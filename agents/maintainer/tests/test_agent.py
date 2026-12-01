import os
import shlex
import sys
import tempfile
import unittest
from unittest import mock

from agents.maintainer import agent

HERE = os.path.dirname(os.path.abspath(__file__))


class TestAgentCmd(unittest.TestCase):
    def test_prompt_is_one_argument(self):
        prompt = 'fix it; rm -rf / && echo "hi" \'x\' $(whoami) {log}'
        cmd = agent.build_cmd(prompt, "out.md", "claude -p {prompt} --dangerously-skip-permissions")
        self.assertEqual(cmd, ["claude", "-p", prompt, "--dangerously-skip-permissions"])

    def test_log_substitution(self):
        cmd = agent.build_cmd("p", "rel/out.md", "tool --share {log} --x={log}")
        log = os.path.abspath("rel/out.md")
        self.assertEqual(cmd, ["tool", "--share", log, f"--x={log}"])

    def test_default_is_copilot(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MT_AGENT_CMD", None)
            cmd = agent.build_cmd("do x", "a.md")
        self.assertEqual(cmd, ["copilot", "-p", "do x", "--allow-all", "--share", os.path.abspath("a.md")])

    def test_available_uses_template_executable(self):
        with mock.patch.dict(os.environ, {"MT_AGENT_CMD": "codex exec {prompt}"}), \
                mock.patch.object(agent.shutil, "which", return_value=None) as which:
            self.assertFalse(agent.available())
            which.assert_called_with("codex")
            res = agent.run("p", HERE, "x.md")
        self.assertFalse(res["ok"])
        self.assertIn("codex", res["stdout_tail"])

    def test_run_fake_command_writes_log(self):
        tmpl = f"{shlex.quote(sys.executable)} -c 'import sys;print(sys.argv[1])' {{prompt}}"
        prompt = "hello world; echo nope"
        with tempfile.TemporaryDirectory(dir=HERE) as d, mock.patch.dict(os.environ, {"MT_AGENT_CMD": tmpl}):
            log = os.path.join(d, "t.md")
            res = agent.run(prompt, d, log, timeout=60)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["returncode"], 0)
            self.assertEqual(res["log"], log)
            self.assertIn(prompt, res["stdout_tail"])
            text = open(log, encoding="utf-8").read()
        self.assertIn("exit code: 0", text)
        self.assertIn(prompt, text)


if __name__ == "__main__":
    unittest.main()
