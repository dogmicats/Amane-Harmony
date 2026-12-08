import { router } from '@kit.ArkUI';
import { BusinessError } from '@kit.BasicServicesKit';
import { httpGet, httpPost } from '../../common/Http';
import { Store } from '../../common/Store';
import { Theme } from '../../common/Theme';
import { NavBarWatch } from '../../common/NavBarWatch';
import { Personalize } from '../../common/Personalize';
import { BuildConfig } from '../../common/BuildConfig';
import { ChipOption, SortOption } from '../../common/BrowseOptions';
import { MergeBar } from '../merge/MergeBar';
import { KeywordBox } from '../../view/KeywordBox';
import { BottomSheet, ChipGroup, ChipRow, SortSheet, ToolPill } from '../../view/ListSheets';
import { GlassBox, GlassCapsule, GlassSearchBar, PageTitle } from '../../view/GlassKit';
import { ImmersiveGlass } from '../../common/ImmersiveGlass';
import {
  FacetItem, FacetList, FacetParams, FacetPick, facetLabel, pickOf, safeFacetList
} from './FacetTypes';
import { PlotTagItem, PlotTagPageParams, fetchPlotTags } from '../../common/ChaptersApi';

const PAGE_SIZE: number = 40;

/**
 * 标签/系列列表的**跨重建缓存**（2.6.2.20）。
 *
 * 用户 21:50：在「演员」和「标签」之间互切时，页面先出来、再整页转圈重载一次。
 * TabContent 重建 → `aboutToAppear()` 里的 `reload()` 会清空 items 并置 `loading = true`，
 * 于是每一刀都是「空页 + 转圈」。这里按 `kind` 各留一份上次结果：
 * 重建时先铺出来（零等待），再静默换新。
 */
let FAC_CACHE: Map<string, FacetItem[]> = new Map<string, FacetItem[]>();
let FAC_TOTAL: Map<string, number> = new Map<string, number>();

/**
 * 公开扩展 facets：底部「标签」Tab —— 分类浏览入口。
 *
 * 为什么要单独一页：影片详情里的标签以前只是死文本，媒体库只能按库翻，
 * 想「顺着一个标签看下去」没有入口。这里把上游统一的 facet 体系
 * （标签 / 系列 / 制片商 / 我的标签）做成同一套网格，点进去就是该分类的影片墙。
 *
 * 这一版补三件事：
 *  - 系列 / 标签卡片左侧拼最近几部的海报，系列一眼能认出来（标签的缩略图
 *    只在这一页出现，影片详情页的标签行保持纯文字）；
 *  - 卡片右下角可以直接收藏这个分类。分类收藏是 amane 自己的 is_favorite 位，
 *    和「影片收藏 → 自动入库」是两条链路，这里不写收藏表也不搬文件；
 *  - 排序多了「最近更新」（分类内最新一部影片的入库时间）和「最新发布」
 *    （分类内最晚发行日），由服务端算好再返回。
 *
 * 阅览体验取舍：
 *  - 默认按「作品数」倒序，先看到真正有内容的大分类，而不是名字排序的头几个生僻词；
 *  - 三个卡片一行、缩略图铺满整张卡、名字压在底部渐变上：图片是主角，一屏能看十几个；

 *  - 搜索防抖 350ms，切换分类立即重载，触底自动续页。
 */
@Component
export struct FacetsTab {
  /** 海报列数：设置页与双指捏合共用同一个值（2.5.2）。 */
  @StorageProp('amaneCols') posterCols: number = 3;
  @Prop @Watch('onRefresh') refreshKey: number = 0;
  /** 顶部状态栏高度（真全屏下顶栏要让出这么多，见 Index.readInsets）。 */
  @StorageProp('amaneTopInset') topInset: number = 30;
  @State items: FacetItem[] = [];
  /** 标签网格的控制器：底栏自动收起与回顶弹簧保护用。 */
  private sc: Scroller = new Scroller();
  private atTop: boolean = true;
  /** 七十二改：上一次喂给底栏的偏移（只做节流；位移来自 `onScroll` 的参数，不读布局）。 */
  private lastNavOff: number = -1;
  /** 导航栈 / 材质档位（五十五改）：整页套 Navigation 只为拿到标题栏这个材质落点。 */
  private navStack: NavPathStack = new NavPathStack();
  @StorageProp('amaneGlass') glassLevel: number = 2;
  @State total: number = 0;
  @State loading: boolean = true;
  @State loadingMore: boolean = false;
  @State error: string = '';
  @State tip: string = '';
  @State keyword: string = '';
  @State kind: string = 'tag';
  /** 上半屏横滑（2026-11-15）：Index 拦下翻页后写 `facet|<dir>|<时间戳>` 到这里。 */
  @StorageProp('inPageSwipe') @Watch('onInPageSwipe') inPageSwipe: string = '';
  private lastSwipe: string = '';
  @State sortBy: string = 'count';
  @State order: string = 'desc';
  @State onlyFav: boolean = false;
  /** 我的评分筛选：''=不限 / none=未给星 / 1..5 */
  @State rating: string = '';
  /** 随机排序的 seed：翻页带回去，顺序才不会每页重摇。 */
  @State seed: number = 0;
  /** 是否把隐藏的标签也列出来（默认不列）。 */
  @State includeHidden: boolean = false;
  @State hiddenCount: number = 0;
  /** 多选合并态：长按卡片进入，这时候点卡片是「选中」而不是「进去」。 */
  @State selecting: boolean = false;
  /** 选中项自带名字/作品数：换搜索词、翻页后当前列表里可能已经没有它了。 */
  @State picked: FacetPick[] = [];
  @State showSort: boolean = false;
  @State showFilter: boolean = false;
  /** logo 取不到的厂牌 id：退回首字圆圈，别留一块空白（服务端解不了 BMP 型 ico）。 */
  @State logoFailed: number[] = [];
  private tipTimer: number = -1;
  private kinds: ChipOption[] = [
    { key: 'tag', label: '标签' },
    { key: 'plot', label: '剧情' },
    { key: 'series', label: '系列' },
    { key: 'director', label: '导演' },
    { key: 'studio', label: '制片商' },
    { key: 'user_tag', label: '我的标签' }
  ];
  private favOptions: ChipOption[] = [
    { key: '', label: '不限' },
    { key: '1', label: '只看收藏' }
  ];
  /** 我的评分：没打分的排在最前，用户要「找出想打分但忘了打的」。 */
  private ratingOptions(): ChipOption[] {
    return [
      { key: '', label: '不限' },
      { key: 'none', label: '未给星' },
      { key: '5', label: '★5' },
      { key: '4', label: '★4' },
      { key: '3', label: '★3' },
      { key: '2', label: '★2' },
      { key: '1', label: '★1' }
    ];
  }

