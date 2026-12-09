import { router } from '@kit.ArkUI';
import { setPageFullScreen } from '../common/PageFullscreen';
import { httpGet, httpPost } from '../common/Http';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { DetailParams } from '../common/Types';
import { GlassBack, PageTitle } from '../view/GlassKit';
import {
  AiConfigData, AiConfigPatch, AnalyzedFilmItem, AnalyzedFilmsResp, BackfillEstimateResp, BackfillLogItem,
  BackfillStartResp, BackfillState, LlmUsageResp, RecalcCostResp, StoryModeParams, UsageFeatureBucket, UsageLogRow,
  estimateBackfill, fetchAiConfig, fetchAnalyzedFilmsPage, fetchLlmUsage, recalculateLlmLedger, saveAiConfig,
  startBackfill, stopBackfill, toggleLlmPause
} from '../common/ChaptersApi';

interface VisionEngineHw {
  best_tier?: string;
  best_tier_label?: string;
  cores?: number;
  ram_total_gb?: number;
  has_dri?: boolean;
  reason?: string;
}

interface VisionEngineDl {
  downloading?: boolean;
  pct?: number;
  current_file?: string;
  error?: string;
}

interface VisionEngineBf {
  running?: boolean;
  done?: number;
  target?: number;
  rate?: number;
  idle_mode?: boolean;
}

interface VisionEngineResp {
  ok: boolean;
  ready?: boolean;
  files_ready?: boolean;
  enabled?: boolean;
  idle_warmup?: boolean;
  active_tier?: string;
  sem_stills?: number;
  total_stills?: number;
  model_mb?: number;
  output_mb?: number;
  free_mb?: number;
  need_onboarding?: boolean;
  onboard_dismissed?: boolean;
  freed_mb?: number;
  cleared?: number;
  hardware?: VisionEngineHw;
  download?: VisionEngineDl;
  backfill?: VisionEngineBf;
}

interface SubAutoWarmResp {
  ok: boolean;
  enabled?: boolean;
  mode_linked?: boolean;
  running?: boolean;
  pending_count?: number;
  done_today?: number;
  attempted_today?: number;
  current_number?: string;
  last_note?: string;
  javzimu_need_captcha?: boolean;
}

interface SettingsAiParams {
  focus?: string;
}

/**
 * AI 与智能分析（设置页功能中心）：
 *  - 负责所有 AI 功能的具体使用与管控：剧情拆解触发策略、每日预算护栏、存量片库回填、
 *    内置 SigLIP 2 语义视觉引擎、已拆解影片管理与调用账本；
 *  - LLM API 凭据与多组接口切换已独立至「我的 → AI 接口配置」（pages/AiApiConfigPage）。
 */
@Entry
@Component
struct SettingsAiPage {
  @State loading: boolean = true;
  @State saving: boolean = false;
  @State toast: string = '';

  @State apiConfigured: boolean = false;
  @State activeModel: string = '';
  @State activeProfileName: string = '';
  @State dailyFilms: string = '20';
  @State dailyTokens: string = '200000';
  @State warmMode: string = 'on_demand';
  @State backfillOffpeakOnly: boolean = false;
  @State offpeakBusy: boolean = false;
  @State paused: boolean = false;
  @State pauseReason: string = '';

  @State asrUrl: string = '';
  @State asrKeyInput: string = '';
  @State asrModel: string = 'whisper-1';
  @State mlEndpoint: string = '';
  @State radarProxy: string = '';

  @State usage: LlmUsageResp | undefined = undefined;
  @State ledgerScope: string = '30d'; // '30d' | 'today'
  @State recalcBusy: boolean = false;
  // 独立全库字幕自动补齐入库状态（与剧情回填彻底脱钩）
  @State subWarmEnabled: boolean = false;
  @State subWarmLinked: boolean = false;
  @State subWarmRunning: boolean = false;
  @State subWarmPending: number = 0;
  @State subWarmDoneToday: number = 0;
  @State subWarmCurNum: string = '';
  @State subWarmNote: string = '';
  @State subWarmBusy: boolean = false;
  @State bfRunning: boolean = false;
  @State bfStatus: string = 'idle';
  @State bfTotal: number = 0;
  @State bfDone: number = 0;
  @State bfSkipped: number = 0;
  @State bfFailed: number = 0;
  @State bfNumber: string = '';
  @State bfStage: string = '';
  @State bfError: string = '';
  @State bfRecentLog: BackfillLogItem[] = [];
  @State analyzedFilms: AnalyzedFilmItem[] = [];
  @State analyzedTotal: number = 0;
  @State est: BackfillEstimateResp | undefined = undefined;
  @State backfillBatch: number = 20;

  // 内置 SigLIP 2 语义视觉引擎状态（模型权重 + 语义产出 双块独立管理 + 首次硬件/空间决策引导）
  @State veReady: boolean = false;
  @State veFilesReady: boolean = false;
  @State veEnabled: boolean = true;
  @State veIdleWarmup: boolean = true;
  @State veTierLabel: string = '探测硬件中…';
  @State veBestTier: string = 'fallback_64d';
  @State veReason: string = '';
  @State veRamTotalGb: number = 0;
  @State veCores: number = 0;
  @State veModelMb: number = 0;
  @State veOutputMb: number = 0;
  @State veFreeMb: number = 0;
  @State veNeedOnboard: boolean = false;
  @State veDownloading: boolean = false;
  @State veDlPct: number = 0;
  @State veDlFile: string = '';
  @State veDlErr: string = '';
  @State veSemStills: number = 0;
  @State veTotalStills: number = 0;
  @State veBfRunning: boolean = false;
  @State veBfIdleMode: boolean = false;
  @State veBfDone: number = 0;
  @State veBfTarget: number = 0;
  @State veBfRate: number = 0;
  @State veBusy: boolean = false;
  @State veIdleBusy: boolean = false;
  /** 模型安装/卸载二次确认弹窗：'' 关闭 | 'install' 下载确认 | 'uninstall' 卸载确认 */
  @State modelDialogMode: string = '';
  @State focusVision: boolean = false;

  @StorageProp('amaneTopInset') topInset: number = 30;
  private bfPollTimer: number = -1;
  private vePollTimer: number = -1;
  private bfGraceUntil: number = 0;

  aboutToAppear(): void {
    setPageFullScreen(getContext(this), true);
    const p = router.getParams() as SettingsAiParams;
    if (p !== undefined && p !== null && p.focus === 'vision') {
      this.focusVision = true;
    }
    this.loadAll();
    this.loadVisionEngine();
    this.loadSubAutoWarm();
  }

  onPageShow(): void {
    setPageFullScreen(getContext(this), true);
    if (!this.loading) {
      this.refreshApiSummary();
      this.refreshUsageLive();
      this.loadVisionEngine();
      this.loadSubAutoWarm();
    }
  }

  private async loadSubAutoWarm(): Promise<void> {
    try {
      const raw: string = await httpGet(`${Store.I.user}/api/user/subtitles/auto-warm`, Store.I.token);
      const d = JSON.parse(raw) as SubAutoWarmResp;
      if (d.ok) {
        this.subWarmEnabled = d.enabled === true;
        this.subWarmLinked = d.mode_linked === true;
        this.subWarmRunning = d.running === true;
        this.subWarmPending = Number(d.pending_count || 0);
        this.subWarmDoneToday = Number(d.done_today || 0);
        this.subWarmCurNum = d.current_number || '';
        this.subWarmNote = d.last_note || '';
      }
    } catch (_e) {
      // ignore
    }
  }

  private async toggleSubAutoWarm(enable: boolean): Promise<void> {
    if (this.subWarmBusy) {
      return;
    }
    this.subWarmBusy = true;
    this.subWarmEnabled = enable;
    try {
      const raw: string = await httpPost(
        `${Store.I.user}/api/user/subtitles/auto-warm`,
        Store.I.token,
        JSON.stringify({ enabled: enable }),
        10000
      );
      const d = JSON.parse(raw) as SubAutoWarmResp;
      if (d.ok) {
        this.subWarmEnabled = d.enabled === true;
        this.subWarmLinked = d.mode_linked === true;
        this.subWarmRunning = d.running === true;
        this.subWarmPending = Number(d.pending_count || 0);
        this.subWarmDoneToday = Number(d.done_today || 0);
        this.subWarmCurNum = d.current_number || '';
        this.subWarmNote = d.last_note || '';
        this.flash(this.subWarmEnabled ? '已开启全库字幕独立自动补齐' : '已关闭全库字幕自动补齐');
      }
    } catch (_e) {
      this.flash('切换字幕自动补齐失败');
    } finally {
      this.subWarmBusy = false;
    }
  }

  private async refreshUsageLive(): Promise<void> {
    try {
      const u: LlmUsageResp = await fetchLlmUsage();
      this.usage = u;
      this.paused = u.paused === true;
      this.pauseReason = u.pause_reason || '';
    } catch (_e) {
      // ignore
    }
  }

  private async runRecalcLedger(): Promise<void> {
    if (this.recalcBusy) {
      return;
    }
    this.recalcBusy = true;
    try {
      const res: RecalcCostResp = await recalculateLlmLedger();
      if (res.ok) {
        await this.refreshUsageLive();
        this.flash(`已按当前人民币单价重算 ${res.updated_rows} 条记录（累计 ¥${res.total_cost.toFixed(2)}）`);
      }
    } catch (_e) {
      this.flash('重算账本失败');
    } finally {
      this.recalcBusy = false;
    }
  }

  private fmtTok(n: number): string {
    const v: number = Math.max(0, Number(n || 0));
    if (v >= 1000000) {
      return `${(v / 1000000).toFixed(2)}M`;
    }
    if (v >= 1000) {
      return `${(v / 1000).toFixed(1)}k`;
    }
    return `${v}`;
  }

  private fmtCny(c: number): string {
    const v: number = Math.max(0, Number(c || 0));
    if (v >= 10) {
      return `¥${v.toFixed(2)}`;
    }
    if (v >= 0.1) {
      return `¥${v.toFixed(3)}`;
    }
    return `¥${v.toFixed(4)}`;
  }

  private budgetRatio(): number {
    if (this.usage === undefined) {
      return 0;
    }
    const lim: number = Math.max(1, Number(this.usage.limits.daily_max_tokens || 200000));
    return Math.min(1, Math.max(0, Number(this.usage.today.tokens || 0) / lim));
  }

