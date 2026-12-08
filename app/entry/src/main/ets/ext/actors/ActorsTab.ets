import { curves, router } from '@kit.ArkUI';
import { BusinessError } from '@kit.BasicServicesKit';
import { httpGet } from '../../common/Http';
import { Store } from '../../common/Store';
import { Theme } from '../../common/Theme';
import { NavBarWatch } from '../../common/NavBarWatch';
import { SwipeSession } from '../../common/SwipeSession';
import { Personalize } from '../../common/Personalize';
import { ChipOption, SortOption } from '../../common/BrowseOptions';
import { ActorItem, ActorList, ActorParams, safeActorList } from './ActorTypes';
import { KeywordBox } from '../../view/KeywordBox';
import { BottomSheet, ChipGroup, SortSheet, ToolPill } from '../../view/ListSheets';
import { GlassBox, GlassCapsule, GlassSearchBar, PageTitle } from '../../view/GlassKit';
import { ImmersiveGlass } from '../../common/ImmersiveGlass';

const PAGE_SIZE: number = 30;

/**
 * 演员列表的**跨重建缓存**（2.6.2.20）。
 *
 * 用户 21:50：在「演员」和「标签」之间互切时，页面先出来、再整页转圈重载一次。
 * 原因是 TabContent 被销毁重建 → `aboutToAppear()` 里的 `reload()` 会清空 items 并置
 * `loading = true`，于是每一刀都是「空页 + 转圈」。把上次结果留在模块级：
 * 重建时先铺出来（零等待），再静默换新。
 */
let ACT_CACHE: ActorItem[] = [];
let ACT_TOTAL: number = 0;

/**
 * 公开扩展 actors：底部「演员」Tab。
 *
 * 版式与媒体库对齐（2.4.6.24）：一行标题、一行搜索、一行工具条，
 * 排序和筛选都收进底部抽屉。原来这里是「排序 chip 横滚 + 方向小球 + 性别/有头像/
 * 有资料一行 + 内联筛选面板」四层，屏幕上半屏全是控件，一屏看不到几个演员。
 *
 * **筛选项没有增减**，只是换了入口：性别 / 有头像 / 有资料 / 年龄 / 身高 /
 * 罩杯 / 胸围 / 出生地全部在「筛选」抽屉里，顺序也照旧。
 * 排序方向不再靠「再点一次同一个 chip」，而是抽屉里当前行的 ↑/↓ 胶囊。
 */
