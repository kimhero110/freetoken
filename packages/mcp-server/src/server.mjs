import readline from 'node:readline';
import { createDataLoader } from './data.mjs';
import {
  TOOL_DEFINITIONS,
  compareModelPricing,
  generateClientSnippet,
  getPlatformDetail,
  searchFreePlatforms,
} from './tools.mjs';

const SERVER_INFO = {
  name: '@freetoken/mcp-server',
  version: '0.1.0',
};

const SUPPORTED_PROTOCOL_VERSION = '2024-11-05';

export function createMcpHandler(loader = createDataLoader()) {
  async function handleToolCall(name, args = {}) {
    if (name === 'search_free_platforms') {
      const platforms = await loader.getPlatforms();
      return searchFreePlatforms(platforms, args);
    }
    if (name === 'get_platform_detail') {
      const platforms = await loader.getPlatforms();
      return getPlatformDetail(platforms, args);
    }
    if (name === 'compare_model_pricing') {
      const pricebook = await loader.getPricebook();
      return compareModelPricing(pricebook, args);
    }
    if (name === 'generate_client_snippet') {
      const platforms = await loader.getPlatforms();
      return generateClientSnippet(platforms, args);
    }
    throw new Error(`Unknown tool: ${name}`);
  }

  return async function handleMessage(msg) {
    if (!msg || typeof msg !== 'object') {
      return { jsonrpc: '2.0', id: null, error: { code: -32600, message: 'Invalid Request' } };
    }
    const { id, method, params } = msg;
    // Notifications (no id) do not receive a JSON-RPC response.
    if (id === undefined || id === null) {
      return null;
    }

    try {
      if (method === 'initialize') {
        return {
          jsonrpc: '2.0',
          id,
          result: {
            protocolVersion: SUPPORTED_PROTOCOL_VERSION,
            capabilities: {
              tools: { listChanged: false },
              resources: { subscribe: false, listChanged: false },
            },
            serverInfo: SERVER_INFO,
          },
        };
      }
      if (method === 'ping') {
        return { jsonrpc: '2.0', id, result: {} };
      }
      if (method === 'tools/list') {
        return { jsonrpc: '2.0', id, result: { tools: TOOL_DEFINITIONS } };
      }
      if (method === 'tools/call') {
        const name = params?.name;
        const args = params?.arguments || {};
        try {
          const data = await handleToolCall(name, args);
          return {
            jsonrpc: '2.0',
            id,
            result: {
              content: [{ type: 'text', text: JSON.stringify(data, null, 2) }],
              isError: false,
            },
          };
        } catch (err) {
          return {
            jsonrpc: '2.0',
            id,
            result: {
              content: [{ type: 'text', text: String(err?.message || err) }],
              isError: true,
            },
          };
        }
      }
      if (method === 'resources/list') {
        return {
          jsonrpc: '2.0',
          id,
          result: {
            resources: [
              {
                uri: 'freetoken://platforms',
                name: 'FreeToken Verified Platforms Catalog',
                mimeType: 'application/json',
              },
              {
                uri: 'freetoken://pricebook',
                name: 'FreeToken Verified Model Pricebook',
                mimeType: 'application/json',
              },
            ],
          },
        };
      }
      if (method === 'resources/read') {
        const uri = params?.uri;
        if (uri === 'freetoken://platforms') {
          const platforms = await loader.getPlatforms();
          return {
            jsonrpc: '2.0',
            id,
            result: {
              contents: [{ uri, mimeType: 'application/json', text: JSON.stringify(platforms, null, 2) }],
            },
          };
        }
        if (uri === 'freetoken://pricebook') {
          const pricebook = await loader.getPricebook();
          return {
            jsonrpc: '2.0',
            id,
            result: {
              contents: [{ uri, mimeType: 'application/json', text: JSON.stringify(pricebook, null, 2) }],
            },
          };
        }
        return { jsonrpc: '2.0', id, error: { code: -32002, message: `Resource not found: ${uri}` } };
      }

      return { jsonrpc: '2.0', id, error: { code: -32601, message: `Method not found: ${method}` } };
    } catch (err) {
      return { jsonrpc: '2.0', id, error: { code: -32603, message: String(err?.message || err) } };
    }
  };
}

export function startStdioServer(loader = createDataLoader()) {
  const handleMessage = createMcpHandler(loader);
  const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on('line', async (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    let parsed;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      process.stdout.write(
        `${JSON.stringify({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } })}\n`,
      );
      return;
    }
    const response = await handleMessage(parsed);
    if (response !== null) {
      process.stdout.write(`${JSON.stringify(response)}\n`);
    }
  });
  return rl;
}