  private featureColor(key: string): string {
    if (key === 'chapters') {
      return Theme.ACCENT_INK;
    }
    if (key === 'story') {
      return '#FFC4B5FD';
    }
    if (key === 'search') {
      return '#FF7DD3FC';
    }
    if (key === 'search_rec') {
      return '#FF6EE7B7';
    }
    if (key === 'sub_translate') {
      return '#FFFFD06B';
    }
    return '#FFB0B8C8';
  }

  private activeFeatureList(): UsageFeatureBucket[] {
    if (this.usage === undefined) {
      return [];
    }
    const arr: UsageFeatureBucket[] | undefined = this.ledgerScope === 'today'
      ? this.usage.by_feature_today : this.usage.by_feature_30d;
    return Array.isArray(arr) ? arr : [];
  }

  private async refreshApiSummary(): Promise<void> {
    try {
      const cfg: AiConfigData = await fetchAiConfig();
      this.applyConfigToForm(cfg);
    } catch (_e) {
      // ignore
    }
  }

  aboutToDisappear(): void {
    this.stopBackfillPoll();
    this.stopVePoll();
  }

  onBackPress(): boolean {
    if (this.modelDialogMode.length > 0) {
      this.modelDialogMode = '';
      return true;
    }
    return false;
  }

  private stopVePoll(): void {
    if (this.vePollTimer >= 0) {
      clearInterval(this.vePollTimer);
      this.vePollTimer = -1;
    }
  }

  private ensureVePoll(): void {
    if (this.vePollTimer < 0) {
      this.vePollTimer = setInterval(() => {
        this.loadVisionEngine();
      }, 2000);
    }
  }

  private applyVisionEngine(d: VisionEngineResp): void {
    if (!d.ok) {
      return;
    }
    this.veReady = d.ready === true;
    this.veFilesReady = d.files_ready === true;
    this.veEnabled = d.enabled === true;
    if (d.idle_warmup !== undefined) {
      this.veIdleWarmup = d.idle_warmup === true;
    }
    this.veSemStills = Number(d.sem_stills || 0);
    this.veTotalStills = Number(d.total_stills || 0);
    if (d.model_mb !== undefined) {
      this.veModelMb = Number(d.model_mb || 0);
    }
    if (d.output_mb !== undefined) {
      this.veOutputMb = Number(d.output_mb || 0);
    }
    if (d.free_mb !== undefined) {
      this.veFreeMb = Number(d.free_mb || 0);
    }
    if (d.need_onboarding !== undefined) {
      this.veNeedOnboard = d.need_onboarding === true;
    }
    if (d.hardware !== undefined) {
      this.veBestTier = d.hardware.best_tier || 'fallback_64d';
      this.veTierLabel = d.hardware.best_tier_label || '轻量 64d（降级）';
      this.veReason = d.hardware.reason || '';
      this.veRamTotalGb = Number(d.hardware.ram_total_gb || 0);
      this.veCores = Number(d.hardware.cores || 0);
    }
    if (d.download !== undefined) {
      this.veDownloading = d.download.downloading === true;
      this.veDlPct = Number(d.download.pct || 0);
      this.veDlFile = d.download.current_file || '';
      this.veDlErr = d.download.error || '';
    }
    if (d.backfill !== undefined) {
      this.veBfRunning = d.backfill.running === true;
      this.veBfIdleMode = d.backfill.idle_mode === true;
      this.veBfDone = Number(d.backfill.done || 0);
      this.veBfTarget = Number(d.backfill.target || 0);
      this.veBfRate = Number(d.backfill.rate || 0);
    }
    if (this.veDownloading || this.veBfRunning) {
      this.ensureVePoll();
    } else {
      this.stopVePoll();
    }
  }

  private async uninstallVisionModel(): Promise<void> {
    if (this.veBusy) {
      return;
    }
    this.veBusy = true;
    this.modelDialogMode = '';
    try {
      const raw: string = await httpPost(`${Store.I.user}/api/user/vision/engine/uninstall`, Store.I.token, '{}', 15000);
      const d = JSON.parse(raw) as VisionEngineResp;
      if (d.ok) {
        this.applyVisionEngine(d);
        const freed: number = Number(d.freed_mb || 0);
        this.flash(freed > 0 ? `已卸载模型，释放 ${freed.toFixed(1)} MB，切换回轻量 64d` : '模型已卸载，切换回轻量 64d');
      } else {
        this.flash('卸载模型失败');
      }
    } catch (_e) {
      this.flash('卸载模型失败');
    } finally {
      this.veBusy = false;
    }
  }

  private async dismissVisionOnboarding(): Promise<void> {
    try {
      const raw: string = await httpPost(`${Store.I.user}/api/user/vision/engine/onboard-dismiss`, Store.I.token, '{}', 8000);
      this.applyVisionEngine(JSON.parse(raw) as VisionEngineResp);
      this.flash('已保持轻量 64d，后续可随时在此下载升级');
    } catch (_e) {
      this.veNeedOnboard = false;
    }
  }

  private formatGbOrMb(mb: number): string {
    if (mb >= 1024) {
      return `${(mb / 1024).toFixed(1)} GB`;
    }
    return `${mb.toFixed(1)} MB`;
  }

  private async loadVisionEngine(): Promise<void> {
    try {
      const raw: string = await httpGet(`${Store.I.user}/api/user/vision/engine`, Store.I.token);
      this.applyVisionEngine(JSON.parse(raw) as VisionEngineResp);
    } catch (_e) {
      // ignore
    }
  }

  private async toggleVisionEngine(enable: boolean): Promise<void> {
    if (this.veBusy) {
      return;
    }
    const prev: boolean = this.veEnabled;
    this.veBusy = true;
    this.veEnabled = enable;
    if (!enable) {
      this.veBfRunning = false;
      this.stopVePoll();
    }
    try {
      const ep: string = enable ? '/api/user/vision/engine/enable' : '/api/user/vision/engine/disable';
      const raw: string = await httpPost(`${Store.I.user}${ep}`, Store.I.token, '{}', 10000);
      const d = JSON.parse(raw) as VisionEngineResp;
      if (d.ok) {
        this.applyVisionEngine(d);
        this.flash(enable ? '已开启语义视觉引擎' : '已切换为轻量 64d 并释放内存');
        if (enable) {
          this.ensureVePoll();
        }
      } else {
        this.veEnabled = prev;
        this.flash('切换视觉引擎失败');
      }
    } catch (_e) {
      this.veEnabled = prev;
      this.flash('切换视觉引擎失败');
    } finally {
      this.veBusy = false;
    }
  }

  private async toggleIdleWarmup(enable: boolean): Promise<void> {
    if (this.veIdleBusy) {
      return;
    }
    const prev: boolean = this.veIdleWarmup;
    this.veIdleBusy = true;
    this.veIdleWarmup = enable;
    try {
      const raw: string = await httpPost(
        `${Store.I.user}/api/user/vision/engine/idle-warmup`,
        Store.I.token,
        JSON.stringify({ enabled: enable }),
        8000
      );
      const d = JSON.parse(raw) as VisionEngineResp;
      if (d.ok) {
        this.applyVisionEngine(d);
        this.flash(enable ? '已开启闲时自动补足预热' : '已关闭闲时预热，仅保留手动补齐');
      } else {
        this.veIdleWarmup = prev;
        this.flash('切换闲时预热失败');
      }
    } catch (_e) {
      this.veIdleWarmup = prev;
      this.flash('切换闲时预热失败');
    } finally {
      this.veIdleBusy = false;
    }
  }

  private async startSemanticBackfill(): Promise<void> {
    try {
      this.veBfRunning = true;
      this.veBfIdleMode = false;
      const raw: string = await httpPost(`${Store.I.user}/api/user/vision/engine/backfill`, Store.I.token, '{}', 8000);
      this.applyVisionEngine(JSON.parse(raw) as VisionEngineResp);
      this.ensureVePoll();
      this.flash('已开始补齐剧照语义索引');
    } catch (_e) {
      this.veBfRunning = false;
      this.flash('启动语义升级失败');
    }
  }

  private async stopSemanticBackfill(): Promise<void> {
    try {
      this.veBfRunning = false;
      const raw: string = await httpPost(`${Store.I.user}/api/user/vision/engine/backfill/stop`, Store.I.token, '{}', 8000);
      this.applyVisionEngine(JSON.parse(raw) as VisionEngineResp);
      this.flash('已暂停剧照语义补齐');
    } catch (_e) {
      this.flash('暂停失败');
    }
  }

  private veStatusBadge(): string {
    if (this.veBestTier === 'fallback_64d') {
      return '轻量 64d';
    }
    if (this.veDownloading) {
      return `下载中 ${this.veDlPct}%`;
    }
    if (!this.veEnabled) {
      return '已关闭 · 轻量 64d';
    }
    if (this.veReady) {
      return `已开启 · ${this.veTierLabel}`;
    }
    return '待下载模型';
  }

  private stopBackfillPoll(): void {
    if (this.bfPollTimer >= 0) {
      clearInterval(this.bfPollTimer);
      this.bfPollTimer = -1;
    }
  }

  private ensureBackfillPolling(): void {
    if (this.bfPollTimer < 0) {
      this.bfPollTimer = setInterval(() => {
        this.pollBackfillUsage();
      }, 1500);
    }
  }

  private applyUsage(next: LlmUsageResp): void {
    const prevDone: number = this.bfDone;
    this.usage = next;
    const bf: BackfillState = next.backfill;
    const isRunning: boolean = bf.status === 'running' || bf.running === true;
    this.bfRunning = isRunning;
    this.bfStatus = bf.status || (isRunning ? 'running' : 'idle');
    this.bfTotal = bf.total || 0;
    this.bfDone = bf.done || 0;
    this.bfSkipped = bf.skipped || 0;
    this.bfFailed = bf.failed || 0;
    this.bfNumber = bf.current_number !== undefined ? bf.current_number : '';
    this.bfStage = bf.current_stage !== undefined ? bf.current_stage : '';
    this.bfError = bf.last_error !== undefined ? bf.last_error : '';
    this.bfRecentLog = Array.isArray(bf.recent_log) ? bf.recent_log : [];
    if (this.bfDone > prevDone) {
      fetchAnalyzedFilmsPage(10, 0).then((res: AnalyzedFilmsResp) => {
        this.analyzedFilms = res.items;
        this.analyzedTotal = res.total;
      }).catch(() => {});
    }
  }

