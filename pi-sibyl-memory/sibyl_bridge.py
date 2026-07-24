#!/usr/bin/env python3
"""Small JSON-over-stdio bridge between Pi and Sibyl Memory.

The process performs one operation and exits. This deliberately avoids a
second long-running daemon while preserving SQLite's local-first behavior.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from sibyl_memory_client import DEFAULT_TENANT, MemoryClient


SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|passwd|secret)"
        r"(\s*[:=]\s*)([^\s,;\"']+)"
    ),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"\b(?:sk|ghp|github_pat|xox[baprs])[-_A-Za-z0-9]{12,}\b"),
    re.compile(
        r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----.*?"
        r"-----END [A-Z0-9 ]+PRIVATE KEY-----",
        re.DOTALL,
    ),
)


def redact_text(value: str) -> str:
    redacted = value
    redacted = SECRET_PATTERNS[0].sub(
        lambda match: f"{match.group(1)}{match.group(2)}<redacted>",
        redacted,
    )
    for pattern in SECRET_PATTERNS[1:]:
        redacted = pattern.sub("<redacted>", redacted)
    return redacted


def redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): redact_value(item) for key, item in value.items()}
    return value


def extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    chunks: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            chunks.append(part["text"])
    return "\n".join(chunks)


def _client() -> MemoryClient:
    db_path = os.environ.get(
        "SIBYL_MEMORY_DB",
        str(Path.home() / ".sibyl-memory" / "memory.db"),
    )
    tenant_id = os.environ.get("SIBYL_MEMORY_TENANT", DEFAULT_TENANT)
    return MemoryClient.local(db_path, tenant_id=tenant_id, tier="free")


def _close(client: MemoryClient) -> None:
    client.storage.close()


def _json_safe_body(value: Any) -> dict[str, Any] | list[Any]:
    value = redact_value(value)
    if isinstance(value, (dict, list)):
        return value
    return {"text": value}


def _session_metadata(entries: list[dict[str, Any]], path: Path) -> dict[str, Any]:
    first = entries[0] if entries else {}
    title = first.get("title")
    for entry in entries:
        if entry.get("type") in {"title", "title_change"} and entry.get("title"):
            title = entry["title"]
    return {
        "session_id": first.get("id") or path.stem,
        "session_file": str(path),
        "cwd": first.get("cwd"),
        "title": title,
        "timestamp": first.get("timestamp"),
        "source": "pi-jsonl",
    }


def _stable_name(session_id: str, entry: dict[str, Any], index: int) -> str:
    entry_id = entry.get("id")
    if isinstance(entry_id, str) and entry_id:
        return f"{session_id}:{entry_id}"
    digest = hashlib.sha256(
        json.dumps(entry, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:20]
    return f"{session_id}:{index}:{digest}"


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                entries.append(value)
    return entries


def _index_session(
    client: MemoryClient,
    path: Path,
) -> dict[str, int]:
    entries = _load_jsonl(path)
    if not entries:
        return {"sessions": 0, "messages": 0, "compactions": 0, "custom": 0}

    metadata = _session_metadata(entries, path)
    session_id = str(metadata["session_id"])
    client.set_entity("pi_session", session_id, _json_safe_body(metadata))

    counts = {"sessions": 1, "messages": 0, "compactions": 0, "custom": 0}
    for index, entry in enumerate(entries):
        entry_type = entry.get("type")
        name = _stable_name(session_id, entry, index)
        if entry_type == "message":
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role not in {"user", "assistant"}:
                continue
            text = extract_text(message.get("content"))
            if not text.strip():
                continue
            body = {
                "session_id": session_id,
                "session_file": str(path),
                "cwd": metadata.get("cwd"),
                "title": metadata.get("title"),
                "role": role,
                "timestamp": entry.get("timestamp"),
                "text": text,
                "source": "pi-jsonl",
            }
            client.set_entity("pi_message", name, _json_safe_body(body))
            counts["messages"] += 1
        elif entry_type == "compaction":
            summary = entry.get("summary")
            if not isinstance(summary, str) or not summary.strip():
                continue
            body = {
                "session_id": session_id,
                "cwd": metadata.get("cwd"),
                "title": metadata.get("title"),
                "timestamp": entry.get("timestamp"),
                "summary": summary,
                "details": entry.get("details"),
                "source": "pi-jsonl",
            }
            client.set_entity("pi_compaction", name, _json_safe_body(body))
            counts["compactions"] += 1
        elif entry_type == "custom":
            custom_type = entry.get("customType")
            if not isinstance(custom_type, str) or not custom_type:
                continue
            body = {
                "session_id": session_id,
                "cwd": metadata.get("cwd"),
                "title": metadata.get("title"),
                "timestamp": entry.get("timestamp"),
                "custom_type": custom_type,
                "data": entry.get("data"),
                "source": "pi-jsonl",
            }
            client.set_entity("pi_custom", name, _json_safe_body(body))
            counts["custom"] += 1
    return counts


def op_status(_request: dict[str, Any]) -> dict[str, Any]:
    client = _client()
    try:
        db_path = Path(client.storage.db_path)
        return {
            "ok": True,
            "db_path": str(db_path),
            "schema_version": client.schema_version(),
            "tenant_id": client.get_tenant(),
            "entities": client.storage.count_rows("entities", client.get_tenant()),
            "states": client.storage.count_rows(
                "state_documents",
                client.get_tenant(),
            ),
            "journal": client.storage.count_rows(
                "journal_events",
                client.get_tenant(),
            ),
            "references": client.storage.count_rows(
                "reference_documents",
                client.get_tenant(),
            ),
            "size_bytes": sum(
                candidate.stat().st_size
                for candidate in (
                    db_path,
                    Path(f"{db_path}-wal"),
                    Path(f"{db_path}-shm"),
                )
                if candidate.exists()
            ),
            "local_uncapped": os.environ.get(
                "SIBYL_MEMORY_LOCAL_UNCAPPED",
                "",
            ).lower()
            in {"1", "true", "yes", "on"},
        }
    finally:
        _close(client)


def op_search(request: dict[str, Any]) -> dict[str, Any]:
    query = str(request.get("query") or "").strip()
    if not query:
        return {"ok": True, "hits": []}
    limit = max(1, min(int(request.get("limit", 8)), 50))
    client = _client()
    try:
        return {"ok": True, "hits": client.search(query, limit=limit)}
    finally:
        _close(client)


def op_recall(request: dict[str, Any]) -> dict[str, Any]:
    client = _client()
    try:
        entity = client.get_entity(
            str(request["category"]),
            str(request["name"]),
        )
        return {"ok": True, "entity": entity}
    finally:
        _close(client)


def op_remember(request: dict[str, Any]) -> dict[str, Any]:
    client = _client()
    try:
        entity = client.set_entity(
            str(request["category"]),
            str(request["name"]),
            _json_safe_body(request.get("body")),
            status=request.get("status"),
        )
        return {"ok": True, "entity": entity}
    finally:
        _close(client)


def op_remember_batch(request: dict[str, Any]) -> dict[str, Any]:
    memories = request.get("memories")
    if not isinstance(memories, list):
        raise ValueError("memories must be a list")
    client = _client()
    stored: list[dict[str, str]] = []
    try:
        for item in memories[:50]:
            if not isinstance(item, dict):
                continue
            category = str(item.get("category") or "").strip()
            name = str(item.get("name") or "").strip()
            if not category or not name:
                continue
            client.set_entity(
                category,
                name,
                _json_safe_body(item.get("body")),
                status=item.get("status"),
            )
            stored.append({"category": category, "name": name})
        return {"ok": True, "stored": stored}
    finally:
        _close(client)


def op_state(request: dict[str, Any]) -> dict[str, Any]:
    action = request.get("action")
    key = str(request["key"])
    client = _client()
    try:
        if action == "get":
            return {"ok": True, "state": client.get_state(key)}
        if action == "set":
            client.set_state(key, _json_safe_body(request.get("body")))
            return {"ok": True, "state": client.get_state(key)}
        raise ValueError("action must be get or set")
    finally:
        _close(client)


def op_capture_turn(request: dict[str, Any]) -> dict[str, Any]:
    session_id = str(request["session_id"])
    turn_index = int(request["turn_index"])
    body = {
        "session_id": session_id,
        "session_file": request.get("session_file"),
        "cwd": request.get("cwd"),
        "title": request.get("title"),
        "turn_index": turn_index,
        "timestamp": request.get("timestamp"),
        "user": request.get("user"),
        "assistant": request.get("assistant"),
        "source": "pi-live",
    }
    return op_remember(
        {
            "category": "pi_turn",
            "name": f"{session_id}:{turn_index}",
            "body": body,
        }
    )


def op_backfill(request: dict[str, Any]) -> dict[str, Any]:
    session_root = Path(
        str(
            request.get("session_root")
            or Path.home() / ".pi" / "agent" / "sessions"
        )
    ).expanduser()
    force = bool(request.get("force", False))
    client = _client()
    try:
        state_key = "pi_sibyl_backfill_index_v1"
        previous = client.get_state(state_key)
        previous_files: dict[str, int] = {}
        if previous and isinstance(previous.get("body"), dict):
            raw_files = previous["body"].get("files", {})
            if isinstance(raw_files, dict):
                previous_files = {
                    str(path): int(mtime)
                    for path, mtime in raw_files.items()
                    if isinstance(mtime, (int, float))
                }

        current_files: dict[str, int] = {}
        totals = {
            "files_scanned": 0,
            "files_unchanged": 0,
            "sessions": 0,
            "messages": 0,
            "compactions": 0,
            "custom": 0,
        }
        for path in sorted(session_root.rglob("*.jsonl")):
            resolved = str(path.resolve())
            mtime = path.stat().st_mtime_ns
            current_files[resolved] = mtime
            if not force and previous_files.get(resolved) == mtime:
                totals["files_unchanged"] += 1
                continue
            counts = _index_session(client, path)
            totals["files_scanned"] += 1
            for key, value in counts.items():
                totals[key] += value

        client.set_state(
            state_key,
            {
                "files": current_files,
                "session_root": str(session_root),
                "format": 1,
            },
        )
        return {"ok": True, **totals}
    finally:
        _close(client)


OPERATIONS = {
    "status": op_status,
    "search": op_search,
    "recall": op_recall,
    "remember": op_remember,
    "remember_batch": op_remember_batch,
    "state": op_state,
    "capture_turn": op_capture_turn,
    "backfill": op_backfill,
}


def dispatch(request: dict[str, Any]) -> dict[str, Any]:
    operation = request.get("op")
    if operation not in OPERATIONS:
        raise ValueError(f"unknown operation: {operation!r}")
    return OPERATIONS[operation](request)


def main() -> int:
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("request must be a JSON object")
        result = dispatch(request)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as error:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": f"{type(error).__name__}: {error}",
                },
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
