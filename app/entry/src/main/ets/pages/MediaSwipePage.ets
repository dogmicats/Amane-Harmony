import { curves, router } from '@kit.ArkUI';
import { BusinessError } from '@kit.BasicServicesKit';
import { cachedBody, httpGet } from '../common/Http';
import { cachePut } from '../common/PageCache';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { BrowseResult, DetailParams, ItemDetail, MediaItem } from '../common/Types';
import { safeDetail, safeItems } from '../common/Safe';
import { posterItem } from '../common/Util';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Haptics } from '../common/Haptics';
import { BuildConfig } from '../common/BuildConfig';
import { MediaSwipeLaunch, SwipeSession } from '../common/SwipeSession';
import { addWatchLater, removeWatchLater } from '../ext/watchlater/WatchLaterApi';
import { FacetMediaItem, FacetMediaList, safeFacetMediaList } from '../ext/facets/FacetTypes';
import { GlassBack } from '../view/GlassKit';
import { MarkBadges } from '../view/MarkBadges';

interface MediaUndoEntry {
  item: MediaItem;
  action: string; // 'left' | 'right'
  atIndex: number;
}

/**
 * 影片快选卡片页（覆盖场景 #1 稍后再看清扫 / 全库选片 与 #5 每日推荐沉浸卡片）。
 *
 * 手势方向与 PendingPickPage 保持完全一致：
 *   · 左滑 = 正向动作（watch_later_clean: 保留；pick_to_watch/daily_rec: 加入稍后再看）
 *   · 右滑 = 负向动作（watch_later_clean: 移出稍后再看；pick_to_watch/daily_rec: 跳过/不感兴趣）
 *   · 上滑 = 下一部（暂不处理）
 *   · 下滑 = 上一部
 *   · 点击封面 = 进入详情页
 */
@Entry
@Component
struct MediaSwipePage {
  @StorageProp('amaneTopInset') topInset: number = 30;
  @StorageProp('amaneNavInset') navInset: number = 0;

  @State mode: string = 'pick_to_watch';
  @State title: string = '快选影片';
  @State items: MediaItem[] = [];
  @State curIndex: number = 0;
  @State frontSlot: MediaItem[] = [];
  @State backSlot: MediaItem[] = [];
  @State ambientPoster: string = '';
  @State total: number = 0;
  @State loadingMore: boolean = false;
  @State hasMore: boolean = false;
  @State leftCount: number = 0;
  @State rightCount: number = 0;
  @State undoCount: number = 0;
  @State toast: string = '';
  @State metaTick: number = 0;
  @State triageScope: string = 'undecided';
  @State switchingScope: boolean = false;
  @State showPurge: boolean = false;
  @State purgeTarget: MediaItem | undefined = undefined;

  @State dragX: number = 0;
  @State dragY: number = 0;
  @State cardOpacity: number = 1;
  @State cardScale: number = 1;
  @State dragAxis: string = '';

  private pageUrlTemplate: string = '';
  private pageKind: string = 'browse';
  private triageBaseUrl: string = '';
  private loadedOffset: number = 0;
  private animating: boolean = false;
  private lastVelX: number = 0;
  private lastVelY: number = 0;
  private reasons: Map<number, string> = new Map();
  private seenIds: Set<number> = new Set();
  private undoStack: MediaUndoEntry[] = [];
  private actorMap: Map<number, string[]> = new Map();
  private stillsMap: Map<number, number> = new Map();
  private loadingMetaIds: Set<number> = new Set();

  aboutToAppear(): void {
    const launch: MediaSwipeLaunch | undefined = SwipeSession.takeMediaLaunch();
    if (launch !== undefined) {
      this.mode = launch.mode;
      this.title = launch.title.length > 0 ? launch.title : '快选影片';
      this.items = launch.items.slice();
      this.total = Math.max(this.items.length, launch.total);
      this.loadedOffset = this.items.length;
      if (launch.reasons !== undefined) {
        this.reasons = launch.reasons;
      }
      this.pageUrlTemplate = launch.pageUrlTemplate === undefined ? '' : launch.pageUrlTemplate;
      this.pageKind = launch.pageKind === undefined || launch.pageKind.length === 0 ? 'browse' : launch.pageKind;
      this.triageBaseUrl = launch.triageBaseUrl === undefined ? '' : launch.triageBaseUrl;
      if (launch.triageScope !== undefined) {
        this.triageScope = launch.triageScope;
      }
      this.hasMore = this.pageUrlTemplate.length > 0 && this.items.length < this.total;
      for (let i = 0; i < this.items.length; i++) {
        this.seenIds.add(this.items[i].id);
        if (this.items[i].actors !== undefined && this.items[i].actors.length > 0) {
          this.actorMap.set(this.items[i].id, this.items[i].actors);
        }
      }
      this.curIndex = 0;
      this.syncSlots();
      this.prefetchMetaAround(0);
      if (this.mode === 'pojie_triage' && this.items.length === 0 && this.triageBaseUrl.length > 0) {
        this.switchTriageScope(this.triageScope);
      } else {
        this.maybeLoadMore();
      }
    } else {
      this.showToast('未读取到影片列表');
    }
  }

