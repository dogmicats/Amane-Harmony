import { curves, promptAction, router } from '@kit.ArkUI';
import { common } from '@kit.AbilityKit';
import { fileIo as fs, fileUri, picker } from '@kit.CoreFileKit';
import { systemShare } from '@kit.ShareKit';
import { uniformTypeDescriptor as utd } from '@kit.ArkData';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Theme } from '../common/Theme';
import { Store } from '../common/Store';
import { ArtColor } from '../common/ArtColor';
import { DetailParams, MediaPalette } from '../common/Types';
import { GlassBack } from '../view/GlassKit';
import { GlowOrb } from '../view/Fx';
import {
  StoryModeParams, StoryPage, StoryScriptResp, exportStoryFile, fetchStoryScript, formatMs
} from '../common/ChaptersApi';

interface StoryStyleOption {
  id: string;
  label: string;
  desc: string;
}

const PREF_STORY_STYLE: string = 'story_preferred_style';

const STORY_STYLE_OPTIONS: StoryStyleOption[] = [
  { id: 'ultimate', label: '完整小说', desc: '全局策划 · 章节视角流转 · 长文官能融合' },
  { id: 'light_novel', label: '轻小说', desc: '第三人称心理拉扯与留白' },
  { id: 'diary_female', label: '第一人称·女主', desc: '女主「我」视角私密独白' },
  { id: 'diary_male', label: '第一人称·男主', desc: '男主「我」视角沉浸直叙' },
  { id: 'noir', label: '速览', desc: '极简短句与暗涌悬疑' },
  { id: 'erotica', label: '官能', desc: '贴身感官描写与炽热张力' },
];

/**
 * Phase 5a 视觉小说（Visual Novel）：
 *  - 4 种界限分明文风（小说 / 剧本 / 私密手记 / 暗涌），各自独立持久化缓存；
 *  - 自动总结全篇剧情的专属中文标题，左上角番号仅展示一次；
 *  - 同章 3 帧视觉去重：单击一镜到底全屏放大预览，长按直达该帧精确时间戳；
 *  - Swiper 自定义跟手景深翻页动效（一镜到底翻页感），彻底去除 01/02/03 角标与双重引号。
 */
@Entry
@Component
struct StoryModePage {
  @State metaId: number = 0;
  @State title: string = '';
  @State storyTitle: string = '';
  @State number: string = '';
  @State fallbackImg: string = '';
  @State dom: string = Theme.ACCENT;
  @State sec: string = Theme.ACCENT2;
  @State bg: string = Theme.BG;
  @State glow: string = Theme.ACCENT_INK;
  @State onDom: string = Theme.ON_ACCENT;

  @State style: string = 'ultimate';
  @State availableStyles: string[] = [];
  @State epigraph: string = '';
  @State wordCount: number = 0;
  @State showStyleMenu: boolean = false;
  @State showMoreMenu: boolean = false;
  @State showExportMenu: boolean = false;
  @State showTocMenu: boolean = false;
  @State exporting: boolean = false;
  @State novelized: boolean = false;
  @State allPages: StoryPage[] = [];
  @State pages: StoryPage[] = [];
  @State plotOnly: boolean = false;
  @State curIdx: number = 0;
  @State loading: boolean = true;
  @State confirmRegen: boolean = false;

  // 帧长按反馈态
  @State pressingKey: string = '';
  @State jumpToastText: string = '';

  // 一镜到底大图预览态
  @State lightboxOpen: boolean = false;
  @State lightboxUrls: string[] = [];
  @State lightboxTimes: number[] = [];
  @State lightboxIdx: number = 0;
  @State lightboxAnim: number = 0;
  @State lightboxZoom: number = 1;

  @StorageProp('amaneTopInset') topInset: number = 30;
  private swiperCtrl: SwiperController = new SwiperController();
  private bookScroller: Scroller = new Scroller();
  private lightboxSwiperCtrl: SwiperController = new SwiperController();
  private regenTimer: number = -1;
  private jumpTimer: number = -1;

  aboutToDisappear(): void {
    if (this.regenTimer >= 0) {
      clearTimeout(this.regenTimer);
      this.regenTimer = -1;
    }
    if (this.jumpTimer >= 0) {
      clearTimeout(this.jumpTimer);
      this.jumpTimer = -1;
    }
  }

  pageTransition(): void {
    PageTransitionEnter({ type: RouteType.None, duration: 280, curve: Curve.FastOutSlowIn })
      .opacity(0)
      .scale({ x: 0.94, y: 0.94 })
      .translate({ y: 26 });
    PageTransitionExit({ type: RouteType.None, duration: 220, curve: Curve.FastOutSlowIn })
      .opacity(0)
      .scale({ x: 0.96, y: 0.96 })
      .translate({ y: 20 });
  }

  onBackPress(): boolean {
    if (this.lightboxOpen) {
      this.closeLightbox();
      return true;
    }
    if (this.showTocMenu) {
      this.showTocMenu = false;
      return true;
    }
    if (this.showMoreMenu) {
      this.showMoreMenu = false;
      return true;
    }
    if (this.showExportMenu) {
      this.showExportMenu = false;
      return true;
    }
    if (this.showStyleMenu) {
      this.showStyleMenu = false;
      return true;
    }
    return false;
  }

  private onTapRegen(): void {
    if (this.loading) {
      return;
    }
    this.showStyleMenu = false;
    if (!this.confirmRegen) {
      this.confirmRegen = true;
      if (this.regenTimer >= 0) {
        clearTimeout(this.regenTimer);
      }
      this.regenTimer = setTimeout(() => {
        this.confirmRegen = false;
        this.regenTimer = -1;
      }, 3500);
      return;
    }
    if (this.regenTimer >= 0) {
      clearTimeout(this.regenTimer);
      this.regenTimer = -1;
    }
    this.confirmRegen = false;
    this.load(true);
  }

  aboutToAppear(): void {
    setPageFullScreen(getContext(this), true);
    const p = router.getParams() as StoryModeParams;
    if (p !== undefined && p !== null) {
      this.metaId = Number(p.metaId || 0);
      this.title = p.title || '';
      this.number = p.number || '';
      this.fallbackImg = (p.fanart && p.fanart.length > 0) ? p.fanart : (p.poster || '');
      const pal: MediaPalette | undefined = p.palette;
      if (pal !== undefined && pal.dominant.length === 7) {
        this.dom = pal.dominant;
        this.sec = pal.secondary.length === 7 ? pal.secondary : ArtColor.second(pal.dominant);
        this.bg = pal.muted_bg.length === 7 ? pal.muted_bg : ArtColor.mutedBg(pal.dominant);
        this.glow = pal.glow.length === 7 ? pal.glow : ArtColor.glowOf(pal.dominant);
        this.onDom = (pal.on_dominant && pal.on_dominant.length === 7)
          ? pal.on_dominant : ArtColor.contrastOn(pal.dominant);
      }
    }
    const savedStyle: string = Store.I.prefString(PREF_STORY_STYLE, 'ultimate');
    this.style = savedStyle.length > 0 ? savedStyle : 'ultimate';
    // 首次进入优先命中已编排好的缓存版本，避免切页反复重新生成
    this.load(false, true);
  }

  private stripLeadingCode(rawTitle: string): string {
    let s: string = rawTitle.trim();
    const num: string = this.number.trim();
    if (num.length > 0 && s.toUpperCase().startsWith(num.toUpperCase())) {
      s = s.substring(num.length).replace(/^[\s\-·:：/|]+/, '').trim();
    }
    return s;
  }

  private displayStoryTitle(): string {
    if (this.storyTitle.trim().length > 0) {
      return this.storyTitle.trim();
    }
    const stripped: string = this.stripLeadingCode(this.title);
    if (stripped.length > 0) {
      return stripped;
    }
    return '视觉小说';
  }

  private cleanQuote(raw: string): string {
    let s: string = (raw || '').trim();
    if (s.length === 0) {
      return '';
    }
    // 防止多句对白换行拼接成大段：只取首句点睛台词
    const lines: string[] = s.split(/[\r\n|]+/);
    if (lines.length > 1) {
      let picked: string = '';
      for (let i = 0; i < lines.length; i++) {
        const ln: string = lines[i].trim();
        if (ln.length >= 5 && ln.length <= 34) {
          picked = ln;
          break;
        }
      }
      s = picked.length > 0 ? picked : lines[0].trim();
    }
    const openChars: string = '「『“"\'‘《【';
    const closeChars: string = '」』”"\'’》】';
    let guard: number = 0;
    while (s.length > 0 && guard < 8) {
      guard += 1;
      let changed: boolean = false;
      if (s.length > 0 && openChars.indexOf(s.charAt(0)) >= 0) {
        s = s.substring(1).trim();
        changed = true;
      }
      if (s.length > 0 && closeChars.indexOf(s.charAt(s.length - 1)) >= 0) {
        s = s.substring(0, s.length - 1).trim();
        changed = true;
      }
      if (!changed) {
        break;
      }
    }
    if (s.length > 42) {
      s = s.substring(0, 42).trim();
    }
    return s;
  }

