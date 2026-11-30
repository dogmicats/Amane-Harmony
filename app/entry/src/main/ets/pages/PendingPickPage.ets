import { curves, promptAction, router } from '@kit.ArkUI';
import { BusinessError } from '@kit.BasicServicesKit';
import { cachedBody, httpGet, httpPost } from '../common/Http';
import { cachePut } from '../common/PageCache';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { BuildConfig } from '../common/BuildConfig';
import { DetailParams, ItemDetail } from '../common/Types';
import { safeDetail } from '../common/Safe';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Haptics } from '../common/Haptics';
import { PendingDecidedRecord, PendingLaunchData, PendingQueue } from '../common/PendingQueue';
import { FacetMediaItem, FacetMediaList, safeFacetMediaList } from '../ext/facets/FacetTypes';
import { GlassBack } from '../view/GlassKit';
import { MarkBadges } from '../view/MarkBadges';

const PAGE_SIZE: number = 30;

interface PendingDecideBody {
  number: string;
  decision: string;
  target: string;
  metadata_id: number;
  source: string;
}

interface UndoEntry {
  item: FacetMediaItem;
  decision: string;
}

/**
 * 待下载快选卡片页（仅 self 通道）：类 Tinder 叠层速刷。
 *
 * 手势约定（严格按用户手感）：
 *   · 左滑 = 「要」（排入下载队列）
 *   · 右滑 = 「不要」（摘标签 + 写 CSV + 黑名单）
 *   · 上滑 = 切到下一部（暂不表态）
 *   · 下滑 = 回到上一部
 *   · 点击封面 = 进入详情页看完整剧照与简介（详情页点完要/不要回来自动剔除）
 */
@Entry
@Component
struct PendingPickPage {
  @StorageProp('amaneTopInset') topInset: number = 30;
  @StorageProp('amaneNavInset') navInset: number = 0;

  @State items: FacetMediaItem[] = [];
  @State curIndex: number = 0;
  /** 1-element 槽位数组，供 ForEach 按 id 精确重建前后卡，避免 @Builder 值传参锁死第一部。 */
  @State frontSlot: FacetMediaItem[] = [];
  @State backSlot: FacetMediaItem[] = [];
  @State ambientPoster: string = '';
  @State total: number = 0;
  @State title: string = '待下载快选';
  @State loading: boolean = false;
  @State loadingMore: boolean = false;
  @State hasMore: boolean = true;
  @State wantCount: number = 0;
  @State skipCount: number = 0;
  @State undoCount: number = 0;
  @State toast: string = '';
  /** 后台补全演员与剧照数后的触发器。 */
  @State metaTick: number = 0;

  /** 前卡拖拽状态。 */
  @State dragX: number = 0;
  @State dragY: number = 0;
  @State cardOpacity: number = 1;
  @State cardScale: number = 1;
  @State dragAxis: string = '';

  private kind: string = 'user_tag';
  private facetId: number = 0;
  private sortBy: string = 'release';
  private order: string = 'desc';
  private keyword: string = '';
  private subOnly: boolean = false;
  private mosaic: string = '';
  private askTarget: boolean = false;
  private extraOffset: number = 0;
  private animating: boolean = false;
  private lastVelX: number = 0;
  private lastVelY: number = 0;
  private decidedIds: Set<number> = new Set();
  private undoStack: UndoEntry[] = [];
  private actorMap: Map<number, string[]> = new Map();
  private stillsMap: Map<number, number> = new Map();
  private loadingMetaIds: Set<number> = new Set();

