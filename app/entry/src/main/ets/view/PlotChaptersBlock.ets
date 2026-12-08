import { router } from '@kit.ArkUI';
import { Theme } from '../common/Theme';
import { Store } from '../common/Store';
import { SectionHead } from './SectionHead';
import {
  ChaptersPayload, MediaChapter, PlotTagItem, PlotTagPageParams,
  emptyChapters, fetchChapters, formatMs, triggerChapterAnalyze
} from '../common/ChaptersApi';

/**
 * 详情页「剧情与章节」区（Phase 2a）：
 *  - 未拆解且已配置 LLM 时仅给一颗轻量的「拆解剧情」按钮，不抢版面；
 *  - 拆解完成后展示：2 句剧情摘要 + 3-4 个受控桥段标签 + 极细无字剧情密度条 + 横滑章节卡 + 可展开完整时间轴；
 *  - 剧透章节默认折起，点「查看剧透」才展开；点击任意章节从 start_ms 起播。
 */
@Component
export struct PlotChaptersBlock {
  @Prop @Watch('onMidChanged') metaId: number = 0;
  @Prop accentColor: string = Theme.ACCENT;
  @Prop glowColor: string = Theme.ACCENT_INK;
  onJump: (sec: number) => void = (sec: number) => {};
  onOpenStory: () => void = () => {};
  onReady: (hasChapters: boolean) => void = (hasChapters: boolean) => {};
  onHScrollTouch: () => void = () => {};

  @State data: ChaptersPayload = emptyChapters();
  @State busy: boolean = false;
  @State revealSpoiler: boolean = false;
  @State confirmRegen: boolean = false;
  private pollTimer: number = -1;
  private regenTimer: number = -1;

  aboutToAppear(): void {
    this.load();
  }

  aboutToDisappear(): void {
    this.stopPoll();
    if (this.regenTimer >= 0) {
      clearTimeout(this.regenTimer);
      this.regenTimer = -1;
    }
  }

  onMidChanged(): void {
    this.stopPoll();
    this.revealSpoiler = false;
    this.load();
  }

  private stopPoll(): void {
    if (this.pollTimer >= 0) {
      clearTimeout(this.pollTimer);
      this.pollTimer = -1;
    }
  }

  private async load(): Promise<void> {
    if (this.metaId <= 0) {
      return;
    }
    try {
      const res: ChaptersPayload = await fetchChapters(this.metaId);
      this.data = res;
      this.onReady(res.chapters.length > 0);
      if (res.status === 'analyzing') {
        this.busy = true;
        this.stopPoll();
        this.pollTimer = setTimeout(() => {
          this.load();
        }, 3000);
      } else {
        this.busy = false;
      }
    } catch (e) {
      this.busy = false;
    }
  }

  private async startAnalyze(force: boolean = false): Promise<void> {
    if (this.busy || this.metaId <= 0) {
      return;
    }
    this.confirmRegen = false;
    this.busy = true;
    try {
      await triggerChapterAnalyze(this.metaId, force || this.data.status === 'failed');
      this.stopPoll();
      this.pollTimer = setTimeout(() => {
        this.load();
      }, 2500);
    } catch (e) {
      this.busy = false;
    }
  }

  private onTapRegen(): void {
    if (this.busy) {
      return;
    }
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
    this.startAnalyze(true);
  }

  private totalMs(): number {
    let mx: number = 1;
    for (let i = 0; i < this.data.chapters.length; i++) {
      if (this.data.chapters[i].end_ms > mx) {
        mx = this.data.chapters[i].end_ms;
      }
    }
    return mx;
  }

  private visibleChapters(): MediaChapter[] {
    return this.data.chapters;
  }

