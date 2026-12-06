# backend/omweb/automation/builtins/integrations/__init__.py

"""Built-in integration nodes (external service calls).

Each subpackage (``http/``, ``telegram/``, ``email/``, ``ai/``)
declares one or more node definitions and their executors. The
canonical registration entry point is a ``register_<vendor>_nodes``
function in each subpackage's ``__init__.py``.

The parent ``builtins/__init__.py`` (or ``main.py``) calls each
registration function exactly once at startup.
"""
