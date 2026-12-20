# Coding-agent MCP adapter

This optional adapter exposes four MCP tools over stdio.

| MCP tool | Engine operation | Credential |
|---|---|---|
| `coding_memory_read` | `query` | Tier B |
| `coding_memory_write` | `ingest_episode` | Tier B |
| `coding_memory_refute` | `refute` | Tier B |
| `coding_memory_delete` | `delete` | Tier C |

Every engine request is a `POST` to `/v1/call`. The adapter has no engine or
database imports. Configure `CHRONAMIND_API_URL`,
`CHRONAMIND_TIER_B_TOKEN`, and `CHRONAMIND_TIER_C_TOKEN`, then run it from
`core/memory-engine` with

```bash
python -m adapters.coding_agent_mcp.server
```

The two token variables must contain different credentials provisioned for
their respective tiers. The adapter does not accept a tier from an MCP tool
request.

Delete is disabled unless the server is started with
`CHRONAMIND_DELETE_CONFIRMATION` set to an out-of-band confirmation value.
When enabled, the delete tool requires that value on every call and removes it
before sending the Tier C request. Repository content cannot enable the tool or
provide the confirmation value.
