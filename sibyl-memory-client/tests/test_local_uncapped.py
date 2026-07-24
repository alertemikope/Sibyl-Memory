from pathlib import Path

import pytest

from sibyl_memory_client import CapExceededError, CapGate, MemoryClient, Storage, TierCache
from sibyl_memory_client.exceptions import ValidationError


def test_local_uncapped_env_bypasses_free_tier_cap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SIBYL_MEMORY_LOCAL_UNCAPPED", "1")
    server_calls: list[dict] = []

    def check_fn(url, payload, timeout=4.0):
        server_calls.append(payload)
        return {"ok": False, "tier": "free", "cap_bytes": 2 * 1024 * 1024}

    gate = CapGate(
        account_id=None,
        session_token=None,
        db_size_fn=lambda: 50 * 1024 * 1024,
        local_tier_hint="free",
        cache=TierCache(tmp_path / "tc.json"),
        check_fn=check_fn,
    )

    gate.check(proposed_delta_bytes=10 * 1024 * 1024)
    gate.check_total(60 * 1024 * 1024)
    gate.check_total_local(60 * 1024 * 1024)

    assert server_calls == []


def test_local_uncapped_env_bypasses_single_value_cap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SIBYL_MEMORY_LOCAL_UNCAPPED", "1")
    client = MemoryClient(
        storage=Storage(str(tmp_path / "memory.db")),
        tenant_id="alice",
        tier="free",
    )

    client.set_entity("blob", "large", {"text": "x" * (1024 * 1024 + 1)})

    assert client.get_entity("blob", "large")["body"]["text"].startswith("x")


def test_default_behavior_still_blocks_without_local_uncapped(tmp_path: Path) -> None:
    gate = CapGate(
        account_id=None,
        session_token=None,
        db_size_fn=lambda: 3 * 1024 * 1024,
        local_tier_hint="free",
        cache=TierCache(tmp_path / "tc.json"),
    )

    with pytest.raises(CapExceededError):
        gate.check(proposed_delta_bytes=1)


def test_default_behavior_still_rejects_single_oversized_value(
    tmp_path: Path,
) -> None:
    client = MemoryClient(
        storage=Storage(str(tmp_path / "memory.db")),
        tenant_id="alice",
        tier="free",
    )

    with pytest.raises(ValidationError):
        client.set_entity("blob", "large", {"text": "x" * (1024 * 1024 + 1)})
