"""Correlation ids for log tracing (ADR-0020).

A cross-cutting holder read by the logging filter and set at the request (HTTP) and job (batch)
boundaries. It lives in the application layer so an inbound adapter and the batch runner can both
import it without a reverse-layer dependency; the logging sink (bootstrap) imports it too. Default
"-" so a log line always has a value even outside any request/job.
"""

from __future__ import annotations

from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
job_id_var: ContextVar[str] = ContextVar("job_id", default="-")
