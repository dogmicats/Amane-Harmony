import { router } from '@kit.ArkUI';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Theme } from '../common/Theme';
import { Store } from '../common/Store';
import { DetailParams, MediaItem } from '../common/Types';
import { GlassBack, PageTitle } from '../view/GlassKit';
import { PosterCard } from '../view/PosterCard';
import {
  PlotTagItem, PlotTagMediaResp, PlotTagPageParams, PlotTagSceneItem, fetchPlotTagMedia, fetchPlotTags, formatMs
} from '../common/ChaptersApi';

/**
 * 剧情桥段海报墙卡片：双缓冲渐进渐出轮播（750ms EaseInOut，无轮播胶囊，外网零黑屏）。
 */
@Component
struct TropePosterCard {
  @Prop title: string = '';
  @Prop count: number = 0;
  @Prop quote: string = '';
  @Prop @Watch('onTickOrCovers') covers: string[] = [];
  @Prop fallbackCover: string = '';
  @Prop @Watch('onTickOrCovers') tick: number = 0;
  @Prop stagger: number = 0;
  onTap: () => void = () => {};

  @State private urlA: string = '';
  @State private urlB: string = '';
  @State private showB: boolean = false;
  private pendingUrl: string = '';

  private pool(): string[] {
    if (this.covers.length > 0) {
      return this.covers;
    }
    return this.fallbackCover.length > 0 ? [this.fallbackCover] : [];
  }

  aboutToAppear(): void {
    const list: string[] = this.pool();
    if (list.length > 0) {
      this.urlA = list[this.stagger % list.length];
      this.showB = false;
      if (list.length > 1) {
        this.urlB = list[(this.stagger + 1) % list.length];
      }
    }
  }

  private onTickOrCovers(): void {
    const list: string[] = this.pool();
    if (list.length === 0) {
      return;
    }
    if (this.urlA.length === 0 && this.urlB.length === 0) {
      this.urlA = list[this.stagger % list.length];
      this.showB = false;
      return;
    }
    if (list.length <= 1) {
      return;
    }
    const targetUrl: string = list[(this.tick + this.stagger) % list.length];
    const currentUrl: string = this.showB ? this.urlB : this.urlA;
    if (targetUrl === currentUrl) {
      return;
    }
    if (!this.showB) {
      if (this.urlB === targetUrl) {
        this.pendingUrl = '';
        animateTo({ duration: 750, curve: Curve.EaseInOut }, () => {
          this.showB = true;
        });
      } else {
        this.pendingUrl = targetUrl;
        this.urlB = targetUrl;
      }
    } else {
      if (this.urlA === targetUrl) {
        this.pendingUrl = '';
        animateTo({ duration: 750, curve: Curve.EaseInOut }, () => {
          this.showB = false;
        });
      } else {
        this.pendingUrl = targetUrl;
        this.urlA = targetUrl;
      }
    }
  }

  private finishSwap(loadedUrl: string, toShowB: boolean): void {
    if (this.pendingUrl.length > 0 && this.pendingUrl === loadedUrl && this.showB !== toShowB) {
      this.pendingUrl = '';
      animateTo({ duration: 750, curve: Curve.EaseInOut }, () => {
        this.showB = toShowB;
      });
    }
  }

  build() {
    Stack({ alignContent: Alignment.BottomStart }) {
      Column()
        .width('100%')
        .height(128)
        .borderRadius(14)
        .linearGradient({
          angle: 135,
          colors: [[Theme.CARD_HI, 0], ['#14121C', 1]]
        })

      if (this.urlA.length > 0) {
        Image(Store.I.img(this.urlA))
          .width('100%')
          .height(128)
          .objectFit(ImageFit.Cover)
          .borderRadius(14)
          .opacity(this.showB ? 0 : 1)
          .onComplete(() => {
            this.finishSwap(this.urlA, false);
          })
      }
      if (this.urlB.length > 0) {
        Image(Store.I.img(this.urlB))
          .width('100%')
          .height(128)
          .objectFit(ImageFit.Cover)
          .borderRadius(14)
          .opacity(this.showB ? 1 : 0)
          .onComplete(() => {
            this.finishSwap(this.urlB, true);
          })
      }

      Column()
        .width('100%')
        .height(128)
        .borderRadius(14)
        .linearGradient({
          angle: 180,
          colors: [['#00000000', 0.18], ['#700B0B10', 0.62], ['#EB0B0B10', 1.0]]
        })

      Text(`${this.count} 部`)
        .fontSize(9.5)
        .fontWeight(FontWeight.Medium)
        .fontColor('#F2FFFFFF')
        .fontFeature('"tnum" 1')
        .padding({ left: 6, right: 6, top: 2.5, bottom: 2.5 })
        .backgroundColor('#800B0B10')
        .border({ width: 0.5, color: '#2EFFFFFF' })
        .borderRadius(8)
        .position({ right: 8, top: 8 })

      Column({ space: 3 }) {
        Text(`# ${this.title}`)
          .fontSize(13.5)
          .fontWeight(FontWeight.Bold)
          .fontColor('#FFFFFF')
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
        if (this.quote.length > 0) {
          Text(`“${this.quote}”`)
            .fontSize(10)
            .fontColor('#CCFFFFFF')
            .lineHeight(14)
            .maxLines(2)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
        }
      }
      .width('100%')
      .padding({ left: 10, right: 10, bottom: 9 })
      .alignItems(HorizontalAlign.Start)
    }
    .width('48.5%')
    .height(128)
    .margin({ bottom: 10 })
    .border({ width: 0.65, color: '#26FFFFFF' })
    .borderRadius(14)
    .clip(true)
    .shadow({ radius: 10, color: '#33000000', offsetY: 3 })
    .onClick(() => {
      this.onTap();
    })
  }
}

