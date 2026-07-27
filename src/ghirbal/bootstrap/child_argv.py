"""The command line the managed ``llama-server`` child is launched with — one pure function.

Split out of ``model_server.py`` for the same reason ``launch_plan.py`` and ``port_guard.py`` were
(one job each, CON-SIZE): that module is child-process LIFECYCLE, and this is the child's ARGV — the
security posture of running a second HTTP server on a recruiter's machine. Pure, so the posture is
unit-testable without spawning anything.
"""

from __future__ import annotations

from pathlib import Path

from ghirbal.bootstrap.launch_plan import LaunchPlan


def launch_command(  # noqa: PLR0913 — one argv, assembled from the facts that decide it
    *,
    exe: Path,
    model_path: Path,
    host: str,
    port: int,
    context_size: int,
    api_key: str,
    plan: LaunchPlan,
) -> list[str]:
    """Everything the child needs, and nothing that opens it to a browser tab (R-SEC-1, INV-1)."""
    cmd = [
        str(exe),
        "-m",
        str(model_path),
        "--host",
        host,
        "--port",
        str(port),
        "-ngl",
        str(plan.n_gpu_layers),
        "-c",
        str(context_size),
        # One slot: Ghirbal is a single-user local app scoring CVs one at a time, so parallel
        # slots only split the KV cache and add reused-vs-fresh-prefix variance (ADR-0022).
        "--parallel",
        "1",
        # The child is a SECOND HTTP server on the recruiter's machine, and llama.cpp enables a
        # browser Web UI and a /slots endpoint (live slot state = the in-flight CV prompt) BY
        # DEFAULT, with permissive CORS and no Host validation. Removing those two is NOT
        # enough, MEASURED against this pinned build WITH both flags: `POST /completion` with
        # `Origin: https://evil.example.com` still answered 200 (and echoed the Origin back in
        # Access-Control-Allow-Origin), as did /v1/chat/completions and /v1/models. CORS never
        # blocks the REQUEST, only the reader — so a background browser tab could still hold the
        # single --parallel 1 slot until every Ghirbal inference hit its wall and the batch
        # tripped to MODEL_UNAVAILABLE. So the child also gets a per-launch credential, the same
        # posture Ghirbal's own port already has (R-SEC-1); /health is exempt in llama.cpp, so
        # our probes still work unauthenticated. CEILING, stated plainly: the token rides on the
        # child's ARGV, so a local process that can read our command line can read it — this
        # closes the BROWSER path, which is the one a recruiter is actually exposed to. All
        # three flags verified in the pinned build's --help (b10015) — an unknown flag would
        # make llama-server exit at startup, which start() surfaces with its captured output.
        "--api-key",
        api_key,
        "--no-webui",
        "--no-slots",
    ]
    if plan.main_gpu is not None:
        cmd += ["--main-gpu", str(plan.main_gpu), "-sm", "none"]
    return cmd
