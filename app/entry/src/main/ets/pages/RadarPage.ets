import { router } from '@kit.ArkUI';
import { pasteboard } from '@kit.BasicServicesKit';
import { setPageFullScreen } from '../common/PageFullscreen';
import { httpGet, httpPost } from '../common/Http';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { GlassBack, PageTitle } from '../view/GlassKit';

interface RadarFollow {
  actor_id: number;
  actor_name: string;
  added_at: string;
  last_sync: string;
  last_status?: string;
  last_error?: string;
  last_fetched?: number;
  owned_count: number;
  total_count: number;
  missing_count?: number;
}

interface RadarItem {
  number: string;
  actor_id: number;
  actor_name: string;
  title: string;
  release_date: string;
  runtime: number;
  noise_reason: string;
  state: string;
  owned: boolean;
  bucket: string;
  cover: string;
  stills: string[];
  source: string;
}

interface RadarSyncState {
  running: boolean;
  current_actor: string;
  done: number;
  total: number;
  fetched_total: number;
  failed_actors: number;
  last_finished_at: string;
  last_status: string;
  last_message: string;
  last_error: string;
}

interface RadarProviderHealth {
  provider: string;
  fail_count: number;
  in_cooldown: boolean;
  cooldown_mins: number;
  last_error: string;
}

interface RadarTabCounts {
  all?: number;
  upcoming?: number;
  missing_new?: number;
  missing_old?: number;
  wanted?: number;
}

interface RadarResp {
  ok: boolean;
  syncing: boolean;
  sync_state?: RadarSyncState;
  follows: RadarFollow[];
  tab_counts?: RadarTabCounts;
  items: RadarItem[];
  noise_items: RadarItem[];
  noise_count: number;
  providers?: RadarProviderHealth[];
}

interface TabOpt {
  k: string;
  l: string;
}

const RADAR_TABS: TabOpt[] = [
  { k: 'all', l: '全部缺片' },
  { k: 'upcoming', l: '即将发售' },
  { k: 'missing_new', l: '近期新作' },
  { k: 'missing_old', l: '历史缺片' },
  { k: 'wanted', l: '想看' }
];

/**
 * 零配置多源演员发售雷达（影院画报浏览版）：
 *  - 多页完整履历扫描（AVBase 结构化 JSON + JavDB 直连 ID），准确统计已入库与缺片进度；
 *  - 2 列沉浸画报网格：高清封面为主视觉，左上角发光状态徽章、右下角发售日与片长，底部极简操作条；
 *  - 实时同步状态与失败诊断横幅：正常时自动收为极细一行，同步中或异常时自动展开。
 */
@Entry
@Component
struct RadarPage {
  @State loading: boolean = true;
  @State syncing: boolean = false;
  @State syncState: RadarSyncState | undefined = undefined;
  @State providers: RadarProviderHealth[] = [];
  @State tab: string = 'all';
  @State actorId: number = 0;
  @State follows: RadarFollow[] = [];
  @State tabCounts: RadarTabCounts = {};
  @State items: RadarItem[] = [];
  @State noiseItems: RadarItem[] = [];
  @State noiseCount: number = 0;
  @State showNoise: boolean = false;
  @State previewItem: RadarItem | undefined = undefined;
  @State toast: string = '';
  @StorageProp('amaneTopInset') topInset: number = 30;
  private pollTimer: number = -1;

  aboutToAppear(): void {
    setPageFullScreen(getContext(this), true);
    this.load();
  }

  aboutToDisappear(): void {
    this.stopPoll();
  }

  private stopPoll(): void {
    if (this.pollTimer >= 0) {
      clearTimeout(this.pollTimer);
      this.pollTimer = -1;
    }
  }

  private flash(msg: string): void {
    this.toast = msg;
    setTimeout(() => {
      this.toast = '';
    }, 2000);
  }