  private syncBackfillPolling(): void {
    const inGrace: boolean = Date.now() < this.bfGraceUntil;
    if (this.bfRunning || inGrace) {
      this.ensureBackfillPolling();
    } else if (this.bfPollTimer >= 0) {
      this.stopBackfillPoll();
    }
  }

  private async pollBackfillUsage(): Promise<void> {
    try {
      const wasRunning: boolean = this.bfRunning;
      const next: LlmUsageResp = await fetchLlmUsage();
      this.applyUsage(next);
      if (!this.bfRunning && Date.now() >= this.bfGraceUntil) {
        this.stopBackfillPoll();
        if (wasRunning) {
          try {
            const res: AnalyzedFilmsResp = await fetchAnalyzedFilmsPage(10, 0);
            this.analyzedFilms = res.items;
            this.analyzedTotal = res.total;
          } catch (e2) {
            // ignore
          }
        }
      }
    } catch (e) {
      // ignore transient poll errors
    }
  }

  private bfProcessedNow(): number {
    return Math.max(0, this.bfDone + this.bfSkipped + this.bfFailed);
  }

  private bfPctNow(): number {
    if (this.bfTotal <= 0) {
      return this.bfStatus === 'done' ? 100 : 0;
    }
    return Math.min(100, Math.round((this.bfProcessedNow() * 100) / this.bfTotal));
  }

  private bfStatusLabelNow(): string {
    if (this.bfRunning || this.bfStatus === 'running') {
      return '回填进行中';
    }
    if (this.bfStatus === 'done') {
      return '本批已完成';
    }
    if (this.bfStatus === 'paused') {
      return '已暂停';
    }
    if (this.bfStatus === 'quota_exceeded') {
      return '已达今日上限';
    }
    if (this.bfStatus === 'waiting_offpeak') {
      return '等待闲时（5折）';
    }
    if (this.bfStatus === 'interrupted') {
      return '上次已中断';
    }
    return '待机';
  }

  private bfLogIsOk(st: string): boolean {
    return st === 'ok' || st === 'done' || st === 'cached';
  }

  private bfLogIsSkip(st: string): boolean {
    return st === 'skipped' || st === 'no_sub' || st === 'no_plot' || st === 'too_long';
  }

  private warmModeHint(): string {
    if (this.warmMode === 'backfill') {
      return '保存后即刻唤醒后台定时分批回填（单并发、受每日片数与 Token 预算上限保护）';
    }
    if (this.warmMode === 'new_only') {
      return '每 5 分钟自动扫描新入库影片并补齐剧情拆解（不处理历史存量片库）';
    }
    return '仅在打开详情页点击「拆解剧情」或下方手动触发「开始回填」时调用 LLM';
  }

  private flash(msg: string): void {
    this.toast = msg;
    setTimeout(() => {
      this.toast = '';
    }, 2200);
  }

  private applyConfigToForm(cfg: AiConfigData): void {
    this.apiConfigured = cfg.llm_configured === true;
    this.activeModel = cfg.llm_model;
    this.activeProfileName = '';
    if (Array.isArray(cfg.profiles) && cfg.active_profile_id !== undefined) {
      for (let i = 0; i < cfg.profiles.length; i++) {
        if (cfg.profiles[i].id === cfg.active_profile_id) {
          this.activeProfileName = cfg.profiles[i].name;
          break;
        }
      }
    }
    this.dailyFilms = `${cfg.daily_max_films}`;
    this.dailyTokens = `${cfg.daily_max_tokens}`;
    this.warmMode = cfg.warm_mode;
    this.backfillOffpeakOnly = cfg.backfill_offpeak_only === true;
    this.paused = cfg.paused;
    this.pauseReason = cfg.pause_reason;
    this.asrUrl = cfg.asr_base_url;
    this.asrKeyInput = '';
    this.asrModel = cfg.asr_model;
    this.mlEndpoint = cfg.ml_endpoint;
    this.radarProxy = cfg.radar_proxy;
  }

  private async loadAll(): Promise<void> {
    this.loading = true;
    try {
      const cfg: AiConfigData = await fetchAiConfig();
      this.applyConfigToForm(cfg);
      this.applyUsage(await fetchLlmUsage());
      this.syncBackfillPolling();
      try {
        const res: AnalyzedFilmsResp = await fetchAnalyzedFilmsPage(10, 0);
        this.analyzedFilms = res.items;
        this.analyzedTotal = res.total;
      } catch (e2) {
        this.analyzedFilms = [];
        this.analyzedTotal = 0;
      }
    } catch (e) {
      this.flash('读取 AI 配置失败，请检查服务端是否已升级 3.0');
    }
    this.loading = false;
  }

  private async saveAll(): Promise<void> {
    if (this.saving) {
      return;
    }
    this.saving = true;
    try {
      const patch: AiConfigPatch = {
        daily_max_films: this.dailyFilms.trim(),
        daily_max_tokens: this.dailyTokens.trim(),
        warm_mode: this.warmMode,
        backfill_offpeak_only: this.backfillOffpeakOnly,
        asr_base_url: this.asrUrl.trim(),
        asr_model: this.asrModel.trim(),
        ml_endpoint: this.mlEndpoint.trim(),
        radar_proxy: this.radarProxy.trim()
      };
      if (this.asrKeyInput.trim().length > 0) {
        patch.asr_api_key = this.asrKeyInput.trim();
      }
      const cfg = await saveAiConfig(patch);
      this.applyConfigToForm(cfg);
      if (this.warmMode === 'backfill' || this.warmMode === 'new_only') {
        this.bfGraceUntil = Date.now() + 8000;
        this.ensureBackfillPolling();
      }
      const savedMsg: string = this.warmMode === 'backfill' ? '已保存 · 后台分批回填已唤醒' : 'AI 功能设置已保存';
      this.flash(savedMsg);
      this.applyUsage(await fetchLlmUsage());
      this.syncBackfillPolling();
      try {
        const res: AnalyzedFilmsResp = await fetchAnalyzedFilmsPage(10, 0);
        this.analyzedFilms = res.items;
        this.analyzedTotal = res.total;
      } catch (e2) {
        this.analyzedFilms = [];
        this.analyzedTotal = 0;
      }
    } catch (e) {
      this.flash('保存失败');
    }
    this.saving = false;
  }

  private async switchOffpeakMode(offpeakOnly: boolean): Promise<void> {
    if (this.offpeakBusy || this.backfillOffpeakOnly === offpeakOnly) {
      return;
    }
    this.offpeakBusy = true;
    this.backfillOffpeakOnly = offpeakOnly;
    try {
      const cfg = await saveAiConfig({ backfill_offpeak_only: offpeakOnly });
      this.applyConfigToForm(cfg);
      this.flash(offpeakOnly
        ? '已切换为「仅闲时（5折）执行」后台回填'
        : '已切换为「全时执行」后台回填');
      this.applyUsage(await fetchLlmUsage());
      this.syncBackfillPolling();
    } catch (_e) {
      this.backfillOffpeakOnly = !offpeakOnly;
      this.flash('切换执行时段失败');
    }
    this.offpeakBusy = false;
  }

  private todayCacheHitPct(): string {
    if (this.usage === undefined) {
      return '';
    }
    const tin: number = Number(this.usage.today.tok_in || 0);
    const tc: number = Number(this.usage.today.tok_cached || 0);
    if (tin <= 0 || tc <= 0) {
      return '';
    }
    const pct: number = Math.min(100, (tc * 100) / tin);
    return ` · 今日缓存命中 ${pct >= 10 ? pct.toFixed(0) : pct.toFixed(1)}%`;
  }

  private async flipPause(): Promise<void> {
    try {
      const next: boolean = !this.paused;
      await toggleLlmPause(next);
      this.paused = next;
      this.pauseReason = next ? '用户手动暂停' : '';
      this.flash(next ? '已紧急暂停所有 LLM 任务' : '已恢复 LLM 任务');
      this.applyUsage(await fetchLlmUsage());
      this.syncBackfillPolling();
      try {
        const res: AnalyzedFilmsResp = await fetchAnalyzedFilmsPage(10, 0);
        this.analyzedFilms = res.items;
        this.analyzedTotal = res.total;
      } catch (e2) {
        this.analyzedFilms = [];
        this.analyzedTotal = 0;
      }
    } catch (e) {
      this.flash('操作失败');
    }
  }

  private async doEstimate(): Promise<void> {
    try {
      this.est = await estimateBackfill(this.backfillBatch);
    } catch (e) {
      this.flash('估算失败');
    }
  }

  private async doStartBackfill(): Promise<void> {
    try {
      const raw: string = await startBackfill(this.backfillBatch);
      let resp: BackfillStartResp = { ok: true };
      try {
        resp = JSON.parse(raw) as BackfillStartResp;
      } catch (e2) {
        // fallback ok
      }
      if (!resp.ok) {
        this.flash(resp.error !== undefined && resp.error.length > 0 ? resp.error : '无法启动回填');
        return;
      }
      this.bfRunning = true;
      this.bfStatus = 'running';
      this.bfStage = '正在扫描待回填候选影片…';
      this.bfGraceUntil = Date.now() + 8000;
      this.flash(`已启动单并发温和回填（本批最多 ${this.backfillBatch} 部）`);
      this.ensureBackfillPolling();
      setTimeout(() => {
        this.pollBackfillUsage();
      }, 400);
    } catch (e) {
      this.flash('启动失败');
    }
  }

  private async doStopBackfill(): Promise<void> {
    try {
      await stopBackfill();
      this.bfStage = '正在安全停止当前批次…';
      this.bfGraceUntil = 0;
      this.flash('正在停止回填队列');
      setTimeout(() => {
        this.pollBackfillUsage();
      }, 800);
    } catch (e) {
      this.flash('停止失败');
    }
  }

