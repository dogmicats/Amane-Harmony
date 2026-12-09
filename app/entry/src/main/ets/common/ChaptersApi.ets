import { httpDelete, httpGet, httpGetBytes, httpPost, httpPut } from './Http';
import { Store } from './Store';
import { MediaItem, MediaPalette } from './Types';
import { safeItems } from './Safe';

export interface MediaChapter {
  idx: number;
  start_ms: number;
  end_ms: number;
  kind: string;       // 'plot' | 'nsfw'
  title: string;
  detail: string;
  quote_line: number;
  quote_ms: number;
  quote_text: string;
  spoiler: boolean;
  thumb_ms: number;
  thumb: string;
}

export interface PlotTagItem {
  id: number;
  name: string;
  category?: string;
  status?: string;
  count?: number;
  sample_mid?: number;
  hook_quote?: string;
  cover?: string;
  covers?: string[];
}

export interface ChaptersPayload {
  ok: boolean;
  metadata_id: number;
  status: string;     // 'none' | 'analyzing' | 'done' | 'no_sub' | 'no_plot' | 'too_long' | 'failed'
  summary: string;
  source: string;
  error: string;
  tags: PlotTagItem[];
  chapters: MediaChapter[];
  llm_configured: boolean;
  paused: boolean;
}

export interface PlotTagsListResp {
  ok: boolean;
  items: PlotTagItem[];
  total: number;
}

export interface PlotTagSceneItem {
  metadata_id: number;
  number: string;
  title: string;
  actors: string[];
  studio: string;
  score: number;
  poster: string;
  fanart: string;
  chapter_idx: number;
  chapter_title: string;
  start_ms: number;
  end_ms: number;
  kind: string;
  quote_text: string;
  detail: string;
  thumb: string;
  match_score?: number;
}

