<p>
  <img src="assets/hero-banner.png" alt="Amane-Harmony 3.0.0" width="100%">
</p>

<p>
  <a href="https://github.com/dogmicats/Amane-Harmony/releases"><img alt="Releases" src="https://img.shields.io/github/v/release/dogmicats/Amane-Harmony?style=flat-square&color=d95382"></a>
  <img alt="HarmonyOS" src="https://img.shields.io/badge/HarmonyOS-native-536dfe?style=flat-square">
  <img alt="ArkTS" src="https://img.shields.io/badge/ArkTS-client-d95382?style=flat-square">
  <img alt="mpv" src="https://img.shields.io/badge/Player-mpv-7c3aed?style=flat-square">
  <img alt="Python" src="https://img.shields.io/badge/Sidecar-Python-3776ab?style=flat-square">
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/dogmicats/Amane-Harmony?style=flat-square"></a>
</p>

<p>
  <strong>发现下一部好片，<br>留住每一次精彩。</strong><br>
  大白话搜全库、看剧照画廊逛画风，拆出剧情章节再读成视觉小说；顺手追更演员新作，从发现到回看一气呵成。
</p>

<p><sub>智能搜片 · 剧情小说 · 视觉画廊 · 演员雷达 · 字幕自动补 · 记录回看</sub></p>

<p><sub><strong>3.0.0</strong>　读懂剧情，看懂画面 · 大白话三库搜片、字幕拆章节与 6 种文风视觉小说、单容器 SigLIP 2 画廊与以图找相似<br>零配置演员发售雷达、表·写真/里·剧照反差墙、首页发现舱与一片一色氛围光；AI 接口与视觉模型均为按需选配。</sub></p>

> 把自己的 Amane 媒体库带到 HarmonyOS NEXT。3.0.0 让私人片库第一次「读懂剧情、看懂画面」：单容器零外置服务直跑多模态搜片、剧情拆解、视觉小说与剧照画廊，同时把自动补字幕（外语还能自动中译）、演员发售雷达、光影反差墙、mpv 硬解播放与收藏统计连成一条完整体验。不配 AI 接口、不下载视觉模型，基础浏览、播放、雷达和降级搜索也全部照常可用。

> [!IMPORTANT]
> **从 2.9.x 升级到 3.0.0 建议重建一次 Docker 镜像**（`docker compose up -d --build` 或拉取 `ghcr.io/dogmicats/amane-user:3.0.0`），以启用 3.0 新增的 `ffmpeg` 与轻量化视觉引擎依赖；纯 Python 部署请同步安装 `server/requirements.txt`。3.0.0 之后的后续更新可继续在 App「我的 → 关于 → 检查更新」一键升级服务端。
> 手机端仍需下载安装包自行签名安装 —— 鸿蒙不允许应用商店外自动安装。

> 截图取自作者自建媒体库；封面、横幅、剧照与分镜已统一打码，演员头像保留原样。

<p><sub>面向已有 Amane 媒体库的 HarmonyOS NEXT 手机用户，需部署旁挂服务并自行签名安装。<br><strong>客户端与服务端配套到 3.0.0</strong>；AI 接口与本地 SigLIP 2 视觉模型均为按需选配，详见 <a href="docs/AI_VISION.md">AI 与视觉指南</a> · <a href="docs/START.md">从零开始</a> · <a href="../../releases">下载</a></sub></p>

## 快速开始

**完全不懂怎么装？看 [从零开始（傻瓜版）](docs/START.md)** —— 每一步都写了「做什么 / 看到什么算成功 / 不对怎么办」，装服务、签名装 App、连库、以后怎么更新都在里面。

已经知道自己在干什么的，按三步走：

1. **部署旁挂服务**　在运行 Amane 的机器上 `cp deploy/.env.example .env`，填好 `AMANE_DATA` 与 `MEDIA_PATH_MAP`，再 `docker compose -f deploy/compose.example.yml up -d`。
2. **安装客户端**　从 [Releases](../../releases) 下载 `Amane-3.0.0-unsigned.hap`，用你自己的证书签名后安装，或交给 Hokit 这类侧载工具。
3. **连接媒体库**　「我的 → 连接设置」填 Amane 地址 `:8000`、用户服务地址 `:8770` 与 API token；想启用剧情拆解或视觉引擎，再进「我的 → AI 接口配置」或「设置 → AI 与智能分析」按需开启。