  onPageShow(): void {
    setPageFullScreen(getContext(this), true);
  }

  private showToast(msg: string, duration: number = 1400): void {
    this.toast = msg;
    setTimeout(() => {
      if (this.toast === msg) {
        this.toast = '';
      }
    }, duration);
  }

  private currentItem(): MediaItem | undefined {
    if (this.curIndex >= 0 && this.curIndex < this.items.length) {
      return this.items[this.curIndex];
    }
    return undefined;
  }

  private nextItem(): MediaItem | undefined {
    const idx: number = this.curIndex + 1;
    if (idx >= 0 && idx < this.items.length) {
      return this.items[idx];
    }
    return undefined;
  }

  private posterOf(m: MediaItem): string {
    return m.poster.length > 0 ? m.poster : m.fanart;
  }

  private syncSlots(): void {
    const cur: MediaItem | undefined = this.currentItem();
    const nxt: MediaItem | undefined = this.nextItem();
    this.frontSlot = cur !== undefined ? [cur] : [];
    this.backSlot = nxt !== undefined ? [nxt] : [];
    this.ambientPoster = cur !== undefined ? this.posterOf(cur) : '';
  }

  private reasonOf(m: MediaItem): string {
    const r: string | undefined = this.reasons.get(m.id);
    if (r !== undefined && r.length > 0) {
      return r;
    }
    if (m.reason_text !== undefined && m.reason_text.length > 0) {
      return m.reason_text;
    }
    return '';
  }

  private actorsOf(m: MediaItem): string[] {
    if (this.metaTick < 0) {
      return [];
    }
    const cached: string[] | undefined = this.actorMap.get(m.id);
    if (cached !== undefined && cached.length > 0) {
      return cached;
    }
    return m.actors !== undefined ? m.actors : [];
  }

  private stillsCountOf(id: number): number {
    if (this.metaTick < 0) {
      return 0;
    }
    const n: number | undefined = this.stillsMap.get(id);
    return n === undefined ? 0 : n;
  }

  private prefetchMetaAround(start: number): void {
    const end: number = Math.min(this.items.length, start + 4);
    for (let i = start; i < end; i++) {
      const m: MediaItem = this.items[i];
      if (m.id <= 0 || this.stillsMap.has(m.id) || this.loadingMetaIds.has(m.id)) {
        continue;
      }
      this.fetchMetaFor(m.id);
    }
  }

  private fetchMetaFor(id: number): void {
    const url: string = `${Store.I.user}/api/user/item/${id}`;
    const stale: string | undefined = cachedBody(url);
    if (stale !== undefined) {
      try {
        const d: ItemDetail = safeDetail(JSON.parse(stale) as ItemDetail);
        if (d.actors.length > 0) {
          this.actorMap.set(id, d.actors);
        }
        this.stillsMap.set(id, d.stills.length);
        this.metaTick += 1;
        return;
      } catch (_e) {}
    }
    this.loadingMetaIds.add(id);
    httpGet(url, Store.I.token).then((text: string) => {
      cachePut(url, text, 1800000);
      const d: ItemDetail = safeDetail(JSON.parse(text) as ItemDetail);
      if (d.actors.length > 0) {
        this.actorMap.set(id, d.actors);
      }
      this.stillsMap.set(id, d.stills.length);
      this.metaTick += 1;
    }).catch(() => {
      this.stillsMap.set(id, 0);
    }).finally(() => {
      this.loadingMetaIds.delete(id);
    });
  }

  private maybeLoadMore(): void {
    const remain: number = this.items.length - this.curIndex;
    if (this.loadingMore || !this.hasMore || remain > 6 || this.pageUrlTemplate.length === 0) {
      return;
    }
    this.loadingMore = true;
    const reqOffset: number = (this.mode === 'pojie_triage' && this.triageScope.length > 0)
      ? Math.max(0, this.items.length)
      : this.loadedOffset;
    const url: string = this.pageUrlTemplate.replace('{offset}', `${reqOffset}`);
    httpGet(url, Store.I.token).then((text: string) => {
      let incoming: MediaItem[] = [];
      let srvTotal: number = this.total;
      if (this.pageKind === 'facet') {
        const fl: FacetMediaList = safeFacetMediaList(JSON.parse(text) as FacetMediaList);
        srvTotal = fl.total;
        for (let i = 0; i < fl.items.length; i++) {
          const fm: FacetMediaItem = fl.items[i];
          incoming.push(posterItem(fm.id, fm.number, fm.title, fm.release, fm.poster, fm.score, fm.marks,
            fm.my_rating === undefined ? 0 : fm.my_rating));
        }
      } else {
        const br: BrowseResult = JSON.parse(text) as BrowseResult;
        incoming = safeItems(br.items);
        if (br.total !== undefined && br.total !== null) {
          srvTotal = br.total;
        }
      }
      this.loadedOffset += incoming.length;
      const fresh: MediaItem[] = [];
      for (let i = 0; i < incoming.length; i++) {
        const it: MediaItem = incoming[i];
        if (!this.seenIds.has(it.id)) {
          this.seenIds.add(it.id);
          fresh.push(it);
          if (it.actors !== undefined && it.actors.length > 0) {
            this.actorMap.set(it.id, it.actors);
          }
        }
      }
      if (fresh.length > 0) {
        this.items = this.items.concat(fresh);
        this.syncSlots();
        this.prefetchMetaAround(this.curIndex);
      }
      this.total = Math.max(this.items.length, srvTotal);
      this.hasMore = incoming.length > 0 && this.loadedOffset < srvTotal;
    }).catch(() => {
      this.hasMore = false;
    }).finally(() => {
      this.loadingMore = false;
    });
  }

