"""Prove the model port is FREE before we spawn onto it — a measurement, not an inference (INV-6).

Split out of ``model_server.py`` so that module is child-process LIFECYCLE and this one is the port
question it gates on (one job each, CON-SIZE) — the same split ``launch_plan.py`` already made for
the compute choice. Nothing here spawns, adopts or kills anything: it measures, and it refuses.

Loopback only (INV-1): the opener below carries no proxy and follows no redirect.
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.request

from ghirbal.bootstrap import _winnet

logger = logging.getLogger(__name__)

# What the measurement can honestly say. UNKNOWN is NOT TAKEN: both refuse to start (INV-4), but
# they send the operator to different places — see refuse_if_taken.
PORT_FREE = "free"
PORT_TAKEN = "taken"
PORT_UNKNOWN = "unknown"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse to follow a redirect. A hostile responder on the model port could answer /health with
    a 302 to an off-box host and turn our OWN on-box probe into an outbound (exfiltration) request —
    the proxy-less opener alone doesn't stop that (INV-1). We only probe a loopback llama-server,
    which answers directly (200/503) and never redirects, so refusing all redirects is free here."""

    def redirect_request(self, *args: object, **kwargs: object) -> None:
        # urllib passes (req, fp, code, msg, headers, newurl); we ignore all and refuse — so it
        # raises the 3xx as an HTTPError instead of following it off-box.
        return None


# The model server is always loopback (INV-1). urllib.request.urlopen consults the ambient
# HTTP(S)_PROXY via the default opener, so on a machine with a system/corporate proxy these health
# probes — and the model traffic they gate — would be routed off the device. A proxy-less opener
# (empty ProxyHandler) PLUS a redirect refuser enforces the direct, on-box path regardless of the
# environment: no proxy, and no responder-driven redirect off loopback either.
LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def port_status(base_url: str, port: int) -> str:
    """free | taken | unknown — a MEASUREMENT, not "nobody answered /health".

    A foreign responder must never be adopted and stamped as our VERIFIED model (INV-6, R-RUN-2),
    so the question is "does anything hold this port", not "did anyone reply". Asking over HTTP
    could not answer it: a squatter that holds the port and RSTs the probe (four lines of socket
    code) raised a ConnectionResetError, which the old handler counted as "connection refused ->
    free"; our child then failed to bind and the impostor's /health 200 was adopted (red-team,
    PROVEN). And a stale server still LOADING answers 503, not 200.

    The OS keeps the authoritative answer, so read it: a listening socket exists on an address our
    loopback child could hold, or it does not. It is also instant, which shrinks the check->spawn
    window the second probe closes.

    MEASURED, not assumed (the reason this is not simply "refused == free"): on this Windows machine
    a connect to a genuinely FREE loopback port TIMES OUT after the full 2 s instead of being
    refused — a filtering driver drops the SYN — so a refusal-only rule would have refused every
    startup on the target platform. That is also why the fallback answers UNKNOWN rather than
    "taken": to it a free port and a squatter look identical, so an unreadable table would make
    EVERY port read the same and only the message can point the operator anywhere useful.
    """
    owners = _winnet.listening_pids(port)
    if owners is not None:
        return PORT_TAKEN if owners else PORT_FREE
    try:
        with LOOPBACK_OPENER.open(  # noqa: S310 — loopback only, proxy-less (INV-1)
            base_url + "/health", timeout=2
        ):
            return PORT_TAKEN  # a server responded with a success status
    except urllib.error.HTTPError:
        return PORT_TAKEN  # an error status (e.g. 503 "loading model") — a server still responded
    except (urllib.error.URLError, OSError) as exc:
        # URLError wraps the underlying OSError in .reason; a reset raised while READING the
        # response arrives bare. Unwrap once, then decide on the real errno class.
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ConnectionRefusedError):
            return PORT_FREE  # nothing is listening -> the port is genuinely free
        # PII-safe: the exception TYPE only, never a URL or a message (R-PII-1).
        logger.warning(
            "event=model_port_probe_inconclusive port=%s exc_type=%s", port, type(reason).__name__
        )
        return PORT_UNKNOWN


def refuse_if_taken(base_url: str, port: int) -> None:
    """Raise unless the port is PROVEN free. Two refusals, because they have two remedies.

    Attaching to a foreign/stale server would take its /health 200 as "ready" and stamp every
    scorecard with a provenance SHA that does not match the model actually answering (red-team,
    INV-6). But an UNKNOWN answer must not borrow the TAKEN message: when the OS table is
    unreadable every port reads identically, so "stop it, or set a different GHIRBAL_MODEL_PORT"
    would send the operator to a remedy that cannot work — the next port refuses too (red-team).
    """
    status = port_status(base_url, port)
    if status == PORT_FREE:
        return
    if status == PORT_UNKNOWN:
        raise RuntimeError(
            f"could not prove port {port} is free (the OS port table was unreadable and the probe "
            f"was inconclusive — see event=model_port_probe_inconclusive); refusing to start "
            f"rather than adopt an unknown responder (INV-6)"
        )
    raise RuntimeError(
        f"a server already answers /health on port {port} — stop it, "
        f"or set a different GHIRBAL_MODEL_PORT"
    )
