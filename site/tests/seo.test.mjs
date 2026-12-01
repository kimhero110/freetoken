import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildArticleJsonLd,
  buildGuideJsonLd,
  buildHomeJsonLd,
  buildPlatformJsonLd,
  filterChinaDirectPlatforms,
  filterNoCreditCardPlatforms,
  filterOpenAICompatiblePlatforms,
  getRelatedPlatforms,
  safeJsonLd,
} from '../src/lib/seo.mjs';

const samplePlatforms = [
  {
    slug: 'groq',
    name: 'Groq',
    name_en: 'Groq',
    category: '海外主流',
    status: 'active',
    last_verified: '2026-09-01',
    intro: '超快 LPU 推理',
    intro_en: 'Ultra-fast LPU inference',
    free_quota: { amount: '14,400', unit: 'req/day', reset_period: '每日刷新' },
    requirements: { card: 'not_required', phone: 'not_required', rpm: 30, tpm: 6000 },
    capabilities: { operations: [{ protocol: 'openai_chat_completions' }] },
    gotchas: ['免费层并发有限'],
  },
  {
    slug: 'deepseek',
    name: 'DeepSeek',
    name_en: 'DeepSeek',
    category: '国内主流',
    status: 'active',
    last_verified: '2026-09-02',
    intro: '国产开源主力模型',
    intro_en: 'Leading Chinese open-weight model',
    free_quota: { amount: '500万', unit: 'Tokens' },
    requirements: { card: 'not_required', phone: 'required', regions: ['中国大陆'] },
    capabilities: { operations: [{ protocol: 'openai_chat_completions' }] },
  },
  {
    slug: 'old-provider',
    name: 'Old Provider',
    category: '海外主流',
    status: 'expired',
    intro: '已停止免费额度',
    free_quota: { amount: '0', unit: 'Tokens' },
    requirements: { card: 'not_required' },
  },
];

test('buildHomeJsonLd emits Organization, WebSite, and ItemList', () => {
  const schemas = buildHomeJsonLd({ platforms: samplePlatforms, lang: 'en' });
  const types = schemas.map((s) => s['@type']);
  assert.deepEqual(types, ['Organization', 'WebSite', 'ItemList']);
  assert.equal(schemas[2].numberOfItems, 2);
});

test('buildPlatformJsonLd emits BreadcrumbList, SoftwareApplication with $0 Offer, and FAQPage', () => {
  const schemas = buildPlatformJsonLd({ platform: samplePlatforms[0], lang: 'zh' });
  const types = schemas.map((s) => s['@type']);
  assert.deepEqual(types, ['BreadcrumbList', 'SoftwareApplication', 'FAQPage']);
  assert.equal(schemas[1].offers.price, '0');
  assert.equal(schemas[1].dateModified, '2026-09-01');
  assert.equal(schemas[2].mainEntity.length, 3);
});

test('buildArticleJsonLd and buildGuideJsonLd emit valid schemas', () => {
  const articleSchemas = buildArticleJsonLd({
    article: {
      slug: 'demo',
      title: '测试文章',
      title_en: 'Demo Article',
      summary: '摘要',
      summary_en: 'Summary',
      date: '2026-09-01',
      updated: '2026-09-02',
      author: 'FreeToken Lab',
    },
    lang: 'en',
  });
  assert.equal(articleSchemas[1]['@type'], 'TechArticle');
  assert.equal(articleSchemas[1].headline, 'Demo Article');

  const guideSchemas = buildGuideJsonLd({ lang: 'zh' });
  assert.equal(guideSchemas[1]['@type'], 'HowTo');
  assert.equal(guideSchemas[1].step.length, 3);
});

test('curated filters and getRelatedPlatforms exclude expired providers and self', () => {
  assert.equal(filterNoCreditCardPlatforms(samplePlatforms).length, 2);
  assert.equal(filterChinaDirectPlatforms(samplePlatforms).length, 1);
  assert.equal(filterOpenAICompatiblePlatforms(samplePlatforms).length, 2);

  const related = getRelatedPlatforms(samplePlatforms[0], samplePlatforms, 6);
  assert.deepEqual(related.map((p) => p.slug), ['deepseek']);
});

test('safeJsonLd escapes closing script tags safely', () => {
  const serialized = safeJsonLd({ text: '</script><script>alert(1)</script>' });
  assert.ok(!serialized.includes('</script>'));
  assert.ok(serialized.includes('\\u003c/script>'));
});