详细步骤见 [部署指南](docs/DEPLOY.md)、[AI 与视觉指南](docs/AI_VISION.md) 与 [签名安装](docs/BUILD_HAP.md)；不想手写配置，就把部署指南开头那段话发给 AI 助手，它会用 `tools/agentctl.py` 带你部署并验证。

### 以后怎么更新

**服务端**：从 2.9.x 升到 3.0.0 先按 [升级服务端](docs/UPGRADE.md) 重拉/重建一次镜像（拿到 `ffmpeg` 与视觉运行时）；进入 3.0.0 后，后续版本照旧在手机打开「我的 → 关于 → 检查更新」点「升级服务器」，自动下载、校验、切换并重启（失败或连续两次起不来自动退回上一版）。

**手机端**：下载安装包自己装 —— 鸿蒙不允许应用商店外自动安装。

前提三条：服务端能访问 `github.com`；数据目录可写；服务端至少 2.7.2。

## 有趣的功能

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/01-smart-search.png" width="100%" alt="大白话多模态智能搜片">
      <br>
      <strong>① 大白话搜全库</strong>　想找「学生制服 黑丝 不要合集」？直接打白话就行。元数据、字幕章节和画面语义三路一起找，顶部白盒胶囊点一下 <code>✕</code> 就能放宽条件，不用重打字；没配 AI 接口也会自动降级照样搜。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/02-chapters-player.png" width="100%" alt="剧情章节与只看剧情">
      <br>
      <strong>② 剧情章节与只看剧情</strong>　有字幕就能按时间轴拆出摘要、章节和 <code># 桥段</code>，详情页点哪幕从哪秒开播；播放器进度条按幕切缝，开「只看剧情」自动跳过高能段，想回头点左上角「回看」立刻折返。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/03-story-mode.png" width="100%" alt="把片子读成视觉小说">
      <br>
      <strong>③ 把片子读成视觉小说</strong>　挑一种喜欢的口吻——完整小说、轻小说、男女双视角、速览或官能——每幕配去重电影分镜，长按剧照直接跳回正片那一秒；还能导出内嵌图文的单文件 HTML 离线保存。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/04-home-deck.png" width="100%" alt="首页发现舱与一片一色氛围光">
      <br>
      <strong>④ 发现舱与一片一色</strong>　首页一屏滑切每日推荐、视觉画廊和剧情桥段，倒影轮播无黑闪；点进详情页，背景随这部片的电影色卡透出专属氛围光，四页签横滑切概览、章节、剧照与评价文件。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/05-gallery-similar.png" width="100%" alt="剧照画廊与以图找画风">
      <br>
      <strong>⑤ 剧照画廊与以图找画风</strong>　12 个精选主题加上随片库自动长出的有机画廊，还能自己新建主题。全站看到对眼的剧照，长按就能「找类似画面」跨片顺藤摸瓜；内置 SigLIP 2 引擎单容器直跑，不用再折腾外置服务。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/06-actor-contrast.png" width="100%" alt="演员表写真里剧照光影反差墙">
      <br>
      <strong>⑥ 表·写真 / 里·剧照反差墙</strong>　演员页正面清爽翻两列着装写真与海报，点右上「反差一下」整墙 3D 翻成单列全宽无裁切影院剧照；往下还有 12 套人设衣橱和官方社交入口，顺着造型就能翻完她的代表作。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/07-radar.png" width="100%" alt="零配置演员发售雷达">
      <br>
      <strong>⑦ 零配置演员发售雷达</strong>　点一下追更，多源自动查即将发售、近半年新作和历史缺片，顺手算出每人的片库收集进度。合集和 VR 噪音自动折进噪音箱，不怕刷屏，误判的条目一键标回正片。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/08-shorts-v3.png" width="100%" alt="刷一刷热浪节奏">
      <br>
      <strong>⑧ 刷一刷热浪节奏</strong>　首页右滑开刷，左上角随手切「随心 / 剧情优先 / 高能直达」，连着快划两下自动给你提热浪；片段自带内联软字幕和章节标签，点心留进本机「我的喜爱」。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/09-subtitles.png" width="100%" alt="字幕自动补与外语自动中译">
      <br>
      <strong>⑨ 字幕自己找，外语还能译</strong>　全库体检、双源按时长和中文密度打分挑最优，进度看得见也能取消，没补上写清原因；3.0 起搜到完整日/韩/英外语字幕，还能自动调用 AI 译成简体中文并保留时间轴。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/10-ai-control.png" width="100%" alt="独立 AI 接口配置与双块空间管理">
      <br>
      <strong>⑩ AI 接口独立管，费用稳稳兜底</strong>　「我的」里单独管 API，内置 10 家服务商预设、多配置切换和测速；剧情拆解带 7 道硬性费用熔断（无字幕零消耗、超日限自动停），模型和向量产出在空间管理里分块看、分开清。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/11-taste.png" width="100%" alt="我的口味与滑卡快选">
      <br>
      <strong>⑪ 我的口味与滑卡快选</strong>　按你自己的片库和观看习惯算口味画像，「更懂我 / 均衡 / 多惊喜」三档加探索滑杆自由调；每日推荐、媒体库和稍后再看都能直接滑卡选片，顺手挑出今晚要看的那一部。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/12-selection.png" width="100%" alt="甄选抽屉">
      <br>
      <strong>⑫ 甄选先圈范围</strong>　首页顶栏一键拉出甄选抽屉，共演检索和高级筛选合二为一：演员、导演、标签、系列、制片商一起下条件，结果里还能再搜，中文俗称照样命中。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/13-gacha.png" width="100%" alt="筛选后抽卡">
      <br>
      <strong>⑬ 抽卡跟着筛选走</strong>　筛出来的片子就是卡池，画质、字幕、年份、评分、状态全算进去，选两个库时只抽两边共有的；翻累了列表，看上哪张剧照直接点进去。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/14-actors.png" width="100%" alt="演员墙与出演年龄">
      <br>
      <strong>⑭ 演员墙与出演年龄</strong>　按身材、年龄、作品数和收藏挑人，详情里直接标出「出演 N 岁」，点一下就能翻同龄影片，女优男优都支持。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/15-facets.png" width="100%" alt="分类体系与剧情桥段">
      <br>
      <strong>⑮ 分类体系与剧情桥段</strong>　标签、系列、导演、制片商、剧情桥段全在同一套版式里：系列自动滤掉孤立项、制片厂按番号前缀连着翻，手机上还能直接改片名、标签和封面。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/16-stats.png" width="100%" alt="观看统计与从夯到拉">
      <br>
      <strong>⑯ 观看统计与从夯到拉</strong>　次数、时长、趋势和偏好放一起看，样本少时老实写「还在积累」；星级一键排成五档「从夯到拉」座次图，按时间或性别筛完直接存图到相册。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/17-highlights.png" width="100%" alt="时间点亮点与截帧">
      <br>
      <strong>⑰ 时间点亮点与截帧</strong>　未拆解章节的片子也有均匀抽帧亮点条，点哪张从哪秒开始播；看片时随时截下心仪画面，收进剧照墙或存到手机。
    </td>
    <td width="50%" valign="top">
      <img src="docs/screenshots/cards/18-backup.png" width="100%" alt="首页自选与备份恢复">
      <br>
      <strong>⑱ 首页自选与备份恢复</strong>　首页放哪几行、按什么范围展示自己定；收藏、评分、清单能打包带走，导入前先预览再挑，线上记录按番号自动对上。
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
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t01-home.png" width="100%" alt="首页"><br><strong>首页</strong><br><sub>三段发现舱</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t02-library.png" width="100%" alt="媒体库"><br><strong>媒体库</strong><br><sub>多库 · 抽卡</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t03-actors.png" width="100%" alt="演员"><br><strong>演员</strong><br><sub>身材 · 雷达</sub></td>
    <td width="25%" valign="top"><img src="docs/screenshots/cards/t04-detail.png" width="100%" alt="详情"><br><strong>详情</strong><br><sub>氛围光 · 章节</sub></td>
  </tr>
  <tr>
    <td valign="top"><img src="docs/screenshots/cards/t05-stills.png" width="100%" alt="画廊"><br><strong>画廊</strong><br><sub>主题 · 找相似</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t06-filter.png" width="100%" alt="筛选"><br><strong>筛选</strong><br><sub>想怎么筛就怎么筛</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t07-search.png" width="100%" alt="搜索"><br><strong>搜索</strong><br><sub>白话 · 白盒胶囊</sub></td>
    <td valign="top"><img src="docs/screenshots/cards/t08-player.png" width="100%" alt="播放器"><br><strong>播放器</strong><br><sub>mpv · 按幕切缝</sub></td>
  </tr>
