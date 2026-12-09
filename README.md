<div align="center">

<img src="assets/hero-banner.png" alt="Amane-Harmony 3.0.0" width="100%">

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
  <a href="https://github.com/dogmicats/Amane-Harmony/releases/latest"><strong>下载 3.0.0</strong></a>
  &nbsp;·&nbsp;
  <a href="https://github.com/dogmicats/Amane-Harmony/wiki/AI%E4%B8%8E%E8%A7%86%E8%A7%89">AI 与视觉说明</a>
  &nbsp;·&nbsp;
  <a href="https://github.com/dogmicats/Amane-Harmony/wiki/%E5%8A%9F%E8%83%BD">功能 Wiki</a>
</p>

<p><sub>需自建 Amane 媒体库与旁挂服务，手机端自行签名安装 · AI 接口与视觉模型均按需开启，不配也能照常用</sub></p>

</div>

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>✦ 怎么都能找到想看的</strong><br>
      心里有想法，用<strong>自然语言搜索</strong>（<code>3.0</code>）和高级筛选精准定位；没主意，就逛<strong>视觉画廊与以图找相似</strong>（<code>3.0</code>），或者看随机剧照瀑布流、像刷短视频一样划片段、左右滑卡挑片——认真找、随便逛，满足你的各种选片姿势。
    </td>
    <td width="50%" valign="top">
      <strong>✦ 看得懂，也播得顺</strong><br>
      有字幕就能<strong>拆出剧情章节</strong>（<code>3.0</code>），点哪幕从哪秒播，播放时可开「只看剧情」，还能<strong>生成带分镜的视觉小说</strong>（<code>3.0</code>）；缺字幕也不用自己翻站找，自动筛出片库里缺中字的影片，去多个字幕站按时长和中文匹配度打分挑最优（只有外语还能顺手译成中文）；播控同样详尽，倍速、锁屏、比例、手势调光调音、字幕微调与续播一应俱全。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>✦ 围绕演员深入逛</strong><br>
      独爱某位演员？<strong>追更雷达</strong>（<code>3.0</code>）自动清点她的新作与片库缺片，<strong>写真 / 剧照一键反差翻转</strong>与造型衣橱（<code>3.0</code>）按风格换着翻；演员墙按身材年龄随手筛，每部作品还标着出演时的年龄——翻翻 18 岁和 28 岁的她有何不一样。
    </td>
    <td width="50%" valign="top">
      <strong>✦ 越用越像自己的片库</strong><br>
      <strong>随剧情自动提炼桥段标签</strong>（<code>3.0</code>），让片库越看越懂你的喜好；<strong>一片一色氛围光</strong>（<code>3.0</code>）让每部片透出自己的色调。搭配我的口味、自建清单、稍后再看，以及截帧、弹幕、1–5 星锐评、观看统计、「从夯到拉」与备份恢复，把每一次观看都留下来。
    </td>
  </tr>
</table>

<p align="center">
  不止于此，更多功能，等你上手发现 —— <a href="#有趣的功能"><strong>往下看还有哪些 ↓</strong></a>
</p>

## 快速开始

> [!IMPORTANT]
> **2.9.x 升级到 3.0.0 需重拉一次服务端镜像**（`docker compose up -d --build` 或拉取 `ghcr.io/dogmicats/amane-user:3.0.0`），以启用 3.0 新增的 `ffmpeg` 与视觉依赖；升完后 3.0.x 后续版本照旧在 App 内一键升级。手机端需下载安装包自行签名安装。