@Component
export struct ActorsTab {
  /** 海报列数：设置页与双指捏合共用同一个值（2.5.2）。 */
  @StorageProp('amaneCols') posterCols: number = 3;
  @Prop @Watch('onRefresh') refreshKey: number = 0;
  /** 顶部状态栏高度（真全屏下顶栏要让出这么多，见 Index.readInsets）。 */
  @StorageProp('amaneTopInset') topInset: number = 30;
  /** 材质档位（五十一改）：与媒体库/收藏同一来源。 */
  @StorageProp('amaneGlass') glassLevel: number = 2;
  @State items: ActorItem[] = [];
  /** 演员网格的控制器：底栏自动收起与回顶弹簧保护用。 */
  private sc: Scroller = new Scroller();
  private atTop: boolean = true;
  /**
   * 七十二改：上一次喂给底栏的滚动偏移（**只用来节流，不读布局**）。
   *
   * 这一页的「拖动时上下边一冒一冒」又回来了。前两轮的修法都没打中：
   *   · `cachedCount` 加大 → 治的是解码跟不上，不是边界抖动；
   *   · `onScrollIndex` 只给「第一个可见行」，行高不一时它给出的位移是**跳变**的
   *     （一次跳一行 = 40vp），底栏跟着跳，Tabs 的 `barHeight` 动画就被触发得一顿一顿。
   * 现在改成真正的绝对偏移：`onScroll` 的第二个参数本身就是 `yOffset`，
   * **不用 `currentOffset()`**（那才是布局回读），再做 24vp 节流 ——
   * 与收藏页同一个节拍，但少一次布局回读。
   */
  private lastNavOff: number = -1;
  /** 导航栈（五十一改）：整页套 Navigation 只为拿到标题栏这个材质落点。 */
  private navStack: NavPathStack = new NavPathStack();
  // 页内搜索的状态与形变逻辑已收进 iew/GlassKit 的 GlassSearchBar（五十五改）
  @State total: number = 0;
  @State loading: boolean = true;
  @State loadingMore: boolean = false;
  @State error: string = '';
  @State keyword: string = '';
  @State sortBy: string = 'count';
  @State order: string = 'desc';
  @State onlyImage: boolean = true;
  @State onlyPerson: boolean = false;
  // 默认只看女演员：这是绝大多数时候的意图，省一次点击
  @State gender: string = 'female';
  @State showSort: boolean = false;
  @State showFilter: boolean = false;
  @State ageBand: string = '';
  @State heightBand: string = '';
  @State cupBand: string = '';
  @State bustBand: string = '';
  @State place: string = '';
  /** 我的评分筛选：''=不限 / none=未给星 / 1..5 */
  @State rating: string = '';
  private placeTimer: number = -1;
  private sorts: SortOption[] = [
    { key: 'count', label: '作品数', def: 'desc' },
    { key: 'name', label: '名字', def: 'asc' },
    { key: 'birthday', label: '生日', def: 'desc' },
    { key: 'height', label: '身高', def: 'desc' },
    { key: 'bust', label: '胸围', def: 'desc' },
    { key: 'waist', label: '腰围', def: 'desc' },
    { key: 'hip', label: '臀围', def: 'desc' },
    { key: 'cup', label: '罩杯', def: 'desc' },
    { key: 'updated_at', label: '更新', def: 'desc' },
      { key: 'my_rating', label: '我的评分', def: 'desc' }
  ];
  private genders: ChipOption[] = [
    { key: '', label: '全部' },
    { key: 'female', label: '女' },
    { key: 'male', label: '男' }
  ];
  /** 头像是默认要求（默认只看有头像）；「不限」才把无头像的也放进来。 */
  private images: ChipOption[] = [
    { key: '', label: '不限' },
    { key: '1', label: '只看有头像' }
  ];
  private persons: ChipOption[] = [
    { key: '', label: '不限' },
    { key: '1', label: '只看有资料' }
  ];
  private ages: ChipOption[] = [
    { key: '', label: '不限' },
    { key: '18-24', label: '18-24' },
    { key: '25-29', label: '25-29' },
    { key: '30-34', label: '30-34' },
    { key: '35+', label: '35+' }
  ];
  private heights: ChipOption[] = [
    { key: '', label: '不限' },
    { key: '0-155', label: '≤155' },
    { key: '156-160', label: '156-160' },
    { key: '161-165', label: '161-165' },
    { key: '166-170', label: '166-170' },
    { key: '171+', label: '171+' }
  ];
  private cups: ChipOption[] = [
    { key: '', label: '不限' },
    { key: 'A-C', label: 'A-C' },
    { key: 'D-F', label: 'D-F' },
    { key: 'G+', label: 'G+' }
  ];
  private busts: ChipOption[] = [
    { key: '', label: '不限' },
    { key: '0-84', label: '≤84' },
    { key: '85-89', label: '85-89' },
    { key: '90-94', label: '90-94' },
    { key: '95+', label: '95+' }
  ];

  aboutToAppear(): void {
    // 切回本 tab（TabContent 重建）：先用上次的列表铺满，**不转圈**，再静默换新
    if (ACT_CACHE.length > 0) {
      this.items = ACT_CACHE;
      this.total = ACT_TOTAL;
      this.loading = false;
      this.load(0, false);
      return;
    }
    this.reload();
  }

  aboutToDisappear(): void {
    if (this.placeTimer >= 0) {
      clearTimeout(this.placeTimer);
      this.placeTimer = -1;
    }
  }

