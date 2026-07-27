"""The document-parser port — the seam that makes input formats pluggable (R-ARCH-2/5).

A text parser today; PDF (pymupdf) and DOCX (python-docx) adapters slot in behind
this same port later, with no core change (ADR-0011).

The port is TWO promises, not one. "Give me the blocks" is the obvious half; the other half is
"tell me what you read and what the container actually held", because a parser that cannot say so
cannot be trusted when it says "this is the whole CV". Each adapter used to answer the second half
privately, deriving "what should be there" from the very enumeration its extraction walks — so a
channel the walk forgot (a Word first-page header, a footnote part, a PDF page whose ink is vector)
was subtracted from BOTH sides and the shortfall was invisible: the CV scored 100% complete while a
page of evidence never reached the model (audit C03). ``ExtractionAccounting`` moves the yardstick
here, computed from a source INDEPENDENT of the walk, and gives every format ONE rule that turns a
shortfall into a fail-closed review row (INV-4/5) — so adapter number four cannot ship the same
hole. ``tests/contract/test_parser_accounting.py`` fails on the day one tries.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ghirbal.domain.cv import ParseResult
from ghirbal.domain.errors import ExtractionError


@dataclass(frozen=True)
class ExtractionAccounting:
    """What one parse READ against what its container HOLDS — the completeness ledger (INV-4).

    ``source`` is the format label the recruiter sees; ``unit`` is the PLURAL noun for what a unit
    is in this format ("pages", "stories"). Two independent dimensions, because no single one
    covers every format: CHARACTERS (``chars_present``, counted from the container itself — the OPC
    package, not the object walk) and UNITS (``units_with_ink``, measured from what is PAINTED —
    total over every paint mechanism, not a list of the ones we enumerated). An adapter fills the
    dimension it can measure honestly and reports the other equal; equality is a no-op here, and
    which dimension each format can answer is stated at the site that fills it, never left implied.

    ``chars_inspected`` is the third, separate question — how much of the extracted text the
    hidden-paint detector actually judged. A shortfall there is UNKNOWN, not a partial read, so it
    is a review FLAG (``inspection_incomplete``) rather than an error: the text did reach the model.
    """

    source: str
    unit: str
    units_total: int
    units_with_content: int
    units_with_ink: int
    chars_extracted: int
    chars_present: int
    chars_inspected: int
    repaired: bool = False
    protected: bool = False

    @property
    def inspection_incomplete(self) -> bool:
        """Text reached the model that the visibility check could not judge -> flag, never clean."""
        return self.chars_inspected < self.chars_extracted

    def verify(self) -> None:
        """Raise unless every character and every unit the container holds was accounted for.

        Order is by CAUSE, most specific first: the recruiter can act on "password-protected" (ask
        for an unlocked copy) but not on "could not read the file", and mislabelling the cause is
        its own wrong answer even when the outcome is correctly fail-closed.
        """
        if self.protected:
            raise ExtractionError(f"{self.source}: the file is password-protected")
        if self.repaired:
            raise ExtractionError(f"{self.source}: the file is damaged, so text may be missing")
        if self.chars_extracted < self.chars_present:
            raise ExtractionError(f"{self.source}: only part of the document could be read")
        if self.chars_extracted > self.chars_present:
            # Reading MORE than the container holds is its own wrong answer: a claim counted twice
            # is a claim repeated to the model, which biases an LLM judge toward "supported". An
            # over-count also silently buys the shortfall check headroom, so it is an error, not a
            # tolerated inequality (audit: a text box double-walked gave the tripwire 41 chars).
            raise ExtractionError(f"{self.source}: part of the document was read twice")
        unread = self.units_with_ink - self.units_with_content
        # A document that carries NO text at all is not PARTLY read: it keeps its own honest cause
        # (a scan), which the adapter raises. Only a mix of read and unread units is a partial.
        if self.units_with_content and unread > 0:
            raise ExtractionError(
                f"{self.source}: {unread} of {self.units_total} {self.unit} have no text layer"
            )


class DocumentParser(Protocol):
    def parse(self, data: bytes, filename: str) -> ParseResult: ...


@runtime_checkable
class RoutableParser(DocumentParser, Protocol):
    @property
    def SUPPORTED_SUFFIXES(self) -> frozenset[str]:
        """The file extensions this parser accepts, declared BY the parser so the routing table is
        BUILT from it rather than hand-copied beside it (R-ARCH-5, RegistryDocumentParser.
        from_parsers). Read-only, so a format adapter answers with a plain class attribute and a
        WRAPPER answers with the parser it wraps.

        Split from ``DocumentParser`` because parsing and being ROUTABLE are different capabilities:
        an in-process double a test hands straight to one collaborator never joins a routing table,
        and requiring it to declare extensions it does not have would be ceremony, not safety. Every
        parser this package ships declares them, and tests/contract/test_parser_accounting.py fails
        if one stops — that enforcement is behavioural, which is what makes it worth having.
        """
        ...
