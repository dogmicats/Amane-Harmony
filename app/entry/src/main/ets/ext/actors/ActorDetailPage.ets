import { router } from '@kit.ArkUI';
import { setPageFullScreen } from '../../common/PageFullscreen';
import { BusinessError } from '@kit.BasicServicesKit';
import { fileIo } from '@kit.CoreFileKit';
import { photoAccessHelper } from '@kit.MediaLibraryKit';
import { util } from '@kit.ArkTS';
import { cachedBody, httpGet, httpPost } from '../../common/Http';
import { cachePut } from '../../common/PageCache';
import { Store } from '../../common/Store';
import { Theme } from '../../common/Theme';
import { rateColor, rateLabel, StarPick } from '../../common/RateStyle';
import { DetailParams, ItemDetail } from '../../common/Types';
import { posterItem } from '../../common/Util';
import { PosterCard } from '../../view/PosterCard';
import { StillsWall } from '../../view/StillsWall';
import { ContrastFlipCard, ContrastPair } from '../../view/ContrastFlipCard';
import { Haptics } from '../../common/Haptics';
import { GlassBack, GlassGlyph } from '../../view/GlassKit';
import { safeDetail } from '../../common/Safe';
import { BuildConfig } from '../../common/BuildConfig';
import {
  ActorDetail, ActorMediaItem, ActorMediaList, ActorParams, ActorStill, ActorStillList,
  emptyActorDetail, safeActorDetail, safeActorMediaList, safeActorStills
} from './ActorTypes';

const WORK_PAGE: number = 18;
/** 一屏摆几张剧照（两列 × 5 行）。 */
const STILL_COUNT: number = 10;
/** 一次抓一批存本地：换一批先轮换这批，不用等网络（服务端上限 36）。 */
const STILL_POOL: number = 30;

interface FetchResult {
  ok: boolean;
  added: number;
  total: number;
  note: string;
  items: string[];
  source: string;
}

interface WardrobeStill {
  still_key: string;
  url: string;
  portrait_url?: string;
  metadata_id: number;
  number: string;
  title: string;
  score: number;
}

interface WardrobeOutfit {
  name: string;
  count: number;
  film_count: number;
  cover: string;
  stills: WardrobeStill[];
}

interface WardrobeResp {
  ok: boolean;
  outfits: WardrobeOutfit[];
}

interface ActorSnsLink {
  platform: string;
  url: string;
  handle: string;
  verified: number;
}

interface ActorSnsResp {
  ok: boolean;
  links: ActorSnsLink[];
}

interface ContrastBoxResp {
  ok: boolean;
  has_external: boolean;
  pairs: ContrastPair[];
}

interface WebNavParams {
  url: string;
  title: string;
}

/** 全屏看写真（pages/ImageViewerPage）的入参。 */
interface ViewerParams {
  urls: string[];
  index: number;
  title: string;
}

/**
 * 公开扩展 actors：演员详情沉浸页。
 *
 * 用 List 而不是 Scroll 包 Grid：List 有 onReachEnd 可以自动续页，
 * 也避免 ArkUI 里嵌套滚动容器抢手势的问题。作品按「每 3 个一组」拆成
 * Row 渲染，宽度自适应不同屏幕，不需要给 Grid 硬算高度。
 */
interface ActorSeriesItem {
  id: number;
  name: string;
  count: number;
  poster: string;
}

/** 跳系列页用的参数（结构同 FacetParams，这里只用到三项）。 */
interface SeriesNav {
  kind: string;
  id: number;
  name: string;
}

@Entry
@Component
struct ActorDetailPage {
  @State data: ActorDetail = emptyActorDetail();
  @State works: ActorMediaItem[] = [];
  @State rows: ActorMediaItem[][] = [];
  @State total: number = 0;
  @State loading: boolean = true;
  @State loadingMore: boolean = false;
  @State expanded: boolean = false;
  @State stills: ActorStill[] = [];
  // 剧照瀑布流只吃 url 数组；点第 i 张要回到 stills[i]，所以两份同步维护
  @State stillUrls: string[] = [];
  // 比例必须走 @State：以前是普通字段，传给 StillsWall 的永远是空数组，
  // 于是首帧全按 3:2 铺、图片加载完再重排 —— 用户看到的就是「先方块后瀑布流」。
  @State stillRatios: number[] = [];
  /** 一次抓一批（STILL_POOL 张）存在本地，换一批先在这批里轮换 → 瞬时，不等网络。 */
  private pool: ActorStill[] = [];
  private poolRatios: number[] = [];
  private poolCursor: number = 0;
  @State zoomOn: boolean = false;
  @State zoomUrl: string = '';
  @State zoomScale: number = 0.94;
  @State zoomBlur: number = 18;
  @State zoomFade: number = 1;
  @State showPhotoWall: boolean = false;
  @State showAddPhoto: boolean = false;
  @State photoUrl: string = '';
  @State addingPhoto: boolean = false;
  @State fetchingPhoto: boolean = false;
  @State stillsLoading: boolean = false;
  /** 参演系列（服务端聚合，按参演片数倒序）。 */
  @State series: ActorSeriesItem[] = [];
  @State error: string = '';
  @State toast: string = '';
  /** 是否已收藏这位演员（旁挂 user.db；上游 actors 没有收藏列）。 */
  @State fav: boolean = false;
  @State favBusy: boolean = false;
  /** Phase 3a：发售雷达追更状态。 */
  @State radarFollow: boolean = false;
  @State radarOwned: number = 0;
  @State radarTotal: number = 0;
  @State radarBusy: boolean = false;
  /** Phase 4：演员「人设衣橱」横向入口与沉浸相册弹层。 */
  @State outfits: WardrobeOutfit[] = [];
  @State activeOutfit: WardrobeOutfit | undefined = undefined;
  @State outfitViewMode: string = 'stills';
  /** Phase 5c：官方 SNS 快捷跳转 & 反差翻卡盲盒。 */
  @State snsLinks: ActorSnsLink[] = [];
  @State contrastPairs: ContrastPair[] = [];
  @State contrastFlipped: boolean = false;
  @State contrastLoading: boolean = true;
  @State contrastFallback: boolean = false;
  private actorId: number = 0;
  private pendingName: string = '';

  aboutToAppear(): void {
    const p = router.getParams() as ActorParams;
    if (p !== undefined && p !== null) {
      this.actorId = Number(p.id);
      this.pendingName = p.name === undefined || p.name === null ? '' : p.name;
    }
    this.load();
    this.loadSeries();
    // 作品列表、雷达、衣橱、社媒、光影双面全部与主详情并行拉取，不再串行干等 /actors/{id} 返回！
    if (this.actorId > 0) {
      this.loadWorks(0, false);
      this.loadRadarState();
      this.loadWardrobe();
      this.loadSnsAndContrast();
    }
  }

