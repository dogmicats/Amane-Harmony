import { router } from '@kit.ArkUI';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { DetailParams } from '../common/Types';
import {
  AnalyzedFilmItem, AnalyzedFilmsResp, StoryModeParams, fetchAnalyzedFilmsPage
} from '../common/ChaptersApi';
import { GlassBack, PageTitle } from '../view/GlassKit';

const PAGE_SIZE: number = 40;

/**
 * 全部已用 AI 拆解的影片（二级页面）：
 *  - 分页加载全库已拆解记录（每页 40 部，滑底自动续载）；
 *  - 支持按番号/片名/剧情摘要搜索，以及「全部 / 已有轻小说」筛选；
 *  - 单击卡片进影片详情，点「故事 ›」直达视觉小说。
 */
@Entry
@Component
struct AnalyzedFilmsPage {
  @State items: AnalyzedFilmItem[] = [];
  @State total: number = 0;
  @State loading: boolean = true;
  @State loadingMore: boolean = false;
  @State hasMore: boolean = false;
  @State query: string = '';
  @State storyOnly: boolean = false;
  @StorageProp('amaneTopInset') topInset: number = 30;
  private searchTimer: number = -1;

  aboutToAppear(): void {
    setPageFullScreen(getContext(this), true);
    this.reload();
  }

  aboutToDisappear(): void {
    if (this.searchTimer >= 0) {
      clearTimeout(this.searchTimer);
      this.searchTimer = -1;
    }
  }

  private async reload(): Promise<void> {
    this.loading = true;
    try {
      const res: AnalyzedFilmsResp = await fetchAnalyzedFilmsPage(PAGE_SIZE, 0, this.query, this.storyOnly);
      this.items = res.items;
      this.total = res.total;
      this.hasMore = res.items.length < res.total;
    } catch (_e) {
      this.items = [];
      this.total = 0;
      this.hasMore = false;
    }
    this.loading = false;
  }

  private async loadMore(): Promise<void> {
    if (this.loading || this.loadingMore || !this.hasMore) {
      return;
    }
    this.loadingMore = true;
    try {
      const res: AnalyzedFilmsResp = await fetchAnalyzedFilmsPage(
        PAGE_SIZE, this.items.length, this.query, this.storyOnly);
      if (res.items.length > 0) {
        this.items = this.items.concat(res.items);
      }
      this.total = res.total;
      this.hasMore = this.items.length < res.total && res.items.length > 0;
    } catch (_e) {
      this.hasMore = false;
    }
    this.loadingMore = false;
  }

  private scheduleSearch(v: string): void {
    this.query = v;
    if (this.searchTimer >= 0) {
      clearTimeout(this.searchTimer);
    }
    this.searchTimer = setTimeout(() => {
      this.searchTimer = -1;
      this.reload();
    }, 320);
  }

  build() {
    Column() {
      // 顶栏
      Row({ space: 8 }) {
        GlassBack({
          scrim: true,
          onTap: () => { router.back(); }
        })
        PageTitle({ text: '已用 AI 拆解的影片', fs: 17 })
        Blank()
        if (this.total > 0) {
          Text(`${this.total} 部`)
            .fontSize(11)
            .fontColor(Theme.ACCENT_INK)
            .fontFeature('"tnum" 1')
            .padding({ left: 9, right: 9, top: 4, bottom: 4 })
            .backgroundColor(Theme.accentAlpha(0.16))
            .borderRadius(10)
        }
      }
      .width('100%')
      .padding({ left: 14, right: 14, top: this.topInset + 8, bottom: 8 })
      .alignItems(VerticalAlign.Center)

      // 搜索框 + 筛选胶囊
      Row({ space: 8 }) {
        TextInput({ text: this.query, placeholder: '搜索番号、标题或剧情摘要…' })
          .fontSize(12.5)
          .fontColor(Theme.TEXT)
          .placeholderColor(Theme.TEXT_FAINT)
          .backgroundColor(Theme.CARD)
          .borderRadius(12)
          .height(38)
          .padding({ left: 12, right: 12 })
          .layoutWeight(1)
          .onChange((v: string) => {
            this.scheduleSearch(v);
          })

        Text(this.storyOnly ? '仅轻小说 ✓' : '仅轻小说')
          .fontSize(11.5)
          .fontWeight(FontWeight.Medium)
          .fontColor(this.storyOnly ? Theme.ON_ACCENT : Theme.TEXT_DIM)
          .padding({ left: 11, right: 11, top: 9, bottom: 9 })
          .backgroundColor(this.storyOnly ? Theme.ACCENT : Theme.CARD)
          .borderRadius(12)
          .onClick(() => {
            this.storyOnly = !this.storyOnly;
            this.reload();
          })
      }
      .width('100%')
      .padding({ left: 14, right: 14, bottom: 10 })
      .alignItems(VerticalAlign.Center)

      if (this.loading) {
        Column() {
          LoadingProgress().width(28).height(28).color(Theme.ACCENT)
        }
        .width('100%')
        .layoutWeight(1)
        .justifyContent(FlexAlign.Center)
      } else if (this.items.length === 0) {
        Column({ space: 6 }) {
          Text(this.query.trim().length > 0 ? '没有找到匹配的已拆解影片' : '暂无已拆解影片')
            .fontSize(13)
            .fontColor(Theme.TEXT_DIM)
        }
        .width('100%')
        .layoutWeight(1)
        .justifyContent(FlexAlign.Center)
      } else {
        List({ space: 9 }) {
          ForEach(this.items, (af: AnalyzedFilmItem) => {
            ListItem() {
              Row({ space: 10 }) {
                if (af.poster.length > 0 || af.fanart.length > 0) {
                  Image(Store.I.img(af.poster.length > 0 ? af.poster : af.fanart))
                    .width(48)
                    .height(68)
                    .objectFit(ImageFit.Cover)
                    .borderRadius(8)
                    .backgroundColor(Theme.BG_RAISED)
                } else {
                  Column() {
                    Text(af.number)
                      .fontSize(8.5)
                      .fontColor(Theme.TEXT_FAINT)
                  }
                  .width(48)
                  .height(68)
                  .borderRadius(8)
                  .backgroundColor(Theme.BG_RAISED)
                  .justifyContent(FlexAlign.Center)
                }

                Column({ space: 3 }) {
                  Row({ space: 6 }) {
                    Text(af.number)
                      .fontSize(12.5)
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
              .padding(10)
              .backgroundColor(Theme.CARD)
              .borderRadius(12)
              .alignItems(VerticalAlign.Center)
              .onClick(() => {
                const dp: DetailParams = { id: af.metadata_id };
                router.pushUrl({ url: 'pages/DetailPage', params: dp });
              })
            }
          }, (af: AnalyzedFilmItem) => `all-af-${af.metadata_id}-${af.chapter_count}-${af.has_story ? 1 : 0}`)

          ListItem() {
            Row() {
              if (this.loadingMore) {
                LoadingProgress().width(18).height(18).color(Theme.ACCENT)
                Text('加载更多…').fontSize(11).fontColor(Theme.TEXT_FAINT).margin({ left: 6 })
              } else if (!this.hasMore) {
                Text(`已展示全部 ${this.items.length} 部`).fontSize(11).fontColor(Theme.TEXT_FAINT)
              }
            }
            .width('100%')
            .justifyContent(FlexAlign.Center)
            .padding({ top: 10, bottom: 28 })
          }
        }
        .width('100%')
        .layoutWeight(1)
        .padding({ left: 14, right: 14 })
        .scrollBar(BarState.Off)
        .onReachEnd(() => {
          this.loadMore();
        })
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
  }
}