</table>

<sub>想看的先放进**稍后再看**，喜欢的分进自己的**清单**；这次没看完，下次接着看。</sub>

<sub>多清单 · 稍后再看 · 自建标签与系列 · 手机编辑信息 · 8 套主题 · 列数可调 · 首页编排 · 双块空间管理 · 检查更新 · 设置分块 · 全矢量图标 · 导出日志</sub>

## 播放链路

<details>
<summary>想看看它怎么播得顺？展开看播放链路</summary>

<p><img src="assets/architecture.png" width="100%" alt="系统架构"></p>

- **块缓存**：读过的块留在内存（默认 320MB），拖动回看不回源。
- **并行预取**：提前读后续分段，网盘与冷区的首包更快。
- **mpv 硬解**：左右拖进度（上滑可取消）、竖直平滑调亮度音量、0.75–2x 倍速、锁屏防误触、画面比例切换、退出记进度；已拆解影片进度条按幕切缝，支持「只看剧情」自动跳过并一键回看。
- **悬浮液态玻璃控制层**：视频从栏下透出，小窗与展开面板统一样式。
- **参数锁定**：旧配置自动重置；诊断行看缓存秒数，一眼分清网络还是解码。

</details>

- **外挂字幕**：同目录 / 手机导入 / URL / 在线搜索与一键自动补（外语完整字幕可自动中译），去重并记住每部片的选择，支持播放中提前 / 延后时间轴；多种常见编码自动转 WebVTT。