  aboutToAppear(): void {
    if (BuildConfig.CHANNEL === 'public') {
      router.back();
      return;
    }
    const launch: PendingLaunchData | undefined = PendingQueue.takeLaunch();
    if (launch !== undefined) {
      this.kind = launch.kind;
      this.facetId = launch.facetId;
      this.title = launch.title.length > 0 ? launch.title : '待下载快选';
      this.sortBy = launch.sortBy;
      this.order = launch.order;
      this.keyword = launch.keyword;
      this.subOnly = launch.subOnly;
      this.mosaic = launch.mosaic;
      this.total = launch.total;
      this.askTarget = launch.askTarget;
      this.items = launch.items.slice();
      this.hasMore = this.items.length < this.total;
      this.curIndex = 0;
      this.syncSlots();
      this.prefetchActorsAround(0);
      this.maybeLoadMore();
    } else {
      this.showToast('未读取到待选列表');
    }
  }

  onPageShow(): void {
    setPageFullScreen(getContext(this), true);
    // 同步用户在详情页里已经做过「要 / 不要」的片，避免回来重复刷到
    const done: PendingDecidedRecord[] = PendingQueue.drainDecided();
    if (done.length > 0) {
      const doneSet: Set<number> = new Set();
      for (let i = 0; i < done.length; i++) {
        doneSet.add(done[i].id);
        this.decidedIds.add(done[i].id);
        if (done[i].decision === 'want') {
          this.wantCount += 1;
        } else if (done[i].decision === 'skip') {
          this.skipCount += 1;
        }
      }
      const kept: FacetMediaItem[] = [];
      let removedBeforeCur: number = 0;
      for (let i = 0; i < this.items.length; i++) {
        if (doneSet.has(this.items[i].id)) {
          if (i < this.curIndex) {
            removedBeforeCur += 1;
          }
        } else {
          kept.push(this.items[i]);
        }
      }
      this.items = kept;
      this.curIndex = Math.max(0, Math.min(this.curIndex - removedBeforeCur, Math.max(0, this.items.length - 1)));
      if (this.total >= done.length) {
        this.total -= done.length;
      }
      this.syncSlots();
      this.resetCardTransform();
      this.prefetchActorsAround(this.curIndex);
      this.maybeLoadMore();
    }
  }

  private showToast(msg: string, duration: number = 1500): void {
    this.toast = msg;
    setTimeout(() => {
      if (this.toast === msg) {
        this.toast = '';
      }
    }, duration);
  }

  private currentItem(): FacetMediaItem | undefined {
    if (this.curIndex >= 0 && this.curIndex < this.items.length) {
      return this.items[this.curIndex];
    }
    return undefined;
  }

  private nextItem(): FacetMediaItem | undefined {
    const idx: number = this.curIndex + 1;
    if (idx >= 0 && idx < this.items.length) {
      return this.items[idx];
    }
    return undefined;
  }

  /** 同步前后卡槽位与背景海报，驱动 ForEach 按影片 id 重建卡片视图。 */
  private syncSlots(): void {
    const cur: FacetMediaItem | undefined = this.currentItem();
    const nxt: FacetMediaItem | undefined = this.nextItem();
    this.frontSlot = cur !== undefined ? [cur] : [];
    this.backSlot = nxt !== undefined ? [nxt] : [];
    this.ambientPoster = cur !== undefined ? cur.poster : '';
  }

  private actorsOf(id: number): string[] {
    // 读取 metaTick 让 ArkUI 订阅后台演员回填刷新
    if (this.metaTick < 0) {
      return [];
    }
    const list: string[] | undefined = this.actorMap.get(id);
    return list === undefined ? [] : list;
  }

  private stillsCountOf(id: number): number {
    if (this.metaTick < 0) {
      return 0;
    }
    const n: number | undefined = this.stillsMap.get(id);
    return n === undefined ? 0 : n;
  }

