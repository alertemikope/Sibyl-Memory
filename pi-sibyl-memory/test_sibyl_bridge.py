from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sibyl_bridge


class SibylBridgeTests(unittest.TestCase):
    def test_redacts_common_secrets_recursively(self) -> None:
        value = {
            "password": "password=super-secret",
            "nested": ["Bearer abcdefghijklmnopqrstuvwxyz"],
        }
        redacted = sibyl_bridge.redact_value(value)
        self.assertNotIn("super-secret", json.dumps(redacted))
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", json.dumps(redacted))
        self.assertIn("<redacted>", json.dumps(redacted))

    def test_roundtrip_and_incremental_backfill(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db_path = root / "memory.db"
            sessions = root / "sessions"
            session_dir = sessions / "project"
            session_dir.mkdir(parents=True)
            session_file = session_dir / "sample.jsonl"
            entries = [
                {
                    "type": "session",
                    "id": "session-1",
                    "cwd": "/tmp/project",
                    "title": "Sample",
                    "timestamp": "2026-07-24T00:00:00Z",
                },
                {
                    "type": "message",
                    "id": "user-1",
                    "timestamp": "2026-07-24T00:01:00Z",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "Remember atlas"}],
                    },
                },
                {
                    "type": "message",
                    "id": "assistant-1",
                    "timestamp": "2026-07-24T00:02:00Z",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Atlas remembered"}],
                    },
                },
            ]
            session_file.write_text(
                "\n".join(json.dumps(entry) for entry in entries) + "\n",
                encoding="utf-8",
            )

            env = {
                "SIBYL_MEMORY_DB": str(db_path),
                "SIBYL_MEMORY_LOCAL_UNCAPPED": "1",
            }
            with patch.dict(os.environ, env, clear=False):
                first = sibyl_bridge.op_backfill(
                    {"session_root": str(sessions), "force": False}
                )
                second = sibyl_bridge.op_backfill(
                    {"session_root": str(sessions), "force": False}
                )
                hits = sibyl_bridge.op_search({"query": "atlas", "limit": 10})

            self.assertEqual(first["files_scanned"], 1)
            self.assertEqual(first["messages"], 2)
            self.assertEqual(second["files_scanned"], 0)
            self.assertEqual(second["files_unchanged"], 1)
            self.assertGreaterEqual(len(hits["hits"]), 2)


if __name__ == "__main__":
    unittest.main()