  private styleLabelOf(id: string): string {
    for (let i = 0; i < STORY_STYLE_OPTIONS.length; i++) {
      if (STORY_STYLE_OPTIONS[i].id === id) {
        return STORY_STYLE_OPTIONS[i].label;
      }
    }
    return '轻小说';
  }

  private shortStyleLabelOf(id: string): string {
    if (id === 'ultimate') {
      return '完整小说';
    }
    if (id === 'diary_female' || id === 'diary') {
      return '女主视角';
    }
    if (id === 'diary_male') {
      return '男主视角';
    }
    if (id === 'noir') {
      return '速览';
    }
    if (id === 'erotica') {
      return '官能';
    }
    return '轻小说';
  }

  private hasCachedStyle(id: string): boolean {
    return this.availableStyles.indexOf(id) >= 0;
  }

  private isBookMode(): boolean {
    return this.style === 'ultimate';
  }

  private povLabelOf(pov?: string): string {
    if (pov === 'female') {
      return '女主视角';
    }
    if (pov === 'male') {
      return '男主视角';
    }
    return '';
  }

  private totalWordCount(): number {
    if (this.wordCount > 0) {
      return this.wordCount;
    }
    let total: number = 0;
    for (let i = 0; i < this.pages.length; i++) {
      total += (this.pages[i].narration || '').replace(/\s+/g, '').length;
    }
    return total;
  }

  private jumpToChapter(i: number): void {
    const safeIdx: number = Math.max(0, Math.min(i, this.pages.length - 1));
    this.curIdx = safeIdx;
    this.showTocMenu = false;
    if (this.isBookMode()) {
      this.bookScroller.scrollToIndex(safeIdx + 1, true);
    } else {
      this.swiperCtrl.changeIndex(safeIdx, true);
    }
  }

  private isFirstPersonStyle(): boolean {
    return this.style === 'diary' || this.style === 'diary_female' || this.style === 'diary_male';
  }