  /** 预取当前与后 3 张的演员与剧照数，同时暖好详情页缓存（点封面进详情秒开）。 */
  private prefetchActorsAround(start: number): void {
    const end: number = Math.min(this.items.length, start + 4);
    for (let i = start; i < end; i++) {
      const m: FacetMediaItem = this.items[i];
      if (m.id <= 0 || this.actorMap.has(m.id) || this.loadingMetaIds.has(m.id)) {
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
        this.actorMap.set(id, d.actors);
        this.stillsMap.set(id, d.stills.length);
        this.metaTick += 1;
        return;
      } catch (_e) {}
    }
    this.loadingMetaIds.add(id);
    httpGet(url, Store.I.token).then((text: string) => {
      cachePut(url, text, 1800000);
      const d: ItemDetail = safeDetail(JSON.parse(text) as ItemDetail);
      this.actorMap.set(id, d.actors);
      this.stillsMap.set(id, d.stills.length);
      this.metaTick += 1;
    }).catch(() => {
      this.actorMap.set(id, []);
    }).finally(() => {
      this.loadingMetaIds.delete(id);
    });
  }

  /** 剩余未刷不足 6 张时自动续拉下一页（考虑已摘标签导致的偏移前移并按 id 去重）。 */
  private maybeLoadMore(): void {
    const remain: number = this.items.length - this.curIndex;
    if (this.loadingMore || !this.hasMore || remain > 6 || this.facetId <= 0) {
      return;
    }
    this.loadingMore = true;
    const offset: number = this.items.length + this.extraOffset;
    const parts: string[] = [
      `offset=${offset}`,
      `limit=${PAGE_SIZE}`,
      `sort_by=${this.sortBy}`,
      `order=${this.order}`
    ];
    if (this.keyword.length > 0) {
      parts.push(`search=${encodeURIComponent(this.keyword)}`);
    }
    if (this.subOnly) {
      parts.push('has_subtitle=true');
    }
    if (this.mosaic.length > 0) {
      parts.push(`mosaic=${this.mosaic}`);
    }
    const url: string = `${Store.I.user}/api/user/facets/${this.kind}/${this.facetId}/media?` + parts.join('&');
    httpGet(url, Store.I.token).then((text: string) => {
      const r: FacetMediaList = safeFacetMediaList(JSON.parse(text) as FacetMediaList);
      const existing: Set<number> = new Set();
      for (let i = 0; i < this.items.length; i++) {
        existing.add(this.items[i].id);
      }
      const fresh: FacetMediaItem[] = [];
      for (let i = 0; i < r.items.length; i++) {
        const it: FacetMediaItem = r.items[i];
        if (!existing.has(it.id) && !this.decidedIds.has(it.id)) {
          fresh.push(it);
        }
      }
      if (fresh.length > 0) {
        this.items = this.items.concat(fresh);
        this.extraOffset = 0;
        this.syncSlots();
        this.prefetchActorsAround(this.curIndex);
      } else if (r.items.length >= PAGE_SIZE) {
        this.extraOffset += PAGE_SIZE;
      }
      this.total = Math.max(this.items.length, r.total);
      this.hasMore = r.items.length >= PAGE_SIZE && this.items.length < r.total;
    }).catch(() => {
      this.hasMore = false;
    }).finally(() => {
      this.loadingMore = false;
    });
  }

