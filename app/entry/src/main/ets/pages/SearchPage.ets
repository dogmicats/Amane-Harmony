import { router, promptAction } from '@kit.ArkUI';
import { setPageFullScreen } from '../common/PageFullscreen';
import { BusinessError } from '@kit.BasicServicesKit';
import { httpDelete, httpGet, httpPost } from '../common/Http';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { Personalize } from '../common/Personalize';
import { BuildConfig } from '../common/BuildConfig';
import {
  BrowseResult, DetailParams, MediaItem, SearchHistoryItem, SearchHistoryList, SuggestItem, SuggestResult,
  SuggestTotals, emptySuggestTotals
} from '../common/Types';
import { safeItems, safeSearchHistory, safeSuggestResult } from '../common/Safe';
import {
  AGE_BANDS, MYRATING_OPTIONS, PREF_AGE_GENDER, SORT_OPTIONS, VERSION_OPTIONS, ChipOption, SortOption,
  ageBandParams, ageGenderParam, sortDefOf, sortLabelWith
} from '../common/BrowseOptions';
import { CollectionInfo, fetchCollections } from '../ext/collections/CollectionTypes';
import { PosterCard } from '../view/PosterCard';
import { BottomSheet, ChipGroup, ListToolbar, SortSheet } from '../view/ListSheets';
import { GlassCapsule, GlassGlyph, GlassBack} from '../view/GlassKit';
import { AiConfigData, PlotTagPageParams, fetchAiConfig, formatMs } from '../common/ChaptersApi';

/** 联想 / 搜索可选的类型，顺序即 chip 顺序、也是结果分组顺序。 */
const ALL_KINDS: string[] = ['film', 'actor', 'director', 'tag', 'series', 'studio'];
/** 除影片以外的实体类型：它们点了进的是各自的列表页，不是影片详情。 */
const ENTITY_KINDS: string[] = ['actor', 'director', 'tag', 'series', 'studio'];
/** 范围偏好存这里：上次选了哪几类，下次进搜索页沿用。 */
const KEY_SCOPE: string = 'search_scope';
/** 混搜时影片在联想里最多占几行（其余靠「看全部」进结果页）。 */
const FILM_SUG_CAP: number = 4;
/** 搜索历史在空态里最多显示几条（服务端存 30 条，这里只铺一屏够用的）。 */
const HISTORY_SHOW: number = 12;
/**
 * 结果少到这个数就试着放宽一次。
 * 只在多词查询上有意义 —— 单个词的 AND 与 OR 完全等价，放宽一次等于白发一次请求。
 */
const RELAX_UNDER: number = 3;
/**
 * 检索增强（简繁归一化 / 拼音首字母 / `browse?qmode=or`）从服务端哪一版开始有。
 * 这是**唯一的能力闸门**：低于它就既不发 `qmode`，也不显示「可输拼音或繁体」那行提示，
 * 免得向老服务端用户承诺一个根本不会发生的效果。服务端落地版本若有出入，只改这一行。
 */
const MIN_SRV_SEARCH: string = '1.3.47';
/**
 * 「可能不全」提示（`/search/expand`）从服务端哪一版开始有。
 * 单独一个闸门：它比检索增强晚一版，两个能力要分别判断，否则升一半的用户会看到
 * 一个永远转不出来的提示条。
 */
const MIN_SRV_EXPAND: string = '1.3.52';

interface KindOption {
  key: string;
  label: string;
}

/** 联想结果的分组：同一类的行放一块，省的在一长条里认类型。 */
interface SuggestGroup {
  key: string;
  label: string;
  total: number;
  items: SuggestItem[];
  /** 还有没显示完的：影片被截断时给「看全部」入口。 */
  more: boolean;
}

/**
 * 跳转参数自己声明：核心页面不 import 可插拔扩展里的类型，
 * 关掉扩展时这里也不该跟着红。形状与 ActorParams / FacetParams 一致。
 */
interface ActorNavParams {
  id: number;
  name: string;
}

interface FacetNavParams {
  kind: string;
  id: number;
  name: string;
}

/** /api/user/ping 的响应（只用版本号）。 */
interface PingInfo {
  ok: boolean;
  version: string;
  time: string;
}

/** 一次 browse 的结果（放宽判定要比对两遍的 total，所以单独装一下）。 */
interface BrowseHit {
  items: MediaItem[];
  total: number;
}

/**
 * 「这次没算进来、但看起来是同一个东西」的名字（`/search/expand` 的 missing）。
 * 服务端只做字面判断，所以界面上措辞要留余地：说「没算进来」，别说「这是同一类」。
 */
interface NearRow {
  kind: string;
  target: string;
  films: number;
  near: string;
}

/** POST /search/aliases 的请求体（ArkTS 不接受无类型字面量，必须显式声明）。 */
interface AliasTargetSpec {
  kind: string;
  target: string;
}

interface AliasPostBody {
  alias: string;
  targets: AliasTargetSpec[];
}

interface SearchVisualParams {
  channelId?: number;
}

interface SmartChapterHit {
  idx: number;
  title: string;
  start_ms: number;
  quote_text: string;
  thumb?: string;
}

interface SmartMovieItem extends MediaItem {
  match_tier?: string;
  match_reasons?: string[];
  matched_chapter?: SmartChapterHit;
  evidence_img?: string;
  evidence_ms?: number;
  evidence_label?: string;
}

interface SmartChipObj {
  id: string;
  kind: string;
  label: string;
  negated?: boolean;
}

interface SmartPinSpec {
  name: string;
  prompt_text: string;
  tags: string[];
}

interface SmartSearchBody {
  q: string;
  limit: number;
  drop_chips?: string[];
}

interface SmartStillItem {
  still_key: string;
  url: string;
  metadata_id: number;
  number: string;
  title: string;
  same_frame?: boolean;
  match_reason?: string;
}

interface SmartEntityItem {
  kind: string;
  id: number;
  name: string;
  cover: string;
  subtitle: string;
}

interface SmartSceneItem {
  metadata_id: number;
  number: string;
  title: string;
  chapter_idx: number;
  chapter_title: string;
  start_ms: number;
  quote_text: string;
  thumb: string;
  plot_tags?: string[];
}

interface SmartParsedQuery {
  terms?: string[];
  concepts?: string[];
  actors?: string[];
  plot_tags?: string[];
  moods?: string[];
  mood_labels?: string[];
  learned?: string[];
  fuzzy?: string[];
  chips?: string[];
  chip_objs?: SmartChipObj[];
  year?: string;
}

interface SmartSuggestionItem {
  kind: string;
  id: number;
  label: string;
  query: string;
  subtitle?: string;
}

interface SmartSearchResp {
  ok: boolean;
  q: string;
  parsed?: SmartParsedQuery;
  entities?: SmartEntityItem[];
  suggestions?: SmartSuggestionItem[];
  scenes?: SmartSceneItem[];
  movies: SmartMovieItem[];
  stills: SmartStillItem[];
  relaxed_reason?: string;
  pin_spec?: SmartPinSpec;
}

interface SearchRecItem {
  query: string;
  label: string;
  reason: string;
  bucket: string;
  hits: number;
}

interface SearchRecResp {
  ok: boolean;
  mode?: string;
  llm_enriched?: boolean;
  placeholders?: string[];
  featured?: SearchRecItem[];
  pills?: SearchRecItem[];
}

/** 「1.3.47」→ [1,3,47]；非法段按 0 算（服务端可能回 `dev` 之类）。 */
function verParts(ver: string): number[] {
  const out: number[] = [];
  const seg: string[] = ver.split('.');
  for (let i = 0; i < seg.length; i++) {
    const n: number = Number(seg[i]);
    out.push(Number.isFinite(n) ? n : 0);
  }
  return out;
}

/** 版本号逐段比较，缺的段当 0（`1.3` < `1.3.1`）。ver 为空视为「不知道」，一律判 false。 */
function verAtLeast(ver: string, min: string): boolean {
  if (ver.length === 0) {
    return false;
  }
  const a: number[] = verParts(ver);
  const b: number[] = verParts(min);
  const n: number = Math.max(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const x: number = i < a.length ? a[i] : 0;
    const y: number = i < b.length ? b[i] : 0;
    if (x !== y) {
      return x > y;
    }
  }
  return true;
}

/** 是否像番号（如 GHMT-36 / ABP-171）：精确命中时不走 OR 放宽，避免搜出两百部无关片。 */
function isCodeLike(q: string): boolean {
  return /^[A-Za-z]{2,10}[-_\s]?\d{1,6}[A-Za-z]?$/.test(q.trim());
}

/** 与服务端一致的拆词口径（空格 / - / _ / /），只数词数，用来判断放宽值不值得发。 */
function tokenCount(q: string): number {
  let parts: string[] = q.split(' ');
  const seps: string[] = ['-', '_', '/'];
  for (let s = 0; s < seps.length; s++) {
    const next: string[] = [];
    for (let i = 0; i < parts.length; i++) {
      const seg: string[] = parts[i].split(seps[s]);
      for (let j = 0; j < seg.length; j++) {
        next.push(seg[j]);
      }
    }
    parts = next;
  }
  let n: number = 0;
  for (let i = 0; i < parts.length; i++) {
    if (parts[i].trim().length > 0) {
      n++;
    }
  }
  return n;
}

function kindLabel(kind: string): string {
  if (kind === 'actor') {
    return '演员';
  }
  if (kind === 'director') {
    return '导演';
  }
  if (kind === 'tag') {
    return '标签';
  }
  if (kind === 'series') {
    return '系列';
  }
  if (kind === 'studio') {
    return '制片商';
  }
  return '影片';
}

/** 联想档位的中文名：服务端按 tier 排好序，这里只管贴标签。 */
function tierLabel(tier: number): string {
  if (tier === 1) {
    return '精确';
  }
  if (tier === 2) {
    return '相关';
  }
  return '更多';
}

/**
 * 智能搜索专属魔法胶囊：显式固定紧凑胶囊宽高（避免子层 width:100% 撑爆顶栏比例），
 * 融合魔法棒星标 + 极光渐变 + 轻盈星光粒子闪烁 + 流光扫过，离页即停零开销。
 */
@Component
struct SmartSearchCapsule {
  @Prop busy: boolean = false;
  onTap: () => void = () => {};

  @State private twinkle: number = 0;
  @State private sheenX: number = -46;
  private animTimer: number = -1;
  private step: number = 0;

  aboutToAppear(): void {
    this.startLoop();
  }

  aboutToDisappear(): void {
    if (this.animTimer >= 0) {
      clearInterval(this.animTimer);
      this.animTimer = -1;
    }
  }

  private startLoop(): void {
    if (this.animTimer >= 0) {
      return;
    }
    this.animTimer = setInterval(() => {
      this.step = (this.step + 1) % 6;
      animateTo({ duration: 900, curve: Curve.EaseInOut }, () => {
        this.twinkle = this.step % 2 === 0 ? 1 : 0;
      });
      if (this.step === 0 || this.step === 3) {
        this.sheenX = -44;
        animateTo({ duration: 1050, curve: Curve.EaseInOut }, () => {
          this.sheenX = 88;
        });
      }
    }, 950);
  }

  build() {
    Stack({ alignContent: Alignment.Center }) {
      // 1) 扫过胶囊的斜向流光条（高度严格 <= 38，绝不撑破胶囊）
      Column()
        .width(20)
        .height(38)
        .rotate({ angle: 20 })
        .translate({ x: this.sheenX })
        .linearGradient({
          angle: 90,
          colors: [['#00FFFFFF', 0], ['#4DFFFFFF', 0.5], ['#00FFFFFF', 1]]
        })
        .hitTestBehavior(HitTestMode.None)

      // 2) 4 颗轻盈星光粒子（严格落在 78x38 胶囊内）
      Text('✦')
        .fontSize(6.5)
        .fontColor('#FFF8D6')
        .opacity(0.28 + this.twinkle * 0.72)
        .scale({ x: 0.78 + this.twinkle * 0.35, y: 0.78 + this.twinkle * 0.35 })
        .position({ x: 7, y: 3 })
        .hitTestBehavior(HitTestMode.None)
      Column()
        .width(2.5)
        .height(2.5)
        .borderRadius(1.25)
        .backgroundColor('#E9D5FF')
        .opacity(0.92 - this.twinkle * 0.60)
        .position({ x: 23, y: 5 })
        .hitTestBehavior(HitTestMode.None)
      Text('✦')
        .fontSize(6)
        .fontColor('#FFFFFF')
        .opacity(0.90 - this.twinkle * 0.58)
        .scale({ x: 1.05 - this.twinkle * 0.30, y: 1.05 - this.twinkle * 0.30 })
        .position({ x: 63, y: 4 })
        .hitTestBehavior(HitTestMode.None)
      Column()
        .width(2.5)
        .height(2.5)
        .borderRadius(1.25)
        .backgroundColor('#FDE68A')
        .opacity(0.32 + this.twinkle * 0.65)
        .position({ x: 52, y: 29 })
        .hitTestBehavior(HitTestMode.None)

      // 3) 前景：魔法棒图标 + 智搜文案
      Row({ space: 4 }) {
        SymbolGlyph($r('sys.symbol.wand_and_stars'))
          .fontSize(13.5)
          .fontColor(['#FFFFFF'])
          .rotate({ angle: this.twinkle > 0.5 ? -8 : 4 })
        Text(this.busy ? '探索中' : '搜索')
          .fontSize(12.5)
          .fontWeight(FontWeight.Bold)
          .fontColor('#FFFFFF')
          .maxLines(1)
      }
      .alignItems(VerticalAlign.Center)
    }
    .width(this.busy ? 86 : 76)
    .height(38)
    .borderRadius(19)
    .linearGradient({
      angle: 125,
      colors: [[Theme.ACCENT, 0.0], ['#8B5CF6', 0.56], ['#C084FC', 1.0]]
    })
    .clip(true)
    .border({ width: 0.75, color: '#66FFFFFF' })
    .shadow({ radius: 12, color: Theme.accentAlpha(0.42), offsetY: 2 })
    .onClick(() => {
      this.onTap();
    })
  }
}

/** 搜索结果纯净剧照瓦片：画面零文字遮挡，轻点进影片，长按呼出「找类似画面 / 查看大图 / 查看影片」。 */
@Component
struct SmartStillTile {
  @Prop still: SmartStillItem;
  onTap: () => void = () => {};
  onZoom: () => void = () => {};
  onFindSimilar: () => void = () => {};

  @Builder
  StillMenu() {
    Menu() {
      MenuItem({ content: '找类似画面' })
        .onClick(() => { this.onFindSimilar(); })
      MenuItem({ content: '查看大图' })
        .onClick(() => { this.onZoom(); })
      if (this.still.metadata_id > 0) {
        MenuItem({ content: this.still.number.length > 0 ? `查看影片 · ${this.still.number}` : '查看所属影片' })
          .onClick(() => { this.onTap(); })
      }
    }
  }

  build() {
    Image(Store.I.img(this.still.url).indexOf('/img?') >= 0 && Store.I.img(this.still.url).indexOf('&w=') < 0
      ? `${Store.I.img(this.still.url)}&w=480` : Store.I.img(this.still.url))
      .width('100%')
      .aspectRatio(16 / 10)
      .objectFit(ImageFit.Cover)
      .borderRadius(10)
      .backgroundColor(Theme.CARD)
      .border({ width: 0.5, color: '#22FFFFFF' })
      .onClick(() => {
        this.onTap();
      })
      .bindContextMenu(this.StillMenu, ResponseType.LongPress)
  }
}