/**
 * AI 剧情桥段浏览页（有机生长海报墙版）：
 *  - 带 tagId 进来：直接展示该桥段对应的影片海报墙；
 *  - 不带 tagId 进来（「全部桥段」）：仅展示随拆解自然点亮/自动生成的桥段 2 列渐隐轮播海报墙，
 *    不再罗列 0 部预设空标签。
 */
@Entry
@Component
struct PlotTagPage {
  @State tagId: number = 0;
  @State tagName: string = '全部剧情桥段';
  @State tags: PlotTagItem[] = [];
  @State scenes: PlotTagSceneItem[] = [];
  @State items: MediaItem[] = [];
  @State detailTab: string = 'scenes'; // 'scenes' | 'movies'
  @State loading: boolean = true;
  @State wallTick: number = 0;
  @StorageProp('amaneTopInset') topInset: number = 30;
  @StorageProp('amaneCols') cols: number = 3;
  private wallTimer: number = -1;

  aboutToAppear(): void {
    setPageFullScreen(getContext(this), true);
    const p = router.getParams() as PlotTagPageParams;
    if (p !== undefined && p !== null) {
      if (p.tagId !== undefined && Number(p.tagId) > 0) {
        this.tagId = Number(p.tagId);
      }
      if (p.tagName !== undefined && p.tagName.length > 0) {
        this.tagName = p.tagName;
      }
    }
    this.load();
    if (this.wallTimer < 0) {
      this.wallTimer = setInterval(() => {
        if (this.tagId === 0) {
          this.wallTick = this.wallTick + 1;
        }
      }, 4000);
    }
  }

  aboutToDisappear(): void {
    if (this.wallTimer >= 0) {
      clearInterval(this.wallTimer);
      this.wallTimer = -1;
    }
  }

  private async load(): Promise<void> {
    this.loading = true;
    try {
      if (this.tagId > 0) {
        const res: PlotTagMediaResp = await fetchPlotTagMedia(this.tagId, 1, 60);
        this.items = res.items;
        this.scenes = Array.isArray(res.scenes) ? res.scenes : [];
        this.detailTab = this.scenes.length > 0 ? 'scenes' : 'movies';
        if (res.tag !== undefined && res.tag.name.length > 0) {
          this.tagName = res.tag.name;
        }
      } else {
        // 仅展示随剧情拆解自然命中/生成的桥段（featured=true -> count > 0）
        this.tags = await fetchPlotTags(true, 120, '');
      }
    } catch (e) {
      this.items = [];
      this.scenes = [];
    }
    this.loading = false;
  }

  private jumpScene(mid: number, startMs: number): void {
    const dp: DetailParams = {
      id: mid,
      autoplay: true,
      position: Math.max(0, Math.floor(startMs / 1000))
    };
    router.pushUrl({ url: 'pages/DetailPage', params: dp });
  }

  private openDetail(mid: number): void {
    const dp: DetailParams = { id: mid };
    router.pushUrl({ url: 'pages/DetailPage', params: dp });
  }

