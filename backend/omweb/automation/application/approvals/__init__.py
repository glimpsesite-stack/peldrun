# backend/omweb/automation/application/approvals/__init__.py

"""Approval lifecycle use cases.

``request_approval`` creates a pending approval with a
deterministically-computed expiry. The broker calls the lower-
level repository directly (it needs to be tight and atomic), so
this use case exists primarily for the Phase 15 API: "request
approval on my behalf, ahead of a run that will need it."

``decide_approval`` transitions a pending approval to approved
or denied. Called by the Phase 15 API when a human decides.
"""

from __future__ import annotations

from omweb.automation.application.approvals.decide import (
    decide_approval,
)
from omweb.automation.application.approvals.request import (
    request_approval,
)

__all__ = ["decide_approval", "request_approval"]