  private springBack(): void {
    this.dragAxis = '';
    this.getUIContext().animateTo({ curve: curves.springMotion(0.32, 0.82) }, () => {
      this.dragX = 0;
      this.dragY = 0;
      this.cardOpacity = 1;
      this.cardScale = 1;
    });
  }

  private stepCard(delta: number): void {
    if (this.animating || this.items.length === 0) {
      return;
    }
    const target: number = this.curIndex + delta;
    if (target < 0) {
      this.showToast('已经是第一部了', 1000);
      this.springBack();
      return;
    }
    if (target >= this.items.length) {
      if (this.hasMore) {
        this.maybeLoadMore();
        this.showToast('正在加载更多…', 1000);
      } else {
        this.showToast('已经是最后一部了', 1000);
      }
      this.springBack();
      return;
    }
    this.animating = true;
    const flyY: number = delta > 0 ? -420 : 420;
    this.getUIContext().animateTo({ duration: 180, curve: Curve.EaseOut }, () => {
      this.dragY = flyY;
      this.cardOpacity = 0;
    });
    setTimeout(() => {
      this.curIndex = target;
      this.syncSlots();
      this.dragX = 0;
      this.dragY = delta > 0 ? 52 : -52;
      this.cardOpacity = 0.25;
      this.cardScale = 0.96;
      this.dragAxis = '';
      this.getUIContext().animateTo({ curve: curves.springMotion(0.34, 0.86) }, () => {
        this.dragY = 0;
        this.cardOpacity = 1;
        this.cardScale = 1;
      });
      this.animating = false;
      this.prefetchMetaAround(this.curIndex);
      this.maybeLoadMore();
    }, 185);
  }

  private async switchTriageScope(scope: string): Promise<void> {
    if (this.triageBaseUrl.length === 0 || this.switchingScope) {
      return;
    }
    this.triageScope = scope;
    this.switchingScope = true;
    const tpl: string = scope.length > 0
      ? this.triageBaseUrl
      : this.triageBaseUrl;
    this.pageUrlTemplate = tpl;
    try {
      const text: string = await httpGet(tpl.replace('{offset}', '0'), Store.I.token);
      const br: BrowseResult = JSON.parse(text) as BrowseResult;
      const list: MediaItem[] = safeItems(br.items);
      const srvTotal: number = br.total !== undefined && br.total !== null ? br.total : list.length;
      this.seenIds.clear();
      for (let i = 0; i < list.length; i++) {
        this.seenIds.add(list[i].id);
        if (list[i].actors !== undefined && list[i].actors.length > 0) {
          this.actorMap.set(list[i].id, list[i].actors);
        }
      }
      this.items = list;
      this.curIndex = 0;
      this.loadedOffset = list.length;
      this.total = Math.max(list.length, srvTotal);
      this.hasMore = list.length > 0 && list.length < this.total;
      this.syncSlots();
      this.prefetchMetaAround(0);
    } catch (_err) {
      this.showToast('切换范围失败', 1400);
    } finally {
      this.switchingScope = false;
    }
  }

  private onPurgeComplete(metadataDeleted: boolean): void {
    const target: MediaItem | undefined = this.purgeTarget;
    this.showPurge = false;
    this.purgeTarget = undefined;
    if (target === undefined) {
      return;
    }
    const label: string = target.number.length > 0 ? target.number : target.title;
    const nextList: MediaItem[] = [];
    for (let i = 0; i < this.items.length; i++) {
      if (this.items[i].id !== target.id) {
        nextList.push(this.items[i]);
      }
    }
    this.items = nextList;
    if (this.curIndex >= this.items.length && this.items.length > 0) {
      this.curIndex = this.items.length - 1;
    }
    if (this.total > 0) {
      this.total -= 1;
    }
    this.syncSlots();
    this.prefetchMetaAround(this.curIndex);
    this.maybeLoadMore();
    this.showToast(metadataDeleted
      ? `已删除文件与元数据 · ${label}`
      : `已删网盘副本（保留本地） · ${label}`, 1800);
  }

  private leftLabel(): string {
    if (this.mode === 'pojie_triage') {
      return '入库';
    }
    if (this.mode === 'watch_later_clean') {
      return '保留';
    }
    if (this.mode === 'daily_rec') {
      return '想看';
    }
    return '稍后看';
  }

  private rightLabel(): string {
    if (this.mode === 'pojie_triage') {
      return '暂跳过';
    }
    if (this.mode === 'watch_later_clean') {
      return '移出';
    }
    if (this.mode === 'daily_rec') {
      return '换一部';
    }
    return '跳过';
  }

