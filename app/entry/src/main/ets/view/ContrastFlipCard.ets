import { router } from '@kit.ArkUI';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { Haptics } from '../common/Haptics';

export interface ContrastPair {
  id: string;
  front: string;
  back: string;
  ratio: number;
  back_ratio?: number;
  front_source: string;
  metadata_id: number;
  number: string;
  title: string;
}

/**
 * Phase 5c「光影双面」单张 3D 翻牌卡（自适应正反面宽高比，全图零文字遮挡、零裁切）：
 *  - 正面（写真大头/竖版封面）：按写真自身竖版比例展示（默认 0.74）；
 *  - 背面（反差实拍剧照）：配合父容器单列全宽展开，按剧照真实横版比例完整呈现（ImageFit.Contain 绝不裁切，画面零文字遮挡）；
 *  - 全局反差展开态下：单击纯净剧照直接进入对应影片详情，长按可单卡翻回写真；正面 2 列态下单击单卡翻转预览。
 */
@Component
export struct ContrastFlipCard {
  @Prop pair: ContrastPair;
  @Prop @Watch('onGlobalFlip') globalFlipped: boolean = false;
  @Prop delayMs: number = 0;
  onOpenFilm: (mid: number) => void = (mid: number) => {};

  @State private showingBack: boolean = false;
  @State private angleY: number = 0;
  @State private frontRetry: number = 0;
  @State private backRetry: number = 0;
  @State private frontRatio: number = 0.74;
  @State private backRatio: number = 1.5;
  private flipTimer: number = -1;

  aboutToAppear(): void {
    this.frontRatio = this.pair.ratio > 0 ? this.pair.ratio : 0.74;
    this.backRatio = (this.pair.back_ratio !== undefined && this.pair.back_ratio > 0) ? this.pair.back_ratio : 1.5;
    this.showingBack = this.globalFlipped;
  }

  private activeRatio(): number {
    return this.showingBack ? this.backRatio : this.frontRatio;
  }

  private imgWithRetry(raw: string, retry: number): string {
    const base: string = Store.I.img(raw);
    if (retry <= 0 || base.length === 0) {
      return base;
    }
    const sep: string = base.indexOf('?') >= 0 ? '&' : '?';
    return `${base}${sep}_r=${retry}`;
  }

  aboutToDisappear(): void {
    if (this.flipTimer >= 0) {
      clearTimeout(this.flipTimer);
      this.flipTimer = -1;
    }
  }

  onGlobalFlip(): void {
    if (this.globalFlipped !== this.showingBack) {
      this.runFlip(this.globalFlipped, this.delayMs);
    }
  }

  private runFlip(toBack: boolean, delay: number): void {
    if (this.flipTimer >= 0) {
      clearTimeout(this.flipTimer);
    }
    this.flipTimer = setTimeout(() => {
      animateTo({ duration: 150, curve: Curve.EaseIn }, () => {
        this.angleY = 90;
      });
      this.flipTimer = setTimeout(() => {
        this.angleY = -90;
        animateTo({ duration: 220, curve: Curve.EaseOut }, () => {
          this.showingBack = toBack;
          this.angleY = 0;
        });
        this.flipTimer = -1;
      }, 148);
    }, Math.max(0, delay));
  }

  @Builder
  CardMenu() {
    Menu() {
      if (this.showingBack) {
        MenuItem({ content: '找类似画面' })
          .onClick(() => {
            if (this.pair.back.length > 0) {
              router.pushUrl({
                url: 'pages/VisualChannelsPage',
                params: {
                  similarUrl: this.pair.back,
                  similarMid: this.pair.metadata_id,
                  similarLabel: this.pair.number
                }
              });
            }
          })
        MenuItem({ content: '查看大图' })
          .onClick(() => {
            if (this.pair.back.length > 0) {
              router.pushUrl({
                url: 'pages/ImageViewerPage',
                params: {
                  urls: [this.pair.back],
                  index: 0,
                  title: this.pair.number,
                  metaIds: this.pair.metadata_id > 0 ? [this.pair.metadata_id] : [],
                  numbers: this.pair.number.length > 0 ? [this.pair.number] : []
                }
              });
            }
          })
        if (this.pair.metadata_id > 0) {
          MenuItem({ content: this.pair.number.length > 0 ? `查看影片 · ${this.pair.number}` : '查看所属影片' })
            .onClick(() => {
              this.onOpenFilm(this.pair.metadata_id);
            })
        }
        MenuItem({ content: '翻回写真' })
          .onClick(() => {
            this.runFlip(false, 0);
          })
      } else {
        MenuItem({ content: '翻看剧照' })
          .onClick(() => {
            this.runFlip(true, 0);
          })
        MenuItem({ content: '查看大图' })
          .onClick(() => {
            if (this.pair.front.length > 0) {
              router.pushUrl({
                url: 'pages/ImageViewerPage',
                params: {
                  urls: [this.pair.front],
                  index: 0,
                  title: this.pair.number
                }
              });
            }
          })
      }
    }
  }

  build() {
    Stack({ alignContent: Alignment.BottomStart }) {
      // 底层静默预解码背面图，提前测得真实宽高比（ImageFit.Contain + 匹配真实比例，保证零裁切完整大图）
      Image(this.imgWithRetry(this.pair.back, this.backRetry))
        .width('100%')
        .aspectRatio(this.activeRatio())
        .objectFit(ImageFit.Contain)
        .backgroundColor(Theme.CARD)
        .borderRadius(12)
        .opacity(this.showingBack ? 1 : 0.01)
        .onComplete((ev) => {
          if (ev !== undefined && ev.width > 0 && ev.height > 0) {
            const r: number = ev.width / ev.height;
            const clamped: number = Math.min(2.2, Math.max(0.55, r));
            if (Math.abs(clamped - this.backRatio) > 0.02) {
              this.backRatio = clamped;
            }
          }
        })
        .onError(() => {
          if (this.backRetry < 2) {
            setTimeout(() => {
              this.backRetry += 1;
            }, 600);
          }
        })

      // 正面图（日常 / 精修写真 / 着装海报）
      if (!this.showingBack) {
        Image(this.imgWithRetry(this.pair.front, this.frontRetry))
          .width('100%')
          .aspectRatio(this.frontRatio)
          .objectFit(ImageFit.Cover)
          .borderRadius(12)
          .backgroundColor(Theme.CARD)
          .onComplete((ev) => {
            if (ev !== undefined && ev.width > 0 && ev.height > 0) {
              const r: number = ev.width / ev.height;
              const clamped: number = Math.min(1.05, Math.max(0.60, r));
              if (Math.abs(clamped - this.frontRatio) > 0.03) {
                this.frontRatio = clamped;
              }
            }
          })
          .onError(() => {
            if (this.frontRetry < 2) {
              setTimeout(() => {
                this.frontRetry += 1;
              }, 600);
            }
          })
      }
    }
    .width('100%')
    .borderRadius(12)
    .clip(true)
    .border({
      width: 0.75,
      color: this.showingBack ? Theme.inkAlpha(0.35) : '#24FFFFFF'
    })
    .rotate({ x: 0, y: 1, z: 0, angle: this.angleY, perspective: 800 })
    .onClick(() => {
      Haptics.tap();
      if (this.showingBack && this.globalFlipped) {
        // 全局「反差一下」单列大图态：点击纯净剧照直接进入影片详情
        if (this.pair.metadata_id > 0) {
          this.onOpenFilm(this.pair.metadata_id);
        }
      } else {
        this.runFlip(!this.showingBack, 0);
      }
    })
    .bindContextMenu(this.CardMenu, ResponseType.LongPress)
  }
}
