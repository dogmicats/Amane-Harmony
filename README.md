<div align="center">

<img src="assets/hero-banner.png" alt="Amane-Harmony 3.0.1" width="100%">

<br>

<h1>发现下一部好片，留住每一次精彩。</h1>

<p>
  <strong>面向 HarmonyOS NEXT 的原生 Amane 媒体库客户端</strong><br>
  自然语言搜索 · 视觉画廊 · 剧情小说 · 高级筛选 · 自动补字幕 · mpv 硬解播放
</p>

<p>
  <a href="https://github.com/dogmicats/Amane-Harmony/releases"><img alt="Releases" src="https://img.shields.io/github/v/release/dogmicats/Amane-Harmony?style=for-the-badge&color=d95382"></a>
  <img alt="HarmonyOS NEXT" src="https://img.shields.io/badge/HarmonyOS_NEXT-Native-536dfe?style=for-the-badge">
  <img alt="mpv" src="https://img.shields.io/badge/Player-mpv-7c3aed?style=for-the-badge">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/dogmicats/Amane-Harmony?style=for-the-badge&color=4b5563"></a>
</p>

<p>
  <a href="https://github.com/dogmicats/Amane-Harmony/wiki/%E4%BB%8E%E9%9B%B6%E5%BC%80%E5%A7%8B"><strong>从零开始（傻瓜版）</strong></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/dogmicats/Amane-Harmony/releases/latest"><strong>下载 3.0.1</strong></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/dogmicats/Amane-Harmony/wiki/AI%E4%B8%8E%E8%A7%86%E8%A7%89">AI 与视觉说明</a>
  &nbsp;·&nbsp;
  <a href="https://github.com/dogmicats/Amane-Harmony/wiki/%E5%8A%9F%E8%83%BD">功能 Wiki</a>
</p>

<p><sub>需自建 Amane 媒体库与旁挂服务，手机端自行签名安装 · AI 接口与视觉模型均按需开启，不配也能照常用</sub></p>

</div>