  @Builder
  VisionEngineCard() {
    Column({ space: 10 }) {
      // 标题 + 硬件/磁盘透明告知
      Row({ space: 8 }) {
        Column({ space: 3 }) {
          Row({ space: 6 }) {
            Text('语义视觉引擎（SigLIP 2）')
              .fontSize(13.5)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.TEXT)
            if (this.veBusy) {
              LoadingProgress().width(12).height(12).color(Theme.ACCENT_INK)
            }
          }
          Text(this.veStatusBadge())
            .fontSize(10.5)
            .fontColor(this.veReady && this.veEnabled ? '#6EE7B7'
              : (this.veDownloading ? Theme.ACCENT_INK : Theme.TEXT_FAINT))
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
        }
        .alignItems(HorizontalAlign.Start)
        .layoutWeight(1)

        if (this.veBestTier !== 'fallback_64d' && this.veFilesReady) {
          Toggle({ type: ToggleType.Switch, isOn: this.veEnabled })
            .selectedColor(Theme.ACCENT)
            .switchPointColor('#FFFFFF')
            .enabled(!this.veBusy && !this.veDownloading)
            .onChange((isOn: boolean) => {
              if (isOn !== this.veEnabled) {
                this.toggleVisionEngine(isOn);
              }
            })
        }
      }
      .width('100%')
      .alignItems(VerticalAlign.Center)

      // 硬件与磁盘体检条：首次决定是否下载时一目了然
      Flex({ wrap: FlexWrap.Wrap }) {
        Text(this.veBestTier !== 'fallback_64d'
          ? `硬件达标 · ${this.veTierLabel}`
          : `硬件受限 · ${this.veReason.length > 0 ? this.veReason : '保持轻量 64d'}`)
          .fontSize(10)
          .fontColor(this.veBestTier !== 'fallback_64d' ? '#6EE7B7' : '#FFB74D')
          .padding({ left: 8, right: 8, top: 3, bottom: 3 })
          .backgroundColor(this.veBestTier !== 'fallback_64d' ? '#1E34D399' : '#24FFB74D')
          .borderRadius(7)
          .margin({ right: 6, bottom: 5 })
        if (this.veRamTotalGb > 0) {
          Text(`内存 ${this.veRamTotalGb.toFixed(1)} GB`)
            .fontSize(10)
            .fontColor(Theme.TEXT_DIM)
            .padding({ left: 8, right: 8, top: 3, bottom: 3 })
            .backgroundColor(Theme.BG_RAISED)
            .borderRadius(7)
            .margin({ right: 6, bottom: 5 })
        }
        if (this.veFreeMb > 0) {
          Text(`磁盘剩余 ${this.formatGbOrMb(this.veFreeMb)}`)
            .fontSize(10)
            .fontColor(Theme.TEXT_DIM)
            .padding({ left: 8, right: 8, top: 3, bottom: 3 })
            .backgroundColor(Theme.BG_RAISED)
            .borderRadius(7)
            .margin({ right: 6, bottom: 5 })
        }
      }
      .width('100%')

      Text('升级 768 维跨模态引擎后，画廊归类、自然语言搜图与「找类似画面」准确度显著提升；闲置自动释放内存，模型与产出独立占空间，均可随时清理。')
        .fontSize(11)
        .fontColor(Theme.TEXT_DIM)
        .lineHeight(16)
        .width('100%')

      // ── 分块一：模型权重（可随时下载 / 卸载） ──────────────────────
      Column({ space: 8 }) {
        Row({ space: 8 }) {
          Column({ space: 2 }) {
            Text('模型权重')
              .fontSize(12.5)
              .fontWeight(FontWeight.Medium)
              .fontColor(Theme.TEXT)
            Text(this.veFilesReady
              ? `已安装 · 占用 ${this.formatGbOrMb(this.veModelMb)}（卸载后自动退回轻量 64d）`
              : (this.veDownloading
                ? `正在下载 ${this.veDlFile}（${this.veDlPct}%）`
                : '未下载 · 约需 430~765 MB 空间与 ≥ 3 GB 内存，随时可卸载'))
              .fontSize(10.5)
              .fontColor(Theme.TEXT_FAINT)
              .lineHeight(15)
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)

          if (this.veFilesReady && !this.veDownloading) {
            Text('卸载模型')
              .fontSize(11)
              .fontWeight(FontWeight.Medium)
              .fontColor(Theme.DANGER)
              .padding({ left: 10, right: 10, top: 5, bottom: 5 })
              .backgroundColor(Theme.alphaOf(Theme.DANGER, 0.14))
              .border({ width: 0.5, color: Theme.alphaOf(Theme.DANGER, 0.36) })
              .borderRadius(10)
              .onClick(() => {
                this.modelDialogMode = 'uninstall';
              })
          }
        }
        .width('100%')
        .alignItems(VerticalAlign.Center)

        if (this.veDownloading) {
          Progress({ value: this.veDlPct, total: 100, type: ProgressType.Linear })
            .width('100%')
            .height(5)
            .color(Theme.ACCENT)
            .backgroundColor('#22FFFFFF')
        } else if (!this.veFilesReady && this.veBestTier !== 'fallback_64d') {
          Row({ space: 8 }) {
            Text('安装并启用模型（~765 MB）')
              .fontSize(11.5)
              .fontWeight(FontWeight.Medium)
              .fontColor(Theme.ON_ACCENT)
              .padding({ left: 12, right: 12, top: 7, bottom: 7 })
              .backgroundColor(Theme.ACCENT)
              .borderRadius(10)
              .onClick(() => {
                this.modelDialogMode = 'install';
              })
            if (this.veNeedOnboard) {
              Text('暂不下载')
                .fontSize(11)
                .fontColor(Theme.TEXT_DIM)
                .padding({ left: 10, right: 10, top: 7, bottom: 7 })
                .backgroundColor('#18FFFFFF')
                .borderRadius(10)
                .onClick(() => {
                  this.dismissVisionOnboarding();
                })
            }
          }
          .width('100%')
        }

        if (this.veDlErr.length > 0) {
          Text(`下载失败：${this.veDlErr}`)
            .fontSize(10.5)
            .fontColor('#FF7875')
            .width('100%')
        }
      }
      .width('100%')
      .padding(10)
      .backgroundColor(Theme.BG_RAISED)
      .borderRadius(11)
      .alignItems(HorizontalAlign.Start)

      // ── 分块二：语义产出（剧照向量索引，清理统一收口至「空间管理」防误触） ───────
      Column({ space: 8 }) {
        Column({ space: 2 }) {
          Text('语义产出（剧照向量索引）')
            .fontSize(12.5)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.TEXT)
          Text(`已索引 ${this.veSemStills} / ${this.veTotalStills} 张 · 占用 ${this.formatGbOrMb(this.veOutputMb)}`)
            .fontSize(10.5)
            .fontColor(Theme.TEXT_FAINT)
            .fontFeature('"tnum" 1')
        }
        .alignItems(HorizontalAlign.Start)
        .width('100%')

        // 半自动开关：允许闲时自动补足预热
        if (this.veBestTier !== 'fallback_64d') {
          Row({ space: 10 }) {
            Column({ space: 2 }) {
              Text('允许闲时自动补足预热')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.veEnabled && this.veFilesReady ? Theme.TEXT : Theme.TEXT_FAINT)
              Text('无搜片请求时温和分批补齐未索引剧照，搜片自动让路；关闭则仅手动触发')
                .fontSize(10)
                .fontColor(Theme.TEXT_FAINT)
                .lineHeight(14)
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)

            Toggle({ type: ToggleType.Switch, isOn: this.veIdleWarmup })
              .selectedColor(Theme.ACCENT)
              .switchPointColor('#FFFFFF')
              .enabled(!this.veIdleBusy && this.veEnabled && this.veFilesReady)
              .onChange((isOn: boolean) => {
                if (isOn !== this.veIdleWarmup) {
                  this.toggleIdleWarmup(isOn);
                }
              })
          }
          .width('100%')
          .padding({ top: 4 })
          .border({ width: { top: 0.5 }, color: '#14FFFFFF' })
          .alignItems(VerticalAlign.Center)
        }

        if (this.veBfRunning && this.veEnabled) {
          Column({ space: 4 }) {
            Row({ space: 6 }) {
              Text(this.veBfIdleMode ? '闲时温和预热中…' : '正在补齐剧照语义索引…')
                .fontSize(11)
                .fontColor('#6EE7B7')
                .layoutWeight(1)
              Text(`${this.veBfDone} / ${this.veBfTarget}${this.veBfRate > 0 ? ` · ${this.veBfRate.toFixed(1)}/s` : ''}`)
                .fontSize(11)
                .fontColor('#6EE7B7')
                .fontFeature('"tnum" 1')
            }
            .width('100%')
            Progress({ value: this.veBfDone, total: Math.max(1, this.veBfTarget), type: ProgressType.Linear })
              .width('100%')
              .height(5)
              .color('#6EE7B7')
              .backgroundColor('#22FFFFFF')
          }
          .width('100%')
        }