  private async load(): Promise<void> {
    if (!Store.I.ready) {
      this.loading = false;
      return;
    }
    try {
      const qs: string = `?tab=${encodeURIComponent(this.tab)}` + (this.actorId > 0 ? `&actor_id=${this.actorId}` : '');
      const raw: string = await httpGet(`${Store.I.user}/api/user/radar${qs}`, Store.I.token);
      const data = JSON.parse(raw) as RadarResp;
      this.syncing = data.syncing === true || (data.sync_state !== undefined && data.sync_state.running === true);
      this.syncState = data.sync_state;
      this.providers = Array.isArray(data.providers) ? data.providers : [];
      this.follows = Array.isArray(data.follows) ? data.follows : [];
      this.tabCounts = data.tab_counts !== undefined ? data.tab_counts : {};
      this.items = Array.isArray(data.items) ? data.items : [];
      this.noiseItems = Array.isArray(data.noise_items) ? data.noise_items : [];
      this.noiseCount = Number(data.noise_count || 0);
      this.stopPoll();
      if (this.syncing) {
        this.pollTimer = setTimeout(() => {
          this.load();
        }, 1800);
      }
    } catch (e) {
      this.flash('加载雷达失败，请检查服务端连接');
    }
    this.loading = false;
  }

  private async triggerSync(mode: string = 'incremental'): Promise<void> {
    if (this.syncing) {
      return;
    }
    this.syncing = true;
    try {
      await httpPost(`${Store.I.user}/api/user/radar/sync`, Store.I.token,
        JSON.stringify({ actor_id: this.actorId, mode: mode }));
      this.stopPoll();
      this.pollTimer = setTimeout(() => {
        this.load();
      }, 1100);
    } catch (e) {
      this.syncing = false;
      this.flash('同步触发失败');
    }
  }

  private tabCountOf(k: string): number {
    if (k === 'all') {
      return Number(this.tabCounts.all || 0);
    }
    if (k === 'upcoming') {
      return Number(this.tabCounts.upcoming || 0);
    }
    if (k === 'missing_new') {
      return Number(this.tabCounts.missing_new || 0);
    }
    if (k === 'missing_old') {
      return Number(this.tabCounts.missing_old || 0);
    }
    if (k === 'wanted') {
      return Number(this.tabCounts.wanted || 0);
    }
    return 0;
  }

  private async setState(num: string, st: string): Promise<void> {
    try {
      await httpPost(`${Store.I.user}/api/user/radar/state`, Store.I.token,
        JSON.stringify({ number: num, state: st }));
      this.flash(st === 'wanted' ? '已加入想看' : (st === 'ignored' ? '已忽略' : (st === 'legit' ? '已还原为正片' : '已取消想看')));
      this.load();
    } catch (e) {
      this.flash('状态更新失败');
    }
  }

  private copyNumber(num: string): void {
    try {
      const data = pasteboard.createData(pasteboard.MIMETYPE_TEXT_PLAIN, num);
      pasteboard.getSystemPasteboard().setDataSync(data);
      this.flash(`已复制 ${num}`);
    } catch (e) {
      this.flash(`番号：${num}`);
    }
  }

  private bucketLabel(b: string): string {
    if (b === 'upcoming') {
      return '即将发售';
    }
    if (b === 'missing_new') {
      return '新作未收';
    }
    if (b === 'missing_old') {
      return '待补档';
    }
    return '已入库';
  }

  private bucketBg(b: string): string {
    if (b === 'upcoming') {
      return '#CC7C5CFF';
    }
    if (b === 'missing_new') {
      return '#CCFF4F8B';
    }
    return '#A612121A';
  }

  private selectedFollow(): RadarFollow | undefined {
    if (this.actorId <= 0) {
      return undefined;
    }
    for (let i = 0; i < this.follows.length; i++) {
      if (this.follows[i].actor_id === this.actorId) {
        return this.follows[i];
      }
    }
    return undefined;
  }