  private resetCardTransform(): void {
    this.dragX = 0;
    this.dragY = 0;
    this.dragAxis = '';
    this.cardOpacity = 1;
    this.cardScale = 1;
    this.animating = false;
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

  /** 上下滑切换影片（+1 下一部，-1 上一部），暂不表态。 */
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
      this.prefetchActorsAround(this.curIndex);
      this.maybeLoadMore();
    }, 185);
  }

  /** 触发「要 / 不要」决策：左飞 = 要，右飞 = 不要。 */
  private async triggerDecision(decision: string): Promise<void> {
    if (this.animating) {
      return;
    }
    const cur: FacetMediaItem | undefined = this.currentItem();
    if (cur === undefined) {
      return;
    }
    if (cur.number === undefined || cur.number === null || cur.number.length === 0) {
      this.showToast('这一条没有番号，无法标记');
      this.springBack();
      return;
    }
    let target: string = 'pojie';
    if (decision === 'want' && this.askTarget) {
      this.springBack();
      try {
        const r = await promptAction.showDialog({
          title: '存到哪个网盘目录？',
          message: `${cur.number} 进了下载队列后，115 会存到你选的目录`,
          buttons: [
            { text: '破解', color: Theme.ACCENT },
            { text: 'JAV', color: Theme.ACCENT }
          ]
        });
        if (r.index < 0) {
          return;
        }
        target = r.index === 1 ? 'jav' : 'pojie';
      } catch (_e) {
        return;
      }
    }

    this.animating = true;
    if (decision === 'want') {
      Haptics.tap();
    } else {
      Haptics.thud();
    }
    // 严格遵守：左滑 = 要（向左飞出 -460），右滑 = 不要（向右飞出 +460）
    const flyX: number = decision === 'want' ? -460 : 460;
    this.getUIContext().animateTo({ duration: 200, curve: Curve.EaseOut }, () => {
      this.dragX = flyX;
      this.dragY = 24;
      this.cardOpacity = 0;
    });

    const removeIdx: number = this.curIndex;
    setTimeout(() => {
      // 乐观移除当前卡，无缝切到下一张
      const nextList: FacetMediaItem[] = [];
      for (let i = 0; i < this.items.length; i++) {
        if (i !== removeIdx) {
          nextList.push(this.items[i]);
        }
      }
      this.items = nextList;
      if (this.curIndex >= this.items.length && this.items.length > 0) {
        this.curIndex = this.items.length - 1;
      }
      this.decidedIds.add(cur.id);
      if (this.total > 0) {
        this.total -= 1;
      }
      if (decision === 'want') {
        this.wantCount += 1;
      } else {
        this.skipCount += 1;
      }
      this.undoStack.push({ item: cur, decision: decision });
      this.undoCount = this.undoStack.length;
      this.syncSlots();

      // 背后卡弹起成前卡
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
      this.prefetchActorsAround(this.curIndex);
      this.maybeLoadMore();

      // 异步落库；失败则把卡片插回并提示
      this.commitDecision(cur, decision, target, removeIdx);
    }, 205);
  }

  private async commitDecision(item: FacetMediaItem, decision: string, target: string, origIdx: number): Promise<void> {
    try {
      const payload: PendingDecideBody = {
        number: item.number,
        decision: decision,
        target: target,
        metadata_id: item.id,
        source: 'swipe_pick'
      };
      await httpPost(`${Store.I.user}/api/user/pending/decide`, Store.I.token, JSON.stringify(payload));
      this.showToast(decision === 'want' ? `已要 · ${item.number}` : `已否 · ${item.number}`, 1100);
    } catch (err) {
      const e = err as BusinessError;
      // 回滚把卡片插回原位
      this.decidedIds.delete(item.id);
      const restored: FacetMediaItem[] = this.items.slice();
      const pos: number = Math.max(0, Math.min(origIdx, restored.length));
      restored.splice(pos, 0, item);
      this.items = restored;
      this.curIndex = pos;
      this.total += 1;
      this.syncSlots();
      if (decision === 'want' && this.wantCount > 0) {
        this.wantCount -= 1;
      } else if (decision === 'skip' && this.skipCount > 0) {
        this.skipCount -= 1;
      }
      this.showToast(e.code === 404 ? '服务端未启用待下载扩展' : `${item.number} 标记失败，已放回`, 2200);
    }
  }

  /** 撤回上一条决策：调服务端 /pending/restore 挂回标签，并把卡片弹回栈顶。 */
  private async undoLast(): Promise<void> {
    if (this.animating || this.undoStack.length === 0) {
      return;
    }
    const last: UndoEntry | undefined = this.undoStack.pop();
    this.undoCount = this.undoStack.length;
    if (last === undefined) {
      return;
    }
    try {
      await httpPost(`${Store.I.user}/api/user/pending/restore`, Store.I.token,
        JSON.stringify({ number: last.item.number }));
      this.decidedIds.delete(last.item.id);
      const nextList: FacetMediaItem[] = this.items.slice();
      const insertAt: number = Math.max(0, Math.min(this.curIndex, nextList.length));
      nextList.splice(insertAt, 0, last.item);
      this.items = nextList;
      this.curIndex = insertAt;
      this.total += 1;
      this.syncSlots();
      if (last.decision === 'want' && this.wantCount > 0) {
        this.wantCount -= 1;
      } else if (last.decision === 'skip' && this.skipCount > 0) {
        this.skipCount -= 1;
      }
      this.dragX = last.decision === 'want' ? -140 : 140;
      this.dragY = 0;
      this.cardOpacity = 0.2;
      this.getUIContext().animateTo({ curve: curves.springMotion(0.32, 0.84) }, () => {
        this.dragX = 0;
        this.cardOpacity = 1;
      });
      this.showToast(`已撤回 ${last.item.number}`, 1400);
    } catch (_err) {
      this.undoStack.push(last);
      this.undoCount = this.undoStack.length;
      this.showToast('撤回失败，请稍后到「记录」页还原', 2200);
    }
  }

  /** 点封面进影片详情页：把当前剩余待选队列一并带进去，详情页内也能连续要/不要。 */
  private openDetail(item: FacetMediaItem): void {
    if (this.animating || Math.abs(this.dragX) >= 6 || Math.abs(this.dragY) >= 6) {
      return;
    }
    const ids: number[] = [];
    for (let i = this.curIndex; i < this.items.length; i++) {
      ids.push(this.items[i].id);
    }
    PendingQueue.setQueue(ids, 0);
    const params: DetailParams = { id: item.id, pendingFlow: true };
    router.pushUrl({ url: 'pages/DetailPage', params: params });
  }

  /** 左滑「要」印章不透明度（0–1）。 */
  private wantStampAlpha(): number {
    if (this.dragAxis !== 'x' || this.dragX >= -14) {
      return 0;
    }
    return Math.min(1, Math.max(0, (-this.dragX - 14) / 86));
  }

  /** 右滑「不要」印章不透明度（0–1）。 */
  private skipStampAlpha(): number {
    if (this.dragAxis !== 'x' || this.dragX <= 14) {
      return 0;
    }
    return Math.min(1, Math.max(0, (this.dragX - 14) / 86));
  }

  /** 上下滑切卡提示不透明度（0–1）。 */
  private vertHintAlpha(): number {
    if (this.dragAxis !== 'y' || Math.abs(this.dragY) <= 18) {
      return 0;
    }
    return Math.min(1, Math.max(0, (Math.abs(this.dragY) - 18) / 68));
  }

  /** 背后卡随拖拽微微放大显露。 */
  private backCardScale(): number {
    const prog: number = Math.min(1, Math.max(Math.abs(this.dragX), Math.abs(this.dragY)) / 140);
    return 0.93 + 0.06 * prog;
  }

  private backCardOpacity(): number {
    const prog: number = Math.min(1, Math.max(Math.abs(this.dragX), Math.abs(this.dragY)) / 140);
    return 0.48 + 0.42 * prog;
  }

  private cardBorderColor(): string {
    if (this.wantStampAlpha() > 0.15) {
      return '#CC45B075';
    }
    if (this.skipStampAlpha() > 0.15) {
      return '#CCFF5A5A';
    }
    return '#28FFFFFF';
  }

  @Builder
  MovieCard(m: FacetMediaItem, isFront: boolean) {
    Stack({ alignContent: Alignment.BottomStart }) {
      // 完整大封面
      Image(Store.I.img(m.poster))
        .width('100%')
        .height('100%')
        .objectFit(ImageFit.Cover)
        .backgroundColor(Theme.CARD_HI)
        .alt($r('app.media.placeholder'))

      // 底部深色渐变托底：确保番号、标题、演员在任何亮色海报上都清晰可读
      Column()
        .width('100%')
        .height('54%')
        .linearGradient({
          angle: 180,
          colors: [['#00000000', 0.0], ['#8C0B0B10', 0.36], ['#E60B0B10', 0.74], ['#FA0B0B10', 1.0]]
        })
        .hitTestBehavior(HitTestMode.None)

      // 顶部状态角标（左：标贴 + 评分；右：点封面看详情提示）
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

      // 底部元信息区：番号 + 日期 + 标题 + 演员
      Column({ space: 8 }) {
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

        // 演员列表（后台自动预取，有则以玻璃胶囊展现）
        if (this.actorsOf(m.id).length > 0) {
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.person_2'))
              .fontSize(12)
              .fontColor([Theme.ACCENT_INK])
            Text(this.actorsOf(m.id).slice(0, 4).join(' · ') + (this.actorsOf(m.id).length > 4 ? ' 等' : ''))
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

      // 左滑「要」浮水印章
      if (isFront && this.wantStampAlpha() > 0.02) {
        Row() {
          Blank()
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.checkmark'))
              .fontSize(22)
              .fontColor(['#FFFFFF'])
            Text('要')
              .fontSize(26)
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
        .opacity(this.wantStampAlpha())
        .hitTestBehavior(HitTestMode.None)
      }

      // 右滑「不要」浮水印章
      if (isFront && this.skipStampAlpha() > 0.02) {
        Row() {
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.xmark'))
              .fontSize(20)
              .fontColor(['#FFFFFF'])
            Text('不要')
              .fontSize(26)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
          }
          .padding({ left: 18, right: 20, top: 10, bottom: 10 })
          .backgroundColor('#D9E04848')
          .border({ width: 2, color: '#B3FFFFFF' })
          .borderRadius(16)
          .rotate({ angle: -12 })
          Blank()
        }
        .width('100%')
        .padding({ left: 24 })
        .position({ x: 0, y: 76 })
        .opacity(this.skipStampAlpha())
        .hitTestBehavior(HitTestMode.None)
      }

      // 上下滑切换影片提示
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
      // 底层：当前海报的极淡模糊氛围光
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
              ? `第 ${this.curIndex + 1} / ${Math.max(this.items.length, this.total)} 部 · 要 ${this.wantCount} · 否 ${this.skipCount}`
              : `已处理 ${this.wantCount + this.skipCount} 部（要 ${this.wantCount} · 否 ${this.skipCount}）`)
              .fontSize(11)
              .fontColor(Theme.TEXT_DIM)
              .fontFeature('"tnum" 1')
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)

          Text('记录')
            .fontSize(11.5)
            .fontWeight(FontWeight.Medium)
            .fontColor(Theme.TEXT)
            .padding({ left: 11, right: 11, top: 6, bottom: 6 })
            .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
            .backgroundColor('#24FFFFFF')
            .border({ width: 0.5, color: '#33FFFFFF' })
            .borderRadius(Theme.R_PILL)
            .onClick(() => {
              router.pushUrl({ url: 'pages/PendingHistoryPage' });
            })
        }
        .width('100%')
        .padding({ left: 12, right: 14, top: this.topInset + 6, bottom: 10 })
        .alignItems(VerticalAlign.Center)

        // 中央卡片舞台
        if (this.frontSlot.length > 0) {
          Stack({ alignContent: Alignment.Center }) {
            // 背后预备卡（下一部，按 id 重建）
            if (this.backSlot.length > 0) {
              Column() {
                ForEach(this.backSlot, (m: FacetMediaItem) => {
                  this.MovieCard(m, false)
                }, (m: FacetMediaItem) => `back-${m.id}`)
              }
              .width('100%')
              .height('100%')
              .scale({ x: this.backCardScale(), y: this.backCardScale() })
              .translate({ y: 14 })
              .opacity(this.backCardOpacity())
              .hitTestBehavior(HitTestMode.None)
            }

            // 前景主卡（外层承载跟手拖拽与手势，内层 ForEach 按 id 重建新卡）
            Column() {
              ForEach(this.frontSlot, (m: FacetMediaItem) => {
                this.MovieCard(m, true)
              }, (m: FacetMediaItem) => `front-${m.id}`)
            }
            .width('100%')
            .height('100%')
            .translate({ x: this.dragX, y: this.dragY })
            .rotate({ angle: this.dragAxis === 'x' ? this.dragX / 24 : 0 })
            .scale({ x: this.cardScale, y: this.cardScale })
            .opacity(this.cardOpacity)
            .onClick(() => {
              const cur: FacetMediaItem | undefined = this.currentItem();
              if (cur !== undefined) {
                this.openDetail(cur);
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
                      this.triggerDecision('want');
                    } else if (this.dragX >= 85 || (this.lastVelX > 650 && this.dragX > 32)) {
                      this.triggerDecision('skip');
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

          // 底部快捷控制栏（按钮方位与手势方向一一对应：左=要，右=不要）
          Column({ space: 10 }) {
            Row({ space: 12 }) {
              // 左侧：← 要（对应左滑）
              Row({ space: 6 }) {
                Text('←')
                  .fontSize(13)
                  .fontColor(Theme.ON_ACCENT)
                  .opacity(0.85)
                SymbolGlyph($r('sys.symbol.checkmark'))
                  .fontSize(15)
                  .fontColor([Theme.ON_ACCENT])
                Text('要')
                  .fontSize(15)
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
                this.triggerDecision('want');
              })

              // 中左：撤回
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

              // 中右：切下一部（不表态）
              Column() {
                SymbolGlyph($r('sys.symbol.arrow_up'))
                  .fontSize(17)
                  .fontColor([Theme.TEXT])
              }
              .width(46)
              .height(46)
              .justifyContent(FlexAlign.Center)
              .alignItems(HorizontalAlign.Center)
              .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
              .backgroundColor('#22FFFFFF')
              .border({ width: 0.75, color: '#30FFFFFF' })
              .borderRadius(23)
              .onClick(() => {
                this.stepCard(1);
              })

              // 右侧：不要 →（对应右滑）
              Row({ space: 6 }) {
                SymbolGlyph($r('sys.symbol.xmark'))
                  .fontSize(14)
                  .fontColor(['#FFD6D6'])
                Text('不要')
                  .fontSize(15)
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
              .backgroundColor('#99D93B3B')
              .border({ width: 0.75, color: '#55FF8080' })
              .borderRadius(24)
              .onClick(() => {
                this.triggerDecision('skip');
              })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Text('左滑要 · 右滑不要 · 上下滑切换 · 点封面看详情')
              .fontSize(11)
              .fontColor(Theme.TEXT_FAINT)
              .width('100%')
              .textAlign(TextAlign.Center)
          }
          .width('100%')
          .padding({ left: 16, right: 16, bottom: Math.max(18, this.navInset + 12) })
        } else {
          // 全部刷完的收尾态
          Column({ space: 14 }) {
            SymbolGlyph($r('sys.symbol.checkmark_circle_fill'))
              .fontSize(48)
              .fontColor([Theme.ACCENT_INK])
            Text('这一批已经全部看完了')
              .fontSize(18)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.TEXT)
            Text(`本次共处理 ${this.wantCount + this.skipCount} 部：要 ${this.wantCount} 部 · 不要 ${this.skipCount} 部`)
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
              Text('查看记录')
                .fontSize(13)
                .fontColor(Theme.ACCENT_INK)
                .padding({ left: 16, right: 16, top: 10, bottom: 10 })
                .backgroundColor(Theme.accentAlpha(0.20))
                .border({ width: 0.75, color: Theme.inkAlpha(0.50) })
                .borderRadius(20)
                .onClick(() => {
                  router.pushUrl({ url: 'pages/PendingHistoryPage' });
                })
              Text('返回列表')
                .fontSize(13)
                .fontWeight(FontWeight.Medium)
                .fontColor(Theme.ON_ACCENT)
                .padding({ left: 18, right: 18, top: 10, bottom: 10 })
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

      // 轻反馈胶囊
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
  }
}