  onRefresh(): void {
    // 外部刷新（别处改了资料/收藏）：有内容就静默换，别清空重来
    if (this.items.length > 0) {
      this.load(0, false);
      return;
    }
    this.reload();
  }

  // ---- 区间换算 ------------------------------------------------------- //

  /** 「18-24」→ [y-24-01-01, y-18-12-31]（按当前年份倒推）。 */
  private birthdayBounds(): string[] {
    const out: string[] = ['', ''];
    if (this.ageBand.length === 0) {
      return out;
    }
    const y: number = new Date().getFullYear();
    if (this.ageBand === '18-24') {
      out[0] = `${y - 24}-01-01`;
      out[1] = `${y - 18}-12-31`;
    } else if (this.ageBand === '25-29') {
      out[0] = `${y - 29}-01-01`;
      out[1] = `${y - 25}-12-31`;
    } else if (this.ageBand === '30-34') {
      out[0] = `${y - 34}-01-01`;
      out[1] = `${y - 30}-12-31`;
    } else if (this.ageBand === '35+') {
      out[0] = '1900-01-01';
      out[1] = `${y - 35}-12-31`;
    }
    return out;
  }

  /** 「a-b / a+ / 0-b」→ [min, max]。 */
  private bounds(band: string): string[] {
    const out: string[] = ['', ''];
    if (band.length === 0) {
      return out;
    }
    const dash: number = band.indexOf('-');
    if (dash > 0) {
      out[0] = band.substring(0, dash);
      out[1] = band.substring(dash + 1);
    } else if (band.endsWith('+')) {
      out[0] = band.substring(0, band.length - 1);
    }
    return out;
  }

  /**
   * 生效的筛选条数 = 偏离默认值的项数。
   * 性别默认女、头像默认只看有头像，所以「改成全部 / 关掉有头像」才算一项，
   * 否则工具条上永远挂着一个「筛选 2」，看着像是有条件没清掉。
   */
  private filterCount(): number {
    let n: number = 0;
    if (this.gender !== 'female') {
      n++;
    }
    if (!this.onlyImage) {
      n++;
    }
    if (this.onlyPerson) {
      n++;
    }
    if (this.ageBand.length > 0) {
      n++;
    }
    if (this.heightBand.length > 0) {
      n++;
    }
    if (this.cupBand.length > 0) {
      n++;
    }
    if (this.bustBand.length > 0) {
      n++;
    }
    if (this.place.length > 0) {
      n++;
    }
    return n;
  }

  private buildUrl(offset: number): string {
    const parts: string[] = [
      `offset=${offset}`,
      `limit=${PAGE_SIZE}`,
      `sort_by=${this.sortBy}`,
      `order=${this.order}`,
      `has_image=${this.onlyImage ? 'true' : 'false'}`
    ];
    if (this.keyword.length > 0) {
      parts.push(`search=${encodeURIComponent(this.keyword)}`);
    }
    if (this.gender.length > 0) {
      parts.push(`gender=${this.gender}`);
    }
    if (this.onlyPerson) {
      parts.push('has_person=true');
    }
    if (this.rating.length > 0) {
      parts.push(`rating=${this.rating}`);
    }
    const born: string[] = this.birthdayBounds();
    if (born[0].length > 0) {
      parts.push(`birthday_min=${born[0]}`);
    }
    if (born[1].length > 0) {
      parts.push(`birthday_max=${born[1]}`);
    }
    const h: string[] = this.bounds(this.heightBand);
    if (h[0].length > 0) {
      parts.push(`height_min=${h[0]}`);
    }
    if (h[1].length > 0) {
      parts.push(`height_max=${h[1]}`);
    }
    const b: string[] = this.bounds(this.bustBand);
    if (b[0].length > 0) {
      parts.push(`bust_min=${b[0]}`);
    }
    if (b[1].length > 0) {
      parts.push(`bust_max=${b[1]}`);
    }
    if (this.cupBand.length > 0) {
      parts.push(`cup_min=${this.cupBand.substring(0, 1)}`);
      if (!this.cupBand.endsWith('+')) {
        parts.push(`cup_max=${this.cupBand.substring(2, 3)}`);
      }
    }
    if (this.place.length > 0) {
      parts.push(`birthplace=${encodeURIComponent(this.place)}`);
    }
    return `${Store.I.user}/api/user/actors?${parts.join('&')}`;
  }

