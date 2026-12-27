"""Typed adapter errors safe to surface verbatim to users.

``datasource_service._friendly_test_error`` masks raw driver exceptions to
avoid leaking hosts, ports, or credentials. Adapters raise
:class:`WarehouseCapabilityError` for tripl-authored capability or
configuration messages that operators can act on verbatim. Subclasses
``ValueError`` so ``except ValueError`` handlers keep working.
"""

from __future__ import annotations


class WarehouseCapabilityError(ValueError):
    """The warehouse cannot support a required capability, or is misconfigured.

    The message is authored by tripl (never a driver string), carries no host, port
    or credential, and is surfaced to the user unchanged.
    """
