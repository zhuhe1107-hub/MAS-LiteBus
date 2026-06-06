"""Lightweight subprocess sandbox for CodeAct snippets.

Runs a snippet in a fresh `python3` subprocess so a syntax error, infinite
loop, or large allocation cannot take down the coordinator. The child applies
`resource.setrlimit` caps (CPU seconds, address space, open files, and a
best-effort process count) plus a wall-clock timeout, runs in a per-invocation
temp dir, and gets a minimal environment.

SCOPE — read before trusting this with adversarial code:
This provides **crash and resource isolation only**. It is NOT a security
boundary: it does not use seccomp, namespaces, chroot, or a separate UID, so it
does **not** prevent host-filesystem reads (a snippet can still
`open('/etc/passwd')`) and only *discourages* network egress via an optional,
bypassable Python-level socket stub. On non-Linux platforms the `resource`
limits are skipped where unsupported. Do not run untrusted, adversarial code
that must be denied filesystem or network access without adding such controls.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class SandboxResult:
    ok: bool
    stdout: str
    stderr: str
    elapsed_ms: float
    timed_out: bool = False
    exit_code: int = 0


# The preamble is defensive: `resource` is absent on Windows and individual
# limits vary by platform, so every setrlimit is wrapped and never fatal.
_PREAMBLE = textwrap.dedent(
    """
    import sys
    try:
        import resource
    except ImportError:
        resource = None
    import signal

    def _try_setrlimit(which, soft, hard):
        if resource is None or not hasattr(resource, which):
            return
        try:
            resource.setrlimit(getattr(resource, which), (soft, hard))
        except (ValueError, OSError):
            pass

    # CPU seconds: soft < hard so SIGXCPU fires at the soft limit and our
    # handler can exit(124) gracefully before SIGKILL at the hard limit.
    _try_setrlimit("RLIMIT_CPU", {cpu}, {cpu} + 1)
    # Address space ceiling: bounds runaway allocations.
    _try_setrlimit("RLIMIT_AS", {mem}, {mem})
    # Open files: a resource bound, NOT a socket/network block.
    _try_setrlimit("RLIMIT_NOFILE", 64, 64)
    # Best-effort fork-bomb guard. Lowering the soft limit only blocks NEW
    # forks for this UID; it never kills the already-running child, and
    # pure-compute snippets never fork.
    if {nproc} > 0:
        _try_setrlimit("RLIMIT_NPROC", {nproc}, {nproc})

    def _on_xcpu(signum, frame):
        sys.stderr.write("sandbox: SIGXCPU received (CPU limit)\\n")
        sys.exit(124)
    try:
        signal.signal(signal.SIGXCPU, _on_xcpu)
    except (ValueError, OSError, AttributeError):
        pass
    {network_block}
    # User code follows.
    """
).strip()

_NETWORK_BLOCK = (
    "try:\n"
    "    import socket as _socket\n"
    "    def _deny(*a, **k):\n"
    "        raise PermissionError('sandbox: network access disabled')\n"
    "    _socket.socket = _deny\n"
    "    _socket.create_connection = _deny\n"
    "except Exception:\n"
    "    pass"
)


def run_python(
    code: str,
    *,
    timeout_sec: float = 5.0,
    cpu_seconds: int = 4,
    memory_mb: int = 512,
    max_processes: int = 64,
    block_network: bool = True,
    workdir: Optional[Path] = None,
) -> SandboxResult:
    """Execute `code` in a fresh `python3` subprocess with rlimit caps.

    Returns SandboxResult.ok=True iff exit code is 0 and no timeout.
    stdout / stderr are captured as text. See the module docstring for the
    (deliberately limited) isolation guarantees.
    """
    wd = workdir or Path(tempfile.mkdtemp(prefix="mas_litebus_sb_"))
    wd.mkdir(parents=True, exist_ok=True)
    script = wd / "snippet.py"
    network_block = _NETWORK_BLOCK if block_network else ""
    preamble = _PREAMBLE.format(
        cpu=int(cpu_seconds),
        mem=int(memory_mb) * 1024 * 1024,
        nproc=int(max_processes),
        network_block=network_block,
    )
    script.write_text(preamble + "\n" + code, encoding="utf-8")
    env = {
        # Minimal env. NOTE: clearing HTTP(S)_PROXY does not prevent raw-socket
        # egress; the optional socket stub above is the (bypassable) net guard.
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(wd),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
    }
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            cwd=str(wd),
            env=env,
            check=False,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        return SandboxResult(
            ok=(proc.returncode == 0),
            stdout=proc.stdout,
            stderr=proc.stderr,
            elapsed_ms=round(elapsed_ms, 2),
            timed_out=False,
            exit_code=proc.returncode,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        return SandboxResult(
            ok=False,
            stdout=stdout,
            stderr=stderr + "\nsandbox: wall-clock timeout",
            elapsed_ms=round(elapsed_ms, 2),
            timed_out=True,
            exit_code=124,
        )
    finally:
        if workdir is None:
            shutil.rmtree(wd, ignore_errors=True)