        if (this.veBestTier !== 'fallback_64d' && this.veEnabled && this.veReady) {
          Row({ space: 8 }) {
            if (this.veBfRunning) {
              Text('暂停补齐')
                .fontSize(11.5)
                .fontColor('#FFFFFF')
                .padding({ left: 12, right: 12, top: 6, bottom: 6 })
                .backgroundColor('#CCFF5252')
                .borderRadius(10)
                .onClick(() => {
                  this.stopSemanticBackfill();
                })
            } else if (this.veSemStills < this.veTotalStills) {
              Text('立即补齐剧照索引')
                .fontSize(11.5)
                .fontWeight(FontWeight.Medium)
                .fontColor(Theme.ON_ACCENT)
                .padding({ left: 12, right: 12, top: 6, bottom: 6 })
                .backgroundColor(Theme.ACCENT)
                .borderRadius(10)
                .onClick(() => {
                  this.startSemanticBackfill();
                })
            }
          }
          .width('100%')
        }
      }
      .width('100%')
      .padding(10)
      .backgroundColor(Theme.BG_RAISED)
      .borderRadius(11)
      .alignItems(HorizontalAlign.Start)

      Row() {
        Text('如需清理语义产出或查看全部缓存占用，请前往「空间管理」')
          .fontSize(10)
          .fontColor(Theme.TEXT_FAINT)
          .layoutWeight(1)
        Text('空间管理 ›')
          .fontSize(10.5)
          .fontWeight(FontWeight.Medium)
          .fontColor(Theme.ACCENT_INK)
          .onClick(() => {
            router.pushUrl({ url: 'pages/CachePage' });
          })
      }
      .width('100%')
      .alignItems(VerticalAlign.Center)
    }
    .width('100%')
    .padding(14)
    .backgroundColor(Theme.CARD)
    .borderRadius(14)
    .border({ width: this.focusVision ? 1.0 : 0.6, color: this.focusVision ? Theme.inkAlpha(0.55) : '#1EFFFFFF' })
    .alignItems(HorizontalAlign.Start)
  }

  @Builder
  FieldLabel(t: string) {
    Text(t)
      .fontSize(11)
      .fontColor(Theme.TEXT_DIM)
      .margin({ top: 6, bottom: 2 })
  }

  build() {
    Stack({ alignContent: Alignment.Bottom }) {
      Column() {
        Row({ space: 10 }) {
          GlassBack({ scrim: true })
          PageTitle({ text: 'AI 与智能分析', fs: 18 })
          Blank()
          Text(this.saving ? '保存中…' : '保存')
            .fontSize(13)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.ON_ACCENT)
            .padding({ left: 14, right: 14, top: 6, bottom: 6 })
            .backgroundColor(Theme.ACCENT)
            .borderRadius(15)
            .onClick(() => {
              this.saveAll();
            })
        }
        .width('100%')
        .padding({ left: 14, right: 14, top: this.topInset + 8, bottom: 10 })
        .alignItems(VerticalAlign.Center)

        if (this.loading) {
          Column() {
            LoadingProgress().width(28).height(28).color(Theme.ACCENT)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else {
          Scroll() {
            Column({ space: 14 }) {
              // 从画廊/搜索首次引导跳入时置顶高亮语义视觉引擎决策卡，零滚动即可决定下载或保持轻量
              if (this.focusVision) {
                this.VisionEngineCard()
              }

              // 紧急暂停与预算总览卡
              Column({ space: 10 }) {
                Row({ space: 10 }) {
                  Column({ space: 3 }) {
                    Text(this.paused ? 'LLM 任务已熔断 / 暂停' : 'LLM 预算护栏运行中')
                      .fontSize(14)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(this.paused ? Theme.DANGER : Theme.TEXT)
                    Text(this.paused && this.pauseReason.length > 0
                      ? this.pauseReason
                      : '配置并保存后，在任意影片详情页点「拆解剧情」即可生成章节与视觉小说')
                      .fontSize(11)
                      .fontColor(Theme.TEXT_DIM)
                  }
                  .alignItems(HorizontalAlign.Start)
                  .layoutWeight(1)

                  Text(this.paused ? '恢复运行' : '紧急暂停')
                    .fontSize(12)
                    .fontWeight(FontWeight.Medium)
                    .fontColor('#FFFFFF')
                    .padding({ left: 12, right: 12, top: 7, bottom: 7 })
                    .backgroundColor(this.paused ? Theme.ACCENT : '#CCFF5252')
                    .borderRadius(14)
                    .onClick(() => {
                      this.flipPause();
                    })
                }
                .width('100%')

                if (this.usage !== undefined) {
                  Row({ space: 8 }) {
                    Column({ space: 3 }) {
                      Text('今日总花费')
                        .fontSize(10)
                        .fontColor(Theme.TEXT_FAINT)
                      Text(this.fmtCny(this.usage.today.cost))
                        .fontSize(15)
                        .fontWeight(FontWeight.Bold)
                        .fontColor(Theme.ACCENT_INK)
                        .fontFeature('"tnum" 1')
                      Text(`${this.usage.today.calls !== undefined ? this.usage.today.calls : this.usage.today.films} 次 · ${this.fmtTok(this.usage.today.tokens)}`)
                        .fontSize(9.5)
                        .fontColor(Theme.TEXT_DIM)
                        .fontFeature('"tnum" 1')
                        .maxLines(1)
                    }
                    .layoutWeight(1)
                    .padding(10)
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(10)
                    .alignItems(HorizontalAlign.Start)

                    Column({ space: 3 }) {
                      Text('近 30 天')
                        .fontSize(10)
                        .fontColor(Theme.TEXT_FAINT)
                      Text(this.fmtCny(this.usage.month30.cost))
                        .fontSize(15)
                        .fontWeight(FontWeight.Bold)
                        .fontColor(Theme.GOLD)
                        .fontFeature('"tnum" 1')
                      Text(`${this.usage.month30.calls !== undefined ? this.usage.month30.calls : this.usage.month30.films} 次 · ${this.fmtTok(this.usage.month30.tokens)}`)
                        .fontSize(9.5)
                        .fontColor(Theme.TEXT_DIM)
                        .fontFeature('"tnum" 1')
                        .maxLines(1)
                    }
                    .layoutWeight(1)
                    .padding(10)
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(10)
                    .alignItems(HorizontalAlign.Start)

                    Column({ space: 3 }) {
                      Text('历史累计')
                        .fontSize(10)
                        .fontColor(Theme.TEXT_FAINT)
                      Text(this.fmtCny(this.usage.all_time !== undefined ? this.usage.all_time.cost : this.usage.month30.cost))
                        .fontSize(15)
                        .fontWeight(FontWeight.Bold)
                        .fontColor(Theme.TEXT)
                        .fontFeature('"tnum" 1')
                      Text(`已拆解 ${this.usage.analyzed_total} 部`)
                        .fontSize(9.5)
                        .fontColor(Theme.TEXT_DIM)
                        .fontFeature('"tnum" 1')
                        .maxLines(1)
                    }
                    .layoutWeight(1)
                    .padding(10)
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(10)
                    .alignItems(HorizontalAlign.Start)
                  }
                  .width('100%')

                  // 今日预算燃烧条 + 生效单价说明（全功能统一实时计账）
                  Column({ space: 5 }) {
                    Row() {
                      Text(`今日 Token 预算：${this.fmtTok(this.usage.today.tokens)} / ${this.fmtTok(this.usage.limits.daily_max_tokens)}`)
                        .fontSize(10)
                        .fontColor(Theme.TEXT_DIM)
                        .fontFeature('"tnum" 1')
                      Blank()
                      Text(`${Math.round(this.budgetRatio() * 100)}%`)
                        .fontSize(10)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(this.budgetRatio() >= 0.95 ? Theme.DANGER : (this.budgetRatio() >= 0.75 ? Theme.GOLD : Theme.ACCENT_INK))
                        .fontFeature('"tnum" 1')
                    }
                    .width('100%')

                    Stack({ alignContent: Alignment.Start }) {
                      Column()
                        .width('100%')
                        .height(4)
                        .borderRadius(2)
                        .backgroundColor('#22FFFFFF')
                      Column()
                        .width(`${Math.max(2, Math.round(this.budgetRatio() * 100))}%`)
                        .height(4)
                        .borderRadius(2)
                        .backgroundColor(this.budgetRatio() >= 0.95 ? Theme.DANGER : (this.budgetRatio() >= 0.75 ? Theme.GOLD : Theme.ACCENT))
                    }
                    .width('100%')
                    .height(4)

                    if (this.usage.pricing !== undefined) {
                      Text((this.usage.pricing.supports_offpeak === true
                        ? `${this.usage.pricing.is_offpeak_now === true ? '当前闲时（5折）' : '当前高峰'}：输入 ¥${(this.usage.pricing.eff_price_in !== undefined ? this.usage.pricing.eff_price_in : this.usage.pricing.price_in).toFixed(2)} / 输出 ¥${(this.usage.pricing.eff_price_out !== undefined ? this.usage.pricing.eff_price_out : this.usage.pricing.price_out).toFixed(2)} 每百万 tok · 缓存 ${(this.usage.pricing.cache_discount * 100).toFixed(0)}%`
                        : `现行单价（RMB）：输入 ¥${this.usage.pricing.price_in.toFixed(2)} / 输出 ¥${this.usage.pricing.price_out.toFixed(2)} 每百万 tok · 缓存 ${(this.usage.pricing.cache_discount * 100).toFixed(0)}%`) + this.todayCacheHitPct())
                        .fontSize(9.5)
                        .fontColor(this.usage.pricing.is_offpeak_now === true ? '#6EE7B7' : Theme.TEXT_FAINT)
                        .width('100%')
                    }
                  }
                  .width('100%')
                  .padding({ top: 4 })
                }
              }
              .width('100%')
              .padding(14)
              .backgroundColor(Theme.CARD)
              .borderRadius(14)
              .border({ width: 0.75, color: this.paused ? '#66FF5252' : '#1EFFFFFF' })

              // 0. AI 接口连接状态快捷卡（API 凭据与切换已独立移至「我的 → AI 接口配置」）
              Row({ space: 10 }) {
                Stack() {
                  SymbolGlyph($r('sys.symbol.wand_and_stars'))
                    .fontSize(16)
                    .fontColor([this.apiConfigured ? '#6EE7B7' : '#FFB74D'])
                }
                .width(34)
                .height(34)
                .borderRadius(10)
                .backgroundColor(this.apiConfigured ? '#1E34D399' : '#24FFB74D')

                Column({ space: 2 }) {
                  Text(this.apiConfigured
                    ? (this.activeProfileName.length > 0 ? `当前接口：${this.activeProfileName}` : '大模型 API 已配置')
                    : '尚未配置大模型 API')
                    .fontSize(13)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(Theme.TEXT)
                    .maxLines(1)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })
                  Text(this.apiConfigured
                    ? `${this.activeModel.length > 0 ? this.activeModel : 'LLM'} · 可在「我的 → AI 接口配置」切换或测试`
                    : 'AI 搜索与剧情拆解需要配置大模型 API Key')
                    .fontSize(10.5)
                    .fontColor(Theme.TEXT_DIM)
                    .maxLines(1)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })
                }
                .alignItems(HorizontalAlign.Start)
                .layoutWeight(1)

                Text(this.apiConfigured ? '管理 API ›' : '去配置 ›')
                  .fontSize(11.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.apiConfigured ? Theme.ACCENT_INK : Theme.ON_ACCENT)
                  .padding({ left: 10, right: 10, top: 6, bottom: 6 })
                  .backgroundColor(this.apiConfigured ? Theme.accentAlpha(0.16) : Theme.ACCENT)
                  .borderRadius(11)
              }
              .width('100%')
              .padding({ left: 12, right: 12, top: 11, bottom: 11 })
              .backgroundColor(Theme.CARD)
              .borderRadius(14)
              .border({ width: 0.75, color: this.apiConfigured ? '#3334D399' : '#55FFB74D' })
              .alignItems(VerticalAlign.Center)
              .onClick(() => {
                router.pushUrl({ url: 'pages/AiApiConfigPage' });
              })

              // 1. 预算上限与剧情拆解触发策略
              Column({ space: 6 }) {
                Text('预算上限与剧情拆解策略')
                  .fontSize(13.5)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(Theme.TEXT)

                Row({ space: 10 }) {
                  Column({ space: 2 }) {
                    this.FieldLabel('每日上限（部）')
                    TextInput({ text: this.dailyFilms })
                      .type(InputType.Number)
                      .fontSize(12.5)
                      .fontColor(Theme.TEXT)
                      .backgroundColor(Theme.BG_RAISED)
                      .borderRadius(10)
                      .onChange((v: string) => { this.dailyFilms = v; })
                  }.layoutWeight(1).alignItems(HorizontalAlign.Start)

                  Column({ space: 2 }) {
                    this.FieldLabel('每日 Token 上限')
                    TextInput({ text: this.dailyTokens })
                      .type(InputType.Number)
                      .fontSize(12.5)
                      .fontColor(Theme.TEXT)
                      .backgroundColor(Theme.BG_RAISED)
                      .borderRadius(10)
                      .onChange((v: string) => { this.dailyTokens = v; })
                  }.layoutWeight(1).alignItems(HorizontalAlign.Start)
                }.width('100%')

                this.FieldLabel('剧情拆解触发模式')
                Row({ space: 8 }) {
                  ForEach(['on_demand', 'new_only', 'backfill'], (m: string) => {
                    Text(m === 'on_demand' ? '按需点开' : (m === 'new_only' ? '仅新入库' : '分批回填'))
                      .fontSize(11.5)
                      .fontColor(this.warmMode === m ? Theme.ON_ACCENT : Theme.TEXT_DIM)
                      .padding({ left: 12, right: 12, top: 6, bottom: 6 })
                      .backgroundColor(this.warmMode === m ? Theme.ACCENT : Theme.BG_RAISED)
                      .borderRadius(12)
                      .onClick(() => { this.warmMode = m; })
                  }, (m: string) => `wm-${m}-${this.warmMode}`)
                }.width('100%').margin({ top: 4 })
                Text(this.warmModeHint())
                  .fontSize(10.5)
                  .fontColor(Theme.TEXT_FAINT)
                  .lineHeight(15)
                  .margin({ top: 3 })

                // 后台回填执行时段可选项：着急选全时，省钱选仅闲时（5折）；单部拆解/搜索/小说不受限
                this.FieldLabel('后台回填执行时段')
                Row({ space: 8 }) {
                  Text('全时执行（着急用）')
                    .fontSize(11.5)
                    .fontColor(!this.backfillOffpeakOnly ? Theme.ON_ACCENT : Theme.TEXT_DIM)
                    .padding({ left: 12, right: 12, top: 6, bottom: 6 })
                    .backgroundColor(!this.backfillOffpeakOnly ? Theme.ACCENT : Theme.BG_RAISED)
                    .borderRadius(12)
                    .opacity(this.offpeakBusy ? 0.65 : 1)
                    .onClick(() => { this.switchOffpeakMode(false); })
                  Text('仅闲时 5 折（省一半）')
                    .fontSize(11.5)
                    .fontColor(this.backfillOffpeakOnly ? Theme.ON_ACCENT : Theme.TEXT_DIM)
                    .padding({ left: 12, right: 12, top: 6, bottom: 6 })
                    .backgroundColor(this.backfillOffpeakOnly ? Theme.ACCENT : Theme.BG_RAISED)
                    .borderRadius(12)
                    .opacity(this.offpeakBusy ? 0.65 : 1)
                    .onClick(() => { this.switchOffpeakMode(true); })
                }.width('100%').margin({ top: 4 })
                Text(this.backfillOffpeakOnly
                  ? (this.usage !== undefined && this.usage.backfill.waiting_offpeak === true && (this.usage.backfill.wait_note || '').length > 0
                    ? `${this.usage.backfill.wait_note}；手动单部拆解、AI 搜索与小说生成不受限`
                    : '后台回填仅在工作日 12:00–14:00、18:00–次日 09:00 及周末全天（5折）运行；单部拆解/搜索/小说不受限')
                  : '后台回填全时段立即运行；若不着急完成，可切至「仅闲时 5 折」直接省一半费用')
                  .fontSize(10.5)
                  .fontColor(this.backfillOffpeakOnly && this.usage !== undefined && this.usage.backfill.waiting_offpeak === true
                    ? '#FFB74D' : Theme.TEXT_FAINT)
                  .lineHeight(15)
                  .margin({ top: 3 })

                // 独立全库字幕自动入库（开启预热即自动补齐，与剧情回填解耦）
                Row({ space: 10 }) {
                  Column({ space: 2 }) {
                    Row({ space: 6 }) {
                      Text('全库字幕自动补齐入库')
                        .fontSize(12.5)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(Theme.TEXT)
                      if (this.subWarmRunning) {
                        Text(this.subWarmCurNum.length > 0 ? `补齐中 ${this.subWarmCurNum}` : '运行中')
                          .fontSize(9.5)
                          .fontColor('#6EE7B7')
                          .padding({ left: 6, right: 6, top: 1.5, bottom: 1.5 })
                          .backgroundColor('#1E34D399')
                          .borderRadius(6)
                      }
                    }
                    Text(this.subWarmEnabled
                      ? `已与回填解耦 · 待补 ${this.subWarmPending} 部 · 今日已入库 ${this.subWarmDoneToday} 部${this.subWarmLinked ? '（随预热联动）' : ''}`
                      : `已关闭 · 剩余待补约 ${this.subWarmPending} 部；开启预热或此开关后自动全库补齐并含外语中译`)
                      .fontSize(10)
                      .fontColor(Theme.TEXT_DIM)
                      .lineHeight(14)
                  }
                  .alignItems(HorizontalAlign.Start)
                  .layoutWeight(1)

                  Toggle({ type: ToggleType.Switch, isOn: this.subWarmEnabled })
                    .selectedColor(Theme.ACCENT)
                    .enabled(!this.subWarmBusy)
                    .onChange((isOn: boolean) => {
                      if (isOn !== this.subWarmEnabled) {
                        this.toggleSubAutoWarm(isOn);
                      }
                    })
                }
                .width('100%')
                .padding(10)
                .margin({ top: 6 })
                .backgroundColor(Theme.BG_RAISED)
                .borderRadius(11)
                .alignItems(VerticalAlign.Center)
              }
              .width('100%')
              .padding(14)
              .backgroundColor(Theme.CARD)
              .borderRadius(14)
              .alignItems(HorizontalAlign.Start)

              // 2. 存量片库费用估算与温和回填（含实时进度条、细粒度阶段提示与最近记录）
              Column({ space: 8 }) {
                Row({ space: 8 }) {
                  Text('存量片库剧情回填')
                    .fontSize(13.5)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(Theme.TEXT)
                    .layoutWeight(1)
                  if (this.bfRunning || this.bfTotal > 0) {
                    Row({ space: 4 }) {
                      if (this.bfRunning) {
                        LoadingProgress().width(12).height(12).color(Theme.ACCENT_INK)
                      }
                      Text(this.bfStatusLabelNow())
                        .fontSize(10.5)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(this.bfRunning ? Theme.ACCENT_INK :
                          (this.bfStatus === 'done' ? '#6EE7B7' : Theme.GOLD))
                    }
                    .padding({ left: 8, right: 8, top: 3, bottom: 3 })
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(9)
                  }
                }
                .width('100%')

                Text('单并发温和推进，受每日片数与 Token 预算上限保护。选择批次数量后可先估算再启动。')
                  .fontSize(11)
                  .fontColor(Theme.TEXT_DIM)

                // 批次数量快选
                Row({ space: 6 }) {
                  Text('单批上限')
                    .fontSize(11)
                    .fontColor(Theme.TEXT_FAINT)
                  ForEach([10, 20, 50], (n: number) => {
                    Text(`${n}部`)
                      .fontSize(11)
                      .fontColor(this.backfillBatch === n ? Theme.ON_ACCENT : Theme.TEXT_DIM)
                      .padding({ left: 9, right: 9, top: 4, bottom: 4 })
                      .backgroundColor(this.backfillBatch === n ? Theme.ACCENT : Theme.BG_RAISED)
                      .borderRadius(9)
                      .onClick(() => { this.backfillBatch = n; })
                  }, (n: number) => `bfb-${n}-${this.backfillBatch}`)
                }
                .width('100%')

                Row({ space: 8 }) {
                  Text('预估费用')
                    .fontSize(12)
                    .fontColor(Theme.ACCENT_INK)
                    .padding({ left: 12, right: 12, top: 7, bottom: 7 })
                    .backgroundColor(Theme.accentAlpha(0.16))
                    .borderRadius(12)
                    .onClick(() => { this.doEstimate(); })
                  Text(this.bfRunning
                    ? '回填运行中…'
                    : `开始回填(${this.backfillBatch}部)`)
                    .fontSize(12)
                    .fontColor(Theme.ON_ACCENT)
                    .padding({ left: 12, right: 12, top: 7, bottom: 7 })
                    .backgroundColor(Theme.ACCENT)
                    .borderRadius(12)
                    .opacity(this.bfRunning ? 0.65 : 1)
                    .onClick(() => {
                      if (!this.bfRunning) {
                        this.doStartBackfill();
                      }
                    })
                  if (this.bfRunning) {
                    Text('停止')
                      .fontSize(12)
                      .fontColor('#FFFFFF')
                      .padding({ left: 12, right: 12, top: 7, bottom: 7 })
                      .backgroundColor('#CCFF5252')
                      .borderRadius(12)
                      .onClick(() => { this.doStopBackfill(); })
                  }
                }

                // 实时回填进度面板（扁平 @State 驱动，1.5s 自动刷新，展示细粒度阶段与最近记录）
                if (this.bfRunning || this.bfTotal > 0 || this.bfRecentLog.length > 0) {
                  Column({ space: 7 }) {
                    Row() {
                      Text(`进度 ${this.bfProcessedNow()} / ${this.bfTotal} 部`)
                        .fontSize(11.5)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(Theme.TEXT)
                        .fontFeature('"tnum" 1')
                      Blank()
                      Text(`${this.bfPctNow()}%`)
                        .fontSize(11.5)
                        .fontWeight(FontWeight.Bold)
                        .fontColor(Theme.ACCENT_INK)
                        .fontFeature('"tnum" 1')
                    }
                    .width('100%')

                    Progress({
                      value: this.bfProcessedNow(),
                      total: Math.max(1, this.bfTotal),
                      type: ProgressType.Linear
                    })
                      .width('100%')
                      .height(6)
                      .color(this.bfStatus === 'done' ? '#6EE7B7' : Theme.ACCENT)
                      .backgroundColor('#22FFFFFF')

                    Text(`成功 ${this.bfDone} · 跳过(无字幕/过长) ${this.bfSkipped} · 失败 ${this.bfFailed}`)
                      .fontSize(10.5)
                      .fontColor(Theme.TEXT_DIM)
                      .fontFeature('"tnum" 1')

                    if (this.bfRunning) {
                      Row({ space: 6 }) {
                        LoadingProgress().width(12).height(12).color(Theme.ACCENT_INK)
                        Text(this.bfNumber.length > 0
                          ? `${this.bfNumber} · ${this.bfStage.length > 0 ? this.bfStage : '处理中…'}`
                          : (this.bfStage.length > 0 ? this.bfStage : '正在初始化回填队列…'))
                          .fontSize(11)
                          .fontColor(Theme.ACCENT_INK)
                          .maxLines(2)
                          .textOverflow({ overflow: TextOverflow.Ellipsis })
                          .layoutWeight(1)
                      }
                      .width('100%')
                      .padding({ left: 8, right: 8, top: 6, bottom: 6 })
                      .backgroundColor('#14FFFFFF')
                      .borderRadius(8)
                      .alignItems(VerticalAlign.Center)
                    } else if (this.bfStage.length > 0) {
                      Text(this.bfStage)
                        .fontSize(10.5)
                        .fontColor(this.bfStatus === 'done' ? '#6EE7B7' : Theme.TEXT_DIM)
                        .maxLines(2)
                        .textOverflow({ overflow: TextOverflow.Ellipsis })
                    } else if (this.bfError.length > 0) {
                      Text(`提示：${this.bfError}`)
                        .fontSize(10.5)
                        .fontColor(Theme.GOLD)
                        .maxLines(2)
                        .textOverflow({ overflow: TextOverflow.Ellipsis })
                    }

                    if (this.bfRecentLog.length > 0) {
                      Column({ space: 4 }) {
                        ForEach(this.bfRecentLog, (lg: BackfillLogItem, idx: number) => {
                          Row({ space: 6 }) {
                            Text(this.bfLogIsOk(lg.status) ? '✓' : (this.bfLogIsSkip(lg.status) ? '–' : '✕'))
                              .fontSize(10)
                              .fontWeight(FontWeight.Bold)
                              .fontColor(this.bfLogIsOk(lg.status) ? '#6EE7B7' : (this.bfLogIsSkip(lg.status) ? Theme.TEXT_FAINT : '#FF7875'))
                              .width(12)
                            Text(lg.number)
                              .fontSize(10.5)
                              .fontWeight(FontWeight.Medium)
                              .fontColor(Theme.TEXT)
                              .fontFeature('"tnum" 1')
                              .maxLines(1)
                            Text(lg.detail)
                              .fontSize(10)
                              .fontColor(Theme.TEXT_FAINT)
                              .maxLines(1)
                              .textOverflow({ overflow: TextOverflow.Ellipsis })
                              .layoutWeight(1)
                          }
                          .width('100%')
                          .alignItems(VerticalAlign.Center)
                        }, (lg: BackfillLogItem, idx: number) => `bflg-${idx}-${lg.number}-${lg.status}-${lg.detail}`)
                      }
                      .width('100%')
                      .padding({ top: 4 })
                      .border({ width: { top: 0.5 }, color: '#14FFFFFF' })
                    }
                  }
                  .width('100%')
                  .padding(10)
                  .backgroundColor(Theme.BG_RAISED)
                  .borderRadius(10)
                  .border({ width: 0.5, color: this.bfRunning ? Theme.inkAlpha(0.35) : '#1FFFFFFF' })
                  .alignItems(HorizontalAlign.Start)
                }

                if (this.est !== undefined) {
                  Text(`待分析候选 ${this.est.candidate_films} 部 · 约 ${Math.round(this.est.est_tokens / 1000)}k tokens · 预估 ¥${this.est.est_cost_usd.toFixed(4)}`)
                    .fontSize(11.5)
                    .fontColor(Theme.GOLD)
                }
              }
              .width('100%')
              .padding(14)
              .backgroundColor(Theme.CARD)
              .borderRadius(14)
              .alignItems(HorizontalAlign.Start)

              // 2.5 内置语义视觉引擎（模型权重 + 语义产出双块管理；focusVision 时已置顶）
              if (!this.focusVision) {
                this.VisionEngineCard()
              }

              // 3. 高级可选端点（ASR / 雷达代理）
              Column({ space: 6 }) {
                Text('高级可选端点（留空则完全使用内置单容器能力）')
                  .fontSize(13)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(Theme.TEXT)
                this.FieldLabel('可选语音转写 ASR Endpoint（OpenAI Whisper 兼容）')
                TextInput({ text: this.asrUrl, placeholder: '留空仅使用本地/内封字幕' })
                  .fontSize(12)
                  .fontColor(Theme.TEXT)
                  .backgroundColor(Theme.BG_RAISED)
                  .borderRadius(10)
                  .onChange((v: string) => { this.asrUrl = v; })

                this.FieldLabel('可选发售雷达代理（如 http://127.0.0.1:7890）')
                TextInput({ text: this.radarProxy, placeholder: '留空直连多源故障转移' })
                  .fontSize(12)
                  .fontColor(Theme.TEXT)
                  .backgroundColor(Theme.BG_RAISED)
                  .borderRadius(10)
                  .onChange((v: string) => { this.radarProxy = v; })
              }
              .width('100%')
              .padding(14)
              .backgroundColor(Theme.CARD)
              .borderRadius(14)
              .alignItems(HorizontalAlign.Start)

              // 4. 已用 AI 拆解的影片记录（设置页精简展示最近 10 部，点「查看全部」进入独立次级页）
              if (this.analyzedFilms.length > 0) {
                Column({ space: 10 }) {
                  Row({ space: 8 }) {
                    Text(`已用 AI 拆解的影片（${this.analyzedTotal > 0 ? this.analyzedTotal : this.analyzedFilms.length} 部）`)
                      .fontSize(13.5)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(Theme.TEXT)
                    Blank()
                    Text('查看全部 ›')
                      .fontSize(11.5)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(Theme.ACCENT_INK)
                      .padding({ left: 10, right: 10, top: 4, bottom: 4 })
                      .backgroundColor(Theme.accentAlpha(0.16))
                      .borderRadius(10)
                      .onClick(() => {
                        router.pushUrl({ url: 'pages/AnalyzedFilmsPage' });
                      })
                  }
                  .width('100%')
                  .alignItems(VerticalAlign.Center)

                  ForEach(this.analyzedFilms.slice(0, 10), (af: AnalyzedFilmItem) => {
                    Row({ space: 10 }) {
                      if (af.poster.length > 0 || af.fanart.length > 0) {
                        Image(Store.I.img(af.poster.length > 0 ? af.poster : af.fanart))
                          .width(46)
                          .height(66)
                          .objectFit(ImageFit.Cover)
                          .borderRadius(8)
                          .backgroundColor(Theme.BG_RAISED)
                      } else {
                        Column() {
                          Text(af.number)
                            .fontSize(8.5)
                            .fontColor(Theme.TEXT_FAINT)
                        }
                        .width(46)
                        .height(66)
                        .borderRadius(8)
                        .backgroundColor(Theme.BG_RAISED)
                        .justifyContent(FlexAlign.Center)
                      }

                      Column({ space: 3 }) {
                        Row({ space: 6 }) {
                          Text(af.number)
                            .fontSize(12)
                            .fontWeight(FontWeight.Bold)
                            .fontColor(Theme.ACCENT_INK)
                            .fontFeature('"tnum" 1')
                          Text(`${af.chapter_count} 章`)
                            .fontSize(9.5)
                            .fontColor('#B8F2D6')
                            .padding({ left: 6, right: 6, top: 1.5, bottom: 1.5 })
                            .backgroundColor('#1E34D399')
                            .borderRadius(6)
                          if (af.has_story) {
                            Text('轻小说 ✓')
                              .fontSize(9.5)
                              .fontColor(Theme.GOLD)
                              .padding({ left: 6, right: 6, top: 1.5, bottom: 1.5 })
                              .backgroundColor('#24FFD06B')
                              .borderRadius(6)
                          }
                        }
                        .width('100%')

                        Text(af.title.length > 0 ? af.title : af.number)
                          .fontSize(12)
                          .fontColor(Theme.TEXT)
                          .maxLines(1)
                          .textOverflow({ overflow: TextOverflow.Ellipsis })
                          .width('100%')

                        if (af.summary.length > 0) {
                          Text(af.summary)
                            .fontSize(10.5)
                            .fontColor(Theme.TEXT_DIM)
                            .maxLines(2)
                            .textOverflow({ overflow: TextOverflow.Ellipsis })
                            .lineHeight(15)
                            .width('100%')
                        }
                      }
                      .alignItems(HorizontalAlign.Start)
                      .layoutWeight(1)

                      Text('故事 ›')
                        .fontSize(11)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(Theme.ACCENT_INK)
                        .padding({ left: 9, right: 9, top: 6, bottom: 6 })
                        .backgroundColor(Theme.accentAlpha(0.18))
                        .borderRadius(10)
                        .onClick(() => {
                          const sp: StoryModeParams = {
                            metaId: af.metadata_id,
                            title: af.title,
                            number: af.number,
                            fanart: af.fanart,
                            poster: af.poster
                          };
                          router.pushUrl({ url: 'pages/StoryModePage', params: sp });
                        })
                    }
                    .width('100%')
                    .padding(9)
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(11)
                    .alignItems(VerticalAlign.Center)
                    .onClick(() => {
                      const dp: DetailParams = { id: af.metadata_id };
                      router.pushUrl({ url: 'pages/DetailPage', params: dp });
                    })
                  }, (af: AnalyzedFilmItem) => `af-${af.metadata_id}-${af.chapter_count}-${af.has_story ? 1 : 0}`)

                  if (this.analyzedTotal > 10) {
                    Row({ space: 4 }) {
                      Text(`查看全部 ${this.analyzedTotal} 部已拆解影片`)
                        .fontSize(12)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(Theme.ACCENT_INK)
                      Text('›')
                        .fontSize(13)
                        .fontColor(Theme.ACCENT_INK)
                    }
                    .width('100%')
                    .justifyContent(FlexAlign.Center)
                    .padding({ top: 10, bottom: 10 })
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(11)
                    .border({ width: 0.5, color: Theme.inkAlpha(0.24) })
                    .onClick(() => {
                      router.pushUrl({ url: 'pages/AnalyzedFilmsPage' });
                    })
                  }
                }
                .width('100%')
                .padding(14)
                .backgroundColor(Theme.CARD)
                .borderRadius(14)
                .alignItems(HorizontalAlign.Start)
              }

              // 5. 全场景实时成本账本（按功能分项 + 最近调用明细）
              if (this.usage !== undefined && (this.usage.recent.length > 0 || this.activeFeatureList().length > 0)) {
                Column({ space: 10 }) {
                  Row({ space: 8 }) {
                    Text('成本分项与实时账本')
                      .fontSize(13.5)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(Theme.TEXT)
                    Blank()
                    Row({ space: 2 }) {
                      ForEach(['30d', 'today'], (sc: string) => {
                        Text(sc === '30d' ? '30天' : '今日')
                          .fontSize(10)
                          .fontWeight(this.ledgerScope === sc ? FontWeight.Bold : FontWeight.Normal)
                          .fontColor(this.ledgerScope === sc ? '#FFFFFF' : Theme.TEXT_DIM)
                          .padding({ left: 8, right: 8, top: 3, bottom: 3 })
                          .backgroundColor(this.ledgerScope === sc ? Theme.accentAlpha(0.32) : Color.Transparent)
                          .borderRadius(8)
                          .onClick(() => { this.ledgerScope = sc; })
                      }, (sc: string) => `lsc-${sc}-${this.ledgerScope}`)
                    }
                    .padding(2)
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(10)

                    Text(this.recalcBusy ? '重算中…' : '按现价重算')
                      .fontSize(10)
                      .fontColor(Theme.ACCENT_INK)
                      .padding({ left: 7, right: 7, top: 4, bottom: 4 })
                      .backgroundColor(Theme.accentAlpha(0.14))
                      .borderRadius(8)
                      .onClick(() => {
                        this.runRecalcLedger();
                      })
                  }
                  .width('100%')
                  .alignItems(VerticalAlign.Center)

                  // 按功能分项成本条（拆解 / 小说 / 智能搜索 / 推荐词 / 字幕翻译 / 测试）
                  if (this.activeFeatureList().length > 0) {
                    Column({ space: 8 }) {
                      ForEach(this.activeFeatureList(), (fb: UsageFeatureBucket) => {
                        Column({ space: 4 }) {
                          Row({ space: 6 }) {
                            Column()
                              .width(6)
                              .height(6)
                              .borderRadius(3)
                              .backgroundColor(this.featureColor(fb.key))
                            Text(fb.label)
                              .fontSize(11.5)
                              .fontWeight(FontWeight.Medium)
                              .fontColor(Theme.TEXT)
                            Text(`${fb.calls} 次 · ${this.fmtTok(fb.tokens)}`)
                              .fontSize(10)
                              .fontColor(Theme.TEXT_FAINT)
                              .fontFeature('"tnum" 1')
                            Blank()
                            Text(this.fmtCny(fb.cost))
                              .fontSize(11.5)
                              .fontWeight(FontWeight.Bold)
                              .fontColor(Theme.GOLD)
                              .fontFeature('"tnum" 1')
                          }
                          .width('100%')
                          .alignItems(VerticalAlign.Center)

                          Stack({ alignContent: Alignment.Start }) {
                            Column()
                              .width('100%')
                              .height(3.5)
                              .borderRadius(2)
                              .backgroundColor('#1AFFFFFF')
                            Column()
                              .width(`${Math.max(2, Math.round(fb.share * 100))}%`)
                              .height(3.5)
                              .borderRadius(2)
                              .backgroundColor(this.featureColor(fb.key))
                          }
                          .width('100%')
                          .height(3.5)
                        }
                        .width('100%')
                      }, (fb: UsageFeatureBucket) => `fb-${this.ledgerScope}-${fb.key}-${fb.calls}-${fb.cost}`)
                    }
                    .width('100%')
                    .padding(10)
                    .backgroundColor(Theme.BG_RAISED)
                    .borderRadius(11)
                  }

                  if (this.usage.recent.length > 0) {
                    Row() {
                      Text(`最近全量调用明细（${this.usage.recent.length} 条）`)
                        .fontSize(11.5)
                        .fontWeight(FontWeight.Medium)
                        .fontColor(Theme.TEXT_DIM)
                      Blank()
                      Text('刷新')
                        .fontSize(10.5)
                        .fontColor(Theme.ACCENT_INK)
                        .onClick(() => {
                          this.refreshUsageLive();
                        })
                    }
                    .width('100%')

                    ForEach(this.usage.recent.slice(0, 20), (row: UsageLogRow) => {
                      Row({ space: 7 }) {
                        Text(row.feature_label !== undefined && row.feature_label.length > 0 ? row.feature_label : '剧情拆解')
                          .fontSize(9.5)
                          .fontWeight(FontWeight.Medium)
                          .fontColor(this.featureColor(row.feature_key || 'chapters'))
                          .padding({ left: 6, right: 6, top: 2, bottom: 2 })
                          .backgroundColor('#18FFFFFF')
                          .borderRadius(6)
                          .maxLines(1)
                        Text(row.number !== undefined && row.number.length > 0
                          ? (row.note !== undefined && row.note.length > 0 ? `${row.number} · ${row.note}` : row.number)
                          : (row.note !== undefined && row.note.length > 0 ? row.note : (row.metadata_id > 0 ? `#${row.metadata_id}` : '全库调用')))
                          .fontSize(11)
                          .fontColor(row.status === 'ok' ? Theme.TEXT : Theme.DANGER)
                          .layoutWeight(1)
                          .maxLines(1)
                          .textOverflow({ overflow: TextOverflow.Ellipsis })
                        Text(`${this.fmtTok(row.tok_in + row.tok_out)}${(row.tok_cached !== undefined && row.tok_cached > 0) ? ' 缓' : ''}`)
                          .fontSize(10)
                          .fontColor(Theme.TEXT_FAINT)
                          .fontFeature('"tnum" 1')
                        Text(this.fmtCny(row.cost))
                          .fontSize(10.5)
                          .fontWeight(FontWeight.Medium)
                          .fontColor(Theme.GOLD)
                          .fontFeature('"tnum" 1')
                      }
                      .width('100%')
                      .padding({ top: 5, bottom: 5 })
                      .alignItems(VerticalAlign.Center)
                      .onClick(() => {
                        if (row.metadata_id > 0) {
                          const dp: DetailParams = { id: row.metadata_id };
                          router.pushUrl({ url: 'pages/DetailPage', params: dp });
                        }
                      })
                    }, (row: UsageLogRow) => `log-${row.id}-${row.cost}`)
                  }
                }
                .width('100%')
                .padding(14)
                .backgroundColor(Theme.CARD)
                .borderRadius(14)
                .alignItems(HorizontalAlign.Start)
              }

              Blank().height(36)
            }
            .width('100%')
            .padding({ left: 14, right: 14, top: 4 })
          }
          .layoutWeight(1)
          .scrollBar(BarState.Off)
        }
      }
      .width('100%')
      .height('100%')

      // 模型安装 / 卸载居中液态玻璃二次确认弹窗
      if (this.modelDialogMode.length > 0) {
        Column() {
          Column({ space: 12 }) {
            Row({ space: 8 }) {
              Stack() {
                SymbolGlyph($r('sys.symbol.wand_and_stars'))
                  .fontSize(16)
                  .fontColor([this.modelDialogMode === 'uninstall' ? '#FF7875' : '#E9D5FF'])
              }
              .width(34)
              .height(34)
              .borderRadius(11)
              .backgroundColor(this.modelDialogMode === 'uninstall' ? '#26FF5252' : Theme.accentAlpha(0.24))

              Text(this.modelDialogMode === 'uninstall' ? '确认卸载语义视觉模型？' : '确认下载并启用 SigLIP 2 模型？')
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
                .layoutWeight(1)
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Text(this.modelDialogMode === 'uninstall'
              ? `将删除本地约 ${this.formatGbOrMb(this.veModelMb)} 的模型权重并自动退回轻量 64d 模式。已生成的剧照向量索引与所有收藏、评分、剧情章节均会完整保留，后续随时可以重新下载。`
              : `将从服务端后台下载约 430~765 MB 的 SigLIP 2 跨模态模型权重（当前硬件：${this.veTierLabel}${this.veFreeMb > 0 ? ` · 磁盘剩余 ${this.formatGbOrMb(this.veFreeMb)}` : ''}）。启用后显著提升画廊归类、自然语言搜图与「找类似画面」精准度，闲置自动释放内存，随时可卸载。`)
              .fontSize(12.5)
              .fontColor(Theme.TEXT_DIM)
              .lineHeight(19)
              .width('100%')

            Row({ space: 10 }) {
              Text('取消')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor(Theme.TEXT_DIM)
                .textAlign(TextAlign.Center)
                .layoutWeight(1)
                .padding({ top: 10, bottom: 10 })
                .backgroundColor('#18FFFFFF')
                .border({ width: 0.6, color: '#26FFFFFF' })
                .borderRadius(12)
                .onClick(() => {
                  this.modelDialogMode = '';
                })

              Text(this.modelDialogMode === 'uninstall' ? '确认卸载' : '确认下载')
                .fontSize(13)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
                .textAlign(TextAlign.Center)
                .layoutWeight(1)
                .padding({ top: 10, bottom: 10 })
                .backgroundColor(this.modelDialogMode === 'uninstall' ? '#D9FF4D4F' : Theme.ACCENT)
                .borderRadius(12)
                .onClick(() => {
                  const mode: string = this.modelDialogMode;
                  this.modelDialogMode = '';
                  if (mode === 'uninstall') {
                    this.uninstallVisionModel();
                  } else if (mode === 'install') {
                    this.toggleVisionEngine(true);
                  }
                })
            }
            .width('100%')
            .margin({ top: 4 })
          }
          .width('86%')
          .padding(18)
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#F013121C')
          .borderRadius(20)
          .border({ width: 0.75, color: '#33FFFFFF' })
          .shadow({ radius: 24, color: '#99000000', offsetY: 8 })
          .onClick(() => {})
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.Center)
        .alignItems(HorizontalAlign.Center)
        .backgroundColor('#8C000000')
        .onClick(() => {
          this.modelDialogMode = '';
        })
      }

      if (this.toast.length > 0) {
        Text(this.toast)
          .fontSize(12)
          .fontColor('#FFFFFF')
          .padding({ left: 16, right: 16, top: 9, bottom: 9 })
          .backgroundColor('#E614141C')
          .borderRadius(18)
          .margin({ bottom: 32 })
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
  }
}
