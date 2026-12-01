export const SITE_ORIGIN = 'https://freetokens.info';
export const DEFAULT_OG_IMAGE = `${SITE_ORIGIN}/images/og-cover.jpg`;

export const CATEGORY_DEFINITIONS = [
  {
    slug: 'overseas-mainstream',
    category: '海外主流',
    nameZh: '海外主流免费大模型 API',
    nameEn: 'Mainstream Global Free LLM APIs',
    descZh: '汇总 Google AI Studio、Groq、Cerebras、OpenRouter、Mistral 等海外主流大模型平台的免费 API 额度、限流规则与接入代码。',
    descEn: 'Curated free API tiers from mainstream global LLM providers including Google AI Studio, Groq, Cerebras, OpenRouter, and Mistral.',
  },
  {
    slug: 'china-mainstream',
    category: '国内主流',
    nameZh: '国内主流免费大模型 API',
    nameEn: 'Mainstream China Free LLM APIs',
    descZh: '精选硅基流动、火山引擎、阿里云百炼、智谱 AI、百度千帆、DeepSeek、Kimi 等国内直连免费大模型 API 额度与避坑指南。',
    descEn: 'Verified free LLM API tiers from major Chinese providers including SiliconFlow, Volcengine, Aliyun Bailian, Zhipu AI, DeepSeek, and Moonshot Kimi.',
  },
  {
    slug: 'overseas-emerging',
    category: '海外探索',
    nameZh: '海外新兴与小众免费 AI API',
    nameEn: 'Emerging & Indie Free AI APIs',
    descZh: '发掘全球高性价比与新兴 AI 推理平台的免费体验额度、开发者赠送金与开放模型接口。',
    descEn: 'Discover emerging global AI inference platforms offering free developer credits, trial tiers, and open-model APIs.',
  },
  {
    slug: 'cloud-giants',
    category: '大厂云服务',
    nameZh: '大厂云服务免费 AI 算力额度',
    nameEn: 'Cloud Giant Free AI API Tiers',
    descZh: '整理 Cloudflare Workers AI、GitHub Models、NVIDIA NIM、Hugging Face 等大厂云平台免费推理额度与调用限制。',
    descEn: 'Free AI inference tiers from major cloud ecosystems including Cloudflare Workers AI, GitHub Models, NVIDIA NIM, and Hugging Face.',
  },
  {
    slug: 'foundation-labs',
    category: '大厂基座',
    nameZh: '大厂基座模型官方免费 API',
    nameEn: 'Foundation Model Lab Free APIs',
    descZh: '直接来自头部基座模型实验室的官方开放 API 免费配额、开发者计划与接入规则。',
    descEn: 'Official free developer tiers and credit programs directly from foundation model labs.',
  },
  {
    slug: 'search-and-tools',
    category: '搜索与工具',
    nameZh: 'AI 搜索与 Agent 工具免费 API',
    nameEn: 'Free AI Search & Agent Tool APIs',
    descZh: '专为 RAG 与 AI Agent 打造的免费网页搜索、抓取与知识检索 API 额度汇总（如 Exa、Firecrawl、Jina AI 等）。',
    descEn: 'Free web search, crawling, and retrieval APIs built for RAG and autonomous AI agents.',
  },
  {
    slug: 'aggregators',
    category: '聚合路由',
    nameZh: '大模型聚合路由免费 API',
    nameEn: 'Free LLM API Aggregators & Routers',
    descZh: '一站式多模型 API 路由与聚合平台的免费额度汇总，单 Key 调用全球主流开源与闭源模型。',
    descEn: 'Unified multi-model API routers and aggregators offering free tiers to access leading LLMs with a single key.',
  },
  {
    slug: 'multimodal-image',
    category: '多模态生图',
    nameZh: '免费多模态与文生图 API',
    nameEn: 'Free Multimodal & Image Generation APIs',
    descZh: '提供免费额度的文生图、语音识别与多模态生成 API 平台清单与使用限制说明。',
    descEn: 'Free-tier APIs for image generation, audio processing, and multimodal AI workflows.',
  },
  {
    slug: 'web3-faucets',
    category: '区块链水龙头',
    nameZh: '开发者算力与测试网水龙头',
    nameEn: 'Developer Compute & Web3 Faucets',
    descZh: '面向开发者的免费测试网与去中心化推理水龙头资源清单。',
    descEn: 'Free testnet and decentralized compute faucet resources for developers.',
  },
];

export const CATEGORY_BY_NAME = new Map(
  CATEGORY_DEFINITIONS.map((item) => [item.category, item])
);

export const CATEGORY_BY_SLUG = new Map(
  CATEGORY_DEFINITIONS.map((item) => [item.slug, item])
);

