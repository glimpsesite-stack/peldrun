# backend/omweb/automation/domain/support/__init__.py

"""Pure domain entities for the Support Application.

Four aggregates: ``Contact``, ``ContactIdentity``, ``Case``,
``CaseMessage``. All are frozen dataclasses with ``__post_init__``
validation -- no SQLAlchemy imports, no I/O. The same purity rule
as every other ``domain/`` subpackage (ADR-001).
"""
