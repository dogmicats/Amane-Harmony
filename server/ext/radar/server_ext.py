#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开扩展：零配置多源演员发售雷达（Phase 3a, scope=public；不含 3b RSS/Webhook）。

核心能力：
  - 内置多源故障转移路由（JavDB 移动端接口 → JavBus 镜像自动探测 → r18.dev 详情补全）；
  - 节点健康监控与指数退避熔断（连续失败 2 次自动冷却 15m → 1h → 4h）；
  - 热更新规则清单 radar_manifest.json + 多因子合集/VR 噪音漏斗（只打标 noise_reason 不硬删）；
  - 自动与本地 amane.db 比对番号，区分 upcoming / missing_new / missing_old 与入库完成度；
  - 仅通过「想看 / 忽略 / 标为正片 / 复制番号」完成闭环，零外部依赖。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

A = None  # type: ignore[assignment]

_SYNC_LOCK = threading.Lock()
_SYNCING = False
_SYNC_STATE: dict = {
    "running": False,
    "current_actor": "",
    "done": 0,
    "total": 0,
    "fetched_total": 0,
    "failed_actors": 0,
    "last_finished_at": "",
    "last_status": "idle",      # idle | running | ok | error
    "last_message": "",
    "last_error": "",
}
_UA = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36"

DDL = [
    """CREATE TABLE IF NOT EXISTS radar_follows (
        actor_id INTEGER PRIMARY KEY,
        actor_name TEXT NOT NULL DEFAULT '',
        added_at TEXT NOT NULL DEFAULT '',
        last_sync TEXT NOT NULL DEFAULT '',
        last_status TEXT NOT NULL DEFAULT 'never',
        last_error TEXT NOT NULL DEFAULT '',
        last_fetched INTEGER NOT NULL DEFAULT 0
    );""",
    """CREATE TABLE IF NOT EXISTS actor_source_ids (
        actor_id INTEGER NOT NULL,
        provider TEXT NOT NULL,
        ext_id TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(actor_id, provider)
    );""",
    """CREATE TABLE IF NOT EXISTS radar_items (
        number TEXT PRIMARY KEY,
        actor_id INTEGER NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        release_date TEXT NOT NULL DEFAULT '',
        runtime INTEGER NOT NULL DEFAULT 0,
        noise_reason TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'new',
        cover TEXT NOT NULL DEFAULT '',
        stills_json TEXT NOT NULL DEFAULT '[]',
        palette_json TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    "CREATE INDEX IF NOT EXISTS idx_radar_items_actor ON radar_items(actor_id, release_date DESC);",
    """CREATE TABLE IF NOT EXISTS radar_provider_health (
        provider TEXT PRIMARY KEY,
        fail_count INTEGER NOT NULL DEFAULT 0,
        cooldown_until REAL NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
]


def _init_extension(conn=None) -> None:
    """平滑迁移旧库 radar_follows 新增的状态诊断列。"""
    def _mig(c):
        cols = {str(r[1]) for r in c.execute("PRAGMA table_info(radar_follows)").fetchall()}
        for col, ddl in (
            ("last_status", "ALTER TABLE radar_follows ADD COLUMN last_status TEXT NOT NULL DEFAULT 'never'"),
            ("last_error", "ALTER TABLE radar_follows ADD COLUMN last_error TEXT NOT NULL DEFAULT ''"),
            ("last_fetched", "ALTER TABLE radar_follows ADD COLUMN last_fetched INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in cols:
                c.execute(ddl)
        # 清理早期版本因正则误匹配 JavDB 导航栏写入的脏 ext_id
        c.execute(
            "DELETE FROM actor_source_ids WHERE provider='javdb' "
            "AND lower(ext_id) IN ('censored','uncensored','western','fc2','ranking','list','search','actors')"
        )
    try:
        if conn is not None:
            _mig(conn)
        else:
            with A.user_db() as c:
                _mig(c)
                c.commit()
    except Exception as exc:
        A.log(f"WARN radar init 迁移失败: {exc}")


def _manifest() -> dict:
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (
        os.path.join(os.environ.get("DATA_DIR", "/data"), "radar_manifest.json"),
        os.path.join(here, "radar_manifest.json"),
        "/app/ext/radar/radar_manifest.json",
    ):
        if os.path.isfile(p):
            try:
                return json.loads(open(p, "r", encoding="utf-8").read())
            except Exception:
                pass
    return {
        "avbase_base": "https://www.avbase.net",
        "javdb_mirrors": ["https://javdb.com"],
        "javbus_mirrors": ["https://www.javbus.com"],
        "r18dev_base": "https://r18.dev",
        "noise_prefixes": ["OFJE", "MIZD", "IDBD", "PBD", "ATFB", "JUSD", "SIVR", "DSVR", "SAVR"],
        "noise_tags": ["ベスト・総集編", "4時間以上作品", "オムニバス", "VR専用", "総集編", "ベスト"],
        "noise_title_regex": r"(BEST|総集編|ベスト|4時間|8時間|12時間|COMPLETE|BOX|\bVR\b|【VR】)",
    }


def _norm_number(num: str) -> str:
    s = re.sub(r"[^A-Za-z0-9\-]", "", str(num or "").upper()).strip("-")
    m = re.match(r"^([A-Z]{2,8})[-]?(\d{2,5})$", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return s


def _proxy_opener():
    proxy = ""
    try:
        with A.user_db() as conn:
            r = conn.execute("SELECT val FROM ai_settings WHERE key='radar_proxy'").fetchone()
            if r:
                proxy = str(r["val"] or "").strip()
    except Exception:
        pass
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


def _http_fetch(url: str, headers: dict | None = None, timeout: int = 12) -> tuple[int, str]:
    hdrs = {"User-Agent": _UA, "Accept-Language": "ja,zh-CN;q=0.9,en;q=0.8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    opener = _proxy_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as he:
        return he.code, ""
    except Exception as exc:
        return 0, str(exc)


# ---- 节点健康与指数退避 -----------------------------------------------------

def _provider_ok(provider: str) -> bool:
    try:
        with A.user_db() as conn:
            r = conn.execute("SELECT cooldown_until FROM radar_provider_health WHERE provider=?", (provider,)).fetchone()
            if r and float(r["cooldown_until"] or 0) > time.time():
                return False
    except Exception:
        pass
    return True


def _provider_mark(provider: str, ok: bool, err: str = "") -> None:
    now = time.time()
    iso = A.now_iso()
    try:
        with A.user_db() as conn:
            r = conn.execute("SELECT fail_count FROM radar_provider_health WHERE provider=?", (provider,)).fetchone()
            fails = int(r["fail_count"] or 0) if r else 0
            if ok:
                conn.execute(
                    "INSERT INTO radar_provider_health(provider, fail_count, cooldown_until, last_error, updated_at) "
                    "VALUES(?, 0, 0, '', ?) "
                    "ON CONFLICT(provider) DO UPDATE SET fail_count=0, cooldown_until=0, last_error='', updated_at=excluded.updated_at",
                    (provider, iso),
                )
            else:
                fails += 1
                cooldown = 0.0
                if fails >= 2:
                    # 15m -> 1h -> 4h
                    step = min(fails - 2, 2)
                    cooldown = now + (900, 3600, 14400)[step]
                conn.execute(
                    "INSERT INTO radar_provider_health(provider, fail_count, cooldown_until, last_error, updated_at) "
                    "VALUES(?, ?, ?, ?, ?) "
                    "ON CONFLICT(provider) DO UPDATE SET fail_count=excluded.fail_count, cooldown_until=excluded.cooldown_until, "
                    "last_error=excluded.last_error, updated_at=excluded.updated_at",
                    (provider, fails, cooldown, err[:160], iso),
                )
            conn.commit()
    except Exception:
        pass


# ---- 多因子合集/VR 噪音漏斗（只打标不硬删）----------------------------------

def detect_noise(number: str, title: str, runtime: int = 0,
                 tags: list[str] | None = None, cast_count: int = 1) -> str:
    mf = _manifest()
    norm = _norm_number(number)
    prefix = norm.split("-")[0] if "-" in norm else norm
    for p in mf.get("noise_prefixes") or []:
        pu = str(p).upper()
        if prefix == pu or norm.startswith(pu):
            return f"合集/VR厂牌前缀({pu})"
    t_set = {str(x).strip() for x in (tags or []) if x}
    for nt in mf.get("noise_tags") or []:
        if nt in t_set:
            return f"原站标签({nt})"
    rx = str(mf.get("noise_title_regex") or "")
    if rx and title:
        m = re.search(rx, title, re.IGNORECASE)
        if m:
            return f"标题合集词({m.group(0)})"
    if runtime and runtime > 180:
        return f"超长片长({runtime}分钟)"
    if cast_count >= 4 and "単体作品" not in t_set:
        return f"多人拼盘({cast_count}人)"
    return ""


# ---- 本地片库查询辅助 -------------------------------------------------------

def _actor_local_info(actor_id: int) -> tuple[str, set[str]]:
    name = ""
    owned: set[str] = set()
    try:
        with A.amane_db() as conn:
            r = conn.execute("SELECT name FROM actors WHERE id = ?", (int(actor_id),)).fetchone()
            if r:
                name = str(r["name"] or "").strip()
            if name:
                # 关联表 + 文本兜底
                try:
                    for row in conn.execute(
                        "SELECT m.number FROM metadata m JOIN metadata_actors ma ON ma.metadata_id=m.id WHERE ma.actor_id=?",
                        (int(actor_id),),
                    ).fetchall():
                        n = _norm_number(row["number"])
                        if n:
                            owned.add(n)
                except sqlite3.Error:
                    pass
                for row in conn.execute(
                    "SELECT number FROM metadata WHERE actors LIKE ?", (f"%{name}%",)
                ).fetchall():
                    n = _norm_number(row["number"])
                    if n:
                        owned.add(n)
    except Exception:
        pass
    return name, owned


def _all_local_numbers() -> set[str]:
    out: set[str] = set()
    try:
        with A.amane_db() as conn:
            for r in conn.execute("SELECT number FROM metadata WHERE number IS NOT NULL AND number != ''").fetchall():
                n = _norm_number(r["number"])
                if n:
                    out.add(n)
    except Exception:
        pass
    return out


def _actor_source_hints(actor_id: int) -> dict[str, str]:
    """直接读取 amane.db 中已刮削好的 actors.provider_ids / source_urls，避免盲搜外部站。"""
    hints: dict[str, str] = {}
    try:
        with A.amane_db() as conn:
            r = conn.execute(
                "SELECT provider_ids, source_urls FROM actors WHERE id = ?", (int(actor_id),)
            ).fetchone()
            if not r:
                return hints
            try:
                pids = json.loads(r["provider_ids"] or "{}")
                if isinstance(pids, dict):
                    if pids.get("javdb"):
                        hints["javdb_id"] = str(pids["javdb"]).strip()
                    if pids.get("fanza"):
                        hints["fanza_id"] = str(pids["fanza"]).strip()
            except Exception:
                pass
            try:
                surls = json.loads(r["source_urls"] or "{}")
                if isinstance(surls, dict):
                    if surls.get("avbase"):
                        hints["avbase_url"] = str(surls["avbase"]).strip()
                    if surls.get("javdb") and not hints.get("javdb_id"):
                        m = re.search(r"/actors/([A-Za-z0-9]+)", str(surls["javdb"]))
                        if m:
                            hints["javdb_id"] = m.group(1)
            except Exception:
                pass
    except Exception:
        pass
    return hints


def _parse_js_date(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    # e.g. "Fri Dec 25 2026 09:00:00 GMT+0900 (Japan Standard Time)"
    try:
        parts = s.split()
        if len(parts) >= 4:
            dt = datetime.strptime(" ".join(parts[:4]), "%a %b %d %Y")
            return dt.strftime("%Y-%m-%d")
    except Exception:
        pass
    return ""


# ---- 多源抓取器：AVBase / JavDB / JavBus / r18.dev --------------------------

_JAVDB_RESERVED = {"censored", "uncensored", "western", "fc2", "ranking", "list", "search", "actors", "makers", "series"}


def _fetch_avbase_actor(actor_id: int, actor_name: str, local_nums: set[str], hints: dict[str, str], max_pages: int = 10) -> tuple[list[dict], str]:
    """首选源：avbase.net 演员页 __NEXT_DATA__ 结构化 JSON（支持增量 1 页与全量多页）。"""
    if not _provider_ok("avbase"):
        return [], "AVBase 处于失败冷却期"
    mf = _manifest()
    base = str(mf.get("avbase_base") or "https://www.avbase.net").rstrip("/")
    urls = []
    if hints.get("avbase_url"):
        urls.append(hints["avbase_url"].split("?")[0].rstrip("/"))
    by_name = f"{base}/talents/{urllib.parse.quote(actor_name)}"
    if by_name not in urls:
        urls.append(by_name)

    last_err = ""
    max_pages = max(1, min(int(max_pages), 10))
    for base_u in urls:
        items: list[dict] = []
        seen: set[str] = set()
        total_reported = 0
        for page in range(1, max_pages + 1):
            u = base_u if page == 1 else f"{base_u}?page={page}"
            if page > 1:
                est_pages = min(max_pages, max(page, (total_reported + 29) // 30)) if total_reported > 0 else max_pages
                _SYNC_STATE["last_message"] = f"正在深度扫描「{actor_name}」完整履历（第 {page}/{est_pages} 页）…"
            code, html = _http_fetch(u, timeout=15)
            if code != 200 or not html:
                if page == 1:
                    last_err = f"AVBase 请求失败(HTTP {code or '超时'})"
                break
            m_next = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
            if not m_next:
                if page == 1:
                    last_err = "AVBase 页面结构变化（无 __NEXT_DATA__）"
                break
            try:
                nd = json.loads(m_next.group(1))
                pp = (nd.get("props") or {}).get("pageProps") or {}
                works = pp.get("works") or []
                if page == 1:
                    total_reported = int(pp.get("total") or 0)
            except Exception as exc:
                if page == 1:
                    last_err = f"AVBase JSON 解析失败({str(exc)[:60]})"
                break
            if not works:
                break
            page_new = 0
            for w in works:
                if not isinstance(w, dict):
                    continue
                num = _norm_number(w.get("work_id") or "")
                if not num or num in seen:
                    continue
                seen.add(num)
                page_new += 1
                prods = [p for p in (w.get("products") or []) if isinstance(p, dict)]
                p0 = prods[0] if prods else {}
                rdate = _parse_js_date(w.get("min_date") or p0.get("date") or "")
                title = str(w.get("title") or p0.get("title") or "").strip()
                cover = str(p0.get("image_url") or p0.get("thumbnail_url") or "").strip()
                stills: list[str] = []
                for s in (p0.get("sample_image_urls") or [])[:8]:
                    if isinstance(s, dict):
                        su = str(s.get("l") or s.get("s") or "").strip()
                        if su:
                            stills.append(su)
                    elif isinstance(s, str) and s:
                        stills.append(s)
                runtime = 0
                iteminfo = p0.get("iteminfo") or {}
                if isinstance(iteminfo, dict) and iteminfo.get("volume"):
                    m_vol = re.search(r"\d+", str(iteminfo.get("volume")))
                    if m_vol:
                        runtime = int(m_vol.group(0))
                tags = [str(g.get("name") or "") for g in (w.get("genres") or []) if isinstance(g, dict) and g.get("name")]
                casts = w.get("casts") or []
                cast_cnt = len(casts) if isinstance(casts, list) and len(casts) > 0 else 1
                items.append({
                    "number": num, "title": title, "release_date": rdate,
                    "cover": cover, "stills": stills, "runtime": runtime,
                    "tags": tags, "cast_count": cast_cnt, "source": "avbase",
                })
            # 本页全部重复或已达官网标注总数，提前结束分页
            if page_new == 0 or (total_reported > 0 and page * 30 >= total_reported):
                break
        if items:
            _provider_mark("avbase", True)
            return items, ""
        if not last_err:
            last_err = "AVBase 未收录该演员作品"
    err_msg = last_err or "AVBase 不可达"
    _provider_mark("avbase", False, err_msg)
    return [], err_msg


def _fetch_javdb_actor(actor_id: int, actor_name: str, local_nums: set[str], hints: dict[str, str], max_pages: int = 4) -> tuple[list[dict], str]:
    if not _provider_ok("javdb"):
        return [], "JavDB 处于失败冷却期"
    mf = _manifest()
    mirrors = mf.get("javdb_mirrors") or ["https://javdb.com"]
    ext_id = hints.get("javdb_id", "")
    last_err = ""
    if not ext_id:
        try:
            with A.user_db() as conn:
                r = conn.execute(
                    "SELECT ext_id FROM actor_source_ids WHERE actor_id=? AND provider='javdb'", (actor_id,)
                ).fetchone()
                if r:
                    cand = str(r["ext_id"] or "").strip()
                    if cand and cand.lower() not in _JAVDB_RESERVED:
                        ext_id = cand
        except Exception:
            pass

    for base in mirrors:
        base = base.rstrip("/")
        if not ext_id:
            code, html = _http_fetch(f"{base}/search?q={urllib.parse.quote(actor_name)}&f=actor")
            if code != 200 or not html:
                last_err = f"JavDB 搜索失败(HTTP {code or '超时'})"
                continue
            if "登入 | JavDB" in html or 'action="/users/sign_in"' in html:
                last_err = "JavDB 搜索触发登录限制（但已关联 ID 的演员可直连）"
                continue
            # 仅从演员搜索结果卡片提取，跳过导航栏 /actors/censored 等保留路径
            found_id = ""
            for cand in re.findall(r'href="/actors/([A-Za-z0-9]+)"', html):
                if cand.lower() not in _JAVDB_RESERVED:
                    found_id = cand
                    break
            if found_id:
                ext_id = found_id
                try:
                    with A.user_db() as conn:
                        conn.execute(
                            "INSERT INTO actor_source_ids(actor_id, provider, ext_id, updated_at) VALUES(?,?,?,?) "
                            "ON CONFLICT(actor_id, provider) DO UPDATE SET ext_id=excluded.ext_id, updated_at=excluded.updated_at",
                            (actor_id, "javdb", ext_id, A.now_iso()),
                        )
                        conn.commit()
                except Exception:
                    pass
            else:
                last_err = "JavDB 未检索到该演员"
        if not ext_id:
            continue
        # 注意：不能带 ?t=d 参数，JavDB 对带筛选参数的演员页会强制重定向到 /login；支持多页抓取
        items: list[dict] = []
        seen_jdb: set[str] = set()
        for page in range(1, max(1, min(int(max_pages), 4)) + 1):
            pu = f"{base}/actors/{ext_id}" if page == 1 else f"{base}/actors/{ext_id}?page={page}"
            code, html = _http_fetch(pu)
            if code != 200 or not html:
                if page == 1:
                    last_err = f"JavDB 演员页异常(HTTP {code or '超时'})"
                break
            if "登入 | JavDB" in html or "movie-list" not in html:
                if page == 1:
                    last_err = "JavDB 演员页触发登录限制或无作品列表"
                break
            blocks = re.split(r'<div class="item">', html)[1:45]
            if not blocks:
                break
            page_new = 0
            for blk in blocks:
                m_num = re.search(r'<strong>([^<]+)</strong>', blk)
                if not m_num:
                    continue
                num = _norm_number(m_num.group(1))
                if not num or num in seen_jdb:
                    continue
                seen_jdb.add(num)
                page_new += 1
                m_title = re.search(r'title="([^"]+)"', blk)
                title = (m_title.group(1) if m_title else "").strip()
                m_date = re.search(r'(\d{4}-\d{2}-\d{2})', blk)
                rdate = m_date.group(1) if m_date else ""
                m_img = re.search(r'<img[^>]+src="([^"]+)"', blk)
                cover = m_img.group(1) if m_img else ""
                items.append({
                    "number": num, "title": title, "release_date": rdate,
                    "cover": cover, "runtime": 0, "tags": [], "cast_count": 1, "source": "javdb",
                })
            if page_new == 0:
                break
        if items:
            _provider_mark("javdb", True)
            return items, ""
    err_msg = last_err or "JavDB 节点均不可达"
    _provider_mark("javdb", False, err_msg)
    return [], err_msg


def _fetch_javbus_actor(actor_id: int, actor_name: str, local_nums: set[str]) -> tuple[list[dict], str]:
    if not _provider_ok("javbus"):
        return [], "JavBus 处于失败冷却期"
    mf = _manifest()
    mirrors = mf.get("javbus_mirrors") or ["https://www.javbus.com"]
    ext_id = ""
    last_err = ""
    try:
        with A.user_db() as conn:
            r = conn.execute(
                "SELECT ext_id FROM actor_source_ids WHERE actor_id=? AND provider='javbus'", (actor_id,)
            ).fetchone()
            if r:
                ext_id = str(r["ext_id"])
    except Exception:
        pass

    for base in mirrors:
        base = base.rstrip("/")
        if not ext_id:
            code, html = _http_fetch(f"{base}/searchstar/{urllib.parse.quote(actor_name)}")
            if code != 200 or not html:
                last_err = f"JavBus 搜索失败(HTTP {code or '超时'})"
                continue
            if "driver-verify" in html or "Age Verification" in html:
                last_err = "JavBus 触发 18+ 年龄确认页"
                continue
            m = re.search(r'href="[^"]*/star/([A-Za-z0-9]+)"', html)
            if m:
                ext_id = m.group(1)
                try:
                    with A.user_db() as conn:
                        conn.execute(
                            "INSERT INTO actor_source_ids(actor_id, provider, ext_id, updated_at) VALUES(?,?,?,?) "
                            "ON CONFLICT(actor_id, provider) DO UPDATE SET ext_id=excluded.ext_id, updated_at=excluded.updated_at",
                            (actor_id, "javbus", ext_id, A.now_iso()),
                        )
                        conn.commit()
                except Exception:
                    pass
            else:
                last_err = "JavBus 未匹配到该演员或触发验证"
        if not ext_id:
            continue
        code, html = _http_fetch(f"{base}/star/{ext_id}")
        if code != 200 or "movie-box" not in html:
            last_err = f"JavBus 演员页异常(HTTP {code or '超时'})"
            continue
        items: list[dict] = []
        blocks = re.split(r'class="movie-box"', html)[1:45]
        for blk in blocks:
            dates = re.findall(r'<date>([^<]+)</date>', blk)
            if not dates:
                continue
            num = _norm_number(dates[0])
            rdate = dates[1].strip() if len(dates) > 1 else ""
            m_title = re.search(r'title="([^"]+)"', blk)
            title = (m_title.group(1) if m_title else "").strip()
            m_img = re.search(r'<img[^>]+src="([^"]+)"', blk)
            cover = m_img.group(1) if m_img else ""
            if cover.startswith("/"):
                cover = base + cover
            if num:
                items.append({
                    "number": num, "title": title, "release_date": rdate,
                    "cover": cover, "runtime": 0, "tags": [], "cast_count": 1, "source": "javbus",
                })
        if items:
            _provider_mark("javbus", True)
            return items, ""
    err_msg = last_err or "JavBus 镜像均不可达"
    _provider_mark("javbus", False, err_msg)
    return [], err_msg


def _enrich_r18dev(item: dict) -> None:
    """用 r18.dev 补全精确 runtime、DMM 原生合集标签与 sample 剧照。"""
    if not _provider_ok("r18dev"):
        return
    base = str(_manifest().get("r18dev_base") or "https://r18.dev").rstrip("/")
    num = _norm_number(item.get("number") or "")
    if not num:
        return
    code, body = _http_fetch(f"{base}/videos/vod/movies/detail/-/dvd_id={urllib.parse.quote(num)}/json", timeout=8)
    if code != 200 or not body.startswith("{"):
        return
    try:
        data = json.loads(body)
        if data.get("runtime_mins"):
            item["runtime"] = int(data["runtime_mins"])
        if data.get("release_date") and not item.get("release_date"):
            item["release_date"] = str(data["release_date"])[:10]
        if data.get("title_ja") and not item.get("title"):
            item["title"] = str(data["title_ja"])
        if data.get("jacket_full_url") and not item.get("cover"):
            item["cover"] = str(data["jacket_full_url"])
        cats = [str(c.get("name_ja") or c.get("name_en") or "") for c in (data.get("categories") or []) if isinstance(c, dict)]
        if cats:
            item["tags"] = cats
        acts = data.get("actresses") or []
        if isinstance(acts, list) and len(acts) > 0:
            item["cast_count"] = len(acts)
        gal = [str(g.get("image_full") or g.get("image_thumb") or "") for g in (data.get("gallery") or []) if isinstance(g, dict)]
        gal = [u for u in gal if u][:8]
        if gal:
            item["stills"] = gal
        _provider_mark("r18dev", True)
    except Exception:
        pass


def sync_actor(actor_id: int, mode: str = "incremental") -> dict:
    name, local_nums = _actor_local_info(actor_id)
    if not name:
        return {"ok": False, "actor_id": actor_id, "error": "本地演员不存在"}
    now = A.now_iso()
    existing_cnt = 0
    with A.user_db() as conn:
        existing_cnt = int(conn.execute("SELECT COUNT(*) FROM radar_items WHERE actor_id=?", (actor_id,)).fetchone()[0] or 0)
        conn.execute("UPDATE radar_follows SET last_status='syncing', last_error='' WHERE actor_id=?", (actor_id,))
        conn.commit()

    # 增量模式：已建档过的演员默认只扫第 1 页（最新 30 部）检查新作；首次建档或显式 full 才全量翻页
    is_full = (mode == "full") or (existing_cnt < 15)
    av_pages = 10 if is_full else 1
    jdb_pages = 4 if is_full else 1

    hints = _actor_source_hints(actor_id)
    items, err1 = _fetch_avbase_actor(actor_id, name, local_nums, hints, max_pages=av_pages)
    err2 = ""
    err3 = ""
    if not items:
        items, err2 = _fetch_javdb_actor(actor_id, name, local_nums, hints, max_pages=jdb_pages)
    if not items:
        items, err3 = _fetch_javbus_actor(actor_id, name, local_nums)

    if not items:
        err_msg = " / ".join(x for x in (err1, err2, err3) if x) or "所有外部数据源均不可达"
        with A.user_db() as conn:
            conn.execute(
                "UPDATE radar_follows SET actor_name=?, last_sync=?, last_status='error', last_error=?, last_fetched=0 WHERE actor_id=?",
                (name, now, err_msg[:200], actor_id),
            )
            conn.commit()
        return {"ok": False, "actor_id": actor_id, "actor_name": name, "fetched": 0, "error": err_msg}

    saved = 0
    with A.user_db() as conn:
        for idx, it in enumerate(items):
            if idx < 8 and it["number"] not in local_nums and not it.get("stills"):
                _enrich_r18dev(it)
            prev = conn.execute("SELECT state, noise_reason FROM radar_items WHERE number=?", (it["number"],)).fetchone()
            prev_state = str(prev["state"]) if prev else "new"
            if prev_state == "legit":
                noise = ""
            else:
                noise = detect_noise(
                    it["number"], it.get("title", ""), int(it.get("runtime") or 0),
                    it.get("tags") or [], int(it.get("cast_count") or 1),
                )
            stills_js = json.dumps(it.get("stills") or [], ensure_ascii=False)
            conn.execute(
                "INSERT INTO radar_items(number, actor_id, title, release_date, runtime, noise_reason, state, cover, stills_json, source, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(number) DO UPDATE SET title=CASE WHEN excluded.title!='' THEN excluded.title ELSE title END, "
                "release_date=CASE WHEN excluded.release_date!='' THEN excluded.release_date ELSE release_date END, "
                "runtime=CASE WHEN excluded.runtime>0 THEN excluded.runtime ELSE runtime END, "
                "noise_reason=CASE WHEN state='legit' THEN '' ELSE excluded.noise_reason END, "
                "cover=CASE WHEN excluded.cover!='' THEN excluded.cover ELSE cover END, "
                "stills_json=CASE WHEN excluded.stills_json!='[]' THEN excluded.stills_json ELSE stills_json END, "
                "source=excluded.source, updated_at=excluded.updated_at",
                (it["number"], actor_id, it.get("title", ""), it.get("release_date", ""),
                 int(it.get("runtime") or 0), noise, prev_state, it.get("cover", ""),
                 stills_js, it.get("source", ""), now),
            )
            saved += 1
        conn.execute(
            "UPDATE radar_follows SET actor_name=?, last_sync=?, last_status='ok', last_error='', last_fetched=? WHERE actor_id=?",
            (name, now, saved, actor_id),
        )
        conn.commit()
    return {"ok": True, "actor_id": actor_id, "actor_name": name, "fetched": saved, "error": ""}


def _sync_batch_bg(target_actor_id: int = 0, mode: str = "incremental") -> None:
    global _SYNCING
    with _SYNC_LOCK:
        if _SYNCING:
            return
        _SYNCING = True
    try:
        if target_actor_id > 0:
            aids = [target_actor_id]
        else:
            with A.user_db() as conn:
                aids = [int(r["actor_id"]) for r in conn.execute("SELECT actor_id FROM radar_follows ORDER BY added_at DESC").fetchall()]
        mode_lbl = "全量深扫" if mode == "full" else "增量更新"
        _SYNC_STATE.update({
            "running": True, "current_actor": "", "done": 0, "total": len(aids),
            "fetched_total": 0, "failed_actors": 0, "last_status": "running",
            "last_message": f"正在{mode_lbl} {len(aids)} 位关注演员…", "last_error": "",
        })
        last_err = ""
        fetched_sum = 0
        failed_n = 0
        for i, aid in enumerate(aids):
            aname, _ = _actor_local_info(aid)
            _SYNC_STATE["current_actor"] = aname or f"#{aid}"
            _SYNC_STATE["last_message"] = f"正在{mode_lbl}第 {i + 1}/{len(aids)} 位（{_SYNC_STATE['current_actor']}）…"
            res = sync_actor(aid, mode=mode)
            _SYNC_STATE["done"] = i + 1
            if res.get("ok"):
                fetched_sum += int(res.get("fetched") or 0)
            else:
                failed_n += 1
                last_err = str(res.get("error") or "同步失败")
            _SYNC_STATE["fetched_total"] = fetched_sum
            _SYNC_STATE["failed_actors"] = failed_n
            if i + 1 < len(aids):
                time.sleep(1.2)
        fin = A.now_iso()
        if len(aids) == 0:
            st, msg, err = "idle", "暂无关注演员", ""
        elif failed_n == len(aids):
            st = "error"
            msg = f"同步失败：{last_err}"
            err = last_err
        elif failed_n > 0:
            st = "ok"
            msg = f"{mode_lbl}部分完成：成功 {len(aids) - failed_n}/{len(aids)} 位（失败：{last_err}）"
            err = last_err
        else:
            st = "ok"
            msg = f"{mode_lbl}完成：已核对 {len(aids)} 位演员共 {fetched_sum} 条记录"
            err = ""
        _SYNC_STATE.update({
            "running": False, "current_actor": "", "last_finished_at": fin,
            "last_status": st, "last_message": msg, "last_error": err,
        })
    finally:
        with _SYNC_LOCK:
            _SYNCING = False
            _SYNC_STATE["running"] = False


# ---- HTTP 路由（Phase 3a 零外部依赖闭环）------------------------------------

def route_radar_list(handler, query, *_):
    tab = (query.get("tab") or ["all"])[0].strip()
    try:
        filter_aid = int((query.get("actor_id") or ["0"])[0])
    except ValueError:
        filter_aid = 0
    local_nums = _all_local_numbers()
    today_s = date.today().isoformat()
    cutoff_new = (date.today() - timedelta(days=180)).isoformat()

    with A.user_db() as conn:
        follows_raw = [dict(r) for r in conn.execute("SELECT * FROM radar_follows ORDER BY added_at DESC").fetchall()]
        # 统计全量关注演员进度（绝不受当前 filter_aid 影响，修复非高亮演员标签显示 0/0！）
        all_stat_rows = conn.execute(
            "SELECT number, actor_id, noise_reason, state FROM radar_items"
        ).fetchall()
        if filter_aid > 0:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM radar_items WHERE actor_id=? ORDER BY release_date DESC, number DESC", (filter_aid,)
            ).fetchall()]
        else:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM radar_items ORDER BY release_date DESC, number DESC LIMIT 800"
            ).fetchall()]
        health = [dict(r) for r in conn.execute("SELECT * FROM radar_provider_health").fetchall()]

    # 全量演员进度统计（跨所有已关注演员，不受切换筛选影响）
    by_actor_total: dict[int, int] = {}
    by_actor_owned: dict[int, int] = {}
    actor_names: dict[int, str] = {}
    for f in follows_raw:
        aid = int(f["actor_id"])
        actor_names[aid] = str(f.get("actor_name") or "")
        by_actor_total[aid] = 0
        by_actor_owned[aid] = 0

    for sr in all_stat_rows:
        aid = int(sr["actor_id"])
        if aid not in by_actor_total:
            continue
        noise_s = str(sr["noise_reason"] or "")
        st_s = str(sr["state"] or "new")
        if (noise_s and st_s != "legit") or st_s == "ignored":
            continue
        by_actor_total[aid] += 1
        if _norm_number(sr["number"]) in local_nums:
            by_actor_owned[aid] += 1

    clean_items: list[dict] = []
    noise_items: list[dict] = []
    tab_counts = {"all": 0, "upcoming": 0, "missing_new": 0, "missing_old": 0, "wanted": 0}
    for r in rows:
        num = _norm_number(r["number"])
        aid = int(r["actor_id"])
        owned = num in local_nums
        noise = str(r.get("noise_reason") or "")
        st = str(r.get("state") or "new")
        rdate = str(r.get("release_date") or "")
        bucket = "owned"
        if not owned:
            if rdate and rdate > today_s:
                bucket = "upcoming"
            elif rdate and rdate >= cutoff_new:
                bucket = "missing_new"
            else:
                bucket = "missing_old"
        try:
            stills = json.loads(r.get("stills_json") or "[]")
        except Exception:
            stills = []
        item_out = {
            "number": num,
            "actor_id": aid,
            "actor_name": actor_names.get(aid, ""),
            "title": str(r.get("title") or ""),
            "release_date": rdate,
            "runtime": int(r.get("runtime") or 0),
            "noise_reason": noise,
            "state": st,
            "owned": owned,
            "bucket": bucket,
            "cover": str(r.get("cover") or ""),
            "stills": stills,
            "source": str(r.get("source") or ""),
        }
        if noise and st != "legit":
            noise_items.append(item_out)
            continue
        if st != "ignored":
            if st == "wanted":
                tab_counts["wanted"] += 1
            if not owned:
                tab_counts["all"] += 1
                if bucket in tab_counts:
                    tab_counts[bucket] += 1
        if st == "ignored" and tab != "ignored":
            continue
        if tab == "wanted" and st != "wanted":
            continue
        if tab in ("upcoming", "missing_new", "missing_old") and bucket != tab:
            continue
        if tab == "all" and owned:
            continue
        clean_items.append(item_out)

    follows_out = []
    for f in follows_raw:
        aid = int(f["actor_id"])
        ow = by_actor_owned.get(aid, 0)
        tot = by_actor_total.get(aid, 0)
        follows_out.append({
            "actor_id": aid,
            "actor_name": str(f.get("actor_name") or ""),
            "added_at": str(f.get("added_at") or ""),
            "last_sync": str(f.get("last_sync") or ""),
            "last_status": str(f.get("last_status") or "never"),
            "last_error": str(f.get("last_error") or ""),
            "last_fetched": int(f.get("last_fetched") or 0),
            "owned_count": ow,
            "total_count": tot,
            "missing_count": max(0, tot - ow),
        })

    # 手动重试时清理已过期或返回健康状态
    now_ts = time.time()
    prov_out = []
    for h in health:
        cd = float(h.get("cooldown_until") or 0)
        prov_out.append({
            "provider": str(h.get("provider") or ""),
            "fail_count": int(h.get("fail_count") or 0),
            "in_cooldown": cd > now_ts,
            "cooldown_mins": max(0, int((cd - now_ts) / 60)) if cd > now_ts else 0,
            "last_error": str(h.get("last_error") or ""),
        })

    return handler._json({
        "ok": True,
        "syncing": _SYNCING,
        "sync_state": dict(_SYNC_STATE),
        "follows": follows_out,
        "tab_counts": tab_counts,
        "items": clean_items,
        "noise_items": noise_items[:80],
        "noise_count": len(noise_items),
        "providers": prov_out,
    })


def route_radar_follow(handler, query, *_):
    body = handler._body()
    try:
        aid = int(body.get("actor_id") or 0)
    except (TypeError, ValueError):
        return handler._error(422, "actor_id 必填")
    if aid <= 0:
        return handler._error(422, "actor_id 无效")
    follow = bool(body.get("follow", True))
    name, _ = _actor_local_info(aid)
    with A.user_db() as conn:
        if follow:
            conn.execute(
                "INSERT INTO radar_follows(actor_id, actor_name, added_at, last_sync) VALUES(?,?,?,'') "
                "ON CONFLICT(actor_id) DO UPDATE SET actor_name=excluded.actor_name",
                (aid, name, A.now_iso()),
            )
        else:
            conn.execute("DELETE FROM radar_follows WHERE actor_id=?", (aid,))
        conn.commit()
    if follow:
        threading.Thread(target=_sync_batch_bg, args=(aid,), daemon=True, name=f"radar-{aid}").start()
    return handler._json({"ok": True, "actor_id": aid, "following": follow, "actor_name": name})


def route_radar_sync(handler, query, *_):
    body = handler._body()
    aid = int(body.get("actor_id") or 0)
    mode = str(body.get("mode") or "incremental").strip().lower()
    if mode not in ("incremental", "full"):
        mode = "incremental"
    try:
        with A.user_db() as conn:
            conn.execute("UPDATE radar_provider_health SET cooldown_until=0, fail_count=0, last_error=''")
            conn.commit()
    except Exception:
        pass
    threading.Thread(target=_sync_batch_bg, args=(aid, mode), daemon=True, name="radar-sync").start()
    return handler._json({"ok": True, "syncing": True, "actor_id": aid, "mode": mode})


def route_radar_state(handler, query, *_):
    body = handler._body()
    num = _norm_number(body.get("number") or "")
    st = str(body.get("state") or "").strip().lower()
    if not num or st not in ("wanted", "ignored", "legit", "new"):
        return handler._error(422, "参数无效")
    with A.user_db() as conn:
        if st == "legit":
            conn.execute(
                "UPDATE radar_items SET state='legit', noise_reason='', updated_at=? WHERE number=?",
                (A.now_iso(), num),
            )
        else:
            conn.execute(
                "UPDATE radar_items SET state=?, updated_at=? WHERE number=?",
                (st, A.now_iso(), num),
            )
        conn.commit()
    return handler._json({"ok": True, "number": num, "state": st})


def route_radar_actor(handler, query, aid_s):
    aid = int(aid_s)
    local_nums = _all_local_numbers()
    with A.user_db() as conn:
        f = conn.execute("SELECT * FROM radar_follows WHERE actor_id=?", (aid,)).fetchone()
        rows = conn.execute("SELECT number, noise_reason, state FROM radar_items WHERE actor_id=?", (aid,)).fetchall()
    total = owned = missing = 0
    for r in rows:
        if r["noise_reason"] and r["state"] != "legit":
            continue
        if r["state"] == "ignored":
            continue
        total += 1
        if _norm_number(r["number"]) in local_nums:
            owned += 1
        else:
            missing += 1
    return handler._json({
        "ok": True,
        "actor_id": aid,
        "following": f is not None,
        "last_sync": str(f["last_sync"]) if f else "",
        "owned_count": owned,
        "total_count": total,
        "missing_count": missing,
    })


def install(api) -> None:
    global A
    A = api
    for sql in DDL:
        api.add_ddl(sql)
    api.add_init(_init_extension)
    api.route("GET", r"/api/user/radar/actor/(\d+)")(route_radar_actor)
    api.route("GET", r"/api/user/radar")(route_radar_list)
    api.route("POST", r"/api/user/radar/follow")(route_radar_follow)
    api.route("POST", r"/api/user/radar/sync")(route_radar_sync)
    api.route("POST", r"/api/user/radar/state")(route_radar_state)