  private triggerSwipe(side: string): void {
    if (this.animating) {
      return;
    }
    const cur: MediaItem | undefined = this.currentItem();
    if (cur === undefined) {
      return;
    }
    this.animating = true;
    if (side === 'left') {
      Haptics.tap();
    } else {
      Haptics.thud();
    }
    const flyX: number = side === 'left' ? -460 : 460;
    this.getUIContext().animateTo({ duration: 200, curve: Curve.EaseOut }, () => {
      this.dragX = flyX;
      this.dragY = 24;
      this.cardOpacity = 0;
    });

    const removeIdx: number = this.curIndex;
    setTimeout(() => {
      const nextList: MediaItem[] = [];
      for (let i = 0; i < this.items.length; i++) {
        if (i !== removeIdx) {
          nextList.push(this.items[i]);
        }
      }
      this.items = nextList;
      if (this.curIndex >= this.items.length && this.items.length > 0) {
        this.curIndex = this.items.length - 1;
      }
      if (this.total > 0) {
        this.total -= 1;
      }
      if (side === 'left') {
        this.leftCount += 1;
      } else {
        this.rightCount += 1;
      }
      this.undoStack.push({ item: cur, action: side, atIndex: removeIdx });
      this.undoCount = this.undoStack.length;
      this.syncSlots();

      this.dragX = 0;
      this.dragY = 12;
      this.cardScale = 0.94;
      this.cardOpacity = 0.65;
      this.dragAxis = '';
      this.getUIContext().animateTo({ curve: curves.springMotion(0.30, 0.84) }, () => {
        this.dragY = 0;
        this.cardScale = 1;
        this.cardOpacity = 1;
      });
      this.animating = false;
      this.prefetchMetaAround(this.curIndex);
      this.maybeLoadMore();

      this.commitAction(cur, side, removeIdx);
    }, 205);
  }

  private async commitAction(item: MediaItem, side: string, origIdx: number): Promise<void> {
    const label: string = item.number.length > 0 ? item.number : item.title;
    if (this.mode === 'watch_later_clean') {
      if (side === 'left') {
        this.showToast(`已保留 · ${label}`, 1000);
        return;
      }
      try {
        await removeWatchLater(item.id);
        this.showToast(`已移出稍后再看 · ${label}`, 1100);
      } catch (_err) {
        this.rollbackItem(item, side, origIdx, `移出失败，已放回 · ${label}`);
      }
      return;
    }
    // pick_to_watch / daily_rec：左滑加入稍后再看，右滑跳过
    if (side === 'right') {
      return;
    }
    try {
      await addWatchLater(item.id);
      this.showToast(`已加入稍后再看 · ${label}`, 1100);
    } catch (_err) {
      this.rollbackItem(item, side, origIdx, `加入失败，已放回 · ${label}`);
    }
  }

  private rollbackItem(item: MediaItem, side: string, origIdx: number, tip: string): void {
    const restored: MediaItem[] = this.items.slice();
    const pos: number = Math.max(0, Math.min(origIdx, restored.length));
    restored.splice(pos, 0, item);
    this.items = restored;
    this.curIndex = pos;
    this.total += 1;
    if (side === 'left' && this.leftCount > 0) {
      this.leftCount -= 1;
    } else if (side === 'right' && this.rightCount > 0) {
      this.rightCount -= 1;
    }
    this.syncSlots();
    this.showToast(tip, 2000);
  }

  private async undoLast(): Promise<void> {
    if (this.animating || this.undoStack.length === 0) {
      return;
    }
    const last: MediaUndoEntry | undefined = this.undoStack.pop();
    this.undoCount = this.undoStack.length;
    if (last === undefined) {
      return;
    }
    try {
    } catch (_e) {
      // 网络失败仍允许放回列表供用户重选
    }
    const nextList: MediaItem[] = this.items.slice();
    const insertAt: number = Math.max(0, Math.min(this.curIndex, nextList.length));
    nextList.splice(insertAt, 0, last.item);
    this.items = nextList;
    this.curIndex = insertAt;
    this.total += 1;
    if (last.action === 'left' && this.leftCount > 0) {
      this.leftCount -= 1;
    } else if (last.action === 'right' && this.rightCount > 0) {
      this.rightCount -= 1;
    }
    this.syncSlots();
    this.dragX = last.action === 'left' ? -140 : 140;
    this.dragY = 0;
    this.cardOpacity = 0.2;
    this.getUIContext().animateTo({ curve: curves.springMotion(0.32, 0.84) }, () => {
      this.dragX = 0;
      this.cardOpacity = 1;
    });
    const label: string = last.item.number.length > 0 ? last.item.number : last.item.title;
    this.showToast(`已撤回 · ${label}`, 1300);
  }

  private openDetail(item: MediaItem, autoplay: boolean = false): void {
    if (this.animating || Math.abs(this.dragX) >= 6 || Math.abs(this.dragY) >= 6) {
      return;
    }
    const params: DetailParams = autoplay ? { id: item.id, autoplay: true } : { id: item.id };
    router.pushUrl({ url: 'pages/DetailPage', params: params });
  }