  private buildUrlTemplate(): string {
    return this.buildUrl(0).replace('offset=0', 'offset={offset}');
  }

  private openActorSwipe(): void {
    if (this.items.length === 0) {
      return;
    }
    SwipeSession.setActorLaunch({
      title: this.keyword.length > 0 ? `演员 · ${this.keyword}` : '发现演员',
      items: this.items.slice(),
      total: this.total,
      pageUrlTemplate: this.buildUrlTemplate()
    });
    router.pushUrl({ url: 'pages/ActorSwipePage' });
  }

  private reload(): void {
    // 条件/筛选真的变了才走这里：缓存一并作废（否则重建时又铺回旧条件的结果）
    ACT_CACHE = [];
    ACT_TOTAL = 0;
    this.items = [];
    this.total = 0;
    this.error = '';
    this.loading = true;
    this.load(0, false);
  }

  private async load(offset: number, append: boolean): Promise<void> {
    try {
      const text: string = await httpGet(this.buildUrl(offset), Store.I.token);
      const data: ActorList = safeActorList(JSON.parse(text) as ActorList);
      this.items = append ? this.items.concat(data.items) : data.items;
      this.total = data.total;
      if (!append) {
        ACT_CACHE = this.items;
        ACT_TOTAL = this.total;
      }
    } catch (err) {
      const e = err as BusinessError;
      console.error(`[amane] actors: ${e.code} ${e.message}`);
      if (!append) {
        // 老服务端没装 actors 扩展时是 404：给一句能解释清楚的话，而不是「加载失败」
        this.error = e.code === 404
          ? '服务端未启用演员扩展（需 amane-user 1.3.0+）'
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

  private onPlace(value: string): void {
    if (this.placeTimer >= 0) {
      clearTimeout(this.placeTimer);
      this.placeTimer = -1;
    }
    const p: string = value.trim();
    this.placeTimer = setTimeout(() => {
      this.placeTimer = -1;
      if (this.place === p) {
        return;
      }
      this.place = p;
      this.reload();
    }, 500);
  }

  private pickSort(key: string): void {
    if (this.sortBy === key) {
      return;
    }
    this.sortBy = key;
    this.order = key === 'name' ? 'asc' : 'desc';
    this.reload();
  }

  private toggleOrder(): void {
    this.order = this.order === 'desc' ? 'asc' : 'desc';
    this.reload();
  }

  private resetFilters(): void {
    this.gender = 'female';
    this.onlyImage = true;
    this.onlyPerson = false;
    this.ageBand = '';
    this.heightBand = '';
    this.cupBand = '';
    this.bustBand = '';
    this.place = '';
    this.reload();
  }

  private sortLabel(): string {
    for (let i = 0; i < this.sorts.length; i++) {
      if (this.sorts[i].key === this.sortBy) {
        return this.sorts[i].label;
      }
    }
    return this.sortBy;
  }

  private measureText(a: ActorItem): string {
    if (a.bust > 0 && a.waist > 0 && a.hip > 0) {
      return `B${a.bust} W${a.waist} H${a.hip}`;
    }
    if (a.bust > 0) {
      return `B${a.bust}`;
    }
    return '';
  }

  private subText(a: ActorItem): string {
    let s: string = `${a.count} 部`;
    if (a.height > 0) {
      s += ` · ${a.height}cm`;
    }
    if (a.cup.length > 0) {
      s += ` · ${a.cup}`;
    }
    return s;
  }

  // ---- UI ------------------------------------------------------------- //

  @Builder
  Cell(a: ActorItem) {
    Stack({ alignContent: Alignment.BottomStart }) {
      if (a.avatar.length > 0) {
        Image(Store.I.img(a.avatar))
          .width('100%')
          .aspectRatio(0.8)
          .objectFit(ImageFit.Cover)
          .backgroundColor(Theme.CARD)
          .alt($r('app.media.placeholder'))
      } else {
        Column() {
          Text(a.name.length > 0 ? a.name.substring(0, 1) : '?')
            .fontSize(30)
            .fontColor(Theme.TEXT_FAINT)
        }
        .width('100%')
        .aspectRatio(0.8)
        .justifyContent(FlexAlign.Center)
        .backgroundColor(Theme.CARD_HI)
      }

      Column()
        .width('100%')
        .height(74)
        .linearGradient({
          angle: 180,
          colors: [['#00000000', 0], ['#E60B0B0F', 1]]
        })

      Column({ space: 2 }) {
        Text(a.name.length > 0 ? a.name : '未命名')
          .fontSize(12)
          .fontWeight(FontWeight.Medium)
          .fontColor(Theme.TEXT)
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .width('100%')
        Text(this.subText(a))
          .fontSize(10)
          .fontColor('#C9C9D2')
          .maxLines(1)
          .textOverflow({ overflow: TextOverflow.Ellipsis })
          .width('100%')
        if (this.measureText(a).length > 0) {
          Text(this.measureText(a))
            .fontSize(9)
            .fontColor('#9C9CA8')
            .maxLines(1)
            .textOverflow({ overflow: TextOverflow.Ellipsis })
            .width('100%')
        }
      }
      .width('100%')
      .alignItems(HorizontalAlign.Start)
      .padding({ left: 8, right: 8, bottom: 7 })
    }
    .width('100%')
    .borderRadius(Theme.RADIUS)
    .clip(true)
    .backgroundColor(Theme.CARD)
    .onClick(() => {
      const params: ActorParams = { id: a.id, name: a.name };
      router.pushUrl({ url: 'ext/actors/ActorDetailPage', params: params });
    })
  }

  /**
  /**
   * 标题行（五十一 / 五十四改）：左上「演员」胶囊 + 中间搜索胶囊 + 右上 排序 / 筛选。
   *
   * ★ 五十四改（用户）：**一颗胶囊自己长成搜索栏**，不是「凭空多出一个输入框 + 一颗取消」★
   *   之前那版展开后会同时出现 KeywordBox 自带的 ✕ 和一颗「取消」胶囊 —— 两个叉。
   *   现在中间只有**同一颗胶囊**：
   *     收着 → 33 宽的放大镜胶囊，贴在中间弹性区的右端（就是原来的位置）
   *     展开 → 同一颗胶囊把宽度长到整段弹性区的宽度（`width` 在 animateTo 里补间，
   *            是真正的宽度形变，不是换了一个节点），里面从左到右：放大镜 + 输入框 + 一个 ✕
   *   ✕ 的行为：有字先清字，没字才收起来 —— 一颗叉管两件事，所以只有一个叉。
   */
  @Builder
  Header() {
    Row({ space: 6 }) {
      GlassBox({ radius: 23, padH: 14, padV: 9, mat: true }) {
        PageTitle({ text: '演员' })
      }

      // 搜索胶囊（五十五改）：统一组件 —— 收着是 33 见方的放大镜，点一下自己长成搜索栏
      GlassSearchBar({
        placeholder: '搜索演员',
        // 五十六改：放大镜统一成 42/21/18（与收藏页那颗一模一样；首页那颗是 46/23/20，同一比例）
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
      if (this.items.length > 0) {
        GlassCapsule({
          label: '雷达',
          fs: 12,
          padH: 9,
          padV: 8,
          radius: 12,
          mat: true,
          onTap: () => {
            router.pushUrl({ url: 'pages/RadarPage' });
          }
        })
        GlassCapsule({
          label: '快选',
          fs: 12,
          padH: 9,
          padV: 8,
          radius: 12,
          mat: true,
          onTap: () => {
            this.openActorSwipe();
          }
        })
      }
    }
    .width('100%')
    .height(46)
    .alignItems(VerticalAlign.Center)
  }

  /** 标题栏配置（五十一改）：高度 = 状态栏 + 46，第一行不加多余上边距（与媒体库对齐）。 */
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
      this.Header()
    }
    .width('100%')
    .height('100%')
    .padding({ top: this.topInset, left: Theme.PAGE_PAD, right: Theme.PAGE_PAD })
  }

  /** 顶栏占的高度：状态栏 + 一行 46。 */
  private barH(): number {
    return this.topInset + 46;
  }

  @Builder
  FilterSheet() {
    BottomSheet({
      title: '筛选演员',
      actionLabel: '重置',
      onAction: () => {
        this.resetFilters();
      },
      onConfirm: () => {
        this.showFilter = false;
      },
      tabInset: 84
    }) {
      ChipGroup({
        title: '我的评分', current: this.rating,
        options: [
          { key: '', label: '不限' },
          { key: 'none', label: '未给星' },
          { key: '5', label: '★5' },
          { key: '4', label: '★4' },
          { key: '3', label: '★3' },
          { key: '2', label: '★2' },
          { key: '1', label: '★1' }
        ],
        onPick: (key: string) => {
          if (this.rating === key) {
            return;
          }
          this.rating = key;
          this.reload();
        }
      })
      ChipGroup({
        title: '性别', options: this.genders, current: this.gender,
        onPick: (key: string) => {
          if (this.gender === key) {
            return;
          }
          this.gender = key;
          this.reload();
        }
      })
      ChipGroup({
        title: '头像', options: this.images, current: this.onlyImage ? '1' : '',
        onPick: (key: string) => {
          const want: boolean = key === '1';
          if (this.onlyImage === want) {
            return;
          }
          this.onlyImage = want;
          this.reload();
        }
      })
      ChipGroup({
        title: '资料', options: this.persons, current: this.onlyPerson ? '1' : '',
        onPick: (key: string) => {
          const want: boolean = key === '1';
          if (this.onlyPerson === want) {
            return;
          }
          this.onlyPerson = want;
          this.reload();
        }
      })
      ChipGroup({
        title: '年龄', options: this.ages, current: this.ageBand,
        onPick: (key: string) => {
          this.ageBand = key;
          this.reload();
        }
      })
      ChipGroup({
        title: '身高 cm', options: this.heights, current: this.heightBand,
        onPick: (key: string) => {
          this.heightBand = key;
          this.reload();
        }
      })
      ChipGroup({
        title: '罩杯', options: this.cups, current: this.cupBand,
        onPick: (key: string) => {
          this.cupBand = key;
          this.reload();
        }
      })
      ChipGroup({
        title: '胸围 cm', options: this.busts, current: this.bustBand,
        onPick: (key: string) => {
          this.bustBand = key;
          this.reload();
        }
      })
      Column({ space: 8 }) {
        Text('出生地')
          .fontSize(11)
          .fontColor(Theme.TEXT_FAINT)
          .width('100%')
        TextInput({ placeholder: '包含匹配，如 東京都 / 大阪', text: this.place })
          .height(38)
          .fontSize(12)
          .fontColor(Theme.TEXT)
          .placeholderColor(Theme.TEXT_FAINT)
          .placeholderFont({ size: 11 })
          .backgroundColor(Theme.CARD)
          .borderRadius(10)
          .padding({ left: 12, right: 12 })
          .width('100%')
          .onChange((value: string) => {
            this.onPlace(value);
          })
      }
      .alignItems(HorizontalAlign.Start)
      .width('100%')
    }
  }

  build() {
    // 五十一改：整页套 Navigation —— 顶上那条 header 要落在**标题栏**里，
    // 沉浸材质才出像素（与首页 / 媒体库 / 收藏同一个结构）。
    Navigation(this.navStack) {
    Stack({ alignContent: Alignment.Bottom }) {
      Column() {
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
            Text('⌁')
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
            Text('☺')
              .fontSize(34)
              .fontColor(Theme.TEXT_FAINT)
            Text(this.keyword.length > 0 ? `没有找到「${this.keyword}」` : '没有符合条件的演员')
              .fontSize(14)
              .fontColor(Theme.TEXT_DIM)
            Text(this.filterCount() > 0 || !this.onlyImage ? '试试放宽筛选条件' : '换个搜索词试试')
              .fontSize(11)
              .fontColor(Theme.TEXT_FAINT)
            if (this.filterCount() > 0) {
              Text('重置筛选')
                .fontSize(12)
                .fontColor(Theme.ACCENT)
                .padding({ left: 16, right: 16, top: 7, bottom: 7 })
                .backgroundColor(Theme.ACCENT_SOFT)
                .borderRadius(15)
                .onClick(() => {
                  this.resetFilters();
                })
            }
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
        } else {
          Grid(this.sc) {
            ForEach(this.items, (a: ActorItem) => {
              GridItem() {
                this.Cell(a)
              }
            }, (a: ActorItem) => `actor-${a.id}`)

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
                .height(120)
                .justifyContent(FlexAlign.Center)
                .onClick(() => {
                  this.loadMore();
                })
              }
            }
          }
          .columnsTemplate(Personalize.colsTemplate(this.posterCols))
          .gesture(PinchGesture({ fingers: 2 }).onActionEnd((event: GestureEvent) => {
            Personalize.zoom(event.scale);
          }))
          .columnsGap(9)
          .rowsGap(12)
          // 首帧视口高度可能比实际短，Grid 虚拟化会把底部一条留着不画（滑一下才"闪现"）
          // 2.8.3 真机修复：cachedCount(6, true) + ContentClipMode.SAFE_AREA 让 padding 区域内的预加载行
          // 持续渲染不裁切，彻底消除底栏下方黑边与行边界闪现/闪没。
          .cachedCount(6, true)
          .clipContent(ContentClipMode.BOUNDARY)
          // 五十一改：顶部让位放在网格自己的 padding（随滚动走），演员卡片才会滑到玻璃底下
          .padding({ left: Theme.PAGE_PAD, right: Theme.PAGE_PAD, top: this.barH() + 6, bottom: 84 })
          .layoutWeight(1)
          .scrollBar(BarState.Off)
          .edgeEffect(EdgeEffect.Spring)
          .onReachEnd(() => {
            this.loadMore();
          })
          // 2.8.3 修复：
          //  1) Grid 的 onDidScroll(scrollOffset增量, scrollState) 喂 NavBarWatch.onDelta，零布局回读；
          //  2) 到顶时 EdgeEffect.Spring 过拉松手回弹（y: -80 → 0）会产生正向 scrollOffset，
          //     在 atTop 且 yOffset ≤ 28 时直接屏蔽收起并保持显示，彻底杜绝回顶弹簧误收底栏。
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
      }
      .width('100%')
      .height('100%')
      .backgroundColor(Theme.BG)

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
            options: this.sorts,
            current: this.sortBy,
            order: this.order,
            tabInset: 84,
            onPick: (key: string) => {
              if (this.sortBy === key) {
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
    // ★ 五十六改：**去掉内容层的 expandSafeArea** ★
    // 媒体库 / 收藏这两页没有它，拖动一点都不闪；演员 / 标签有它，内容比可见屏幕高一截，
    // 滚动时视口边界把卡片一排排创建/销毁 —— 就是用户看到的「上下边一冒一冒、真全屏也不对」。
    // 全屏由 Index 那层 `Tabs.expandSafeArea` 负责，内容层不需要再叠一次。
    }
    // 五十一改：Navigation 壳（barStyle STACK = 标题栏浮在内容之上，卡片从它底下穿过）
    .mode(NavigationMode.Stack)
    .hideBackButton(true)
    .hideToolBar(true)
    .title(this.titleConfig(), { barStyle: BarStyle.STACK })
    .width('100%')
    .height('100%')
    .backgroundColor(Theme.BG)
  }
}