export interface PlotTagMediaResp {
  ok: boolean;
  tag: PlotTagItem;
  scenes?: PlotTagSceneItem[];
  items: MediaItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface LlmProfileItem {
  id: number;
  name: string;
  base_url: string;
  api_key_set: boolean;
  api_key_hint: string;
  model: string;
  price_in: number;
  price_out: number;
  updated_at?: string;
}

export interface AiConfigData {
  llm_base_url: string;
  llm_api_key_set: boolean;
  llm_api_key_hint: string;
  llm_model: string;
  llm_price_in: number;
  llm_price_out: number;
  daily_max_films: number;
  daily_max_tokens: number;
  warm_mode: string;
  backfill_offpeak_only?: boolean;
  paused: boolean;
  pause_reason: string;
  llm_configured: boolean;
  asr_base_url: string;
  asr_api_key_set: boolean;
  asr_api_key_hint: string;
  asr_model: string;
  ml_endpoint: string;
  radar_proxy: string;
  active_profile_id?: number;
  profiles?: LlmProfileItem[];
}

export interface AiConfigResp {
  ok: boolean;
  config: AiConfigData;
}

export interface UsageBucket {
  films: number;
  calls?: number;
  tok_in?: number;
  tokens: number;
  tok_cached?: number;
  cost: number;
}

export interface UsagePricingInfo {
  price_in: number;
  price_out: number;
  eff_price_in?: number;
  eff_price_out?: number;
  model: string;
  note: string;
  cache_discount: number;
  supports_offpeak?: boolean;
  is_offpeak_now?: boolean;
}

export interface UsageFeatureBucket {
  key: string;
  label: string;
  calls: number;
  tokens: number;
  cost: number;
  share: number;
}

export interface AiPriceHintResp {
  ok: boolean;
  model?: string;
  price_in: number;
  price_out: number;
  note: string;
  currency?: string;
}

export interface RecalcCostResp {
  ok: boolean;
  updated_rows: number;
  total_cost: number;
}

export interface UsageLimits {
  daily_max_films: number;
  daily_max_tokens: number;
}

export interface BackfillLogItem {
  number: string;
  status: string;
  detail: string;
}

export interface BackfillState {
  status: string;
  total: number;
  done: number;
  skipped: number;
  failed: number;
  updated_at?: string;
  running?: boolean;
  waiting_offpeak?: boolean;
  wait_note?: string;
  current_mid?: number;
  current_number?: string;
  current_stage?: string;
  last_status?: string;
  last_error?: string;
  recent_log?: BackfillLogItem[];
}

export interface BackfillStartResp {
  ok: boolean;
  status?: string;
  limit?: number;
  message?: string;
  error?: string;
}

export interface UsageLogRow {
  id: number;
  metadata_id: number;
  number?: string;
  title?: string;
  model: string;
  tok_in: number;
  tok_out: number;
  tok_cached?: number;
  cost: number;
  status: string;
  feature?: string;
  feature_key?: string;
  feature_label?: string;
  note?: string;
  error: string;
  created_at: string;
}

export interface AnalyzedFilmItem {
  metadata_id: number;
  number: string;
  title: string;
  poster: string;
  fanart: string;
  summary: string;
  chapter_count: number;
  has_story: boolean;
  tags: string[];
  updated_at: string;
}

export interface AnalyzedFilmsResp {
  ok: boolean;
  total: number;
  items: AnalyzedFilmItem[];
}

export interface LlmUsageResp {
  ok: boolean;
  currency?: string;
  pricing?: UsagePricingInfo;
  today: UsageBucket;
  month30: UsageBucket;
  all_time?: UsageBucket;
  by_feature_today?: UsageFeatureBucket[];
  by_feature_30d?: UsageFeatureBucket[];
  limits: UsageLimits;
  paused: boolean;
  pause_reason: string;
  analyzed_total: number;
  backfill: BackfillState;
  recent: UsageLogRow[];
}

export interface BackfillEstimateResp {
  ok: boolean;
  candidate_films: number;
  est_tokens: number;
  est_cost_usd: number;
  daily_max_films: number;
}

export interface StoryModeParams {
  metaId: number;
  title: string;
  number: string;
  fanart: string;
  poster: string;
  palette?: MediaPalette;
}

export interface PlotTagPageParams {
  tagId?: number;
  tagName?: string;
}

export interface StoryPage {
  idx: number;
  start_ms: number;
  end_ms?: number;
  kind?: string;
  spoiler?: boolean;
  pov?: string;       // 'third' | 'female' | 'male'
  tone?: string;
  epigraph?: string;
  title: string;
  context: string;
  narration: string;
  quote: string;
  thumb: string;
  frames?: string[];
}

export interface StoryScriptResp {
  ok: boolean;
  metadata_id: number;
  style: string;
  story_title?: string;
  epigraph?: string;
  word_count?: number;
  cached: boolean;
  novelized: boolean;
  available_styles?: string[];
  pages: StoryPage[];
}

const _STORY_MEM_CACHE: Map<string, StoryScriptResp> = new Map<string, StoryScriptResp>();

export async function fetchStoryScript(
  mid: number,
  style: string = 'ultimate',
  regen: boolean = false,
  autoPreferCached: boolean = false
): Promise<StoryScriptResp> {
  const exactKey: string = `${mid}:${style}`;
  if (!regen && !autoPreferCached) {
    const hit: StoryScriptResp | undefined = _STORY_MEM_CACHE.get(exactKey);
    if (hit !== undefined && hit.novelized && hit.pages.length > 0) {
      return hit;
    }
  }
  const qs: string = `?style=${encodeURIComponent(style)}&regen=${regen ? 1 : 0}&auto=${autoPreferCached ? 1 : 0}`;
  // 首次完整小说双阶段并行生成留足 90s 读超时，杜绝假超时导致反复重编
  const raw: string = await httpGet(`${Store.I.user}/api/user/story/${mid}${qs}`, Store.I.token, 90000);
  const data = JSON.parse(raw) as StoryScriptResp;
  if (!Array.isArray(data.pages)) {
    data.pages = [];
  }
  if (data.ok && data.novelized && data.pages.length > 0) {
    if (_STORY_MEM_CACHE.size > 40) {
      _STORY_MEM_CACHE.clear();
    }
    _STORY_MEM_CACHE.set(`${mid}:${data.style}`, data);
  }
  return data;
}

export async function exportStoryFile(
  mid: number,
  style: string = 'light_novel',
  format: string = 'html',
  plotOnly: boolean = false
): Promise<ArrayBuffer> {
  const qs: string = `?style=${encodeURIComponent(style)}&format=${encodeURIComponent(format)}&plot_only=${plotOnly ? 1 : 0}`;
  return await httpGetBytes(`${Store.I.user}/api/user/story/${mid}/export${qs}`, Store.I.token);
}

export function formatMs(ms: number): string {
  const sec: number = Math.max(0, Math.floor(ms / 1000));
  const h: number = Math.floor(sec / 3600);
  const m: number = Math.floor((sec % 3600) / 60);
  const s: number = sec % 60;
  const mm: string = m < 10 ? `0${m}` : `${m}`;
  const ss: string = s < 10 ? `0${s}` : `${s}`;
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

export function emptyChapters(mid: number = 0): ChaptersPayload {
  return {
    ok: false, metadata_id: mid, status: 'none', summary: '', source: '', error: '',
    tags: [], chapters: [], llm_configured: false, paused: false
  };
}

export async function fetchChapters(mid: number): Promise<ChaptersPayload> {
  if (mid <= 0 || !Store.I.ready) {
    return emptyChapters(mid);
  }
  const raw: string = await httpGet(`${Store.I.user}/api/user/chapters/${mid}`, Store.I.token);
  const parsed = JSON.parse(raw) as ChaptersPayload;
  if (!Array.isArray(parsed.chapters)) {
    parsed.chapters = [];
  }
  if (!Array.isArray(parsed.tags)) {
    parsed.tags = [];
  }
  return parsed;
}

export async function triggerChapterAnalyze(mid: number, force: boolean = false): Promise<ChaptersPayload> {
  const raw: string = await httpPost(`${Store.I.user}/api/user/chapters/analyze`, Store.I.token,
    JSON.stringify({ metadata_id: mid, force: force }));
  return JSON.parse(raw) as ChaptersPayload;
}

export async function fetchPlotTags(featured: boolean = false, limit: number = 60, q: string = ''): Promise<PlotTagItem[]> {
  if (!Store.I.ready) {
    return [];
  }
  const qs: string = `?featured=${featured ? 1 : 0}&limit=${limit}` + (q.length > 0 ? `&q=${encodeURIComponent(q)}` : '');
  const raw: string = await httpGet(`${Store.I.user}/api/user/plot-tags${qs}`, Store.I.token);
  const data = JSON.parse(raw) as PlotTagsListResp;
  return Array.isArray(data.items) ? data.items : [];
}

export async function fetchPlotTagMedia(tagId: number, page: number = 1, pageSize: number = 30): Promise<PlotTagMediaResp> {
  const raw: string = await httpGet(
    `${Store.I.user}/api/user/plot-tags/${tagId}/media?page=${page}&page_size=${pageSize}`, Store.I.token);
  const data = JSON.parse(raw) as PlotTagMediaResp;
  data.items = safeItems(data.items);
  return data;
}

export function syncAiStatusStorage(cfg: AiConfigData): void {
  const configured: boolean = cfg.llm_configured === true;
  const paused: boolean = cfg.paused === true;
  AppStorage.setOrCreate<boolean>('amaneAiKnown', true);
  AppStorage.setOrCreate<boolean>('amaneAiConfigured', configured);
  AppStorage.setOrCreate<boolean>('amaneAiPaused', paused);
  AppStorage.setOrCreate<boolean>('amaneAiReady', configured && !paused);
  AppStorage.setOrCreate<string>('amaneAiModel', cfg.llm_model !== undefined ? cfg.llm_model : '');
}

export async function fetchAiConfig(): Promise<AiConfigData> {
  const raw: string = await httpGet(`${Store.I.user}/api/user/ai/config`, Store.I.token);
  const data = JSON.parse(raw) as AiConfigResp;
  if (data.config !== undefined) {
    syncAiStatusStorage(data.config);
  }
  return data.config;
}

export interface AiConfigPatch {
  llm_base_url?: string;
  llm_api_key?: string;
  llm_model?: string;
  llm_price_in?: string;
  llm_price_out?: string;
  daily_max_films?: string;
  daily_max_tokens?: string;
  warm_mode?: string;
  backfill_offpeak_only?: boolean;
  asr_base_url?: string;
  asr_api_key?: string;
  asr_model?: string;
  ml_endpoint?: string;
  radar_proxy?: string;
  profile_id?: number;
  profile_name?: string;
  save_as_new?: boolean;
}

export async function saveAiConfig(patch: AiConfigPatch): Promise<AiConfigData> {
  const raw: string = await httpPut(`${Store.I.user}/api/user/ai/config`, Store.I.token, JSON.stringify(patch));
  const data = JSON.parse(raw) as AiConfigResp;
  if (data.config !== undefined) {
    syncAiStatusStorage(data.config);
  }
  return data.config;
}

export async function activateAiProfile(profileId: number): Promise<AiConfigData> {
  const raw: string = await httpPost(`${Store.I.user}/api/user/ai/profiles/${profileId}/activate`, Store.I.token, '{}');
  const data = JSON.parse(raw) as AiConfigResp;
  if (data.config !== undefined) {
    syncAiStatusStorage(data.config);
  }
  return data.config;
}

export async function deleteAiProfile(profileId: number): Promise<void> {
  await httpDelete(`${Store.I.user}/api/user/ai/profiles/${profileId}`, Store.I.token);
}

export interface AiTestReq {
  llm_base_url: string;
  llm_api_key?: string;
  llm_model: string;
}

export interface AiTestResp {
  ok: boolean;
  latency_ms?: number;
  reply?: string;
  error?: string;
  models?: string[];
}

export interface AiModelsResp {
  ok: boolean;
  models: string[];
  error?: string;
}

export async function testAiConnection(req: AiTestReq): Promise<AiTestResp> {
  const raw: string = await httpPost(`${Store.I.user}/api/user/ai/test`, Store.I.token, JSON.stringify(req), 25000);
  return JSON.parse(raw) as AiTestResp;
}

export async function fetchAiModels(baseUrl: string, apiKey: string): Promise<AiModelsResp> {
  const req: AiTestReq = { llm_base_url: baseUrl, llm_api_key: apiKey, llm_model: '' };
  const raw: string = await httpPost(`${Store.I.user}/api/user/ai/models`, Store.I.token, JSON.stringify(req), 15000);
  const data = JSON.parse(raw) as AiModelsResp;
  if (!Array.isArray(data.models)) {
    data.models = [];
  }
  return data;
}

export async function fetchLlmUsage(): Promise<LlmUsageResp> {
  const raw: string = await httpGet(`${Store.I.user}/api/user/llm/usage`, Store.I.token);
  return JSON.parse(raw) as LlmUsageResp;
}

export async function fetchAiPriceHint(model: string, baseUrl: string = ''): Promise<AiPriceHintResp> {
  const qs: string = `?model=${encodeURIComponent(model)}&base_url=${encodeURIComponent(baseUrl)}`;
  const raw: string = await httpGet(`${Store.I.user}/api/user/ai/price-hint${qs}`, Store.I.token, 8000);
  return JSON.parse(raw) as AiPriceHintResp;
}

export async function recalculateLlmLedger(): Promise<RecalcCostResp> {
  const raw: string = await httpPost(`${Store.I.user}/api/user/llm/recalculate-cost`, Store.I.token, '{}', 15000);
  return JSON.parse(raw) as RecalcCostResp;
}

export async function fetchAnalyzedFilmsPage(
  limit: number = 40,
  offset: number = 0,
  q: string = '',
  storyOnly: boolean = false
): Promise<AnalyzedFilmsResp> {
  if (!Store.I.ready) {
    return { ok: true, total: 0, items: [] };
  }
  let url: string = `${Store.I.user}/api/user/chapters/analyzed?limit=${limit}&offset=${offset}`;
  if (q.trim().length > 0) {
    url += `&q=${encodeURIComponent(q.trim())}`;
  }
  if (storyOnly) {
    url += '&story_only=1';
  }
  const raw: string = await httpGet(url, Store.I.token);
  const data = JSON.parse(raw) as AnalyzedFilmsResp;
  if (!Array.isArray(data.items)) {
    data.items = [];
  }
  return data;
}

export async function fetchAnalyzedFilms(limit: number = 10): Promise<AnalyzedFilmItem[]> {
  const res: AnalyzedFilmsResp = await fetchAnalyzedFilmsPage(limit, 0);
  return res.items;
}

export async function toggleLlmPause(paused: boolean): Promise<boolean> {
  await httpPost(`${Store.I.user}/api/user/chapters/pause`, Store.I.token, JSON.stringify({ paused: paused }));
  AppStorage.setOrCreate<boolean>('amaneAiPaused', paused);
  const configured: boolean = AppStorage.get<boolean>('amaneAiConfigured') === true;
  AppStorage.setOrCreate<boolean>('amaneAiReady', configured && !paused);
  return paused;
}

export async function estimateBackfill(limit: number): Promise<BackfillEstimateResp> {
  const raw: string = await httpPost(`${Store.I.user}/api/user/chapters/backfill/estimate`,
    Store.I.token, JSON.stringify({ limit: limit }));
  return JSON.parse(raw) as BackfillEstimateResp;
}

export async function startBackfill(limit: number): Promise<string> {
  const raw: string = await httpPost(`${Store.I.user}/api/user/chapters/backfill/start`,
    Store.I.token, JSON.stringify({ limit: limit }));
  return raw;
}

export async function stopBackfill(): Promise<void> {
  await httpPost(`${Store.I.user}/api/user/chapters/backfill/stop`, Store.I.token, '{}');
}
