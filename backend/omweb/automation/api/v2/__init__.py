# backend/omweb/automation/api/v2/__init__.py

"""V2 automation API package marker.

Empty by design — the package must exist so that ``api/v2/router.py``
is importable. The v2 router aggregates the v2 endpoint modules
(nodes, workflow graphs, execution events) under a common prefix
mounted by ``omweb.main``.
"""
