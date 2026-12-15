# openspan03-mcp

An [MCP](https://modelcontextprotocol.io) server for Open-Span-03: it lets an AI agent add streams, ask
plain-English questions, read and wait for answers, fetch frames and search memory. It is a thin
client of the Open-Span-03 HTTP API and WebSocket (it needs nothing else from the repository).

Open-Span-03 is an unofficial, independent project: not affiliated with Respan, the maker of Span-03.

```
pipx install ./clients/mcp          # from a checkout of the repository
OPENSPAN03_URL=http://open-span-03.example:8600 OPENSPAN03_API_TOKEN_FILE=~/.openspan03-token openspan03-mcp
```

Setup, every tool, configuration for Claude Desktop and Claude Code, read-only mode and limits:
[docs/mcp.md](../../docs/mcp.md).