  private hasAnyError(): boolean {
    if (this.syncState !== undefined && this.syncState.last_status === 'error') {
      return true;
    }
    const sel = this.selectedFollow();
    if (sel !== undefined && sel.last_status === 'error') {
      return true;
    }
    for (let i = 0; i < this.follows.length; i++) {
      if (this.follows[i].last_status === 'error') {
        return true;
      }
    }
    return false;
  }

  private diagnosticSummary(): string {
    if (this.syncing) {
      if (this.syncState !== undefined && this.syncState.last_message.length > 0) {
        return this.syncState.last_message;
      }
      return '正在多页深度扫描关注演员完整履历…';
    }
    const sel = this.selectedFollow();
    if (sel !== undefined) {
      if (sel.last_status === 'error') {
        return `${sel.actor_name} 同步失败：${sel.last_error || '数据源不可达'}`;
      }
      if (sel.last_status === 'ok') {
        const miss: number = Math.max(0, sel.total_count - sel.owned_count);
        return `${sel.actor_name} · 正片已收 ${sel.owned_count}/${sel.total_count} 部 · 缺 ${miss} 部`;
      }
      return `${sel.actor_name} 尚未同步，点右上角「同步」开始检索`;
    }
    if (this.syncState !== undefined && this.syncState.last_message.length > 0) {
      return this.syncState.last_message;
    }
    for (let i = 0; i < this.follows.length; i++) {
      if (this.follows[i].last_status === 'error') {
        return `${this.follows[i].actor_name}：${this.follows[i].last_error || '数据源不可达'}`;
      }
    }
    return `共追踪 ${this.follows.length} 位演员 · 当前筛选 ${this.items.length} 部缺片`;
  }

  private progressPct(f: RadarFollow): number {
    if (f.total_count <= 0) {
      return 0;
    }
    return Math.min(100, Math.round((f.owned_count * 100) / f.total_count));
  }

  @Builder
  StatusBanner() {
    if (this.follows.length > 0) {
      if (this.syncing || this.hasAnyError()) {
        Column({ space: 6 }) {
          Row({ space: 8 }) {
            if (this.syncing) {
              LoadingProgress().width(14).height(14).color(Theme.ACCENT)
            } else {
              Text('!').fontSize(11).fontWeight(FontWeight.Bold).fontColor('#FF7875')
            }
            Text(this.diagnosticSummary())
              .fontSize(11.5)
              .fontColor(this.syncing ? Theme.TEXT : '#FFB3B3')
              .layoutWeight(1)
              .maxLines(2)
            if (!this.syncing && this.hasAnyError()) {
              Text('配置代理 ›')
                .fontSize(11)
                .fontWeight(FontWeight.Medium)
                .fontColor(Theme.ACCENT_INK)
                .padding({ left: 8, right: 8, top: 4, bottom: 4 })
                .backgroundColor('#24FFFFFF')
                .borderRadius(9)
                .onClick(() => {
                  router.pushUrl({ url: 'pages/SettingsAiPage' });
                })
            }
          }
          .width('100%')
          .alignItems(VerticalAlign.Center)

          if (!this.syncing && this.providers.length > 0) {
            Row({ space: 6 }) {
              ForEach(this.providers, (p: RadarProviderHealth) => {
                Text(`${p.provider}: ${p.in_cooldown ? `冷却(${p.cooldown_mins}m)` : (p.fail_count > 0 ? '异常' : '正常')}`)
                  .fontSize(9.5)
                  .fontColor(p.in_cooldown || p.fail_count > 0 ? '#FFB3B3' : '#9CE8C8')
                  .padding({ left: 7, right: 7, top: 2, bottom: 2 })
                  .backgroundColor('#1AFFFFFF')
                  .borderRadius(7)
              }, (p: RadarProviderHealth) => `ph-${p.provider}-${p.fail_count}-${p.in_cooldown ? 1 : 0}`)
            }.width('100%')
          }
        }
        .width('100%')
        .padding({ left: 12, right: 12, top: 8, bottom: 8 })
        .backgroundColor(this.syncing ? '#1F7C5CFF' : '#24FF4D4F')
        .border({ width: 0.6, color: this.syncing ? Theme.inkAlpha(0.4) : '#4DFF4D4F' })
        .borderRadius(12)
        .margin({ left: 14, right: 14, bottom: 8 })
      } else {
        // 正常状态收敛为极简轻透单行摘要
        Row({ space: 6 }) {
          Text('✦')
            .fontSize(10)
            .fontColor(Theme.ACCENT_INK)
          Text(this.diagnosticSummary())
            .fontSize(11)
            .fontColor(Theme.TEXT_DIM)
            .layoutWeight(1)
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
        }
        .width('100%')
        .padding({ left: 16, right: 16, bottom: 6 })
      }
    }
  }

