# 升级 amane-user（旁挂服务）

> **⚠️ 2.9.x 升级到 3.0.0 必读（为什么不能在 App 里一键升）**：
> 3.0.0 服务端镜像新增了 `ffmpeg` 与 `pillow / numpy / sqlite-vec / onnxruntime / tokenizers` 依赖，而 2.9.x 的旧服务端本身也禁止跨主版本热替换代码。因此 **2.9.x → 3.0.0 需要更换一次服务端镜像（或重装 Python 依赖）**；换到 3.0.0 镜像之后，未来的 `3.0.x` 小版本照旧在 App「我的 → 关于 → 检查更新」一键升级。
>
> **🔒 防丢数据铁律（最重要）**：
> 你的收藏、评分、观看历史、清单、自建标签与改过的片名**全部存在 `data/user.db` 里**。
> - **升级绝不需要重装、绝不要删掉或更换原来的 `data` 挂载目录，也不要覆盖你已有的 `.env` 和媒体挂载卷！**
> - 如果升完发现列表或收藏全空，**数据没有丢**——99% 是新容器把 `/data` 挂到了一个全新的空目录，把原来的 `data` 目录挂回去数据就全部回来。
> - 2.7.2–2.9.x 用过 App 内自升级的用户，**不用手动清理 `data/app`**；换上 3.0.0 镜像启动后，服务端会自动识别镜像版本更新并跳过旧缓存代码。

---

## 先判断你属于哪种情况

| 当前状态 | 怎么办 |
|---|---|
| 已经是 **3.0.0 或更新** | 不用看本页：在 App「我的 → 检查更新」点「升级服务器」即可 |
| 还在 **2.9.x 或更早（准备升 3.0.0）** | 先备份原 `data` 目录，再按下方**对应你的装法**升级一次镜像 |
| App 里「升级服务器」显示**不支持** | `data/` 是只读挂载，或正在跨主版本；按本页手动升一次 |
| 服务端**连不上 github.com** | 下载不了在线升级包，按本页手动升（或配代理） |

---

## 第一步：先备份 `data`（30 秒，绝不跳过）

先找到你当前容器挂载到 `/data` 的**真实宿主机路径**（别猜 `./data`，很多人的 `data` 在 `deploy/data` 或 NAS 自定义目录里）：

```bash
docker inspect amane-user --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}'
```

拿到路径后整份备份一份（把下面路径换成上面查到的真实路径）：

```bash
cp -a /你的/真实/data目录 /你的/真实/data目录.bak-$(date +%Y%m%d)
```

---

## 第二步：按你当初的装法选对应路径（4 种全覆盖）

> **原则：只在原有部署上换镜像或更代码，原有 `/data`、`/amane-data`、媒体目录挂载和环境变量一个字都不要丢。**

### 装法 1：NAS 图形界面（飞牛 fnOS / 群晖 / 极空间 / 威联通）或自写 `compose.yaml` 用预构建镜像

这是最省心的一种，**完全不需要 `git`**：

1. **NAS Docker 面板用户**：打开原有 `amane-user` 容器配置 → **保留全部存储卷映射、端口与环境变量不动** → 只把镜像改为 `ghcr.io/dogmicats/amane-user:3.0.0` → 拉取新镜像并重建容器。
2. **自写 `compose.yaml` 用户**：打开你自己的 `compose.yaml`（不要去抄仓库模板），只把 `image:` 那一行改成：
   ```yaml
   image: ghcr.io/dogmicats/amane-user:3.0.0
   ```
   然后在该目录执行：
   ```bash
   docker compose pull && docker compose up -d
   ```

---

### 装法 2：当初按「从零开始」下载 ZIP 解压启动（目录里没有 `.git`）

> ⚠️ **千万不要**直接新下 3.0 ZIP 解压到一个新文件夹就跑 `docker compose up -d`！模板里的 `./data` 是相对路径，在新文件夹启动会新建一份空 `user.db`，看起来就像收藏和历史全没了。

**最安全无损的做法（不动原目录、不动 `.env`、不动 `data/`）**：

直接打开你**原来的** `deploy/compose.example.yml`，把 `build: ../server` 注释掉，启用下面那行预构建镜像：

```yaml
    # build: ../server
    image: ghcr.io/dogmicats/amane-user:3.0.0
```

在**原目录**执行（原有 `.env`、`data/` 与媒体挂载原封不动）：

```bash
docker compose -f deploy/compose.example.yml pull
docker compose -f deploy/compose.example.yml up -d
```

*(如果坚持重新下载 3.0 ZIP 本地构建，必须先把旧目录的 `deploy/.env`（或根目录 `.env`）以及真实 `data/` 完整复制到新目录后再启动，并且先停掉旧容器。)*

---

### 装法 3：`git clone` 标准仓库 + `build: ../server`

先确认目录里有 `.git` 且使用的是 `build:`：

```bash
grep -n "build:\|image:" deploy/compose.example.yml
```

然后直接拉新代码并重建镜像（不会动你的 `.env` 和 `data/`）：

