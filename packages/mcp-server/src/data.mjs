import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

const DEFAULT_API_BASE = 'https://freetokens.info/api/v1';
const DEFAULT_CACHE_TTL_MS = 5 * 60 * 1000;

export function createDataLoader(options = {}) {
  const apiBase = (options.apiBase || process.env.FREETOKEN_API_BASE || DEFAULT_API_BASE).replace(/\/+$/, '');
  const dataDir = options.dataDir || process.env.FREETOKEN_DATA_DIR || '';
  const ttlMs = Number.isFinite(options.ttlMs) ? options.ttlMs : DEFAULT_CACHE_TTL_MS;
  const fetchImpl = options.fetch || globalThis.fetch;

  const cache = new Map();

  async function readJson(filename) {
    const now = Date.now();
    const hit = cache.get(filename);
    if (hit && now - hit.fetchedAt < ttlMs) {
      return hit.value;
    }

    let parsed;
    if (dataDir) {
      const raw = await readFile(join(dataDir, filename), 'utf8');
      parsed = JSON.parse(raw);
    } else {
      const url = `${apiBase}/${filename}`;
      const res = await fetchImpl(url, {
        headers: { Accept: 'application/json', 'User-Agent': '@freetoken/mcp-server/0.1.0' },
        signal: AbortSignal.timeout(15000),
      });
      if (!res.ok) {
        throw new Error(`Failed to fetch ${url}: HTTP ${res.status}`);
      }
      parsed = await res.json();
    }

    cache.set(filename, { value: parsed, fetchedAt: now });
    return parsed;
  }

  return {
    async getPlatforms() {
      const raw = await readJson('platforms.json');
      return Array.isArray(raw) ? raw : Array.isArray(raw?.platforms) ? raw.platforms : [];
    },
    async getPricebook() {
      return readJson('pricebook.json');
    },
    async getMeta() {
      return readJson('meta.json');
    },
    clearCache() {
      cache.clear();
    },
  };
}