  @Builder
  SceneMomentCard(sc: PlotTagSceneItem) {
    Column({ space: 9 }) {
      // 16:9 章节关键帧 + ▶ MM:SS 直跳播放浮标
      Stack({ alignContent: Alignment.BottomStart }) {
        Image(Store.I.img(sc.thumb.length > 0 ? sc.thumb : (sc.fanart.length > 0 ? sc.fanart : sc.poster)))
          .width('100%')
          .aspectRatio(16 / 9)
          .objectFit(ImageFit.Cover)
          .borderRadius(11)
          .backgroundColor(Theme.CARD_HI)

        Column()
          .width('100%')
          .height('100%')
          .borderRadius(11)
          .linearGradient({
            angle: 180,
            colors: [['#00000000', 0.35], ['#C80B0B10', 1.0]]
          })
          .hitTestBehavior(HitTestMode.None)

        Row({ space: 6 }) {
          Row({ space: 4 }) {
            Text(`▶ ${formatMs(sc.start_ms)}`)
              .fontSize(11)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.ON_ACCENT)
              .fontFeature('"tnum" 1')
          }
          .padding({ left: 9, right: 9, top: 4, bottom: 4 })
          .backgroundColor(Theme.ACCENT)
          .borderRadius(10)

          Text(sc.kind === 'nsfw' ? '高能幕' : '剧情幕')
            .fontSize(10)
            .fontColor('#F2FFFFFF')
            .padding({ left: 7, right: 7, top: 3.5, bottom: 3.5 })
            .backgroundColor('#7A0B0B12')
            .borderRadius(8)

          Blank()
          Text('点图直跳该幕')
            .fontSize(10)
            .fontColor('#CCFFFFFF')
            .padding({ left: 7, right: 7, top: 3.5, bottom: 3.5 })
            .backgroundColor('#660B0B12')
            .borderRadius(8)
        }
        .width('100%')
        .padding({ left: 10, right: 10, bottom: 10 })
        .alignItems(VerticalAlign.Center)
      }
      .width('100%')
      .aspectRatio(16 / 9)
      .borderRadius(11)
      .clip(true)
      .onClick(() => {
        this.jumpScene(sc.metadata_id, sc.start_ms);
      })

      // 章节标题 + 台词 + 桥段细节
      Column({ space: 5 }) {
        Text(sc.chapter_title.length > 0 ? sc.chapter_title : this.tagName)
          .fontSize(14.5)
          .fontWeight(FontWeight.Bold)
          .fontColor(Theme.TEXT)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .width('100%')

        if (sc.quote_text.length > 0) {
          Row({ space: 7 }) {
            Column()
              .width(2.5)
              .height(22)
              .borderRadius(2)
              .backgroundColor(Theme.ACCENT)
            Text(`「${sc.quote_text}」`)
              .fontSize(12.5)
              .fontWeight(FontWeight.Medium)
              .fontColor('#F2FFFFFF')
              .maxLines(2)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
              .layoutWeight(1)
          }
          .width('100%')
          .padding({ left: 8, right: 8, top: 5, bottom: 5 })
          .backgroundColor(Theme.accentAlpha(0.11))
          .borderRadius(8)
        }

        if (sc.detail.length > 0) {
          Text(sc.detail)
            .fontSize(12)
            .fontColor(Theme.TEXT_DIM)
            .lineHeight(18)
            .maxLines(2)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
        }
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)

      // 底部出处影片条：点右侧进影片详情
      Row({ space: 8 }) {
        Text(sc.number)
          .fontSize(11)
          .fontWeight(FontWeight.Bold)
          .fontColor(Theme.ACCENT_INK)
          .fontFeature('"tnum" 1')
        Text(sc.actors.length > 0 ? sc.actors.slice(0, 2).join(' · ') : sc.title)
          .fontSize(11)
          .fontColor(Theme.TEXT_FAINT)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .layoutWeight(1)
        Text('影片详情 ›')
          .fontSize(11)
          .fontColor(Theme.TEXT_DIM)
          .padding({ left: 8, right: 8, top: 4, bottom: 4 })
          .backgroundColor('#14FFFFFF')
          .borderRadius(8)
          .onClick(() => {
            this.openDetail(sc.metadata_id);
          })
      }
      .width('100%')
      .alignItems(VerticalAlign.Center)
    }
    .width('100%')
    .padding(11)
    .backgroundColor(Theme.CARD)
    .borderRadius(14)
    .border({ width: 0.6, color: '#1FFFFFFF' })
  }

  private pickTag(t: PlotTagItem): void {
    this.tagId = t.id;
    this.tagName = t.name;
    this.load();
  }

  build() {
    Column() {
      Row({ space: 10 }) {
        GlassBack({
          scrim: true,
          onTap: () => {
            if (this.tagId > 0 && this.tags.length > 0) {
              this.tagId = 0;
              this.tagName = '全部剧情桥段';
              this.items = [];
              this.scenes = [];
            } else {
              router.back();
            }
          }
        })
        PageTitle({ text: this.tagName, fs: 18 })
        Blank()
        if (!this.loading && this.tagId === 0 && this.tags.length > 0) {
          Text(`共 ${this.tags.length} 类`)
            .fontSize(11)
            .fontColor(Theme.ACCENT_INK)
            .padding({ left: 9, right: 9, top: 4, bottom: 4 })
            .backgroundColor(Theme.accentAlpha(0.16))
            .border({ width: 0.5, color: Theme.inkAlpha(0.32) })
            .borderRadius(11)
        } else if (!this.loading && this.tagId > 0 && (this.scenes.length > 0 || this.items.length > 0)) {
          Text(this.scenes.length > 0 ? `${this.scenes.length} 幕 · ${this.items.length} 部` : `${this.items.length} 部`)
            .fontSize(11)
            .fontColor(Theme.TEXT_DIM)
            .fontFeature('"tnum" 1')
        }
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
      } else if (this.tagId > 0) {
        if (this.scenes.length === 0 && this.items.length === 0) {
          Column({ space: 8 }) {
            Text('该桥段下暂时没有已完成拆解的片段')
              .fontSize(13)
              .fontColor(Theme.TEXT_DIM)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else {
          // 桥段详情双视图切换：默认展示对应「桥段片段」（直跳该幕播放 + 台词上下文），次选查看「关联影片」
          Row({ space: 8 }) {
            Text(`桥段片段 ${this.scenes.length}`)
              .fontSize(12)
              .fontWeight(this.detailTab === 'scenes' ? FontWeight.Bold : FontWeight.Medium)
              .fontColor(this.detailTab === 'scenes' ? Theme.ON_ACCENT : Theme.TEXT_DIM)
              .padding({ left: 12, right: 12, top: 6, bottom: 6 })
              .backgroundColor(this.detailTab === 'scenes' ? Theme.ACCENT : '#16FFFFFF')
              .borderRadius(14)
              .onClick(() => {
                this.detailTab = 'scenes';
              })

            Text(`关联影片 ${this.items.length}`)
              .fontSize(12)
              .fontWeight(this.detailTab === 'movies' ? FontWeight.Bold : FontWeight.Medium)
              .fontColor(this.detailTab === 'movies' ? Theme.ON_ACCENT : Theme.TEXT_DIM)
              .padding({ left: 12, right: 12, top: 6, bottom: 6 })
              .backgroundColor(this.detailTab === 'movies' ? Theme.ACCENT : '#16FFFFFF')
              .borderRadius(14)
              .onClick(() => {
                this.detailTab = 'movies';
              })
            Blank()
          }
          .width('100%')
          .padding({ left: 14, right: 14, bottom: 8 })

          if (this.detailTab === 'scenes' && this.scenes.length > 0) {
            Scroll() {
              Column({ space: 12 }) {
                ForEach(this.scenes, (sc: PlotTagSceneItem) => {
                  this.SceneMomentCard(sc)
                }, (sc: PlotTagSceneItem) => `ptsc-${sc.metadata_id}-${sc.chapter_idx}`)
              }
              .width('100%')
              .padding({ left: 14, right: 14, top: 4, bottom: 32 })
            }
            .layoutWeight(1)
            .scrollBar(BarState.Off)
          } else {
            Scroll() {
              Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.Start }) {
                ForEach(this.items, (it: MediaItem) => {
                  Column() {
                    PosterCard({
                      item: it,
                      cardWidth: 106,
                      showTitle: true,
                      onTap: () => {
                        this.openDetail(it.id);
                      }
                    })
                  }
                  .margin({ right: 8, bottom: 12 })
                }, (it: MediaItem) => `ptm-${it.id}`)
              }
              .width('100%')
              .padding({ left: 14, right: 6, top: 6, bottom: 32 })
            }
            .layoutWeight(1)
            .scrollBar(BarState.Off)
          }
        }
      } else {
        Scroll() {
          Column({ space: 12 }) {
            if (this.tags.length > 0) {
              Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.SpaceBetween }) {
                ForEach(this.tags, (t: PlotTagItem, idx: number) => {
                  TropePosterCard({
                    title: t.name,
                    count: t.count || 0,
                    quote: t.hook_quote !== undefined ? t.hook_quote : '',
                    covers: t.covers !== undefined ? t.covers : [],
                    fallbackCover: t.cover !== undefined ? t.cover : '',
                    tick: this.wallTick,
                    stagger: idx,
                    onTap: () => {
                      this.pickTag(t);
                    }
                  })
                }, (t: PlotTagItem) => `ptcard-${t.id}`)
              }
              .width('100%')
            } else {
              Column({ space: 8 }) {
                Text('暂未生成剧情桥段')
                  .fontSize(13.5)
                  .fontColor(Theme.TEXT_DIM)
                Text('随着影片剧情拆解推进，桥段海报墙会自动生长')
                  .fontSize(11)
                  .fontColor(Theme.TEXT_FAINT)
                  .textAlign(TextAlign.Center)
              }
              .width('100%')
              .padding({ top: 56, bottom: 24, left: 20, right: 20 })
            }
          }
          .width('100%')
          .padding({ left: 14, right: 14, top: 4, bottom: 36 })
        }
        .layoutWeight(1)
        .scrollBar(BarState.Off)
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
  }
}