**完全不懂怎么装？看 [从零开始（傻瓜版）](https://github.com/dogmicats/Amane-Harmony/wiki/%E4%BB%8E%E9%9B%B6%E5%BC%80%E5%A7%8B)** —— 每一步都写了「做什么 / 看到什么算成功 / 不对怎么办」。

熟悉 Docker 的，三步走：

1. **部署旁挂服务**　在运行 Amane 的机器上 `cp deploy/.env.example .env`，填好 `AMANE_DATA` 与 `MEDIA_PATH_MAP`，再 `docker compose -f deploy/compose.example.yml up -d`。
2. **安装客户端**　从 [Releases](https://github.com/dogmicats/Amane-Harmony/releases) 下载 `Amane-3.0.0-unsigned.hap`，用你自己的证书签名后安装，或交给 Hokit 这类侧载工具。
3. **连接媒体库**　「我的 → 连接设置」填 Amane 地址 `:8000`、用户服务地址 `:8770` 与 API token。

详细步骤见 [部署指南](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85)、[AI 与视觉说明](https://github.com/dogmicats/Amane-Harmony/wiki/AI%E4%B8%8E%E8%A7%86%E8%A7%89) 与 [签名安装](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85#%E8%A3%85-app)；不想手写配置，把 [一键交办提示词](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%AE%89%E8%A3%85#%E4%B8%80%E5%8F%A5%E8%AF%9D%E4%BA%A4%E7%BB%99-ai-%E5%8A%A9%E6%89%8B) 发给 AI 助手就行，它会用 `tools/agentctl.py` 带你装好并验证。

### 以后怎么更新

**服务端**：已在 3.0.0 上时，手机打开「我的 → 关于 → 检查更新」点「升级服务器」，自动下载切换并重启，起不来会自动退回上一版（2.9.x 及以下请先按 [升级服务端](https://github.com/dogmicats/Amane-Harmony/wiki/%E5%8D%87%E7%BA%A7%E6%9C%8D%E5%8A%A1%E7%AB%AF) 重拉一次镜像）。

**手机端**：下载安装包自己装 —— 鸿蒙不允许应用商店外自动安装。

前提三条：服务端能访问 `github.com`；数据目录可写；服务端已在当前主版本镜像上。

## 有趣的功能

<sub>截图取自作者自建媒体库；封面、横幅与剧照已打码，演员头像保留原样。</sub>

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/01-smart-search.png" width="100%" alt="自然语言搜索">
      <br>
      <strong>① 自然语言搜索</strong>　只记得脑子里的画面和要求、记不清番号或标签正名？直接输入「学生制服 黑丝 不要合集」就行；搜太严了，点掉顶部解析出的词条立刻放宽，不用重打字。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/02-chapters-player.png" width="100%" alt="剧情章节与只看剧情">
      <br>
      <strong>② 剧情章节与只看剧情</strong>　有字幕就能按时间轴拆出每一幕，详情页点哪幕从哪秒播；播放时进度条按幕分段，开「只看剧情」自动跳过高能段，想回头一键折返。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/03-story-mode.png" width="100%" alt="视觉小说">
      <br>
      <strong>③ 把有剧情的片子读成小说</strong>　不想直接开播，或想睡前单手过一遍剧情？一键把有字幕的片子改写成带电影分镜的图文小说，六种口吻随便切；长按插图直跳正片那一秒，也能导出单文件 HTML 离线保存。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/04-home-deck.png" width="100%" alt="首页发现舱与一片一色">
      <br>
      <strong>④ 打开就能逛，一片一色</strong>　首页一屏直接切每日推荐、视觉画廊和剧情桥段，每次打开都能顺着不同心情开逛；点进任意影片，详情背景自动取这部片的画面色调透出氛围光。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/05-gallery-similar.png" width="100%" alt="剧照画廊与以图找相似">
      <br>
      <strong>⑤ 逛画廊，以图找相似</strong>　按画面风格翻剧照，片库越大长出的主题越多，也能自己建；看到对眼的图，长按就能在全库找类似画面。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/06-actor-contrast.png" width="100%" alt="演员写真与剧照反差">
      <br>
      <strong>⑥ 写真与剧照，一键看反差</strong>　在演员页正面先看清爽写真，点一下「反差一下」，整面墙立刻 3D 翻成全宽影院剧照；往下还能按校园、职场、和风等造型衣橱直接翻她的代表作。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/07-radar.png" width="100%" alt="演员发售雷达">
      <br>
      <strong>⑦ 演员新作追更与缺片清点</strong>　不用再隔三差五跑外站翻新作：关注喜欢的演员，即将发售、最近新作和库里漏收一眼清点；合集和 VR 自动挡在噪音箱里，误判也能一键标回正片。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/08-shorts-v3.png" width="100%" alt="刷一刷">
      <br>
      <strong>⑧ 像刷短视频一样挑片</strong>　首页右滑，一条一个片段上下划着看；左上角随时切「随心 / 剧情优先 / 高能直达」，自带字幕；看到心仪片段点红心留进本机「我的喜爱」，和正片收藏分开。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/09-subtitles.png" width="100%" alt="字幕自动补与翻译">
      <br>
      <strong>⑨ 自动找最合适的字幕</strong>　缺中文字幕不用自己翻站对时长：自动筛出片库里缺中字的影片，去多个字幕站按时长与中文匹配度打分挑最优（进度看得见也能取消）；只找到日/韩/英外语字幕时，还能顺手译成简体中文。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/10-ai-control.png" width="100%" alt="AI 接口配置与空间管理">
      <br>
      <strong>⑩ AI 自己配，费用和空间都有底</strong>　担心 AI 失控烧钱或模型占满硬盘？「我的」里单独配自己的 API，每日拆解片数和 token 都有硬上限，随时一键急停；视觉模型和索引在空间管理里分开看、分开清。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/11-taste.png" width="100%" alt="我的口味与滑卡选片">
      <br>
      <strong>⑪ 我的口味与滑卡挑片</strong>　按你自己的片库和观影记录算出口味画像，想要稳妥还是多点惊喜随便调；推荐页、媒体库和稍后再看都能左滑略过、右滑收下，快速定今晚看哪部。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/12-selection.png" width="100%" alt="高级筛选">
      <br>
      <strong>⑫ 高级筛选先圈范围</strong>　共演检索和多维筛选合在一起：演员、导演、标签、系列、制片商一起下条件，结果里还能再搜，俗称也能命中。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/13-gacha.png" width="100%" alt="筛选后抽卡">
      <br>
      <strong>⑬ 随机剧照瀑布流（抽卡）</strong>　翻腻文字列表时一键切进随机剧照墙——卡池跟着你的筛选条件走，画质、字幕、年份、评分、状态全算进去，看到对眼的画面直接点进正片。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/14-actors.png" width="100%" alt="演员墙与出演年龄">
      <br>
      <strong>⑭ 演员墙与出演年龄</strong>　按身材、年龄、作品数挑人；详情页会标出出演时的年龄，点一下就能翻同龄片，女优 / 男优都支持。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/15-facets.png" width="100%" alt="分类与剧情桥段">
      <br>
      <strong>⑮ 分类与剧情桥段</strong>　标签、系列、导演、制片商和剧情桥段都在这儿；制片厂按番号前缀连着翻，片名、标签和封面在手机上就能改。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/16-stats.png" width="100%" alt="观看统计与从夯到拉">
      <br>
      <strong>⑯ 观看统计与五档座次图</strong>　看过多少部、最常几点看、偏爱哪类演员和标签一目了然（样本少时老实写「还在积累」）；个人评分还能一键排成「从夯到拉」五档座次图，筛完直接存相册。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/17-highlights.png" width="100%" alt="时间点亮点与截帧">
      <br>
      <strong>⑰ 时间点亮点与截帧</strong>　没拆剧情的片子也有均匀抽帧的亮点条，点哪张从哪秒播；看片随时截帧，收进剧照墙或存相册。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/18-backup.png" width="100%" alt="首页自选与备份恢复">
      <br>
      <strong>⑱ 首页自选与备份恢复</strong>　首页放哪几行自己定；收藏、评分和清单能打包带走，导入前先预览再挑，线上记录按番号匹配。
    </td>
  </tr>
  <tr>
    <td colspan="2" valign="top">
      <sub>没有配图的三项：<strong>⑲ 播放体验</strong> 原地起播、三态窗口、横竖屏液态玻璃播控、左亮度右音量平滑调节、退出记进度；<strong>⑳ 弹幕与评价</strong> 评价留给整片，弹幕跟着文件走、留给那一刻；<strong>㉑ 1–5 星打分</strong> 列表按分排、按分筛，顺手留句锐评。</sub>
    </td>
  </tr>
</table>

## 完善的基础功能

<table>
  <tr>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t01-home.png" width="100%" alt="首页"><br><strong>首页</strong><br><sub>推荐 · 画廊 · 桥段</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t02-library.png" width="100%" alt="媒体库"><br><strong>媒体库</strong><br><sub>多库 · 随机剧照墙</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t03-actors.png" width="100%" alt="演员"><br><strong>演员</strong><br><sub>身材 · 追更</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t04-detail.png" width="100%" alt="详情"><br><strong>详情</strong><br><sub>氛围光 · 章节</sub></td>
  </tr>
  <tr>
    <td valign="top"><img src="docs/screenshots/cards/t05-stills.png" width="100%" alt="画廊"><br><strong>画廊</strong><br><sub>主题 · 找相似</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t06-filter.png" width="100%" alt="筛选"><br><strong>筛选</strong><br><sub>想怎么筛就怎么筛</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t07-search.png" width="100%" alt="搜索"><br><strong>搜索</strong><br><sub>自然语言 · 别名</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t08-player.png" width="100%" alt="播放器"><br><strong>播放器</strong><br><sub>mpv · 按幕跳播</sub></td>
  </tr>
</table>

<sub>想看的先放进**稍后再看**，喜欢的分进自己的**清单**；这次没看完，下次接着看。</sub>

<sub>多清单 · 稍后再看 · 自建标签与系列 · 手机编辑信息 · 8 套主题 · 列数可调 · 首页编排 · 空间管理 · 检查更新 · 设置分块 · 全矢量图标 · 导出日志</sub>

## 播放链路

<details>
<summary>想看看它怎么播得顺？展开看播放链路</summary>

<p><img src="assets/architecture.png" width="100%" alt="系统架构"></p>

- **块缓存**：读过的块留在内存（默认 320MB），拖动回看不回源。
- **并行预取**：提前读后续分段，网盘与冷区的首包更快。
- **mpv 硬解**：左右拖进度（上滑可取消）、竖直平滑调亮度音量、0.75–2x 倍速、锁屏防误触、画面比例切换、退出记进度；拆过剧情的片子进度条按幕分段，支持「只看剧情」。
- **悬浮液态玻璃控制层**：视频从栏下透出，小窗与展开面板统一样式。
- **参数锁定**：旧配置自动重置；诊断行看缓存秒数，一眼分清网络还是解码。

</details>

- **外挂字幕**：同目录 / 手机导入 / URL / 在线搜索与一键自动补（外语字幕还能自动中译），去重并记住每部片的选择，支持播放中提前 / 延后时间轴；多种常见编码自动转 WebVTT。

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