  build() {
    if (this.data.chapters.length > 0) {
      Column({ space: 10 }) {
        Row({ space: 8 }) {
          SectionHead({ title: '剧情章节', count: `${this.data.chapters.length} 幕` })
          Blank()
          Text('视觉小说 ›')
            .fontSize(10.5)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.ON_ACCENT)
            .padding({ left: 9, right: 9, top: 3.5, bottom: 3.5 })
            .backgroundColor(this.accentColor)
            .borderRadius(10)
            .onClick(() => {
              this.onOpenStory();
            })
          if (this.data.llm_configured && !this.data.paused) {
            Text(this.busy ? '重拆中…' : (this.confirmRegen ? '确认重拆' : '重拆'))
              .fontSize(10)
              .fontWeight(this.confirmRegen ? FontWeight.Medium : FontWeight.Normal)
              .fontColor(this.confirmRegen ? Theme.ON_ACCENT : Theme.TEXT_DIM)
              .padding({ left: 7, right: 7, top: 3, bottom: 3 })
              .backgroundColor(this.confirmRegen ? Theme.ACCENT : '#1AFFFFFF')
              .borderRadius(9)
              .onClick(() => {
                this.onTapRegen();
              })
          }
        }
        .width('100%')
        .alignItems(VerticalAlign.Center)

        if (this.data.summary.length > 0) {
          Text(this.data.summary)
            .fontSize(12.5)
            .fontColor(Theme.TEXT_DIM)
            .lineHeight(19.5)
            .width('100%')
        }

        if (this.data.tags.length > 0) {
          Flex({ wrap: FlexWrap.Wrap }) {
            ForEach(this.data.tags, (t: PlotTagItem) => {
              Text(`# ${t.name}`)
                .fontSize(11)
                .fontWeight(FontWeight.Medium)
                .fontColor(this.glowColor)
                .padding({ left: 10, right: 10, top: 4, bottom: 4 })
                .backgroundColor(Theme.alphaOf(this.accentColor, 0.16))
                .border({ width: 0.6, color: Theme.alphaOf(this.glowColor, 0.36) })
                .borderRadius(12)
                .margin({ right: 6, bottom: 6 })
                .onClick(() => {
                  const params: PlotTagPageParams = { tagId: t.id, tagName: t.name };
                  router.pushUrl({ url: 'pages/PlotTagPage', params: params });
                })
            }, (t: PlotTagItem) => `pt-${t.id}`)
          }
          .width('100%')
        }

        // 极细无字剧情密度条：亮段 = plot，暗段 = nsfw
        Row({ space: 2 }) {
          ForEach(this.data.chapters, (ch: MediaChapter) => {
            Column()
              .layoutWeight(Math.max(1, Math.round((ch.end_ms - ch.start_ms) / 10000)))
              .height(3.5)
              .borderRadius(2)
              .backgroundColor(ch.kind === 'plot'
                ? Theme.alphaOf(this.accentColor, 0.85)
                : '#2EFFFFFF')
          }, (ch: MediaChapter) => `bar-${this.metaId}-${ch.idx}`)
        }
        .width('100%')
        .padding({ top: 2, bottom: 2 })

        // 横滑章节卡片
        Scroll() {
          Row({ space: 10 }) {
            ForEach(this.visibleChapters(), (ch: MediaChapter) => {
              Column({ space: 5 }) {
                Stack({ alignContent: Alignment.BottomStart }) {
                  if (ch.thumb.length > 0) {
                    Image(Store.I.img(ch.thumb))
                      .width(146)
                      .height(82)
                      .objectFit(ImageFit.Cover)
                      .borderRadius(10)
                      .backgroundColor(Theme.BG_RAISED)
                  } else {
                    Column()
                      .width(146)
                      .height(82)
                      .borderRadius(10)
                      .backgroundColor(Theme.BG_RAISED)
                  }
                  Row({ space: 4 }) {
                    Text(formatMs(ch.start_ms))
                      .fontSize(9.5)
                      .fontColor('#F5FFFFFF')
                      .fontFeature('"tnum" 1')
                      .padding({ left: 6, right: 6, top: 2, bottom: 2 })
                      .backgroundColor('#99000000')
                      .borderRadius(6)
                    if (ch.kind === 'plot') {
                      Text('剧情')
                        .fontSize(9)
                        .fontColor(this.glowColor)
                        .padding({ left: 5, right: 5, top: 2, bottom: 2 })
                        .backgroundColor('#B30B0B0F')
                        .borderRadius(6)
                    }
                  }
                  .margin({ left: 6, bottom: 6 })
                }
                .width(146)
                .height(82)

                Text(ch.title)
                  .fontSize(12)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(Theme.TEXT)
                  .maxLines(1)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
                  .width(146)
                if (ch.quote_text.length > 0) {
                  Text(`“${ch.quote_text}”`)
                    .fontSize(10)
                    .fontColor(Theme.TEXT_FAINT)
                    .maxLines(1)
                    .textOverflow({ overflow: TextOverflow.Ellipsis })
                    .width(146)
                }
              }
              .width(146)
              .alignItems(HorizontalAlign.Start)
              .onClick(() => {
                this.onJump(Math.floor(ch.start_ms / 1000));
              })
            }, (ch: MediaChapter) => `ch-${this.metaId}-${ch.idx}-${this.revealSpoiler ? 1 : 0}`)
          }
        }
        .scrollable(ScrollDirection.Horizontal)
        .scrollBar(BarState.Off)
        .width('100%')
        .onTouch((ev: TouchEvent) => {
          if (ev.type === TouchType.Down || ev.type === TouchType.Move || ev.type === TouchType.Up) {
            this.onHScrollTouch();
          }
        })

        // 完整文字时间轴默认展开（无需手动点击展开/收起）
        Column({ space: 8 }) {
          ForEach(this.data.chapters, (ch: MediaChapter) => {
            Row({ space: 10 }) {
              Text(formatMs(ch.start_ms))
                .fontSize(11)
                .fontColor(ch.kind === 'plot' ? this.glowColor : Theme.TEXT_FAINT)
                .fontFeature('"tnum" 1')
                .width(44)
              Column({ space: 3 }) {
                Row({ space: 6 }) {
                  Text(ch.title)
                    .fontSize(12.5)
                    .fontWeight(FontWeight.Medium)
                    .fontColor(Theme.TEXT)
                    .maxLines(1)
                }
                if (ch.detail.length > 0 && (!ch.spoiler || this.revealSpoiler)) {
                  Text(ch.detail)
                    .fontSize(11)
                    .fontColor(Theme.TEXT_DIM)
                    .lineHeight(16)
                }
              }
              .alignItems(HorizontalAlign.Start)
              .layoutWeight(1)
              SymbolGlyph($r('sys.symbol.play_fill'))
                .fontSize(11)
                .fontColor([this.accentColor])
            }
            .width('100%')
            .padding({ left: 10, right: 10, top: 8, bottom: 8 })
            .backgroundColor(Theme.BG_RAISED)
            .borderRadius(10)
            .onClick(() => {
              this.onJump(Math.floor(ch.start_ms / 1000));
            })
          }, (ch: MediaChapter) => `tl-${this.metaId}-${ch.idx}-${this.revealSpoiler ? 1 : 0}`)
        }
        .width('100%')
        .margin({ top: 4 })
      }
      .width('100%')
      .padding({ left: 14, right: 14, top: 12, bottom: 12 })
      .backgroundColor(Theme.CARD)
      .borderRadius(14)
      .border({ width: 0.75, color: Theme.alphaOf(this.glowColor, 0.28) })
      .margin({ top: 14 })
    } else if (!this.data.llm_configured) {
      // 未配置 LLM 时也要显式露出入口，引导一键跳去设置页配置
      Row({ space: 8 }) {
        SymbolGlyph($r('sys.symbol.wand_and_stars'))
          .fontSize(14)
          .fontColor([this.glowColor])
        Column({ space: 2 }) {
          Text('字幕剧情拆解 · 视觉小说')
            .fontSize(12.5)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.TEXT)
          Text('配置 LLM 后可按字幕生成章节时间轴与故事模式')
            .fontSize(10.5)
            .fontColor(Theme.TEXT_FAINT)
        }
        .alignItems(HorizontalAlign.Start)
        .layoutWeight(1)
        Text('去配置 ›')
          .fontSize(11)
          .fontWeight(FontWeight.Medium)
          .fontColor(this.glowColor)
          .padding({ left: 10, right: 10, top: 5, bottom: 5 })
          .backgroundColor(Theme.alphaOf(this.accentColor, 0.16))
          .border({ width: 0.6, color: Theme.alphaOf(this.glowColor, 0.36) })
          .borderRadius(11)
          .onClick(() => {
            router.pushUrl({ url: 'pages/AiApiConfigPage' });
          })
      }
      .width('100%')
      .padding({ left: 14, right: 12, top: 10, bottom: 10 })
      .backgroundColor(Theme.CARD)
      .borderRadius(14)
      .border({ width: 0.6, color: '#1EFFFFFF' })
      .margin({ top: 14 })
      .alignItems(VerticalAlign.Center)
    } else if (this.data.paused) {
      Row({ space: 8 }) {
        SymbolGlyph($r('sys.symbol.wand_and_stars'))
          .fontSize(13)
          .fontColor([Theme.DANGER])
        Text('剧情拆解与故事模式已暂停')
          .fontSize(12)
          .fontColor(Theme.TEXT_DIM)
          .layoutWeight(1)
        Text('去恢复 ›')
          .fontSize(11)
          .fontColor(Theme.ACCENT_INK)
          .padding({ left: 10, right: 10, top: 5, bottom: 5 })
          .backgroundColor('#1EFFFFFF')
          .borderRadius(11)
          .onClick(() => {
            router.pushUrl({ url: 'pages/SettingsAiPage' });
          })
      }
      .width('100%')
      .padding({ left: 14, right: 12, top: 10, bottom: 10 })
      .backgroundColor(Theme.CARD)
      .borderRadius(14)
      .border({ width: 0.6, color: '#33FF5252' })
      .margin({ top: 14 })
      .alignItems(VerticalAlign.Center)
    } else {
      Row({ space: 8 }) {
        SymbolGlyph($r('sys.symbol.wand_and_stars'))
          .fontSize(14)
          .fontColor([this.glowColor])
        Column({ space: 2 }) {
          Text(this.busy ? '正在拆解字幕剧情与章节…' : '字幕剧情拆解 · 视觉小说')
            .fontSize(12.5)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.TEXT)
          Text(this.busy
            ? '完成后自动解锁章节时间轴与故事模式'
            : (this.data.error.length > 0 ? this.data.error : '点右侧按钮按字幕提取章节与故事模式'))
            .fontSize(10.5)
            .fontColor(this.data.status === 'failed' ? '#FF9A98' : Theme.TEXT_FAINT)
            .maxLines(2)
        }
        .alignItems(HorizontalAlign.Start)
        .layoutWeight(1)
        if (!this.busy) {
          Text(this.data.status === 'failed' || this.data.status === 'no_sub' ? '重试拆解' : '拆解剧情')
            .fontSize(11)
            .fontWeight(FontWeight.Medium)
            .fontColor(this.glowColor)
            .padding({ left: 10, right: 10, top: 5, bottom: 5 })
            .backgroundColor(Theme.alphaOf(this.accentColor, 0.16))
            .border({ width: 0.6, color: Theme.alphaOf(this.glowColor, 0.36) })
            .borderRadius(11)
            .onClick(() => {
              this.startAnalyze();
            })
        } else {
          LoadingProgress().width(16).height(16).color(this.accentColor)
        }
      }
      .width('100%')
      .padding({ left: 14, right: 12, top: 10, bottom: 10 })
      .backgroundColor(Theme.CARD)
      .borderRadius(14)
      .border({ width: 0.6, color: '#1EFFFFFF' })
      .margin({ top: 14 })
      .alignItems(VerticalAlign.Center)
    }
  }
}