  private buildExportFileName(fmt: string): string {
    const raw: string = this.number.length > 0
      ? `${this.number}_${this.displayStoryTitle()}_${this.styleLabelOf(this.style)}`
      : `${this.displayStoryTitle()}_${this.styleLabelOf(this.style)}`;
    const safe: string = raw.replace(/[\\/:*?"<>|\r\n\s]+/g, '_').replace(/^_+|_+$/g, '').substring(0, 48);
    const base: string = safe.length > 0 ? safe : `amane_story_${this.metaId}`;
    return `${base}.${fmt}`;
  }

  private async runExport(fmt: string, mode: string): Promise<void> {
    if (this.exporting || this.metaId <= 0 || this.allPages.length === 0) {
      return;
    }
    this.exporting = true;
    this.showExportMenu = false;
    try {
      const buf: ArrayBuffer = await exportStoryFile(this.metaId, this.style, fmt, this.plotOnly);
      const fileName: string = this.buildExportFileName(fmt);
      const ctx = getContext(this) as common.UIAbilityContext;
      if (mode === 'share') {
        try {
          const dir: string = `${ctx.filesDir}/export`;
          try {
            if (!fs.accessSync(dir)) {
              fs.mkdirSync(dir);
            }
          } catch (_mk) {}
          const fullPath: string = `${dir}/${fileName}`;
          const f = fs.openSync(fullPath, fs.OpenMode.CREATE | fs.OpenMode.READ_WRITE | fs.OpenMode.TRUNC);
          fs.writeSync(f.fd, buf);
          fs.closeSync(f);
          const uri: string = fileUri.getUriFromPath(fullPath);
          const utdType: string = fmt === 'html'
            ? utd.UniformDataType.HTML
            : utd.UniformDataType.PLAIN_TEXT;
          const shareData = new systemShare.SharedData({
            utd: utdType,
            uri: uri,
            title: this.displayStoryTitle(),
            description: `${this.number.length > 0 ? this.number + ' · ' : ''}${this.styleLabelOf(this.style)} · 视觉小说`,
          });
          const controller = new systemShare.ShareController(shareData);
          await controller.show(ctx, {
            selectionMode: systemShare.SelectionMode.SINGLE,
            previewMode: systemShare.SharePreviewMode.DEFAULT,
          });
          this.exporting = false;
          return;
        } catch (_shareErr) {
          // 系统分享不可用时自动降级到文件管理器保存
        }
      }
      const docPicker = new picker.DocumentViewPicker(ctx);
      const opts = new picker.DocumentSaveOptions();
      opts.newFileNames = [fileName];
      opts.fileSuffixChoices = [`.${fmt}`];
      const uris: string[] = await docPicker.save(opts);
      if (uris && uris.length > 0) {
        const f = fs.openSync(uris[0], fs.OpenMode.READ_WRITE | fs.OpenMode.TRUNC);
        fs.writeSync(f.fd, buf);
        fs.closeSync(f);
        promptAction.showToast({ message: `已导出 ${fileName}`, duration: 2400 });
      }
    } catch (e) {
      promptAction.showToast({ message: `导出失败：${String(e)}`, duration: 2600 });
    }
    this.exporting = false;
  }

  /** 顶部进度分段按该章真实片长占比切分（避免机械平均分），同时设最小保底权重确保短章可见可点。 */
  private chapterWeight(pg: StoryPage, idx: number): number {
    const startMs: number = Math.max(0, pg.start_ms);
    let endMs: number = (pg.end_ms !== undefined && pg.end_ms > startMs) ? pg.end_ms : 0;
    if (endMs <= startMs) {
      if (idx + 1 < this.pages.length && this.pages[idx + 1].start_ms > startMs) {
        endMs = this.pages[idx + 1].start_ms;
      } else {
        endMs = startMs + 300000;
      }
    }
    const durSec: number = Math.max(30, Math.round((endMs - startMs) / 1000));
    return Math.max(45, Math.min(durSec, 3600));
  }

  private pageFrames(pg: StoryPage): string[] {
    if (Array.isArray(pg.frames) && pg.frames.length > 0) {
      return pg.frames.slice(0, 3);
    }
    const single: string = pg.thumb.length > 0 ? pg.thumb : this.fallbackImg;
    return single.length > 0 ? [single] : [];
  }

  private parseFrameMs(url: string, fallbackMs: number): number {
    const m = /[?&]t=(\d+)/.exec(url);
    if (m !== null && m.length >= 2) {
      const v: number = parseInt(m[1], 10);
      if (!isNaN(v) && v >= 0) {
        return v;
      }
    }
    return Math.max(0, fallbackMs);
  }

  private async load(regen: boolean, autoPreferCached: boolean = false): Promise<void> {
    if (this.metaId <= 0) {
      this.loading = false;
      return;
    }
    this.loading = true;
    try {
      const res: StoryScriptResp = await fetchStoryScript(this.metaId, this.style, regen, autoPreferCached);
      if (res.style && res.style.length > 0) {
        this.style = res.style;
      }
      if (Array.isArray(res.available_styles)) {
        this.availableStyles = res.available_styles;
      } else if (this.availableStyles.indexOf(this.style) < 0 && res.pages.length > 0) {
        this.availableStyles = this.availableStyles.concat([this.style]);
      }
      this.allPages = res.pages;
      this.storyTitle = (res.story_title || '').trim();
      this.epigraph = (res.epigraph || (res.pages.length > 0 ? (res.pages[0].epigraph || '') : '')).trim();
      this.wordCount = Number(res.word_count || 0);
      this.applyFilter();
      this.novelized = res.novelized === true;
      this.curIdx = 0;
    } catch (e) {
      this.allPages = [];
      this.pages = [];
      this.epigraph = '';
      this.wordCount = 0;
    }
    this.loading = false;
  }

  private applyFilter(): void {
    if (!this.plotOnly) {
      this.pages = this.allPages;
    } else {
      const onlyPlot: StoryPage[] = [];
      for (let i = 0; i < this.allPages.length; i++) {
        if (this.allPages[i].kind !== 'nsfw') {
          onlyPlot.push(this.allPages[i]);
        }
      }
      this.pages = onlyPlot.length > 0 ? onlyPlot : this.allPages;
    }
    this.curIdx = 0;
  }

  private fmtSceneNum(n: number): string {
    return n < 10 ? `0${n}` : `${n}`;
  }

  private selectStyle(nextStyle: string): void {
    this.showStyleMenu = false;
    this.showTocMenu = false;
    if (nextStyle === this.style) {
      return;
    }
    this.style = nextStyle;
    Store.I.prefSetString(PREF_STORY_STYLE, nextStyle);
    this.load(false, false);
  }

  private openLightbox(pg: StoryPage, frameIdx: number): void {
    const urls: string[] = this.pageFrames(pg);
    if (urls.length === 0) {
      return;
    }
    const times: number[] = [];
    for (let i = 0; i < urls.length; i++) {
      times.push(this.parseFrameMs(urls[i], pg.start_ms));
    }
    this.showStyleMenu = false;
    this.lightboxUrls = urls;
    this.lightboxTimes = times;
    this.lightboxIdx = Math.max(0, Math.min(frameIdx, urls.length - 1));
    this.lightboxZoom = 1;
    this.lightboxAnim = 0;
    this.lightboxOpen = true;
    animateTo({ curve: curves.springMotion(0.36, 0.88) }, () => {
      this.lightboxAnim = 1;
    });
  }

  private closeLightbox(): void {
    animateTo({ duration: 220, curve: Curve.EaseOut, onFinish: () => {
      this.lightboxOpen = false;
      this.lightboxZoom = 1;
    } }, () => {
      this.lightboxAnim = 0;
    });
  }

  private triggerFrameJump(frameKey: string, frameMs: number): void {
    this.pressingKey = frameKey;
    this.jumpToastText = `直达 ${formatMs(frameMs)}`;
    if (this.jumpTimer >= 0) {
      clearTimeout(this.jumpTimer);
    }
    this.jumpTimer = setTimeout(() => {
      this.pressingKey = '';
      this.jumpToastText = '';
      this.jumpTimer = -1;
      this.enterFilm(Math.floor(frameMs / 1000));
    }, 240);
  }

  private enterFilm(startSec: number): void {
    const dp: DetailParams = {
      id: this.metaId,
      autoplay: true,
      position: Math.max(0, startSec)
    };
    router.replaceUrl({ url: 'pages/DetailPage', params: dp });
  }

  private narrationLines(nar: string): string[] {
    const raw: string[] = (nar || '').split('\n');
    const out: string[] = [];
    for (let i = 0; i < raw.length; i++) {
      const s: string = raw[i].trim();
      if (s.length > 0) {
        out.push(s);
      }
    }
    return out.length > 0 ? out : [nar];
  }

  build() {
    Stack({ alignContent: Alignment.TopStart }) {
      Column()
        .width('100%')
        .height('100%')
        .linearGradient({
          angle: 165,
          colors: [[this.bg, 0.0], ['#0B0B0F', 0.66], ['#07070A', 1.0]]
        })

      GlowOrb({ color: this.dom, diameter: 340, alpha: 0.24, breath: true, period: 3600 })
        .position({ x: -70, y: 60 })
      GlowOrb({ color: this.sec, diameter: 280, alpha: 0.16, breath: true, period: 4200 })
        .position({ x: '45%', y: '56%' })

      if (this.loading) {
        Column({ space: 10 }) {
          LoadingProgress().width(32).height(32).color(this.dom)
          Text(this.isBookMode() ? '正在策划并撰写完整插画小说…' : `正在准备${this.styleLabelOf(this.style)}版视觉小说…`)
            .fontSize(12.5)
            .fontWeight(FontWeight.Medium)
            .fontColor('#D9FFFFFF')
          Text(this.isBookMode()
            ? '先构建人物与伏笔蓝图，再多段并行成章，完成后永久缓存秒开'
            : '首次编排采用多段并行提速，完成后永久缓存秒开')
            .fontSize(10.5)
            .fontColor('#7AFFFFFF')
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.Center)
      } else if (this.pages.length === 0) {
        Column({ space: 12 }) {
          Text('暂无可用的视觉小说章节')
            .fontSize(14)
            .fontColor(Theme.TEXT_DIM)
          Text('返回')
            .fontSize(13)
            .fontColor(this.glow)
            .padding({ left: 16, right: 16, top: 8, bottom: 8 })
            .backgroundColor('#21FFFFFF')
            .borderRadius(16)
            .onClick(() => {
              router.back();
            })
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.Center)
      } else if (this.isBookMode()) {
        // 第一性原理「完整小说」沉浸式连载插画阅读器（上下连读，告别局促 5 行字幕框与机械标签）
        List({ scroller: this.bookScroller }) {
          // 卷首扉页
          ListItem() {
            Column({ space: 14 }) {
              Column().width('100%').height(this.topInset + 64)

              Column({ space: 14 }) {
                if (this.fallbackImg.length > 0) {
                  Stack({ alignContent: Alignment.BottomStart }) {
                    Image(Store.I.img(this.fallbackImg))
                      .width('100%')
                      .aspectRatio(16 / 9)
                      .objectFit(ImageFit.Cover)
                      .borderRadius(16)
                      .backgroundColor('#18FFFFFF')
                    Column()
                      .width('100%')
                      .height('58%')
                      .borderRadius({ bottomLeft: 16, bottomRight: 16 })
                      .linearGradient({
                        angle: 180,
                        colors: [['#000B0B10', 0.0], ['#CC0B0B10', 1.0]]
                      })
                    Row({ space: 8 }) {
                      Text('完整插画小说')
                        .fontSize(10)
                        .fontWeight(FontWeight.Bold)
                        .letterSpacing(1.2)
                        .fontColor(this.glow)
                        .padding({ left: 8, right: 8, top: 3, bottom: 3 })
                        .backgroundColor('#70101018')
                        .border({ width: 0.6, color: Theme.alphaOf(this.glow, 0.45) })
                        .borderRadius(8)
                      if (this.number.length > 0) {
                        Text(this.number)
                          .fontSize(10.5)
                          .fontColor('#CCFFFFFF')
                          .fontFeature('"tnum" 1')
                      }
                    }
                    .margin({ left: 14, bottom: 12 })
                  }
                  .width('100%')
                }

                Text(this.displayStoryTitle())
                  .fontSize(23)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#F7F3EB')
                  .lineHeight(32)
                  .width('100%')

                Row({ space: 10 }) {
                  Text(`共 ${this.pages.length} 章 · 约 ${this.totalWordCount()} 字`)
                    .fontSize(11.5)
                    .fontColor('#A8A298')
                    .fontFeature('"tnum" 1')
                  Blank()
                  Row({ space: 4 }) {
                    SymbolGlyph($r('sys.symbol.list_bullet'))
                      .fontSize(11.5)
                      .fontColor([this.glow])
                    Text('章节目录')
                      .fontSize(11.5)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.glow)
                  }
                  .padding({ left: 10, right: 10, top: 5, bottom: 5 })
                  .backgroundColor(Theme.alphaOf(this.dom, 0.18))
                  .border({ width: 0.6, color: Theme.alphaOf(this.glow, 0.35) })
                  .borderRadius(12)
                  .onClick(() => {
                    this.showStyleMenu = false;
                    this.showMoreMenu = false;
                    this.showTocMenu = true;
                  })
                }
                .width('100%')
                .alignItems(VerticalAlign.Center)

                if (this.epigraph.length > 0) {
                  Row({ space: 10 }) {
                    Column()
                      .width(2.5)
                      .height(34)
                      .borderRadius(2)
                      .backgroundColor(Theme.alphaOf(this.glow, 0.72))
                    Text(this.epigraph)
                      .fontSize(13.5)
                      .fontStyle(FontStyle.Italic)
                      .fontColor('#D8D1C5')
                      .lineHeight(22)
                      .layoutWeight(1)
                  }
                  .width('100%')
                  .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                  .backgroundColor('#14FFFFFF')
                  .borderRadius(12)
                }

                Column()
                  .width('100%')
                  .height(0.75)
                  .backgroundColor('#22FFFFFF')
                  .margin({ top: 6 })
              }
              .width('100%')
              .padding({ left: 20, right: 20, bottom: 8 })
            }
            .width('100%')
          }

          // 完整章节正文流
          ForEach(this.pages, (pg: StoryPage, index: number) => {
            ListItem() {
              Column({ space: 14 }) {
                // 章眉：章序 + 时间 + 有机视角微标（仅第一人称章节轻声标注）
                Row({ space: 8 }) {
                  Text(`第 ${this.fmtSceneNum(index + 1)} 章`)
                    .fontSize(11)
                    .fontWeight(FontWeight.Bold)
                    .letterSpacing(1.0)
                    .fontColor(this.glow)
                    .fontFeature('"tnum" 1')
                  Text(formatMs(pg.start_ms))
                    .fontSize(10.5)
                    .fontColor('#8C877E')
                    .fontFeature('"tnum" 1')
                  if (this.povLabelOf(pg.pov).length > 0) {
                    Text(this.povLabelOf(pg.pov))
                      .fontSize(10)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(pg.pov === 'female' ? '#FFF4B2CF' : '#FFA6D4FF')
                      .padding({ left: 7, right: 7, top: 2, bottom: 2 })
                      .backgroundColor(pg.pov === 'female' ? '#29FF5E99' : '#2648A8FF')
                      .borderRadius(7)
                  }
                  if (pg.kind === 'nsfw') {
                    Text('高潮')
                      .fontSize(9.5)
                      .fontColor('#FFD1E3')
                      .padding({ left: 6, right: 6, top: 2, bottom: 2 })
                      .backgroundColor('#33FF4F8B')
                      .borderRadius(7)
                  }
                  Blank()
                }
                .width('100%')
                .alignItems(VerticalAlign.Center)

                // 文学章名
                Text(pg.title)
                  .fontSize(19.5)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#FAF6EE')
                  .lineHeight(27)
                  .width('100%')

                // 本章电影插画组（主插画 + 两幅辅帧：轻触放大/找类似，长按直达正片时间点）
                if (this.pageFrames(pg).length > 0) {
                  Column({ space: 7 }) {
                    Stack({ alignContent: Alignment.BottomStart }) {
                      Image(Store.I.img(this.pageFrames(pg)[0]))
                        .width('100%')
                        .aspectRatio(16 / 9)
                        .objectFit(ImageFit.Cover)
                        .borderRadius(12)
                        .backgroundColor('#18FFFFFF')
                        .border({
                          width: this.pressingKey === `bk-${pg.idx}-0` ? 1.5 : 0.6,
                          color: this.pressingKey === `bk-${pg.idx}-0` ? this.glow : '#24FFFFFF'
                        })
                      Row({ space: 4 }) {
                        SymbolGlyph($r('sys.symbol.play_fill'))
                          .fontSize(8.5)
                          .fontColor([this.glow])
                        Text(formatMs(this.parseFrameMs(this.pageFrames(pg)[0], pg.start_ms)))
                          .fontSize(9.5)
                          .fontColor('#E6FFFFFF')
                          .fontFeature('"tnum" 1')
                      }
                      .padding({ left: 7, right: 8, top: 3, bottom: 3 })
                      .backgroundColor('#7A0B0B12')
                      .borderRadius(8)
                      .margin({ left: 8, bottom: 8 })
                    }
                    .width('100%')
                    .onClick(() => {
                      this.openLightbox(pg, 0);
                    })
                    .gesture(
                      LongPressGesture({ repeat: false, duration: 420 })
                        .onAction(() => {
                          const u0: string = this.pageFrames(pg)[0];
                          this.triggerFrameJump(`bk-${pg.idx}-0`, this.parseFrameMs(u0, pg.start_ms));
                        })
                    )

                    if (this.pageFrames(pg).length > 1) {
                      Row({ space: 7 }) {
                        ForEach(this.pageFrames(pg).slice(1), (subUrl: string, subIdx: number) => {
                          Stack({ alignContent: Alignment.BottomStart }) {
                            Image(Store.I.img(subUrl))
                              .width('100%')
                              .height(88)
                              .objectFit(ImageFit.Cover)
                              .borderRadius(10)
                              .backgroundColor('#18FFFFFF')
                              .border({
                                width: this.pressingKey === `bk-${pg.idx}-${subIdx + 1}` ? 1.5 : 0.55,
                                color: this.pressingKey === `bk-${pg.idx}-${subIdx + 1}` ? this.glow : '#22FFFFFF'
                              })
                            Text(formatMs(this.parseFrameMs(subUrl, pg.start_ms)))
                              .fontSize(9)
                              .fontColor('#E6FFFFFF')
                              .fontFeature('"tnum" 1')
                              .padding({ left: 6, right: 6, top: 2, bottom: 2 })
                              .backgroundColor('#7A0B0B12')
                              .borderRadius(6)
                              .margin({ left: 6, bottom: 6 })
                          }
                          .layoutWeight(1)
                          .onClick(() => {
                            this.openLightbox(pg, subIdx + 1);
                          })
                          .gesture(
                            LongPressGesture({ repeat: false, duration: 420 })
                              .onAction(() => {
                                this.triggerFrameJump(`bk-${pg.idx}-${subIdx + 1}`, this.parseFrameMs(subUrl, pg.start_ms));
                              })
                          )
                        }, (subUrl: string, subIdx: number) => `bksub-${pg.idx}-${subIdx}-${subUrl}`)
                      }
                      .width('100%')
                    }
                  }
                  .width('100%')
                }

                // 完整小说自然段落排版（暖象牙字色 + 舒展行距 + 零机械前缀）
                Column({ space: 14 }) {
                  ForEach(this.narrationLines(pg.narration), (para: string, pi: number) => {
                    Text(para)
                      .fontSize(15.5)
                      .fontColor('#ECE7DF')
                      .lineHeight(28.5)
                      .letterSpacing(0.4)
                      .width('100%')
                  }, (para: string, pi: number) => `bkp-${pg.idx}-${pi}`)
                }
                .width('100%')
                .margin({ top: 2 })

                // 章末点睛原声台词
                if (this.cleanQuote(pg.quote).length > 0) {
                  Row({ space: 10 }) {
                    Column()
                      .width(2.5)
                      .height(26)
                      .borderRadius(2)
                      .backgroundColor(pg.kind === 'nsfw' ? '#FFFF6A9E' : this.dom)
                    Text(`「${this.cleanQuote(pg.quote)}」`)
                      .fontSize(13.5)
                      .fontStyle(FontStyle.Italic)
                      .fontColor('#F5EFE6')
                      .lineHeight(21)
                      .layoutWeight(1)
                  }
                  .width('100%')
                  .padding({ left: 12, right: 12, top: 9, bottom: 9 })
                  .backgroundColor(pg.kind === 'nsfw' ? '#1EFF4F8B' : '#12FFFFFF')
                  .borderRadius(10)
                }

                // 章节留白分隔符
                if (index < this.pages.length - 1) {
                  Text('·   ·   ·')
                    .fontSize(14)
                    .fontColor('#55FFFFFF')
                    .width('100%')
                    .textAlign(TextAlign.Center)
                    .padding({ top: 10, bottom: 4 })
                }
              }
              .width('100%')
              .padding({ left: 20, right: 20, top: 16, bottom: 18 })
            }
          }, (pg: StoryPage) => `bk-${this.metaId}-${pg.idx}-${pg.title}`)

          // 书末收束 + 进入正片
          ListItem() {
            Column({ space: 16 }) {
              Text('— 全 篇 终 —')
                .fontSize(12)
                .letterSpacing(2.5)
                .fontColor('#80FFFFFF')
              Text('轻触任意插画可放大或找类似 · 长按直达影片对应时间点')
                .fontSize(10.5)
                .fontColor('#66FFFFFF')
              Button() {
                Row({ space: 6 }) {
                  SymbolGlyph($r('sys.symbol.play_fill'))
                    .fontSize(14)
                    .fontColor([this.onDom])
                  Text('进入正片')
                    .fontSize(14.5)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(this.onDom)
                }
              }
              .width('100%')
              .height(46)
              .backgroundColor(Color.Transparent)
              .linearGradient({ angle: 120, colors: [[this.dom, 0.0], [this.sec, 1.0]] })
              .borderRadius(23)
              .shadow({ radius: 22, color: Theme.alphaOf(this.dom, 0.45), offsetY: 6 })
              .onClick(() => {
                this.enterFilm(0);
              })
            }
            .width('100%')
            .padding({ left: 20, right: 20, top: 16, bottom: 52 })
            .alignItems(HorizontalAlign.Center)
          }
        }
        .width('100%')
        .height('100%')
        .scrollBar(BarState.Off)
        .edgeEffect(EdgeEffect.Spring)
        .onScrollIndex((firstIndex: number) => {
          const chIdx: number = firstIndex <= 0 ? 0 : Math.min(this.pages.length - 1, firstIndex - 1);
          if (chIdx !== this.curIdx) {
            this.curIdx = chIdx;
          }
        })
      } else {
        // 经典分幕文风：使用原生硬件加速线性翻页（彻底移除重叠 customContentTransition 与文字闪变，根除翻页残影）
        Swiper(this.swiperCtrl) {
          ForEach(this.pages, (pg: StoryPage, index: number) => {
            Column() {
              // 顶部栏安全留白
              Column()
                .width('100%')
                .height(this.topInset + 64)

              // 同章去重 3 帧电影分镜条：轻触一镜到底放大，长按直达该帧时间戳
              Column({ space: 6 }) {
                ForEach(this.pageFrames(pg), (fUrl: string, fIdx: number) => {
                  Stack({ alignContent: Alignment.BottomStart }) {
                    Image(Store.I.img(fUrl))
                      .width('100%')
                      .height('100%')
                      .objectFit(ImageFit.Cover)
                      .borderRadius(12)
                      .backgroundColor('#18FFFFFF')
                      .shadow({
                        radius: this.pressingKey === `${pg.idx}-${fIdx}` ? 22 : 14,
                        color: Theme.alphaOf(this.dom, this.pressingKey === `${pg.idx}-${fIdx}` ? 0.58 : 0.24),
                        offsetY: 4
                      })
                      .border({
                        width: this.pressingKey === `${pg.idx}-${fIdx}` ? 1.5 : 0.65,
                        color: this.pressingKey === `${pg.idx}-${fIdx}`
                          ? this.glow
                          : Theme.alphaOf(this.glow, 0.28)
                      })

                    // 极轻底部暗角 + 该帧精确时间点微标
                    Row({ space: 4 }) {
                      SymbolGlyph($r('sys.symbol.play_fill'))
                        .fontSize(8.5)
                        .fontColor([this.glow])
                      Text(formatMs(this.parseFrameMs(fUrl, pg.start_ms)))
                        .fontSize(9.5)
                        .fontWeight(FontWeight.Medium)
                        .fontColor('#E6FFFFFF')
                        .fontFeature('"tnum" 1')
                    }
                    .padding({ left: 7, right: 8, top: 3, bottom: 3 })
                    .backgroundColor('#780B0B12')
                    .borderRadius(8)
                    .margin({ left: 8, bottom: 7 })
                  }
                  .width('100%')
                  .layoutWeight(1)
                  .scale({
                    x: this.pressingKey === `${pg.idx}-${fIdx}` ? 0.965 : 1,
                    y: this.pressingKey === `${pg.idx}-${fIdx}` ? 0.965 : 1
                  })
                  .animation({ curve: curves.springMotion(0.32, 0.85) })
                  .onClick(() => {
                    this.openLightbox(pg, fIdx);
                  })
                  .gesture(
                    LongPressGesture({ repeat: false, duration: 420 })
                      .onAction(() => {
                        this.triggerFrameJump(`${pg.idx}-${fIdx}`, this.parseFrameMs(fUrl, pg.start_ms));
                      })
                  )
                }, (fUrl: string, fIdx: number) => `fr-${pg.idx}-${fIdx}-${fUrl}`)
              }
              .width('100%')
              .layoutWeight(1)
              .padding({ left: 14, right: 14, top: 4, bottom: 10 })

              // 两段式暗色叙事框（使用高不透明度纯色暗底，杜绝翻页期双层背景模糊叠加残影）
              Column({ space: 10 }) {
                Row({ space: 8 }) {
                  Text(`SCENE ${this.fmtSceneNum(index + 1)} / ${this.fmtSceneNum(this.pages.length)}`)
                    .fontSize(10)
                    .fontWeight(FontWeight.Medium)
                    .letterSpacing(0.8)
                    .fontColor(this.glow)
                    .padding({ left: 8, right: 8, top: 3, bottom: 3 })
                    .backgroundColor(Theme.alphaOf(this.dom, 0.22))
                    .borderRadius(9)
                  if (pg.kind === 'nsfw') {
                    Text('高潮')
                      .fontSize(9.5)
                      .fontColor('#FFD1E3')
                      .padding({ left: 6, right: 6, top: 2.5, bottom: 2.5 })
                      .backgroundColor('#38FF4F8B')
                      .borderRadius(7)
                  } else if (pg.spoiler === true) {
                    Text('终章')
                      .fontSize(9.5)
                      .fontColor(Theme.GOLD)
                      .padding({ left: 6, right: 6, top: 2.5, bottom: 2.5 })
                      .backgroundColor('#29FFD06B')
                      .borderRadius(7)
                  }
                  Text(pg.context)
                    .fontSize(11)
                    .fontColor('#99FFFFFF')
                    .fontFeature('"tnum" 1')
                    .layoutWeight(1)
                    .maxLines(1)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })
                }
                .width('100%')
                .alignItems(VerticalAlign.Center)

                // 段 1：随文风差异化排版的叙事段落
                Scroll() {
                  if (this.style === 'noir') {
                    Column({ space: 6 }) {
                      ForEach(this.narrationLines(pg.narration), (ln: string, li: number) => {
                        Text(ln)
                          .fontSize(14)
                          .fontColor('#EDFFFFFF')
                          .lineHeight(23)
                          .letterSpacing(0.6)
                          .width('100%')
                      }, (ln: string, li: number) => `noir-${pg.idx}-${li}`)
                    }
                    .width('100%')
                  } else {
                    Text(pg.narration)
                      .fontSize(14)
                      .fontColor(this.style === 'erotica'
                        ? '#FFFFEDF2'
                        : (this.style === 'diary_male'
                          ? '#FFEAF2FF'
                          : (this.isFirstPersonStyle() ? '#FFF7ECE6' : '#F2FFFFFF')))
                      .fontStyle(this.isFirstPersonStyle() ? FontStyle.Italic : FontStyle.Normal)
                      .lineHeight(23)
                      .letterSpacing(this.style === 'erotica' ? 0.3 : (this.isFirstPersonStyle() ? 0.35 : 0.2))
                      .width('100%')
                  }
                }
                .width('100%')
                .constraintSize({ maxHeight: 142 })
                .scrollBar(BarState.Off)

                // 段 2：点睛原声台词（严格剥离嵌套引号，绝不出现双重引号）
                if (this.cleanQuote(pg.quote).length > 0) {
                  Row({ space: 10 }) {
                    Column()
                      .width(3)
                      .height(34)
                      .borderRadius(2)
                      .backgroundColor(this.style === 'erotica'
                        ? '#FFFF5E99'
                        : (this.style === 'diary_male'
                          ? '#8EC5FF'
                          : (this.isFirstPersonStyle() ? '#F3B89A' : this.dom)))
                    Text(`「${this.cleanQuote(pg.quote)}」`)
                      .fontSize(14)
                      .fontWeight(FontWeight.Medium)
                      .fontColor('#FFFFFF')
                      .lineHeight(21)
                      .layoutWeight(1)
                  }
                  .width('100%')
                  .padding({ left: 10, right: 10, top: 8, bottom: 8 })
                  .backgroundColor(this.style === 'erotica' ? '#24FF4F8B' : Theme.alphaOf(this.dom, 0.12))
                  .borderRadius(10)
                }

                if (index === this.pages.length - 1) {
                  Column({ space: 10 }) {
                    Button() {
                      Row({ space: 6 }) {
                        SymbolGlyph($r('sys.symbol.play_fill'))
                          .fontSize(14)
                          .fontColor([this.onDom])
                        Text('进入正片')
                          .fontSize(14)
                          .fontWeight(FontWeight.Bold)
                          .fontColor(this.onDom)
                      }
                    }
                    .width('100%')
                    .height(44)
                    .backgroundColor(Color.Transparent)
                    .linearGradient({ angle: 120, colors: [[this.dom, 0.0], [this.sec, 1.0]] })
                    .borderRadius(22)
                    .shadow({ radius: 22, color: Theme.alphaOf(this.dom, 0.48), offsetY: 6 })
                    .onClick(() => {
                      this.enterFilm(0);
                    })
                  }
                  .width('100%')
                  .margin({ top: 4 })
                } else {
                  Row() {
                    Blank()
                    Text('点图放大 · 长按帧直达 · 左滑翻页')
                      .fontSize(10.5)
                      .fontColor('#85FFFFFF')
                  }
                  .width('100%')
                  .margin({ top: 2 })
                }
              }
              .width('100%')
              .padding({ left: 16, right: 16, top: 14, bottom: 20 })
              .backgroundColor(this.style === 'noir' ? '#F009090D' : '#EB101018')
              .borderRadius({ topLeft: 22, topRight: 22 })
              .border({ width: 0.75, color: Theme.alphaOf(this.glow, 0.28) })
            }
            .width('100%')
            .height('100%')
            .clip(true)
          }, (pg: StoryPage) => `sm-${this.metaId}-${this.style}-${pg.idx}-${(pg.frames && pg.frames.length > 0) ? pg.frames[0] : ''}`)
        }
        .width('100%')
        .height('100%')
        .loop(false)
        .indicator(false)
        .cachedCount(1)
        .itemSpace(0)
        .duration(260)
        .curve(Curve.FastOutSlowIn)
        .effectMode(EdgeEffect.Spring)
        .onChange((idx: number) => {
          this.curIdx = idx;
          this.showStyleMenu = false;
        })
      }

      // 顶部进度条 + 专属总结标题（番号绝不重复） + 文风与菜单胶囊
      Column({ space: 10 }) {
        if (this.pages.length > 0) {
          Row({ space: 3 }) {
            ForEach(this.pages, (pg: StoryPage, i: number) => {
              Column()
                .layoutWeight(this.chapterWeight(pg, i))
                .height(i === this.curIdx ? 3.5 : 2.5)
                .borderRadius(2)
                .backgroundColor(i <= this.curIdx ? this.dom : '#33FFFFFF')
                .onClick(() => {
                  this.jumpToChapter(i);
                })
            }, (pg: StoryPage, i: number) => `ind-${pg.idx}-${i}-${this.curIdx}`)
          }
          .width('100%')
          .padding({ left: 16, right: 16 })
          .alignItems(VerticalAlign.Center)
        }

        Row({ space: 8 }) {
          GlassBack({ scrim: true })
          Column({ space: 2 }) {
            Text(this.displayStoryTitle())
              .fontSize(14)
              .fontWeight(FontWeight.Bold)
              .fontColor('#F5FFFFFF')
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
            Text(this.isBookMode()
              ? `第 ${this.curIdx + 1}/${Math.max(1, this.pages.length)} 章${this.number.length > 0 ? ' · ' + this.number : ''} · 目录 ▾`
              : (this.number.length > 0
                ? `${this.number} · ${this.plotOnly ? `仅剧情 ${this.pages.length} 幕` : `${this.pages.length} 幕`}`
                : '视觉小说'))
              .fontSize(10.5)
              .fontColor('#A6FFFFFF')
              .fontFeature('"tnum" 1')
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)
          .onClick(() => {
            if (this.pages.length > 0) {
              this.showStyleMenu = false;
              this.showMoreMenu = false;
              this.showExportMenu = false;
              this.showTocMenu = !this.showTocMenu;
            }
          })

          // 统一高度 34vp / 圆角 17 / 同字号同字重同液态玻璃材质的右上双胶囊（文风 + 更多 ⋯）
          Row({ space: 5 }) {
            SymbolGlyph($r('sys.symbol.wand_and_stars'))
              .fontSize(12)
              .fontColor([this.glow])
            Text(this.shortStyleLabelOf(this.style))
              .fontSize(12)
              .fontWeight(FontWeight.Medium)
              .fontColor('#F5FFFFFF')
              .maxLines(1)
            SymbolGlyph($r('sys.symbol.chevron_down'))
              .fontSize(10)
              .fontColor(['#B3FFFFFF'])
          }
          .height(34)
          .padding({ left: 11, right: 10 })
          .justifyContent(FlexAlign.Center)
          .alignItems(VerticalAlign.Center)
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#59101018')
          .border({ width: 0.65, color: Theme.alphaOf(this.glow, 0.42) })
          .borderRadius(17)
          .shadow({ radius: 10, color: '#59000000', offsetY: 2 })
          .onClick(() => {
            this.showExportMenu = false;
            this.showMoreMenu = false;
            animateTo({ curve: curves.springMotion(0.32, 0.86) }, () => {
              this.showStyleMenu = !this.showStyleMenu;
            });
          })

          if (this.allPages.length > 0) {
            Row() {
              if (this.exporting) {
                LoadingProgress().width(14).height(14).color('#F5FFFFFF')
              } else {
                Text('⋯')
                  .fontSize(16)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#F5FFFFFF')
              }
            }
            .width(34)
            .height(34)
            .justifyContent(FlexAlign.Center)
            .alignItems(VerticalAlign.Center)
            .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
            .backgroundColor(this.showMoreMenu ? Theme.alphaOf(this.dom, 0.36) : '#59101018')
            .border({ width: 0.65, color: this.showMoreMenu ? this.glow : '#3DFFFFFF' })
            .borderRadius(17)
            .shadow({ radius: 10, color: '#59000000', offsetY: 2 })
            .onClick(() => {
              this.showStyleMenu = false;
              this.showExportMenu = false;
              animateTo({ curve: curves.springMotion(0.32, 0.86) }, () => {
                this.showMoreMenu = !this.showMoreMenu;
              });
            })
          }
        }
        .width('100%')
        .padding({ left: 14, right: 14 })
        .alignItems(VerticalAlign.Center)
      }
      .width('100%')
      .padding({ top: this.topInset + 8, bottom: this.isBookMode() ? 10 : 0 })
      .linearGradient(this.isBookMode() ? {
        angle: 180,
        colors: [['#E609090E', 0.0], ['#BF09090E', 0.72], ['#0009090E', 1.0]]
      } : {
        angle: 180,
        colors: [['#00000000', 0.0], ['#00000000', 1.0]]
      })

      // 章节快速跳转目录浮层
      if (this.showTocMenu && this.pages.length > 0) {
        Column()
          .width('100%')
          .height('100%')
          .backgroundColor('#55000000')
          .onClick(() => {
            this.showTocMenu = false;
          })

        Column({ space: 10 }) {
          Row() {
            Text(this.isBookMode() ? '小说章节目录' : '分幕目录')
              .fontSize(14)
              .fontWeight(FontWeight.Bold)
              .fontColor('#F5FFFFFF')
            Blank()
            Text(`共 ${this.pages.length} ${this.isBookMode() ? '章' : '幕'}`)
              .fontSize(11)
              .fontColor('#99FFFFFF')
              .fontFeature('"tnum" 1')
          }
          .width('100%')
          .padding({ left: 4, right: 4 })

          Scroll() {
            Column({ space: 6 }) {
              ForEach(this.pages, (pg: StoryPage, ti: number) => {
                Row({ space: 10 }) {
                  Text(this.fmtSceneNum(ti + 1))
                    .fontSize(11)
                    .fontWeight(FontWeight.Bold)
                    .fontColor(ti === this.curIdx ? this.glow : '#88FFFFFF')
                    .fontFeature('"tnum" 1')
                    .width(22)
                  Column({ space: 2 }) {
                    Text(pg.title)
                      .fontSize(13)
                      .fontWeight(ti === this.curIdx ? FontWeight.Bold : FontWeight.Medium)
                      .fontColor(ti === this.curIdx ? this.glow : '#F0FFFFFF')
                      .maxLines(1)
                      .textOverflow({ overflow: TextOverflow.Ellipsis })
                    Row({ space: 6 }) {
                      Text(formatMs(pg.start_ms))
                        .fontSize(10)
                        .fontColor('#80FFFFFF')
                        .fontFeature('"tnum" 1')
                      if (this.povLabelOf(pg.pov).length > 0) {
                        Text(this.povLabelOf(pg.pov))
                          .fontSize(9.5)
                          .fontColor(pg.pov === 'female' ? '#FFF4B2CF' : '#FFA6D4FF')
                      }
                      if (pg.kind === 'nsfw') {
                        Text('高潮')
                          .fontSize(9.5)
                          .fontColor('#FFFF8FB8')
                      }
                    }
                  }
                  .alignItems(HorizontalAlign.Start)
                  .layoutWeight(1)
                }
                .width('100%')
                .padding({ left: 10, right: 10, top: 8, bottom: 8 })
                .backgroundColor(ti === this.curIdx ? Theme.alphaOf(this.dom, 0.22) : '#12FFFFFF')
                .borderRadius(10)
                .onClick(() => {
                  this.jumpToChapter(ti);
                })
              }, (pg: StoryPage, ti: number) => `toc-${pg.idx}-${ti}-${this.curIdx}`)
            }
            .width('100%')
          }
          .width('100%')
          .constraintSize({ maxHeight: 360 })
          .scrollBar(BarState.Off)
        }
        .width(280)
        .padding(14)
        .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
        .backgroundColor('#EE101018')
        .borderRadius(18)
        .border({ width: 0.75, color: Theme.alphaOf(this.glow, 0.35) })
        .shadow({ radius: 24, color: '#99000000', offsetY: 10 })
        .position({ x: 14, y: this.topInset + 58 })
      }

      // 右上「更多 ⋯」统一液态玻璃菜单（仅剧情筛选 / 导出分享 / 重新生成）
      if (this.showMoreMenu) {
        Column()
          .width('100%')
          .height('100%')
          .backgroundColor('#33000000')
          .onClick(() => {
            this.showMoreMenu = false;
          })

        Column({ space: 6 }) {
          Row({ space: 10 }) {
            SymbolGlyph($r('sys.symbol.layer'))
              .fontSize(14)
              .fontColor([this.plotOnly ? this.glow : '#D9FFFFFF'])
            Column({ space: 2 }) {
              Text(this.plotOnly ? '切换为全部章节' : '仅看剧情章节')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F5FFFFFF')
              Text(this.plotOnly ? `当前已筛出 ${this.pages.length} 幕剧情` : `共 ${this.allPages.length} 幕，可隐藏高潮段`)
                .fontSize(10.5)
                .fontColor('#99FFFFFF')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)
            if (this.plotOnly) {
              SymbolGlyph($r('sys.symbol.checkmark'))
                .fontSize(13)
                .fontColor([this.glow])
            }
          }
          .width('100%')
          .padding({ left: 12, right: 12, top: 10, bottom: 10 })
          .backgroundColor(this.plotOnly ? Theme.alphaOf(this.dom, 0.22) : '#12FFFFFF')
          .borderRadius(12)
          .onClick(() => {
            this.showMoreMenu = false;
            this.plotOnly = !this.plotOnly;
            this.applyFilter();
          })

          Row({ space: 10 }) {
            SymbolGlyph($r('sys.symbol.doc_text'))
              .fontSize(14)
              .fontColor(['#D9FFFFFF'])
            Column({ space: 2 }) {
              Text('导出可分享文件')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F5FFFFFF')
              Text('离线图文 HTML / Markdown / TXT')
                .fontSize(10.5)
                .fontColor('#99FFFFFF')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)
            SymbolGlyph($r('sys.symbol.chevron_right'))
              .fontSize(12)
              .fontColor(['#80FFFFFF'])
          }
          .width('100%')
          .padding({ left: 12, right: 12, top: 10, bottom: 10 })
          .backgroundColor('#12FFFFFF')
          .borderRadius(12)
          .onClick(() => {
            this.showMoreMenu = false;
            if (!this.exporting) {
              animateTo({ curve: curves.springMotion(0.32, 0.86) }, () => {
                this.showExportMenu = true;
              });
            }
          })

          Row({ space: 10 }) {
            SymbolGlyph($r('sys.symbol.arrow_clockwise'))
              .fontSize(14)
              .fontColor([this.confirmRegen ? Theme.GOLD : '#D9FFFFFF'])
            Column({ space: 2 }) {
              Text(this.confirmRegen ? '再次点击确认重新生成' : '重新生成轻小说')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.confirmRegen ? Theme.GOLD : '#F5FFFFFF')
              Text('按当前文风重新改写全部章节')
                .fontSize(10.5)
                .fontColor('#99FFFFFF')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)
          }
          .width('100%')
          .padding({ left: 12, right: 12, top: 10, bottom: 10 })
          .backgroundColor(this.confirmRegen ? '#26FFD06B' : '#12FFFFFF')
          .borderRadius(12)
          .onClick(() => {
            if (this.confirmRegen) {
              this.showMoreMenu = false;
            }
            this.onTapRegen();
          })
        }
        .width(248)
        .padding(10)
        .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
        .backgroundColor('#EE12121A')
        .borderRadius(16)
        .border({ width: 0.75, color: Theme.alphaOf(this.glow, 0.35) })
        .shadow({ radius: 24, color: '#99000000', offsetY: 8 })
        .position({ x: '100%', y: this.topInset + 58 })
        .translate({ x: -262 })
      }

