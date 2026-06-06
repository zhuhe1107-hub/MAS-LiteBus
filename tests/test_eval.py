from __future__ import annotations

import math
import unittest

from mas_litebus.eval.accuracy import compute_accuracy
from mas_litebus.eval.benchmark import _aggregate_accuracy, _aggregate_metrics, _t95
from mas_litebus.runtime.task import Task


def _task(tid: str, gold: list[str]) -> Task:
    return Task(
        task_id=tid, group="g", topic=f"topic {tid}", request=f"req {tid}",
        tags=["t"], gold_prior_task_ids=gold,
    )


def _tr(tid: str, refs: list[str]) -> dict:
    return {"task_id": tid, "new_memory_id": f"mem-{tid}", "memory_refs": refs}


class AccuracyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tasks = [
            _task("T1", []),
            _task("T2", ["T1"]),
            _task("T3", ["T1", "T2"]),
            _task("T4", ["T1", "T2", "T3"]),
        ]

    def test_cold_start_task_is_skipped(self) -> None:
        out = compute_accuracy([_tr("T1", [])], [self.tasks[0]])
        self.assertEqual(out["summary"]["scored_tasks"], 0)
        self.assertTrue(out["per_task"][0]["skipped"])

    def test_perfect_retrieval_scores_one(self) -> None:
        trs = [
            _tr("T1", []),
            _tr("T2", ["mem-T1"]),
            _tr("T3", ["mem-T1", "mem-T2"]),
        ]
        out = compute_accuracy(trs, self.tasks[:3])
        s = out["summary"]
        self.assertEqual(s["scored_tasks"], 2)
        self.assertEqual(s["macro_recall_at_k"], 1.0)
        self.assertEqual(s["macro_precision_at_k"], 1.0)
        self.assertEqual(s["mrr"], 1.0)

    def test_r_precision_uses_per_task_k(self) -> None:
        # T4 gold has 3; retrieve 2 correct + 1 wrong, evaluated at k=3.
        trs = [
            _tr("T1", []),
            _tr("T2", ["mem-T1"]),
            _tr("T3", ["mem-T1", "mem-T2"]),
            _tr("T4", ["mem-T1", "mem-T2", "mem-wrong"]),
        ]
        out = compute_accuracy(trs, self.tasks)
        t4 = next(p for p in out["per_task"] if p["task_id"] == "T4")
        self.assertEqual(t4["k"], 3)
        self.assertEqual(t4["tp"], 2)
        self.assertAlmostEqual(t4["recall"], 2 / 3, places=3)
        self.assertAlmostEqual(t4["precision"], 2 / 3, places=3)
        self.assertEqual(t4["reciprocal_rank"], 1.0)  # mem-T1 ranked first

    def test_under_retrieval_keeps_r_precision_identity(self) -> None:
        # Retriever returns fewer than k refs: R-precision must keep
        # precision == recall (== tp/k), not divide by the shorter returned list
        # (which would spuriously report perfect precision).
        tasks = [_task("A", []), _task("B", []), _task("X", ["A", "B"])]
        trs = [_tr("A", []), _tr("B", []), _tr("X", ["mem-A"])]  # only 1 of 2 golds
        out = compute_accuracy(trs, tasks)
        x = next(p for p in out["per_task"] if p["task_id"] == "X")
        self.assertEqual(x["tp"], 1)
        self.assertAlmostEqual(x["precision"], 0.5, places=4)
        self.assertAlmostEqual(x["recall"], 0.5, places=4)
        self.assertEqual(x["precision"], x["recall"])

    def test_large_gold_not_capped_when_enough_retrieved(self) -> None:
        # gold of 5 with 5 correct retrieved must reach recall 1.0 (no top-3 cap).
        tasks = [_task("X", ["A", "B", "C", "D", "E"])]
        # Build prior memory ids via their task_results mapping.
        priors = [_tr(t, []) for t in ["A", "B", "C", "D", "E"]]
        refs = [f"mem-{t}" for t in ["A", "B", "C", "D", "E"]]
        trs = priors + [_tr("X", refs)]
        all_tasks = [_task(t, []) for t in ["A", "B", "C", "D", "E"]] + tasks
        out = compute_accuracy(trs, all_tasks)
        x = next(p for p in out["per_task"] if p["task_id"] == "X")
        self.assertEqual(x["k"], 5)
        self.assertEqual(x["recall"], 1.0)


