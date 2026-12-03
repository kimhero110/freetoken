export const TOOL_DEFINITIONS = [
  {
    name: 'search_free_platforms',
    description:
      'Search FreeToken verified AI platforms by free-tier constraints (no credit card, no phone, OpenAI-compatible, live-probed, category, or keyword).',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string', description: 'Optional keyword matching slug, name, intro, or model.' },
        category: { type: 'string', description: 'Optional category filter (e.g. 国内主流, 海外主流, 聚合路由).' },
        no_card: { type: 'boolean', description: 'If true, only return platforms where card is not_required.' },
        no_phone: { type: 'boolean', description: 'If true, only return platforms where phone is not_required.' },
        openai_compatible: { type: 'boolean', description: 'If true, only return platforms supporting OpenAI chat_completions protocol.' },
        live_verified: { type: 'boolean', description: 'If true, only return platforms with at least one live-probed operation.' },
        include_expired: { type: 'boolean', description: 'Include expired/unverified platforms (default false).' },
        limit: { type: 'integer', minimum: 1, maximum: 50, description: 'Max results to return (default 10).' },
      },
      additionalProperties: false,
    },
  },
  {
    name: 'get_platform_detail',
    description:
      'Get full verified quota, registration requirements, API base URL, models, env var name, and evidence URLs for a FreeToken platform slug.',
    inputSchema: {
      type: 'object',
      properties: {
        slug: { type: 'string', description: 'Platform slug (e.g. deepseek, groq, openrouter, siliconflow).' },
      },
      required: ['slug'],
      additionalProperties: false,
    },
  },
  {
    name: 'compare_model_pricing',
    description:
      'Estimate and rank monthly API cost across verified pricebook records for a given monthly input/output token volume (in millions).',
    inputSchema: {
      type: 'object',
      properties: {
        input_millions: { type: 'number', minimum: 0, description: 'Monthly input volume in millions of tokens (default 10).' },
        output_millions: { type: 'number', minimum: 0, description: 'Monthly output volume in millions of tokens (default 2).' },
        currency: { type: 'string', description: 'Filter by currency (e.g. USD, CNY). Never ranks across mixed currencies.' },
        mode: { type: 'string', enum: ['peak', 'offpeak'], description: 'Pricing window: peak (default) or offpeak.' },
        limit: { type: 'integer', minimum: 1, maximum: 30, description: 'Max ranked rows to return (default 10).' },
      },
      additionalProperties: false,
    },
  },
  {
    name: 'generate_client_snippet',
    description:
      'Generate a ready-to-run minimal client snippet (curl, openai_python, or openai_node) for a verified FreeToken platform. Refuses OpenAI SDK snippets for non-OpenAI protocols.',
    inputSchema: {
      type: 'object',
      properties: {
        slug: { type: 'string', description: 'Platform slug (e.g. groq, deepseek, openrouter).' },
        tool: { type: 'string', enum: ['curl', 'openai_python', 'openai_node'], description: 'Target client format (default curl).' },
        model: { type: 'string', description: 'Optional model override; defaults to first verified free model.' },
      },
      required: ['slug'],
      additionalProperties: false,
    },
  },
];

function isOpenAICompatible(platform) {
  const ops = platform?.capabilities?.operations || [];
  if (ops.some((op) => op.protocol === 'openai' && op.id === 'chat_completions')) {
    return true;
  }
  return Array.isArray(platform?.tags) && platform.tags.includes('OpenAI兼容');
}

function hasLiveOperation(platform) {
  const ops = platform?.capabilities?.operations || [];
  return ops.some((op) => op?.verification?.status === 'live');
}