export function getCategoryMeta(categoryName) {
  return CATEGORY_BY_NAME.get(categoryName) || null;
}

export function getCategoryUrl(categoryName, lang = 'zh') {
  const meta = getCategoryMeta(categoryName);
  if (!meta) return lang === 'en' ? '/en/#products' : '/#products';
  return lang === 'en' ? `/en/category/${meta.slug}/` : `/category/${meta.slug}/`;
}

export function filterNoCreditCardPlatforms(platforms) {
  return platforms.filter(
    (p) => p?.requirements?.card === 'not_required' && p?.status !== 'expired'
  );
}

export function filterChinaDirectPlatforms(platforms) {
  return platforms.filter((p) => {
    if (p?.status === 'expired') return false;
    if (p?.category === '国内主流') return true;
    const regions = p?.requirements?.regions;
    if (Array.isArray(regions)) {
      return regions.some((r) => /中国|大陆|CN|China|全球|无限制|Global/i.test(String(r)));
    }
    return false;
  });
}

export function filterOpenAICompatiblePlatforms(platforms) {
  return platforms.filter((p) => {
    if (p?.status === 'expired') return false;
    const ops = p?.capabilities?.operations;
    return Array.isArray(ops) && ops.some((op) => op?.protocol === 'openai_chat_completions');
  });
}

export function getRelatedPlatforms(platform, allPlatforms, limit = 6) {
  if (!platform || !Array.isArray(allPlatforms)) return [];
  const sameCategoryActive = [];
  const otherActive = [];
  const fallback = [];

  for (const item of allPlatforms) {
    if (!item || item.slug === platform.slug) continue;
    if (item.status === 'expired') continue;
    if (item.category === platform.category && item.status === 'active') {
      sameCategoryActive.push(item);
    } else if (item.status === 'active') {
      otherActive.push(item);
    } else if (item.category === platform.category) {
      fallback.push(item);
    }
  }

  return [...sameCategoryActive, ...otherActive, ...fallback].slice(0, limit);
}

