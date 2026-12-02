# `@freetoken/mcp-server`

Zero-dependency Model Context Protocol (MCP) server for **FreeToken** (`freetokens.info`). Lets AI coding assistants (Claude Code, Cursor, Windsurf, OpenClaw) query verified free AI API quotas, compare model pricing, and generate safe client snippets directly inside your IDE.

## Tools

1. `search_free_platforms`: Filter verified platforms by `no_card`, `no_phone`, `openai_compatible`, `live_verified`, `category`, or `query`.
2. `get_platform_detail`: Fetch complete verified quota, registration requirements, base URL, models, and evidence links for a `slug`.
3. `compare_model_pricing`: Rank models in `pricebook.json` by estimated monthly cost (`input_millions`, `output_millions`, `mode`, `currency`).
4. `generate_client_snippet`: Output minimal `curl`, `openai_python`, or `openai_node` code (refuses OpenAI SDK snippets for non-OpenAI protocols).

## Usage in Cursor / Claude Code

```json
{
  "mcpServers": {
    "freetoken": {
      "command": "node",
      "args": ["/path/to/freetoken/packages/mcp-server/bin/freetoken-mcp.mjs"]
    }
  }
}
```

### Environment Variables

- `FREETOKEN_API_BASE` (optional): Defaults to `https://freetokens.info/api/v1`.
- `FREETOKEN_DATA_DIR` (optional): Point to a local `site/public/api/v1` directory for offline use.
