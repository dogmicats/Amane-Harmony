import { router } from '@kit.ArkUI';
import { webview } from '@kit.ArkWeb';
import { pasteboard } from '@kit.BasicServicesKit';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { setPageFullScreen } from '../common/PageFullscreen';
import { GlassGlyph, PageTitle, GlassBack} from '../view/GlassKit';

interface WebPageParams {
  url?: string;
  title?: string;
}

/** 网页容器：无参时打开上游 amane 管理页，带 url 参数时直接打开外部页面（如演员官方 SNS / 百科）。 */
@Entry
@Component
struct WebPage {
  private controller: webview.WebviewController = new webview.WebviewController();
  @State progress: number = 0;
  @State pageTitle: string = '网页管理';
  @State isExternal: boolean = false;
  @State toast: string = '';
  private url: string = '';

  aboutToAppear(): void {
    const p = router.getParams() as WebPageParams;
    const target: string = (p !== undefined && p !== null && p.url !== undefined) ? p.url.trim() : '';
    if (target.startsWith('http://') || target.startsWith('https://')) {
      this.url = target;
      this.isExternal = true;
      this.pageTitle = (p.title !== undefined && p.title.trim().length > 0) ? p.title.trim() : '外部网页';
    } else {
      this.url = `${Store.I.amane}/`;
      this.isExternal = false;
      this.pageTitle = '网页管理';
      // 仅对自有 amane 网页种 amane_token cookie，绝不向外站泄露令牌
      try {
        webview.WebCookieManager.configCookieSync(this.url, `amane_token=${Store.I.token}`);
      } catch (error) {
        console.error(`[amane] set web cookie: ${error}`);
      }
    }
  }

  onBackPress(): boolean {
    try {
      if (this.controller.accessBackward()) {
        this.controller.backward();
        return true;
      }
    } catch (error) {
      console.error(`[amane] web backward: ${error}`);
    }
    return false;
  }

  @Builder
  TitleBar() {
    Column() {
      Row({ space: 10 }) {
        GlassBack({
          mat: true,
          onTap: () => {
          router.back();
          }
        })
        PageTitle({ text: this.pageTitle, fs: 17 })
        Blank()
        if (this.isExternal) {
          Text('复制链接')
            .fontSize(11.5)
            .fontColor(Theme.ACCENT_INK)
            .padding({ left: 8, right: 8, top: 4, bottom: 4 })
            .backgroundColor('#1EFFFFFF')
            .borderRadius(10)
            .onClick(() => {
              try {
                const data = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, this.url);
                pasteboard.getSystemPasteboard().setDataSync(data);
                this.toast = '已复制链接';
                setTimeout(() => { this.toast = ''; }, 1600);
              } catch (e) {
                // 静默
              }
            })
        }
        Text('刷新')
          .fontSize(12)
          .fontColor(Theme.TEXT_DIM)
          .onClick(() => {
            this.controller.refresh();
          })
      }
      .height(46)
      .alignItems(VerticalAlign.Center)
      .width('100%')
      .padding({ left: 8, right: Theme.PAGE_PAD })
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

  onPageShow(): void {
    setPageFullScreen(getContext(this), true);
  }

  build() {
    Navigation(this.navStack) {
      Column() {

  // 六十改：让出浮层标题栏的高度
  Blank().height(this.barH())

        if (this.progress < 100) {
          Progress({ value: this.progress, total: 100, type: ProgressType.Linear })
            .width('100%')
            .height(2)
            .color(Theme.ACCENT)
        }

        Web({ src: this.url, controller: this.controller })
          .width('100%')
          .layoutWeight(1)
          .javaScriptAccess(true)
          .domStorageAccess(true)
          .fileAccess(true)
          .imageAccess(true)
          .onlineImageAccess(true)
          .mixedMode(MixedMode.All)
          .zoomAccess(false)
          .onProgressChange((event) => {
            this.progress = event.newProgress;
          })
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