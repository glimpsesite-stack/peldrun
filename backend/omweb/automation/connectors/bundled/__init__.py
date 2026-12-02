# backend/omweb/automation/connectors/bundled/__init__.py

"""Bundled connector packages shipped with the automation service.

Each subdirectory holds one connector package:

    telegram/    -- long-polling Telegram bot
    email-imap/  -- placeholder; email implementation lands in a
                    future batch (SMTP+IMAP is a larger surface).

The registry scans these directories at startup, validates each
manifest via ``connectors/manifest.py``, and records the package
in ``connector_packages`` with ``source="bundled"``. Bundled
packages are trusted by construction -- their ``source_hash``
matches the value Automation installed, so the supervisor's
hash-mismatch guard never trips on them.
"""