class AggregateMetricsTests(unittest.TestCase):
    def test_sample_std_and_ci(self) -> None:
        runs = [{"x": 10, "mode": "m"}, {"x": 20, "mode": "m"}, {"x": 30, "mode": "m"}]
        means, stds, cis = _aggregate_metrics(runs)
        self.assertEqual(means["x"], 20)
        # Sample std (ddof=1): sqrt(((100+0+100)/2)) = 10, not population 8.165.
        self.assertAlmostEqual(stds["x"], 10.0, places=4)
        # 95% CI half-width = t(df=2) * s / sqrt(n) = 4.303 * 10 / sqrt(3).
        self.assertAlmostEqual(cis["x"], _t95(2) * 10 / math.sqrt(3), places=3)
        # Non-numeric keys pass through with zero spread.
        self.assertEqual(means["mode"], "m")
        self.assertEqual(stds["mode"], 0)

    def test_single_run_has_zero_spread(self) -> None:
        means, stds, cis = _aggregate_metrics([{"x": 7}])
        self.assertEqual(means["x"], 7)
        self.assertEqual(stds["x"], 0.0)
        self.assertEqual(cis["x"], 0.0)


class ReportTokenBasisTests(unittest.TestCase):
    def test_mixed_llm_and_non_llm_does_not_fabricate_100pct(self) -> None:
        # protocol_ipc runs without an LLM (llm_total_tokens=0). In a mixed set
        # it must fall back to the chars estimate, not report a fabricated
        # +100% real-BPE token saving against an LLM baseline.
        from mas_litebus.eval.report import build_summary
        results = {
            "text_v2": {"metrics": {
                "llm_call_count": 20, "llm_total_tokens": 10000, "estimated_tokens": 12000,
                "text_chars": 21000, "latency_seconds": 5.0, "retrieval_count": 10,
                "message_count": 40, "memory_hit_rate": 0.0,
            }},
            "protocol_ipc": {"metrics": {
                "llm_call_count": 0, "llm_total_tokens": 0, "estimated_tokens": 8000,
                "protocol_chars": 14000, "latency_seconds": 0.5, "retrieval_count": 2,
                "message_count": 44, "memory_hit_rate": 0.9,
            }},
        }
        summary = build_summary(results)
        imp = summary["improvements"]["protocol_ipc"]
        self.assertNotEqual(imp["token_saving"], 1.0)
        self.assertEqual(imp["token_basis"], "estimated_tokens")
        self.assertAlmostEqual(imp["token_saving"], 1 - 8000 / 12000, places=4)


class AggregateAccuracyTests(unittest.TestCase):
    def test_mean_across_runs(self) -> None:
        accs = [
            {"summary": {"scored_tasks": 3, "total_tasks_with_gold": 3,
                         "macro_precision_at_k": 1.0, "macro_recall_at_k": 1.0,
                         "macro_f1_at_k": 1.0, "mrr": 1.0}, "per_task": ["a"]},
            {"summary": {"scored_tasks": 3, "total_tasks_with_gold": 3,
                         "macro_precision_at_k": 0.8, "macro_recall_at_k": 0.9,
                         "macro_f1_at_k": 0.85, "mrr": 1.0}, "per_task": ["b"]},
        ]
        out = _aggregate_accuracy(accs)
        self.assertEqual(out["runs"], 2)
        self.assertAlmostEqual(out["summary"]["macro_precision_at_k"], 0.9, places=4)
        self.assertGreater(out["summary_std"]["macro_precision_at_k"], 0)
        self.assertEqual(out["per_task"], ["b"])  # last run's detail retained


if __name__ == "__main__":
    unittest.main()