  private leftStampAlpha(): number {
    if (this.dragAxis !== 'x' || this.dragX >= -14) {
      return 0;
    }
    return Math.min(1, Math.max(0, (-this.dragX - 14) / 86));
  }

  private rightStampAlpha(): number {
    if (this.dragAxis !== 'x' || this.dragX <= 14) {
      return 0;
    }
    return Math.min(1, Math.max(0, (this.dragX - 14) / 86));
  }

  private vertHintAlpha(): number {
    if (this.dragAxis !== 'y' || Math.abs(this.dragY) <= 18) {
      return 0;
    }
    return Math.min(1, Math.max(0, (Math.abs(this.dragY) - 18) / 68));
  }

  private backCardScale(): number {
    const prog: number = Math.min(1, Math.max(Math.abs(this.dragX), Math.abs(this.dragY)) / 140);
    return 0.93 + 0.06 * prog;
  }

  private backCardOpacity(): number {
    const prog: number = Math.min(1, Math.max(Math.abs(this.dragX), Math.abs(this.dragY)) / 140);
    return 0.48 + 0.42 * prog;
  }

  private cardBorderColor(): string {
    if (this.leftStampAlpha() > 0.15) {
      return '#CC45B075';
    }
    if (this.rightStampAlpha() > 0.15) {
      return this.mode === 'watch_later_clean' ? '#CCFF5A5A' : '#99FFFFFF';
    }
    return '#28FFFFFF';
  }

  @Builder
  MovieCard(m: MediaItem, isFront: boolean) {
    Stack({ alignContent: Alignment.BottomStart }) {
      Image(Store.I.img(this.posterOf(m)))
        .width('100%')
        .height('100%')
        .objectFit(ImageFit.Cover)
        .backgroundColor(Theme.CARD_HI)
        .alt($r('app.media.placeholder'))

      Column()
        .width('100%')
        .height('58%')
        .linearGradient({
          angle: 180,
          colors: [['#00000000', 0.0], ['#8C0B0B10', 0.34], ['#E60B0B10', 0.72], ['#FA0B0B10', 1.0]]
        })
        .hitTestBehavior(HitTestMode.None)

      // 顶部状态角标
      Row({ space: 6 }) {
        if (m.marks !== undefined && m.marks.length > 0) {
          MarkBadges({ marks: m.marks })
        }
        if (m.score > 0) {
          Text(`★ ${m.score.toFixed(1)}`)
            .fontSize(10.5)
            .fontWeight(FontWeight.Bold)
            .fontColor('#FFD580')
            .fontFeature('"tnum" 1')
            .padding({ left: 8, right: 8, top: 3.5, bottom: 3.5 })
            .backgroundColor('#8A000000')
            .border({ width: 0.5, color: '#30FFD580' })
            .borderRadius(Theme.R_PILL)
        }
        Blank()
        if (isFront) {
          Row({ space: 4 }) {
            Text(this.stillsCountOf(m.id) > 0 ? `${this.stillsCountOf(m.id)} 张剧照 · 详情` : '点封面看详情')
              .fontSize(10.5)
              .fontColor('#E6FFFFFF')
            Text('↗')
              .fontSize(11)
              .fontColor(Theme.ACCENT_INK)
          }
          .padding({ left: 10, right: 10, top: 4.5, bottom: 4.5 })
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#59000000')
          .border({ width: 0.5, color: '#33FFFFFF' })
          .borderRadius(Theme.R_PILL)
        }
      }
      .width('100%')
      .position({ x: 0, y: 0 })
      .padding({ left: 14, right: 14, top: 14 })
      .hitTestBehavior(HitTestMode.None)

      // 底部元信息区：推荐理由（若有）+ 番号 + 日期 + 标题 + 演员
      Column({ space: 8 }) {
        if (this.reasonOf(m).length > 0) {
          Row({ space: 6 }) {
            Text('今日推荐')
              .fontSize(10)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.ON_ACCENT)
              .padding({ left: 7, right: 7, top: 2.5, bottom: 2.5 })
              .linearGradient(Theme.ctaGradient())
              .borderRadius(6)
            Text(this.reasonOf(m))
              .fontSize(12)
              .fontWeight(FontWeight.Medium)
              .fontColor('#FFF3D6')
              .maxLines(2)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
              .layoutWeight(1)
          }
          .width('100%')
          .alignItems(VerticalAlign.Center)
          .padding({ left: 10, right: 10, top: 7, bottom: 7 })
          .backgroundColor('#B816121A')
          .border({ width: 0.75, color: Theme.inkAlpha(0.45) })
          .borderRadius(12)
        }

        Row({ space: 8 }) {
          if (m.number.length > 0) {
            Text(m.number)
              .fontSize(13)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.ACCENT_INK)
              .fontFeature('"tnum" 1')
              .padding({ left: 10, right: 10, top: 3.5, bottom: 3.5 })
              .backgroundColor(Theme.accentAlpha(0.24))
              .border({ width: 0.75, color: Theme.inkAlpha(0.55) })
              .borderRadius(8)
          }
          if (m.release.length > 0) {
            Text(m.release)
              .fontSize(11.5)
              .fontColor('#CCFFFFFF')
              .fontFeature('"tnum" 1')
          }
        }
        .width('100%')
        .alignItems(VerticalAlign.Center)

        Text(m.title.length > 0 ? m.title : m.number)
          .fontSize(17)
          .fontWeight(FontWeight.Bold)
          .fontColor('#FFFFFF')
          .lineHeight(23)
          .maxLines(2)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .textShadow({ radius: 8, color: '#80000000', offsetX: 0, offsetY: 1 })
          .width('100%')

        if (this.actorsOf(m).length > 0) {
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.person_2'))
              .fontSize(12)
              .fontColor([Theme.ACCENT_INK])
            Text(this.actorsOf(m).slice(0, 4).join(' · ') + (this.actorsOf(m).length > 4 ? ' 等' : ''))
              .fontSize(12.5)
              .fontWeight(FontWeight.Medium)
              .fontColor('#F0FFFFFF')
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
              .layoutWeight(1)
          }
          .width('100%')
          .alignItems(VerticalAlign.Center)
          .padding({ left: 10, right: 10, top: 6, bottom: 6 })
          .backgroundColor('#24FFFFFF')
          .border({ width: 0.5, color: '#2EFFFFFF' })
          .borderRadius(10)
        }
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
      .padding({ left: 16, right: 16, bottom: 18 })
      .hitTestBehavior(HitTestMode.None)

