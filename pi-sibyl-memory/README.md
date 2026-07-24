# Pi Sibyl Memory

Native Pi extension for the local-first Sibyl Memory engine.

It keeps Sibyl as the canonical store while adding the lifecycle behavior that
generic MCP integrations do not provide:

- relevant recall before every Pi agent run;
- deterministic raw turn capture after every completed turn;
- incremental indexing of existing Pi JSONL sessions;
- compaction checkpoint capture without owning or cancelling compaction;
- explicit `sibyl_search`, `sibyl_recall`, `sibyl_remember`, and `sibyl_state`
  tools;
- optional durable-fact extraction through a local OMLX OpenAI-compatible
  endpoint, only after a complete multi-turn batch.

Stored memory is treated as untrusted historical data. It is fenced in the
system prompt and never allowed to replace current instructions. Common secret
shapes are redacted before persistence.

## Local installation

```bash
/opt/homebrew/bin/python3 -m pip install -e ../sibyl-memory-client
pi install /absolute/path/to/pi-sibyl-memory
```

The extension reads `~/.pi/agent/pi-sibyl-memory.json`. Its default database is
`~/.sibyl-memory/memory.db`, and the local uncapped fork mode is enabled only
for bridge subprocesses.

## Commands

- `/sibyl-status`
- `/sibyl-recall <query>`
- `/sibyl-backfill`

## Tests

```bash
npm install
npm run check
```
