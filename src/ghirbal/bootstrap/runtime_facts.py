"""What the app MEASURED about the model runtime that is actually serving (INV-6, ADR-0021).

The ONE typed seam between the component that can measure a runtime fact (``LlamaServerSupervisor``,
which spawns the child, hashes the bytes it serves and asks the OS who owns the port) and the
composition root that stamps provenance. It replaces the ``supervisor_hashed: bool`` that used to
carry all of this, and the reason is structural, not cosmetic:

A boolean can say "the app hashed the model", and it can say it while the ownership proof was never
obtained. It cannot say "we could not prove the process answering the port is ours" — so composition
could not tell PROVEN from UNPROVABLE and minted ``ProvenanceTrust.VERIFIED`` for both (red-team,
PROVEN end to end: with the port-owner table unreadable, ``event=model_port_owner_unproven`` was
logged and the full VERIFIED attestation was stamped anyway). Making the degradation REPRESENTABLE
is what closes that; ``ProvenanceTrust`` already had the value to degrade to.

Everything here is an in-process measurement passed as an argument — never a ``Settings`` value — so
the environment cannot forge one (INV-6). ``NO_RUNTIME`` is the honest empty record for the
bring-your-own-server path, where nothing at all was measured.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from ghirbal.bootstrap.launch_plan import LaunchPlan


class PortOwnership(Enum):
    """Whether the process answering the model port is PROVABLY the child we spawned.

    Four states, not a bool, because the three non-PROVEN answers have three different remedies and
    only one of them ("nobody measured") is routine. ``/health 200`` proves that SOMETHING answers;
    only the OS listener table proves WHO (see ``_winnet.listening_pids``).
    """

    PROVEN = "proven"  # the OS names our child, and only our child, as the listener
    UNPROVEN = "unproven"  # no measurement exists: off Windows, or the OS table was unreadable
    FOREIGN = "foreign"  # measured, and someone else holds the socket
    CHILD_GONE = "child_gone"  # our child is not running, so whoever answers is not ours


@dataclass(frozen=True)
class RuntimeFacts:
    """Measured facts about the run. Absent measurement = the empty/sentinel value, never a guess.

    ``hashed`` is the in-process fact that WE read and digested the bytes the child serves; it is
    the precondition for a VERIFIED model hash, and ``port_ownership`` is the second half — see
    ``composition._sha_trust``, which is the only place the two combine.
    """

    hashed: bool = False
    model_sha256: str = ""
    llama_build: str = ""  # from `llama-server --version`, never a directory NAME
    launch_plan: LaunchPlan | None = None  # the ggml kernels this run actually used
    api_key: str = ""  # the child's per-launch bearer credential (not provenance — a secret)
    port_ownership: PortOwnership = PortOwnership.UNPROVEN


# The manual / bring-your-own-server path: no child, no hash, no build, nothing proven. Named so a
# caller states "nothing was measured" explicitly instead of relying on a default (R-CFG-1).
NO_RUNTIME = RuntimeFacts()
