from __future__ import annotations

from pathlib import Path
from typing import Any

from mas_litebus.eval.accuracy import compute_accuracy
from mas_litebus.eval.report import write_report
from mas_litebus.llm.base import LLMBackend
from mas_litebus.runtime.engine import MultiAgentRuntime
from mas_litebus.runtime.ipc_engine import IPCMultiAgentRuntime
from mas_litebus.runtime.task import load_tasks


SUPPORTED_MODES = ("text", "text_v2", "text_with_memory", "protocol_no_memory", "protocol", "protocol_ipc")


def _resolve_modes(mode: str) -> list[str]:
    if mode == "all":
        return list(SUPPORTED_MODES)
    if mode == "both":
        # Backwards-compatible alias for the historical text/protocol pair.
        return ["text", "protocol"]
    if mode == "ablation":
        # Six modes that together support causation analysis (text<->memory<->protocol<->ipc).
        return list(SUPPORTED_MODES)
    if mode == "llm":
        # All modes that can use an LLM backend (everything except protocol_ipc,
        # which keeps deterministic Agents — see ipc_engine.py for the rationale).
        return [m for m in SUPPORTED_MODES if m != "protocol_ipc"]
    if mode in SUPPORTED_MODES:
        return [mode]
    raise ValueError(
        f"unknown mode {mode!r}; expected one of: {', '.join(SUPPORTED_MODES)}, both, ablation, llm, all"
    )


def _wipe_sqlite_files(output: Path, name: str) -> None:
    # SQLite WAL leaves -wal/-shm sibling files; clear them too so each run
    # starts with a clean memory database.
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = output / f"memory_{name}.sqlite3{suffix}"
        if candidate.exists():
            try:
                candidate.unlink()
            except FileNotFoundError:
                pass


def _run_one(
    mode: str,
    memory_path: Path,
    tasks: list[Any],
    llm: LLMBackend | None = None,
) -> dict[str, Any]:
    if mode == "protocol_ipc":
        # Workers in IPC mode cannot share an in-process LLM client across fork,
        # so the IPC runtime keeps its deterministic Agent implementations.
        runtime: Any = IPCMultiAgentRuntime(memory_path=memory_path)
    else:
        runtime = MultiAgentRuntime(mode=mode, memory_path=memory_path, llm=llm)
    try:
        return runtime.run_tasks(tasks)
    finally:
        runtime.close()


# Two-sided t-multipliers for a 95% confidence interval, by degrees of freedom
# (n-1). Used so the reported uncertainty is a proper small-sample CI rather
# than a bare standard deviation; falls back to the normal 1.96 for large n.
_T95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571,
    6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
}


def _t95(df: int) -> float:
    if df <= 0:
        return 0.0
    return _T95.get(df, 1.96)


def _aggregate_metrics(
    runs: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Return (means, sample-stds, 95%-CI half-widths) across repeated runs."""
    if not runs:
        return {}, {}, {}
    keys: set[str] = set()
    for run in runs:
        keys.update(run.keys())
    means: dict[str, Any] = {}
    stds: dict[str, Any] = {}
    cis: dict[str, Any] = {}
    for key in keys:
        values = [run.get(key) for run in runs]
        # Strings or mixed values: keep first occurrence, std=0.
        try:
            nums = [float(v) for v in values if v is not None]
        except (TypeError, ValueError):
            means[key] = values[0]
            stds[key] = 0
            cis[key] = 0
            continue
        if not nums:
            means[key] = 0
            stds[key] = 0
            cis[key] = 0
            continue
        n = len(nums)
        mean = sum(nums) / n
        if n > 1:
            # Sample variance (Bessel's correction, ddof=1) so a few repeats do
            # not understate the spread; 95% CI half-width = t * s / sqrt(n).
            std = (sum((x - mean) ** 2 for x in nums) / (n - 1)) ** 0.5
            ci = _t95(n - 1) * std / (n ** 0.5)
        else:
            std = 0.0
            ci = 0.0
        if all(isinstance(v, int) for v in values if v is not None) and float(int(mean)) == mean:
            means[key] = int(mean)
        else:
            means[key] = round(mean, 6)
        stds[key] = round(std, 6)
        cis[key] = round(ci, 6)
    return means, stds, cis


def _aggregate_accuracy(accs: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per-repeat memory-accuracy summaries into mean + sample std."""
    accs = [a for a in accs if a]
    if not accs:
        return {}
    int_keys = {"scored_tasks", "total_tasks_with_gold"}
    keys = [
        "scored_tasks", "total_tasks_with_gold",
        "macro_precision_at_k", "macro_recall_at_k", "macro_f1_at_k", "mrr",
    ]
    summary: dict[str, Any] = {}
    summary_std: dict[str, Any] = {}
    for key in keys:
        vals = [float(a["summary"].get(key, 0) or 0) for a in accs]
        n = len(vals)
        mean = sum(vals) / n
        summary[key] = int(round(mean)) if key in int_keys else round(mean, 4)
        summary_std[key] = round((sum((v - mean) ** 2 for v in vals) / (n - 1)) ** 0.5, 4) if n > 1 else 0.0
    return {
        "summary": summary,
        "summary_std": summary_std,
        "per_task": accs[-1]["per_task"],
        "runs": len(accs),
    }


def run_benchmark(
    mode: str,
    task_path: str | Path,
    output_dir: str | Path,
    rounds: int | None = None,
    repeat: int = 1,
    llm: LLMBackend | None = None,
) -> dict[str, Any]:
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    tasks = load_tasks(task_path, rounds=rounds)
    results: dict[str, Any] = {}

    for item in _resolve_modes(mode):
        memory_path = output / f"memory_{item}.sqlite3"
        metric_runs: list[dict[str, Any]] = []
        full_runs: list[dict[str, Any]] = []
        for _ in range(max(1, repeat)):
            _wipe_sqlite_files(output, item)
            full = _run_one(item, memory_path, tasks, llm=llm)
            full_runs.append(full)
            metric_runs.append(full["metrics"])
        means, stds, cis = _aggregate_metrics(metric_runs)
        last_full = full_runs[-1] if full_runs else None
        results[item] = {
            "mode": item,
            "metrics": means,
            "metrics_std": stds,
            "metrics_ci95": cis,
            "runs": len(metric_runs),
            "tasks": last_full["tasks"] if last_full else [],
            "transcript_sample": last_full.get("transcript_sample", []) if last_full else [],
        }
        # Memory retrieval accuracy is meaningful only for modes that actually
        # query shared memory. text / text_v2 / protocol_no_memory always
        # return memory_refs=[] and would score 0 by construction; we skip them.
        # Compute it for EVERY repeat (not just the last) so non-deterministic
        # LLM runs get a mean ± std rather than a single sample.
        if item in {"text_with_memory", "protocol", "protocol_ipc"} and full_runs:
            results[item]["memory_accuracy"] = _aggregate_accuracy(
                [compute_accuracy(f["tasks"], tasks) for f in full_runs]
            )

    if len(results) >= 2:
        write_report(results, output)
    return results