  aboutToAppear(): void {
    // 切回本 tab（TabContent 重建）：先铺上次的列表，**不转圈**，再静默换新
    const cached: FacetItem[] | undefined = FAC_CACHE.get(this.kind);
    if (cached !== undefined && cached.length > 0) {
      this.items = cached;
      const t: number | undefined = FAC_TOTAL.get(this.kind);
      this.total = t === undefined ? cached.length : t;
      this.loading = false;
      this.load(0, false);
      return;
    }
    this.reload();
  }

  aboutToDisappear(): void {
    if (this.tipTimer >= 0) {
      clearTimeout(this.tipTimer);
      this.tipTimer = -1;
    }
  }

  onRefresh(): void {
    // 外部刷新：有内容就静默换，别清空重来
    if (this.items.length > 0) {
      this.load(0, false);
      return;
    }
    this.reload();
  }

  /** 只有标签和系列有「最近更新 / 最新发布」：其他分类的影片量太小，加了也是噪音。 */
  private hasTimeSort(): boolean {
    return this.kind === 'tag' || this.kind === 'series';
  }

  /**
   * 导演 / 制片商走「长条」版式：一行一个，横排 8 张海报连成一大条。
   *
   * 为什么单独给这两种：标签和系列的名字短、彼此靠名字区分，3 列网格一屏能看十五个；
   * 导演和制片商要靠「拍了哪些片」来认人/认厂，3 列小卡只塞得下 3 张图，
   * 一条长图的辨识度高得多（用户明确要求「每一排一个导演」）。
   * 这不是漏改成网格，是两种版式。
   */
  private isLane(): boolean {
    return this.kind === 'director' || this.kind === 'studio';
  }

  private pageSize(): number {
    return this.isLane() ? 20 : PAGE_SIZE;
  }

  private sortOptions(): SortOption[] {
    if (this.hasTimeSort()) {
      return [
        { key: 'count', label: '作品数', def: 'desc' },
        { key: 'name', label: '名称', def: 'asc' },
        { key: 'recent_update', label: '最近更新', def: 'desc' },
        { key: 'recent_release', label: '最新发布', def: 'desc' },
        { key: 'random', label: '随机', def: 'desc' }
      ];
    }
    return [
      { key: 'count', label: '作品数', def: 'desc' },
      { key: 'name', label: '名称', def: 'asc' },
      { key: 'my_rating', label: '我的评分', def: 'desc' }
    ];
  }

  /** 抽屉里「隐藏」这一组的文案：把数量写进选项里，不用再单开一行提示。 */
  private hiddenOptions(): ChipOption[] {
    return [
      { key: '', label: '不列出' },
      { key: '1', label: this.hiddenCount > 0 ? `列出隐藏 ${this.hiddenCount}` : '列出隐藏' }
    ];
  }

  /** 生效的筛选条数（排序不算）：只看收藏 / 列出隐藏。 */
  private filterCount(): number {
    let n: number = 0;
    if (this.onlyFav) {
      n++;
    }
    if (this.includeHidden) {
      n++;
    }
    if (this.rating.length > 0) {
      n++;
    }
    return n;
  }

  private buildUrl(offset: number): string {
    const parts: string[] = [
      `offset=${offset}`,
      `limit=${this.pageSize()}`,
      `sort_by=${this.sortBy}`,
      `order=${this.order}`
    ];
    if (this.keyword.length > 0) {
      parts.push(`search=${encodeURIComponent(this.keyword)}`);
    }
    // 上游只有 tag/series/studio/publisher 支持 favorite；user_tag 传了会 400
    if (this.onlyFav && this.kind !== 'user_tag') {
      parts.push('favorite=true');
    }
    if (this.includeHidden) {
      parts.push('include_hidden=true');
    }
    if (this.rating.length > 0) {
      parts.push(`rating=${this.rating}`);
    }
    if (this.sortBy === 'random' && this.seed > 0) {
      parts.push(`seed=${this.seed}`);
    }
    return `${Store.I.user}/api/user/facets/${this.kind}?${parts.join('&')}`;
  }

