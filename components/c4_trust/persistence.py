"""C4 durable security-state persistence abstraction.

The cryptographic gate depends on two pieces of mutable security state:

- :class:`components.c4_trust.registry.DeviceRegistry` — device identity,
  authorized zone, certificate lifecycle (ACTIVE / REVOKED / SUPERSEDED).
- :class:`components.c4_trust.replay_guard.ReplayGuard` — packet-id
  idempotency index and per-session sequence high-water marks.

Both are in-memory by default (development milestone). This module defines
the component-owned persistence boundary so Core can plug in the approved
database backend (see ``experiments/c4/DB_MIGRATION_PROPOSAL.md``) without
changing gate or service code.

Design
------
- ``SecurityStateStore`` is a minimal key-value persistence port:
  ``load()`` returns the last saved JSON-serializable snapshot (or None),
  ``save(state)`` persists it atomically within the caller's transaction
  boundary when the backend supports one.
- :func:`snapshot_security_state` / :func:`restore_security_state` combine
  registry + replay-guard snapshots into one versioned document.
- :class:`InMemorySecurityStateStore` and :class:`FileSecurityStateStore`
  are reference implementations for development and tests. They are NOT
  production durability — a process crash loses in-memory state, and the
  file store is single-process only.
- The Postgres-backed store is intentionally NOT implemented here: it
  requires the Core-approved schema (four proposed tables). Core owns the
  migration; C4 owns this interface.

Security notes
--------------
- Snapshots contain public certificate PEMs and non-secret metadata only.
  No private keys, passwords or tokens may ever be stored.
- ``restore_security_state`` fails closed: malformed or version-mismatched
  state raises :class:`SecurityStateError` instead of partially restoring.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Protocol

from components.c4_trust.registry import DeviceRegistry, RegistryError
from components.c4_trust.replay_guard import ReplayGuard

SECURITY_STATE_VERSION = 1


class SecurityStateError(Exception):
    """Raised when security state cannot be saved or restored safely."""


class SecurityStateStore(Protocol):
    """Persistence port for the combined C4 security-state snapshot.

    Implementations must guarantee that ``save`` is atomic with respect to
    readers (callers that need transactionality with evidence writes should
    use a store bound to the same DB session — see DB_MIGRATION_PROPOSAL).
    """

    def load(self) -> dict[str, Any] | None:
        """Return the stored snapshot dict, or None if none exists."""
        ...

    def save(self, state: dict[str, Any]) -> None:
        """Persist the snapshot atomically. Raise on failure."""
        ...


class InMemorySecurityStateStore:
    """Reference store for tests/dev. Does NOT survive process restart."""

    def __init__(self) -> None:
        self._state: dict[str, Any] | None = None

    def load(self) -> dict[str, Any] | None:
        if self._state is None:
            return None
        return json.loads(json.dumps(self._state))  # defensive copy

    def save(self, state: dict[str, Any]) -> None:
        self._state = json.loads(json.dumps(state))


class FileSecurityStateStore:
    """Single-process JSON-file store for local development/demos.

    Writes are atomic (temp file + os.replace). Suitable for developer
    machines only — NOT for concurrent or production use.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def load(self) -> dict[str, Any] | None:
        if not self._path.exists():
            return None
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SecurityStateError(
                f"cannot read security state file: {exc}"
            ) from exc

    def save(self, state: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(self._path.parent), suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, sort_keys=True)
            os.replace(tmp, self._path)
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise SecurityStateError(
                f"cannot write security state file: {exc}"
            ) from exc


# ---------------------------------------------------------------------------
# Combined snapshot helpers
# ---------------------------------------------------------------------------


def snapshot_security_state(
    registry: DeviceRegistry, replay_guard: ReplayGuard
) -> dict[str, Any]:
    """Build the combined, versioned security-state snapshot."""
    return {
        "version": SECURITY_STATE_VERSION,
        "registry": registry.export_state(),
        "replay": replay_guard.export_state(),
    }


def restore_security_state(
    state: dict[str, Any],
    registry: DeviceRegistry,
    replay_guard: ReplayGuard,
) -> None:
    """Restore registry + replay state from a snapshot.

    Fails closed: any structural problem raises before mutating either
    component where possible. ``DeviceRegistry.import_state`` requires an
    empty registry; ``ReplayGuard.import_state`` replaces replay state.
    """
    if not isinstance(state, dict):
        raise SecurityStateError("security state must be a dict")
    if state.get("version") != SECURITY_STATE_VERSION:
        raise SecurityStateError("unsupported security state version")
    registry_state = state.get("registry")
    replay_state = state.get("replay")
    if not isinstance(registry_state, dict) or not isinstance(
        replay_state, dict
    ):
        raise SecurityStateError("security state missing components")
    try:
        registry.import_state(registry_state)
    except RegistryError as exc:
        raise SecurityStateError(f"registry restore failed: {exc}") from exc
    replay_guard.import_state(replay_state)


def load_security_state(
    store: SecurityStateStore,
    registry: DeviceRegistry,
    replay_guard: ReplayGuard,
) -> bool:
    """Load persisted state into fresh components. Returns True if a
    snapshot existed and was restored; False if the store was empty."""
    state = store.load()
    if state is None:
        return False
    restore_security_state(state, registry, replay_guard)
    return True


def save_security_state(
    store: SecurityStateStore,
    registry: DeviceRegistry,
    replay_guard: ReplayGuard,
) -> None:
    """Persist the combined snapshot. Store errors propagate (fail closed:
    callers must not continue as if durable state was saved)."""
    store.save(snapshot_security_state(registry, replay_guard))