```bash
git pull
docker compose -f deploy/compose.example.yml up -d --build
```

---

### 装法 4：纯 Python 直跑 / 早期手工 `python:3.12-slim` 挂代码容器

- **纯 Python 直跑（`python server/server.py`）**：
  ```bash
  # 更新代码（git clone 用户用 git pull；ZIP 用户只替换 server/，保留原有 data/）
  pip install -r server/requirements.txt
  # 确保系统 PATH 里装有 ffmpeg（如 apt install -y ffmpeg；缺包时基础浏览与播放仍可降级运行）
  # 停掉旧进程，按原来的环境变量与 DATA_DIR 重启即可
  python server/server.py
  ```
- **早期手工 `python:3.12-slim` + 宿主目录只读挂 `/app` 容器**：
  不要执行 `up -d --build`（没有 build context，重建还会丢容器层依赖），也不要在 2.9 容器内硬点自升级。
  **无损迁移方式**：编辑你原来的 `compose.yaml`，把 `image: python:3.12-slim` 换成 `image: ghcr.io/dogmicats/amane-user:3.0.0`，删掉原来把旧代码挂载到 `/app` 的那一行卷，**完整保留你原有的 `/data`、`/amane-data`、媒体目录挂载（含读写权限）和全部环境变量**，然后执行 `docker compose pull && docker compose up -d`。

---

## 最快：让你的 AI 助手代劳（防踩坑版提示词）

不确定自己是哪种装法？整段发给你的 AI 助手（WorkBuddy / Claude Code / Cursor / Copilot 等）：

```text
请按 https://github.com/dogmicats/Amane-Harmony/wiki/%E5%8D%87%E7%BA%A7%E6%9C%8D%E5%8A%A1%E7%AB%AF 帮我把 amane-user 旁挂服务无损升级到 3.0.0。
四步走，每步先告诉我命令、等我确认再执行：
1) 先只读探测现状：用 docker inspect amane-user（或查进程）看清当前镜像、挂载到 /data 的真实宿主机路径、所有媒体挂载卷、环境变量和 compose 文件位置，并查 /api/user/ping 当前版本号；不要假设它一定是 git 仓库或有 deploy/compose.example.yml。
2) 备份数据：把第 1 步查到的真实 /data 宿主机目录完整复制为 <原路径>.bak-<日期>（绝不跳过）。
3) 按实际装法无损升级：
   - 预构建镜像 / NAS compose：只把镜像改为 ghcr.io/dogmicats/amane-user:3.0.0 后 pull && up -d；
   - ZIP 解压无 git：把原 compose 里 build: 改为 image: ghcr.io/dogmicats/amane-user:3.0.0 后在原目录 pull && up -d；
   - git clone + build：git pull 后 up -d --build；
   - 早期 python:3.12-slim 挂 /app：改用 image: ghcr.io/dogmicats/amane-user:3.0.0 并去掉旧 /app 挂载，保留所有其它卷与环境变量。
4) 双重验证：确认 /api/user/ping 返回 ok=true 且 version=3.0.0，同时确认容器内 /data/user.db 仍指向原来的老库（体积与备份一致，不是新建空库）。若 3 分钟内未恢复或发现挂空，立刻用备份还原并原样报给我。
红线：严禁删除或清空原 data 目录、严禁覆盖用户自定义的媒体挂载与 MEDIA_PATH_MAP、严禁新建陌生空容器、不要回显任何 token。
```

---

## 第三步：双重验证（两项都过才算升级成功）

1. **查版本**：
   ```bash
   curl -s http://127.0.0.1:8770/api/user/ping
   ```
   返回里的 `"version"` 变成 `"3.0.0"`（容器显示 `Up` 不算数）。
2. **查数据完好**：
   打开手机 App，进「收藏」或「历史」看一眼——**原来收藏的片和观看记录都在**，才算真正无损升完。
   > 如果收藏和历史突然全空了：**别慌，数据还在旧目录里**。用 `docker inspect amane-user` 看容器现在的 `/data` 挂到了哪里，改回第一步备份前查到的真实宿主机路径并 `docker compose up -d`，数据立刻恢复。

---

## 出问题怎么退回上一版

```bash
# 1. 停掉新容器（把 compose 文件路径换成你的实际文件）
docker compose down

# 2. 用第一步备份的 data 换回去（换成你的真实路径与日期）
mv /你的/真实/data目录 /你的/真实/data目录.failed-$(date +%Y%m%d)
mv /你的/真实/data目录.bak-20261209 /你的/真实/data目录

# 3. 改回旧镜像 tag（如 ghcr.io/dogmicats/amane-user:2.9.2）并重启
docker compose up -d
```

---

## 为什么手机端不能自动升级

服务端（进入 3.0.0 镜像后的 `3.0.x` 小版本）可以在 App 里点一下自动下载切换代码并重启；但鸿蒙系统不允许应用商店外自动安装，侧载工具（Hokit / 小白调试助手 / DevEco）也不对外提供自动装包接口，所以手机端每次新版仍需手动下载 `.hap` 签名安装。
