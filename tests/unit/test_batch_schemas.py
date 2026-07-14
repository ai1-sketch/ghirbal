"""batch_status_to_out is a pure snapshot->DTO mapper: one out-item per in-item (INV-5),

a band summary exactly when the CV was scored, and a fail-closed None percent stays None (INV-4).
"""

from __future__ import annotations

from ghirbal.adapters.inbound.http.schemas import batch_status_to_out
from ghirbal.application.use_cases.batch_runner import BatchJobSnapshot
from ghirbal.application.use_cases.batch_score import BandSummary, BatchItem, BatchResult


def _snap(items: tuple[BatchItem, ...], status: str = "done") -> BatchJobSnapshot:
    return BatchJobSnapshot(
        total=len(items), done=len(items), status=status, result=BatchResult(items)
    )


def test_maps_one_out_item_per_in_item_preserving_order() -> None:
    items = (
        BatchItem("a", "a.txt", "sc-a", None, BandSummary(80.0, False, False)),
        BatchItem("b", "b.txt", None, "unreadable", None),  # an error row
        BatchItem("c", "c.txt", "sc-c", None, BandSummary(None, True, True)),  # fail-closed
    )
    out = batch_status_to_out(_snap(items))

    assert [o.cv_id for o in out.items] == ["a", "b", "c"]  # same order, nothing filtered (INV-5)
    assert out.items[0].summary is not None and out.items[0].summary.percent == 80.0
    assert out.items[1].summary is None and out.items[1].error == "unreadable"  # summary iff scored
    assert out.items[2].summary is not None
    assert out.items[2].summary.percent is None  # fail-closed stays None, not 0 (INV-4)


def test_running_snapshot_with_no_result_has_no_items() -> None:
    out = batch_status_to_out(BatchJobSnapshot(total=3, done=1, status="running", result=None))
    assert out.status == "running"
    assert out.items == []
