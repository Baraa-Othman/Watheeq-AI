"""Tests run without Firebase credentials: stub the Firestore client before app code imports it."""

import sys
import types

_stub = types.ModuleType("app.services.firestore_client")


def _no_db():
    raise RuntimeError("Firestore is not available in tests; patch the store instead")


_stub.get_db = _no_db
sys.modules.setdefault("app.services.firestore_client", _stub)