export function toAbsoluteUrl(pathOrUrl) {
  if (!pathOrUrl) return SITE_ORIGIN;
  if (/^https?:\/\//i.test(pathOrUrl)) return pathOrUrl;
  return new URL(pathOrUrl, SITE_ORIGIN).toString();
}

export function safeJsonLd(data) {
  return JSON.stringify(data).replace(/</g, '\\u003c');
}

export function buildOrganizationJsonLd() {
  return {
    '@context': 'https://schema.org',
    '@type': 'Organization',
    name: 'FreeToken',
    alternateName: 'FreeToken 免费 Token 情报局',
    url: `${SITE_ORIGIN}/`,
    logo: `${SITE_ORIGIN}/favicon.svg`,
    sameAs: ['https://github.com/kimhero110/freetoken'],
  };
}

export function buildBreadcrumbJsonLd(items) {
  return {
    '@context': 'https://schema.org',
    '@type': 'BreadcrumbList',
    itemListElement: items.map((item, idx) => ({
      '@type': 'ListItem',
      position: idx + 1,
      name: item.name,
      item: toAbsoluteUrl(item.url),
    })),
  };
}

export function buildHomeJsonLd({ platforms = [], lang = 'zh' }) {
  const isEn = lang === 'en';
  const activePlatforms = platforms.filter((p) => p?.status === 'active').slice(0, 20);
  return [
    buildOrganizationJsonLd(),
    {
      '@context': 'https://schema.org',
      '@type': 'WebSite',
      name: isEn ? 'FreeToken · Global LLM Free API Directory' : 'FreeToken · 免费 Token 情报局',
      url: isEn ? `${SITE_ORIGIN}/en/` : `${SITE_ORIGIN}/`,
      inLanguage: isEn ? 'en' : 'zh-CN',
      description: isEn
        ? `Curated free API tiers and token credits across ${platforms.length}+ global LLM platforms with verified setup code.`
        : `聚合全球 ${platforms.length}+ 主流大模型与云平台的免费 API 额度、风控规则与 10 秒即用代码。`,
    },
    {
      '@context': 'https://schema.org',
      '@type': 'ItemList',
      name: isEn ? 'Verified Free LLM API Providers' : '已核验免费大模型 API 平台目录',
      numberOfItems: activePlatforms.length,
      itemListElement: activePlatforms.map((p, idx) => ({
        '@type': 'ListItem',
        position: idx + 1,
        name: isEn ? (p.name_en || p.name) : p.name,
        url: toAbsoluteUrl(isEn ? `/en/platform/${p.slug}/` : `/platform/${p.slug}/`),
      })),
    },
  ];
}

export function buildPlatformJsonLd({ platform, lang = 'zh' }) {
  const isEn = lang === 'en';
  const displayName = isEn ? (platform.name_en || platform.name) : platform.name;
  const pageUrl = toAbsoluteUrl(isEn ? `/en/platform/${platform.slug}/` : `/platform/${platform.slug}/`);
  const quota = platform.free_quota || {};
  const quotaText = [quota.amount, quota.unit].filter(Boolean).join(' ').trim() || (isEn ? 'See official docs' : '详见官方文档');
  const req = platform.requirements || {};
  const catMeta = getCategoryMeta(platform.category);

  const breadcrumbs = [
    { name: isEn ? 'Home' : '首页', url: isEn ? '/en/' : '/' },
  ];
  if (catMeta) {
    breadcrumbs.push({
      name: isEn ? catMeta.nameEn : catMeta.nameZh,
      url: getCategoryUrl(platform.category, lang),
    });
  }
  breadcrumbs.push({ name: displayName, url: pageUrl });

  const cardAnswerZh = req.card === 'not_required'
    ? '不需要绑定信用卡即可领取免费额度。'
    : req.card === 'required'
      ? '需要绑定信用卡验证后方可使用免费额度。'
      : '是否需要信用卡暂未核实，请以官方注册页说明为准。';
  const cardAnswerEn = req.card === 'not_required'
    ? 'No credit card is required to claim the free tier.'
    : req.card === 'required'
      ? 'A credit card is required to activate the free tier.'
      : 'Credit card requirement is currently unverified; check the official signup page.';

  const phoneAnswerZh = req.phone === 'not_required'
    ? '不需要手机号验证。'
    : req.phone === 'required'
      ? '注册或领取额度时需要手机号验证。'
      : '手机号验证要求暂未核实。';
  const phoneAnswerEn = req.phone === 'not_required'
    ? 'No phone verification is required.'
    : req.phone === 'required'
      ? 'Phone verification is required during registration.'
      : 'Phone verification requirement is currently unverified.';

  const faqs = isEn
    ? [
        {
          q: `How much free API quota does ${displayName} offer?`,
          a: `${displayName} offers ${quotaText}${quota.details ? `. ${quota.details}` : '.'}${quota.reset_period ? ` Reset period: ${quota.reset_period}.` : ''}`,
        },
        {
          q: `Does ${displayName} free API require a credit card?`,
          a: `${cardAnswerEn} ${phoneAnswerEn}`,
        },
        {
          q: `What should developers watch out for when using ${displayName} free tier?`,
          a: Array.isArray(platform.gotchas) && platform.gotchas.length > 0
            ? platform.gotchas.join(' ')
            : `Always check rate limits (RPM: ${req.rpm ?? 'unverified'}, TPM: ${req.tpm ?? 'unverified'}) and official documentation before production use.`,
        },
      ]
    : [
        {
          q: `${displayName} 提供多少免费 API 额度？`,
          a: `${displayName} 当前免费额度为：${quotaText}${quota.details ? `。${quota.details}` : '。'}${quota.reset_period ? `刷新周期：${quota.reset_period}。` : ''}`,
        },
        {
          q: `${displayName} 免费 API 需要信用卡或手机号验证吗？`,
          a: `${cardAnswerZh}${phoneAnswerZh}`,
        },
        {
          q: `接入 ${displayName} 免费 API 有哪些注意事项？`,
          a: Array.isArray(platform.gotchas) && platform.gotchas.length > 0
            ? platform.gotchas.join('；')
            : `请关注并发限制（RPM ${req.rpm ?? '未核实'}，TPM ${req.tpm ?? '未核实'}）并查阅官方文档。`,
        },
      ];

  const appSchema = {
    '@context': 'https://schema.org',
    '@type': 'SoftwareApplication',
    name: `${displayName} API`,
    applicationCategory: 'DeveloperApplication',
    operatingSystem: 'Web, Cloud API',
    url: pageUrl,
    description: isEn ? (platform.intro_en || platform.intro) : platform.intro,
    offers: {
      '@type': 'Offer',
      price: '0',
      priceCurrency: 'USD',
      availability: platform.status === 'expired'
        ? 'https://schema.org/Discontinued'
        : 'https://schema.org/InStock',
      description: quotaText,
    },
  };
  if (platform.last_verified) {
    appSchema.dateModified = platform.last_verified;
  }

  const faqSchema = {
    '@context': 'https://schema.org',
    '@type': 'FAQPage',
    mainEntity: faqs.map((item) => ({
      '@type': 'Question',
      name: item.q,
      acceptedAnswer: {
        '@type': 'Answer',
        text: item.a,
      },
    })),
  };

  return [buildBreadcrumbJsonLd(breadcrumbs), appSchema, faqSchema];
}

export function buildArticleJsonLd({ article, lang = 'zh' }) {
  const isEn = lang === 'en';
  const title = isEn ? (article.title_en || article.title) : article.title;
  const description = isEn ? (article.summary_en || article.summary) : article.summary;
  const pageUrl = toAbsoluteUrl(isEn ? `/en/article/${article.slug}/` : `/article/${article.slug}/`);
  const imageUrl = toAbsoluteUrl(article.cover || DEFAULT_OG_IMAGE);

  const breadcrumbs = [
    { name: isEn ? 'Home' : '首页', url: isEn ? '/en/' : '/' },
    { name: isEn ? 'Articles' : '深度文章', url: isEn ? '/en/articles/' : '/articles/' },
    { name: title, url: pageUrl },
  ];

  const articleSchema = {
    '@context': 'https://schema.org',
    '@type': 'TechArticle',
    headline: title,
    description,
    image: imageUrl,
    datePublished: article.date,
    dateModified: article.updated || article.date,
    inLanguage: isEn ? 'en' : 'zh-CN',
    mainEntityOfPage: {
      '@type': 'WebPage',
      '@id': pageUrl,
    },
    author: {
      '@type': 'Organization',
      name: article.author || 'FreeToken Lab',
      url: `${SITE_ORIGIN}/`,
    },
    publisher: {
      '@type': 'Organization',
      name: 'FreeToken',
      logo: {
        '@type': 'ImageObject',
        url: `${SITE_ORIGIN}/favicon.svg`,
      },
    },
  };

  return [buildBreadcrumbJsonLd(breadcrumbs), articleSchema];
}

export function buildGuideJsonLd({ lang = 'zh' }) {
  const isEn = lang === 'en';
  const pageUrl = toAbsoluteUrl(isEn ? '/en/guide/' : '/guide/');
  const breadcrumbs = [
    { name: isEn ? 'Home' : '首页', url: isEn ? '/en/' : '/' },
    { name: isEn ? 'Integration Guide' : '接入指南', url: pageUrl },
  ];

  const howTo = {
    '@context': 'https://schema.org',
    '@type': 'HowTo',
    name: isEn
      ? 'How to Integrate Free LLM APIs Safely in 10 Seconds'
      : '10 秒安全接入全球免费大模型 API 实战指南',
    description: isEn
      ? 'Select a verified free-tier LLM provider, configure your environment variable, and run a single-shot OpenAI-compatible API call.'
      : '选择已核验的免费大模型平台，配置环境变量并生成 cURL、Python 或 Node.js 接入代码。',
    step: isEn
      ? [
          { '@type': 'HowToStep', name: 'Choose a verified provider', text: 'Pick an active free-tier LLM provider with documented or live-verified OpenAI Chat Completions support.' },
          { '@type': 'HowToStep', name: 'Set API key in environment', text: 'Export the provider API key into the required environment variable instead of hardcoding secrets.' },
          { '@type': 'HowToStep', name: 'Run the generated snippet', text: 'Copy the cURL, Python SDK, or Node.js SDK snippet and send a single bounded test request.' },
        ]
      : [
          { '@type': 'HowToStep', name: '选择已核验的免费平台', text: '在交互式生成器中选择状态正常且已通过文档核查或实测调用的免费大模型平台。' },
          { '@type': 'HowToStep', name: '配置环境变量密钥', text: '将申请到的 API Key 写入对应环境变量，避免在代码中硬编码密钥。' },
          { '@type': 'HowToStep', name: '运行生成的安全示例代码', text: '复制 cURL、Python SDK 或 Node.js SDK 示例，发送单次受限输出请求完成验证。' },
        ],
  };

  return [buildBreadcrumbJsonLd(breadcrumbs), howTo];
}

export function buildCollectionJsonLd({ title, description, url, platforms = [], breadcrumbs = [], lang = 'zh' }) {
  const isEn = lang === 'en';
  const absUrl = toAbsoluteUrl(url);
  return [
    buildBreadcrumbJsonLd(breadcrumbs),
    {
      '@context': 'https://schema.org',
      '@type': 'CollectionPage',
      name: title,
      description,
      url: absUrl,
      inLanguage: isEn ? 'en' : 'zh-CN',
      mainEntity: {
        '@type': 'ItemList',
        numberOfItems: platforms.length,
        itemListElement: platforms.slice(0, 30).map((p, idx) => ({
          '@type': 'ListItem',
          position: idx + 1,
          name: isEn ? (p.name_en || p.name) : p.name,
          url: toAbsoluteUrl(isEn ? `/en/platform/${p.slug}/` : `/platform/${p.slug}/`),
        })),
      },
    },
  ];
}