  private reload(): void {
    // 筛选/排序真的变了才走这里：缓存一并作废（否则重建时又铺回旧条件的结果）
    FAC_CACHE.delete(this.kind);
    FAC_TOTAL.delete(this.kind);
    this.items = [];
    this.total = 0;
    this.error = '';
    this.loading = true;
    this.load(0, false);
  }

  private async load(offset: number, append: boolean): Promise<void> {
    if (this.kind === 'plot') {
      try {
        const list: PlotTagItem[] = await fetchPlotTags(false, 120, this.keyword);
        const mapped: FacetItem[] = [];
        for (let i = 0; i < list.length; i++) {
          const p = list[i];
          const f: FacetItem = {
            id: p.id,
            name: p.name,
            count: p.count === undefined ? 0 : p.count,
            posters: p.cover !== undefined && p.cover.length > 0 ? [p.cover] : [],
            posterItems: [],
            topTags: [],
            isFavorite: false,
            logo: '',
            lastRelease: '',
            lastAdded: '',
            isHidden: false,
            prefixes: [],
            cover: ''
          };
          mapped.push(f);
        }
        this.items = mapped;
        this.total = mapped.length;
        FAC_CACHE.set(this.kind, this.items);
        FAC_TOTAL.set(this.kind, this.total);
      } catch (e) {
        this.error = '剧情桥段加载失败';
      }
      this.loading = false;
      this.loadingMore = false;
      return;
    }
    try {
      const text: string = await httpGet(this.buildUrl(offset), Store.I.token);
      const data: FacetList = safeFacetList(JSON.parse(text) as FacetList);
      this.items = append ? this.items.concat(data.items) : data.items;
      this.total = data.total;
      this.seed = data.seed;
      this.hiddenCount = data.hiddenCount;
      if (!append) {
        FAC_CACHE.set(this.kind, this.items);
        FAC_TOTAL.set(this.kind, this.total);
      }
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] facets: ${e.code} ${e.message}`);
      if (!append) {
        this.error = e.code === 404
          ? '服务端未启用分类扩展（需 amane-user 1.3.3+）'
          : '加载失败，点这里重试';
      }
    }
    this.loading = false;
    this.loadingMore = false;
  }

  private loadMore(): void {
    if (this.loadingMore || this.loading || this.items.length >= this.total) {
      return;
    }
    this.loadingMore = true;
    this.load(this.items.length, true).catch(() => {
      this.loadingMore = false;
    });
  }

  private showTip(text: string): void {
    if (this.tipTimer >= 0) {
      clearTimeout(this.tipTimer);
      this.tipTimer = -1;
    }
    this.tip = text;
    this.tipTimer = setTimeout(() => {
      this.tipTimer = -1;
      this.tip = '';
    }, 2600);
  }

  /**
   * 换大类。切走时要顺手清掉这个大类不支持的筛选/排序，
   * 否则会出现「按钮消失了但条件还在生效」——用户看到一个筛过的列表却找不到原因。
   */
  private pickKind(key: string): void {
    if (this.kind === key) {
      return;
    }
    this.kind = key;
    this.endSelect();
    // user_tag 不支持 favorite 筛选
    if (key === 'user_tag') {
      this.onlyFav = false;
    }
    // 只有标签有隐藏位
    if (key !== 'tag') {
      this.includeHidden = false;
    }
    // 切到不支持时间排序的分类时把排序拉回作品数，否则会带一个它没有的排序值
    if (!this.hasTimeSort() && (this.sortBy === 'recent_update' ||
      this.sortBy === 'recent_release')) {
      this.sortBy = 'count';
      this.order = 'desc';
    }
    this.showSort = false;
    this.showFilter = false;
    this.reload();
  }

  /** Index 拦下翻页后发来的「切大类」指令。 */
  onInPageSwipe(): void {
    const raw: string = this.inPageSwipe;
    if (raw.length === 0 || raw === this.lastSwipe) {
      return;
    }
    this.lastSwipe = raw;
    const parts: string[] = raw.split('|');
    if (parts.length < 2 || parts[0] !== 'facet') {
      return;
    }
    const dir: number = Number(parts[1]);
    if (dir === 1 || dir === -1) {
      this.swipeKind(dir);
    }
  }

  /**
   * 上半屏横滑切大类（2026-11-15；dir：1 = 下一个，-1 = 上一个）。
   * 走 `pickKind` 而不是直接改 `this.kind` —— 切大类要顺手清掉它不支持的筛选/排序与多选态。
   */
  private swipeKind(dir: number): void {    let at: number = -1;
    for (let i = 0; i < this.kinds.length; i++) {
      if (this.kinds[i].key === this.kind) {
        at = i;
        break;
      }
    }
    if (at < 0) {
      return;
    }
    const next: number = at + dir;
    if (next < 0 || next >= this.kinds.length) {
      return;
    }
    this.pickKind(this.kinds[next].key);
  }

  /**
   * 点排序项：只负责「换成这一项」，方向由抽屉里当前行的 ↑/↓ 单独控制。
   * 再点一次「随机」= 重摇一批（清掉 seed，让服务端重新发一个）。
   */
  private pickSort(key: string): void {
    this.sortBy = key;
    if (key === 'random') {
      this.seed = 0;
      this.reload();
      return;
    }
    this.order = key === 'name' ? 'asc' : 'desc';
    this.seed = 0;
    this.reload();
  }

  private toggleOrder(): void {
    this.order = this.order === 'desc' ? 'asc' : 'desc';
    this.reload();
  }

  /** 工具条胶囊上的短标签（长句塞不进胶囊）。 */
  private sortLabel(): string {
    for (let i = 0; i < this.sortOptions().length; i++) {
      if (this.sortOptions()[i].key === this.sortBy) {
        return this.sortOptions()[i].label;
      }
    }
    return '作品数';
  }

  private open(f: FacetItem): void {
    if (this.kind === 'plot') {
      const pp: PlotTagPageParams = { tagId: f.id, tagName: f.name };
      router.pushUrl({ url: 'pages/PlotTagPage', params: pp });
      return;
    }
    // 自建分类（覆盖层里新起的系列 / 标签）在库里没有 id：仍进分类影片墙，
    // 由服务端按**名字**把库里 + 覆盖层里属于它的片一起取出来（2.5.5.4）。
    const params: FacetParams = { kind: this.kind, id: f.virtual === true ? 0 : f.id, name: f.name };
    router.pushUrl({ url: 'ext/facets/FacetPage', params: params });
  }

  private isPicked(id: number): boolean {
    for (let i = 0; i < this.picked.length; i++) {
      if (this.picked[i].id === id) {
        return true;
      }
    }
    return false;
  }

  /** 长按起手：进入多选并把按住的这一项捎上。 */
  private beginSelect(f: FacetItem): void {
    if (!BuildConfig.ENABLE_FACET_MULTISELECT) {
      return;
    }
    this.selecting = true;
    if (!this.isPicked(f.id)) {
      this.picked = this.picked.concat([pickOf(f)]);
    }
  }

  /**
   * 点选 / 取消。选中项连名字和作品数一起存，所以换搜索词、翻页之后
   * 它即使不在当前列表里，也仍然是一个完整可用的选中项。
   */
  private togglePick(f: FacetItem): void {
    const next: FacetPick[] = [];
    let removed: boolean = false;
    for (let i = 0; i < this.picked.length; i++) {
      if (this.picked[i].id === f.id) {
        removed = true;
      } else {
        next.push(this.picked[i]);
      }
    }
    if (!removed) {
      next.push(pickOf(f));
    }
    this.picked = next;
    if (next.length === 0) {
      this.selecting = false;
    }
  }

  /**
   * 「已选」面板里摘掉一项。摘空了也**不退**多选：
   * 面板正开着的时候把操作条抽掉，等于在弹层上抽掉自己的宿主，容易闪一下。
   * 退出多选只走「取消」那一路。
   */
  private removePick(id: number): void {
    const next: FacetPick[] = [];
    for (let i = 0; i < this.picked.length; i++) {
      if (this.picked[i].id !== id) {
        next.push(this.picked[i]);
      }
    }
    this.picked = next;
  }

  private endSelect(): void {
    this.selecting = false;
    this.picked = [];
  }

  /** 多选结束：重拉列表。 */
  private onMerged(): void {
    this.reload();
  }

  /**
   * 分类收藏：先本地翻转再落库，失败时回滚。
   *
   * 收藏位是服务端的布尔值（动作是「置为」不是「取反」），所以要把目标值传上去，
   * 连点两下也不会因为请求乱序而停在错误状态之外——最后到达的那次带的是它自己的目标值。
   */
  private async toggleFav(f: FacetItem): Promise<void> {
    if (f.id <= 0) {
      return;
    }
    const want: boolean = !f.isFavorite;
    this.applyFav(f.id, want);
    const body: string = JSON.stringify({ favorite: want });
    try {
      await httpPost(`${Store.I.user}/api/user/facets/${this.kind}/${f.id}/favorite`, Store.I.token, body);
      if (this.onlyFav && !want) {
        this.reload();
      }
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] facet favorite: ${e.code} ${e.message}`);
      this.applyFav(f.id, !want);
      this.showTip(e.code === 404
        ? `服务端未启用分类收藏（${Store.I.user}，需 1.3.3+）`
        : '收藏失败，请重试');
    }
  }

  private applyFav(id: number, fav: boolean): void {
    const next: FacetItem[] = [];
    for (let i = 0; i < this.items.length; i++) {
      const it: FacetItem = this.items[i];
      if (it.id !== id) {
        next.push(it);
        continue;
      }
      next.push({
        id: it.id, name: it.name, count: it.count, posters: it.posters,
        posterItems: it.posterItems,
        topTags: it.topTags,
        isFavorite: fav, lastRelease: it.lastRelease, lastAdded: it.lastAdded,
        isHidden: it.isHidden, prefixes: it.prefixes, logo: it.logo
      });
    }
    this.items = next;
  }

  /**
   * 系列 / 标签封面：最多三张海报横向并排，铺满整张卡片。
   * 与影片详情页的系列条、分类影片墙标题栏保持同一套「三张横排」视觉。
   */
  @Builder
  Cell(f: FacetItem) {
    Stack({ alignContent: Alignment.TopEnd }) {
      Stack({ alignContent: Alignment.BottomStart }) {
        Row({ space: 1 }) {
          // 用户换过的封面（含 GIF）优先：列表里也要跟着变，不然只有点进去才看得到
          if (f.cover !== undefined && f.cover !== null && f.cover.length > 0) {
            Image(Store.I.img(f.cover))
              .width('100%')
              .height('100%')
              .objectFit(ImageFit.Cover)
              .backgroundColor(Theme.CARD_HI)
              .alt($r('app.media.placeholder'))
          } else if (f.posters.length === 0) {
            Column() {
              Text(this.kind === 'series' ? '系' : '#')
                .fontSize(18)
                .fontColor(Theme.TEXT_FAINT)
            }
            .width('100%')
            .height('100%')
            .justifyContent(FlexAlign.Center)
            .backgroundColor(Theme.CARD_HI)
          } else {
            ForEach(f.posters.slice(0, 3), (p: string, i: number) => {
              Image(Store.I.img(p))
                .width(`${(100 / Math.min(3, f.posters.length)).toFixed(2)}%`)
                .height('100%')
                .objectFit(ImageFit.Cover)
                .backgroundColor(Theme.CARD_HI)
                .alt($r('app.media.placeholder'))
            }, (p: string, i: number) => `fp-${f.id}-${i}`)
          }
        }
        .width('100%')
        .height('100%')

        // 底部渐变：名字压在图上也要看得清，同时不再为文字单独留一块空白
        Column()
          .width('100%')
          .height('58%')
          .linearGradient({
            angle: 180,
            colors: [['#00000000', 0], ['#B80B0B0F', 0.5], ['#F20B0B0F', 1]]
          })

        Column({ space: 1 }) {
          Text(f.name.length > 0 ? f.name : '未命名')
            .fontSize(11)
            .fontWeight(FontWeight.Medium)
            .fontColor('#FFFFFF')
            .maxLines(2)
            .lineHeight(14)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
          Text(f.isHidden ? `${f.count} 部 · 已隐藏` : `${f.count} 部`)
            .fontSize(9)
            .fontColor(f.isHidden ? Theme.GOLD : '#B9B9C6')
            .maxLines(1)
            .width('100%')
        }
        .alignItems(HorizontalAlign.Start)
        .width('100%')
        .padding({ left: 8, right: 8, bottom: 6, top: 2 })
      }
      .width('100%')
      .height('100%')

      Text(f.isFavorite ? '♥' : '♡')
        .fontSize(13)
        .fontColor(f.isFavorite ? Theme.ACCENT : '#FFFFFF')
        .width(22)
        .height(22)
        .textAlign(TextAlign.Center)
        .backgroundColor('#8C000000')
        .borderRadius(11)
        .margin({ top: 5, right: 5 })
        .onClick(() => {
          this.toggleFav(f);
        })
    }
    .width('100%')
    .height(92)
    .backgroundColor(Theme.CARD_HI)
    .borderRadius(10)
    .border({ width: this.isPicked(f.id) ? 2 : 0, color: Theme.ACCENT })
    .clip(true)
    .opacity(f.isHidden ? 0.55 : 1)
    .onClick(() => {
      if (this.selecting) {
        this.togglePick(f);
      } else {
        this.open(f);
      }
    })
    .gesture(
      LongPressGesture({ repeat: false })
        .onAction(() => {
          this.beginSelect(f);
        })
    )
  }

  /**
   * 长条卡（导演 / 制片商）：一整排海报 + 左下角名字。
   *
   * 张数由服务端给（POSTER_KINDS：导演/制片商 8 张），这里按实际数量均分宽度，
   * 所以只有 3 部的冷门导演也能铺满整条，不会右边空一截。
   */
  @Builder
  LaneCell(f: FacetItem) {
    Stack({ alignContent: Alignment.TopEnd }) {
      Stack({ alignContent: Alignment.BottomStart }) {
        Row() {
          // 同 Cell：换过的封面优先（工厂 / 导演这条长条版式也要一致）
          if (f.cover !== undefined && f.cover !== null && f.cover.length > 0) {
            Image(Store.I.img(f.cover))
              .width('100%')
              .height('100%')
              .objectFit(ImageFit.Cover)
              .backgroundColor(Theme.CARD_HI)
              .alt($r('app.media.placeholder'))
          } else if (f.posters.length === 0) {
            Column() {
              Text(this.kind === 'director' ? '导' : '厂')
                .fontSize(20)
                .fontColor(Theme.TEXT_FAINT)
            }
            .width('100%')
            .height('100%')
            .justifyContent(FlexAlign.Center)
            .backgroundColor(Theme.CARD_HI)
          } else {
            ForEach(f.posters, (p: string, i: number) => {
              Image(Store.I.img(p))
                .width(`${(100 / f.posters.length).toFixed(2)}%`)
                .height('100%')
                .objectFit(ImageFit.Cover)
                .backgroundColor(Theme.CARD_HI)
                .alt($r('app.media.placeholder'))
            }, (p: string, i: number) => `lp-${f.id}-${i}`)
          }
        }
        .width('100%')
        .height('100%')

        // 左侧到右下的渐变：名字压在照片上也要看得清
        Column()
          .width('100%')
          .height('100%')
          .linearGradient({
            angle: 90,
            colors: [['#E60B0B0F', 0], ['#A60B0B0F', 0.45], ['#00000000', 1]]
          })

        Column({ space: 2 }) {
          if (this.kind === 'studio') {
            // 厂牌头像 = 和演员头像一样的圆圈。以前是一块白色圆角矩形，
            // 图 404 / 格式解不了时就是一整块白板（用户报的「方块里没内容」）。
            // 现在底子永远是首字圆圈，取到真 logo 才盖上去，取不到也有字。
            Stack() {
              Text(this.studioInitial(f))
                .fontSize(15)
                .fontWeight(FontWeight.Bold)
                .fontColor(Theme.ACCENT)
              if (f.logo.length > 0 && this.logoFailed.indexOf(f.id) < 0) {
                Image(`${Store.I.user}${f.logo}?token=${encodeURIComponent(Store.I.token)}`)
                  .width(44)
                  .height(44)
                  .objectFit(ImageFit.Contain)
                  .backgroundColor('#FFFFFF')
                  .borderRadius(22)
                  .onError(() => {
                    this.markLogoFailed(f.id);
                  })
              }
            }
            .width(44)
            .height(44)
            .borderRadius(22)
            .clip(true)
            .backgroundColor(Theme.CARD_HI)
            .border({ width: 0.5, color: '#33FFFFFF' })
            .margin({ bottom: 5 })
          }
          Text(f.name.length > 0 ? f.name : '未命名')
            .fontSize(15)
            .fontWeight(FontWeight.Bold)
            .fontColor('#FFFFFF')
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
          Text(this.laneSub(f))
            .fontSize(9)
            .fontColor(f.isHidden ? Theme.GOLD : '#C7C7D2')
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
        }
        .alignItems(HorizontalAlign.Start)
        .width('58%')
        .padding({ left: 11, right: 11, bottom: 10 })
      }
      .width('100%')
      .height('100%')

      Text(f.isFavorite ? '♥' : '♡')
        .fontSize(13)
        .fontColor(f.isFavorite ? Theme.ACCENT : '#FFFFFF')
        .width(24)
        .height(24)
        .textAlign(TextAlign.Center)
        .backgroundColor('#8C000000')
        .borderRadius(12)
        .margin({ top: 6, right: 6 })
        .onClick(() => {
          this.toggleFav(f);
        })
    }
    .width('100%')
    .height(104)
    .backgroundColor(Theme.CARD_HI)
    .borderRadius(12)
    .border({ width: this.isPicked(f.id) ? 2 : 0, color: Theme.ACCENT })
    .clip(true)
    .opacity(f.isHidden ? 0.55 : 1)
    .onClick(() => {
      if (this.selecting) {
        this.togglePick(f);
      } else {
        this.open(f);
      }
    })
    .gesture(
      LongPressGesture({ repeat: false })
        .onAction(() => {
          this.beginSelect(f);
        })
    )
  }

  /** 长条卡副标题：片数 + 番号前缀 + 最近上映（没有的就跳过）。 */
  private laneSub(f: FacetItem): string {
    const parts: string[] = [`${f.count} 部`];
    // 制片商 / 发行商才带前缀：日文厂牌名认不出来时，SPSD/GHKQ 这种字母更好认
    if (f.prefixes.length > 0) {
      parts.push(f.prefixes.join('/'));
    }
    if (f.lastRelease.length > 0) {
      parts.push(`最近 ${f.lastRelease}`);
    }
    if (f.isHidden) {
      parts.push('已隐藏');
    }
    return parts.join(' · ');
  }

  /** 厂牌圆圈里的那个字：取名字首字，空名字给「厂」。 */
  private studioInitial(f: FacetItem): string {
    const name: string = f.name.length > 0 ? f.name : '厂';
    return name.substring(0, 1);
  }

  /** 记下取图失败的 id：之后这条只画首字圆圈，不再反复请求。 */
  private markLogoFailed(id: number): void {
    if (this.logoFailed.indexOf(id) >= 0) {
      return;
    }
    this.logoFailed = this.logoFailed.concat([id]);
  }

  /** 顶栏（五十五改）：两行 —— 标题 + 搜索/排序/筛选；大类切换一整条玻璃。 */
  @Builder
  TopBar() {
    Column({ space: 4 }) {
      // 第一行：左上角标题胶囊（46 / 20 Bold，与媒体库同规范）+ 右侧三颗真材质胶囊
      Row({ space: 6 }) {
        GlassBox({ radius: 23, padH: 14, padV: 9, mat: true }) {
          PageTitle({ text: facetLabel(this.kind) })
        }

        // 搜索：统一组件（收着是放大镜，点一下自己长成搜索栏），只筛当前列表
        GlassSearchBar({
          placeholder: `搜索${facetLabel(this.kind)}`,
          // 五十六改：与收藏页那颗放大镜同规格（42/21/18）
          boxH: 42,
          rowH: 46,
          radius: 21,
          iconSize: 18,
          mat: true,
          onCommit: (kw: string) => {
            if (kw === this.keyword) {
              return;
            }
            this.keyword = kw;
            this.reload();
          }
        })
        .layoutWeight(1)

        GlassCapsule({
          label: `${this.sortLabel()}`,
          fs: 12,
          padH: 9,
          padV: 8,
          radius: 12,
          maxW: 96,
          mat: true,
          onTap: () => {
            this.showSort = true;
          }
        })

        // user_tag 既没有收藏位也没有隐藏位，抽屉会是空的 —— 干脆不给入口
        if (this.kind !== 'user_tag') {
          GlassCapsule({
            label: this.filterCount() > 0 ? `筛选 ${this.filterCount()}` : '筛选',
            active: this.filterCount() > 0,
            fs: 12,
            padH: 9,
            padV: 8,
            radius: 12,
            mat: true,
            onTap: () => {
              this.showFilter = true;
            }
          })
        }
      }
      .width('100%')
      .height(46)
      .alignItems(VerticalAlign.Center)

      // 第二行：大类切换 —— **一整条**玻璃，文字直接贴玻璃、选中主题色（与收藏页同一套）
      Row() {
        Scroll() {
          Row({ space: 22 }) {
            ForEach(this.kinds, (k: ChipOption) => {
              Text(k.label)
                .fontSize(15)
                .fontWeight(this.kind === k.key ? FontWeight.Medium : FontWeight.Normal)
                .fontColor(this.kind === k.key ? Theme.ACCENT : '#C4FFFFFF')
                .textShadow({ radius: 8, color: '#80000000', offsetX: 0, offsetY: 1 })
                .onClick(() => {
                  if (this.kind !== k.key) {
                    this.pickKind(k.key);
                  }
                })
            }, (k: ChipOption) => `kind-${k.key}-${this.kind === k.key ? 1 : 0}`)
          }
          .padding({ left: 14, right: 22 })
          .height(42)
        }
        .scrollable(ScrollDirection.Horizontal)
        .scrollBar(BarState.Off)
        .layoutWeight(1)
        .align(Alignment.Start)
      }
      .width('100%')
      .height(42)
      .borderRadius(Theme.R_PILL)
      .systemMaterial(ImmersiveGlass.materialFor(this.glassLevel))
      .clip(true)
    }
    .width('100%')
    .padding({ left: 14, right: 14 })
  }

  /** 标题栏配置：高度 = 状态栏 + 46 + 4 + 42。 */
  private titleConfig(): NavigationCustomTitle {
    return {
      builder: () => {
        this.TitleShell()
      },
      height: this.barH()
    };
  }

  @Builder
  TitleShell() {
    Column() {
      this.TopBar()
    }
    .width('100%')
    .height('100%')
    .padding({ top: this.topInset })
  }

  /** 顶栏占的高度（内容让位用）。 */
  private barH(): number {
    return this.topInset + 92;
  }

  @Builder
  FilterSheet() {
    BottomSheet({
      title: `筛选${facetLabel(this.kind)}`,
      actionLabel: '重置',
      onAction: () => {
        this.onlyFav = false;
        this.includeHidden = false;
        this.rating = '';
        this.reload();
      },
      onConfirm: () => {
        this.showFilter = false;
      },
      tabInset: 84
    }) {
      if (this.kind !== 'user_tag') {
        ChipGroup({
          title: '收藏', options: this.favOptions, current: this.onlyFav ? '1' : '',
          onPick: (key: string) => {
            const want: boolean = key === '1';
            if (this.onlyFav === want) {
              return;
            }
            this.onlyFav = want;
            this.reload();
          }
        })
      }
      ChipGroup({
        title: '我的评分', options: this.ratingOptions(), current: this.rating,
        onPick: (key: string) => {
          if (this.rating === key) {
            return;
          }
          this.rating = key;
          this.reload();
        }
      })
      if (this.kind === 'tag') {
        ChipGroup({
          title: '隐藏', options: this.hiddenOptions(), current: this.includeHidden ? '1' : '',
          onPick: (key: string) => {
            const want: boolean = key === '1';
            if (this.includeHidden === want) {
              return;
            }
            this.includeHidden = want;
            this.reload();
          }
        })
      }
      if (this.kind === 'series') {
        Row({ space: 8 }) {
          Column({ space: 2 }) {
            Text('按属性筛系列')
              .fontSize(13)
              .fontColor(Theme.TEXT)
            Text('选若干标签，找同时具备这些属性的系列')
              .fontSize(10)
              .fontColor(Theme.TEXT_FAINT)
          }
          .alignItems(HorizontalAlign.Start)
          .layoutWeight(1)
          Text('›')
            .fontSize(16)
            .fontColor(Theme.TEXT_FAINT)
        }
        .width('100%')
        .padding({ top: 2, bottom: 2 })
        .onClick(() => {
          router.pushUrl({ url: 'ext/facets/SeriesByTagPage' });
        })
      }
    }
  }

  build() {
    // 五十五改：整页套 Navigation，顶栏进标题栏（真系统材质），分类卡片从玻璃底下穿过
    Navigation(this.navStack) {
    Stack({ alignContent: Alignment.Bottom }) {
      Column() {
        if (this.tip.length > 0) {
          Text(this.tip)
            .fontSize(10)
            .fontColor(Theme.DANGER)
            .width('100%')
            .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, bottom: 6 })
        }

        if (this.loading) {
          Column() {
            LoadingProgress()
              .width(28)
              .height(28)
              .color(Theme.ACCENT)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else if (this.error.length > 0) {
          Column({ space: 10 }) {
            Text('⌗')
              .fontSize(32)
              .fontColor(Theme.TEXT_FAINT)
            Text(this.error)
              .fontSize(12)
              .fontColor(Theme.TEXT_DIM)
              .onClick(() => {
                this.reload();
              })
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else if (this.items.length === 0) {
          Column({ space: 10 }) {
            Text('⌗')
              .fontSize(34)
              .fontColor(Theme.TEXT_FAINT)
            Text(this.keyword.length > 0
              ? `没有找到「${this.keyword}」`
              : (this.onlyFav ? '还没有收藏的分类' : `还没有${facetLabel(this.kind)}数据`))
              .fontSize(14)
              .fontColor(Theme.TEXT_DIM)
            Text(this.keyword.length > 0
              ? '换个关键字试试'
              : (this.onlyFav ? '点卡片右下角的小心心收藏这个分类' : '先去媒体库刮削几部影片'))
              .fontSize(11)
              .fontColor(Theme.TEXT_FAINT)
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else {
          Grid(this.sc) {
            ForEach(this.items, (f: FacetItem) => {
              GridItem() {
                if (this.isLane()) {
                  this.LaneCell(f)
                } else {
                  this.Cell(f)
                }
              }
            }, (f: FacetItem) => `facet-${this.kind}-${f.id}-${f.name}-${f.isFavorite ? 1 : 0}` +
              `-${this.selecting ? 1 : 0}${this.isPicked(f.id) ? 1 : 0}` +
              `${f.cover === undefined || f.cover === null || f.cover.length === 0 ? 0 : 1}`)

            if (this.items.length < this.total) {
              GridItem() {
                Column() {
                  if (this.loadingMore) {
                    LoadingProgress()
                      .width(20)
                      .height(20)
                      .color(Theme.TEXT_FAINT)
                  } else {
                    Text('加载更多')
                      .fontSize(11)
                      .fontColor(Theme.TEXT_FAINT)
                  }
                }
                .width('100%')
                .height(this.isLane() ? 52 : 92)
                .justifyContent(FlexAlign.Center)
                .onClick(() => {
                  this.loadMore();
                })
              }
            }
          }
          .columnsTemplate(this.isLane() ? '1fr' : Personalize.colsTemplate(this.posterCols))
          .gesture(PinchGesture({ fingers: 2 }).onActionEnd((event: GestureEvent) => {
            // 「一行一条长图」的版式本来就是一列，捏合没意义 —— 别改了列数又看不出变化
            if (!this.isLane()) {
              Personalize.zoom(event.scale);
            }
          }))
          .columnsGap(9)
          .rowsGap(9)
          // 平时底部留 84 给悬浮胶囊；多选时操作条自己让出了胶囊的位置，这里就收回
          // 五十五改：顶部让位放在网格自己的 padding（随内容滚走）→ 分类卡片能滑到玻璃底下
          .padding({
            left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, top: this.barH() + 6,
            bottom: this.selecting ? 10 : 84
          })
          .layoutWeight(1)
          .scrollBar(BarState.Off)
          .edgeEffect(EdgeEffect.Spring)
          // 2.8.3 真机修复：cachedCount(6, true) + ContentClipMode.SAFE_AREA 持续渲染 padding 与安全区内的行，
          // 彻底消除底栏下方黑边与上下边闪现/闪没。
          .cachedCount(6, true)
          .clipContent(ContentClipMode.BOUNDARY)
          .onReachEnd(() => {
            this.loadMore();
          })
          .onScrollIndex((first: number) => {
            this.atTop = first === 0;
            if (first === 0) {
              NavBarWatch.reset();
            }
          })
          .onDidScroll((scrollOffset: number, scrollState: ScrollState) => {
            if (scrollState === ScrollState.Idle) {
              return;
            }
            if (this.atTop) {
              const y: number = this.sc.currentOffset().yOffset;
              if (y <= 28) {
                NavBarWatch.reset();
                return;
              }
            }
            NavBarWatch.onDelta(scrollOffset);
          })
          .onScrollStop(() => {
            if (this.atTop && this.sc.currentOffset().yOffset <= 4) {
              NavBarWatch.reset();
            }
          })
        }

        // 选中项自带名字，所以换搜索词继续选，已选的那几个不会丢。
        if (this.selecting) {
          MergeBar({
            kind: this.kind,
            picked: this.picked,
            onRemove: (id: number) => {
              this.removePick(id);
            },
            onCancel: () => {
              this.endSelect();
              this.reload();
            },
            onMerged: () => {
              this.onMerged();
            }
          })
        }
      }
      .width('100%')
      .height('100%')
      .backgroundColor(Theme.BG)

      // 抽屉层：盖住整页，交给外层 Stack 贴底。和多选操作条同时出现时它在上面。
      if (this.showSort || this.showFilter) {
        Column()
          .width('100%')
          .height('100%')
          .backgroundColor('#99000000')
          .onClick(() => {
            this.showSort = false;
            this.showFilter = false;
          })

        if (this.showSort) {
          SortSheet({
            options: this.sortOptions(),
            current: this.sortBy,
            order: this.order,
            tabInset: 84,
            onPick: (key: string) => {
              // 已经选中的那一项：非随机就只是关掉抽屉；随机 = 重摇一批
              if (this.sortBy === key && key !== 'random') {
                this.showSort = false;
                return;
              }
              this.pickSort(key);
              this.showSort = false;
            },
            onToggleOrder: () => {
              this.toggleOrder();
            },
            onClose: () => {
              this.showSort = false;
            }
          })
        }
        if (this.showFilter) {
          this.FilterSheet()
        }
      }
    }
    .width('100%')
    .height('100%')
    // 五十六改：与演员页同因同治 —— 内容层不要再叠 expandSafeArea（媒体库/收藏没有它就不闪）
    }
    // 五十五改：Navigation 壳（与首页/媒体库/收藏/演员同构）
    .mode(NavigationMode.Stack)
    .hideBackButton(true)
    .hideToolBar(true)
    .title(this.titleConfig(), { barStyle: BarStyle.STACK })
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
  }
}