## 文档

功能细节、逐项配置、排障都在 **[Wiki](https://github.com/dogmicats/Amane-Harmony/wiki)**。

- 第一次装：[部署指南](docs/DEPLOY.md) · [签名安装](docs/BUILD_HAP.md) · [从零开始](docs/START.md)
- 3.0 新能力与升级：[AI 与视觉指南](docs/AI_VISION.md) · [升级服务端](docs/UPGRADE.md)（含可直接发给 AI 助手的提示词）
- 使用与排错：[字幕](docs/SUBTITLES.md) · [兼容性](docs/COMPATIBILITY.md) · [排障](docs/TROUBLESHOOTING.md) · [非鸿蒙设备](docs/ANDROID.md)
- 维护与贡献：[README 设计规范](docs/DESIGN.md) · [AI 助手约定](AGENTS.md)

## 交流

- **[讨论群](https://t.me/+uYKKwB9LtjMxYTY9)** —— 装不上、用着别扭、想加什么功能，都在这儿说
- **[更新频道](https://t.me/+iEyg1f5Q_6UxYjY1)** —— 只发版本更新，不闲聊

版本发布后会自动往更新频道推一条（标题 + 本次更新摘要 + Release 链接）。

## 许可

MIT，见 [LICENSE](LICENSE)。第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。上游 Amane 见 [CITATION.cff](CITATION.cff)。

非官方第三方项目，与上游无隶属关系；本仓库不含媒体内容、服务器地址或凭据。
