import { router } from '@kit.ArkUI';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { DetailParams } from '../common/Types';

/** 大图查看器入参：剧照列表 + 起始下标（可选附带影片 id / stillKey / 番号，供放大态「找类似」「看影片」使用）。 */
interface ViewerParams {
  urls: string[];
  index: number;
  title?: string;
  metaIds?: number[];
  stillKeys?: string[];
  numbers?: string[];
}

/**
 * 全屏大图查看器（核心页面，非扩展）。
 *
 * 黑色沉浸底 + 左右翻页，轻点切换 HUD 显隐。
 * 放大态底栏提供「找类似」与「看影片」（不贴在外部缩略图上，零打扰沉浸感）。
 */
@Entry
@Component
struct ImageViewerPage {
  @State urls: string[] = [];
  @State current: number = 0;
  @State title: string = '';
  @State metaIds: number[] = [];
  @State stillKeys: string[] = [];
  @State numbers: string[] = [];
  @State showBar: boolean = true;

  aboutToAppear(): void {
    const p = router.getParams() as ViewerParams;
    if (p !== undefined && p !== null) {
      this.urls = Array.isArray(p.urls) ? p.urls : [];
      const idx: number = Number(p.index);
      this.current = isFinite(idx) && idx >= 0 && idx < this.urls.length ? Math.trunc(idx) : 0;
      this.title = p.title === undefined || p.title === null ? '' : p.title;
      this.metaIds = Array.isArray(p.metaIds) ? p.metaIds : [];
      this.stillKeys = Array.isArray(p.stillKeys) ? p.stillKeys : [];
      this.numbers = Array.isArray(p.numbers) ? p.numbers : [];
    }
  }

  /** 七十二改：这页没有状态栏让位逻辑，**显式退回非全屏窗口** ——
   * 否则从全屏的二级页推过来，标题会被时钟压住。入口是谁都不怕。 */
  onPageShow(): void {
    setPageFullScreen(getContext(this), false);
  }

  private currentMetaId(): number {
    return this.current >= 0 && this.current < this.metaIds.length ? this.metaIds[this.current] : 0;
  }

  private currentStillKey(): string {
    return this.current >= 0 && this.current < this.stillKeys.length ? this.stillKeys[this.current] : '';
  }

  private currentNumber(): string {
    return this.current >= 0 && this.current < this.numbers.length ? this.numbers[this.current] : '';
  }

  private currentUrl(): string {
    return this.current >= 0 && this.current < this.urls.length ? this.urls[this.current] : '';
  }

  private openSimilar(): void {
    const u: string = this.currentUrl();
    const k: string = this.currentStillKey();
    if (k.length === 0 && u.length === 0) {
      return;
    }
    const label: string = this.currentNumber().length > 0 ? this.currentNumber() : this.title;
    router.pushUrl({
      url: 'pages/VisualChannelsPage',
      params: {
        similarKey: k,
        similarUrl: u,
        similarMid: this.currentMetaId(),
        similarLabel: label
      }
    });
  }

  build() {
    Stack({ alignContent: Alignment.Top }) {
      Swiper() {
        ForEach(this.urls, (url: string, i: number) => {
          // 竖屏看横图时，底层铺一张模糊同图填满黑边，上层 Contain 完整显示不裁构图
          Stack() {
            Image(Store.I.img(url))
              .width('100%')
              .height('100%')
              .objectFit(ImageFit.Cover)
              .blur(32)
              .opacity(0.4)
            Image(Store.I.img(url))
              .width('100%')
              .height('100%')
              .objectFit(ImageFit.Contain)
          }
          .width('100%')
          .height('100%')
          .onClick(() => {
            this.showBar = !this.showBar;
          })
        }, (url: string, i: number) => `viewer-${i}`)
      }
      .index(this.current)
      .loop(false)
      .indicator(false)
      .duration(220)
      .width('100%')
      .height('100%')
      .onChange((index: number) => {
        this.current = index;
      })

      if (this.showBar) {
        Row({ space: 10 }) {
          Column({ space: 2 }) {
            if (this.currentNumber().length > 0 || this.title.length > 0) {
              Text(this.currentNumber().length > 0 ? this.currentNumber() : this.title)
                .fontSize(11)
                .fontColor('#C6C6D0')
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
                .width('100%')
            }
            Text(`${this.current + 1} / ${this.urls.length}`)
              .fontSize(12)
              .fontColor('#FFFFFF')
              .width('100%')
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)

          Text('✕')
            .fontSize(16)
            .fontColor('#FFFFFF')
            .width(34)
            .height(34)
            .textAlign(TextAlign.Center)
            .borderRadius(17)
            .backgroundColor('#59000000')
            .onClick(() => {
              router.back();
            })
        }
        .width('100%')
        .padding({ left: 16, right: 14, top: 12, bottom: 12 })
        .backgroundColor('#33000000')
        .backgroundBlurStyle(BlurStyle.COMPONENT_ULTRA_THICK)

        // 底部沉浸操作栏（仅在放大态 HUD 显隐，不贴在缩略图上）
        Row({ space: 10 }) {
          Row({ space: 5 }) {
            SymbolGlyph($r('sys.symbol.magnifyingglass'))
              .fontSize(13)
              .fontColor([Theme.ACCENT_INK])
            Text('找类似画面')
              .fontSize(12)
              .fontWeight(FontWeight.Medium)
              .fontColor('#F2FFFFFF')
          }
          .padding({ left: 14, right: 14, top: 8, bottom: 8 })
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#73121218')
          .border({ width: 0.6, color: '#33FFFFFF' })
          .borderRadius(18)
          .onClick(() => {
            this.openSimilar();
          })

          if (this.currentMetaId() > 0) {
            Row({ space: 4 }) {
              Text('查看影片')
                .fontSize(12)
                .fontWeight(FontWeight.Medium)
                .fontColor('#F2FFFFFF')
              Text('›')
                .fontSize(13)
                .fontColor(Theme.GOLD)
            }
            .padding({ left: 14, right: 12, top: 8, bottom: 8 })
            .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
            .backgroundColor('#73121218')
            .border({ width: 0.6, color: '#33FFFFFF' })
            .borderRadius(18)
            .onClick(() => {
              const dp: DetailParams = { id: this.currentMetaId() };
              router.pushUrl({ url: 'pages/DetailPage', params: dp });
            })
          }
        }
        .position({ x: 0, y: '100%' })
        .translate({ y: -72 })
        .width('100%')
        .justifyContent(FlexAlign.Center)
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#000000')
  }
}