> **从 Amane-Harmony 到 [AVera](https://github.com/dogmicats/AVera)**
>
> 这次，我们把片库也做了。AVera 可以独立运行在电脑或 NAS 上。同一部片的 1080p 和 4K 共用一张海报，收藏和评分跟着作品走，两个版本分开记进度。
>
> 你挑过的封面、建好的片单也能带过去。先备份旧库，再到 AVera 的「数据搬家」里选「Amane-Harmony」，挑几部试迁。原来的 App 可以照常用。
>
> [看 30 秒实机演示](https://dogmicats.github.io/AVera/assets/avera-30s.mp4) · [看看怎么搬家](https://dogmicats.github.io/AVera/features.html#migration)

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>✦ 怎么都能找到想看的</strong><br>
      心里有想法，用<strong>自然语言搜索</strong>（<code>3.0</code>）和高级筛选精准定位；没主意，就逛<strong>AI 剧照画廊与以图找相似</strong>（<code>3.0</code>），或者看随机剧照瀑布流、进负一屏像刷短视频一样划片段、左右滑卡挑片——认真找、随便逛，满足你的各种选片姿势。
    </td>
    <td width="50%" valign="top">
      <strong>✦ 看得懂，也播得顺</strong><br>
      根据字幕<strong>拆出剧情章节</strong>（<code>3.0</code>）按幕选看，还能<strong>改写成带分镜的视觉小说</strong>（<code>3.0</code>）；缺字幕也不用一个个翻站对时长，自动筛出缺中字的影片，去多个字幕站按时长和中文完整度打分挑最优（只有外语还能顺手译成中文）；播控同样详尽，倍速、锁屏、比例、手势调光调音、字幕微调与续播一应俱全。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>✦ 围绕演员深入逛</strong><br>
      独爱某位演员？<strong>追更雷达</strong>（<code>3.0</code>）一眼清点她有哪些作品还没收齐、最近又发了什么新作，<strong>写真 / 剧照一键反差翻转</strong>与造型衣橱（<code>3.0</code>）按风格换着翻；演员墙按身材年龄随手筛，每部作品还标着出演时的年龄——翻翻 18 岁和 28 岁的她有何不一样。
    </td>
    <td width="50%" valign="top">
      <strong>✦ 越用越像自己的片库</strong><br>
      <strong>随剧情自动提炼桥段标签</strong>（<code>3.0</code>），让片库越看越懂你的喜好；<strong>一片一色氛围光</strong>（<code>3.0</code>）让每部片透出自己的色调。搭配我的口味、自建清单、稍后再看，以及截帧、弹幕、1–5 星锐评、观看统计、「从夯到拉」与备份恢复，把每一次观看都留下来。
    </td>
  </tr>
</table>

<p align="center">
  不止于此，更多功能，等你上手发现 —— <a href="#亮点功能"><strong>往下看还有哪些 ↓</strong></a>
</p>

## 快速开始

> [!IMPORTANT]
> **2.9.x 升级到 3.0.0 需重拉一次服务端镜像**（`docker compose up -d --build` 或拉取 `ghcr.io/dogmicats/amane-user:3.0.0`），以启用 3.0 新增的 `ffmpeg` 与视觉依赖；升完后 3.0.x 后续版本照旧在 App 内一键升级。手机端需下载安装包自行签名安装。

**完全不懂怎么装？看 [从零开始（傻瓜版）](https://github.com/dogmicats/Amane-Harmony/wiki/%E4%BB%8E%E9%9B%B6%E5%BC%80%E5%A7%8B)** —— 每一步都写了「做什么 / 看到什么算成功 / 不对怎么办」。

熟悉 Docker 的，三步走：

1. **部署旁挂服务**　在运行 Amane 的机器上 `cp deploy/.env.example .env`，填好 `AMANE_DATA` 与 `MEDIA_PATH_MAP`，再 `docker compose -f deploy/compose.example.yml up -d`。
2. **安装客户端**　从 [Releases](https://github.com/dogmicats/Amane-Harmony/releases) 下载 `Amane-3.0.1-unsigned.hap`，用你自己的证书签名后安装，或交给 Hokit 这类侧载工具。
3. **连接媒体库**　「我的 → 连接设置」填 Amane 地址 `:8000`、用户服务地址 `:8770` 与 API token。

详细步骤见 [部署指南](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85)、[AI 与视觉说明](https://github.com/dogmicats/Amane-Harmony/wiki/AI%E4%B8%8E%E8%A7%86%E8%A7%89) 与 [签名安装](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85#%E8%A3%85-app)；不想手写配置，把 [一键交办提示词](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85#%E4%B8%80%E5%8F%A5%E8%AF%9D%E4%BA%A4%E7%BB%99-ai-%E5%8A%A9%E6%89%8B) 发给 AI 助手就行，它会用 `tools/agentctl.py` 带你装好并验证。

### 以后怎么更新

**服务端**：已在 3.0.0 上时，手机打开「我的 → 关于 → 检查更新」点「升级服务器」，自动下载切换并重启，起不来会自动退回上一版（2.9.x 及以下请先按 [升级服务端](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%8D%87%E7%BA%A7%E6%9C%8D%E5%8A%A1%E7%AB%AF) 重拉一次镜像）。

**手机端**：下载安装包自己装 —— 鸿蒙不允许应用商店外自动安装。

前提三条：服务端能访问 `github.com`；数据目录可写；服务端已在当前主版本镜像上。

## 亮点功能

<sub>截图取自作者自建媒体库；封面、横幅与剧照已打码，演员头像保留原样。</sub>

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/01-smart-search.png" width="100%" alt="自然语言搜索">
      <br>
      <strong>① 自然语言搜索</strong>　只记得脑子里的场景和条件、记不清番号或标签？用日常说法就能搜（比如「学生制服 黑丝 不要合集」）。顶部会透明展示 AI 把你的话拆成了哪些条件，哪条过严点 <code>✕</code> 就能放宽；结果页底部还会自动给出联想词，顺着继续挖同类型好片。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/02-chapters-player.png" width="100%" alt="剧情章节与按幕播放">
      <br>
      <strong>② 剧情章节与按幕播放</strong>　片子太长找不到想看的那一段？根据字幕时间轴自动拆出剧情摘要、章节和 <code># 桥段</code> 标签，像看目录一样按章节选幕播放；播放时进度条按幕分段，还能打开「只看剧情」跳过高能段、专心过一遍故事。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/03-story-mode.png" width="100%" alt="把影片读成带分镜的小说">
      <br>
      <strong>③ 把影片读成带分镜的小说</strong>　不方便放视频，或想细品文字里的剧情与张力？把有剧情的影片改写成图文小说，一边读文字里的剧情与亲密戏，一边对照关键电影分镜；还能切换六种不同的写作风格，长按插图跳回正片对应一幕，也支持导出单文件 HTML 离线保存。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/04-home-deck.png" width="100%" alt="一片一色与鸿蒙液态玻璃">
      <br>
      <strong>④ 一片一色与鸿蒙液态玻璃</strong>　不想对着千篇一律的黑底白字列表看片？详情页背景会根据每部影片的画面色调自动透出专属氛围光，搭配半透明液态玻璃顶栏与悬浮播控、8 套低眩光深色主题，每点开一部片都有自己的影院观感。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/05-gallery-similar.png" width="100%" alt="AI 剧照画廊与以图找相似">
      <br>
      <strong>⑤ AI 剧照画廊与以图找相似</strong>　靠文字标签翻片太干巴？内置视觉引擎会读懂片库里的每一张剧照，按画面风格自动归类成主题画廊（片库越大解锁的主题越多，也能自建）；看到对眼的画面，长按就能在全库跨片找相似构图与氛围。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/06-actor-contrast.png" width="100%" alt="演员写真与剧照反差">
      <br>
      <strong>⑥ 写真与剧照，一键看反差</strong>　逛演员页既想看清爽生活写真，又想翻她的作品剧照？正面先看两列写真与海报，点「反差一下」整面墙 3D 翻成全宽影院剧照；往下还能按校园、职场、和风等造型衣橱翻她的代表作。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/07-radar.png" width="100%" alt="演员追更与漏收清点">
      <br>
      <strong>⑦ 演员追更与漏收清点</strong>　喜欢一位演员，总想知道她还有哪些作品自己没收齐、最近又发了什么新作？关注后自动比对本地片库，列出即将发售、近期新作和历史缺片，顺手算出收集进度；合集和 VR 自动挡进噪音箱，误判也能标回正片。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/08-shorts-v3.png" width="100%" alt="负一屏刷短视频式挑片">
      <br>
      <strong>⑧ 负一屏：像刷短视频一样挑片</strong>　没想好今晚看哪部，又懒得一部部点开拉进度条？首页右滑进负一屏，把片库变成一条一条的精彩片段上下划着看，几秒钟凭画面决定看不看；能按心情切「随心 / 剧情优先 / 高能直达」三种节奏，自带字幕，喜欢的片段点红心单独留在本机。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/09-subtitles.png" width="100%" alt="自动找最合适的字幕">
      <br>
      <strong>⑨ 自动找最合适的字幕</strong>　片库攒了一堆生肉，手动翻站找字幕既费时间、又常碰到时间轴对不上或残缺版？自动筛出缺中字的影片，去多个字幕站按时长吻合度与中文完整度打分挑出最优一份（任务进度可见可取消）；只找到日/韩/英外语字幕时，还能顺手译成简体中文。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/10-ai-control.png" width="100%" alt="AI 接口配置与空间管理">
      <br>
      <strong>⑩ AI 自己配，费用和空间都有底</strong>　担心 AI 在后台失控烧钱，或视觉模型占满硬盘？在「我的」里单独配自己的 API，每日拆解片数和 token 都有硬上限，一键就能急停；视觉模型权重和剧照索引在空间管理里分开统计、各自清理。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/11-taste.png" width="100%" alt="我的口味与滑卡挑片">
      <br>
      <strong>⑪ 我的口味与滑卡挑片</strong>　片库越大越容易有选择困难？根据你的收藏和观看习惯算出口味画像，想要稳妥合胃口还是多些新鲜感都能调；推荐页、媒体库和稍后再看还能左滑略过、右滑收下，像翻卡片一样快速定下今晚那一部。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/12-selection.png" width="100%" alt="多维高级筛选与共演检索">
      <br>
      <strong>⑫ 多维高级筛选与共演检索</strong>　想找某两位演员的共演作品，或按「固定导演 + 指定人数 + 多标签」精准组合找片，普通单维分类根本办不到？把共演检索和多维条件收进同一面板，演员、导演、标签、系列、制片商任意叠加，筛出的结果还能继续二次搜索，俗称也能命中。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/13-gacha.png" width="100%" alt="随机剧照瀑布流">
      <br>
      <strong>⑬ 随机剧照瀑布流（抽卡）</strong>　看腻了封面和文字列表？一键把当前列表切成随机剧照墙，卡池跟着你的筛选条件走，画质、字幕、年份、评分、状态全算进去，看上哪张画面点进去就能播。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/14-actors.png" width="100%" alt="演员墙与出演年龄">
      <br>
      <strong>⑭ 演员墙与出演年龄</strong>　按身材、年龄、作品数筛选演员墙，从熟悉的人一路翻完作品；详情页会标出演员拍这部片时的年龄，点一下就能翻出全库同龄作品，女优 / 男优都支持。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/15-facets.png" width="100%" alt="多维分类与剧情桥段">
      <br>
      <strong>⑮ 多维分类与剧情桥段</strong>　标签、系列、导演、制片商，加上 3.0 随剧情提炼出的桥段墙，全在同一套版式里逛完；制片厂支持按番号前缀连着翻，片名、标签和封面在手机上就能改。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/16-stats.png" width="100%" alt="观看统计与五档座次图">
      <br>
      <strong>⑯ 观看统计与五档座次图</strong>　想知道自己看过多少部、最爱在几点看片、哪位演员和哪类标签霸占榜首？观看统计把次数、时长、趋势和偏好一次画清；个人评分还能一键排成「从夯到拉」五档座次图，筛完存进相册留念。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/17-highlights.png" width="100%" alt="亮点抽帧与看片截帧">
      <br>
      <strong>⑰ 亮点抽帧与看片截帧</strong>　还没拆出剧情章节的影片，也会按时间均匀抽出亮点缩略图，点哪张就从哪段开播；播放时遇到喜欢的画面也能一键截帧，收进剧照墙或存到相册。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/18-backup.png" width="100%" alt="首页自选与备份恢复">
      <br>
      <strong>⑱ 首页自选与备份恢复</strong>　首页想先看哪几行、按什么范围展示，完全由自己排；收藏、评分和清单能打包备份，换机导入前先预览再挑，线上记录按番号自动对上，不怕折腾丢数据。
    </td>
  </tr>
</table>

- **详尽播控**：详情页原地起播，支持倍速、锁屏防误触、画面比例切换、左亮度右音量手势调节、外挂字幕时间轴微调与退出记进度。
- **弹幕与评价**：整片感受写进评价，当下吐槽发成弹幕；弹幕按文件独立保存，不同版本不串时间轴。
- **1–5 星打分**：随手打星留句锐评，列表可按评分排序与分段筛选。
- ……

## 完善的基础功能

<table>
  <tr>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t01-home.png" width="100%" alt="首页"><br><strong>首页</strong><br><sub>推荐 · 画廊 · 桥段</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t02-library.png" width="100%" alt="媒体库"><br><strong>媒体库</strong><br><sub>多库 · 随机剧照墙</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t03-actors.png" width="100%" alt="演员"><br><strong>演员</strong><br><sub>身材 · 追更</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t04-detail.png" width="100%" alt="详情"><br><strong>详情</strong><br><sub>氛围光 · 章节</sub></td>
  </tr>
  <tr>
    <td valign="top"><img src="docs/screenshots/cards/t05-stills.png" width="100%" alt="画廊"><br><strong>画廊</strong><br><sub>AI 主题 · 找相似</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t06-filter.png" width="100%" alt="筛选"><br><strong>筛选</strong><br><sub>多维组合筛</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t07-search.png" width="100%" alt="搜索"><br><strong>搜索</strong><br><sub>自然语言 · 别名</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t08-player.png" width="100%" alt="播放器"><br><strong>播放器</strong><br><sub>mpv · 按幕跳播</sub></td>
  </tr>
</table>

<sub>想看的先放进**稍后再看**，喜欢的分进自己的**清单**；这次没看完，下次接着看。</sub>

<sub>多清单 · 稍后再看 · 自建标签与系列 · 手机编辑信息 · 8 套主题 · 列数可调 · 首页编排 · 空间管理 · 检查更新 · 设置分块 · 全矢量图标 · 导出日志</sub>

## 文档

功能细节、逐项配置、排障都在 **[Wiki](https://github.com/dogmicats/Amane-Harmony/wiki)**（点击下方链接直达对应 Wiki 页面）：

- 第一次装：[从零开始（傻瓜版）](https://github.com/dogmicats/Amane-Harmony/wiki/%E4%BB%8E%E9%9B%B6%E5%BC%80%E5%A7%8B) · [部署指南](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85) · [签名安装](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85#%E8%A3%85-app)
- 3.0 与升级：[全部功能](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%8A%9F%E8%83%BD) · [AI 与视觉说明](https://github.com/dogmicats/Amane-Harmony/wiki/AI%E4%B8%8E%E8%A7%86%E8%A7%89) · [升级服务端](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%8D%87%E7%BA%A7%E6%9C%8D%E5%8A%A1%E7%AB%AF)
- 使用与排错：[外挂字幕](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%A4%96%E6%8C%82%E5%AD%97%E5%B9%95) · [兼容性](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%85%BC%E5%AE%B9%E6%80%A7) · [常见问题与排障](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%B8%B8%E8%A7%81%E9%97%AE%E9%A2%98) · [非鸿蒙设备](https://github.com/dogmicats/Amane-Harmony/wiki/%E9%9D%9E%E9%B8%BF%E8%92%99%E8%AE%BE%E5%A4%87)
- 维护与贡献：[README 设计规范](docs/DESIGN.md) · [AI 助手约定](AGENTS.md)

## 交流

- **[讨论群](https://t.me/+uYKKwB9LtjMxYTY9)** —— 装不上、用着别扭、想加什么功能，都在这儿说
- **[更新频道](https://t.me/+iEyg1f5Q_6UxYjY1)** —— 只发版本更新，不闲聊

版本发布后会自动往更新频道推一条（标题 + 本次更新摘要 + Release 链接）。

## 许可

MIT，见 [LICENSE](LICENSE)。第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。上游 Amane 见 [CITATION.cff](CITATION.cff)。

非官方第三方项目，与上游无隶属关系；本仓库不含媒体内容、服务器地址或凭据。
