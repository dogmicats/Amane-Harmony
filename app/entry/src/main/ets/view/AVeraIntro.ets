import { common } from '@kit.AbilityKit';
import { pasteboard } from '@kit.BasicServicesKit';
import { router, promptAction } from '@kit.ArkUI';
import { Theme } from '../common/Theme';

const DEMO: string = 'https://dogmicats.github.io/AVera/assets/avera-30s.mp4';
const GUIDE: string = 'https://dogmicats.github.io/AVera/features.html#migration';

@Component
export struct AVeraIntro {
  @Prop compact: boolean = false;
  onClose: () => void = () => {};

  private async open(url: string): Promise<void> {
    try {
      const ctx = getContext(this) as common.UIAbilityContext;
      await ctx.openLink(url, { appLinkingOnly: false });
    } catch (error) {
      try {
        await pasteboard.getSystemPasteboard().setData(pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, url));
        promptAction.showToast({ message: '未能打开浏览器，已复制链接' });
      } catch (error) {
        promptAction.showToast({ message: '请在浏览器访问 dogmicats.github.io/AVera' });
      }
    }
  }

  @Builder
  Action(label: string, run: () => void) {
    Text(label)
      .fontSize(12)
      .fontWeight(FontWeight.Medium)
      .fontColor(Theme.ACCENT_INK)
      .padding({ top: 10, bottom: 10, right: 14 })
      .onClick(run)
  }

  build() {
    Column({ space: 4 }) {
      Row({ space: 6 }) {
        Text(this.compact ? '把你的片单带到 AVera' : '准备搬到 AVera？')
          .fontSize(16)
          .fontWeight(FontWeight.Bold)
          .fontColor(Theme.TEXT)
          .layoutWeight(1)
        if (this.compact) {
          Text('关闭')
            .fontSize(12)
            .fontColor(Theme.TEXT_DIM)
            .padding({ left: 10, top: 8, bottom: 8 })
            .onClick(() => { this.onClose(); })
        }
      }
      .width('100%')
      Text(this.compact ? '挑好的封面、看到一半的进度，也能一起带过去。Amane 还可以照常用。' :
        '先备份旧片库和个人数据两个目录。下面导出的文件只保存个人记录，不含封面、字幕和影片。到 AVera 的「数据搬家」里选「Amane-Harmony」，用原目录试迁几部。')
        .width('100%')
        .fontSize(13)
        .lineHeight(20)
        .fontColor(Theme.TEXT_DIM)
      Flex({ wrap: FlexWrap.Wrap }) {
        this.Action('看 30 秒演示', () => { this.open(DEMO); })
        this.Action('搬家指南', () => { this.open(GUIDE); })
        if (this.compact) {
          this.Action('检查备份', () => { router.pushUrl({ url: 'pages/BackupPage' }); })
        }
      }.width('100%')
    }
    .width('100%')
    .alignItems(HorizontalAlign.Start)
    .padding({ left: 16, right: 14, top: this.compact ? 6 : 14, bottom: 4 })
    .backgroundColor(Theme.accentAlpha(0.10))
    .borderRadius(18)
    .border({ width: 0.75, color: Theme.inkAlpha(0.32) })
  }
}