      // 4 风格切换浮层
      if (this.showStyleMenu) {
        Column()
          .width('100%')
          .height('100%')
          .backgroundColor('#33000000')
          .onClick(() => {
            this.showStyleMenu = false;
          })

        Column({ space: 6 }) {
          ForEach(STORY_STYLE_OPTIONS, (opt: StoryStyleOption) => {
            Row({ space: 10 }) {
              Column({ space: 2 }) {
                Row({ space: 5 }) {
                  Text(opt.label)
                    .fontSize(13)
                    .fontWeight(this.style === opt.id ? FontWeight.Bold : FontWeight.Medium)
                    .fontColor(this.style === opt.id ? this.glow : '#F0FFFFFF')
                  if (opt.id === 'ultimate') {
                    Text('推荐')
                      .fontSize(9)
                      .fontWeight(FontWeight.Bold)
                      .fontColor('#FFFFE39C')
                      .padding({ left: 5, right: 5, top: 1, bottom: 1 })
                      .backgroundColor('#38FFB84D')
                      .borderRadius(5)
                  }
                  if (this.hasCachedStyle(opt.id)) {
                    Text('已存')
                      .fontSize(9)
                      .fontColor('#FF9EF0B8')
                      .padding({ left: 5, right: 5, top: 1, bottom: 1 })
                      .backgroundColor('#2B3EE682')
                      .borderRadius(5)
                  }
                }
                .alignItems(VerticalAlign.Center)
                Text(opt.desc)
                  .fontSize(10.5)
                  .fontColor('#99FFFFFF')
              }
              .alignItems(HorizontalAlign.Start)
              .layoutWeight(1)

              if (this.style === opt.id) {
                SymbolGlyph($r('sys.symbol.checkmark'))
                  .fontSize(13)
                  .fontColor([this.glow])
              }
            }
            .width('100%')
            .padding({ left: 12, right: 12, top: 9, bottom: 9 })
            .backgroundColor(this.style === opt.id ? Theme.alphaOf(this.dom, 0.22) : '#12FFFFFF')
            .borderRadius(12)
            .border({
              width: 0.6,
              color: this.style === opt.id ? Theme.alphaOf(this.glow, 0.5) : '#18FFFFFF'
            })
            .onClick(() => {
              this.selectStyle(opt.id);
            })
          }, (opt: StoryStyleOption) => `${opt.id}-${this.hasCachedStyle(opt.id) ? 1 : 0}-${this.style === opt.id ? 1 : 0}`)
        }
        .width(244)
        .padding(10)
        .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
        .backgroundColor('#DE101018')
        .borderRadius(16)
        .border({ width: 0.75, color: Theme.alphaOf(this.glow, 0.35) })
        .shadow({ radius: 24, color: '#99000000', offsetY: 10 })
        .position({ x: '100%', y: this.topInset + 56 })
        .translate({ x: -258 })
      }