      // 左滑正向印章
      if (isFront && this.leftStampAlpha() > 0.02) {
        Row() {
          Blank()
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.bookmark_fill'))
              .fontSize(20)
              .fontColor(['#FFFFFF'])
            Text(this.leftLabel())
              .fontSize(24)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
          }
          .padding({ left: 18, right: 20, top: 10, bottom: 10 })
          .backgroundColor('#D92D9D62')
          .border({ width: 2, color: '#B3FFFFFF' })
          .borderRadius(16)
          .rotate({ angle: 12 })
        }
        .width('100%')
        .padding({ right: 24 })
        .position({ x: 0, y: 76 })
        .opacity(this.leftStampAlpha())
        .hitTestBehavior(HitTestMode.None)
      }

      // 右滑负向印章
      if (isFront && this.rightStampAlpha() > 0.02) {
        Row() {
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.xmark'))
              .fontSize(19)
              .fontColor(['#FFFFFF'])
            Text(this.rightLabel())
              .fontSize(24)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
          }
          .padding({ left: 18, right: 20, top: 10, bottom: 10 })
          .backgroundColor(this.mode === 'watch_later_clean' ? '#D9E04848' : '#CC3A3A44')
          .border({ width: 2, color: '#B3FFFFFF' })
          .borderRadius(16)
          .rotate({ angle: -12 })
          Blank()
        }
        .width('100%')
        .padding({ left: 24 })
        .position({ x: 0, y: 76 })
        .opacity(this.rightStampAlpha())
        .hitTestBehavior(HitTestMode.None)
      }

      // 上下滑切换提示
      if (isFront && this.vertHintAlpha() > 0.02) {
        Row() {
          Text(this.dragY < 0 ? '↑ 松手切下一部' : (this.curIndex > 0 ? '↓ 松手看上一部' : '已经是第一部'))
            .fontSize(13)
            .fontWeight(FontWeight.Medium)
            .fontColor('#FFFFFF')
            .padding({ left: 16, right: 16, top: 8, bottom: 8 })
            .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
            .backgroundColor('#B3000000')
            .border({ width: 0.75, color: '#40FFFFFF' })
            .borderRadius(Theme.R_PILL)
        }
        .width('100%')
        .justifyContent(FlexAlign.Center)
        .position({ x: 0, y: 84 })
        .opacity(this.vertHintAlpha())
        .hitTestBehavior(HitTestMode.None)
      }
    }
    .width('100%')
    .height('100%')
    .borderRadius(24)
    .clip(true)
    .backgroundColor(Theme.CARD)
    .border({ width: isFront ? 1.25 : 0.75, color: isFront ? this.cardBorderColor() : '#1AFFFFFF' })
    .shadow({ radius: isFront ? 28 : 12, color: '#99000000', offsetX: 0, offsetY: isFront ? 12 : 6 })
  }

  build() {
    Stack({ alignContent: Alignment.Top }) {
      if (this.ambientPoster.length > 0) {
        Image(Store.I.img(this.ambientPoster))
          .width('100%')
          .height('100%')
          .objectFit(ImageFit.Cover)
          .blur(48)
          .opacity(0.24)
      }
      Column()
        .width('100%')
        .height('100%')
        .linearGradient({
          angle: 180,
          colors: [['#CC0A0A0E', 0.0], ['#990A0A0E', 0.45], ['#F00A0A0E', 1.0]]
        })

      Column() {
        // 顶栏
        Row({ space: 10 }) {
          GlassBack({
            scrim: true,
            onTap: () => {
              router.back();
            }
          })

          Column({ space: 2 }) {
            Text(this.title)
              .fontSize(16)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.TEXT)
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
            Text(this.items.length > 0
              ? `第 ${this.curIndex + 1} / ${Math.max(this.items.length, this.total)} 部 · ${this.leftLabel()} ${this.leftCount} · ${this.rightLabel()} ${this.rightCount}`
              : `本次共刷 ${this.leftCount + this.rightCount} 部（${this.leftLabel()} ${this.leftCount} · ${this.rightLabel()} ${this.rightCount}）`)
              .fontSize(11)
              .fontColor(Theme.TEXT_DIM)
              .fontFeature('"tnum" 1')
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)

        }
        .width('100%')
        .padding({ left: 12, right: 14, top: this.topInset + 6, bottom: 10 })
        .alignItems(VerticalAlign.Center)


        // 中央卡片舞台
        if (this.frontSlot.length > 0) {
          Stack({ alignContent: Alignment.Center }) {
            if (this.backSlot.length > 0) {
              Column() {
                ForEach(this.backSlot, (m: MediaItem) => {
                  this.MovieCard(m, false)
                }, (m: MediaItem) => `back-${m.id}`)
              }
              .width('100%')
              .height('100%')
              .scale({ x: this.backCardScale(), y: this.backCardScale() })
              .translate({ y: 14 })
              .opacity(this.backCardOpacity())
              .hitTestBehavior(HitTestMode.None)
            }

            Column() {
              ForEach(this.frontSlot, (m: MediaItem) => {
                this.MovieCard(m, true)
              }, (m: MediaItem) => `front-${m.id}`)
            }
            .width('100%')
            .height('100%')
            .translate({ x: this.dragX, y: this.dragY })
            .rotate({ angle: this.dragAxis === 'x' ? this.dragX / 24 : 0 })
            .scale({ x: this.cardScale, y: this.cardScale })
            .opacity(this.cardOpacity)
            .onClick(() => {
              const cur: MediaItem | undefined = this.currentItem();
              if (cur !== undefined) {
                this.openDetail(cur, false);
              }
            })
            .gesture(
              PanGesture({ direction: PanDirection.All, distance: 6 })
                .onActionStart(() => {
                  if (this.animating) {
                    return;
                  }
                  this.dragAxis = '';
                  this.lastVelX = 0;
                  this.lastVelY = 0;
                })
                .onActionUpdate((ev: GestureEvent) => {
                  if (this.animating) {
                    return;
                  }
                  const ox: number = ev.offsetX;
                  const oy: number = ev.offsetY;
                  if (this.dragAxis.length === 0) {
                    if (Math.abs(ox) >= 6 || Math.abs(oy) >= 6) {
                      this.dragAxis = Math.abs(ox) >= Math.abs(oy) ? 'x' : 'y';
                    } else {
                      return;
                    }
                  }
                  this.lastVelX = ev.velocityX;
                  this.lastVelY = ev.velocityY;
                  if (this.dragAxis === 'x') {
                    this.dragX = ox;
                    this.dragY = oy * 0.14;
                  } else {
                    this.dragY = oy;
                    this.dragX = 0;
                  }
                })
                .onActionEnd(() => {
                  if (this.animating) {
                    return;
                  }
                  if (this.dragAxis === 'x') {
                    if (this.dragX <= -85 || (this.lastVelX < -650 && this.dragX < -32)) {
                      this.triggerSwipe('left');
                    } else if (this.dragX >= 85 || (this.lastVelX > 650 && this.dragX > 32)) {
                      this.triggerSwipe('right');
                    } else {
                      this.springBack();
                    }
                  } else if (this.dragAxis === 'y') {
                    if (this.dragY <= -75 || (this.lastVelY < -600 && this.dragY < -28)) {
                      this.stepCard(1);
                    } else if (this.dragY >= 75 || (this.lastVelY > 600 && this.dragY > 28)) {
                      this.stepCard(-1);
                    } else {
                      this.springBack();
                    }
                  } else {
                    this.springBack();
                  }
                })
                .onActionCancel(() => {
                  if (!this.animating) {
                    this.springBack();
                  }
                })
            )
          }
          .width('100%')
          .layoutWeight(1)
          .padding({ left: 16, right: 16, top: 4, bottom: 14 })

          // 底部快捷栏
          Column({ space: 10 }) {
            Row({ space: 12 }) {
              // 左侧：正向动作（对应左滑）
              Row({ space: 5 }) {
                Text('←')
                  .fontSize(13)
                  .fontColor(Theme.ON_ACCENT)
                  .opacity(0.85)
                SymbolGlyph($r('sys.symbol.bookmark_fill'))
                  .fontSize(14)
                  .fontColor([Theme.ON_ACCENT])
                Text(this.leftLabel())
                  .fontSize(14.5)
                  .fontWeight(FontWeight.Bold)
                  .fontColor(Theme.ON_ACCENT)
              }
              .layoutWeight(1)
              .height(48)
              .justifyContent(FlexAlign.Center)
              .alignItems(VerticalAlign.Center)
              .backgroundColor(Color.Transparent)
              .linearGradient(Theme.ctaGradient())
              .border({ width: 0.75, color: '#38FFFFFF' })
              .borderRadius(24)
              .shadow({ radius: 14, color: Theme.accentAlpha(0.36), offsetX: 0, offsetY: 4 })
              .onClick(() => {
                this.triggerSwipe('left');
              })

              // 撤回
              Column() {
                SymbolGlyph($r('sys.symbol.arrow_counterclockwise'))
                  .fontSize(17)
                  .fontColor([this.undoCount > 0 ? Theme.TEXT : Theme.TEXT_FAINT])
              }
              .width(46)
              .height(46)
              .justifyContent(FlexAlign.Center)
              .alignItems(HorizontalAlign.Center)
              .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
              .backgroundColor(this.undoCount > 0 ? '#26FFFFFF' : '#12FFFFFF')
              .border({ width: 0.75, color: this.undoCount > 0 ? '#38FFFFFF' : '#1AFFFFFF' })
              .borderRadius(23)
              .onClick(() => {
                this.undoLast();
              })

              // 稍后再看清扫模式：一键开播；其余模式：切下一部

              // 右侧：负向动作（对应右滑）
              Row({ space: 5 }) {
                SymbolGlyph($r('sys.symbol.xmark'))
                  .fontSize(14)
                  .fontColor([this.mode === 'watch_later_clean' ? '#FFD6D6' : '#E6FFFFFF'])
                Text(this.rightLabel())
                  .fontSize(14.5)
                  .fontWeight(FontWeight.Bold)
                  .fontColor('#FFFFFF')
                Text('→')
                  .fontSize(13)
                  .fontColor('#CCFFFFFF')
              }
              .layoutWeight(1)
              .height(48)
              .justifyContent(FlexAlign.Center)
              .alignItems(VerticalAlign.Center)
              .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
              .backgroundColor(this.mode === 'watch_later_clean' ? '#99D93B3B' : '#33FFFFFF')
              .border({ width: 0.75, color: this.mode === 'watch_later_clean' ? '#55FF8080' : '#38FFFFFF' })
              .borderRadius(24)
              .onClick(() => {
                this.triggerSwipe('right');
              })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Text(`左滑${this.leftLabel()} · 右滑${this.rightLabel()} · 上下滑切换 · 点封面看详情`)
              .fontSize(11)
              .fontColor(Theme.TEXT_FAINT)
              .width('100%')
              .textAlign(TextAlign.Center)
          }
          .width('100%')
          .padding({ left: 16, right: 16, bottom: Math.max(18, this.navInset + 12) })
        } else {
          Column({ space: 14 }) {
            SymbolGlyph($r('sys.symbol.checkmark_circle_fill'))
              .fontSize(48)
              .fontColor([Theme.ACCENT_INK])
            Text('这一批已经全部刷完了')
              .fontSize(18)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.TEXT)
            Text(`本次共刷 ${this.leftCount + this.rightCount} 部：${this.leftLabel()} ${this.leftCount} 部 · ${this.rightLabel()} ${this.rightCount} 部`)
              .fontSize(12.5)
              .fontColor(Theme.TEXT_DIM)
              .fontFeature('"tnum" 1')

            Row({ space: 10 }) {
              if (this.undoCount > 0) {
                Text('撤回上一部')
                  .fontSize(13)
                  .fontColor(Theme.TEXT)
                  .padding({ left: 16, right: 16, top: 10, bottom: 10 })
                  .backgroundColor(Theme.CARD_HI)
                  .border({ width: 0.5, color: '#26FFFFFF' })
                  .borderRadius(20)
                  .onClick(() => {
                    this.undoLast();
                  })
              }
              Text('返回')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor(Theme.ON_ACCENT)
                .padding({ left: 20, right: 20, top: 10, bottom: 10 })
                .backgroundColor(Color.Transparent)
                .linearGradient(Theme.ctaGradient())
                .border({ width: 0.75, color: '#38FFFFFF' })
                .borderRadius(20)
                .onClick(() => {
                  router.back();
                })
            }
            .padding({ top: 6 })
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
          .alignItems(HorizontalAlign.Center)
          .padding({ left: 24, right: 24, bottom: 60 })
        }
      }
      .width('100%')
      .height('100%')

      if (this.toast.length > 0) {
        Text(this.toast)
          .fontSize(12.5)
          .fontWeight(FontWeight.Medium)
          .fontColor('#FFFFFF')
          .padding({ left: 16, right: 16, top: 8, bottom: 8 })
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#CC14141A')
          .border({ width: 0.75, color: '#33FFFFFF' })
          .borderRadius(Theme.R_PILL)
          .margin({ top: this.topInset + 56 })
          .hitTestBehavior(HitTestMode.None)
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
    .expandSafeArea([SafeAreaType.SYSTEM], [SafeAreaEdge.TOP, SafeAreaEdge.BOTTOM])
    .bindSheet($$this.showPurge, this.PurgeSheet(), {
      height: SheetSize.FIT_CONTENT,
      dragBar: false,
      backgroundColor: Theme.BG,
      blurStyle: BlurStyle.COMPONENT_ULTRA_THICK
    })
  }

  @Builder
  PurgeSheet() {
  }
}
