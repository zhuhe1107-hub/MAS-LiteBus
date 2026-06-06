from __future__ import annotations

import os
import unittest

from mas_litebus.agents.base import AgentContext
from mas_litebus.agents.executor import ExecutorAgent
from mas_litebus.eval.metrics import Metrics
from mas_litebus.sandbox.runner import run_python


_POSIX = unittest.skipUnless(os.name == "posix", "resource rlimits require POSIX")


class SandboxRunnerTests(unittest.TestCase):
    def test_normal_snippet_runs_and_captures_stdout(self) -> None:
        r = run_python("import json; print(json.dumps({'v': 42}))")
        self.assertTrue(r.ok)
        self.assertEqual(r.exit_code, 0)
        self.assertIn('"v": 42', r.stdout)
        self.assertFalse(r.timed_out)

    def test_syntax_error_is_isolated_not_fatal(self) -> None:
        # A broken snippet must fail gracefully without taking down the host.
        r = run_python("def (:\n")
        self.assertFalse(r.ok)
        self.assertNotEqual(r.exit_code, 0)

    def test_network_egress_is_blocked_by_default(self) -> None:
        r = run_python(
            "import socket\n"
            "socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
            "print('REACHED')\n"
        )
        self.assertFalse(r.ok)
        self.assertIn("disabled", r.stderr)

    def test_network_block_can_be_disabled(self) -> None:
        # When explicitly allowed, the socket constructor is available again.
        r = run_python(
            "import socket\n"
            "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM); s.close()\n"
            "print('OK')\n",
            block_network=False,
        )
        self.assertTrue(r.ok)
        self.assertIn("OK", r.stdout)

    @_POSIX
    def test_cpu_limit_returns_124_not_sigkill(self) -> None:
        # Soft<hard RLIMIT_CPU lets the SIGXCPU handler exit(124) gracefully
        # instead of the process dying on SIGKILL (-9).
        r = run_python("x = 0\nwhile True:\n    x += 1\n", timeout_sec=30, cpu_seconds=1)
        self.assertFalse(r.ok)
        self.assertEqual(r.exit_code, 124)

    @_POSIX
    def test_memory_limit_blocks_huge_allocation(self) -> None:
        r = run_python("b = bytearray(2_000_000_000)\nprint(len(b))\n", memory_mb=256)
        self.assertFalse(r.ok)

    def test_wall_clock_timeout(self) -> None:
        # An infinite sleep loop with a generous CPU budget hits the wall clock.
        r = run_python("import time\nwhile True:\n    time.sleep(0.1)\n", timeout_sec=1, cpu_seconds=30)
        self.assertTrue(r.timed_out)
        self.assertEqual(r.exit_code, 124)


class ExecutorSandboxTests(unittest.TestCase):
    def test_template_csv_runs_through_sandbox(self) -> None:
        # The offline/template CSV path must execute via the subprocess sandbox
        # (sandbox_ok=True) so the CodeAct sandbox is exercised without an LLM.
        ex = ExecutorAgent()
        ctx = AgentContext("B1", "CSV 数据质量分析", "分析 CSV 缺失值与重复行", ["CSV", "data"])
        out = ex.execute(ctx, [{"title": "CSV quality"}], [])
        artifact = out["artifact"]
        self.assertEqual(artifact["kind"], "csv_analysis")
        self.assertTrue(artifact["sandbox_ok"])
        self.assertEqual(artifact["result"]["row_count"], 4)
        self.assertEqual(artifact["result"]["duplicates"], 1)

    def test_template_path_does_not_touch_llm_parse_failures(self) -> None:
        ex = ExecutorAgent()
        metrics = Metrics(mode="protocol")
        ctx = AgentContext("B1", "CSV 分析", "分析数据", ["CSV"])
        ex.execute(ctx, [{"title": "x"}], [], metrics=metrics)
        # Deterministic template path: neither failure counter should move.
        self.assertEqual(metrics.llm_parse_failures, 0)
        self.assertEqual(metrics.sandbox_failures, 0)


if __name__ == "__main__":
    unittest.main()