@Entry
@Component
struct SearchPage {
  /** 海报列数：设置页与双指捏合共用同一个值（2.5.2）。 */
  @StorageProp('amaneCols') posterCols: number = 3;
  @State keyword: string = '';
  @State items: MediaItem[] = [];
  @State total: number = 0;
  @State loading: boolean = false;
  @State searched: boolean = false;
  @State sugs: SuggestItem[] = [];
  /** 各实体类型的命中总数（服务端 totals），分组标题上的「共 N」用它。 */
  @State totals: SuggestTotals = emptySuggestTotals();
  /** 服务端真正支持的类型；首帧还不知道，capsKnown=false 时不灰任何 chip。 */
  @State supported: string[] = [];
  @State capsKnown: boolean = false;
  /** 老服务端（不认识 types）——只可能回影片，给一条橙色说明。 */
  @State legacy: boolean = false;
  /**
   * 老服务端时连的是哪个地址、它自报什么版本。
   * 但 App 实际还在打 8770 / 外网域名（`no supported` 只看得到现象看不到是谁）。
   */
  @State legacyAddr: string = '';
  @State legacyVer: string = '';
  /**
   * 服务端自报版本，开页 ping 一次。
   * 检索增强（拼音 / 繁简 / qmode）靠它开关：空 = 还没问到，一律当「不支持」处理，
   * 宁可少给一个提示，也不要在老服务端上显示用不上的承诺。
   */
  @State srvVer: string = '';
  /** 本次结果是不是走了 OR 放宽；用户改词、或点「改回严格」就清掉。 */
  @State relaxed: boolean = false;
  /** 「可能不全」：这次没算进来、但看起来是同一个东西的名字（最多 2 条）。 */
  @State nearRows: NearRow[] = [];
  /** 用户点过「不是」的词：同一个词不再重复提示。 */
  @State nearMuted: string = '';
  /** 放宽前的严格命中数，提示条里用来对比（0 表示严格匹配一条都没有）。 */
  @State strictTotal: number = 0;
  /** 本次搜索范围（多选）：film / actor / director / tag / series / studio。 */
  @State scope: string[] = ALL_KINDS.slice(0);
  /** 结果页顶部的实体命中（演员 / 分类），点进去是对应的列表页。 */
  @State ents: SuggestItem[] = [];
  /** 搜索历史（服务端存的，重装/换设备都还在）。 */
  @State hist: SearchHistoryItem[] = [];
  /** 「清空」要点两次：第一次把文案换成确认词，3 秒内没再点就恢复。 */
  @State confirmClear: boolean = false;
  /** 结果条件：出演年龄分桶 / 我的评分 / 收藏夹 + 排序，key 与媒体库共用一份。 */
  @State fAge: string = '';
  /** 出演年龄看哪个性别：female（默认）/ male，与媒体库、详情页共用一份偏好。 */
  @State fAgeGender: string = 'female';
  @State fMyRating: string = '';
  @State fCollection: string = '';
  /** 多版本（2.5.7.7）：'' 全部 / '1' 多版本 / '0' 单文件，与媒体库同一套 key。 */
  @State fMulti: string = '';
  @State collectionChips: ChipOption[] = [];
  @State sort: string = 'recent';
  @State order: string = 'desc';
  /** 排序 / 筛选抽屉（2.5.6.13 起与媒体库、分类墙、收藏同一套）。 */
  @State showSort: boolean = false;
  @State showFilter: boolean = false;
  /** 统一搜索：有可用 AI API 时默认开启智能搜片；未配置或暂停时自动降级回旧版基础搜索。 */
  @State smartMode: boolean = AppStorage.get<boolean>('amaneAiKnown') === true
    ? AppStorage.get<boolean>('amaneAiReady') === true : false;
  @State aiKnown: boolean = AppStorage.get<boolean>('amaneAiKnown') === true;
  @State aiConfigured: boolean = AppStorage.get<boolean>('amaneAiConfigured') === true;
  @State aiPaused: boolean = AppStorage.get<boolean>('amaneAiPaused') === true;
  @State aiBannerDismissed: boolean = false;
  @State veNeedOnboard: boolean = false;
  @State veTierLabel: string = '';
  @State smartTab: string = 'movies';
  @State smartLoading: boolean = false;
  @State smartMovies: SmartMovieItem[] = [];
  @State smartStills: SmartStillItem[] = [];
  @State smartEntities: SmartEntityItem[] = [];
  @State smartSuggestions: SmartSuggestionItem[] = [];
  @State smartScenes: SmartSceneItem[] = [];
  @State smartIntentChips: string[] = [];
  @State smartChipObjs: SmartChipObj[] = [];
  @State droppedChips: string[] = [];
  @State smartRelaxedReason: string = '';
  @State showPartial: boolean = false;
  @State searchError: string = '';
  /** 个性化推荐搜索（搜索框灰色推荐词 + 推荐发现卡 + 灵感胶囊） */
  @State recPlaceholders: string[] = [];
  @State recPhIdx: number = 0;
  @State recFeatured: SearchRecItem[] = [];
  @State recPills: SearchRecItem[] = [];
  @State recLoading: boolean = false;
  private seq: number = 0;
  private sugSeq: number = 0;
  private sugTimer: number = -1;
  private clearTimer: number = -1;
  private phTimer: number = -1;
  /**
   * 联想的两个「看得见」的状态（2026-11-17 九改）。
   *
   * 用户报「输入以后不会自动弹出联想了，不知道是不是外网卡」——
   * 原来联想失败只在 console 里打一行，界面上什么都没有，于是「慢」和「挂」长得一模一样。
   * 现在：请求在飞 → 空态里显示「正在联想…」；请求失败 → 显示错误码 + 一个「重试」。
   */
  @State sugLoading: boolean = false;
  @State sugError: string = '';

  aboutToAppear(): void {
    this.loadHistory();
    this.loadCollections();
    // 版本号决定「提示」与「放宽」开不开；一次 ping 就够，别等用到时才问
    this.probeVersion();
    // 探测大模型 API 是否已配置：未配置自动降级旧版基础搜索，配置后自动启用 AI 智能搜索
    this.probeAiConfig();
    this.probeVisionOnboard();
    // 优先秒读预取缓存，再异步拉取最新个性化推荐词（零白屏闪烁）
    const cachedRec: string | undefined = AppStorage.get<string>('amaneSearchRecJson');
    if (cachedRec !== undefined && cachedRec.length > 2) {
      this.applyRecPayload(cachedRec);
    }
    this.loadRecommendations(false);
    this.fAgeGender = Store.I.prefString(PREF_AGE_GENDER, 'female');
    // 从分类页点「自建系列 / 自建标签」进来时直接带上词（2.5.5.4）
    this.applyIncomingKeyword();
    const saved: string = Store.I.prefString(KEY_SCOPE, '');
    if (saved.length === 0) {
      return;
    }
    const picked: string[] = [];
    const parts: string[] = saved.split(',');
    for (let i = 0; i < parts.length; i++) {
      const key: string = parts[i].trim();
      if (ALL_KINDS.indexOf(key) >= 0 && picked.indexOf(key) < 0 && this.kindEnabled(key)) {
        picked.push(key);
      }
    }
    if (picked.length > 0) {
      this.scope = picked;
    }
  }

  aboutToDisappear(): void {
    if (this.sugTimer >= 0) {
      clearTimeout(this.sugTimer);
      this.sugTimer = -1;
    }
    if (this.clearTimer >= 0) {
      clearTimeout(this.clearTimer);
      this.clearTimer = -1;
    }
    if (this.phTimer >= 0) {
      clearInterval(this.phTimer);
      this.phTimer = -1;
    }
  }

  /**
   * 带词进来就立刻搜一次。虚拟分类（用户自建的系列 / 标签）在库里没有 id，
   * 点进去只能走搜索 —— 服务端的搜索本来就匹配系列名和厂牌名。
   */
  private applyIncomingKeyword(): void {
    const p = router.getParams() as Record<string, Object>;
    if (p === undefined || p === null) {
      return;
    }
    const raw = p.keyword;
    if (raw === undefined || raw === null) {
      return;
    }
    const kw: string = `${raw}`.trim();
    if (kw.length === 0) {
      return;
    }
    this.keyword = kw;
    this.commitSearch();
  }

  /** 这个类型在当前包里有没有对应扩展（public 通道两扩展都开，自用两条也都开）。 */
  private kindEnabled(kind: string): boolean {
    if (kind === 'actor') {
      return BuildConfig.ENABLE_ACTORS;
    }
    if (kind === 'film') {
      return true;
    }
    return BuildConfig.ENABLE_FACETS;
  }

  private filmOn(): boolean {
    return this.scope.indexOf('film') >= 0;
  }

  private entKinds(): string[] {
    const out: string[] = [];
    for (let i = 0; i < ENTITY_KINDS.length; i++) {
      if (this.scope.indexOf(ENTITY_KINDS[i]) >= 0) {
        out.push(ENTITY_KINDS[i]);
      }
    }
    return out;
  }

  private kindOptions(): KindOption[] {
    const out: KindOption[] = [];
    for (let i = 0; i < ALL_KINDS.length; i++) {
      const key: string = ALL_KINDS[i];
      if (this.kindEnabled(key)) {
        out.push({ key: key, label: kindLabel(key) });
      }
    }
    return out;
  }

  /** 服务端明确说了没有的类型：chip 灰掉、点了给提示，别让人以为筛过了。 */
  private offKind(key: string): boolean {
    if (!this.capsKnown || key === 'film') {
      return false;
    }
    return this.supported.indexOf(key) < 0;
  }

  /**
   * 多选范围：点一下切换，至少留一项（全取消等于没有搜索对象）。
   * 改完立刻作废在飞的联想与结果，并重跑当前关键词。
   */
  private toggleKind(key: string): void {
    if (this.offKind(key)) {
      promptAction.showToast({
        message: this.legacy
          ? `服务端 ${this.legacyVer.length > 0 ? this.legacyVer : '版本偏低'} 只支持影片联想，升级到 1.3.12+ 后可用`
          : `服务端没开「${kindLabel(key)}」搜索，装好对应扩展后可用`,
        duration: 2000
      });
      return;
    }
    const idx: number = this.scope.indexOf(key);
    if (idx >= 0) {
      if (this.scope.length <= 1) {
        promptAction.showToast({ message: '至少保留一项搜索范围', duration: 1500 });
        return;
      }
      const next: string[] = this.scope.slice(0);
      next.splice(idx, 1);
      this.scope = next;
    } else {
      const next: string[] = this.scope.slice(0);
      next.push(key);
      next.sort((a: string, b: string) => ALL_KINDS.indexOf(a) - ALL_KINDS.indexOf(b));
      this.scope = next;
    }
    Store.I.prefSetString(KEY_SCOPE, this.scope.join(','));
    this.reflow();
  }

  /** 范围变了：已经显示的结果 / 联想全部按新范围重来。 */
  private reflow(): void {
    this.seq++;
    this.loading = false;
    this.searched = false;
    this.ents = [];
    this.relaxed = false;
    this.strictTotal = 0;
    const text: string = this.keyword.trim();
    if (text.length === 0) {
      return;
    }
    this.suggest(text);
  }

  /**
   * 搜索联想：输入即搜，不等点按钮。
   * 防抖 300ms；服务端按「精确 → 相关 → 扩大」三档递进返回，
   * 准确的排前面，没有准确的才弹模糊的，模糊不够就再扩大范围。
   * `types` 是这次勾选的类型，影片和演员 / 分类可以同时要。
   */
  private onKeyword(value: string): void {
    this.keyword = value;
    if (this.sugTimer >= 0) {
      clearTimeout(this.sugTimer);
      this.sugTimer = -1;
    }
    // 关键词一改，上一次的结果就过期了：在飞的请求按 seq 作废，
    // 否则它回来以后会把「搜索结果」又铺回去，把联想列表顶掉。
    this.seq++;
    this.searched = false;
    this.loading = false;
    this.smartLoading = false;
    this.searchError = '';
    // 词变了，「放宽」这件事就不再成立：旧提示留着会让人以为新结果也是放宽来的
    this.relaxed = false;
    this.strictTotal = 0;
    // 上一次的失败提示也跟着作废：新词还没求过就别摆旧错误
    this.sugError = '';

    const text: string = value.trim();
    if (text.length === 0) {
      this.sugs = [];
      this.totals = emptySuggestTotals();
      this.sugLoading = false;
      return;
    }
    this.sugTimer = setTimeout(() => {
      this.sugTimer = -1;
      this.suggest(text);
    }, 300);
  }

  /** 服务端能力对齐：老服务端只回影片，扩展关掉的类型从范围里摘掉。 */
  private applyCaps(r: SuggestResult): void {
    this.legacy = r.legacy;
    if (r.legacy) {
      // 老服务端只有影片这一类：把 chip 也灰掉，别让人以为「勾了但没生效」
      this.capsKnown = true;
      this.supported = ['film'];
      if (this.scope.indexOf('film') < 0 || this.scope.length > 1) {
        this.scope = ['film'];
      }
      if (this.legacyAddr.length === 0) {
        this.legacyAddr = Store.I.user;
      }
      // 开页那次 ping 可能还没回来 / 失败过：这里兜一次，别重复问
      if (this.srvVer.length === 0) {
        this.probeVersion();
      }
      return;
    }
    this.capsKnown = true;
    this.supported = r.supported;
    const kept: string[] = [];
    for (let i = 0; i < this.scope.length; i++) {
      const key: string = this.scope[i];
      if (key === 'film' || r.supported.indexOf(key) >= 0) {
        kept.push(key);
      }
    }
    if (kept.length > 0 && kept.length !== this.scope.length) {
      this.scope = kept;
      Store.I.prefSetString(KEY_SCOPE, kept.join(','));
    }
  }

