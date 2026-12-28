# 兼容性矩阵

本仓库不是 Amane 的插件，但 `amane-user` **直读上游 SQLite 的内部表结构**。上游改字段就可能需要同步适配，所以请把这张表当成部署前必读。

| 本仓库版本 | 验证过的上游 | 说明 |
|---|---|---|
| 3.0.2 | 同 3.0.1 | 个人记录导出更稳，支持在手机上核对备份。新版手机仍可连接 3.0.1 服务端，导出大库时建议同时更新服务端。 |
| 3.0.1 | `sqzw-x/amane` 0.33.0 / main（2026-12 前后） | 全功能统一人民币实时 LLM 成本账本（含 DeepSeek V4 峰谷分时与 2% 缓存命中折算、缓存命中率优化、纯拟声折叠压缩、后台回填「全时/仅闲时 5 折」调度）、智能搜索个性推荐直搜、全库字幕独立自动补齐入库与视觉小说优化；上游与镜像依赖同 3.0.0，已在 3.0.0 上支持 App 内一键热更。 |
| 3.0.0 | `sqzw-x/amane` 0.33.0 / main（2026-12 前后） | 单容器多模态架构升级（12 个公开扩展：新增 `plot_chapters` / `radar` / `vision`）：剧情章节拆解与 6 种文风视觉小说、多模态自然语言智能搜片、内置 SigLIP 2 ONNX 视觉画廊与以图找相似、零配置多源演员发售雷达、演员光影双面反差墙与人设衣橱、一片一色动态氛围光、刷一刷三档节奏与外语字幕自动中译。**从 2.9.x 升级建议重建一次 Docker 镜像**以获得内置 `ffmpeg` 与视觉依赖。 |
| 2.9.2 | `sqzw-x/amane` main（2026-11 前后） | 待下载与发现页滑卡选片、手动字幕候选评分；依赖与上游要求同 2.9.0。 |
| 2.9.1 | `sqzw-x/amane` main（2026-11 前后） | 修复应用内小窗拦截页面触摸，展开小窗可回桌面用系统画中画接续；依赖与上游要求同 2.9.0。 |
| 2.9.0 | `sqzw-x/amane` main（2026-11 前后） | 字幕自动化工作台与异步任务中心（体检 / 自动打分挑选 / 进度与取消 / 未落库原因）、外挂字幕去重与时间偏移；我的口味 / 多样性与探索比例；3D 液态玻璃丝带图标、默认「蔷薇」主题、播放器控件与悬浮底栏手感重塑。自动补字幕任务与多库甄选需要同版本服务端；依赖列同下。 |
| 2.8.0 | `sqzw-x/amane` main（2026-11 前后） | 玻璃胶囊顶栏与真全屏；甄选三段抽屉、标签 / 系列 / 制片商条件叠加；抽卡从筛选结果抽取。多库甄选与抽卡交集需要同版本服务端；依赖列同下。 |
| 2.7.x | `sqzw-x/amane` main（2026-11 前后） | 首页范围自选、刷一刷、沉浸式界面、底栏自动让位、服务端 App 内自升级。依赖列同下。 |
| 2.5.0 | `sqzw-x/amane` main（2026-11 前后） | 详情页就地起播与三态窗口、弹幕、截帧、进度条预览、收藏清单、打分与评价、稍后再看、剧照喜爱、出演年龄、系列属性与相似影片。依赖列同下。 |
| 2.4.0 | `sqzw-x/amane` main（2026-11 前后） | 详情页亮点抽帧、抽卡模式（含共演范围）、搜索别名与历史、预告片服务端能力。依赖列同下。 |
| 2.3.0 | `sqzw-x/amane` main（2026-11 前后） | 播放代理块缓存 / 并行预取、共演检索导演筛选、分类收藏与随机排序、搜索联想、标签隐藏。依赖列同下。 |
| 2.2.0 | `sqzw-x/amane` main（2026-11 前后） | 首个功能完整版：服务端扩展层 + 演员 / 分类 / 字幕 / 播放器设置。`media_files` / `metadata` 依赖列见下。 |
| 2.1.x | 同上 | 发布链路联调版（首发 + 字幕修复），功能远少于 2.2.0，不建议继续使用。 |

CI 的 `schema-smoke.yml` 用最小 fixture 校验下列列存在；`upstream-watch.yml` 在上游发新 release 时自动开 issue 提醒复核。

## 依赖的 amane.db 列（只读）

| 表 | 列 | 用途 |
|---|---|---|
| `media_files` | `id`, `path`, `metadata_id`, `library_id`, `size`, `duration`, `definition`, `mosaic`, `has_subtitle_in_name`, `has_external_subtitle`, `oshash`, `created_at` | `created_at` 用于分类「最近更新」排序（2.3.0 起） |
| `metadata` | `id`, `number`, `title`, `plot`, `actors`, `tags`, `studio`, `series`, `release`, `runtime`, `content_type`, `poster_urls`, `thumb_urls`, `extrafanart_urls`, `scores`, `updated_at` | |
| `libraries` | `id`, `name` | |
| `tags` / `series` / `studios` / `publishers` / `directors` | `id`, `name`, `is_favorite` | 分类列表由旁挂服务直读自算（缩略图、收藏、时间维度都靠它） |
| `metadata_tags` / `metadata_directors` / `metadata_actors` | `tag_id` / `director_id` / `actor_id` + `metadata_id` | 分类与演员的作品关联 |
| `actors` | `id`, `name`, `gender`, `image_urls`, `source_urls`, `provider_ids` | 演员扩展、写真聚合、官方 SNS 与发售雷达外站 ID 复用 |
| `actor_gallery` | `actor_id`, `url` | 演员写真库 |

`oshash` 是上游按需计算的 OpenSubtitles moviehash，本版本只把它透出到 `/api/user/item/{id}` 的 `files[]`，**不使用**（在线字幕搜索按番号查，不依赖它）。老条目里它可能是 NULL。

## 依赖的 Amane HTTP 接口

| 端点 | 用途 |
|---|---|
| `GET /api/health` | 客户端自动选路探测 |
| `GET /api/playback/{source}/{id}` | 播放流（由旁挂服务补 Bearer 头后转发） |
| `GET /api/actors*` / `GET /api/metadata*` | 演员扩展的列表 / 详情 / 头像（透传上游，本服务不建表不写库） |
| `POST /api/facets/{kind}/batch` | 分类收藏（「置为」语义，不是取反） |
| `PATCH /api/metadata/{id}` | 可选：元数据补写 |

## 字幕命名口径

对齐上游 `library/rules.py::has_companion_subtitle`：同目录、`stem` 相同或 `<stem>.` 开头、扩展名在库配置的 `subtitle_extensions`（默认 `.srt/.ass/.ssa/.vtt/.sub`）内。上游只把结果存成布尔 `has_external_subtitle`，**不存路径**，所以本服务自己重新扫一次同目录。

## 部署形态限制

旁挂服务必须能读到 `amane.db`（同机或共享存储）。跨主机纯 REST 回退不在本版本范围内。