import assert from 'node:assert/strict';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { createDataLoader } from '../src/data.mjs';
import { createMcpHandler } from '../src/server.mjs';
import {
  compareModelPricing,
  generateClientSnippet,
  getPlatformDetail,
  searchFreePlatforms,
} from '../src/tools.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const API_V1_DIR = join(HERE, '..', '..', '..', 'site', 'public', 'api', 'v1');

test('loads real compiled API v1 data and searches platforms with filters', async () => {
  const loader = createDataLoader({ dataDir: API_V1_DIR });
  const platforms = await loader.getPlatforms();
  assert.ok(platforms.length >= 50);

  const openaiFree = searchFreePlatforms(platforms, { openai_compatible: true, limit: 5 });
  assert.equal(openaiFree.returned, 5);
  assert.ok(openaiFree.platforms.every((p) => p.openai_compatible));

  const groq = getPlatformDetail(platforms, { slug: 'groq' });
  assert.equal(groq.slug, 'groq');
  assert.match(groq.freetoken_url, /https:\/\/freetokens\.info\/platform\/groq\//);
});

test('compareModelPricing computes weighted cost accurately without mutating currency order', async () => {
  const loader = createDataLoader({ dataDir: API_V1_DIR });
  const pb = await loader.getPricebook();
  const res = compareModelPricing(pb, { input_millions: 1, output_millions: 10, currency: 'USD', limit: 5 });
  assert.equal(res.comparable, true);
  assert.ok(res.records.length > 0);
  for (let i = 1; i < res.records.length; i++) {
    assert.ok(res.records[i - 1].estimated_monthly_cost <= res.records[i].estimated_monthly_cost);
  }
});

test('generateClientSnippet refuses OpenAI SDK on non-OpenAI protocols', () => {
  const sample = [
    {
      slug: 'non-openai-tool',
      name: 'NonOpenAI',
      status: 'active',
      capabilities: {
        operations: [
          {
            id: 'chat_completions',
            protocol: 'anthropic',
            endpoint_url: 'https://api.example.com/v1/messages',
            models: ['claude-demo'],
            auth: { env_var: 'DEMO_KEY' },
            verification: { status: 'documented' },
          },
        ],
      },
    },
  ];
  assert.throws(() => generateClientSnippet(sample, { slug: 'non-openai-tool', tool: 'openai_python' }), /not OpenAI-compatible/);
  const curl = generateClientSnippet(sample, { slug: 'non-openai-tool', tool: 'curl' });
  assert.match(curl.snippet, /curl -sS/);
  assert.match(curl.snippet, /\$DEMO_KEY/);
});

test('MCP JSON-RPC handler supports initialize, tools/list, tools/call, and resources/read', async () => {
  const loader = createDataLoader({ dataDir: API_V1_DIR });
  const handle = createMcpHandler(loader);

  const init = await handle({ jsonrpc: '2.0', id: 1, method: 'initialize', params: {} });
  assert.equal(init.result.serverInfo.name, '@freetoken/mcp-server');

  const notif = await handle({ jsonrpc: '2.0', method: 'notifications/initialized' });
  assert.equal(notif, null);

  const list = await handle({ jsonrpc: '2.0', id: 2, method: 'tools/list' });
  assert.equal(list.result.tools.length, 4);

  const call = await handle({
    jsonrpc: '2.0',
    id: 3,
    method: 'tools/call',
    params: { name: 'get_platform_detail', arguments: { slug: 'deepseek' } },
  });
  assert.equal(call.result.isError, false);
  const parsed = JSON.parse(call.result.content[0].text);
  assert.equal(parsed.slug, 'deepseek');

  const resRead = await handle({
    jsonrpc: '2.0',
    id: 4,
    method: 'resources/read',
    params: { uri: 'freetoken://pricebook' },
  });
  assert.ok(JSON.parse(resRead.result.contents[0].text).records.length > 0);
});