      // 导出可分享文件浮层（精美图文单文件 HTML / Markdown / 纯文本）
      if (this.showExportMenu) {
        Column()
          .width('100%')
          .height('100%')
          .backgroundColor('#44000000')
          .onClick(() => {
            this.showExportMenu = false;
          })

        Column({ space: 8 }) {
          Row() {
            Text('导出可分享视觉小说')
              .fontSize(13.5)
              .fontWeight(FontWeight.Bold)
              .fontColor('#F5FFFFFF')
            Blank()
            Text(this.plotOnly ? '仅剧情' : '全章节')
              .fontSize(10.5)
              .fontColor(this.glow)
          }
          .width('100%')
          .padding({ left: 4, right: 4, bottom: 2 })

          // 1. 图文网页 HTML（单文件内嵌剧照，推荐分享）
          Column({ space: 7 }) {
            Column({ space: 2 }) {
              Text('精美图文网页（.html · 推荐）')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F5FFFFFF')
              Text('离线单文件内嵌配图与日夜排版，浏览器/微信直接打开')
                .fontSize(10.5)
                .fontColor('#99FFFFFF')
            }
            .alignItems(HorizontalAlign.Start)
            .width('100%')
            Row({ space: 8 }) {
              Text('系统分享')
                .fontSize(11.5)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.onDom)
                .textAlign(TextAlign.Center)
                .layoutWeight(1)
                .padding({ top: 7, bottom: 7 })
                .backgroundColor(this.dom)
                .borderRadius(9)
                .onClick(() => {
                  this.runExport('html', 'share');
                })
              Text('保存到文件')
                .fontSize(11.5)
                .fontColor('#E6FFFFFF')
                .textAlign(TextAlign.Center)
                .layoutWeight(1)
                .padding({ top: 7, bottom: 7 })
                .backgroundColor('#22FFFFFF')
                .borderRadius(9)
                .onClick(() => {
                  this.runExport('html', 'save');
                })
            }
            .width('100%')
          }
          .width('100%')
          .padding(10)
          .backgroundColor('#16FFFFFF')
          .borderRadius(12)
          .border({ width: 0.6, color: Theme.alphaOf(this.glow, 0.35) })

          // 2. Markdown (.md)
          Row({ space: 8 }) {
            Column({ space: 2 }) {
              Text('Markdown（.md）')
                .fontSize(12.5)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F0FFFFFF')
              Text('结构化纯文排版')
                .fontSize(10)
                .fontColor('#88FFFFFF')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)
            Text('分享')
              .fontSize(11)
              .fontColor(this.glow)
              .padding({ left: 10, right: 10, top: 6, bottom: 6 })
              .backgroundColor(Theme.alphaOf(this.dom, 0.2))
              .borderRadius(8)
              .onClick(() => {
                this.runExport('md', 'share');
              })
            Text('保存')
              .fontSize(11)
              .fontColor('#D9FFFFFF')
              .padding({ left: 10, right: 10, top: 6, bottom: 6 })
              .backgroundColor('#1AFFFFFF')
              .borderRadius(8)
              .onClick(() => {
                this.runExport('md', 'save');
              })
          }
          .width('100%')
          .padding({ left: 10, right: 10, top: 9, bottom: 9 })
          .backgroundColor('#12FFFFFF')
          .borderRadius(12)

          // 3. 纯文本 (.txt)
          Row({ space: 8 }) {
            Column({ space: 2 }) {
              Text('纯文本（.txt）')
                .fontSize(12.5)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F0FFFFFF')
              Text('极轻量，任意阅读器通用')
                .fontSize(10)
                .fontColor('#88FFFFFF')
            }
            .alignItems(HorizontalAlign.Start)
            .layoutWeight(1)
            Text('分享')
              .fontSize(11)
              .fontColor(this.glow)
              .padding({ left: 10, right: 10, top: 6, bottom: 6 })
              .backgroundColor(Theme.alphaOf(this.dom, 0.2))
              .borderRadius(8)
              .onClick(() => {
                this.runExport('txt', 'share');
              })
            Text('保存')
              .fontSize(11)
              .fontColor('#D9FFFFFF')
              .padding({ left: 10, right: 10, top: 6, bottom: 6 })
              .backgroundColor('#1AFFFFFF')
              .borderRadius(8)
              .onClick(() => {
                this.runExport('txt', 'save');
              })
          }
          .width('100%')
          .padding({ left: 10, right: 10, top: 9, bottom: 9 })
          .backgroundColor('#12FFFFFF')
          .borderRadius(12)
        }
        .width(268)
        .padding(12)
        .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
        .backgroundColor('#E6101018')
        .borderRadius(16)
        .border({ width: 0.75, color: Theme.alphaOf(this.glow, 0.35) })
        .shadow({ radius: 24, color: '#99000000', offsetY: 10 })
        .position({ x: '100%', y: this.topInset + 56 })
        .translate({ x: -282 })
      }

      // 长按帧跳播浮标提示
      if (this.jumpToastText.length > 0) {
        Row({ space: 6 }) {
          SymbolGlyph($r('sys.symbol.play_fill'))
            .fontSize(12)
            .fontColor([this.onDom])
          Text(this.jumpToastText)
            .fontSize(12.5)
            .fontWeight(FontWeight.Bold)
            .fontColor(this.onDom)
            .fontFeature('"tnum" 1')
        }
        .padding({ left: 14, right: 14, top: 8, bottom: 8 })
        .backgroundColor(this.dom)
        .borderRadius(18)
        .shadow({ radius: 18, color: Theme.alphaOf(this.dom, 0.55), offsetY: 4 })
        .position({ x: '50%', y: '44%' })
        .translate({ x: '-50%' })
      }

      // 一镜到底全屏大图查看器（支持左右切换本章 3 帧、双击缩放、直达该帧播放）
      if (this.lightboxOpen) {
        Stack({ alignContent: Alignment.TopStart }) {
          Column()
            .width('100%')
            .height('100%')
            .backgroundColor('#EA050508')
            .opacity(this.lightboxAnim)
            .onClick(() => {
              this.closeLightbox();
            })

          Swiper(this.lightboxSwiperCtrl) {
            ForEach(this.lightboxUrls, (u: string, li: number) => {
              Column() {
                Image(Store.I.img(u))
                  .width('100%')
                  .height('74%')
                  .objectFit(ImageFit.Contain)
                  .scale({ x: this.lightboxZoom, y: this.lightboxZoom })
                  .animation({ curve: curves.springMotion(0.35, 0.88) })
                  .gesture(
                    GestureGroup(GestureMode.Exclusive,
                      TapGesture({ count: 2 })
                        .onAction(() => {
                          this.lightboxZoom = this.lightboxZoom > 1.2 ? 1 : 2.1;
                        }),
                      LongPressGesture({ repeat: false, duration: 420 })
                        .onAction(() => {
                          const tMs: number = li < this.lightboxTimes.length ? this.lightboxTimes[li] : 0;
                          this.closeLightbox();
                          this.enterFilm(Math.floor(tMs / 1000));
                        }),
                      TapGesture({ count: 1 })
                        .onAction(() => {
                          this.closeLightbox();
                        })
                    )
                  )
              }
              .width('100%')
              .height('100%')
              .justifyContent(FlexAlign.Center)
            }, (u: string, li: number) => `lb-${li}-${u}`)
          }
          .index(this.lightboxIdx)
          .width('100%')
          .height('100%')
          .loop(false)
          .indicator(false)
          .scale({ x: 0.88 + this.lightboxAnim * 0.12, y: 0.88 + this.lightboxAnim * 0.12 })
          .opacity(this.lightboxAnim)
          .onChange((idx: number) => {
            this.lightboxIdx = idx;
            this.lightboxZoom = 1;
          })

          // 顶栏关闭 + 页序指示
          Row() {
            Row({ space: 6 }) {
              SymbolGlyph($r('sys.symbol.xmark'))
                .fontSize(15)
                .fontColor(['#F2FFFFFF'])
            }
            .width(36)
            .height(36)
            .justifyContent(FlexAlign.Center)
            .backgroundColor('#6614141E')
            .borderRadius(18)
            .border({ width: 0.6, color: '#33FFFFFF' })
            .onClick(() => {
              this.closeLightbox();
            })

            Blank()

            if (this.lightboxUrls.length > 1) {
              Row({ space: 6 }) {
                ForEach(this.lightboxUrls, (_u: string, di: number) => {
                  Column()
                    .width(di === this.lightboxIdx ? 16 : 6)
                    .height(6)
                    .borderRadius(3)
                    .backgroundColor(di === this.lightboxIdx ? this.glow : '#55FFFFFF')
                }, (_u: string, di: number) => `lbd-${di}-${this.lightboxIdx}`)
              }
            }
          }
          .width('100%')
          .padding({ left: 16, right: 16, top: this.topInset + 10 })
          .opacity(this.lightboxAnim)

          // 底部直达此刻播放操作栏（放大态内提供「找类似」，零侵入阅读正文）
          Row({ space: 8 }) {
            Text('双击缩放 · 轻触收起')
              .fontSize(11)
              .fontColor('#8CFFFFFF')
            Blank()
            Row({ space: 5 }) {
              SymbolGlyph($r('sys.symbol.magnifyingglass'))
                .fontSize(12)
                .fontColor(['#F2FFFFFF'])
              Text('找类似')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F2FFFFFF')
            }
            .padding({ left: 12, right: 12, top: 8, bottom: 8 })
            .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
            .backgroundColor('#66121218')
            .border({ width: 0.6, color: '#33FFFFFF' })
            .borderRadius(18)
            .onClick(() => {
              const curUrl: string = this.lightboxIdx < this.lightboxUrls.length ? this.lightboxUrls[this.lightboxIdx] : '';
              if (curUrl.length > 0) {
                this.closeLightbox();
                router.pushUrl({
                  url: 'pages/VisualChannelsPage',
                  params: {
                    similarUrl: curUrl,
                    similarMid: this.metaId,
                    similarLabel: this.number
                  }
                });
              }
            })
            Row({ space: 6 }) {
              SymbolGlyph($r('sys.symbol.play_fill'))
                .fontSize(12)
                .fontColor([this.onDom])
              Text(`直达 ${formatMs(this.lightboxIdx < this.lightboxTimes.length ? this.lightboxTimes[this.lightboxIdx] : 0)}`)
                .fontSize(12)
                .fontWeight(FontWeight.Bold)
                .fontColor(this.onDom)
                .fontFeature('"tnum" 1')
            }
            .padding({ left: 14, right: 14, top: 8, bottom: 8 })
            .backgroundColor(this.dom)
            .borderRadius(18)
            .onClick(() => {
              const tMs: number = this.lightboxIdx < this.lightboxTimes.length ? this.lightboxTimes[this.lightboxIdx] : 0;
              this.closeLightbox();
              this.enterFilm(Math.floor(tMs / 1000));
            })
          }
          .width('100%')
          .padding({ left: 18, right: 18, bottom: 32 })
          .position({ x: 0, y: '100%' })
          .translate({ y: -74 })
          .opacity(this.lightboxAnim)
        }
        .width('100%')
        .height('100%')
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#0B0B0F')
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
  }
}