  private async load(): Promise<void> {
    if (this.actorId <= 0) {
      this.error = '没有找到该演员的资料';
      this.loading = false;
      return;
    }
    const url: string = `${Store.I.user}/api/user/actors/${this.actorId}`;
    const stale: string | undefined = cachedBody(url);
    if (stale !== undefined) {
      try {
        this.data = safeActorDetail(JSON.parse(stale) as ActorDetail);
        this.fav = this.data.isFavorite;
        this.myStars = this.data.myRating === undefined ? 0 : this.data.myRating;
        this.loading = false;
      } catch (_ce) {}
    }
    try {
      const text: string = await httpGet(url, Store.I.token);
      this.data = safeActorDetail(JSON.parse(text) as ActorDetail);
      this.fav = this.data.isFavorite;
      this.myStars = this.data.myRating === undefined ? 0 : this.data.myRating;
      cachePut(url, text, 1800000);
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] actor detail: ${e.code} ${e.message}`);
      if (this.data.id <= 0) {
        this.error = '加载失败，点这里重试';
      }
      this.loading = false;
      return;
    }
    this.loading = false;
  }

  /**
   * 随机剧照墙：每张图带影片 id，点图直接跳对应影片详情。
   *
   * 「再抽一次」不再每次都等网络：一次抓 STILL_POOL 张（服务端连真实比例一起给），
   * 之后每点一次就在本地池里往后挪一格窗口，瞬时出图；池子用完才去抓下一批。
   * 因为比例是现成的，瀑布流首帧就是最终版式，不会先方块再跳位。
   */
  private async loadStills(fromRefresh: boolean = false): Promise<void> {
    if (this.actorId <= 0 || this.stillsLoading) {
      return;
    }
    // 池子里还有余量：直接轮换，零网络
    if (fromRefresh && this.pool.length >= this.poolCursor + STILL_COUNT) {
      this.showSlice(this.poolCursor);
      this.poolCursor += STILL_COUNT;
      return;
    }
    this.stillsLoading = true;
    try {
      const text: string = await httpGet(
        `${Store.I.user}/api/user/actors/${this.actorId}/stills?limit=${STILL_POOL}`, Store.I.token);
      const list: ActorStill[] = safeActorStills(JSON.parse(text) as ActorStillList);
      if (list.length > 0) {
        const ratios: number[] = [];
        for (let i = 0; i < list.length; i++) {
          ratios.push(list[i].ratio);
        }
        this.pool = list;
        this.poolRatios = ratios;
        this.poolCursor = 0;
        this.showSlice(0);
        this.poolCursor = STILL_COUNT;
      }
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] actor stills: ${e.code} ${e.message}`);
    }
    this.stillsLoading = false;
  }

  /** 把池子里从 start 开始的 STILL_COUNT 张摆上来（不足就少摆几张）。 */
  private showSlice(start: number): void {
    const end: number = Math.min(this.pool.length, start + STILL_COUNT);
    if (start >= end) {
      return;
    }
    const slice: ActorStill[] = this.pool.slice(start, end);
    const urls: string[] = [];
    const ratios: number[] = [];
    for (let i = 0; i < slice.length; i++) {
      urls.push(slice[i].url);
      ratios.push(this.poolRatios[i + start]);
    }
    this.stills = slice;
    this.stillUrls = urls;
    this.stillRatios = ratios;
  }

  /**
   * 点剧照：只做两件事 —— 预取详情、带着图片地址跳过去。
   *
   * 「从中心放大铺满 → 扩散淡出」整套动效搬到详情页内部做，
   * 这样淡出的时候下面已经是渲染好的详情页，不会先露出演员页，
   * 也不会再叠一层系统的左滑转场。
   */
  private openStill(x: ActorStill): void {
    const p: DetailParams = { id: x.id, heroUrl: x.url };
    this.fetchDetail(x.id);
    router.pushUrl({ url: 'pages/DetailPage', params: p });
  }

  private async fetchDetail(id: number): Promise<void> {
    try {
      const text: string = await httpGet(`${Store.I.user}/api/user/item/${id}`, Store.I.token);
      Store.I.cacheDetail(safeDetail(JSON.parse(text) as ItemDetail));
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] prefetch detail: ${e.code} ${e.message}`);
    }
  }

  /** 从相册选一张图上传入库（base64 走 JSON，服务端落本地写真目录）。 */
  private async pickPhoto(): Promise<void> {
    if (this.addingPhoto) {
      return;
    }
    try {
      const picker: photoAccessHelper.PhotoViewPicker = new photoAccessHelper.PhotoViewPicker();
      const picked: photoAccessHelper.PhotoSelectResult = await picker.select({
        MIMEType: photoAccessHelper.PhotoViewMIMETypes.IMAGE_TYPE,
        maxSelectNumber: 1
      });
      if (picked.photoUris.length === 0) {
        return;
      }
      const uri: string = picked.photoUris[0];
      const file = fileIo.openSync(uri, fileIo.OpenMode.READ_ONLY);
      const stat = fileIo.statSync(file.fd);
      if (stat.size > 12 * 1024 * 1024) {
        fileIo.closeSync(file);
        this.toast = '图片太大（上限 12MB）';
        return;
      }
      const buf: ArrayBuffer = new ArrayBuffer(stat.size);
      fileIo.readSync(file.fd, buf);
      fileIo.closeSync(file);

      this.addingPhoto = true;
      const helper: util.Base64Helper = new util.Base64Helper();
      const b64: string = helper.encodeToStringSync(new Uint8Array(buf));
      let ext: string = 'jpg';
      const low: string = uri.toLowerCase();
      if (low.indexOf('.png') >= 0) {
        ext = 'png';
      } else if (low.indexOf('.webp') >= 0) {
        ext = 'webp';
      }
      await httpPost(`${Store.I.user}/api/user/actors/${this.actorId}/gallery/upload`, Store.I.token,
        JSON.stringify({ data: b64, ext: ext }));
      this.showAddPhoto = false;
      await this.load();
      this.toast = '已加入写真库';
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] pick photo: ${e.code} ${e.message}`);
      this.toast = '上传失败';
    }
    this.addingPhoto = false;
    setTimeout(() => {
      this.clearToast();
    }, 2000);
  }

  /** 从 gfriends 头像库按名字自动补图（服务端下载到本地后入库）。 */
  private async fetchPhotos(): Promise<void> {
    if (this.fetchingPhoto) {
      return;
    }
    this.fetchingPhoto = true;
    this.toast = '正在找图…';
    try {
      const text: string = await httpPost(
        `${Store.I.user}/api/user/actors/${this.actorId}/gallery/fetch`, Store.I.token,
        JSON.stringify({ limit: 8 }));
      const r: FetchResult = JSON.parse(text) as FetchResult;
      await this.load();
      if (r.added > 0) {
        this.toast = `补了 ${r.added} 张写真`;
      } else if (r.note !== undefined && r.note.length > 0) {
        this.toast = r.note;
      } else {
        this.toast = '没有新写真';
      }
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] fetch photo: ${e.code} ${e.message}`);
      this.toast = '抓取失败';
    }
    this.fetchingPhoto = false;
    setTimeout(() => {
      this.clearToast();
    }, 2400);
  }

  private loadSnsAndContrast(): void {
    if (this.actorId <= 0 || !Store.I.ready) {
      return;
    }
    // 社媒与光影双面并行拉取，不再串行等 /sns 返回才请求 contrast-box
    httpGet(`${Store.I.user}/api/user/actors/${this.actorId}/sns`, Store.I.token)
      .then((rawS: string) => {
        const sd = JSON.parse(rawS) as ActorSnsResp;
        this.snsLinks = Array.isArray(sd.links) ? sd.links : [];
      })
      .catch(() => {
        this.snsLinks = [];
      });
    this.loadContrastBox(false);
  }

  private async loadContrastBox(forceRefresh: boolean = false): Promise<void> {
    if (this.actorId <= 0 || !Store.I.ready) {
      return;
    }
    this.contrastLoading = true;
    this.contrastFallback = false;
    this.contrastFlipped = false;
    try {
      const qs: string = forceRefresh ? `count=12&refresh=1&t=${Date.now()}` : 'count=12';
      const raw: string = await httpGet(
        `${Store.I.user}/api/user/actors/${this.actorId}/contrast-box?${qs}`, Store.I.token);
      const data = JSON.parse(raw) as ContrastBoxResp;
      this.contrastPairs = Array.isArray(data.pairs) ? data.pairs : [];
    } catch (e) {
      this.contrastPairs = [];
    }
    this.contrastLoading = false;
    // 仅当光影双面确实返回 0 组（如老服务端未开视觉扩展）时才回退旧版剧照墙
    if (this.contrastPairs.length === 0) {
      this.contrastFallback = true;
      this.loadStills();
    }
  }

  private async loadWardrobe(): Promise<void> {
    if (this.actorId <= 0 || !Store.I.ready) {
      return;
    }
    try {
      const raw: string = await httpGet(`${Store.I.user}/api/user/actors/${this.actorId}/wardrobe`, Store.I.token);
      const data = JSON.parse(raw) as WardrobeResp;
      this.outfits = Array.isArray(data.outfits) ? data.outfits : [];
    } catch (e) {
      this.outfits = [];
    }
  }

  private outfitUniqueFilms(o: WardrobeOutfit): WardrobeStill[] {
    const out: WardrobeStill[] = [];
    const seen: number[] = [];
    for (let i = 0; i < o.stills.length; i++) {
      const s = o.stills[i];
      if (seen.indexOf(s.metadata_id) < 0) {
        seen.push(s.metadata_id);
        out.push(s);
      }
    }
    return out;
  }

  private async loadRadarState(): Promise<void> {
    if (this.actorId <= 0 || !Store.I.ready) {
      return;
    }
    try {
      const raw: string = await httpGet(`${Store.I.user}/api/user/radar/actor/${this.actorId}`, Store.I.token);
      const obj = JSON.parse(raw) as Record<string, Object>;
      this.radarFollow = obj['following'] === true;
      this.radarOwned = Number(obj['owned_count'] || 0);
      this.radarTotal = Number(obj['total_count'] || 0);
    } catch (e) {
      // 静默忽略
    }
  }

  private async toggleRadar(): Promise<void> {
    if (this.actorId <= 0 || this.radarBusy) {
      return;
    }
    this.radarBusy = true;
    const next: boolean = !this.radarFollow;
    this.radarFollow = next;
    try {
      await httpPost(`${Store.I.user}/api/user/radar/follow`, Store.I.token,
        JSON.stringify({ actor_id: this.actorId, follow: next }));
      this.toast = next ? '已加入发售雷达追更（后台开始同步）' : '已取消发售雷达追更';
      setTimeout(() => { this.toast = ''; }, 2000);
    } catch (e) {
      this.radarFollow = !next;
      this.toast = '追更操作失败';
      setTimeout(() => { this.toast = ''; }, 1800);
    }
    this.radarBusy = false;
  }

  /** 收藏 / 取消收藏这位演员：先本地翻状态（点了立刻有反馈），失败再翻回来。 */
  private async toggleFav(): Promise<void> {
    if (this.actorId <= 0 || this.favBusy) {
      return;
    }
    this.favBusy = true;
    const want: boolean = !this.fav;
    this.fav = want;
    try {
      await httpPost(`${Store.I.user}/api/user/actors/${this.actorId}/favorite`, Store.I.token,
        JSON.stringify({ favorite: want }));
      this.toast = want ? '已收藏这位演员' : '已取消收藏';
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] actor favorite: ${e.code} ${e.message}`);
      this.fav = !want;
      this.toast = e.code === 404 ? '服务端还没有这个功能（需 1.3.26+）' : '保存失败，请检查连接';
    }
    this.favBusy = false;
    this.clearToast();
  }

  /** 我给这位演员打的星（0 = 没打）。分类评分走 facets 的通用端点。 */
  @State myStars: number = 0;
  @State starBusy: boolean = false;

  private async rate(stars: number): Promise<void> {
    if (this.actorId <= 0 || this.starBusy) {
      return;
    }
    const want: number = this.myStars === stars ? 0 : stars;
    const before: number = this.myStars;
    this.myStars = want;
    this.starBusy = true;
    try {
      await httpPost(`${Store.I.user}/api/user/facets/actor/${this.actorId}/rating`,
        Store.I.token, JSON.stringify({ stars: want }));
      this.toast = want === 0 ? '已清除评分' : `已打分：${want} 星`;
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] actor rating: ${e.code} ${e.message}`);
      this.myStars = before;
      this.toast = e.code === 404 ? '服务端还不支持演员评分（需 1.3.54+）' : '评分保存失败';
    }
    this.starBusy = false;
    this.clearToast();
  }

  @Builder
  RateRow() {
    // 纵向排：横排时「我的评分 + 五星 + 档位标签」会超过卡片宽度，
    // 卡片就被撑出屏幕边缘（用户报的那个越界）。
    Column({ space: 4 }) {
      Row({ space: 8 }) {
        Text('我的评分')
          .fontSize(12)
          .fontColor(Theme.TEXT_FAINT)
        StarPick({
          score: this.myStars,
          starSize: 20,
          onPick: (n: number) => {
            this.rate(n);
          }
        })
      }
      .width('100%')

      if (this.myStars > 0) {
        Text(rateLabel(this.myStars))
          .fontSize(11)
          .fontColor(rateColor(this.myStars))
          .width('100%')
      }
    }
    .alignItems(HorizontalAlign.Start)
    .width('100%')
    .padding({ top: 2, bottom: 6 })
  }

  private clearToast(): void {
    if (this.toast === '正在找图…') {
      return;
    }
    this.toast = '';
  }

  /** 把一张图片直链收进写真库（服务端会做白名单校验）。 */
  private async addPhoto(): Promise<void> {
    const url: string = this.photoUrl.trim();
    if (url.length === 0 || this.addingPhoto) {
      return;
    }
    this.addingPhoto = true;
    try {
      await httpPost(`${Store.I.user}/api/user/actors/${this.actorId}/gallery`, Store.I.token,
        JSON.stringify({ url: url }));
      this.showAddPhoto = false;
      this.photoUrl = '';
      await this.load();
      this.toast = '已加入写真库';
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] add photo: ${e.code} ${e.message}`);
      this.toast = '添加失败：只支持白名单图床的 http(s) 地址';
    }
    this.addingPhoto = false;
    setTimeout(() => {
      this.clearToast();
    }, 2000);
  }

  private resetZoom(): void {
    this.zoomOn = false;
    this.zoomFade = 1;
    this.zoomScale = 0.94;
    this.zoomBlur = 18;
  }

  onPageShow(): void {
    setPageFullScreen(getContext(this), false);
    this.resetZoom();
  }

  /** 作品按 3 个一组成行，宽度自适应屏幕。 */
  private chunk(list: ActorMediaItem[]): ActorMediaItem[][] {
    const out: ActorMediaItem[][] = [];
    let row: ActorMediaItem[] = [];
    for (let i = 0; i < list.length; i++) {
      row.push(list[i]);
      if (row.length === 3) {
        out.push(row);
        row = [];
      }
    }
    if (row.length > 0) {
      out.push(row);
    }
    return out;
  }

  /** 参演系列：一位演员常在几个系列里反复出现，比一堆散片更好认。
   *  按参演片数倒序；点卡片进系列页，那里还能按系列属性继续收窄。 */
  private async loadSeries(): Promise<void> {
    if (this.actorId <= 0) {
      return;
    }
    try {
      const url: string = Store.I.user + '/api/user/actors/' + this.actorId + '/series?limit=24';
      const text: string = await httpGet(url, Store.I.token);
      const obj = JSON.parse(text) as Record<string, Object>;
      const raw = obj.items;
      const out: ActorSeriesItem[] = [];
      if (Array.isArray(raw)) {
        for (let i = 0; i < raw.length; i++) {
          const it = raw[i] as ActorSeriesItem;
          out.push({ id: Number(it.id), name: String(it.name),
            count: Number(it.count), poster: String(it.poster) });
        }
      }
      this.series = out;
    } catch (err) {
      const e = err as BusinessError;
      console.error('[amane] actor series: ' + e.message);
    }
  }

  @Builder
  SeriesBlock() {
    if (this.series.length > 0) {
      Column({ space: 10 }) {
        Row({ space: 6 }) {
          Text('参演系列')
            .fontSize(15)
            .fontWeight(FontWeight.Bold)
            .fontColor(Theme.TEXT)
          Text(this.series.length.toString())
            .fontSize(9)
            .fontColor(Theme.ON_ACCENT)
            .padding({ left: 5, right: 5, top: 1, bottom: 1 })
            .backgroundColor(Theme.ACCENT)
            .borderRadius(6)
          Blank()
        }
        .width('100%')
        Scroll() {
          Row({ space: 10 }) {
            ForEach(this.series, (s: ActorSeriesItem) => {
              Column({ space: 5 }) {
                Image(Store.I.img(s.poster))
                  .width(96)
                  .aspectRatio(0.704)
                  .objectFit(ImageFit.Cover)
                  .borderRadius(9)
                  .backgroundColor(Theme.CARD)
                Text(s.name)
                  .fontSize(11)
                  .fontColor(Theme.TEXT)
                  .maxLines(2)
                  .textOverflow({ overflow: TextOverflow.Ellipsis })
                  .width('100%')
                Text(s.count.toString() + ' 部')
                  .fontSize(9)
                  .fontColor(Theme.TEXT_FAINT)
                  .width('100%')
              }
              .width(96)
              .alignItems(HorizontalAlign.Start)
              .onClick(() => {
                const p: SeriesNav = { kind: 'series', id: s.id, name: s.name };
                router.pushUrl({ url: 'ext/facets/FacetPage', params: p }).catch((e: BusinessError) => {
                  console.error('[amane] push facet: ' + e.message);
                });
              })
            }, (s: ActorSeriesItem) => 'as-' + s.id)
          }
        }
        .scrollable(ScrollDirection.Horizontal)
        .scrollBar(BarState.Off)
        .align(Alignment.Start)
        .width('100%')
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
    }
  }

  private async loadWorks(offset: number, append: boolean): Promise<void> {
    const url: string = `${Store.I.user}/api/user/actors/${this.actorId}/media` +
      `?offset=${offset}&limit=${WORK_PAGE}&sort_by=release&order=desc`;
    try {
      const text: string = await httpGet(url, Store.I.token);
      const r: ActorMediaList = safeActorMediaList(JSON.parse(text) as ActorMediaList);
      this.works = append ? this.works.concat(r.items) : r.items;
      this.total = r.total;
      this.rows = this.chunk(this.works);
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] actor works: ${e.code} ${e.message}`);
      if (!append) {
        this.toast = '作品列表加载失败';
      }
    }
    this.loadingMore = false;
  }

  private loadMore(): void {
    if (this.loadingMore || this.loading || this.works.length >= this.total || this.total <= 0) {
      return;
    }
    this.loadingMore = true;
    this.loadWorks(this.works.length, true).catch(() => {
      this.loadingMore = false;
    });
  }

  private measures(): string {
    if (this.data.bust <= 0 || this.data.waist <= 0 || this.data.hip <= 0) {
      return '';
    }
    return `${this.data.bust}/${this.data.waist}/${this.data.hip}`;
  }

  onBackPress(): boolean {
    if (this.showAddPhoto) {
      this.showAddPhoto = false;
      this.photoUrl = '';
      return true;
    }
    if (this.activeOutfit !== undefined) {
      this.activeOutfit = undefined;
      return true;
    }
    if (this.showPhotoWall) {
      this.showPhotoWall = false;
      return true;
    }
    return false;
  }

  private photoWallUrls(): string[] {
    if (this.data.avatars.length > 0) {
      return this.data.avatars;
    }
    return this.data.avatar.length > 0 ? [this.data.avatar] : [];
  }

  private contrastColumnPairs(colIdx: number): ContrastPair[] {
    const out: ContrastPair[] = [];
    for (let i = colIdx; i < this.contrastPairs.length; i += 2) {
      out.push(this.contrastPairs[i]);
    }
    return out;
  }

  /** 点「写真 N 张」先打开原比例写真瀑布流（支持双指捏合调列数）；单张时直接全屏看。 */
  private openGallery(): void {
    const urls: string[] = this.photoWallUrls();
    if (urls.length === 0) {
      return;
    }
    if (urls.length === 1) {
      this.openGalleryAt(0);
      return;
    }
    this.showPhotoWall = true;
  }

  /** 点瀑布流里任意一张写真，从对应下标全屏浏览。 */
  private openGalleryAt(idx: number): void {
    const urls: string[] = this.photoWallUrls();
    if (urls.length === 0) {
      return;
    }
    const safeIdx: number = Math.max(0, Math.min(idx, urls.length - 1));
    const p: ViewerParams = { urls: urls, index: safeIdx, title: this.data.name };
    router.pushUrl({ url: 'pages/ImageViewerPage', params: p });
  }

  @Builder
  InfoCell(label: string, value: string) {
    Column({ space: 3 }) {
      Text(label)
        .fontSize(10)
        .fontColor(Theme.TEXT_FAINT)
      Text(value.length > 0 ? value : '—')
        .fontSize(13)
        .fontColor(Theme.TEXT)
        .maxLines(1)
        .textOverflow({ overflow: TextOverflow.Ellipsis })
    }
    .alignItems(HorizontalAlign.Start)
    .layoutWeight(1)
  }

  @Builder
  Stills() {
    Column({ space: 10 }) {
      Row({ space: 6 }) {
        Text(!this.contrastFallback ? (this.contrastFlipped ? '里·剧照' : '表·写真') : '盲盒')
          .fontSize(15)
          .fontWeight(FontWeight.Bold)
          .fontColor(Theme.TEXT)
        if (this.contrastFallback) {
          Text('剧照')
            .fontSize(9)
            .fontColor(Theme.ACCENT)
            .padding({ left: 5, right: 5, top: 1, bottom: 1 })
            .backgroundColor(Theme.ACCENT_SOFT)
            .borderRadius(4)
        }
        Blank()
        if (this.contrastPairs.length > 0) {
          Row({ space: 4 }) {
            SymbolGlyph($r('sys.symbol.arrow_2_circlepath'))
              .fontSize(11)
              .fontColor([this.contrastFlipped ? Theme.ON_ACCENT : Theme.ACCENT_INK])
            Text(this.contrastFlipped ? '回到写真' : '反差一下')
              .fontSize(11)
              .fontWeight(FontWeight.Medium)
              .fontColor(this.contrastFlipped ? Theme.ON_ACCENT : Theme.ACCENT_INK)
          }
          .padding({ left: 10, right: 10, top: 4.5, bottom: 4.5 })
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor(this.contrastFlipped ? Theme.ACCENT : Theme.accentAlpha(0.20))
          .border({ width: 0.6, color: Theme.inkAlpha(0.45) })
          .borderRadius(11)
          .onClick(() => {
            Haptics.tap();
            animateTo({ duration: 280, curve: Curve.FastOutSlowIn }, () => {
              this.contrastFlipped = !this.contrastFlipped;
            });
          })
        }
        if (this.stillsLoading || this.contrastLoading) {
          Text('加载中…')
            .fontSize(10)
            .fontColor(Theme.TEXT_FAINT)
        } else {
          Text('换一组')
            .fontSize(11)
            .fontColor(Theme.TEXT_DIM)
            .padding({ left: 10, right: 10, top: 4, bottom: 4 })
            .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
            .backgroundColor('#1FFFFFFF')
            .border({ width: 0.5, color: '#33FFFFFF' })
            .textShadow({ radius: 8, color: '#80000000', offsetX: 0, offsetY: 1 })
            .borderRadius(10)
            .onClick(() => {
              if (!this.contrastFallback) {
                this.loadContrastBox(true);
              } else {
                this.loadStills(true);
              }
            })
        }
      }
      .width('100%')

      if (this.contrastLoading && this.contrastPairs.length === 0) {
        // 光影双面首屏加载态：直接占位 2 列竖版写真骨架，绝不先闪出旧盲盒模块
        Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.SpaceBetween }) {
          ForEach([0, 1, 2, 3], (skIdx: number) => {
            Column()
              .width('48.5%')
              .aspectRatio(0.74)
              .borderRadius(12)
              .backgroundColor(Theme.CARD)
              .border({ width: 0.5, color: '#1AFFFFFF' })
              .margin({ bottom: 10 })
          }, (skIdx: number) => `cbsk-${skIdx}`)
        }
        .width('100%')
      } else if (this.contrastPairs.length > 0) {
        if (this.contrastFlipped) {
          // 反差模式自动展开为单列全宽影院剧照流：横版实拍剧照面积扩大 4 倍以上，零裁切、零文字遮挡
          Column({ space: 12 }) {
            ForEach(this.contrastPairs, (pair: ContrastPair, idx: number) => {
              ContrastFlipCard({
                pair: pair,
                globalFlipped: true,
                delayMs: Math.min(idx, 5) * 45,
                onOpenFilm: (mid: number) => {
                  const dp: DetailParams = { id: mid };
                  router.pushUrl({ url: 'pages/DetailPage', params: dp });
                }
              })
            }, (pair: ContrastPair) => `cbw-${pair.id}`)
          }
          .width('100%')
        } else {
          // 正面写真维持双列独立竖版瀑布流
          Row({ space: 10 }) {
            Column({ space: 10 }) {
              ForEach(this.contrastColumnPairs(0), (pair: ContrastPair, idx: number) => {
                ContrastFlipCard({
                  pair: pair,
                  globalFlipped: false,
                  delayMs: idx * 70,
                  onOpenFilm: (mid: number) => {
                    const dp: DetailParams = { id: mid };
                    router.pushUrl({ url: 'pages/DetailPage', params: dp });
                  }
                })
              }, (pair: ContrastPair) => `cbl-${pair.id}`)
            }
            .layoutWeight(1)

            Column({ space: 10 }) {
              ForEach(this.contrastColumnPairs(1), (pair: ContrastPair, idx: number) => {
                ContrastFlipCard({
                  pair: pair,
                  globalFlipped: false,
                  delayMs: idx * 70 + 35,
                  onOpenFilm: (mid: number) => {
                    const dp: DetailParams = { id: mid };
                    router.pushUrl({ url: 'pages/DetailPage', params: dp });
                  }
                })
              }, (pair: ContrastPair) => `cbr-${pair.id}`)
            }
            .layoutWeight(1)
          }
          .width('100%')
          .alignItems(VerticalAlign.Top)
        }
      } else if (this.contrastFallback && this.stills.length > 0) {
        // 仅回退模式（老服务端）展示瀑布流
        StillsWall({
          urls: this.stillUrls,
          ratios: this.stillRatios,
          onPick: (i: number) => {
            if (i >= 0 && i < this.stills.length) {
              this.openStill(this.stills[i]);
            }
          }
        })
      }
    }
    .width('100%')
    .alignItems(HorizontalAlign.Start)
  }

  @Builder
  WorkCell(m: ActorMediaItem) {
    // 复用媒体库那张卡：这样「破解 / 流出 / 无码 / 中字」和评分都自带，
    // 不必每个页面各画一套（之前这里就是漏掉来源标记的地方）。
    Column() {
      PosterCard({
        item: posterItem(m.id, m.number, m.title, m.release, m.poster, m.score, m.marks,
          m.my_rating === undefined ? 0 : m.my_rating),
        fluid: true,
        showTitle: false,
        onTap: () => {
          const params: DetailParams = { id: m.id };
          router.pushUrl({ url: 'pages/DetailPage', params: params });
        }
      })
    }
    .layoutWeight(1)
  }

  @Builder
  WorkRow(row: ActorMediaItem[]) {
    Row({ space: 9 }) {
      ForEach(row, (m: ActorMediaItem) => {
        this.WorkCell(m)
      }, (m: ActorMediaItem) => `work-${m.id}`)
      if (row.length < 3) {
        Blank()
      }
    }
    .width('100%')
    .alignItems(VerticalAlign.Top)
  }

  @Builder
  Header() {
    Stack({ alignContent: Alignment.BottomStart }) {
      if (this.data.avatar.length > 0) {
        Image(Store.I.img(this.data.avatar))
          .width('100%')
          .height(360)
          .objectFit(ImageFit.Cover)
          .backgroundColor(Theme.CARD)
          .alt($r('app.media.placeholder'))
      } else {
        Column()
          .width('100%')
          .height(360)
          .backgroundColor(Theme.CARD_HI)
      }
      Column()
        .width('100%')
        .height(360)
        .linearGradient({
          angle: 180,
          colors: [['#00000000', 0.35], ['#990B0B0F', 0.82], ['#0B0B0F', 1.0]]
        })
        .hitTestBehavior(HitTestMode.None)
      Column({ space: 7 }) {
        // 一小段强调色：这块面板是「压在照片上的一张卡」，给它一个视觉起点，
        // 不然彩色大图下面半透明黑块会显得脏。
        Row() {
        }
        .width(26)
        .height(3)
        .borderRadius(2)
        .backgroundColor(Theme.ACCENT)
        .margin({ bottom: 1 })
        Text(this.data.name.length > 0 ? this.data.name : this.pendingName)
          .fontSize(24)
          .fontWeight(FontWeight.Bold)
          .letterSpacing(0.6)
          .fontColor('#FFFFFF')
          .maxLines(2)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .width('100%')
        if (this.data.tagline.length > 0) {
          Text(this.data.tagline)
            .fontSize(11)
            .letterSpacing(0.2)
            .fontColor('#C9C9D8')
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
        }
        // 三个数字做成小胶囊：以前是三行灰字，挤在一起分不清哪行是重点
        Flex({ wrap: FlexWrap.Wrap }) {
          Text(`${this.data.count} 部作品`)
            .fontSize(10)
            .fontColor('#EDEDF5')
            .padding({ left: 9, right: 9, top: 4, bottom: 4 })
            .backgroundColor('#26FFFFFF')
            .borderRadius(10)
            .margin({ right: 6, top: 2 })
          if (this.data.gender === 'female') {
            Text('女优')
              .fontSize(10)
              .fontColor('#EDEDF5')
              .padding({ left: 9, right: 9, top: 4, bottom: 4 })
              .backgroundColor('#26FFFFFF')
              .borderRadius(10)
              .margin({ right: 6, top: 2 })
          }
          if (this.data.avatars.length > 0) {
            Text(`${this.data.avatars.length} 张写真`)
              .fontSize(10)
              .fontColor('#EDEDF5')
              .padding({ left: 9, right: 9, top: 4, bottom: 4 })
              .backgroundColor('#26FFFFFF')
              .borderRadius(10)
              .margin({ right: 6, top: 2 })
          }
          Text(this.radarFollow
            ? (this.radarTotal > 0 ? `追更中 ${this.radarOwned}/${this.radarTotal}` : '追更雷达 ✓')
            : '+ 追更雷达')
            .fontSize(10)
            .fontWeight(FontWeight.Medium)
            .fontColor(this.radarFollow ? Theme.ON_ACCENT : Theme.ACCENT_INK)
            .padding({ left: 9, right: 9, top: 4, bottom: 4 })
            .backgroundColor(this.radarFollow ? Theme.ACCENT : Theme.accentAlpha(0.22))
            .border({ width: 0.6, color: Theme.inkAlpha(0.45) })
            .borderRadius(10)
            .margin({ top: 2 })
            .onClick(() => {
              this.toggleRadar();
            })
        }
        .width('100%')
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
      .padding({ left: 15, right: 15, top: 13, bottom: 14 })
      .margin({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 16 })
      .borderRadius(18)
      .backgroundColor('#B3101018')
      .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
      .border({ width: 0.5, color: '#33FFFFFF' })
      .shadow({ radius: 18, color: '#66000000', offsetY: 6 })
      .hitTestBehavior(HitTestMode.Transparent)
    }
    .width('100%')
    .height(360)
    .onClick(() => {
      this.openGallery();
    })
  }

  /**
   * 头部下方的操作条。
   * 之前把「＋」放在图片右上角，实际被图片和渐变盖住、点不到；
   * 写真入口也只是一行灰字，藏在玻璃面板里。现在做成两条明确的按钮。
   */
  @Builder
  ActorActions() {
    Row({ space: 10 }) {
      Row({ space: 6 }) {
        Text('🖼')
          .fontSize(13)
        Text(this.data.avatars.length > 0 ? `写真 ${this.data.avatars.length} 张` : '写真库')
          .fontSize(13)
          .fontColor(Theme.TEXT)
      }
      .layoutWeight(1)
      .height(40)
      .justifyContent(FlexAlign.Center)
      .backgroundColor(Theme.CARD)
      .borderRadius(20)
      .border({ width: 0.5, color: '#26FFFFFF' })
      .onClick(() => {
        if (this.data.avatars.length > 0) {
          this.openGallery();
        } else {
          this.showAddPhoto = true;
        }
      })

      Row({ space: 6 }) {
        Text('＋')
          .fontSize(15)
          .fontColor(Theme.ON_ACCENT)
        Text('加写真')
          .fontSize(13)
          .fontColor(Theme.ON_ACCENT)
      }
      .layoutWeight(1)
      .height(40)
      .justifyContent(FlexAlign.Center)
      .backgroundColor(Theme.ACCENT)
      .borderRadius(20)
      .onClick(() => {
        this.showAddPhoto = true;
      })
    }
    .width('100%')
    .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, top: 12 })
  }

  @Builder
  Profile() {
    Column({ space: 12 }) {
      Row({ space: 10 }) {
        this.InfoCell('生日', this.data.birthday)
        this.InfoCell('身高', this.data.height > 0 ? `${this.data.height} cm` : '')
        this.InfoCell('罩杯', this.data.cup)
      }
      .width('100%')
      Row({ space: 10 }) {
        this.InfoCell('三围 B/W/H', this.measures())
        this.InfoCell('出生地', this.data.birthplace)
        this.RateRow()
        this.InfoCell('资料更新', this.data.updated_at.length >= 10 ? this.data.updated_at.substring(0, 10) : '')
      }
      .width('100%')
      if (this.data.aliases.length > 0) {
        Column({ space: 7 }) {
          Text('别名')
            .fontSize(10)
            .fontColor(Theme.TEXT_FAINT)
            .width('100%')
          Flex({ wrap: FlexWrap.Wrap }) {
            ForEach(this.data.aliases, (alias: string) => {
              Text(alias)
                .fontSize(11)
                .fontColor(Theme.TEXT_DIM)
                .padding({ left: 9, right: 9, top: 4, bottom: 4 })
                .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
                .backgroundColor('#1FFFFFFF')
                .border({ width: 0.5, color: '#33FFFFFF' })
                .textShadow({ radius: 8, color: '#80000000', offsetX: 0, offsetY: 1 })
                .borderRadius(11)
                .margin({ right: 6, bottom: 6 })
            }, (alias: string) => `alias-${alias}`)
          }
          .width('100%')
        }
        .alignItems(HorizontalAlign.Start)
        .width('100%')
      }
    }
    .width('100%')
    .padding(14)
    .backgroundColor(Theme.CARD)
    .borderRadius(Theme.RADIUS)
  }

  @Builder
  Overview() {
    Column({ space: 8 }) {
      Text('简介')
        .fontSize(12)
        .fontColor(Theme.TEXT_FAINT)
        .width('100%')
      Text(this.data.overview)
        .fontSize(13)
        .fontColor(Theme.TEXT_DIM)
        .lineHeight(22)
        .maxLines(this.expanded ? 80 : 5)
        .textOverflow({ overflow: TextOverflow.Ellipsis })
        .width('100%')
      Text(this.expanded ? '收起' : '展开全文')
        .fontSize(11)
        .fontColor(Theme.ACCENT)
        .onClick(() => {
          this.expanded = !this.expanded;
        })
    }
    .alignItems(HorizontalAlign.Start)
    .width('100%')
  }

  /** 统一转场（2.6.1.18）：二级页统一 200ms 淡入，不再硬切。 */
  pageTransition(): void {
    PageTransitionEnter({ type: RouteType.None, duration: 200, curve: Curve.EaseOut })
      .opacity(0)
    PageTransitionExit({ type: RouteType.None, duration: 160, curve: Curve.EaseIn })
      .opacity(0)
  }

  build() {
    Stack({ alignContent: Alignment.TopStart }) {
      if (this.loading) {
        Column() {
          LoadingProgress()
            .width(30)
            .height(30)
            .color(Theme.ACCENT)
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.Center)
      } else if (this.error.length > 0) {
        Column({ space: 12 }) {
          Text('☺')
            .fontSize(36)
            .fontColor(Theme.TEXT_FAINT)
          Text(this.error)
            .fontSize(13)
            .fontColor(Theme.TEXT_DIM)
            .onClick(() => {
              this.error = '';
              this.loading = true;
              this.load();
            })
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.Center)
      } else {
        List({ space: 0 }) {
          ListItem() {
            Column() {
              this.Header()
              this.ActorActions()
            }
            .width('100%')
          }
          ListItem() {
            Column({ space: 18 }) {
              this.Profile()
              if (this.data.overview.length > 0) {
                this.Overview()
              }
              // Phase 5c：官方 SNS 快捷跳转胶囊（零爬虫，直接跳转核验页/官方站）
              if (this.snsLinks.length > 0) {
                Scroll() {
                  Row({ space: 8 }) {
                    ForEach(this.snsLinks, (lk: ActorSnsLink) => {
                      Text(lk.handle.length > 0 ? `↗ ${lk.handle}` : `↗ ${lk.platform}`)
                        .fontSize(11)
                        .fontColor(lk.verified === 1 ? Theme.ACCENT_INK : Theme.TEXT_DIM)
                        .padding({ left: 11, right: 11, top: 5, bottom: 5 })
                        .backgroundColor(lk.verified === 1 ? Theme.accentAlpha(0.16) : '#16FFFFFF')
                        .border({ width: 0.6, color: lk.verified === 1 ? Theme.inkAlpha(0.38) : '#20FFFFFF' })
                        .borderRadius(12)
                        .onClick(() => {
                          const wp: WebNavParams = { url: lk.url, title: `${this.data.name} · ${lk.handle}` };
                          router.pushUrl({ url: 'pages/WebPage', params: wp });
                        })
                    }, (lk: ActorSnsLink) => `sns-${lk.platform}-${lk.url}`)
                  }
                }
                .scrollable(ScrollDirection.Horizontal)
                .scrollBar(BarState.Off)
                .width('100%')
              }
              // Phase 4：人设衣橱（仅 1 条极简横向入口，为空时不渲染）
              if (this.outfits.length > 0) {
                Column({ space: 8 }) {
                  Row() {
                    Text('人设衣橱')
                      .fontSize(15)
                      .fontWeight(FontWeight.Bold)
                      .fontColor(Theme.TEXT)
                    Blank()
                    Text(`${this.outfits.length} 种造型`)
                      .fontSize(11)
                      .fontColor(Theme.TEXT_FAINT)
                  }
                  .width('100%')

                  Scroll() {
                    Row({ space: 10 }) {
                      ForEach(this.outfits, (o: WardrobeOutfit) => {
                        Stack({ alignContent: Alignment.BottomStart }) {
                          // 2:3 竖版人像构图：优先采用竖版封面把演员正面造型完整框入画面
                          Image(Store.I.img(o.cover))
                            .width(100)
                            .height(146)
                            .objectFit(ImageFit.Cover)
                            .borderRadius(12)
                            .backgroundColor(Theme.CARD)
                          Column()
                            .width(100)
                            .height(58)
                            .borderRadius({ bottomLeft: 12, bottomRight: 12 })
                            .linearGradient({
                              angle: 180,
                              colors: [['#00000000', 0.0], ['#D90B0B0F', 1.0]]
                            })
                          Column({ space: 2 }) {
                            Text(o.name)
                              .fontSize(12)
                              .fontWeight(FontWeight.Bold)
                              .fontColor('#FFFFFF')
                              .maxLines(1)
                            Text(o.film_count > 0 ? `${o.film_count} 部作品` : `${o.count} 张写真`)
                              .fontSize(9.5)
                              .fontColor(Theme.ACCENT_INK)
                          }
                          .padding({ left: 8, right: 8, bottom: 8 })
                          .alignItems(HorizontalAlign.Start)
                        }
                        .width(100)
                        .height(146)
                        .border({ width: 0.6, color: '#26FFFFFF' })
                        .borderRadius(12)
                        .onClick(() => {
                          this.outfitViewMode = 'stills';
                          this.activeOutfit = o;
                        })
                      }, (o: WardrobeOutfit) => `wd-${o.name}-${o.count}`)
                    }
                  }
                  .scrollable(ScrollDirection.Horizontal)
                  .scrollBar(BarState.Off)
                  .width('100%')
                }
                .width('100%')
                .alignItems(HorizontalAlign.Start)
              }
              if (this.contrastLoading || this.contrastPairs.length > 0 || (this.contrastFallback && this.stills.length > 0)) {
                Column() {
                  this.Stills()
                }
                .width('100%')
                .margin({ top: 18, bottom: 18 })
              }

              // 参演系列：独立于剧照（没剧照也要显示），点了进系列页
              if (this.series.length > 0) {
                Column() {
                  this.SeriesBlock()
                }
                .width('100%')
                .margin({ top: 18, bottom: 18 })
              }

              Row({ space: 8 }) {
                Text(`作品 · ${this.total}`)
                  .fontSize(14)
                  .fontWeight(FontWeight.Medium)
                  .fontColor(Theme.TEXT)
                Blank()
                Text('共演')
                  .fontSize(11)
                  .fontColor(Theme.TEXT_DIM)
                  .padding({ left: 11, right: 11, top: 5, bottom: 5 })
                  .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
                  .backgroundColor('#1FFFFFFF')
                  .border({ width: 0.5, color: '#33FFFFFF' })
                  .textShadow({ radius: 8, color: '#80000000', offsetX: 0, offsetY: 1 })
                  .borderRadius(11)
                  .onClick(() => {
                    router.pushUrl({ url: 'ext/actors/CastFinderPage' });
                  })
                Text('筛选 ›')
                  .fontSize(11)
                  .fontColor(Theme.ACCENT_INK)
                  .padding({ left: 11, right: 11, top: 5, bottom: 5 })
                  .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
                  .backgroundColor(Theme.accentAlpha(0.22))
                  .border({ width: 0.75, color: Theme.inkAlpha(0.50) })
                  .borderRadius(11)
                  .onClick(() => {
                    const p: ActorParams = { id: this.actorId, name: this.data.name };
                    router.pushUrl({ url: 'ext/actors/ActorWorksPage', params: p });
                  })
              }
              .width('100%')
            }
            .width('100%')
            .alignItems(HorizontalAlign.Start)
            .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, top: 14 })
          }

          ForEach(this.rows, (row: ActorMediaItem[]) => {
            ListItem() {
              this.WorkRow(row)
            }
            .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 10 })
          }, (row: ActorMediaItem[]) => `wrow-${row[0].id}`)

          ListItem() {
            Column() {
              if (this.works.length < this.total) {
                Text(this.loadingMore ? '加载中…' : '加载更多作品')
                  .fontSize(12)
                  .fontColor(Theme.ACCENT)
                  .padding({ left: 16, right: 16, top: 9, bottom: 9 })
                  .backgroundColor(Theme.ACCENT_SOFT)
                  .borderRadius(14)
                  .onClick(() => {
                    this.loadMore();
                  })
              } else if (this.works.length === 0) {
                Text('暂无作品')
                  .fontSize(12)
                  .fontColor(Theme.TEXT_FAINT)
              } else {
                Text('— 已经到底了 —')
                  .fontSize(10)
                  .fontColor(Theme.TEXT_FAINT)
              }
            }
            .width('100%')
            .padding({ top: 6, bottom: 28 })
          }
        }
        .width('100%')
        .height('100%')
        .scrollBar(BarState.Off)
        .edgeEffect(EdgeEffect.Spring)
        .onReachEnd(() => {
          this.loadMore();
        })
        .padding({ bottom: 0 })
      }

      // 顶栏：返回 + 收藏（七十二改：换成与全站同一颗返回球 / 同一个字形方块）。
      // 这两颗压在大图上，走 `scrim`（多垫一层 25% 黑），不然亮海报上箭头会糊掉。
      Row({ space: 8 }) {
        GlassBack({
          scrim: true,
          onTap: () => {
            router.back();
          }
        })

        Blank()

        GlassGlyph({
          glyph: this.fav ? '♥' : '♡',
          active: this.fav,
          glyphSize: 15,
          onTap: () => {
            this.toggleFav();
          }
        })
      }
      .width('100%')
      .padding({ left: 12, right: 12, top: 8 })

      if (this.zoomOn) {
        Stack() {
          Image(Store.I.img(this.zoomUrl))
            .width('100%')
            .height('100%')
            .objectFit(ImageFit.Cover)
            .blur(40)
            .opacity(0.5)
          Image(Store.I.img(this.zoomUrl))
            .width('100%')
            .height('100%')
            .objectFit(ImageFit.Contain)
            .blur(this.zoomBlur)
        }
        .width('100%')
        .height('100%')
        .backgroundColor('#000000')
        .scale({ x: this.zoomScale, y: this.zoomScale })
        .opacity(this.zoomFade)
      }

      if (this.showPhotoWall) {
        Column() {
          Row({ space: 10 }) {
            GlassBack({
              onTap: () => {
                this.showPhotoWall = false;
              }
            })
            Column({ space: 1 }) {
              Text(`${this.data.name} · 写真`)
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor(Theme.TEXT)
                .maxLines(1)
                .textOverflow({ overflow: TextOverflow.Ellipsis })
              Text(`共 ${this.photoWallUrls().length} 张 · 双指捏合调列数 · 点图全屏`)
                .fontSize(10.5)
                .fontColor(Theme.TEXT_FAINT)
            }
            .layoutWeight(1)
            .alignItems(HorizontalAlign.Start)

            Text('+ 加写真')
              .fontSize(11.5)
              .fontWeight(FontWeight.Medium)
              .fontColor(Theme.ACCENT_INK)
              .padding({ left: 10, right: 10, top: 5, bottom: 5 })
              .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
              .backgroundColor(Theme.accentAlpha(0.20))
              .border({ width: 0.6, color: Theme.inkAlpha(0.45) })
              .borderRadius(12)
              .onClick(() => {
                this.showAddPhoto = true;
              })
          }
          .width('100%')
          .padding({ left: 12, right: 12, top: 8, bottom: 10 })

          Scroll() {
            Column() {
              StillsWall({
                urls: this.photoWallUrls(),
                ratios: [],
                onPick: (i: number) => {
                  this.openGalleryAt(i);
                }
              })
            }
            .width('100%')
            .padding({ left: 12, right: 12, bottom: 28 })
          }
          .layoutWeight(1)
          .width('100%')
          .scrollBar(BarState.Off)
        }
        .width('100%')
        .height('100%')
        .backgroundColor(Theme.BG)
      }

      if (this.showAddPhoto) {
        Column() {
          Column({ space: 12 }) {
            Text('写真库')
              .fontSize(15)
              .fontWeight(FontWeight.Bold)
              .fontColor(Theme.TEXT)
              .width('100%')
            Text('现在已经 ' + `${this.data.avatars.length}` + ' 张。可以从相册传一张，或者按名字自动去图库找。')
              .fontSize(10)
              .fontColor(Theme.TEXT_FAINT)
              .width('100%')

            // 主入口：相册上传
            Row({ space: 8 }) {
              Text('＋')
                .fontSize(15)
                .fontColor(Theme.ON_ACCENT)
              Text(this.addingPhoto ? '上传中…' : '从相册上传')
                .fontSize(13)
                .fontColor(Theme.ON_ACCENT)
            }
            .width('100%')
            .height(42)
            .justifyContent(FlexAlign.Center)
            .backgroundColor(Theme.ACCENT)
            .borderRadius(10)
            .onClick(() => {
              this.pickPhoto();
            })

            Row({ space: 8 }) {
              Text('⟳')
                .fontSize(14)
                .fontColor(Theme.ACCENT)
              Text(this.fetchingPhoto ? '正在找图…' : '自动补图（gfriends）')
                .fontSize(13)
                .fontColor(Theme.TEXT)
            }
            .width('100%')
            .height(42)
            .justifyContent(FlexAlign.Center)
            .backgroundColor(Theme.CARD_HI)
            .borderRadius(10)
            .border({ width: 0.5, color: '#26FFFFFF' })
            .onClick(() => {
              this.fetchPhotos();
            })

            Text('或者粘图片直链（只收白名单图床）')
              .fontSize(10)
              .fontColor(Theme.TEXT_FAINT)
              .width('100%')
              .margin({ top: 2 })

            TextInput({ placeholder: 'https://...jpg', text: this.photoUrl })
              .height(38)
              .fontSize(12)
              .fontColor(Theme.TEXT)
              .placeholderColor(Theme.TEXT_FAINT)
              .placeholderFont({ size: 11 })
              .backgroundColor(Theme.CARD_HI)
              .borderRadius(8)
              .padding({ left: 10, right: 10 })
              .width('100%')
              .onChange((v: string) => {
                this.photoUrl = v;
              })

            Row({ space: 10 }) {
              Blank()
              Text('关闭')
                .fontSize(12)
                .fontColor(Theme.TEXT_DIM)
                .padding({ left: 14, right: 14, top: 7, bottom: 7 })
                .onClick(() => {
                  this.showAddPhoto = false;
                  this.photoUrl = '';
                })
              Text(this.addingPhoto ? '保存中…' : '保存直链')
                .fontSize(12)
                .fontColor(Theme.ACCENT_INK)
                .padding({ left: 18, right: 18, top: 7, bottom: 7 })
                .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
                .backgroundColor(Theme.accentAlpha(0.22))
                .border({ width: 0.75, color: Theme.inkAlpha(0.50) })
                .borderRadius(16)
                .onClick(() => {
                  this.addPhoto();
                })
            }
            .width('100%')
          }
          .width('88%')
          .padding(16)
          .backgroundColor(Theme.BG_RAISED)
          .borderRadius(16)
          .border({ width: 0.5, color: '#26FFFFFF' })
          .onClick(() => {
            // 吞掉点击，避免穿到遮罩
          })
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.Center)
        .backgroundColor('#99000000')
        .onClick(() => {
          this.showAddPhoto = false;
        })
      }

      // Phase 4：人设衣橱沉浸相册弹层（支持顶部切换「看剧照 | 看对应作品」）
      if (this.activeOutfit !== undefined) {
        Column() {
          Column({ space: 12 }) {
            Row({ space: 8 }) {
              Text(`${this.data.name} · ${this.activeOutfit.name}`)
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor('#FFFFFF')
                .layoutWeight(1)
                .maxLines(1)
              Row({ space: 4 }) {
                Text('剧照')
                  .fontSize(11)
                  .fontColor(this.outfitViewMode === 'stills' ? Theme.ON_ACCENT : Theme.TEXT_DIM)
                  .padding({ left: 9, right: 9, top: 4, bottom: 4 })
                  .backgroundColor(this.outfitViewMode === 'stills' ? Theme.ACCENT : '#22FFFFFF')
                  .borderRadius(11)
                  .onClick(() => { this.outfitViewMode = 'stills'; })
                Text('对应作品')
                  .fontSize(11)
                  .fontColor(this.outfitViewMode === 'films' ? Theme.ON_ACCENT : Theme.TEXT_DIM)
                  .padding({ left: 9, right: 9, top: 4, bottom: 4 })
                  .backgroundColor(this.outfitViewMode === 'films' ? Theme.ACCENT : '#22FFFFFF')
                  .borderRadius(11)
                  .onClick(() => { this.outfitViewMode = 'films'; })
              }
              SymbolGlyph($r('sys.symbol.xmark'))
                .fontSize(14)
                .fontColor(['#B3FFFFFF'])
                .padding(4)
                .onClick(() => { this.activeOutfit = undefined; })
            }
            .width('100%')

            Scroll() {
              if (this.outfitViewMode === 'stills') {
                Flex({ wrap: FlexWrap.Wrap, justifyContent: FlexAlign.SpaceBetween }) {
                  ForEach(this.activeOutfit.stills, (st: WardrobeStill) => {
                    Column({ space: 4 }) {
                      Image(Store.I.img(st.portrait_url !== undefined && st.portrait_url.length > 0 ? st.portrait_url : st.url))
                        .width('100%')
                        .aspectRatio(0.67)
                        .objectFit(ImageFit.Cover)
                        .borderRadius(10)
                        .backgroundColor(Theme.CARD)
                      Text(st.number)
                        .fontSize(10)
                        .fontColor(Theme.ACCENT_INK)
                    }
                    .width('48.5%')
                    .margin({ bottom: 10 })
                    .alignItems(HorizontalAlign.Start)
                    .onClick(() => {
                      if (st.metadata_id > 0) {
                        this.activeOutfit = undefined;
                        const dp: DetailParams = { id: st.metadata_id };
                        router.pushUrl({ url: 'pages/DetailPage', params: dp });
                      }
                    })
                  }, (st: WardrobeStill) => `wds-${st.still_key}`)
                }
                .width('100%')
              } else {
                Column({ space: 8 }) {
                  ForEach(this.outfitUniqueFilms(this.activeOutfit), (st: WardrobeStill) => {
                    Row({ space: 10 }) {
                      Image(Store.I.img(st.url))
                        .width(86)
                        .height(54)
                        .objectFit(ImageFit.Cover)
                        .borderRadius(8)
                      Column({ space: 3 }) {
                        Text(st.number)
                          .fontSize(12)
                          .fontWeight(FontWeight.Bold)
                          .fontColor(Theme.ACCENT_INK)
                        Text(st.title)
                          .fontSize(11.5)
                          .fontColor(Theme.TEXT)
                          .maxLines(2)
                          .textOverflow({ overflow: TextOverflow.Ellipsis })
                      }
                      .alignItems(HorizontalAlign.Start)
                      .layoutWeight(1)
                    }
                    .width('100%')
                    .padding(8)
                    .backgroundColor(Theme.CARD)
                    .borderRadius(10)
                    .onClick(() => {
                      this.activeOutfit = undefined;
                      const dp: DetailParams = { id: st.metadata_id };
                      router.pushUrl({ url: 'pages/DetailPage', params: dp });
                    })
                  }, (st: WardrobeStill) => `wdf-${st.metadata_id}`)
                }
                .width('100%')
              }
            }
            .constraintSize({ maxHeight: 420 })
            .scrollBar(BarState.Off)
          }
          .width('100%')
          .padding(16)
          .backgroundBlurStyle(BlurStyle.COMPONENT_THICK)
          .backgroundColor('#EE111018')
          .borderRadius({ topLeft: 20, topRight: 20 })
          .border({ width: 0.75, color: '#2EFFFFFF' })
          .onClick(() => {})
        }
        .width('100%')
        .height('100%')
        .justifyContent(FlexAlign.End)
        .backgroundColor('#88000000')
        .onClick(() => { this.activeOutfit = undefined; })
      }

      if (this.toast.length > 0) {
        Text(this.toast)
          .fontSize(12)
          .fontColor('#FFFFFF')
          .padding({ left: 16, right: 16, top: 8, bottom: 8 })
          .backgroundColor('#CC000000')
          .borderRadius(16)
          .position({ x: '50%', y: '88%' })
          .translate({ x: -40 })
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
  }
}