  /** 双列画报级缺片卡片 */
  @Builder
  GalleryCard(it: RadarItem, isNoise: boolean) {
    Column({ space: 0 }) {
      Stack({ alignContent: Alignment.BottomStart }) {
        if (it.cover.length > 0) {
          Image(it.cover)
            .width('100%')
            .aspectRatio(1.48)
            .objectFit(ImageFit.Cover)
            .backgroundColor(Theme.BG_RAISED)
        } else {
          Column() {
            Text(it.number)
              .fontSize(12)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.TEXT_FAINT)
          }
          .width('100%')
          .aspectRatio(1.48)
          .backgroundColor(Theme.BG_RAISED)
          .justifyContent(FlexAlign.Center)
        }

        // 底部柔和渐暗
        Column()
          .width('100%')
          .height(52)
          .linearGradient({
            angle: 180,
            colors: [['#000B0B0F', 0], ['#D90B0B0F', 1]]
          })
          .hitTestBehavior(HitTestMode.None)

        // 左上角发光状态徽章
        Text(isNoise ? it.noise_reason : this.bucketLabel(it.bucket))
          .fontSize(9)
          .fontWeight(FontWeight.Medium)
          .fontColor(isNoise ? Theme.GOLD : '#FFFFFF')
          .padding({ left: 7, right: 7, top: 2.5, bottom: 2.5 })
          .backgroundColor(isNoise ? '#B3241C08' : this.bucketBg(it.bucket))
          .borderRadius(8)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .constraintSize({ maxWidth: '75%' })
          .position({ x: 7, y: 7 })

        // 右上角想看红心标记
        if (!isNoise && it.state === 'wanted') {
          Text('♥')
            .fontSize(11)
            .fontColor('#FF6B9D')
            .width(22)
            .height(22)
            .textAlign(TextAlign.Center)
            .backgroundColor('#A60B0B0F')
            .borderRadius(11)
            .position({ right: 7, y: 7 })
        }

        // 底部浮层：番号 + 发售日
        Row({ space: 6 }) {
          Text(it.number)
            .fontSize(11.5)
            .fontWeight(FontWeight.Bold)
            .fontColor('#FFFFFF')
            .fontFeature('"tnum" 1')
            .layoutWeight(1)
            .maxLines(1)
          if (it.release_date.length >= 7) {
            Text(it.release_date.substring(2))
              .fontSize(9.5)
              .fontColor('#CCFFFFFF')
              .fontFeature('"tnum" 1')
          }
        }
        .width('100%')
        .padding({ left: 8, right: 8, bottom: 6 })
      }
      .width('100%')
      .clip(true)
      .borderRadius({ topLeft: 13, topRight: 13 })

      // 卡片信息与极简操作底栏
      Column({ space: 6 }) {
        Text(it.title.length > 0 ? it.title : it.number)
          .fontSize(11.5)
          .fontColor(Theme.TEXT)
          .lineHeight(16)
          .maxLines(2)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .width('100%')
          .constraintSize({ minHeight: 32 })

        Row({ space: 4 }) {
          if (it.actor_name.length > 0 && this.actorId === 0) {
            Text(it.actor_name)
              .fontSize(9.5)
              .fontColor(Theme.TEXT_FAINT)
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
              .layoutWeight(1)
          } else if (it.runtime > 0) {
            Text(`${it.runtime} 分钟`)
              .fontSize(9.5)
              .fontColor(Theme.TEXT_FAINT)
              .layoutWeight(1)
          } else {
            Blank()
          }
          if (it.stills.length > 0) {
            Text(`${it.stills.length} 图`)
              .fontSize(9)
              .fontColor(Theme.ACCENT_INK)
          }
        }
        .width('100%')

        Row({ space: 5 }) {
          if (isNoise) {
            Text('标为正片')
              .fontSize(10)
              .fontWeight(FontWeight.Medium)
              .fontColor(Theme.ON_ACCENT)
              .layoutWeight(1)
              .textAlign(TextAlign.Center)
              .padding({ top: 5, bottom: 5 })
              .backgroundColor(Theme.ACCENT)
              .borderRadius(8)
              .onClick(() => { this.setState(it.number, 'legit'); })
          } else {
            Text(it.state === 'wanted' ? '♥ 想看' : '♡ 想看')
              .fontSize(10)
              .fontWeight(FontWeight.Medium)
              .fontColor(it.state === 'wanted' ? Theme.ON_ACCENT : Theme.TEXT)
              .layoutWeight(1)
              .textAlign(TextAlign.Center)
              .padding({ top: 5, bottom: 5 })
              .backgroundColor(it.state === 'wanted' ? Theme.ACCENT : '#22FFFFFF')
              .borderRadius(8)
              .onClick(() => { this.setState(it.number, it.state === 'wanted' ? 'new' : 'wanted'); })
          }
          Text('复制')
            .fontSize(10)
            .fontColor(Theme.TEXT_DIM)
            .padding({ left: 9, right: 9, top: 5, bottom: 5 })
            .backgroundColor('#18FFFFFF')
            .borderRadius(8)
            .onClick(() => { this.copyNumber(it.number); })
          Text('✕')
            .fontSize(10)
            .fontColor(Theme.TEXT_FAINT)
            .padding({ left: 7, right: 7, top: 5, bottom: 5 })
            .backgroundColor('#12FFFFFF')
            .borderRadius(8)
            .onClick(() => { this.setState(it.number, 'ignored'); })
        }
        .width('100%')
      }
      .width('100%')
      .padding({ left: 9, right: 9, top: 8, bottom: 9 })
      .alignItems(HorizontalAlign.Start)
    }
    .width('48.5%')
    .margin({ bottom: 10 })
    .backgroundColor(Theme.CARD)
    .borderRadius(13)
    .border({ width: 0.6, color: it.state === 'wanted' ? Theme.inkAlpha(0.42) : '#1AFFFFFF' })
    .onClick(() => {
      this.previewItem = it;
    })
  }

  build() {
    Stack({ alignContent: Alignment.Bottom }) {
      Column() {
        // 顶栏
        Row({ space: 10 }) {
          GlassBack({ scrim: true })
          PageTitle({ text: '发售雷达', fs: 18 })
          Blank()
          if (!this.syncing) {
            Text('全量')
              .fontSize(11)
              .fontColor(Theme.TEXT_DIM)
              .padding({ left: 10, right: 10, top: 6, bottom: 6 })
              .backgroundColor('#18FFFFFF')
              .border({ width: 0.6, color: '#24FFFFFF' })
              .borderRadius(14)
              .onClick(() => {
                this.triggerSync('full');
              })
          }
          Row({ space: 5 }) {
            if (this.syncing) {
              LoadingProgress().width(13).height(13).color(Theme.ACCENT_INK)
            }
            Text(this.syncing ? '同步中…' : '增量更新')
              .fontSize(12)
              .fontWeight(FontWeight.Medium)
              .fontColor(Theme.ACCENT_INK)
          }
          .padding({ left: 12, right: 12, top: 6, bottom: 6 })
          .backgroundColor(Theme.accentAlpha(0.18))
          .border({ width: 0.6, color: Theme.inkAlpha(0.38) })
          .borderRadius(14)
          .onClick(() => {
            this.triggerSync('incremental');
          })
        }
        .width('100%')
        .padding({ left: 14, right: 14, top: this.topInset + 8, bottom: 8 })
        .alignItems(VerticalAlign.Center)

        // 关注演员进度卡横滑带
        if (this.follows.length > 0) {
          Scroll() {
            Row({ space: 8 }) {
              Column({ space: 2 }) {
                Text('全部追更')
                  .fontSize(11.5)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(this.actorId === 0 ? Theme.ON_ACCENT : Theme.TEXT)
                Text(`${this.follows.length} 位演员`)
                  .fontSize(9.5)
                  .fontColor(this.actorId === 0 ? Theme.ON_ACCENT : Theme.TEXT_FAINT)
              }
              .padding({ left: 12, right: 12, top: 7, bottom: 7 })
              .backgroundColor(this.actorId === 0 ? Theme.ACCENT : Theme.CARD)
              .border({ width: 0.6, color: this.actorId === 0 ? Theme.ACCENT : '#1CFFFFFF' })
              .borderRadius(12)
              .alignItems(HorizontalAlign.Start)
              .onClick(() => {
                this.actorId = 0;
                this.load();
              })

              ForEach(this.follows, (f: RadarFollow) => {
                Column({ space: 4 }) {
                  Row({ space: 5 }) {
                    if (f.last_status === 'error') {
                      Text('!').fontSize(10).fontWeight(FontWeight.Bold).fontColor('#FF7875')
                    }
                    Text(f.actor_name.length > 0 ? f.actor_name : `#${f.actor_id}`)
                      .fontSize(11.5)
                      .fontWeight(FontWeight.Medium)
                      .fontColor(this.actorId === f.actor_id ? Theme.ON_ACCENT : Theme.TEXT)
                    Text(`${f.owned_count}/${f.total_count}`)
                      .fontSize(10)
                      .fontColor(this.actorId === f.actor_id ? Theme.ON_ACCENT : Theme.ACCENT_INK)
                      .fontFeature('"tnum" 1')
                  }
                  // 迷你收集进度细条
                  Stack({ alignContent: Alignment.Start }) {
                    Column()
                      .width(86)
                      .height(3)
                      .borderRadius(2)
                      .backgroundColor(this.actorId === f.actor_id ? '#40FFFFFF' : '#24FFFFFF')
                    Column()
                      .width(`${this.progressPct(f)}%`)
                      .height(3)
                      .borderRadius(2)
                      .backgroundColor(this.actorId === f.actor_id ? '#FFFFFF' : Theme.ACCENT)
                  }
                  .width(86)
                  .height(3)
                }
                .padding({ left: 11, right: 11, top: 7, bottom: 7 })
                .backgroundColor(this.actorId === f.actor_id ? Theme.ACCENT : Theme.CARD)
                .border({ width: 0.6, color: this.actorId === f.actor_id ? Theme.ACCENT : '#1CFFFFFF' })
                .borderRadius(12)
                .alignItems(HorizontalAlign.Start)
                .onClick(() => {
                  this.actorId = f.actor_id;
                  this.load();
                })
              }, (f: RadarFollow) => `rf-${f.actor_id}-${this.actorId}-${f.owned_count}-${f.total_count}-${f.last_status || ''}`)
            }
            .padding({ left: 14, right: 14, bottom: 8 })
          }
          .scrollable(ScrollDirection.Horizontal)
          .scrollBar(BarState.Off)
          .width('100%')
        }

        // 实时状态 / 诊断条
        this.StatusBanner()

        // 分桶筛选胶囊行（带精确数量）
        Scroll() {
          Row({ space: 7 }) {
            ForEach(RADAR_TABS, (t: TabOpt) => {
              Text(this.tabCountOf(t.k) > 0 ? `${t.l} ${this.tabCountOf(t.k)}` : t.l)
                .fontSize(11.5)
                .fontWeight(this.tab === t.k ? FontWeight.Medium : FontWeight.Normal)
                .fontColor(this.tab === t.k ? Theme.ACCENT_INK : Theme.TEXT_DIM)
                .padding({ left: 12, right: 12, top: 6, bottom: 6 })
                .backgroundColor(this.tab === t.k ? Theme.accentAlpha(0.18) : '#14FFFFFF')
                .border({ width: 0.6, color: this.tab === t.k ? Theme.inkAlpha(0.4) : '#18FFFFFF' })
                .borderRadius(13)
                .onClick(() => {
                  this.tab = t.k;
                  this.load();
                })
            }, (t: TabOpt) => `rtab-${t.k}-${this.tab}-${this.tabCountOf(t.k)}`)
          }
          .padding({ left: 14, right: 14, bottom: 10 })
        }
        .scrollable(ScrollDirection.Horizontal)
        .scrollBar(BarState.Off)
        .width('100%')

        if (this.loading) {
          Column() {
            LoadingProgress().width(28).height(28).color(Theme.ACCENT)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else if (this.follows.length === 0) {
          Column({ space: 10 }) {
            Text('还没有开启追更的演员')
              .fontSize(14)
              .fontWeight(FontWeight.Medium)
              .fontColor(Theme.TEXT)
            Text('进入任意演员详情页点「+ 追更雷达」，即可自动扫描全履历新作与历史缺片')
              .fontSize(12)
              .fontColor(Theme.TEXT_DIM)
              .textAlign(TextAlign.Center)
              .padding({ left: 32, right: 32 })
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else {
          Scroll() {
            Column({ space: 10 }) {
              if (this.items.length === 0) {
                Text(this.syncing
                  ? '正在多页扫描履历并与本地片库比对，请稍候…'
                  : (this.hasAnyError()
                    ? '未能拉取到作品列表（详见上方红色原因提示）'
                    : '当前筛选下暂无缺片（已全部入库或归入下方合集过滤）'))
                  .fontSize(12)
                  .fontColor(Theme.TEXT_FAINT)
                  .width('100%')
                  .textAlign(TextAlign.Center)
                  .padding({ top: 40, bottom: 24 })
              } else {
                Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.SpaceBetween }) {
                  ForEach(this.items, (it: RadarItem) => {
                    this.GalleryCard(it, false)
                  }, (it: RadarItem) => `ri-${it.number}-${it.state}`)
                }
                .width('100%')
              }

              // 折叠区：已过滤的合集 / VR 噪音条目
              if (this.noiseCount > 0) {
                Column({ space: 10 }) {
                  Row() {
                    Text(`已自动过滤 ${this.noiseCount} 部合集 / VR（${this.showNoise ? '收起' : '展开核查'}）`)
                      .fontSize(11.5)
                      .fontColor(Theme.TEXT_DIM)
                    Blank()
                    Text(this.showNoise ? '▴' : '▾')
                      .fontSize(12)
                      .fontColor(Theme.TEXT_FAINT)
                  }
                  .width('100%')
                  .padding({ left: 12, right: 12, top: 10, bottom: 10 })
                  .backgroundColor('#14FFFFFF')
                  .borderRadius(12)
                  .onClick(() => {
                    this.showNoise = !this.showNoise;
                  })

                  if (this.showNoise) {
                    Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.SpaceBetween }) {
                      ForEach(this.noiseItems, (it: RadarItem) => {
                        this.GalleryCard(it, true)
                      }, (it: RadarItem) => `rn-${it.number}-${it.state}`)
                    }
                    .width('100%')
                  }
                }
                .width('100%')
                .margin({ top: 4 })
              }

              Blank().height(36)
            }
            .width('100%')
            .padding({ left: 14, right: 14 })
          }
          .layoutWeight(1)
          .scrollBar(BarState.Off)
        }
      }
      .width('100%')
      .height('100%')

      // 作品画报预览弹层
      if (this.previewItem !== undefined) {
        Column() {
          Column({ space: 12 }) {
            Row({ space: 8 }) {
              Text(this.previewItem.number)
                .fontSize(16)
                .fontWeight(FontWeight.Bold)
                .fontColor(Theme.ACCENT_INK)
                .fontFeature('"tnum" 1')
              if (this.previewItem.release_date.length > 0) {
                Text(this.previewItem.release_date)
                  .fontSize(11)
                  .fontColor(Theme.TEXT_DIM)
                  .fontFeature('"tnum" 1')
              }
              if (this.previewItem.runtime > 0) {
                Text(`${this.previewItem.runtime}m`)
                  .fontSize(11)
                  .fontColor(Theme.TEXT_FAINT)
              }
              Blank()
              SymbolGlyph($r('sys.symbol.xmark'))
                .fontSize(15)
                .fontColor([Theme.TEXT_DIM])
                .onClick(() => { this.previewItem = undefined; })
            }.width('100%')

            if (this.previewItem.cover.length > 0) {
              Image(this.previewItem.cover)
                .width('100%')
                .aspectRatio(1.48)
                .objectFit(ImageFit.Cover)
                .borderRadius(14)
            }
            Text(this.previewItem.title)
              .fontSize(13)
              .fontColor(Theme.TEXT)
              .lineHeight(19.5)
              .width('100%')
            if (this.previewItem.stills.length > 0) {
              Scroll() {
                Row({ space: 8 }) {
                  ForEach(this.previewItem.stills, (u: string, idx: number) => {
                    Image(u)
                      .width(156)
                      .height(98)
                      .objectFit(ImageFit.Cover)
                      .borderRadius(9)
                  }, (u: string, idx: number) => `rst-${idx}`)
                }
              }
              .scrollable(ScrollDirection.Horizontal)
              .scrollBar(BarState.Off)
              .width('100%')
            }
            Row({ space: 10 }) {
              Text(this.previewItem.state === 'wanted' ? '♥ 已标想看' : '♡ 加入想看')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor(Theme.ON_ACCENT)
                .layoutWeight(1)
                .textAlign(TextAlign.Center)
                .padding({ top: 11, bottom: 11 })
                .backgroundColor(Theme.ACCENT)
                .borderRadius(12)
                .onClick(() => {
                  const num = this.previewItem!.number;
                  const next = this.previewItem!.state === 'wanted' ? 'new' : 'wanted';
                  this.previewItem = undefined;
                  this.setState(num, next);
                })
              Text('复制番号')
                .fontSize(13)
                .fontColor(Theme.TEXT)
                .layoutWeight(1)
                .textAlign(TextAlign.Center)
                .padding({ top: 11, bottom: 11 })
                .backgroundColor('#24FFFFFF')
                .borderRadius(12)
                .onClick(() => {
                  this.copyNumber(this.previewItem!.number);
                })
            }.width('100%')
          }
          .width('100%')
          .padding(16)
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#EE111018')
          .borderRadius({ topLeft: 22, topRight: 22 })
          .border({ width: 0.75, color: '#2EFFFFFF' })
          .onClick(() => {})
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.End)
        .backgroundColor('#8C000000')
        .onClick(() => { this.previewItem = undefined; })
      }

      if (this.toast.length > 0) {
        Text(this.toast)
          .fontSize(12)
          .fontColor('#FFFFFF')
          .padding({ left: 16, right: 16, top: 9, bottom: 9 })
          .backgroundColor('#E614141C')
          .borderRadius(18)
          .margin({ bottom: 30 })
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
  }
}