export function searchFreePlatforms(platforms, args = {}) {
  const query = String(args.query || '').trim().toLowerCase();
  const category = String(args.category || '').trim();
  const includeExpired = Boolean(args.include_expired);
  const limit = Math.max(1, Math.min(50, Number(args.limit || 10)));

  const matched = platforms.filter((p) => {
    if (!p || !p.slug) return false;
    if (!includeExpired && p.status !== 'active') return false;
    if (category && p.category !== category) return false;
    if (args.no_card && p.requirements?.card !== 'not_required' && p.verification_parsed?.requires_card !== false) {
      return false;
    }
    if (args.no_phone && p.requirements?.phone !== 'not_required' && p.verification_parsed?.requires_phone !== false) {
      return false;
    }
    if (args.openai_compatible && !isOpenAICompatible(p)) return false;
    if (args.live_verified && !hasLiveOperation(p)) return false;
    if (query) {
      const hay = [
        p.slug,
        p.name,
        p.name_en,
        p.intro,
        p.intro_en,
        ...(p.free_models || []),
        ...(p.tags || []),
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const sorted = [...matched].sort((a, b) => {
    const liveDiff = Number(hasLiveOperation(b)) - Number(hasLiveOperation(a));
    if (liveDiff !== 0) return liveDiff;
    return String(b.last_verified || '').localeCompare(String(a.last_verified || ''));
  });

  return {
    total_matched: sorted.length,
    returned: Math.min(limit, sorted.length),
    platforms: sorted.slice(0, limit).map((p) => ({
      slug: p.slug,
      name: p.name,
      category: p.category,
      status: p.status,
      last_verified: p.last_verified || null,
      free_quota: p.free_quota || null,
      openai_compatible: isOpenAICompatible(p),
      live_verified: hasLiveOperation(p),
      requirements: p.requirements || null,
      free_models: (p.free_models || []).slice(0, 5),
      url: `https://freetokens.info/platform/${p.slug}/`,
    })),
  };
}

export function getPlatformDetail(platforms, args = {}) {
  const slug = String(args.slug || '').trim().toLowerCase();
  if (!slug) {
    throw new Error('slug is required');
  }
  const found = platforms.find((p) => String(p.slug || '').toLowerCase() === slug);
  if (!found) {
    throw new Error(`Platform not found: ${slug}`);
  }
  return {
    ...found,
    freetoken_url: `https://freetokens.info/platform/${found.slug}/`,
    freetoken_url_en: `https://freetokens.info/en/platform/${found.slug}/`,
  };
}

export function compareModelPricing(pricebook, args = {}) {
  const inputM = args.input_millions === undefined ? 10 : Number(args.input_millions);
  const outputM = args.output_millions === undefined ? 2 : Number(args.output_millions);
  if (!Number.isFinite(inputM) || inputM < 0 || !Number.isFinite(outputM) || outputM < 0) {
    throw new Error('input_millions and output_millions must be non-negative finite numbers');
  }
  const mode = args.mode === 'offpeak' ? 'offpeak' : 'peak';
  const limit = Math.max(1, Math.min(30, Number(args.limit || 10)));
  const records = Array.isArray(pricebook?.records) ? pricebook.records : [];
  const requestedCurrency = args.currency ? String(args.currency).trim().toUpperCase() : '';

  const priced = [];
  for (const rec of records) {
    const recCurrency = String(rec.currency || 'USD').toUpperCase();
    if (requestedCurrency && recCurrency !== requestedCurrency) continue;
    const tier = rec[mode];
    if (!tier || tier.input === null || tier.input === undefined || tier.output === null || tier.output === undefined) {
      continue;
    }
    const inPrice = Number(tier.input);
    const outPrice = Number(tier.output);
    if (!Number.isFinite(inPrice) || !Number.isFinite(outPrice)) continue;

    const monthlyCost = Number((inputM * inPrice + outputM * outPrice).toFixed(6));
    priced.push({
      platform: rec.platform,
      model: rec.model,
      revision: rec.revision || rec.model,
      currency: recCurrency,
      mode,
      input_per_million: tier.input,
      output_per_million: tier.output,
      estimated_monthly_cost: monthlyCost,
      evidence: rec.evidence || 'unknown',
      checked_at: rec.checked_at || null,
      source: rec.source || null,
    });
  }

  const currencies = [...new Set(priced.map((r) => r.currency))];
  if (currencies.length > 1 && !requestedCurrency) {
    return {
      pricebook_version: pricebook?.version || null,
      mode,
      input_millions: inputM,
      output_millions: outputM,
      comparable: false,
      note: `Mixed currencies (${currencies.join(', ')}) found; specify 'currency' to rank strictly within one currency.`,
      records: priced.slice(0, limit),
    };
  }

  priced.sort((a, b) => a.estimated_monthly_cost - b.estimated_monthly_cost);
  return {
    pricebook_version: pricebook?.version || null,
    mode,
    currency: currencies[0] || requestedCurrency || 'USD',
    input_millions: inputM,
    output_millions: outputM,
    comparable: true,
    total_records: priced.length,
    records: priced.slice(0, limit),
  };
}

export function generateClientSnippet(platforms, args = {}) {
  const detail = getPlatformDetail(platforms, args);
  const tool = args.tool || 'curl';
  const ops = detail?.capabilities?.operations || [];
  const chatOp = ops.find((op) => op.id === 'chat_completions');

  if ((tool === 'openai_python' || tool === 'openai_node') && chatOp?.protocol && chatOp.protocol !== 'openai') {
    throw new Error(`Platform '${detail.slug}' chat_completions protocol is '${chatOp.protocol}', not OpenAI-compatible.`);
  }
  if ((tool === 'openai_python' || tool === 'openai_node') && !isOpenAICompatible(detail)) {
    throw new Error(`Platform '${detail.slug}' is not marked as OpenAI-compatible.`);
  }

  const baseUrl =
    detail.api_base_url ||
    (chatOp?.endpoint_url ? chatOp.endpoint_url.replace(/\/chat\/completions$/, '') : '');
  const endpointUrl = chatOp?.endpoint_url || (baseUrl ? `${baseUrl.replace(/\/+$/, '')}/chat/completions` : '');
  if (!endpointUrl) {
    throw new Error(`Platform '${detail.slug}' does not expose a verified chat_completions endpoint URL.`);
  }

  const model =
    String(args.model || '').trim() ||
    chatOp?.models?.[0] ||
    detail.free_models?.[0] ||
    'model-id';
  const envVar = chatOp?.auth?.env_var || `${detail.slug.toUpperCase().replace(/-/g, '_')}_API_KEY`;

  let snippet = '';
  if (tool === 'openai_python') {
    snippet = [
      'import os',
      'from openai import OpenAI',
      '',
      'client = OpenAI(',
      `    api_key=os.environ["${envVar}"],`,
      `    base_url="${baseUrl || endpointUrl.replace(/\/chat\/completions$/, '')}",`,
      ')',
      'resp = client.chat.completions.create(',
      `    model="${model}",`,
      '    messages=[{"role": "user", "content": "Hello"}],',
      ')',
      'print(resp.choices[0].message.content)',
    ].join('\n');
  } else if (tool === 'openai_node') {
    snippet = [
      'import OpenAI from "openai";',
      '',
      'const client = new OpenAI({',
      `  apiKey: process.env.${envVar},`,
      `  baseURL: "${baseUrl || endpointUrl.replace(/\/chat\/completions$/, '')}",`,
      '});',
      'const resp = await client.chat.completions.create({',
      `  model: "${model}",`,
      '  messages: [{ role: "user", content: "Hello" }],',
      '});',
      'console.log(resp.choices[0].message.content);',
    ].join('\n');
  } else {
    snippet = [
      `curl -sS "${endpointUrl}" \\`,
      '  -H "Content-Type: application/json" \\',
      `  -H "Authorization: Bearer $${envVar}" \\`,
      `  -d '{"model":"${model}","messages":[{"role":"user","content":"Hello"}]}'`,
    ].join('\n');
  }

  return {
    slug: detail.slug,
    tool,
    model,
    env_var: envVar,
    verification_status: chatOp?.verification?.status || 'unknown',
    snippet,
  };
}
