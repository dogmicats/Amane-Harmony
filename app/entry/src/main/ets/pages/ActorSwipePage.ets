import { curves, router } from '@kit.ArkUI';
import { BusinessError } from '@kit.BasicServicesKit';
import { httpGet, httpPost } from '../common/Http';
import { Store } from '../common/Store';
import { Theme } from '../common/Theme';
import { PosterRef } from '../common/Types';
import { setPageFullScreen } from '../common/PageFullscreen';
import { Haptics } from '../common/Haptics';
import { ActorSwipeLaunch, SwipeSession } from '../common/SwipeSession';
import {
  ActorItem, ActorList, ActorMediaItem, ActorMediaList, ActorParams,
  safeActorList, safeActorMediaList
} from '../ext/actors/ActorTypes';
import { GlassBack } from '../view/GlassKit';

interface ActorUndoEntry {
  actor: ActorItem;
  action: string; // 'fav' | 'skip'
  prevFav: boolean;
}

/**
 * 演员速刷发现页（场景 #4）。
 *
 * 展示：演员大头像 + 姓名 + 年龄/罩杯/身高/三围/出生地 + 作品数 + 3 张代表作缩略海报。
 * 手势：
 *   · 左滑 = 收藏演员（POST /api/user/actors/:id/favorite）
 *   · 右滑 = 跳过
 *   · 上下滑 = 切下一位 / 回上一位
 *   · 点击封面 = 进入演员详情页
 */
@Entry
@Component
struct ActorSwipePage {
  @StorageProp('amaneTopInset') topInset: number = 30;
  @StorageProp('amaneNavInset') navInset: number = 0;

  @State title: string = '发现演员';
  @State items: ActorItem[] = [];
  @State curIndex: number = 0;
  @State frontSlot: ActorItem[] = [];
  @State backSlot: ActorItem[] = [];
  @State ambientAvatar: string = '';
  @State total: number = 0;
  @State loadingMore: boolean = false;
  @State hasMore: boolean = false;
  @State favCount: number = 0;
  @State skipCount: number = 0;
  @State undoCount: number = 0;
  @State toast: string = '';
  @State posterTick: number = 0;

  @State dragX: number = 0;
  @State dragY: number = 0;
  @State cardOpacity: number = 1;
  @State cardScale: number = 1;
  @State dragAxis: string = '';

  private pageUrlTemplate: string = '';
  private loadedOffset: number = 0;
  private animating: boolean = false;
  private lastVelX: number = 0;
  private lastVelY: number = 0;
  private seenIds: Set<number> = new Set();
  private undoStack: ActorUndoEntry[] = [];
  private postersMap: Map<number, PosterRef[]> = new Map();
  private loadingPosterIds: Set<number> = new Set();