  /**
   * 问一次服务端版本：老服务端的提示里要写清「打到哪台、几版」，省得以为是客户端坏了；
   * 新服务端这边用它当检索增强（拼音 / 繁简 / qmode）的开关。
   */
  private async probeVersion(): Promise<void> {
    try {
      const raw: string = await httpGet(`${Store.I.user}/api/user/ping`, Store.I.token);
      const data = JSON.parse(raw) as PingInfo;
      const ver: string = data.version === undefined || data.version === null ? '' : data.version;
      if (ver.length > 0) {
        this.srvVer = ver;
        if (this.legacy) {
          this.legacyVer = ver;
        }
      }
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] ping: ${e.code} ${e.message}`);
    }
  }

  private async probeAiConfig(): Promise<void> {
    try {
      const cfg: AiConfigData = await fetchAiConfig();
      const configured: boolean = cfg.llm_configured === true;
      const paused: boolean = cfg.paused === true;
      const ready: boolean = configured && !paused;
      const prevSmart: boolean = this.smartMode;
      this.aiKnown = true;
      this.aiConfigured = configured;
      this.aiPaused = paused;
      this.smartMode = ready;
      if (prevSmart !== ready) {
        this.loadRecommendations(false);
      }
      // 若从配置页刚配好 API 返回且已有搜索词，自动平滑升级重跑一次智能搜索
      if (!prevSmart && ready && this.searched && this.keyword.trim().length > 0) {
        this.runSmartSearch(this.keyword.trim());
      } else if (prevSmart && !ready && this.searched && this.keyword.trim().length > 0) {
        this.search(this.keyword.trim());
      }
    } catch (_err) {
      // 老服务端或暂不可达时安全降级到旧版搜索
      this.aiKnown = true;
      this.aiConfigured = false;
      this.aiPaused = false;
      this.smartMode = false;
    }
  }

  private async probeVisionOnboard(): Promise<void> {
    try {
      const raw: string = await httpGet(`${Store.I.user}/api/user/vision/engine`, Store.I.token);
      const obj = JSON.parse(raw) as Record<string, Object>;
      this.veNeedOnboard = obj.need_onboarding === true;
      const hw = obj.hardware as Record<string, Object> | undefined;
      if (hw !== undefined && hw !== null) {
        this.veTierLabel = hw.best_tier_label !== undefined ? String(hw.best_tier_label) : '';
      }
    } catch (_e) {
      // ignore
    }
  }

  private async dismissVisionOnboard(): Promise<void> {
    this.veNeedOnboard = false;
    try {
      await httpPost(`${Store.I.user}/api/user/vision/engine/onboard-dismiss`, Store.I.token, '{}', 8000);
    } catch (_e) {
      // ignore
    }
  }

  private openAiSetup(): void {
    router.pushUrl({ url: this.aiConfigured && this.aiPaused ? 'pages/SettingsAiPage' : 'pages/AiApiConfigPage' });
  }

  private startPlaceholderRotation(): void {
    if (this.phTimer >= 0) {
      clearInterval(this.phTimer);
      this.phTimer = -1;
    }
    if (this.recPlaceholders.length <= 1) {
      return;
    }
    this.phTimer = setInterval(() => {
      if (this.keyword.trim().length === 0 && !this.searched && this.recPlaceholders.length > 1) {
        this.recPhIdx = (this.recPhIdx + 1) % this.recPlaceholders.length;
      }
    }, 5500);
  }

  private applyRecPayload(raw: string): void {
    try {
      const obj = JSON.parse(raw) as SearchRecResp;
      if (obj === undefined || obj === null || obj.ok !== true) {
        return;
      }
      if (Array.isArray(obj.placeholders) && obj.placeholders.length > 0) {
        const phs: string[] = [];
        for (let i = 0; i < obj.placeholders.length; i++) {
          const s: string = String(obj.placeholders[i] || '').trim();
          if (s.length > 0) {
            phs.push(s);
          }
        }
        if (phs.length > 0) {
          this.recPlaceholders = phs;
          this.recPhIdx = 0;
          this.startPlaceholderRotation();
        }
      }
      if (Array.isArray(obj.featured)) {
        this.recFeatured = obj.featured.slice(0, 4);
      }
      if (Array.isArray(obj.pills)) {
        this.recPills = obj.pills.slice(0, 8);
      }
    } catch (_e) {
      // ignore malformed payload
    }
  }

  private async loadRecommendations(isRefresh: boolean = false): Promise<void> {
    if (this.recLoading && isRefresh) {
      return;
    }
    this.recLoading = true;
    try {
      const mode: string = this.smartMode ? 'smart' : 'classic';
      const exclList: string[] = [];
      if (isRefresh) {
        for (let i = 0; i < this.recFeatured.length; i++) {
          exclList.push(this.recFeatured[i].query);
        }
        for (let i = 0; i < this.recPills.length; i++) {
          exclList.push(this.recPills[i].query);
        }
      }
      const exclQs: string = exclList.length > 0
        ? `&exclude=${encodeURIComponent(exclList.slice(0, 16).join('|'))}` : '';
      const url: string = `${Store.I.user}/api/user/search/recommendations?mode=${mode}&refresh=${isRefresh ? 1 : 0}${exclQs}`;
      const raw: string = await httpGet(url, Store.I.token, 10000);
      this.applyRecPayload(raw);
      AppStorage.setOrCreate<string>('amaneSearchRecJson', raw);
    } catch (_err) {
      // 静默容错，保留已有缓存或默认占位提示
    } finally {
      this.recLoading = false;
    }
  }

  /** 当前可供「空输入一键直搜」的灰色推荐词。 */
  private currentSearchablePlaceholder(): string {
    if (this.recPlaceholders.length === 0) {
      return '';
    }
    const idx: number = this.recPhIdx % this.recPlaceholders.length;
    return (this.recPlaceholders[idx] || '').trim();
  }

  private activeGrayPlaceholder(): string {
    const rec: string = this.currentSearchablePlaceholder();
    if (rec.length > 0) {
      return rec;
    }
    return this.smartMode ? '输入你想看的画面、演员或剧情' : '搜番号、片名、演员或标签';
  }

  private recBucketColor(bucket: string): string {
    if (bucket === 'taste') {
      return '#FFFF8EB8';
    }
    if (bucket === 'history') {
      return '#FFC4B5FD';
    }
    if (bucket === 'inventory') {
      return '#FFFFD06B';
    }
    return '#FF7DD3FC';
  }

  private recBucketBg(bucket: string): string {
    if (bucket === 'taste') {
      return '#24FF5E99';
    }
    if (bucket === 'history') {
      return '#248B5CF6';
    }
    if (bucket === 'inventory') {
      return '#24F5A623';
    }
    return '#2438BDF8';
  }

  /** 服务端认不认「拼音 / 繁简 / qmode」这套：版本号未知时一律当不认。 */
  private searchPlus(): boolean {
    return verAtLeast(this.srvVer, MIN_SRV_SEARCH);
  }

  private expandPlus(): boolean {
    return verAtLeast(this.srvVer, MIN_SRV_EXPAND);
  }

  private toast(text: string): void {
    try {
      promptAction.showToast({ message: text, duration: 2000 });
    } catch (err) {
      const e = err as BusinessError;
      console.info(`[amane] toast: ${e.code} ${e.message}`);
    }
  }

  /**
   * 问服务端：这个词有没有「库里还有个名字很像、但没算进来」的缺口。
   *
   * 为什么要有这一步：别名解决的不止「搜不到」。搜「搜查官」出 188 条看着挺好，
   * 可库里还有个标签叫「女捜查官」（67 部，日文写法），一个字之差全被漏掉 ——
   * 用户不会知道，也就不会去建别名。这里主动把缺口摆出来。
   * 纯字面判断，所以下面提示条的措辞是「没算进来」，不是「这是同一类」。
   */
  private async probeNear(query: string): Promise<void> {
    if (!this.expandPlus() || query.length === 0 || this.nearMuted === query) {
      this.nearRows = [];
      return;
    }
    try {
      const url: string = `${Store.I.user}/api/user/search/expand?q=${encodeURIComponent(query)}`;
      const raw: string = await httpGet(url, Store.I.token);
      const obj = JSON.parse(raw) as Record<string, Object>;
      const list: NearRow[] = [];
      const arr: NearRow[] = obj.missing as NearRow[];
      if (arr !== undefined && arr !== null) {
        for (let i = 0; i < arr.length && i < 2; i++) {
          const it: NearRow = arr[i];
          const target: string = it.target === undefined || it.target === null
            ? '' : String(it.target);
          const films: number = Number(it.films);
          if (target.length === 0 || !(films > 0)) {
            continue;
          }
          list.push({
            kind: it.kind === undefined || it.kind === null ? 'tag' : String(it.kind),
            target: target,
            films: films,
            near: it.near === undefined || it.near === null ? '' : String(it.near)
          });
        }
      }
      this.nearRows = this.keyword.trim() === query ? list : [];
    } catch (err) {
      const e = err as BusinessError;
      console.info(`[amane] expand: ${e.code} ${e.message}`);
      this.nearRows = [];
    }
  }

  /** 「一起算」：把漏掉的名字挂到这个词下，然后重搜一次（结果立刻变多）。 */
  private async adoptNear(row: NearRow): Promise<void> {
    const q: string = this.keyword.trim();
    if (q.length === 0) {
      return;
    }
    try {
      const spec: AliasTargetSpec = { kind: row.kind, target: row.target };
      const body: AliasPostBody = { alias: q, targets: [spec] };
      await httpPost(`${Store.I.user}/api/user/search/aliases`, Store.I.token,
        JSON.stringify(body));
      this.nearRows = [];
      this.toast(`已记住：${q} 也包含「${row.target}」`);
      this.search(q, true);
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] adopt near: ${e.code} ${e.message}`);
      this.toast('没加上，稍后再试');
    }
  }

  /** 打一次 suggest 接口（抽出来是为了失败时能换一种范围重试）。 */
  private async fetchSuggest(text: string, types: string): Promise<SuggestResult> {
    const url: string = `${Store.I.user}/api/user/suggest?q=${encodeURIComponent(text)}`
      + `&types=${types}&per=3`;
    const raw: string = await httpGet(url, Store.I.token);
    return safeSuggestResult(JSON.parse(raw) as SuggestResult);
  }

  /**
   * 搜索联想：输入即搜，不等点按钮。
   *
   * 2026-11-17 九改（用户报「联想不弹了」）：
   * 1. **失败不再静默**：以前只在 console 打一行，界面看起来跟「还在等」一样。
   *    现在有 `sugLoading` / `sugError` 两个状态，空态里直接显示。
   * 2. **失败自动降级重试**：多类型联想里演员/标签那几类是扩展补的，
   *    某个扩展没装好或挂了，服务端可能整条请求 500 —— 这时退一步只搜影片，
   *    至少「番号/标题联想」还在。这是原来「一条都不弹」最可能的成因。
   */
  private async suggest(text: string): Promise<void> {
    this.sugSeq++;
    const mine: number = this.sugSeq;
    this.sugLoading = true;
    try {
      const result: SuggestResult = await this.fetchSuggest(text, this.scope.join(','));
      if (mine !== this.sugSeq) {
        return; // 已有更新的输入，丢弃过期结果
      }
      this.sugError = '';
      this.applyCaps(result);
      this.sugs = result.items;
      this.totals = result.totals;
    } catch (err) {
      // 混搜失败 → 只搜影片再来一次
      if (this.scope.length > 1) {
        try {
          const only: SuggestResult = await this.fetchSuggest(text, 'film');
          if (mine !== this.sugSeq) {
            return;
          }
          this.sugs = only.items;
          this.totals = only.totals;
          this.sugError = only.items.length > 0 ? '' : '只联想了影片，其它类型这次没返回';
          return;
        } catch (err2) {
          const e2 = err2 as BusinessError;
          console.error(`[amane] suggest(film): ${e2.code} ${e2.message}`);
        }
      }
      if (mine !== this.sugSeq) {
        return;
      }
      const e = err as BusinessError;
      console.error(`[amane] suggest: ${e.code} ${e.message}`);
      this.sugError = `联想失败（${e.code}）`;
    } finally {
      if (mine === this.sugSeq) {
        this.sugLoading = false;
      }
    }
  }

  /** 收藏夹筛选项来自 collections 扩展；关掉扩展时整行不显示，条件也别带出去。 */
  private async loadCollections(): Promise<void> {
    if (!BuildConfig.ENABLE_COLLECTIONS) {
      return;
    }
    try {
      const lists: CollectionInfo[] = await fetchCollections();
      const opts: ChipOption[] = [
        { key: '', label: '全部' },
        { key: 'none', label: '未归类' }
      ];
      for (let i = 0; i < lists.length; i++) {
        opts.push({ key: `${lists[i].id}`, label: lists[i].name });
      }
      this.collectionChips = opts;
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] search collections: ${e.code} ${e.message}`);
    }
  }

  /** 条件改了：已经在结果页就立刻按新条件重搜；还在联想态就留到下次点「搜索」。 */
  private rerun(): void {
    const q: string = this.keyword.trim();
    if (this.searched && q.length > 0) {
      this.search(q);
    }
  }

  /**
   * 打一次 `browse?q=`，条件（年龄 / 评分 / 清单 / 排序）与结果页网格完全一致。
   * `orMode` 为真时带 `qmode=or`：所有词「命中任意一个」即可，用于结果过少时放宽。
   */
  private async fetchBrowse(query: string, orMode: boolean): Promise<BrowseHit> {
    const parts: string[] = [
      `q=${encodeURIComponent(query)}`, `limit=60`,
      `sort=${this.sort}`, `order=${this.order}`
    ];
    const ageParts: string[] = ageBandParams(this.fAge);
    for (let i = 0; i < ageParts.length; i++) {
      parts.push(ageParts[i]);
    }
    // 性别只在用到年龄时带上（区间筛选或按年龄排序）。
    if (this.fAge.length > 0 || this.sort === 'cast_age') {
      parts.push(ageGenderParam(this.fAgeGender));
    }
    if (this.fMyRating.length > 0) {
      parts.push(`myrating=${this.fMyRating}`);
    }
    if (this.fCollection.length > 0) {
      parts.push(`collection=${this.fCollection}`);
    }
    if (this.fMulti.length > 0) {
      parts.push(`multi=${this.fMulti}`);
    }
    if (orMode) {
      parts.push('qmode=or');
    }
    const url: string = `${Store.I.user}/api/user/browse?${parts.join('&')}`;
    const raw: string = await httpGet(url, Store.I.token);
    const result: BrowseResult = JSON.parse(raw) as BrowseResult;
    const its: MediaItem[] = safeItems(result.items);
    const tot: number = result.total === undefined || result.total === null ? its.length : result.total;
    return { items: its, total: tot };
  }

  /**
   * 完整结果：勾了影片就去 browse 拉网格；勾了实体再单独拉一遍联想接口
   * （那次只带实体类型，per 放宽到 8，够结果页顶部横条用）。
   *
   * **放宽**（`forceStrict=false` 时）：多词查询且严格命中不足 3 条，就再打一次
   * `qmode=or`；只有真的多出结果才采用，并挂「已放宽匹配」提示条。
   * 服务端版本不够 / 问不到版本时这一步整段跳过 —— 老服务端不认 `qmode`，
   * 打了也只会拿到同一份结果，却会让人误以为「放宽了还是这些」。
   */
  private async search(text: string, forceStrict: boolean = false): Promise<void> {
    const query: string = text.trim();
    if (query.length === 0) {
      this.items = [];
      this.ents = [];
      this.searched = false;
      this.relaxed = false;
      this.loading = false;
      this.searchError = '';
      return;
    }
    this.seq++;
    const mine: number = this.seq;
    this.loading = true;
    this.smartLoading = false;
    this.searchError = '';
    this.relaxed = false;
    this.strictTotal = 0;
    const kinds: string[] = this.entKinds();
    try {
      const filmTask: Promise<BrowseHit | undefined> = this.filmOn()
        ? this.fetchBrowse(query, false)
        : Promise.resolve(undefined);
      const entTask: Promise<SuggestItem[]> = kinds.length > 0
        ? httpGet(
            `${Store.I.user}/api/user/suggest?q=${encodeURIComponent(query)}&types=${kinds.join(',')}&per=8`,
            Store.I.token
          ).then((raw: string) => safeSuggestResult(JSON.parse(raw) as SuggestResult).items)
          .catch((err: BusinessError) => {
            console.error(`[amane] search ents: ${err.code} ${err.message}`);
            return [];
          })
        : Promise.resolve([]);

      const first: BrowseHit | undefined = await filmTask;
      if (mine !== this.seq) {
        return;
      }
      if (first !== undefined) {
        this.items = first.items;
        this.total = first.total;
        // 单词查询或已精确命中番号时，不放宽成 OR（避免 GHMT-36 放宽出两百部无关片）
        const worth: boolean = !forceStrict && tokenCount(query) >= 2
          && !(isCodeLike(query) && first.total >= 1)
          && first.total < RELAX_UNDER && this.searchPlus();
        if (worth) {
          try {
            const wide: BrowseHit = await this.fetchBrowse(query, true);
            if (mine !== this.seq) {
              return;
            }
            if (wide.total > first.total) {
              this.items = wide.items;
              this.total = wide.total;
              this.relaxed = true;
              this.strictTotal = first.total;
            }
          } catch (errWide) {
            const ew = errWide as BusinessError;
            console.info(`[amane] search relax: ${ew.code} ${ew.message}`);
          }
        }
      } else {
        this.items = [];
        this.total = 0;
      }

      const entList: SuggestItem[] = await entTask;
      if (mine !== this.seq) {
        return;
      }
      this.ents = entList;
      this.searched = true;
      // 有结果才值得问「是不是还漏了谁」：一条都没有的情况走「待处理」那条线
      if (this.total > 0 && this.filmOn()) {
        this.probeNear(query);
      } else {
        this.nearRows = [];
      }
    } catch (err) {
      if (mine !== this.seq) {
        return;
      }
      const e = err as BusinessError;
      console.error(`[amane] search: ${e.code} ${e.message}`);
      this.searchError = `搜索请求失败（${e.code !== undefined ? e.code : '网络超时'}），点重试再试一次`;
      this.searched = true;
    } finally {
      if (mine === this.seq) {
        this.loading = false;
      }
    }
  }

  /** 点「搜索」按钮或回车：空输入时自动按灰色推荐词一键直搜（成熟搜索栏体验）。 */
  private commitSearch(): void {
    if (this.sugTimer >= 0) {
      clearTimeout(this.sugTimer);
      this.sugTimer = -1;
    }
    let q: string = this.keyword.trim();
    if (q.length === 0) {
      const ph: string = this.currentSearchablePlaceholder();
      if (ph.length === 0) {
        return;
      }
      this.keyword = ph;
      q = ph;
    }
    this.recordHistory(q);
    if (this.smartMode) {
      this.runSmartSearch(q);
      return;
    }
    this.search(q);
  }

  private reportSmartFeedback(mid: number): void {
    const q: string = this.keyword.trim();
    if (q.length === 0 || mid <= 0) {
      return;
    }
    httpPost(`${Store.I.user}/api/user/search/feedback`, Store.I.token,
      JSON.stringify({ q: q, metadata_id: mid }), 4000).catch(() => {});
  }

  private hasSmartRichCards(): boolean {
    for (let i = 0; i < this.smartMovies.length; i++) {
      const m: SmartMovieItem = this.smartMovies[i];
      if ((m.match_reasons !== undefined && m.match_reasons.length > 0 && m.match_reasons[0].length > 0)
        || m.matched_chapter !== undefined) {
        return true;
      }
    }
    return false;
  }

  private smartVisibleMovieCount(): number {
    const exLen: number = this.smartExactMovies().length;
    if (exLen === 0 || exLen < 8 || this.showPartial) {
      return this.smartMovies.length;
    }
    return exLen;
  }

  @Builder
  SmartRichMovieCard(m: SmartMovieItem) {
    Row({ space: 11 }) {
      Image(Store.I.img(m.poster.length > 0 ? m.poster : m.fanart))
        .width(74)
        .height(104)
        .objectFit(ImageFit.Cover)
        .borderRadius(9)
        .backgroundColor(Theme.CARD_HI)
      Column({ space: 5 }) {
        Row({ space: 6 }) {
          Text(m.number)
            .fontSize(12)
            .fontWeight(FontWeight.Bold)
            .fontColor(Theme.ACCENT_INK)
            .fontFeature('"tnum" 1')
          if (m.studio.length > 0) {
            Text(m.studio)
              .fontSize(10)
              .fontColor(Theme.TEXT_FAINT)
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
              .layoutWeight(1)
          } else {
            Blank()
          }
          if (m.score > 0) {
            Text(m.score.toFixed(1))
              .fontSize(10.5)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.GOLD)
              .fontFeature('"tnum" 1')
          }
        }
        .width('100%')

        Text(m.title)
          .fontSize(12.5)
          .fontWeight(FontWeight.Medium)
          .fontColor(Theme.TEXT)
          .maxLines(2)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .lineHeight(17)
          .width('100%')

        if (m.match_reasons !== undefined && m.match_reasons.length > 0 && m.match_reasons[0].length > 0) {
          Text(m.match_reasons[0])
            .fontSize(11)
            .fontColor('#D9A8E0FF')
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
        }

        Row({ space: 6 }) {
          if (m.matched_chapter !== undefined) {
            Row({ space: 4 }) {
              Text(`▶ ${formatMs(m.matched_chapter.start_ms)}`)
                .fontSize(10)
                .fontWeight(FontWeight.Bold)
                .fontColor(Theme.ON_ACCENT)
                .fontFeature('"tnum" 1')
              Text(m.matched_chapter.title)
                .fontSize(10)
                .fontColor(Theme.ON_ACCENT)
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
                .constraintSize({ maxWidth: 130 })
            }
            .padding({ left: 7, right: 8, top: 3, bottom: 3 })
            .backgroundColor(Theme.ACCENT)
            .borderRadius(7)
            .onClick(() => {
              if (m.matched_chapter !== undefined) {
                this.jumpScene(m.id, m.matched_chapter.start_ms);
              }
            })
          }
          if (m.actors.length > 0) {
            Text(m.actors.slice(0, 2).join(' · '))
              .fontSize(10)
              .fontColor(Theme.TEXT_FAINT)
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
              .layoutWeight(1)
          }
        }
        .width('100%')
        .alignItems(VerticalAlign.Center)
      }
      .alignItems(HorizontalAlign.Start)
      .layoutWeight(1)
    }
    .width('100%')
    .padding(10)
    .backgroundColor(Theme.CARD)
    .borderRadius(12)
    .border({ width: 0.6, color: '#1EFFFFFF' })
    .onClick(() => {
      this.reportSmartFeedback(m.id);
      this.openDetail(m.id);
    })
  }

  private smartExactMovies(): SmartMovieItem[] {
    const out: SmartMovieItem[] = [];
    for (let i = 0; i < this.smartMovies.length; i++) {
      if (this.smartMovies[i].match_tier === 'exact') {
        out.push(this.smartMovies[i]);
      }
    }
    return out;
  }

  private smartPartialMovies(): SmartMovieItem[] {
    const out: SmartMovieItem[] = [];
    for (let i = 0; i < this.smartMovies.length; i++) {
      if (this.smartMovies[i].match_tier !== 'exact') {
        out.push(this.smartMovies[i]);
      }
    }
    return out;
  }

  private openSmartEntity(ent: SmartEntityItem): void {
    if (ent.kind === 'actor') {
      const p: ActorNavParams = { id: ent.id, name: ent.name };
      router.pushUrl({ url: 'ext/actors/ActorDetailPage', params: p });
    } else if (ent.kind === 'gallery') {
      const vp: SearchVisualParams = { channelId: ent.id };
      router.pushUrl({ url: 'pages/VisualChannelsPage', params: vp });
    } else if (ent.kind === 'trope') {
      const pp: PlotTagPageParams = { tagId: ent.id, tagName: ent.name };
      router.pushUrl({ url: 'pages/PlotTagPage', params: pp });
    } else if (ent.kind === 'studio' || ent.kind === 'series') {
      this.useHistory(ent.name);
    }
  }

  private jumpScene(mid: number, startMs: number): void {
    this.reportSmartFeedback(mid);
    const dp: DetailParams = {
      id: mid,
      autoplay: true,
      position: Math.max(0, Math.floor(startMs / 1000))
    };
    router.pushUrl({ url: 'pages/DetailPage', params: dp });
  }

  private smartEntitiesByKind(kind: string): SmartEntityItem[] {
    const out: SmartEntityItem[] = [];
    for (let i = 0; i < this.smartEntities.length; i++) {
      if (this.smartEntities[i].kind === kind) {
        out.push(this.smartEntities[i]);
      }
    }
    return out;
  }

  private async runSmartSearch(q: string, resetDrops: boolean = true): Promise<void> {
    const query: string = q.trim();
    if (query.length === 0) {
      this.smartLoading = false;
      return;
    }
    this.seq++;
    const mine: number = this.seq;
    this.searched = true;
    this.loading = false;
    this.smartLoading = true;
    this.smartTab = 'movies';
    this.showPartial = false;
    if (resetDrops) {
      this.droppedChips = [];
    }
    this.searchError = '';
    try {
      const reqBody: SmartSearchBody = this.droppedChips.length > 0
        ? { q: query, limit: 45, drop_chips: this.droppedChips }
        : { q: query, limit: 45 };
      const raw: string = await httpPost(`${Store.I.user}/api/user/search/smart`, Store.I.token,
        JSON.stringify(reqBody), 24000);
      if (mine !== this.seq) {
        return;
      }
      const data = JSON.parse(raw) as SmartSearchResp;
      this.smartMovies = Array.isArray(data.movies) ? data.movies : [];
      this.smartStills = Array.isArray(data.stills) ? data.stills : [];
      this.smartEntities = Array.isArray(data.entities) ? data.entities : [];
      this.smartSuggestions = Array.isArray(data.suggestions) ? data.suggestions : [];
      this.smartScenes = Array.isArray(data.scenes) ? data.scenes : [];
      this.smartRelaxedReason = (data.relaxed_reason || '').trim();
      const chips: string[] = [];
      const objs: SmartChipObj[] = [];
      if (data.parsed !== undefined) {
        const ps: SmartParsedQuery = data.parsed;
        if (ps.chip_objs !== undefined && ps.chip_objs.length > 0) {
          for (let i = 0; i < ps.chip_objs.length; i++) {
            objs.push(ps.chip_objs[i]);
            chips.push(ps.chip_objs[i].label);
          }
        } else if (ps.chips !== undefined && ps.chips.length > 0) {
          for (let i = 0; i < ps.chips.length; i++) {
            chips.push(ps.chips[i]);
            objs.push({ id: `c:${i}`, kind: 'tag', label: ps.chips[i], negated: false });
          }
        }
      }
      this.smartIntentChips = chips;
      this.smartChipObjs = objs;
    } catch (err) {
      if (mine !== this.seq) {
        return;
      }
      const e = err as BusinessError;
      console.error(`[amane] smart search: ${e.code} ${e.message}`);
      this.smartMovies = [];
      this.smartStills = [];
      this.smartEntities = [];
      this.smartSuggestions = [];
      this.smartScenes = [];
      this.smartChipObjs = [];
      this.smartRelaxedReason = '';
      this.searchError = `搜索请求失败（${e.code !== undefined ? e.code : '网络超时'}），请点重试`;
    } finally {
      if (mine === this.seq) {
        this.smartLoading = false;
      }
    }
  }

  private dropSmartChip(chipId: string): void {
    if (this.smartLoading || chipId.length === 0) {
      return;
    }
    if (this.droppedChips.indexOf(chipId) >= 0) {
      return;
    }
    const next: string[] = this.droppedChips.slice(0);
    next.push(chipId);
    this.droppedChips = next;
    this.runSmartSearch(this.keyword, false);
  }

  private restoreSmartChips(): void {
    if (this.smartLoading || this.droppedChips.length === 0) {
      return;
    }
    this.droppedChips = [];
    this.runSmartSearch(this.keyword, true);
  }

  /** 「改回严格」：重跑一次不带 qmode 的搜索，提示条随之消失。 */
  private stayStrict(): void {
    const q: string = this.keyword.trim();
    if (q.length === 0) {
      return;
    }
    this.search(q, true);
  }

  // ---- 搜索历史 ---------------------------------------------------------

  private async loadHistory(): Promise<void> {
    try {
      const raw: string = await httpGet(
        `${Store.I.user}/api/user/search/history?limit=12`, Store.I.token);
      this.hist = safeSearchHistory(JSON.parse(raw) as SearchHistoryList);
    } catch (err) {
      // 老服务端没有这个接口（404）：历史区块就不出现，不影响搜索本身
      const e = err as BusinessError;
      console.error(`[amane] search history: ${e.code} ${e.message}`);
    }
  }

  /**
   * 记一条搜索：本地先插到最前（点完立刻能看到），再交给服务端落库。
   * 落库成功后再拉一次，把服务端的排序 / 次数同步回来；失败就保持本地这份。
   */
  private recordHistory(q: string): void {
    const next: SearchHistoryItem[] = [];
    for (let i = 0; i < this.hist.length; i++) {
      if (this.hist[i].q !== q) {
        next.push(this.hist[i]);
      }
    }
    const head: SearchHistoryItem = { q: q, hits: 1, usedAt: '' };
    next.unshift(head);
    this.hist = next.slice(0, HISTORY_SHOW);
    httpPost(`${Store.I.user}/api/user/search/history`, Store.I.token, JSON.stringify({ q: q }))
      .then(() => {
        this.loadHistory();
      })
      .catch((err: BusinessError) => {
        console.error(`[amane] search history add: ${err.code} ${err.message}`);
      });
  }

  private delHistory(q: string): void {
    const next: SearchHistoryItem[] = [];
    for (let i = 0; i < this.hist.length; i++) {
      if (this.hist[i].q !== q) {
        next.push(this.hist[i]);
      }
    }
    this.hist = next;
    httpDelete(`${Store.I.user}/api/user/search/history?q=${encodeURIComponent(q)}`, Store.I.token)
      .catch((err: BusinessError) => {
        console.error(`[amane] search history del: ${err.code} ${err.message}`);
      });
  }

  /** 清空要两下：这类操作没有撤销，一次误触把历史全清掉很恼人。 */
  private onClear(): void {
    if (!this.confirmClear) {
      this.confirmClear = true;
      if (this.clearTimer >= 0) {
        clearTimeout(this.clearTimer);
      }
      this.clearTimer = setTimeout(() => {
        this.confirmClear = false;
        this.clearTimer = -1;
      }, 4000);
      return;
    }
    if (this.clearTimer >= 0) {
      clearTimeout(this.clearTimer);
      this.clearTimer = -1;
    }
    this.confirmClear = false;
    this.hist = [];
    httpDelete(`${Store.I.user}/api/user/search/history`, Store.I.token)
      .catch((err: BusinessError) => {
        console.error(`[amane] search history clear: ${err.code} ${err.message}`);
      });
  }

  /** 点历史词：填回搜索框并直接搜。 */
  private useHistory(q: string): void {
    this.keyword = q;
    this.commitSearch();
  }

  private openDetail(id: number): void {
    const params: DetailParams = { id: id };
    router.pushUrl({ url: 'pages/DetailPage', params: params });
  }

  /** 联想 / 结果里的实体行：演员进作品列表，分类进分类影片墙。 */
  private openEntity(item: SuggestItem): void {
    if (item.type === 'actor') {
      const actor: ActorNavParams = { id: item.id, name: item.name };
      router.pushUrl({ url: 'ext/actors/ActorWorksPage', params: actor });
      return;
    }
    const facet: FacetNavParams = { kind: item.type, id: item.id, name: item.name };
    router.pushUrl({ url: 'ext/facets/FacetPage', params: facet });
  }

  private openSug(item: SuggestItem): void {
    if (item.type === 'film') {
      this.openDetail(item.id);
      return;
    }
    this.openEntity(item);
  }

  /**
   * 实体行的副标题：`演员 · 49 部`，按别名命中时补一句 `· 别名 蕾`。
   * 不写的话，搜「蕾」突然冒出个「つぼみ」，人会以为匹配错了。
   */
  private entSub(item: SuggestItem): string {
    const base: string = `${kindLabel(item.type)} · ${item.count} 部`;
    if (item.alias.length > 0 && item.alias !== item.name) {
      return `${base} · 别名 ${item.alias}`;
    }
    return base;
  }

  /** 按类型分组；服务端的 items 是「影片在前、实体按类型排」，这里重新分堆。 */
  private sugGroups(): SuggestGroup[] {
    const out: SuggestGroup[] = [];
    for (let i = 0; i < ALL_KINDS.length; i++) {
      const kind: string = ALL_KINDS[i];
      const bucket: SuggestItem[] = [];
      for (let j = 0; j < this.sugs.length; j++) {
        if (this.sugs[j].type === kind) {
          bucket.push(this.sugs[j]);
        }
      }
      if (bucket.length === 0) {
        continue;
      }
      let total: number = bucket.length;
      if (kind === 'actor') {
        total = this.totals.actor;
      } else if (kind === 'director') {
        total = this.totals.director;
      } else if (kind === 'tag') {
        total = this.totals.tag;
      } else if (kind === 'series') {
        total = this.totals.series;
      } else if (kind === 'studio') {
        total = this.totals.studio;
      }
      out.push({
        key: kind, label: kindLabel(kind), total: total > 0 ? total : bucket.length,
        items: bucket, more: false
      });
    }

    // 混搜时影片最多占 4 行：搜「三上」能命中十几部片，全铺开的话
    // 演员 / 标签分组会被挤到键盘下面去，等于这一轮新加的联想白做。
    let hasEntity: boolean = false;
    for (let i = 0; i < out.length; i++) {
      if (out[i].key !== 'film') {
        hasEntity = true;
      }
    }
    if (hasEntity) {
      for (let i = 0; i < out.length; i++) {
        if (out[i].key === 'film' && out[i].items.length > FILM_SUG_CAP) {
          out[i] = {
            key: 'film', label: out[i].label, total: out[i].total,
            items: out[i].items.slice(0, FILM_SUG_CAP), more: true
          };
        }
      }
    }
    return out;
  }

  @Builder
  ScopeBar() {
    Row({ space: 6 }) {
      Text('范围')
        .fontSize(10)
        .fontColor(Theme.TEXT_FAINT)
      ForEach(this.kindOptions(), (opt: KindOption) => {
        Text(opt.label)
          .fontSize(11)
          .fontWeight(this.scope.indexOf(opt.key) >= 0 ? FontWeight.Medium : FontWeight.Normal)
          .fontColor(this.offKind(opt.key) ? Theme.TEXT_FAINT
            : (this.scope.indexOf(opt.key) >= 0 ? Theme.ACCENT_INK : Theme.TEXT_DIM))
          .padding({ left: 10, right: 10, top: 5, bottom: 5 })
          .backgroundColor(this.offKind(opt.key) ? Theme.BG_RAISED
            : (this.scope.indexOf(opt.key) >= 0 ? Theme.accentAlpha(0.20) : Theme.CARD))
          .border({
            width: this.scope.indexOf(opt.key) >= 0 && !this.offKind(opt.key) ? 0.75 : 0.5,
            color: this.scope.indexOf(opt.key) >= 0 && !this.offKind(opt.key) ? Theme.inkAlpha(0.50) : '#14FFFFFF'
          })
          .borderRadius(11)
          .opacity(this.offKind(opt.key) ? 0.55 : 1)
          .onClick(() => {
            this.toggleKind(opt.key);
          })
      }, (opt: KindOption) => `sk-${opt.key}-${this.scope.indexOf(opt.key) >= 0 ? 1 : 0}`)
    }
    .width('100%')
    .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 8 })
  }

  /** 生效中的筛选条数：年龄 / 评分 / 清单各算一条，与媒体库、分类墙、收藏同一口径。 */
  private filterCount(): number {
    let n: number = 0;
    if (this.fAge.length > 0) {
      n += 1;
    }
    if (this.fMyRating.length > 0) {
      n += 1;
    }
    if (this.fCollection.length > 0) {
      n += 1;
    }
    if (this.fMulti.length > 0) {
      n += 1;
    }
    return n;
  }

  /** 排序项按当前性别换标签（出演年龄 → 女优 / 男优年龄），抽屉与工具条同一口径。 */
  private sortOptions(): SortOption[] {
    const out: SortOption[] = [];
    for (let i = 0; i < SORT_OPTIONS.length; i++) {
      const opt: SortOption = SORT_OPTIONS[i];
      out.push({ key: opt.key, label: sortLabelWith(opt.key, this.fAgeGender), def: opt.def });
    }
    return out;
  }

  /**
   * 结果工具条：与媒体库 / 分类墙 / 收藏共用 ListToolbar（2.5.6.13 统一）。
   * 原来这里把「年龄 / 评分 / 清单 / 排序」四行 chip 常驻铺开，同一个 App 切个 Tab
   * 就换个人做的；现在条件收进底部抽屉，药丸上带「筛选 N」，条件照样看得见。
   * key 全部取自 common/BrowseOptions，和媒体库筛选 / 详情页点岁数是同一套。
   */
  @Builder
  FilterBar() {
    ListToolbar({
      label: this.total > 0 ? `${this.total} 条结果` : '没有结果',
      sortLabel: sortLabelWith(this.sort, this.fAgeGender) +
        (this.sort === 'random' ? '' : (this.order === 'asc' ? ' ↑' : ' ↓')),
      filterCount: this.filterCount(),
      showFilter: true,
      onSort: () => {
        this.showSort = true;
      },
      onFilter: () => {
        this.showFilter = true;
      }
    })
  }

  /** 筛选抽屉：壳与组都用公共件，圆角 / 高度与媒体库那口抽屉天然一致。 */
  @Builder
  FilterSheet() {
    BottomSheet({
      title: '筛选',
      actionLabel: '重置',
      onAction: () => {
        this.fAge = '';
        this.fMyRating = '';
        this.fCollection = '';
        this.rerun();
      },
      onConfirm: () => {
        this.showFilter = false;
      }
    }) {
      ChipGroup({
        title: '出演年龄',
        options: AGE_BANDS,
        current: this.fAge,
        trailing: this.fAgeGender === 'male' ? '♂ 男优' : '♀ 女优',
        onPick: (key: string) => {
          this.fAge = key;
          this.rerun();
        },
        onTrailing: () => {
          this.fAgeGender = this.fAgeGender === 'male' ? 'female' : 'male';
          Store.I.prefSetString(PREF_AGE_GENDER, this.fAgeGender);
          this.rerun();
        }
      })
      // 多版本（2.5.7.7）：与媒体库筛选同一套 key（browse 的 multi）
      ChipGroup({
        title: '版本',
        options: VERSION_OPTIONS,
        current: this.fMulti,
        onPick: (key: string) => {
          this.fMulti = key;
          this.rerun();
        }
      })
      if (BuildConfig.ENABLE_RATINGS) {
        ChipGroup({
          title: '我的评分',
          options: MYRATING_OPTIONS,
          current: this.fMyRating,
          onPick: (key: string) => {
            this.fMyRating = key;
            this.rerun();
          }
        })
      }
      if (BuildConfig.ENABLE_COLLECTIONS && this.collectionChips.length > 0) {
        ChipGroup({
          title: '清单',
          options: this.collectionChips,
          current: this.fCollection,
          onPick: (key: string) => {
            this.fCollection = key;
            this.rerun();
          }
        })
      }
      Blank().height(20)
    }
  }

  /** 一行三段的通用行：左缩略图 / 中两行文字 / 右箭头。影片与实体共用。 */
  @Builder
  SugRow(item: SuggestItem) {
    Row({ space: 10 }) {
      if (item.type === 'film') {
        Image(Store.I.img(item.poster))
          .width(38)
          .height(54)
          .objectFit(ImageFit.Cover)
          .borderRadius(6)
          .backgroundColor(Theme.CARD)
          .alt($r('app.media.placeholder'))
      } else if (item.image.length > 0) {
        Image(Store.I.img(item.image))
          .width(44)
          .height(44)
          .objectFit(ImageFit.Cover)
          .borderRadius(item.type === 'actor' ? 22 : 8)
          .backgroundColor(Theme.CARD_HI)
      } else {
        // 没有头像 / 封面时给个首字块：不留空洞，也还能认人
        Text(item.name.length > 0 ? item.name.substring(0, 1) : '·')
          .fontSize(16)
          .fontColor(Theme.TEXT_DIM)
          .width(44)
          .height(44)
          .textAlign(TextAlign.Center)
          .backgroundColor(Theme.CARD_HI)
          .borderRadius(item.type === 'actor' ? 22 : 8)
      }

      Column({ space: 3 }) {
        Row({ space: 6 }) {
          Text(item.type === 'film'
            ? (item.number.length > 0 ? item.number : '未知番号')
            : (item.name.length > 0 ? item.name : '未命名'))
            .fontSize(item.type === 'film' ? 12 : 13)
            .fontWeight(FontWeight.Medium)
            .fontColor(item.type === 'film' ? Theme.ACCENT_INK : Theme.TEXT)
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .constraintSize({ maxWidth: 150 })
          Text(item.type === 'film' ? tierLabel(item.tier) : kindLabel(item.type))
            .fontSize(9)
            .fontColor(Theme.TEXT_FAINT)
            .padding({ left: 5, right: 5, top: 1, bottom: 1 })
            .backgroundColor(Theme.CARD_HI)
            .borderRadius(4)
        }
        Text(item.type === 'film'
          ? (item.title.length > 0 ? item.title : ' ')
          : this.entSub(item))
          .fontSize(11)
          .fontColor(Theme.TEXT_DIM)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .width('100%')
      }
      .alignItems(HorizontalAlign.Start)
      .layoutWeight(1)

      Text('›')
        .fontSize(16)
        .fontColor(Theme.TEXT_FAINT)
    }
    .width('100%')
    .padding({ left: 12, right: 12, top: 8, bottom: 8 })
    .backgroundColor(Theme.CARD)
    .borderRadius(10)
    .onClick(() => {
      this.openSug(item);
    })
  }

  @Builder
  GroupHeader(group: SuggestGroup) {
    Row({ space: 6 }) {
      Text(group.label)
        .fontSize(11)
        .fontWeight(FontWeight.Medium)
        .fontColor(Theme.TEXT_DIM)
      if (group.total > group.items.length) {
        Text(`共 ${group.total}`)
          .fontSize(10)
          .fontColor(Theme.TEXT_FAINT)
      }
      Blank()
      if (group.more) {
        Text('看全部 →')
          .fontSize(10)
          .fontColor(Theme.ACCENT_INK)
          .onClick(() => {
            this.commitSearch();
          })
      } else if (group.key !== 'film') {
        Text('每一条都能点进列表 →')
          .fontSize(10)
          .fontColor(Theme.TEXT_FAINT)
      }
    }
    .width('100%')
    .padding({ left: 2, right: 2, top: 4, bottom: 2 })
  }

  @Builder
  SuggestList() {
    Column({ space: 6 }) {
      Row({ space: 6 }) {
        Text('联想结果')
          .fontSize(12)
          .fontColor(Theme.TEXT_FAINT)
        Blank()
        Text(`搜索「${this.keyword.trim()}」→`)
          .fontSize(11)
          .fontColor(Theme.ACCENT_INK)
          .onClick(() => {
            this.commitSearch();
          })
      }
      .width('100%')
      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })

      List({ space: 6 }) {
        ForEach(this.sugGroups(), (group: SuggestGroup) => {
          ListItem() {
            this.GroupHeader(group)
          }
          ForEach(group.items, (item: SuggestItem) => {
            ListItem() {
              this.SugRow(item)
            }
          }, (item: SuggestItem) => `sug-${group.key}-${item.id}`)
        }, (group: SuggestGroup) => `sg-${group.key}`)
      }
      .width('100%')
      .layoutWeight(1)
      .scrollBar(BarState.Off)
      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
    }
    .width('100%')
    .layoutWeight(1)
  }

  /** 结果页顶部的实体横条：不抢影片网格的位置，点一项进对应列表。 */
  @Builder
  EntStrip() {
    Column({ space: 4 }) {
      Row({ space: 6 }) {
        // 七十二改：这两段（演员/分类 与 影片）本来就不能合并，但原来是「一个带操作提示的
        // 说明行 + 一条横条」直接压在影片网格上，像两块拼起来的页面。
        // 现在统一成同一套分组小标题（11 号 / TEXT_DIM / 带计数），两段读起来是并列的两组；
        // 「点一项进列表 →」这类操作提示去掉 —— 它最强化「这是另一个东西」的观感。
        Text(`相关演员 / 分类 · ${this.ents.length}`)
          .fontSize(11)
          .fontColor(Theme.TEXT_DIM)
        Blank()
      }
      .width('100%')
      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })

      Scroll() {
        Row({ space: 6 }) {
          ForEach(this.ents, (item: SuggestItem) => {
            Column({ space: 5 }) {
              if (item.image.length > 0) {
                Image(Store.I.img(item.image))
                  .width(44)
                  .height(44)
                  .objectFit(ImageFit.Cover)
                  .borderRadius(item.type === 'actor' ? 22 : 9)
                  .backgroundColor(Theme.CARD_HI)
              } else {
                Text(item.name.length > 0 ? item.name.substring(0, 1) : '·')
                  .fontSize(16)
                  .fontColor(Theme.TEXT_DIM)
                  .width(44)
                  .height(44)
                  .textAlign(TextAlign.Center)
                  .backgroundColor(Theme.CARD_HI)
                  .borderRadius(item.type === 'actor' ? 22 : 9)
              }
              Text(item.name)
                .fontSize(11)
                .fontColor(Theme.TEXT)
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
                .width(72)
                .textAlign(TextAlign.Center)
              Text(`${kindLabel(item.type)} · ${item.count}`)
                .fontSize(9)
                .fontColor(Theme.TEXT_FAINT)
                .maxLines(1)
                .width(72)
                .textAlign(TextAlign.Center)
            }
            .width(72)
            .onClick(() => {
              this.openEntity(item);
            })
          }, (item: SuggestItem) => `ent-${item.type}-${item.id}`)
        }
        .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
      }
      .scrollable(ScrollDirection.Horizontal)
      .scrollBar(BarState.Off)
      .width('100%')
      // 必须给高度：外层 Column 高度有限，Scroll 不给高度会吃掉整块可用空间，
      // 下面的影片网格就被压成 0 高（表现为「结果页只有一行卡片」）。
      .height(84)
      .align(Alignment.Start)
    }
    .width('100%')
    .padding({ bottom: 10 })
  }

  @Builder
  EmptyHint(text: string, sub: string) {
    Column({ space: 8 }) {
      Text(text)
        .fontSize(14)
        .fontColor(Theme.TEXT_DIM)
      Text(sub)
        .fontSize(11)
        .fontColor(Theme.TEXT_FAINT)
    }
    .width('100%')
    .layoutWeight(1)
    .justifyContent(FlexAlign.Center)
  }

  @Builder
  RecFeaturedCard(item: SearchRecItem) {
    Column({ space: 6 }) {
      Row({ space: 6 }) {
        Text(item.reason.length > 0 ? item.reason : '为你推荐')
          .fontSize(9.5)
          .fontWeight(FontWeight.Medium)
          .fontColor(this.recBucketColor(item.bucket))
          .padding({ left: 6, right: 6, top: 2, bottom: 2 })
          .backgroundColor(this.recBucketBg(item.bucket))
          .borderRadius(6)
        Blank()
        if (item.hits > 0) {
          Text(`约 ${item.hits} 部`)
            .fontSize(9.5)
            .fontColor(Theme.TEXT_FAINT)
            .fontFeature('"tnum" 1')
        } else {
          Text('↗')
            .fontSize(11)
            .fontColor(Theme.TEXT_FAINT)
        }
      }
      .width('100%')
      .alignItems(VerticalAlign.Center)

      Text(item.label)
        .fontSize(12.5)
        .fontWeight(FontWeight.Medium)
        .fontColor(Theme.TEXT)
        .lineHeight(18)
        .maxLines(2)
        .textOverflow({ overflow: TextOverflow.Ellipsis })
        .width('100%')
    }
    .layoutWeight(1)
    .height(74)
    .justifyContent(FlexAlign.SpaceBetween)
    .alignItems(HorizontalAlign.Start)
    .padding({ left: 11, right: 11, top: 9, bottom: 9 })
    .backgroundColor(Theme.CARD)
    .border({ width: 0.6, color: '#1FFFFFFF' })
    .borderRadius(13)
    .onClick(() => {
      this.useHistory(item.query);
    })
  }

  /**
   * 空态：搜索历史 + 基于喜好/历史/库存/随机性的动态「推荐搜索」（含换一批）。
   */
  @Builder
  IdlePanel() {
    Scroll() {
      Column({ space: 16 }) {
        // 联想的两态提示
        if (this.sugError.length > 0) {
          Row({ space: 8 }) {
            Text(this.sugError)
              .fontSize(11)
              .fontColor('#FFB74D')
              .layoutWeight(1)
            Text('重试')
              .fontSize(11)
              .fontColor(Theme.ACCENT)
              .padding({ left: 6, right: 2, top: 2, bottom: 2 })
              .onClick(() => {
                const q: string = this.keyword.trim();
                if (q.length > 0) {
                  this.suggest(q);
                }
              })
          }
          .width('100%')
          .padding({ left: 10, right: 10, top: 7, bottom: 7 })
          .backgroundColor('#26FFB74D')
          .borderRadius(8)
        } else if (this.sugLoading) {
          Row({ space: 8 }) {
            LoadingProgress()
              .width(14)
              .height(14)
              .color(Theme.ACCENT)
            Text('正在联想…')
              .fontSize(11)
              .fontColor(Theme.TEXT_FAINT)
          }
          .width('100%')
        }

        if (this.hist.length > 0) {
          Column({ space: 8 }) {
            Row({ space: 6 }) {
              Text('搜索历史')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor(Theme.TEXT_DIM)
              Blank()
              Text(this.confirmClear ? '再点一次清空' : '清空')
                .fontSize(11)
                .fontColor(this.confirmClear ? Theme.DANGER : Theme.TEXT_FAINT)
                .padding({ left: 8, right: 8, top: 4, bottom: 4 })
                .onClick(() => {
                  this.onClear();
                })
            }
            .width('100%')

            Flex({ wrap: FlexWrap.Wrap }) {
              ForEach(this.hist, (h: SearchHistoryItem) => {
                Row({ space: 5 }) {
                  Text(h.q)
                    .fontSize(12)
                    .fontColor(Theme.TEXT)
                    .maxLines(1)
                    .constraintSize({ maxWidth: 180 })
                    .textOverflow({ overflow: TextOverflow.Ellipsis })
                  Text('✕')
                    .fontSize(10)
                    .fontColor(Theme.TEXT_FAINT)
                    .padding({ left: 2, right: 2, top: 2, bottom: 2 })
                    .onClick(() => {
                      this.delHistory(h.q);
                    })
                }
                .padding({ left: 10, right: 8, top: 6, bottom: 6 })
                .backgroundColor(Theme.CARD)
                .borderRadius(14)
                .margin({ right: 8, bottom: 8 })
                .onClick(() => {
                  this.useHistory(h.q);
                })
              }, (h: SearchHistoryItem) => `sh-${h.q}`)
            }
            .width('100%')
          }
          .width('100%')
        }

        // 动态「推荐搜索」发现区（取代固定模板，融合喜好/观看历史/真实库藏/随机探索）
        if (this.recFeatured.length > 0 || this.recPills.length > 0) {
          Column({ space: 11 }) {
            Row({ space: 6 }) {
              SymbolGlyph($r('sys.symbol.wand_and_stars'))
                .fontSize(12.5)
                .fontColor([Theme.ACCENT_INK])
              Text('推荐搜索')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor(Theme.TEXT)
              Text('懂你偏好 · 结合库藏')
                .fontSize(10)
                .fontColor(Theme.TEXT_FAINT)
              Blank()
              Row({ space: 4 }) {
                if (this.recLoading) {
                  LoadingProgress()
                    .width(11)
                    .height(11)
                    .color(Theme.ACCENT_INK)
                } else {
                  SymbolGlyph($r('sys.symbol.arrow_clockwise'))
                    .fontSize(11)
                    .fontColor([Theme.ACCENT_INK])
                }
                Text('换一批')
                  .fontSize(11)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(Theme.ACCENT_INK)
              }
              .padding({ left: 9, right: 9, top: 4, bottom: 4 })
              .backgroundColor(Theme.accentAlpha(0.14))
              .border({ width: 0.5, color: Theme.inkAlpha(0.28) })
              .borderRadius(11)
              .onClick(() => {
                this.loadRecommendations(true);
              })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            // 2x2 精选推荐发现卡（4 大维度各出 1 张：偏好 / 历史延伸 / 库藏新入库 / 换换口味）
            if (this.recFeatured.length > 0) {
              Column({ space: 8 }) {
                Row({ space: 8 }) {
                  this.RecFeaturedCard(this.recFeatured[0])
                  if (this.recFeatured.length > 1) {
                    this.RecFeaturedCard(this.recFeatured[1])
                  } else {
                    Blank().layoutWeight(1)
                  }
                }
                .width('100%')

                if (this.recFeatured.length > 2) {
                  Row({ space: 8 }) {
                    this.RecFeaturedCard(this.recFeatured[2])
                    if (this.recFeatured.length > 3) {
                      this.RecFeaturedCard(this.recFeatured[3])
                    } else {
                      Blank().layoutWeight(1)
                    }
                  }
                  .width('100%')
                }
              }
              .width('100%')
            }

            // 丰富灵感发现胶囊
            if (this.recPills.length > 0) {
              Flex({ wrap: FlexWrap.Wrap }) {
                ForEach(this.recPills, (it: SearchRecItem, idx: number) => {
                  Row({ space: 5 }) {
                    Column()
                      .width(5)
                      .height(5)
                      .borderRadius(2.5)
                      .backgroundColor(this.recBucketColor(it.bucket))
                    Text(it.label)
                      .fontSize(12)
                      .fontColor(Theme.TEXT)
                      .maxLines(1)
                      .constraintSize({ maxWidth: 210 })
                      .textOverflow({ overflow: TextOverflow.Ellipsis })
                  }
                  .alignItems(VerticalAlign.Center)
                  .padding({ left: 10, right: 11, top: 6, bottom: 6 })
                  .backgroundColor(Theme.CARD)
                  .border({ width: 0.55, color: '#20FFFFFF' })
                  .borderRadius(14)
                  .margin({ right: 8, bottom: 8 })
                  .onClick(() => {
                    this.useHistory(it.query);
                  })
                }, (it: SearchRecItem, idx: number) => `rpill-${idx}-${it.query}`)
              }
              .width('100%')
            }

            Text(this.smartMode
              ? '空输入直接点搜索可搜上方灰色词 · 支持自然语言、实拍年龄罩杯、桥段与「不要」排除'
              : '空输入直接点搜索可搜上方灰色词 · 点击任意推荐词立即检索库存')
              .fontSize(10.5)
              .fontColor(Theme.TEXT_FAINT)
              .lineHeight(16)
              .width('100%')
          }
          .width('100%')
          .padding({ top: 2 })
        }

        if (!this.smartMode && this.aiKnown) {
          // 未配置大模型 API 或已暂停：旧版基础搜索下提供克制的升级引导卡
          Column({ space: 10 }) {
            Row({ space: 11 }) {
              Stack() {
                SymbolGlyph($r('sys.symbol.wand_and_stars'))
                  .fontSize(17)
                  .fontColor(['#E9D5FF'])
              }
              .width(38)
              .height(38)
              .borderRadius(12)
              .linearGradient({
                angle: 135,
                colors: [[Theme.ACCENT, 0.0], ['#8B5CF6', 1.0]]
              })

              Column({ space: 3 }) {
                Text(this.aiConfigured && this.aiPaused ? 'AI 智能搜索已暂停' : '配置 AI 接口，升级语义搜片')
                  .fontSize(13.5)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(Theme.TEXT)
                Text(this.aiConfigured && this.aiPaused
                  ? '当前已自动回落为基础搜索，恢复运行后可继续使用自然语言搜片'
                  : '当前使用基础关键词搜索；前往「我的 → AI 接口配置」填写 API 即可解锁自然语言找片、剧照搜图与剧情桥段直达')
                  .fontSize(11)
                  .fontColor(Theme.TEXT_DIM)
                  .lineHeight(16)
              }
              .alignItems(HorizontalAlign.Start)
              .layoutWeight(1)
            }
            .width('100%')
            .alignItems(VerticalAlign.Top)

            Row({ space: 8 }) {
              Text(this.aiConfigured && this.aiPaused ? '去恢复运行 ›' : '去配置 AI 接口 ›')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor('#FFFFFF')
                .padding({ left: 13, right: 13, top: 7, bottom: 7 })
                .linearGradient({
                  angle: 125,
                  colors: [[Theme.ACCENT, 0.0], ['#8B5CF6', 1.0]]
                })
                .borderRadius(14)
                .onClick(() => {
                  this.openAiSetup();
                })
              Text('支持任意 OpenAI 兼容接口')
                .fontSize(10.5)
                .fontColor(Theme.TEXT_FAINT)
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)
          }
          .width('100%')
          .padding(14)
          .backgroundColor(Theme.CARD)
          .linearGradient({
            angle: 135,
            colors: [[Theme.accentAlpha(0.12), 0.0], ['#00000000', 0.72]]
          })
          .borderRadius(16)
          .border({ width: 0.75, color: Theme.inkAlpha(0.28) })
          .margin({ top: 4 })
        }

        Blank().height(24)
      }
      .width('100%')
      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, top: 10 })
    }
    .width('100%')
    .layoutWeight(1)
    .scrollBar(BarState.Off)
  }

  /**
   * 放宽提示条：必须说清「严格匹配原本有几条」，否则用户会以为搜索本身出了错。
   * 只在这里出现一次，别的页面没有这个概念。
   */
  @Builder
  RelaxBar() {
    Row({ space: 8 }) {
      Text('已放宽匹配')
        .fontSize(10)
        .fontWeight(FontWeight.Medium)
        .fontColor('#FFB74D')
      Text(this.strictTotal === 0
        ? '这个词严格匹配一条都没有，现在按「命中任意一个词」找'
        : `严格匹配只有 ${this.strictTotal} 条，已按「命中任意一个词」放宽`)
        .fontSize(10)
        .fontColor(Theme.TEXT_DIM)
        .maxLines(2)
        .layoutWeight(1)
      Text('改回严格')
        .fontSize(10)
        .fontColor(Theme.ACCENT)
        .padding({ left: 6, right: 2, top: 2, bottom: 2 })
        .onClick(() => {
          this.stayStrict();
        })
    }
    .alignItems(VerticalAlign.Center)
    .width('100%')
    .padding({ left: 10, right: 10, top: 6, bottom: 6 })
    .backgroundColor('#1FFFB74D')
    .borderRadius(8)
    .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 8 })
  }

  /**
   * 「可能不全」提示条：结果有，但库里还有个很像的名字没被算进来。
   *
   * 措辞刻意保守 —— 服务端只比了字面，是不是同一个东西得人来判断（点「一起算」才算数，
   * 点「不是」就不再提示这个词）。这条比「搜不到」更值得提示：搜不到你自己会发现，
   * 只搜到一半你不会。
   */
  @Builder
  NearBar() {
    Column({ space: 4 }) {
      Row({ space: 6 }) {
        Text('可能不全')
          .fontSize(10)
          .fontWeight(FontWeight.Medium)
          .fontColor('#FFB74D')
        Text('库里还有名字相近的，这次没算进来')
          .fontSize(10)
          .fontColor(Theme.TEXT_DIM)
          .layoutWeight(1)
        Text('都不是')
          .fontSize(10)
          .fontColor(Theme.TEXT_FAINT)
          .padding({ left: 4, right: 2, top: 2, bottom: 2 })
          .onClick(() => {
            this.nearMuted = this.keyword.trim();
            this.nearRows = [];
          })
      }
      .width('100%')
      .alignItems(VerticalAlign.Center)

      ForEach(this.nearRows, (row: NearRow) => {
        Row({ space: 6 }) {
          Text(row.target)
            .fontSize(11)
            .fontColor(Theme.TEXT)
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .layoutWeight(1)
          Text(`${row.films} 部`)
            .fontSize(9)
            .fontColor(Theme.TEXT_FAINT)
          Text('一起算')
            .fontSize(10)
            .fontColor(Theme.ON_ACCENT)
            .padding({ left: 8, right: 8, top: 3, bottom: 3 })
            .backgroundColor(Theme.ACCENT)
            .borderRadius(7)
            .onClick(() => {
              this.adoptNear(row);
            })
        }
        .width('100%')
        .alignItems(VerticalAlign.Center)
      }, (row: NearRow) => `near-${row.kind}-${row.target}`)
    }
    .width('100%')
    .padding({ left: 10, right: 10, top: 7, bottom: 7 })
    .backgroundColor('#1FFFB74D')
    .borderRadius(8)
    .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 8 })
  }

  @Builder
  Results() {
    Column() {
      if (this.searchError.length > 0) {
        Row({ space: 8 }) {
          Text(this.searchError)
            .fontSize(11)
            .fontColor('#FFB74D')
            .layoutWeight(1)
          Text('重试')
            .fontSize(11)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.ACCENT_INK)
            .padding({ left: 8, right: 8, top: 3, bottom: 3 })
            .backgroundColor(Theme.accentAlpha(0.18))
            .borderRadius(8)
            .onClick(() => {
              this.commitSearch();
            })
        }
        .width('100%')
        .padding({ left: 10, right: 10, top: 7, bottom: 7 })
        .backgroundColor('#24FFB74D')
        .borderRadius(8)
        .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 8 })
      }
      if (!this.smartMode && this.aiKnown && !this.aiBannerDismissed) {
        Row({ space: 8 }) {
          SymbolGlyph($r('sys.symbol.wand_and_stars'))
            .fontSize(13)
            .fontColor([Theme.ACCENT_INK])
          Text(this.aiConfigured && this.aiPaused
            ? '基础搜索模式 · AI 已暂停'
            : '基础搜索模式 · 配置 AI API 解锁语义搜片')
            .fontSize(11)
            .fontColor(Theme.TEXT_DIM)
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .layoutWeight(1)
          Text(this.aiConfigured && this.aiPaused ? '去恢复 ›' : '去配置 ›')
            .fontSize(11)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.ACCENT_INK)
            .onClick(() => {
              this.openAiSetup();
            })
          Text('✕')
            .fontSize(10)
            .fontColor(Theme.TEXT_FAINT)
            .padding({ left: 4, right: 2, top: 2, bottom: 2 })
            .onClick(() => {
              this.aiBannerDismissed = true;
            })
        }
        .width('100%')
        .padding({ left: 10, right: 10, top: 7, bottom: 7 })
        .backgroundColor(Theme.accentAlpha(0.12))
        .border({ width: 0.6, color: Theme.inkAlpha(0.26) })
        .borderRadius(10)
        .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 8 })
        .alignItems(VerticalAlign.Center)
      }
      if (this.relaxed) {
        this.RelaxBar()
      }
      if (this.nearRows.length > 0) {
        this.NearBar()
      }
      if (this.filmOn() && this.items.length > 0 && this.ents.length > 0) {
        this.EntStrip()
      }
      if (this.filmOn() && this.items.length > 0) {
        // 七十二改：与上面的「相关演员 / 分类」用同一套分组小标题 —— 两段并列，而不是
        // 一条横条直接怼进网格。只在两段同时存在时才加，单独搜影片时不显示这行废话。
        if (this.ents.length > 0) {
          Row({ space: 6 }) {
            Text(`影片 · ${this.items.length}`)
              .fontSize(11)
              .fontColor(Theme.TEXT_DIM)
            Blank()
          }
          .width('100%')
          .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 6 })
        }
        Grid() {
          ForEach(this.items, (item: MediaItem) => {
            GridItem() {
              // 与媒体库 / 首页 / 演员作品共用同一张海报卡，标记不再各页漏做
              PosterCard({
                item: item,
                fluid: true,
                onTap: () => {
                  this.openDetail(item.id);
                }
              })
            }
          }, (item: MediaItem) => `s-${item.id}`)
        }
        .columnsTemplate(Personalize.colsTemplate(this.posterCols))
        .gesture(PinchGesture({ fingers: 2 }).onActionEnd((event: GestureEvent) => {
          Personalize.zoom(event.scale);
        }))
        .columnsGap(10)
        .rowsGap(14)
        .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
        .layoutWeight(1)
        .cachedCount(6)
        .scrollBar(BarState.Off)
      } else if (this.ents.length > 0) {
        // 没勾影片（或影片零命中）：实体命中就是主结果，竖排一行一条
        List({ space: 6 }) {
          ForEach(this.ents, (item: SuggestItem) => {
            ListItem() {
              this.SugRow(item)
            }
          }, (item: SuggestItem) => `res-${item.type}-${item.id}`)
        }
        .width('100%')
        .layoutWeight(1)
        .scrollBar(BarState.Off)
        .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
      } else {
        this.EmptyHint('没有找到', '试试只输入番号前缀（比如 ABP），或放宽上面的搜索范围')
      }
    }
    .width('100%')
    .layoutWeight(1)
  }

  /**
   * 统一转场（2.6.1.18）：二级页统一 200ms 淡入。
   *
   * 在这之前全工程只有详情页有 `pageTransition`，其余二级页是硬切 ——
   * 「同一个 App 里有的页面滑、有的页面闪」是最容易被察觉的廉价感来源。
   * 详情页有自己的盲盒缩放转场，不套用这一套。
   */
  pageTransition(): void {
    PageTransitionEnter({ type: RouteType.None, duration: 200, curve: Curve.EaseOut })
      .opacity(0)
    PageTransitionExit({ type: RouteType.None, duration: 160, curve: Curve.EaseIn })
      .opacity(0)
  }

  @Builder
  TitleBar() {
    Column() {
      Row({ space: 8 }) {
        // 四十一改：返回钮换成基底的字形胶囊（与二级页标准头同一颗）
        GlassBack({
          mat: true,
          onTap: () => {
          router.back();
          }
        })
        TextInput({
          text: this.keyword,
          placeholder: this.activeGrayPlaceholder()
        })
          .layoutWeight(1)
          .height(38)
          // 输入框也走内容区兜底配方：模糊 + 12% 白 + 发丝亮边（原来是实色 Theme.CARD 块）
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#1FFFFFFF')
          .border({ width: 0.5, color: '#33FFFFFF' })
          .borderRadius(14)
          .fontColor(Theme.TEXT)
          .placeholderColor(Theme.TEXT_FAINT)
          .placeholderFont({ size: 13 })
          .caretColor(Theme.ACCENT)
          .defaultFocus(true)
          .onChange((value: string) => {
            // 程序化赋值（点历史词）也会触发 onChange，但那不是「用户在输入」：
            // 不拦住会把刚发起的搜索按 seq 作废，页面又退回联想列表。
            if (value === this.keyword) {
              return;
            }
            this.onKeyword(value);
          })
          .onSubmit(() => {
            this.commitSearch();
          })
        if (this.smartMode) {
          SmartSearchCapsule({
            busy: this.smartLoading,
            onTap: () => {
              this.commitSearch();
            }
          })
        } else {
          Text('搜索')
            .fontSize(13)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.ON_ACCENT)
            .textAlign(TextAlign.Center)
            .width(62)
            .height(38)
            .backgroundColor(Theme.ACCENT)
            .borderRadius(19)
            .onClick(() => {
              this.commitSearch();
            })
        }
      }
      .height(46)
      .alignItems(VerticalAlign.Center)
      .width('100%')
      .padding({ left: 10, right: Theme.PAGE_PAD })
    }
    .width('100%')
    .height('100%')
    .padding({ top: this.topInset })
  }

  @StorageProp('amaneTopInset') topInset: number = 30;

  /** 导航栈（六十改）：整页套 Navigation 只为拿到「标题栏」这个材质落点。 */
  private navStack: NavPathStack = new NavPathStack();

  /** 标题栏实际高度（内容要让开这么多）。 */
  private barH(): number {
    return this.topInset + 46;
  }

  /** 标题栏配置：高度 = 状态栏 + 46，内容行落在状态栏下面（与媒体库同一套）。 */
  private titleConfig(): NavigationCustomTitle {
    return {
      builder: () => {
        this.TitleBar();
      },
      height: 46 + this.topInset
    };
  }

  /** 真·全屏（七十二改）：窗口铺到系统栏后面；离开本页不关，见 common/PageFullscreen。 */
  onPageShow(): void {
    setPageFullScreen(getContext(this), true);
    this.probeAiConfig();
    this.probeVisionOnboard();
  }

  build() {
    Navigation(this.navStack) {
      // Stack 只为把排序 / 筛选抽屉压在内容之上（与媒体库、收藏同一形态）。
      Stack({ alignContent: Alignment.Bottom }) {
      Column() {

  // 六十改：让出浮层标题栏的高度
  Blank().height(this.barH())

        // 极简结果分段栏：影片 | 剧照 | 桥段（一眼看懂每个页签的来源）
        if (this.searched) {
          Row({ space: 8 }) {
            if (this.smartMode) {
              Row({ space: 2 }) {
                ForEach(['movies', 'stills', 'scenes'], (tb: string) => {
                  if (tb !== 'scenes' || this.smartScenes.length > 0) {
                    Text(tb === 'movies'
                      ? `影片 ${this.smartVisibleMovieCount()}`
                      : (tb === 'stills' ? `剧照 ${this.smartStills.length}` : `桥段 ${this.smartScenes.length}`))
                      .fontSize(12)
                      .fontWeight(this.smartTab === tb ? FontWeight.Bold : FontWeight.Medium)
                      .fontColor(this.smartTab === tb ? '#FFFFFF' : '#99FFFFFF')
                      .padding({ left: 11, right: 11, top: 5.5, bottom: 5.5 })
                      .backgroundColor(this.smartTab === tb ? Theme.accentAlpha(0.32) : Color.Transparent)
                      .border({
                        width: this.smartTab === tb ? 0.6 : 0,
                        color: this.smartTab === tb ? Theme.inkAlpha(0.50) : Color.Transparent
                      })
                      .borderRadius(12)
                      .onClick(() => { this.smartTab = tb; })
                  }
                }, (tb: string) => `stab-${tb}-${this.smartTab}-${this.smartMovies.length}-${this.smartStills.length}-${this.smartScenes.length}-${this.showPartial ? 1 : 0}`)
              }
              .padding(2.5)
              .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
              .backgroundColor('#14FFFFFF')
              .border({ width: 0.5, color: '#24FFFFFF' })
              .borderRadius(14)
            }
            Blank()
          }
          .width('100%')
          .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, top: 6, bottom: 6 })
          .alignItems(VerticalAlign.Center)
        }

        // 搜索前先定范围：多选，勾什么搜什么
        if (!this.smartMode) {
          this.ScopeBar()
        }
        // 结果工具条：与媒体库 / 分类墙 / 收藏同一件，只在有结果时出现
        // （联想态 / 空态没有可筛的东西，摆一条工具条只是占地方）
        if (this.searched && !this.smartMode) {
          this.FilterBar()
        }

        if (this.legacy) {
          Column({ space: 3 }) {
            Text(`当前服务端${this.legacyVer.length > 0 ? ` ${this.legacyVer}` : ''} 只支持影片联想`)
              .fontSize(10)
              .fontWeight(FontWeight.Medium)
              .fontColor('#FFB74D')
            // 发布版不提测试端口：只说去改地址，别把内部端口号暴露给普通用户
            Text(`连的是 ${this.legacyAddr}；按类型搜需要服务端 ≥ 1.3.12。\n到「我的 → 连接设置 → 用户数据服务地址」` +
              '改成正确的那台' +
              '后点「保存并重连」。')
              .fontSize(9)
              .fontColor('#CCFFB74D')
          }
          .alignItems(HorizontalAlign.Start)
          .width('100%')
          .padding({ left: 10, right: 10, top: 7, bottom: 7 })
          .backgroundColor('#26FFB74D')
          .borderRadius(8)
          .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 8 })
        }

        // 顶部白盒可交互理解胶囊（点 × 立即剔除该条件重查，无需改字）
        if (this.smartMode && this.searched && !this.smartLoading && (this.smartChipObjs.length > 0 || this.droppedChips.length > 0)) {
          Scroll() {
            Row({ space: 6 }) {
              ForEach(this.smartChipObjs, (ch: SmartChipObj, idx: number) => {
                Row({ space: 4 }) {
                  Text(ch.label)
                    .fontSize(10.5)
                    .fontColor(ch.negated === true ? '#FFFF9E9E'
                      : (ch.kind === 'visual' ? '#FFA8E0FF'
                        : (ch.kind === 'story' ? '#FFFFD58A' : Theme.ACCENT_INK)))
                  if (this.smartChipObjs.length > 1 || this.droppedChips.length > 0) {
                    Text('✕')
                      .fontSize(9)
                      .fontColor(ch.negated === true ? '#CCFF9E9E' : '#99FFFFFF')
                  }
                }
                .padding({ left: 9, right: 8, top: 4, bottom: 4 })
                .backgroundColor(ch.negated === true ? '#28FF4F5E'
                  : (ch.kind === 'visual' ? '#2438B6FF'
                    : (ch.kind === 'story' ? '#24F5A623' : Theme.accentAlpha(0.15))))
                .border({
                  width: 0.55,
                  color: ch.negated === true ? '#55FF6B78'
                    : (ch.kind === 'visual' ? '#5558C4FF'
                      : (ch.kind === 'story' ? '#55F5B841' : Theme.inkAlpha(0.35)))
                })
                .borderRadius(11)
                .onClick(() => {
                  if (this.smartChipObjs.length > 1 || this.droppedChips.length > 0) {
                    this.dropSmartChip(ch.id);
                  }
                })
              }, (ch: SmartChipObj, idx: number) => `sic-${idx}-${ch.id}-${ch.label}`)
              if (this.droppedChips.length > 0) {
                Text('还原')
                  .fontSize(10.5)
                  .fontColor(Theme.TEXT_DIM)
                  .padding({ left: 8, right: 8, top: 4, bottom: 4 })
                  .backgroundColor('#18FFFFFF')
                  .borderRadius(11)
                  .onClick(() => {
                    this.restoreSmartChips();
                  })
              }
            }
            .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 6 })
          }
          .scrollable(ScrollDirection.Horizontal)
          .scrollBar(BarState.Off)
          .width('100%')
        }

        if (this.smartMode && this.searched && !this.smartLoading && this.smartRelaxedReason.length > 0) {
          Row({ space: 6 }) {
            Text(this.smartRelaxedReason)
              .fontSize(11)
              .fontColor('#FFE0A3')
              .layoutWeight(1)
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
          }
          .width('100%')
          .padding({ left: 12, right: 12, top: 6, bottom: 6 })
          .backgroundColor('#1FFFB74D')
          .borderRadius(9)
          .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 6 })
        }

        if (this.smartMode && this.smartLoading) {
          Column() {
            LoadingProgress().width(26).height(26).color(Theme.ACCENT)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else if (this.smartMode && this.searched) {
          if (this.smartTab === 'movies') {
            if (this.smartMovies.length === 0 && this.smartEntities.length === 0) {
              this.EmptyHint('没有找到匹配内容', '换个词或放宽条件试试')
            } else {
              Scroll() {
                Column({ space: 14 }) {
                  // 1. 顶部清晰分层实体直达：演员大头像卡（置顶） + 相关桥段/画廊胶囊行（不喧宾夺主）
                  if (this.smartEntitiesByKind('actor').length > 0) {
                    Scroll() {
                      Row({ space: 10 }) {
                        ForEach(this.smartEntitiesByKind('actor'), (ent: SmartEntityItem) => {
                          Row({ space: 10 }) {
                            if (ent.cover.length > 0) {
                              Image(Store.I.img(ent.cover))
                                .width(46)
                                .height(46)
                                .objectFit(ImageFit.Cover)
                                .borderRadius(23)
                                .backgroundColor(Theme.CARD_HI)
                            } else {
                              Stack() {
                                Text(ent.name.substring(0, 1))
                                  .fontSize(15)
                                  .fontWeight(FontWeight.Bold)
                                  .fontColor(Theme.ACCENT_INK)
                              }
                              .width(46)
                              .height(46)
                              .borderRadius(23)
                              .backgroundColor(Theme.accentAlpha(0.18))
                            }
                            Column({ space: 2 }) {
                              Text(ent.name)
                                .fontSize(14)
                                .fontWeight(FontWeight.Bold)
                                .fontColor(Theme.TEXT)
                                .maxLines(1)
                              if (ent.subtitle.length > 0) {
                                Text(ent.subtitle)
                                  .fontSize(10.5)
                                  .fontColor(Theme.TEXT_FAINT)
                                  .maxLines(1)
                              }
                            }
                            .alignItems(HorizontalAlign.Start)
                            Text('›')
                              .fontSize(16)
                              .fontColor(Theme.TEXT_FAINT)
                          }
                          .padding({ left: 10, right: 12, top: 8, bottom: 8 })
                          .backgroundColor(Theme.CARD)
                          .border({ width: 0.65, color: Theme.inkAlpha(0.38) })
                          .borderRadius(14)
                          .onClick(() => {
                            this.openSmartEntity(ent);
                          })
                        }, (ent: SmartEntityItem) => `sact-${ent.id}`)
                      }
                      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
                    }
                    .scrollable(ScrollDirection.Horizontal)
                    .scrollBar(BarState.Off)
                    .width('100%')
                  }

                  if (this.smartEntitiesByKind('trope').length > 0 || this.smartEntitiesByKind('gallery').length > 0
                    || this.smartEntitiesByKind('studio').length > 0 || this.smartEntitiesByKind('series').length > 0) {
                    Scroll() {
                      Row({ space: 8 }) {
                        ForEach(this.smartEntitiesByKind('studio').concat(this.smartEntitiesByKind('series')), (ent: SmartEntityItem) => {
                          Row({ space: 5 }) {
                            Text(ent.name)
                              .fontSize(12)
                              .fontWeight(FontWeight.Medium)
                              .fontColor(Theme.TEXT)
                            if (ent.subtitle.length > 0) {
                              Text(ent.subtitle)
                                .fontSize(10)
                                .fontColor(Theme.TEXT_FAINT)
                            }
                          }
                          .padding({ left: 10, right: 10, top: 6, bottom: 6 })
                          .backgroundColor(Theme.CARD)
                          .border({ width: 0.5, color: '#28FFFFFF' })
                          .borderRadius(12)
                          .onClick(() => {
                            this.openSmartEntity(ent);
                          })
                        }, (ent: SmartEntityItem) => `sst-${ent.kind}-${ent.name}`)

                        ForEach(this.smartEntitiesByKind('trope'), (ent: SmartEntityItem) => {
                          Row({ space: 5 }) {
                            Text(`# ${ent.name}`)
                              .fontSize(12)
                              .fontWeight(FontWeight.Medium)
                              .fontColor(Theme.ACCENT_INK)
                            if (ent.subtitle.length > 0) {
                              Text(ent.subtitle)
                                .fontSize(10)
                                .fontColor(Theme.TEXT_FAINT)
                            }
                          }
                          .padding({ left: 10, right: 10, top: 6, bottom: 6 })
                          .backgroundColor(Theme.accentAlpha(0.12))
                          .border({ width: 0.5, color: Theme.inkAlpha(0.30) })
                          .borderRadius(12)
                          .onClick(() => {
                            this.openSmartEntity(ent);
                          })
                        }, (ent: SmartEntityItem) => `strp-${ent.id}`)

                        ForEach(this.smartEntitiesByKind('gallery'), (ent: SmartEntityItem) => {
                          Row({ space: 7 }) {
                            if (ent.cover.length > 0) {
                              Image(Store.I.img(ent.cover))
                                .width(34)
                                .height(22)
                                .objectFit(ImageFit.Cover)
                                .borderRadius(5)
                            }
                            Text(ent.name)
                              .fontSize(12)
                              .fontWeight(FontWeight.Medium)
                              .fontColor(Theme.TEXT)
                            Text('画廊 ›')
                              .fontSize(10)
                              .fontColor(Theme.TEXT_FAINT)
                          }
                          .padding({ left: 6, right: 10, top: 4.5, bottom: 4.5 })
                          .backgroundColor(Theme.CARD)
                          .border({ width: 0.5, color: '#24FFFFFF' })
                          .borderRadius(12)
                          .onClick(() => {
                            this.openSmartEntity(ent);
                          })
                        }, (ent: SmartEntityItem) => `sgal-${ent.id}`)
                      }
                      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
                    }
                    .scrollable(ScrollDirection.Horizontal)
                    .scrollBar(BarState.Off)
                    .width('100%')
                  }

                  // 2. 主结果区：自然语言带命中依据时用宽敞横卡（理由与 ▶ 章节直跳一目了然），经典/结构化搜索保持紧凑 3 列海报墙
                  if (this.smartExactMovies().length > 0) {
                    if (this.hasSmartRichCards()) {
                      Column({ space: 9 }) {
                        ForEach(this.smartExactMovies(), (m: SmartMovieItem) => {
                          this.SmartRichMovieCard(m)
                        }, (m: SmartMovieItem) => `smve-r-${m.id}`)
                      }
                      .width('100%')
                      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
                    } else {
                      Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.Start }) {
                        ForEach(this.smartExactMovies(), (m: SmartMovieItem) => {
                          Column({ space: 4 }) {
                            PosterCard({
                              item: m,
                              cardWidth: 106,
                              showTitle: true,
                              onTap: () => {
                                this.reportSmartFeedback(m.id);
                                this.openDetail(m.id);
                              }
                            })
                          }
                          .margin({ right: 8, bottom: 12 })
                        }, (m: SmartMovieItem) => `smve-${m.id}`)
                      }
                      .width('100%')
                      .padding({ left: Theme.PAGE_PAD, right: 6 })
                    }
                  }

                  // 3. 相关推荐：精确命中不足 8 部时直接铺开减少点击，≥ 8 部时提供轻折叠入口
                  if (this.smartPartialMovies().length > 0) {
                    Column({ space: 10 }) {
                      if (this.smartExactMovies().length >= 8) {
                        Row({ space: 6 }) {
                          Text(this.showPartial
                            ? `收起相关推荐（${this.smartPartialMovies().length} 部）`
                            : `更多相关推荐（${this.smartPartialMovies().length} 部）`)
                            .fontSize(12)
                            .fontColor(Theme.TEXT_DIM)
                          Text(this.showPartial ? '▴' : '▾')
                            .fontSize(11)
                            .fontColor(Theme.TEXT_FAINT)
                        }
                        .padding({ left: 14, right: 14, top: 8, bottom: 8 })
                        .backgroundColor(Theme.CARD)
                        .border({ width: 0.5, color: '#22FFFFFF' })
                        .borderRadius(14)
                        .margin({ left: Theme.PAGE_PAD, top: 4 })
                        .onClick(() => {
                          this.showPartial = !this.showPartial;
                        })
                      } else if (this.smartExactMovies().length > 0) {
                        Row({ space: 8 }) {
                          Text(`相关推荐 · ${this.smartPartialMovies().length}`)
                            .fontSize(12)
                            .fontWeight(FontWeight.Medium)
                            .fontColor(Theme.TEXT_FAINT)
                          Divider().color('#1AFFFFFF').layoutWeight(1)
                        }
                        .width('100%')
                        .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, top: 4 })
                      }
                      if (this.smartExactMovies().length < 8 || this.showPartial) {
                        if (this.hasSmartRichCards()) {
                          Column({ space: 9 }) {
                            ForEach(this.smartPartialMovies(), (m: SmartMovieItem) => {
                              this.SmartRichMovieCard(m)
                            }, (m: SmartMovieItem) => `smvp-r-${m.id}`)
                          }
                          .width('100%')
                          .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
                        } else {
                          Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.Start }) {
                            ForEach(this.smartPartialMovies(), (m: SmartMovieItem) => {
                              Column() {
                                PosterCard({
                                  item: m,
                                  cardWidth: 106,
                                  showTitle: true,
                                  onTap: () => {
                                    this.reportSmartFeedback(m.id);
                                    this.openDetail(m.id);
                                  }
                                })
                              }
                              .margin({ right: 8, bottom: 12 })
                            }, (m: SmartMovieItem) => `smvp-${m.id}`)
                          }
                          .width('100%')
                          .padding({ left: Theme.PAGE_PAD, right: 6 })
                        }
                      }
                    }
                    .width('100%')
                    .alignItems(HorizontalAlign.Start)
                  }

                  // 4. 底部继续探索：联想 5 条完整自然语言句子（取代零散标签）
                  if (this.smartSuggestions.length > 0) {
                    Column({ space: 8 }) {
                      Row({ space: 6 }) {
                        SymbolGlyph($r('sys.symbol.wand_and_stars'))
                          .fontSize(12)
                          .fontColor([Theme.ACCENT_INK])
                        Text('继续探索')
                          .fontSize(12.5)
                          .fontWeight(FontWeight.Bold)
                          .fontColor(Theme.TEXT_DIM)
                      }
                      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
                      .width('100%')
                      .alignItems(VerticalAlign.Center)

                      Column({ space: 7 }) {
                        ForEach(this.smartSuggestions.slice(0, 5), (sug: SmartSuggestionItem, si: number) => {
                          Row({ space: 10 }) {
                            SymbolGlyph($r('sys.symbol.magnifyingglass'))
                              .fontSize(13)
                              .fontColor([Theme.ACCENT_INK])
                            Text(sug.label)
                              .fontSize(13)
                              .fontColor(Theme.TEXT)
                              .lineHeight(18)
                              .maxLines(2)
                              .textOverflow({ overflow: TextOverflow.Ellipsis })
                              .layoutWeight(1)
                            Text('↗')
                              .fontSize(13)
                              .fontColor(Theme.TEXT_FAINT)
                          }
                          .width('100%')
                          .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                          .backgroundColor(Theme.CARD)
                          .border({ width: 0.6, color: '#20FFFFFF' })
                          .borderRadius(12)
                          .alignItems(VerticalAlign.Center)
                          .onClick(() => {
                            if (sug.query.length > 0) {
                              this.useHistory(sug.query);
                            }
                          })
                        }, (sug: SmartSuggestionItem, si: number) => `ssug-${si}-${sug.label}`)
                      }
                      .width('100%')
                      .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
                    }
                    .width('100%')
                    .padding({ top: 8 })
                  }

                  Blank().height(28)
                }
                .width('100%')
              }
              .layoutWeight(1)
              .scrollBar(BarState.Off)
            }
          } else if (this.smartTab === 'scenes') {
            if (this.smartScenes.length === 0) {
              this.EmptyHint('暂无匹配桥段', '')
            } else {
              List({ space: 10 }) {
                ForEach(this.smartScenes, (sc: SmartSceneItem, idx: number) => {
                  ListItem() {
                    Row({ space: 10 }) {
                      Stack({ alignContent: Alignment.BottomStart }) {
                        Image(Store.I.img(sc.thumb))
                          .width(132)
                          .height(78)
                          .objectFit(ImageFit.Cover)
                          .borderRadius(9)
                          .backgroundColor(Theme.CARD_HI)
                        Row({ space: 3 }) {
                          SymbolGlyph($r('sys.symbol.play_fill'))
                            .fontSize(8.5)
                            .fontColor([Theme.ON_ACCENT])
                          Text(formatMs(sc.start_ms))
                            .fontSize(9.5)
                            .fontWeight(FontWeight.Bold)
                            .fontColor(Theme.ON_ACCENT)
                            .fontFeature('"tnum" 1')
                        }
                        .padding({ left: 6, right: 6, top: 2.5, bottom: 2.5 })
                        .backgroundColor(Theme.ACCENT)
                        .borderRadius(6)
                        .margin({ left: 6, bottom: 6 })
                      }
                      .width(132)
                      .height(78)
                      Column({ space: 4 }) {
                        Text(sc.chapter_title)
                          .fontSize(13)
                          .fontWeight(FontWeight.Bold)
                          .fontColor(Theme.TEXT)
                          .maxLines(1)
                          .textOverflow({ overflow: TextOverflow.Ellipsis })
                        if (sc.quote_text.length > 0) {
                          Text(`“${sc.quote_text}”`)
                            .fontSize(11)
                            .fontColor(Theme.TEXT_DIM)
                            .maxLines(2)
                            .textOverflow({ overflow: TextOverflow.Ellipsis })
                        }
                        Row({ space: 6 }) {
                          Text(sc.number)
                            .fontSize(10)
                            .fontColor(Theme.TEXT_FAINT)
                          if (sc.plot_tags !== undefined && sc.plot_tags.length > 0) {
                            ForEach(sc.plot_tags.slice(0, 2), (pt: string, pIdx: number) => {
                              Text(`#${pt}`)
                                .fontSize(9.5)
                                .fontColor('#FFFFD58A')
                                .padding({ left: 5, right: 5, top: 1.5, bottom: 1.5 })
                                .backgroundColor('#1FF5A623')
                                .borderRadius(5)
                            }, (pt: string, pIdx: number) => `scpt-${idx}-${pIdx}-${pt}`)
                          }
                        }
                      }
                      .alignItems(HorizontalAlign.Start)
                      .layoutWeight(1)
                    }
                    .width('100%')
                    .padding(9)
                    .backgroundColor(Theme.CARD)
                    .borderRadius(12)
                    .border({ width: 0.6, color: '#20FFFFFF' })
                    .onClick(() => {
                      this.jumpScene(sc.metadata_id, sc.start_ms);
                    })
                  }
                }, (sc: SmartSceneItem, idx: number) => `ssc-${sc.metadata_id}-${sc.chapter_idx}-${idx}`)
              }
              .width('100%')
              .layoutWeight(1)
              .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 28 })
              .scrollBar(BarState.Off)
            }
          } else {
            Column({ space: 8 }) {
              if (this.veNeedOnboard) {
                Row({ space: 8 }) {
                  SymbolGlyph($r('sys.symbol.wand_and_stars'))
                    .fontSize(13)
                    .fontColor([Theme.ACCENT_INK])
                  Text(`当前轻量 64d 识图 · 支持升级 SigLIP 2${this.veTierLabel.length > 0 ? `（${this.veTierLabel}）` : ''}，约 765MB 可随时卸载`)
                    .fontSize(10.5)
                    .fontColor(Theme.TEXT_DIM)
                    .maxLines(2)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })
                    .layoutWeight(1)
                  Text('去决定 ›')
                    .fontSize(11)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(Theme.ACCENT_INK)
                    .onClick(() => {
                      router.pushUrl({ url: 'pages/SettingsAiPage', params: { focus: 'vision' } });
                    })
                  Text('暂不')
                    .fontSize(10.5)
                    .fontColor(Theme.TEXT_FAINT)
                    .onClick(() => {
                      this.dismissVisionOnboard();
                    })
                }
                .width('100%')
                .padding({ left: 10, right: 10, top: 7, bottom: 7 })
                .backgroundColor(Theme.accentAlpha(0.12))
                .border({ width: 0.6, color: Theme.inkAlpha(0.28) })
                .borderRadius(10)
                .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
                .alignItems(VerticalAlign.Center)
              }

              if (this.smartStills.length === 0) {
                this.EmptyHint('暂无匹配剧照', '')
              } else {
                Grid() {
                  ForEach(this.smartStills, (st: SmartStillItem, sIdx: number) => {
                    GridItem() {
                      SmartStillTile({
                        still: st,
                        onTap: () => {
                          this.reportSmartFeedback(st.metadata_id);
                          this.openDetail(st.metadata_id);
                        },
                        onZoom: () => {
                          const urls: string[] = [];
                          const mids: number[] = [];
                          const keys: string[] = [];
                          const nums: string[] = [];
                          for (let k = 0; k < this.smartStills.length; k++) {
                            urls.push(this.smartStills[k].url);
                            mids.push(this.smartStills[k].metadata_id);
                            keys.push(this.smartStills[k].still_key);
                            nums.push(this.smartStills[k].number);
                          }
                          router.pushUrl({
                            url: 'pages/ImageViewerPage',
                            params: {
                              urls: urls,
                              index: sIdx,
                              title: '匹配剧照',
                              metaIds: mids,
                              stillKeys: keys,
                              numbers: nums
                            }
                          });
                        },
                        onFindSimilar: () => {
                          router.pushUrl({
                            url: 'pages/VisualChannelsPage',
                            params: {
                              similarKey: st.still_key,
                              similarUrl: st.url,
                              similarMid: st.metadata_id,
                              similarLabel: st.number
                            }
                          });
                        }
                      })
                    }
                  }, (st: SmartStillItem, sIdx: number) => `sst-${st.still_key}-${sIdx}`)
                }
                .columnsTemplate('1fr 1fr')
                .columnsGap(10)
                .rowsGap(10)
                .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 28 })
                .layoutWeight(1)
                .scrollBar(BarState.Off)
              }
            }
            .width('100%')
            .layoutWeight(1)
          }
        } else if (this.loading) {
          Column() {
            LoadingProgress()
              .width(26)
              .height(26)
              .color(Theme.ACCENT)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else if (this.searched) {
          this.Results()
        } else if (this.sugs.length > 0) {
          // 输入中：实时联想结果（按类型分堆，影片在前，实体都能点进列表）
          this.SuggestList()
        } else {
          this.IdlePanel()
        }
      }
      .width('100%')
      .height('100%')

      // 排序 / 筛选抽屉：与媒体库、分类墙、收藏同一套，遮罩 + 贴底面板
      if (this.showSort || this.showFilter) {
        Column()
          .width('100%')
          .height('100%')
          .backgroundColor('#99000000')
          .onClick(() => {
            this.showSort = false;
            this.showFilter = false;
          })

        if (this.showSort) {
          SortSheet({
            options: this.sortOptions(),
            current: this.sort,
            order: this.order,
            onPick: (key: string) => {
              if (this.sort === key) {
                this.showSort = false;
                return;
              }
              this.sort = key;
              this.order = sortDefOf(key);
              this.rerun();
              this.showSort = false;
            },
            onToggleOrder: () => {
              this.order = this.order === 'asc' ? 'desc' : 'asc';
              this.rerun();
            },
            onClose: () => {
              this.showSort = false;
            }
          })
        }
        if (this.showFilter) {
          this.FilterSheet()
        }
      }
      }
      .width('100%')
      .height('100%')
      .backgroundColor(Theme.BG)
    }
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
    .mode(NavigationMode.Stack)
    .hideBackButton(true)
    .hideToolBar(true)
    .title(this.titleConfig(), { barStyle: BarStyle.STACK })
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
  }
}