  aboutToAppear(): void {
    const launch: ActorSwipeLaunch | undefined = SwipeSession.takeActorLaunch();
    if (launch !== undefined) {
      this.title = launch.title.length > 0 ? launch.title : '发现演员';
      this.items = launch.items.slice();
      this.total = Math.max(this.items.length, launch.total);
      this.loadedOffset = this.items.length;
      this.pageUrlTemplate = launch.pageUrlTemplate === undefined ? '' : launch.pageUrlTemplate;
      this.hasMore = this.pageUrlTemplate.length > 0 && this.items.length < this.total;
      for (let i = 0; i < this.items.length; i++) {
        const a: ActorItem = this.items[i];
        this.seenIds.add(a.id);
        if (a.posters !== undefined && a.posters.length > 0) {
          this.postersMap.set(a.id, a.posters.slice(0, 3));
        }
      }
      this.curIndex = 0;
      this.syncSlots();
      this.prefetchPostersAround(0);
      this.maybeLoadMore();
    } else {
      this.showToast('未读取到演员列表');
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

  private currentActor(): ActorItem | undefined {
    if (this.curIndex >= 0 && this.curIndex < this.items.length) {
      return this.items[this.curIndex];
    }
    return undefined;
  }

  private nextActor(): ActorItem | undefined {
    const idx: number = this.curIndex + 1;
    if (idx >= 0 && idx < this.items.length) {
      return this.items[idx];
    }
    return undefined;
  }

  private syncSlots(): void {
    const cur: ActorItem | undefined = this.currentActor();
    const nxt: ActorItem | undefined = this.nextActor();
    this.frontSlot = cur !== undefined ? [cur] : [];
    this.backSlot = nxt !== undefined ? [nxt] : [];
    this.ambientAvatar = cur !== undefined ? cur.avatar : '';
  }

  private postersOf(a: ActorItem): PosterRef[] {
    if (this.posterTick < 0) {
      return [];
    }
    const list: PosterRef[] | undefined = this.postersMap.get(a.id);
    if (list !== undefined) {
      return list;
    }
    return a.posters !== undefined ? a.posters.slice(0, 3) : [];
  }

  private prefetchPostersAround(start: number): void {
    const end: number = Math.min(this.items.length, start + 4);
    for (let i = start; i < end; i++) {
      const a: ActorItem = this.items[i];
      if (a.id <= 0 || this.postersMap.has(a.id) || this.loadingPosterIds.has(a.id)) {
        continue;
      }
      this.fetchActorPosters(a.id);
    }
  }

  private fetchActorPosters(actorId: number): void {
    this.loadingPosterIds.add(actorId);
    const url: string = `${Store.I.user}/api/user/actors/${actorId}/media?offset=0&limit=3&sort_by=release&order=desc`;
    httpGet(url, Store.I.token).then((text: string) => {
      const ml: ActorMediaList = safeActorMediaList(JSON.parse(text) as ActorMediaList);
      const refs: PosterRef[] = [];
      for (let i = 0; i < ml.items.length && refs.length < 3; i++) {
        const it: ActorMediaItem = ml.items[i];
        if (it.poster.length > 0) {
          refs.push({ id: it.id, url: it.poster });
        }
      }
      this.postersMap.set(actorId, refs);
      this.posterTick += 1;
    }).catch(() => {
      this.postersMap.set(actorId, []);
    }).finally(() => {
      this.loadingPosterIds.delete(actorId);
    });
  }

  private maybeLoadMore(): void {
    const remain: number = this.items.length - this.curIndex;
    if (this.loadingMore || !this.hasMore || remain > 6 || this.pageUrlTemplate.length === 0) {
      return;
    }
    this.loadingMore = true;
    const url: string = this.pageUrlTemplate.replace('{offset}', `${this.loadedOffset}`);
    httpGet(url, Store.I.token).then((text: string) => {
      const al: ActorList = safeActorList(JSON.parse(text) as ActorList);
      this.loadedOffset += al.items.length;
      const fresh: ActorItem[] = [];
      for (let i = 0; i < al.items.length; i++) {
        const a: ActorItem = al.items[i];
        if (!this.seenIds.has(a.id)) {
          this.seenIds.add(a.id);
          fresh.push(a);
          if (a.posters !== undefined && a.posters.length > 0) {
            this.postersMap.set(a.id, a.posters.slice(0, 3));
          }
        }
      }
      if (fresh.length > 0) {
        this.items = this.items.concat(fresh);
        this.syncSlots();
        this.prefetchPostersAround(this.curIndex);
      }
      this.total = Math.max(this.items.length, al.total);
      this.hasMore = al.items.length > 0 && this.loadedOffset < al.total;
    }).catch(() => {
      this.hasMore = false;
    }).finally(() => {
      this.loadingMore = false;
    });
  }

  private ageText(birthday: string): string {
    if (birthday.length < 4) {
      return '';
    }
    const y: number = Number(birthday.substring(0, 4));
    if (!isFinite(y) || y < 1940 || y > 2015) {
      return '';
    }
    const age: number = new Date().getFullYear() - y;
    return age > 10 && age < 90 ? `${age} 岁` : '';
  }

  private bwhText(a: ActorItem): string {
    if (a.bust > 0 && a.waist > 0 && a.hip > 0) {
      return `B${a.bust} · W${a.waist} · H${a.hip}`;
    }
    if (a.bust > 0) {
      return `胸围 ${a.bust}`;
    }
    return '';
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
      this.showToast('已经是第一位了', 1000);
      this.springBack();
      return;
    }
    if (target >= this.items.length) {
      if (this.hasMore) {
        this.maybeLoadMore();
        this.showToast('正在加载更多…', 1000);
      } else {
        this.showToast('已经是最后一位了', 1000);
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
      this.prefetchPostersAround(this.curIndex);
      this.maybeLoadMore();
    }, 185);
  }

  private triggerSwipe(action: string): void {
    if (this.animating) {
      return;
    }
    const cur: ActorItem | undefined = this.currentActor();
    if (cur === undefined) {
      return;
    }
    this.animating = true;
    if (action === 'fav') {
      Haptics.tap();
    } else {
      Haptics.thud();
    }
    const flyX: number = action === 'fav' ? -460 : 460;
    this.getUIContext().animateTo({ duration: 200, curve: Curve.EaseOut }, () => {
      this.dragX = flyX;
      this.dragY = 24;
      this.cardOpacity = 0;
    });

    const removeIdx: number = this.curIndex;
    const prevFav: boolean = cur.isFavorite;
    setTimeout(() => {
      const nextList: ActorItem[] = [];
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
      if (action === 'fav') {
        this.favCount += 1;
      } else {
        this.skipCount += 1;
      }
      this.undoStack.push({ actor: cur, action: action, prevFav: prevFav });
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
      this.prefetchPostersAround(this.curIndex);
      this.maybeLoadMore();

      if (action === 'fav') {
        this.commitFav(cur, removeIdx);
      }
    }, 205);
  }

  private async commitFav(actor: ActorItem, origIdx: number): Promise<void> {
    try {
      await httpPost(`${Store.I.user}/api/user/actors/${actor.id}/favorite`,
        Store.I.token, JSON.stringify({ favorite: true }));
      actor.isFavorite = true;
      SwipeSession.actorDirty = true;
      this.showToast(`已收藏 · ${actor.name}`, 1100);
    } catch (_err) {
      const restored: ActorItem[] = this.items.slice();
      const pos: number = Math.max(0, Math.min(origIdx, restored.length));
      restored.splice(pos, 0, actor);
      this.items = restored;
      this.curIndex = pos;
      this.total += 1;
      if (this.favCount > 0) {
        this.favCount -= 1;
      }
      this.syncSlots();
      this.showToast(`收藏失败，已放回 · ${actor.name}`, 2000);
    }
  }

  private async undoLast(): Promise<void> {
    if (this.animating || this.undoStack.length === 0) {
      return;
    }
    const last: ActorUndoEntry | undefined = this.undoStack.pop();
    this.undoCount = this.undoStack.length;
    if (last === undefined) {
      return;
    }
    if (last.action === 'fav' && !last.prevFav) {
      try {
        await httpPost(`${Store.I.user}/api/user/actors/${last.actor.id}/favorite`,
          Store.I.token, JSON.stringify({ favorite: false }));
        last.actor.isFavorite = false;
        SwipeSession.actorDirty = true;
      } catch (_err) {}
    }
    const nextList: ActorItem[] = this.items.slice();
    const insertAt: number = Math.max(0, Math.min(this.curIndex, nextList.length));
    nextList.splice(insertAt, 0, last.actor);
    this.items = nextList;
    this.curIndex = insertAt;
    this.total += 1;
    if (last.action === 'fav' && this.favCount > 0) {
      this.favCount -= 1;
    } else if (last.action === 'skip' && this.skipCount > 0) {
      this.skipCount -= 1;
    }
    this.syncSlots();
    this.dragX = last.action === 'fav' ? -140 : 140;
    this.dragY = 0;
    this.cardOpacity = 0.2;
    this.getUIContext().animateTo({ curve: curves.springMotion(0.32, 0.84) }, () => {
      this.dragX = 0;
      this.cardOpacity = 1;
    });
    this.showToast(`已撤回 · ${last.actor.name}`, 1300);
  }

  private openActorDetail(a: ActorItem): void {
    if (this.animating || Math.abs(this.dragX) >= 6 || Math.abs(this.dragY) >= 6) {
      return;
    }
    const params: ActorParams = { id: a.id, name: a.name };
    router.pushUrl({ url: 'ext/actors/ActorDetailPage', params: params });
  }

  private favStampAlpha(): number {
    if (this.dragAxis !== 'x' || this.dragX >= -14) {
      return 0;
    }
    return Math.min(1, Math.max(0, (-this.dragX - 14) / 86));
  }

  private skipStampAlpha(): number {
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
    if (this.favStampAlpha() > 0.15) {
      return Theme.inkAlpha(0.85);
    }
    if (this.skipStampAlpha() > 0.15) {
      return '#88FFFFFF';
    }
    return '#28FFFFFF';
  }

  @Builder
  ActorCard(a: ActorItem, isFront: boolean) {
    Stack({ alignContent: Alignment.BottomStart }) {
      if (a.avatar.length > 0) {
        Image(Store.I.img(a.avatar))
          .width('100%')
          .height('100%')
          .objectFit(ImageFit.Cover)
          .backgroundColor(Theme.CARD_HI)
          .alt($r('app.media.placeholder'))
      } else {
        Column() {
          Text(a.name.length > 0 ? a.name.substring(0, 1) : '?')
            .fontSize(72)
            .fontWeight(FontWeight.Bold)
            .fontColor(Theme.TEXT_FAINT)
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.Center)
        .alignItems(HorizontalAlign.Center)
        .backgroundColor(Theme.CARD_HI)
      }

      Column()
        .width('100%')
        .height('60%')
        .linearGradient({
          angle: 180,
          colors: [['#00000000', 0.0], ['#8A0B0B10', 0.32], ['#E60B0B10', 0.70], ['#FA0B0B10', 1.0]]
        })
        .hitTestBehavior(HitTestMode.None)

      // 顶部徽标（左：作品数 + 已收藏态；右：点封面看详情）
      Row({ space: 6 }) {
        Text(`${a.count} 部作品`)
          .fontSize(11)
          .fontWeight(FontWeight.Medium)
          .fontColor('#FFFFFF')
          .fontFeature('"tnum" 1')
          .padding({ left: 10, right: 10, top: 4.5, bottom: 4.5 })
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#66000000')
          .border({ width: 0.5, color: '#33FFFFFF' })
          .borderRadius(Theme.R_PILL)
        if (a.isFavorite) {
          Text('♥ 已收藏')
            .fontSize(10.5)
            .fontWeight(FontWeight.Bold)
            .fontColor(Theme.ON_ACCENT)
            .padding({ left: 9, right: 9, top: 4.5, bottom: 4.5 })
            .linearGradient(Theme.ctaGradient())
            .borderRadius(Theme.R_PILL)
        }
        Blank()
        if (isFront) {
          Row({ space: 4 }) {
            Text('点封面看详情')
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

      // 底部：姓名 + 身材/年龄胶囊 + 3 张代表作缩略图
      Column({ space: 9 }) {
        Row({ space: 8 }) {
          Text(a.name)
            .fontSize(23)
            .fontWeight(FontWeight.Bold)
            .fontColor('#FFFFFF')
            .textShadow({ radius: 10, color: '#80000000', offsetX: 0, offsetY: 1 })
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .layoutWeight(1)
          if (this.ageText(a.birthday).length > 0) {
            Text(this.ageText(a.birthday))
              .fontSize(12.5)
              .fontWeight(FontWeight.Medium)
              .fontColor('#E6FFFFFF')
              .fontFeature('"tnum" 1')
          }
        }
        .width('100%')
        .alignItems(VerticalAlign.Bottom)

        // 身材 / 出生地信息行
        Row({ space: 6 }) {
          if (a.cup.length > 0) {
            Text(`${a.cup} 罩杯`)
              .fontSize(11.5)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.ACCENT_INK)
              .padding({ left: 9, right: 9, top: 3.5, bottom: 3.5 })
              .backgroundColor(Theme.accentAlpha(0.24))
              .border({ width: 0.75, color: Theme.inkAlpha(0.55) })
              .borderRadius(8)
          }
          if (a.height > 0) {
            Text(`${a.height} cm`)
              .fontSize(11.5)
              .fontColor('#E6FFFFFF')
              .fontFeature('"tnum" 1')
              .padding({ left: 9, right: 9, top: 3.5, bottom: 3.5 })
              .backgroundColor('#26FFFFFF')
              .border({ width: 0.5, color: '#33FFFFFF' })
              .borderRadius(8)
          }
          if (this.bwhText(a).length > 0) {
            Text(this.bwhText(a))
              .fontSize(11.5)
              .fontColor('#E6FFFFFF')
              .fontFeature('"tnum" 1')
              .padding({ left: 9, right: 9, top: 3.5, bottom: 3.5 })
              .backgroundColor('#26FFFFFF')
              .border({ width: 0.5, color: '#33FFFFFF' })
              .borderRadius(8)
          }
          if (a.birthplace.length > 0 && this.bwhText(a).length === 0) {
            Text(a.birthplace)
              .fontSize(11.5)
              .fontColor('#CCFFFFFF')
              .maxLines(1)
              .textOverflow({ overflow: TextOverflow.Ellipsis })
          }
        }
        .width('100%')

        // 代表作缩略海报条（3 张）
        if (this.postersOf(a).length > 0) {
          Column({ space: 5 }) {
            Text('代表作')
              .fontSize(10.5)
              .fontColor('#B3FFFFFF')
            Row({ space: 8 }) {
              ForEach(this.postersOf(a), (p: PosterRef) => {
                Image(Store.I.img(p.url))
                  .width(56)
                  .height(78)
                  .objectFit(ImageFit.Cover)
                  .borderRadius(8)
                  .backgroundColor(Theme.CARD_HI)
                  .border({ width: 0.75, color: '#30FFFFFF' })
                  .alt($r('app.media.placeholder'))
              }, (p: PosterRef) => `ap-${a.id}-${p.id}`)
            }
          }
          .width('100%')
          .alignItems(HorizontalAlign.Start)
          .padding({ top: 2 })
        }
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
      .padding({ left: 16, right: 16, bottom: 18 })
      .hitTestBehavior(HitTestMode.None)

      // 左滑「收藏」印章
      if (isFront && this.favStampAlpha() > 0.02) {
        Row() {
          Blank()
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.heart_fill'))
              .fontSize(20)
              .fontColor(['#FFFFFF'])
            Text('收藏')
              .fontSize(24)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
          }
          .padding({ left: 18, right: 20, top: 10, bottom: 10 })
          .backgroundColor('#E0D94B7A')
          .border({ width: 2, color: '#B3FFFFFF' })
          .borderRadius(16)
          .rotate({ angle: 12 })
        }
        .width('100%')
        .padding({ right: 24 })
        .position({ x: 0, y: 76 })
        .opacity(this.favStampAlpha())
        .hitTestBehavior(HitTestMode.None)
      }

      // 右滑「跳过」印章
      if (isFront && this.skipStampAlpha() > 0.02) {
        Row() {
          Row({ space: 6 }) {
            SymbolGlyph($r('sys.symbol.xmark'))
              .fontSize(19)
              .fontColor(['#FFFFFF'])
            Text('跳过')
              .fontSize(24)
              .fontWeight(FontWeight.Bold)
              .fontColor('#FFFFFF')
          }
          .padding({ left: 18, right: 20, top: 10, bottom: 10 })
          .backgroundColor('#CC3A3A44')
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

      if (isFront && this.vertHintAlpha() > 0.02) {
        Row() {
          Text(this.dragY < 0 ? '↑ 松手切下一位' : (this.curIndex > 0 ? '↓ 松手看上一位' : '已经是第一位'))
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
      if (this.ambientAvatar.length > 0) {
        Image(Store.I.img(this.ambientAvatar))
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
              ? `第 ${this.curIndex + 1} / ${Math.max(this.items.length, this.total)} 位 · 收藏 ${this.favCount} · 跳过 ${this.skipCount}`
              : `本次共看 ${this.favCount + this.skipCount} 位（收藏 ${this.favCount} · 跳过 ${this.skipCount}）`)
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

        if (this.frontSlot.length > 0) {
          Stack({ alignContent: Alignment.Center }) {
            if (this.backSlot.length > 0) {
              Column() {
                ForEach(this.backSlot, (a: ActorItem) => {
                  this.ActorCard(a, false)
                }, (a: ActorItem) => `aback-${a.id}`)
              }
              .width('100%')
              .height('100%')
              .scale({ x: this.backCardScale(), y: this.backCardScale() })
              .translate({ y: 14 })
              .opacity(this.backCardOpacity())
              .hitTestBehavior(HitTestMode.None)
            }

            Column() {
              ForEach(this.frontSlot, (a: ActorItem) => {
                this.ActorCard(a, true)
              }, (a: ActorItem) => `afront-${a.id}`)
            }
            .width('100%')
            .height('100%')
            .translate({ x: this.dragX, y: this.dragY })
            .rotate({ angle: this.dragAxis === 'x' ? this.dragX / 24 : 0 })
            .scale({ x: this.cardScale, y: this.cardScale })
            .opacity(this.cardOpacity)
            .onClick(() => {
              const cur: ActorItem | undefined = this.currentActor();
              if (cur !== undefined) {
                this.openActorDetail(cur);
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
                      this.triggerSwipe('fav');
                    } else if (this.dragX >= 85 || (this.lastVelX > 650 && this.dragX > 32)) {
                      this.triggerSwipe('skip');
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

          Column({ space: 10 }) {
            Row({ space: 12 }) {
              Row({ space: 6 }) {
                Text('←')
                  .fontSize(13)
                  .fontColor(Theme.ON_ACCENT)
                  .opacity(0.85)
                SymbolGlyph($r('sys.symbol.heart_fill'))
                  .fontSize(14)
                  .fontColor([Theme.ON_ACCENT])
                Text('收藏')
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
                this.triggerSwipe('fav');
              })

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

              Row({ space: 6 }) {
                SymbolGlyph($r('sys.symbol.xmark'))
                  .fontSize(14)
                  .fontColor(['#E6FFFFFF'])
                Text('跳过')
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
              .backgroundColor('#33FFFFFF')
              .border({ width: 0.75, color: '#38FFFFFF' })
              .borderRadius(24)
              .onClick(() => {
                this.triggerSwipe('skip');
              })
            }
            .width('100%')
            .alignItems(VerticalAlign.Center)

            Text('左滑收藏 · 右滑跳过 · 上下滑切换 · 点封面看详情')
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
            Text('这一批演员已经看完啦')
              .fontSize(18)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.TEXT)
            Text(`本次共看 ${this.favCount + this.skipCount} 位：收藏 ${this.favCount} 位 · 跳过 ${this.skipCount} 位`)
              .fontSize(12.5)
              .fontColor(Theme.TEXT_DIM)
              .fontFeature('"tnum" 1')

            Row({ space: 10 }) {
              if (this.undoCount > 0) {
                Text('撤回上一位')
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
              Text('返回列表')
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
  }
}
