#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开扩展：字幕剧情拆解、故事模式与受控桥段词库（Phase 2a, scope=public）。

核心职责（严格遵守 3.0 媒资边界红线）：
  1. 剧情拆解 / 章节时间戳 / 高张力台词只以「字幕」为唯一时间轴依据，绝不用官方剧照冒充时间点；
  2. 三级字幕文本获取：本地/缓存字幕 → ffmpeg 提取内封字幕 → 复用在站字幕搜索（score>=75 存为 analysis_only）→ 可选 ASR；
  3. 压缩行号制喂给 OpenAI 兼容 LLM，单次请求产出摘要、3-4 个受控桥段标签、5-8 个章节与 quote_line；
  4. 七道硬性预算熔断（日上限 / thinking=disabled+max_tokens=2048 / 3连错断路器 / 内容哈希幂等+最多重试1次 /
     长度拦截+无字幕0消耗 / 并发锁死为1+重启置interrupted / 用量账本+一键暂停+估算预热）；
  5. 章节缩略图围绕 quote_ms ±1.5s 用 ffmpeg 抽 3 帧择优，保证画面人物表情与台词对齐。

不 import server.py：宿主能力通过 install(api) 注入。
"""
from __future__ import annotations

import base64
import hashlib
import html as _html
import io
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

A = None  # type: ignore[assignment]

PROMPT_VER = "v1"
SUB_EXTS = (".srt", ".ass", ".ssa", ".vtt")
_LOCK = threading.Lock()
_ANALYZE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="plot-llm")
_INFLIGHT: set[int] = set()
_CONSEC_ERRORS = 0
_BACKFILL_STOP = threading.Event()
_BACKFILL_RUNNING = False
_WARM_WAKE = threading.Event()
_WARM_DAEMON_STARTED = False
_AUTO_WARM_SUPPRESS_UNTIL = 0.0
_BACKFILL_LIVE: dict = {
    "current_mid": 0,
    "current_number": "",
    "current_stage": "",
    "last_status": "",
    "last_error": "",
    "recent_log": [],
}


def _bf_stage(mid: int, stage: str) -> None:
    if _BACKFILL_RUNNING and int(_BACKFILL_LIVE.get("current_mid") or 0) == int(mid):
        _BACKFILL_LIVE["current_stage"] = stage

import core.llm_ledger as _LEDGER

DEFAULT_AI_SETTINGS: dict[str, str] = {
    "llm_base_url": "",
    "llm_api_key": "",
    "llm_model": "deepseek-chat",
    "llm_price_in": f"{_LEDGER.DEFAULT_PRICE_IN_CNY:.2f}",          # 人民币 元 / 1M input tokens
    "llm_price_out": f"{_LEDGER.DEFAULT_PRICE_OUT_CNY:.2f}",        # 人民币 元 / 1M output tokens
    "daily_max_films": "20",
    "daily_max_tokens": "200000",
    "warm_mode": "on_demand",       # on_demand | new_only | backfill
    "backfill_offpeak_only": "0",   # 0=全时执行 | 1=仅闲时（5折）执行后台回填
    "paused": "0",
    "pause_reason": "",
    "asr_base_url": "",
    "asr_api_key": "",
    "asr_model": "whisper-1",
    "ml_endpoint": "",              # Phase 4 可选外部视觉向量服务
    "radar_proxy": "",              # Phase 3a 可选网络代理
}

DDL = [
    """CREATE TABLE IF NOT EXISTS media_chapters (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        metadata_id INTEGER NOT NULL,
        idx INTEGER NOT NULL,
        start_ms INTEGER NOT NULL,
        end_ms INTEGER NOT NULL,
        kind TEXT NOT NULL DEFAULT 'plot',
        title TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        quote_line INTEGER NOT NULL DEFAULT 0,
        quote_ms INTEGER NOT NULL DEFAULT 0,
        quote_text TEXT NOT NULL DEFAULT '',
        spoiler INTEGER NOT NULL DEFAULT 0,
        thumb_ms INTEGER NOT NULL DEFAULT 0,
        UNIQUE(metadata_id, idx)
    );""",
    "CREATE INDEX IF NOT EXISTS idx_media_chapters_mid ON media_chapters(metadata_id, idx);",
    """CREATE TABLE IF NOT EXISTS media_plot_meta (
        metadata_id INTEGER PRIMARY KEY,
        summary TEXT NOT NULL DEFAULT '',
        subtitle_sha256 TEXT NOT NULL DEFAULT '',
        prompt_ver TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        fail_count INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT '',
        error TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS plot_tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        category TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'seed',
        count INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT 'seed',
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS plot_tag_aliases (
        alias TEXT PRIMARY KEY,
        canonical TEXT NOT NULL
    );""",
    """CREATE TABLE IF NOT EXISTS media_plot_tags (
        metadata_id INTEGER NOT NULL,
        tag_id INTEGER NOT NULL,
        PRIMARY KEY(metadata_id, tag_id)
    );""",
    "CREATE INDEX IF NOT EXISTS idx_mpt_tag ON media_plot_tags(tag_id, metadata_id);",
    """CREATE TABLE IF NOT EXISTS llm_usage_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        metadata_id INTEGER NOT NULL DEFAULT 0,
        provider TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        tok_in INTEGER NOT NULL DEFAULT 0,
        tok_out INTEGER NOT NULL DEFAULT 0,
        cost REAL NOT NULL DEFAULT 0.0,
        status TEXT NOT NULL DEFAULT 'ok',
        error TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );""",
    "CREATE INDEX IF NOT EXISTS idx_llm_usage_at ON llm_usage_log(created_at);",
    """CREATE TABLE IF NOT EXISTS ai_settings (
        key TEXT PRIMARY KEY,
        val TEXT NOT NULL
    );""",
    """CREATE TABLE IF NOT EXISTS chapters_backfill_state (
        id INTEGER PRIMARY KEY CHECK(id = 1),
        status TEXT NOT NULL DEFAULT 'idle',
        total INTEGER NOT NULL DEFAULT 0,
        done INTEGER NOT NULL DEFAULT 0,
        skipped INTEGER NOT NULL DEFAULT 0,
        failed INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS story_scripts (
        metadata_id INTEGER PRIMARY KEY,
        style TEXT NOT NULL DEFAULT 'light_novel',
        pages_json TEXT NOT NULL DEFAULT '[]',
        prompt_ver TEXT NOT NULL DEFAULT 'v1',
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS story_scripts_v2 (
        metadata_id INTEGER NOT NULL,
        style TEXT NOT NULL DEFAULT 'light_novel',
        story_title TEXT NOT NULL DEFAULT '',
        pages_json TEXT NOT NULL DEFAULT '[]',
        prompt_ver TEXT NOT NULL DEFAULT 'v2',
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (metadata_id, style)
    );""",
    """CREATE TABLE IF NOT EXISTS ai_llm_profiles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL,
        api_key TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        price_in REAL NOT NULL DEFAULT 2.0,
        price_out REAL NOT NULL DEFAULT 3.0,
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
]


def _data_dir() -> str:
    return os.environ.get("DATA_DIR", "/data")


def _thumb_dir() -> str:
    d = os.path.join(_data_dir(), "chapter_thumbs")
    os.makedirs(d, exist_ok=True)
    return d


def _analysis_sub_dir() -> str:
    d = os.path.join(_data_dir(), "chapter_subs")
    os.makedirs(d, exist_ok=True)
    return d


def _ffmpeg_bin() -> str:
    for p in (shutil.which("ffmpeg"), "/usr/bin/ffmpeg", "/data/bin/ffmpeg"):
        if p and os.path.isfile(p):
            return p
    return ""


def _map_media_path(apath: str) -> str:
    raw = str(apath or "").strip().replace("\\", "/")
    if not raw:
        return ""
    if os.path.isfile(raw):
        return raw
    mp = os.environ.get("MEDIA_PATH_MAP", "/media2=/media2,/media=/media")
    for pair in mp.split(","):
        if "=" not in pair:
            continue
        src, dst = pair.split("=", 1)
        src = src.rstrip("/")
        dst = dst.rstrip("/")
        if src and raw.startswith(src + "/"):
            cand = dst + raw[len(src):]
            if os.path.isfile(cand):
                return cand
    return raw


# ---- 设置存取（永不回显完整明文密钥）----------------------------------------

def get_ai_settings() -> dict[str, str]:
    out = dict(DEFAULT_AI_SETTINGS)
    try:
        with A.user_db() as conn:
            for r in conn.execute("SELECT key, val FROM ai_settings").fetchall():
                out[str(r["key"])] = str(r["val"])
    except Exception:
        pass
    return out


def set_ai_setting(key: str, val: str) -> None:
    with A.user_db() as conn:
        conn.execute(
            "INSERT INTO ai_settings(key, val) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET val=excluded.val",
            (str(key), str(val)),
        )
        conn.commit()


def _mask_key(k: str) -> str:
    k = (k or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "****"
    return f"{k[:4]}...{k[-4:]}"


def _auto_profile_name(base_url: str, model: str) -> str:
    b = (base_url or "").lower()
    if "deepseek.com" in b:
        prov = "DeepSeek"
    elif "openai.com" in b:
        prov = "OpenAI"
    elif "dashscope.aliyuncs.com" in b:
        prov = "通义千问"
    elif "siliconflow" in b:
        prov = "硅基流动"
    elif "bigmodel.cn" in b:
        prov = "智谱 GLM"
    elif "moonshot.cn" in b:
        prov = "Moonshot"
    elif "openrouter.ai" in b:
        prov = "OpenRouter"
    elif "generativelanguage.googleapis.com" in b:
        prov = "Gemini"
    elif "volces.com" in b:
        prov = "火山方舟"
    else:
        host = re.sub(r"^https?://", "", base_url or "").split("/")[0].split(":")[0]
        prov = host[:24] or "自定义 API"
    m = (model or "").strip().split("/")[-1][:24]
    return f"{prov} · {m}" if m else prov


def _list_llm_profiles(cfg: dict[str, str] | None = None) -> tuple[list[dict], int]:
    """列出已保存的 LLM API 配置（密钥始终脱敏），若表为空但当前已有有效配置则自动归档为第 1 条。"""
    if cfg is None:
        cfg = get_ai_settings()
    try:
        active_id = int(cfg.get("active_llm_profile_id") or 0)
    except ValueError:
        active_id = 0
    rows: list[dict] = []
    try:
        with A.user_db() as conn:
            raw = conn.execute(
                "SELECT id, name, base_url, api_key, model, price_in, price_out, updated_at "
                "FROM ai_llm_profiles ORDER BY id ASC"
            ).fetchall()
            if not raw:
                cur_base = cfg.get("llm_base_url", "").strip()
                cur_key = cfg.get("llm_api_key", "").strip()
                cur_model = cfg.get("llm_model", "deepseek-chat").strip()
                if cur_base and cur_key:
                    now = A.now_iso()
                    pname = _auto_profile_name(cur_base, cur_model)
                    cur = conn.execute(
                        "INSERT INTO ai_llm_profiles(name, base_url, api_key, model, price_in, price_out, updated_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (
                            pname, cur_base, cur_key, cur_model,
                            float(cfg.get("llm_price_in") or 1.0),
                            float(cfg.get("llm_price_out") or 2.0),
                            now,
                        ),
                    )
                    active_id = int(cur.lastrowid or 0)
                    conn.execute(
                        "INSERT INTO ai_settings(key, val) VALUES('active_llm_profile_id', ?) "
                        "ON CONFLICT(key) DO UPDATE SET val=excluded.val",
                        (str(active_id),),
                    )
                    conn.commit()
                    raw = conn.execute(
                        "SELECT id, name, base_url, api_key, model, price_in, price_out, updated_at "
                        "FROM ai_llm_profiles ORDER BY id ASC"
                    ).fetchall()
            for r in raw:
                k = str(r["api_key"] or "").strip()
                rows.append({
                    "id": int(r["id"]),
                    "name": str(r["name"] or ""),
                    "base_url": str(r["base_url"] or ""),
                    "api_key_set": bool(k),
                    "api_key_hint": _mask_key(k),
                    "model": str(r["model"] or ""),
                    "price_in": float(r["price_in"] or 1.0),
                    "price_out": float(r["price_out"] or 2.0),
                    "updated_at": str(r["updated_at"] or ""),
                })
    except Exception:
        pass
    # 如果 active_id 没指向有效记录，按当前 base_url + model 自动匹配
    if rows and not any(p["id"] == active_id for p in rows):
        cb = cfg.get("llm_base_url", "").strip()
        cm = cfg.get("llm_model", "").strip()
        for p in rows:
            if p["base_url"] == cb and p["model"] == cm:
                active_id = p["id"]
                break
    return rows, active_id


def _upsert_llm_profile(
    base_url: str,
    api_key: str,
    model: str,
    price_in: float,
    price_out: float,
    name: str = "",
    profile_id: int = 0,
    save_as_new: bool = False,
) -> int:
    base_url = (base_url or "").strip()
    model = (model or "").strip()
    if not base_url:
        return 0
    now = A.now_iso()
    use_name = (name or "").strip()[:40] or _auto_profile_name(base_url, model)
    with A.user_db() as conn:
        target = None
        if not save_as_new:
            if profile_id > 0:
                target = conn.execute("SELECT id, api_key FROM ai_llm_profiles WHERE id = ?", (profile_id,)).fetchone()
            if target is None:
                target = conn.execute(
                    "SELECT id, api_key FROM ai_llm_profiles WHERE base_url = ? AND model = ? ORDER BY id ASC LIMIT 1",
                    (base_url, model),
                ).fetchone()
        if target is not None:
            pid = int(target["id"])
            keep_key = api_key if (api_key and "..." not in api_key and api_key != "****") else str(target["api_key"] or "")
            conn.execute(
                "UPDATE ai_llm_profiles SET name=?, base_url=?, api_key=?, model=?, price_in=?, price_out=?, updated_at=? WHERE id=?",
                (use_name, base_url, keep_key, model, float(price_in), float(price_out), now, pid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO ai_llm_profiles(name, base_url, api_key, model, price_in, price_out, updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (use_name, base_url, api_key, model, float(price_in), float(price_out), now),
            )
            pid = int(cur.lastrowid or 0)
        conn.execute(
            "INSERT INTO ai_settings(key, val) VALUES('active_llm_profile_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET val=excluded.val",
            (str(pid),),
        )
        conn.commit()
    return pid


def _public_ai_config() -> dict:
    cfg = get_ai_settings()
    llm_key = cfg.get("llm_api_key", "").strip()
    asr_key = cfg.get("asr_api_key", "").strip()
    profiles, active_pid = _list_llm_profiles(cfg)
    return {
        "llm_base_url": cfg.get("llm_base_url", ""),
        "llm_api_key_set": bool(llm_key),
        "llm_api_key_hint": _mask_key(llm_key),
        "llm_model": cfg.get("llm_model", "deepseek-chat"),
        "llm_price_in": float(cfg.get("llm_price_in") or _LEDGER.DEFAULT_PRICE_IN_CNY),
        "llm_price_out": float(cfg.get("llm_price_out") or _LEDGER.DEFAULT_PRICE_OUT_CNY),
        "daily_max_films": int(float(cfg.get("daily_max_films") or 20)),
        "daily_max_tokens": int(float(cfg.get("daily_max_tokens") or 200000)),
        "warm_mode": cfg.get("warm_mode", "on_demand"),
        "backfill_offpeak_only": cfg.get("backfill_offpeak_only", "0") == "1",
        "paused": cfg.get("paused", "0") == "1",
        "pause_reason": cfg.get("pause_reason", ""),
        "llm_configured": bool(cfg.get("llm_base_url", "").strip() and llm_key),
        "asr_base_url": cfg.get("asr_base_url", ""),
        "asr_api_key_set": bool(asr_key),
        "asr_api_key_hint": _mask_key(asr_key),
        "asr_model": cfg.get("asr_model", "whisper-1"),
        "ml_endpoint": cfg.get("ml_endpoint", ""),
        "radar_proxy": cfg.get("radar_proxy", ""),
        "active_profile_id": active_pid,
        "profiles": profiles,
    }


# ---- 种子词库与启动自愈 -----------------------------------------------------

def _seed_tags_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (
        os.path.join(here, "plot_tags_seed.tsv"),
        os.path.join("/app/ext/plot_chapters", "plot_tags_seed.tsv"),
        os.path.join("/app/data", "plot_tags_seed.tsv"),
    ):
        if os.path.isfile(p):
            return p
    return ""


def _init_extension(conn=None) -> None:
    now = A.now_iso()
    seed_file = _seed_tags_path()
    try:
        def _run(c):
            # 统一升级账本表结构并将遗留美元单价（0.14/0.28）一次性迁移为真实人民币参考价
            _LEDGER.ensure_ledger_schema(c)
            _LEDGER.migrate_legacy_usd_pricing(c)
            # 熔断 #6：容器重启后，把残留的 running 批任务标记为 interrupted，永不自动恢复烧钱
            c.execute(
                "INSERT OR IGNORE INTO chapters_backfill_state(id, status, updated_at) VALUES(1, 'idle', ?)",
                (now,),
            )
            c.execute(
                "UPDATE chapters_backfill_state SET status='interrupted', updated_at=? WHERE status='running'",
                (now,),
            )
            # 历史已命中 >=2 部的 LLM 自建桥段词同步晋升，立即可见于桥段海报墙
            c.execute(
                "UPDATE plot_tags SET status='promoted', updated_at=? WHERE status='candidate' AND count >= 2",
                (now,),
            )
            if seed_file:
                with open(seed_file, "r", encoding="utf-8") as fh:
                    first = True
                    for raw in fh:
                        line = raw.strip()
                        if not line:
                            continue
                        if first and line.startswith("name\t"):
                            first = False
                            continue
                        first = False
                        parts = line.split("\t")
                        name = parts[0].strip()
                        aliases = parts[1].strip() if len(parts) > 1 else ""
                        cat = parts[2].strip() if len(parts) > 2 else ""
                        if not name:
                            continue
                        c.execute(
                            "INSERT OR IGNORE INTO plot_tags(name, category, status, count, source, updated_at) "
                            "VALUES(?, ?, 'seed', 0, 'seed', ?)",
                            (name, cat, now),
                        )
                        for al in aliases.split(","):
                            al = al.strip()
                            if al and al != name:
                                c.execute(
                                    "INSERT OR IGNORE INTO plot_tag_aliases(alias, canonical) VALUES(?, ?)",
                                    (al, name),
                                )
        if conn is not None:
            _run(conn)
        else:
            with A.user_db() as c:
                _run(c)
                c.commit()
    except Exception as exc:
        A.log(f"WARN plot_chapters init 失败: {exc}")
    _start_warm_scheduler_once()


# ---- 字幕解析（SRT / VTT / ASS）--------------------------------------------

_RE_SRT_TIME = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_RE_VTT_SHORT = re.compile(
    r"(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2})[,.](\d{1,3})"
)
_RE_ASS_DIAL = re.compile(
    r"^Dialogue:\s*\d+,(\d+):(\d{2}):(\d{2})\.(\d{2}),(\d+):(\d{2}):(\d{2})\.(\d{2}),[^,]*,[^,]*,\d+,\d+,\d+,[^,]*,(.*)$"
)
_RE_TAGS = re.compile(r"\{[^}]*\}|<[^>]*>")


def _to_ms(h: str, m: str, s: str, ms: str) -> int:
    ms_s = ms.ljust(3, "0")[:3]
    return ((int(h) * 3600 + int(m) * 60 + int(s)) * 1000) + int(ms_s)


def _clean_sub_line(text: str) -> str:
    t = _RE_TAGS.sub("", text or "")
    t = t.replace("\\N", " ").replace("\\n", " ").replace("\r", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t


_RE_SUB_BOILERPLATE = re.compile(
    r"(本作品纯属虚构|本片纯属虚构|纯属虚构|フィクション|実在の人物|団体とは一切関係|"
    r"未满18|未成年|18岁以下|禁止向未成年|法律により|著作権|無断転載|無断複製|違法コピー|"
    r"仅供学习|学习交流|24小时内删除|禁止商用|禁止用于商业|字幕组|字幕制作|翻译[:：]|校对[:：]|"
    r"压制[:：]|时间轴[:：]|后期[:：]|特效[:：]|公众号|加群|电报|telegram|t\.me/|https?://|www\.|"
    r"博彩|赌场|澳门|威尼斯人|葡京|荷官|免费观看|最新地址|永久域名|收藏防迷路|"
    r"制作・著作|発売元|販売元|出演者は全て18歳以上|出演者はすべて成人)",
    re.IGNORECASE,
)


def _is_sub_noise(text: str, start_ms: int, total_end_ms: int) -> bool:
    """过滤片头/片尾免责声明、版权警告、字幕组署名、网址与博彩水印。"""
    t = (text or "").strip()
    if not t:
        return True
    if _RE_SUB_BOILERPLATE.search(t):
        return True
    # 前 3 分钟或最后 2 分钟里的纯符号/纯网址/制作人员短行
    if start_ms < 180_000 or (total_end_ms > 300_000 and start_ms > total_end_ms - 120_000):
        if re.search(r"(@\w+|QQ|VX|微信|频道|赞助|鸣谢|出品|監[督修]|脚本|企画)", t, re.IGNORECASE):
            return True
    return False


def parse_subtitle_cues(raw: str) -> list[dict]:
    """解析 SRT/VTT/ASS 为标准 cues: [{i, s, e, t}]（毫秒，1-based 行号）。"""
    if not raw:
        return []
    text = raw.lstrip("\ufeff")
    cues: list[dict] = []
    if "[Events]" in text or "Dialogue:" in text:
        for line in text.splitlines():
            m = _RE_ASS_DIAL.match(line.strip())
            if not m:
                continue
            s_ms = _to_ms(m.group(1), m.group(2), m.group(3), m.group(4) + "0")
            e_ms = _to_ms(m.group(5), m.group(6), m.group(7), m.group(8) + "0")
            body = _clean_sub_line(m.group(9))
            if body:
                cues.append({"s": s_ms, "e": max(e_ms, s_ms + 800), "t": body})
    else:
        blocks = re.split(r"\r?\n\r?\n+", text.strip())
        for blk in blocks:
            lines = [x.strip() for x in blk.splitlines() if x.strip()]
            if not lines:
                continue
            ts_idx = -1
            s_ms = e_ms = 0
            for idx, ln in enumerate(lines[:3]):
                m = _RE_SRT_TIME.search(ln)
                if m:
                    s_ms = _to_ms(m.group(1), m.group(2), m.group(3), m.group(4))
                    e_ms = _to_ms(m.group(5), m.group(6), m.group(7), m.group(8))
                    ts_idx = idx
                    break
                m2 = _RE_VTT_SHORT.search(ln)
                if m2:
                    s_ms = _to_ms("0", m2.group(1), m2.group(2), m2.group(3))
                    e_ms = _to_ms("0", m2.group(4), m2.group(5), m2.group(6))
                    ts_idx = idx
                    break
            if ts_idx < 0:
                continue
            body = _clean_sub_line(" ".join(lines[ts_idx + 1:]))
            if body:
                cues.append({"s": s_ms, "e": max(e_ms, s_ms + 800), "t": body})

    # 过滤片头声明/字幕组广告、合并相邻重复/噪音行并重新编 1-based 行号
    total_end_ms = max((c["e"] for c in cues), default=0)
    dedup: list[dict] = []
    for c in cues:
        t = c["t"]
        if len(t) <= 1 and not any("\u4e00" <= ch <= "\u9fff" for ch in t):
            continue
        if _is_sub_noise(t, c["s"], total_end_ms):
            continue
        if dedup and dedup[-1]["t"] == t and abs(c["s"] - dedup[-1]["e"]) < 2500:
            dedup[-1]["e"] = max(dedup[-1]["e"], c["e"])
            continue
        dedup.append({"i": len(dedup) + 1, "s": c["s"], "e": c["e"], "t": t})
    return dedup


def _read_text_auto(path: str) -> str:
    try:
        data = open(path, "rb").read()
    except OSError:
        return ""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "shift_jis", "utf-16", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore")


def _media_files_for(mid: int) -> list[dict]:
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT id, path, duration, library_id FROM media_files WHERE metadata_id = ? ORDER BY id",
                (int(mid),),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception:
        return []


def _meta_row(mid: int) -> dict:
    try:
        with A.amane_db() as conn:
            r = conn.execute(
                "SELECT id, number, title, plot, actors, tags, runtime FROM metadata WHERE id = ?",
                (int(mid),),
            ).fetchone()
            return dict(r) if r else {}
    except Exception:
        return {}


def _find_sidecar_subtitle(video_path: str) -> str:
    if not video_path:
        return ""
    folder = os.path.dirname(video_path)
    stem = os.path.splitext(os.path.basename(video_path))[0].lower()
    if not folder or not os.path.isdir(folder):
        return ""
    cands: list[tuple[int, str]] = []
    try:
        for entry in os.scandir(folder):
            if not entry.is_file():
                continue
            low = entry.name.lower()
            if not low.endswith(SUB_EXTS):
                continue
            prio = 10
            if low.startswith(stem):
                prio += 20
            if any(k in low for k in (".zh", ".chs", ".cht", "中文", "简体", "繁体", "-c")):
                prio += 15
            cands.append((prio, entry.path))
    except OSError:
        return ""
    if not cands:
        return ""
    cands.sort(key=lambda x: -x[0])
    return cands[0][1]


def _find_cached_subtitle(mid: int, fids: list[int]) -> str:
    """读取全部本地已缓存字幕：
      1. analysis_only 缓存（/data/chapter_subs/{mid}.srt）；
      2. SubtitleStore 正式字幕库（user.db 的 subtitle_choice / subtitle_item → /data/subtitles/<sid><ext>）；
      3. 兼容旧目录结构 /data/subtitles/{fid|mid}/*.srt。
    """
    sub_root = os.environ.get("SUBTITLE_CACHE") or os.path.join(_data_dir(), "subtitles")
    # 1. analysis_only 缓存
    ao = os.path.join(_analysis_sub_dir(), f"{mid}.srt")
    if os.path.isfile(ao):
        return ao
    # 2. SubtitleStore（字幕管理 / 播放器已下载或选用的字幕）
    if os.path.isdir(sub_root):
        try:
            sids: list[str] = []
            with A.user_db() as conn:
                ch = conn.execute("SELECT subtitle_id FROM subtitle_choice WHERE item_id = ?", (int(mid),)).fetchone()
                if ch and ch["subtitle_id"]:
                    sids.append(str(ch["subtitle_id"]))
                for r in conn.execute(
                    "SELECT subtitle_id FROM subtitle_item WHERE item_id = ? ORDER BY created_at DESC LIMIT 6",
                    (int(mid),),
                ).fetchall():
                    s = str(r["subtitle_id"] or "")
                    if s and s not in sids:
                        sids.append(s)
            if sids:
                idx_path = os.path.join(sub_root, "index.json")
                idx_map = {}
                if os.path.isfile(idx_path):
                    try:
                        idx_map = json.load(open(idx_path, encoding="utf-8"))
                    except Exception:
                        idx_map = {}
                for sid in sids:
                    meta = idx_map.get(sid) if isinstance(idx_map, dict) else None
                    ext = str(meta.get("ext") or "") if isinstance(meta, dict) else ""
                    if ext:
                        p = os.path.join(sub_root, sid + ext)
                        if os.path.isfile(p):
                            return p
                    for e_try in SUB_EXTS:
                        p = os.path.join(sub_root, sid + e_try)
                        if os.path.isfile(p):
                            return p
        except Exception:
            pass
        # 3. 兼容旧按目录存放
        for key in [str(f) for f in fids] + [str(mid), f"m{mid}"]:
            d = os.path.join(sub_root, key)
            if os.path.isdir(d):
                for entry in os.scandir(d):
                    if entry.is_file() and entry.name.lower().endswith(SUB_EXTS):
                        return entry.path
    return ""


def _auto_fetch_online_subtitle(mid: int) -> str:
    """当按需打开单片且本地与缓存均无字幕时，直接复用 subtitles._auto_core（含综合打分、外语自动 LLM 中译与正式写库）。"""
    try:
        import sys as _sys
        for _m in list(_sys.modules.values()):
            fn = getattr(_m, "_auto_core", None)
            if callable(fn) and hasattr(_m, "STORE") and hasattr(_m, "_persist_online"):
                res = fn(int(mid), 3, 60, "", False)
                if isinstance(res, dict) and res.get("ok") and res.get("chosen"):
                    p = _find_subtitle_path(mid)
                    if p:
                        return _read_text_auto(p)
                return ""
    except Exception as exc:
        A.log(f"WARN plot_chapters 调用 subtitles._auto_core(mid={mid})失败，回落 HTTP: {exc}")
    port = os.environ.get("PORT", "8770")
    base = f"http://127.0.0.1:{port}"
    tok = ""
    try:
        from core.config import read_token
        tok = read_token() or ""
    except Exception:
        pass
    if not tok:
        for p in ("/amane-data/token", "/amane-data/api_token", "/data/token"):
            if os.path.isfile(p):
                tok = open(p, encoding="utf-8").read().strip()
                break
    hdrs = {"Accept": "application/json", "Content-Type": "application/json"}
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    try:
        req = urllib.request.Request(f"{base}/api/user/subtitles/search?item_id={int(mid)}", headers=hdrs, method="GET")
        with urllib.request.urlopen(req, timeout=18) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        items = data.get("items") or []
        if not items:
            return ""
        # 优先挑评分 >= 55 且带直接下载 url 的中文字幕
        best = None
        for it in items:
            if not isinstance(it, dict):
                continue
            dl = str(it.get("url") or "").strip()
            sc = int(it.get("score") or 0)
            if not dl or not dl.startswith("http"):
                continue
            if sc >= 55:
                best = it
                break
        if best is None:
            for it in items:
                if isinstance(it, dict) and str(it.get("url") or "").startswith("http") and int(it.get("score") or 0) >= 35:
                    best = it
                    break
        if best is None:
            return ""
        payload = json.dumps({
            "item_id": int(mid),
            "url": best["url"],
            "filename": str(best.get("name") or f"{mid}.srt"),
            "source": str(best.get("provider") or "auto_backfill"),
        }, ensure_ascii=False).encode("utf-8")
        req2 = urllib.request.Request(f"{base}/api/user/subtitles/url", data=payload, headers=hdrs, method="POST")
        with urllib.request.urlopen(req2, timeout=22) as resp2:
            r2 = json.loads(resp2.read().decode("utf-8", errors="replace"))
        sid = str((r2.get("subtitle") or {}).get("id") or r2.get("id") or "")
        if sid:
            req3 = urllib.request.Request(f"{base}/api/user/subtitle/{sid}", headers=hdrs, method="GET")
            with urllib.request.urlopen(req3, timeout=12) as resp3:
                txt = resp3.read().decode("utf-8", errors="replace")
            if txt.strip():
                try:
                    with open(os.path.join(_analysis_sub_dir(), f"{mid}.srt"), "w", encoding="utf-8") as fh:
                        fh.write(txt)
                except OSError:
                    pass
                return txt
    except Exception as exc:
        A.log(f"WARN plot_chapters 自动抓字幕(mid={mid})失败: {exc}")
    return ""


def _extract_embedded_subtitle(video_path: str) -> str:
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg or not video_path or not os.path.isfile(video_path):
        return ""
    # 只对本地盘提取内封字幕，防止网盘 FUSE 全量拉流
    if video_path.startswith("/media2"):
        return ""
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", video_path, "-map", "0:s:0", "-f", "srt", "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=25,
        )
        if proc.returncode == 0 and len(proc.stdout) > 200:
            return proc.stdout.decode("utf-8", errors="ignore")
    except Exception:
        pass
    return ""


def _asr_transcribe(video_path: str, cfg: dict[str, str]) -> str:
    base = cfg.get("asr_base_url", "").strip().rstrip("/")
    key = cfg.get("asr_api_key", "").strip()
    if not base or not video_path or not os.path.isfile(video_path):
        return ""
    if video_path.startswith("/media2"):
        return ""
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        return ""
    tmp_audio = os.path.join(_analysis_sub_dir(), f"_asr_{os.getpid()}_{int(time.time())}.mp3")
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", video_path,
             "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", "-t", "5400", tmp_audio],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
        )
        if proc.returncode != 0 or not os.path.isfile(tmp_audio) or os.path.getsize(tmp_audio) < 4096:
            return ""
        audio_bytes = open(tmp_audio, "rb").read()
        boundary = f"----AmaneASR{int(time.time()*1000)}"
        model = cfg.get("asr_model", "whisper-1").strip() or "whisper-1"
        body = io.BytesIO()
        for k, v in (("model", model), ("response_format", "srt")):
            body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
        body.write(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"audio.mp3\"\r\n"
            f"Content-Type: audio/mpeg\r\n\r\n".encode()
        )
        body.write(audio_bytes)
        body.write(f"\r\n--{boundary}--\r\n".encode())
        url = base if base.endswith("/audio/transcriptions") else f"{base}/audio/transcriptions"
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(url, data=body.getvalue(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception as exc:
        A.log(f"WARN plot_chapters ASR 失败: {exc}")
        return ""
    finally:
        try:
            if os.path.isfile(tmp_audio):
                os.remove(tmp_audio)
        except OSError:
            pass


def fetch_subtitle_for_item(mid: int) -> tuple[str, str, str]:
    """三级字幕文本获取。返回 (raw_text, source_label, primary_video_path)。"""
    files = _media_files_for(mid)
    fids = [int(f["id"]) for f in files]
    # 优先选本地盘文件
    files_sorted = sorted(files, key=lambda f: (0 if str(f.get("path") or "").startswith("/media/") else 1, int(f["id"])))
    primary_video = _map_media_path(files_sorted[0]["path"]) if files_sorted else ""

    # Tier 1a: 同目录旁挂字幕
    _bf_stage(mid, "正在查找本地旁挂与缓存字幕…")
    for f in files_sorted:
        vpath = _map_media_path(f["path"])
        side = _find_sidecar_subtitle(vpath)
        if side:
            txt = _read_text_auto(side)
            if txt.strip():
                return txt, "sidecar", vpath

    # Tier 1b: 缓存字幕（含 analysis_only）
    cac = _find_cached_subtitle(mid, fids)
    if cac:
        txt = _read_text_auto(cac)
        if txt.strip():
            return txt, "cached", primary_video

    # Tier 2: 内封字幕抽轨
    if primary_video:
        _bf_stage(mid, "正在检查视频内封字幕轨…")
        emb = _extract_embedded_subtitle(primary_video)
        if emb.strip():
            return emb, "embedded", primary_video

    # Tier 2.5: 自动调用本机 subtitles 扩展从在线字幕源抓取高置信度中文字幕
    _bf_stage(mid, "本地无字幕，正在从在线字幕源抓取…")
    online_txt = _auto_fetch_online_subtitle(mid)
    if online_txt.strip():
        return online_txt, "online_sub", primary_video

    # Tier 3: 若配置了可选 ASR，执行音频转写并缓存为 analysis_only
    cfg = get_ai_settings()
    if primary_video and cfg.get("asr_base_url", "").strip():
        asr_txt = _asr_transcribe(primary_video, cfg)
        if asr_txt.strip():
            try:
                with open(os.path.join(_analysis_sub_dir(), f"{mid}.srt"), "w", encoding="utf-8") as fh:
                    fh.write(asr_txt)
            except OSError:
                pass
            return asr_txt, "asr", primary_video

    return "", "", primary_video


_CUES_MEM_CACHE: dict[int, tuple[float, list[dict], bool]] = {}
_CUES_MEM_LOCK = threading.Lock()


def _invalidate_cues_cache(mid: int = 0) -> None:
    with _CUES_MEM_LOCK:
        if mid > 0:
            _CUES_MEM_CACHE.pop(mid, None)
        else:
            _CUES_MEM_CACHE.clear()


def get_cues_for_item(mid: int) -> tuple[list[dict], bool]:
    """供 Phase 2b Shorts / 视觉小说复用：返回 (cues, is_hardsub)。带 180s 内存缓存，避免重复扫网盘目录。"""
    now_t = time.time()
    with _CUES_MEM_LOCK:
        ent = _CUES_MEM_CACHE.get(mid)
        if ent is not None and (now_t - ent[0]) < 180.0:
            return ent[1], ent[2]
    res_cues, res_hard = _get_cues_for_item_uncached(mid)
    with _CUES_MEM_LOCK:
        if len(_CUES_MEM_CACHE) > 120:
            _CUES_MEM_CACHE.clear()
        _CUES_MEM_CACHE[mid] = (now_t, res_cues, res_hard)
    return res_cues, res_hard


def _get_cues_for_item_uncached(mid: int) -> tuple[list[dict], bool]:
    """实际扫描本地/缓存外挂字幕并解析 cues。"""
    files = _media_files_for(mid)
    fids = [int(f["id"]) for f in files]
    is_hardsub = False
    for f in files:
        p = str(f.get("path") or "").upper()
        if "-C." in p or "_C." in p or "-C-" in p or "CH." in p or "中字" in p:
            is_hardsub = True
            break
    files_sorted = sorted(files, key=lambda f: (0 if str(f.get("path") or "").startswith("/media/") else 1, int(f["id"])))
    for f in files_sorted:
        vpath = _map_media_path(f["path"])
        side = _find_sidecar_subtitle(vpath)
        if side:
            return parse_subtitle_cues(_read_text_auto(side)), False
    cac = _find_cached_subtitle(mid, fids)
    if cac:
        # 如果是硬字幕片但有 analysis_only 字幕，仍返回 cues 供剧情匹配，同时标记 hardsub=True 避免叠字
        is_ao = cac.startswith(_analysis_sub_dir())
        return parse_subtitle_cues(_read_text_auto(cac)), (is_hardsub and is_ao)
    return [], is_hardsub


# ---- 七道熔断检查 + LLM 调用 ------------------------------------------------

def _today_usage() -> tuple[int, int, float]:
    try:
        with A.user_db() as conn:
            _LEDGER.ensure_ledger_schema(conn)
            r = conn.execute(
                "SELECT COUNT(DISTINCT CASE WHEN status='ok' AND feature='chapters' AND metadata_id > 0 THEN metadata_id END) AS films, "
                "COALESCE(SUM(tok_in + tok_out), 0) AS toks, "
                "COALESCE(SUM(cost), 0.0) AS cost "
                "FROM llm_usage_log WHERE date(created_at, 'localtime') = date('now', 'localtime')"
            ).fetchone()
            return int(r["films"] or 0), int(r["toks"] or 0), float(r["cost"] or 0.0)
    except Exception:
        return 0, 0, 0.0


def _log_usage(mid: int, provider: str, model: str, tok_in: int, tok_out: int,
               status: str, error: str = "", tok_cached: int = 0,
               feature: str = "chapters", note: str = "") -> float:
    return _LEDGER.record_llm_usage(
        A.user_db,
        metadata_id=mid,
        provider=provider,
        model=model,
        tok_in=tok_in,
        tok_out=tok_out,
        tok_cached=tok_cached,
        status=status,
        feature=feature,
        note=note,
        error=error,
        now_iso=A.now_iso(),
    )


def _active_vocab() -> list[str]:
    """按固定 id 升序输出受控词库，确保跨片 system_prompt 字节完全稳定，最大化 KV Cache 命中率。"""
    try:
        with A.user_db() as conn:
            rows = conn.execute(
                "SELECT name FROM plot_tags WHERE status IN ('seed', 'promoted') "
                "ORDER BY CASE status WHEN 'seed' THEN 0 ELSE 1 END, id ASC LIMIT 80"
            ).fetchall()
            return [str(r["name"]) for r in rows]
    except Exception:
        return []


_RE_FILLER_STRIP = re.compile(r"[\s\.,!?。，、！？…·—\-～~♥♡♪♫「」『』()（）\[\]【】\"'・:：;；]+")
# 极保守纯拟声/喘息白名单：仅限纯象声叹词音节（严格排除任何含实义词/否定词/人称/动作词，确保零吞对话）
_RE_ZH_PURE_MOAN = re.compile(r"^[啊嗯哦噢哈呜唔咿呀嘶呼哼呃哇哎哟呵嘿唉嗷]+$")
_RE_JA_PURE_MOAN = re.compile(r"^[あぁんっおぉうぅはふひぃえぇーアァンッオォウゥハフヒィエェー]+$")
_RE_EN_PURE_MOAN = re.compile(r"^(?:ah+|oh+|mm+|hm+|uh+|ha+|ng+h*|oo+h*)+$", re.I)


def _is_pure_filler_cue(text: str) -> bool:
    """判定单条字幕是否为纯粹的拟声/喘息行（零对话语义）。有任何实义词即返回 False。"""
    norm = _RE_FILLER_STRIP.sub("", str(text or ""))
    if not norm:
        return True
    if len(norm) > 14:
        return False
    return bool(
        _RE_ZH_PURE_MOAN.match(norm)
        or _RE_JA_PURE_MOAN.match(norm)
        or _RE_EN_PURE_MOAN.match(norm)
    )


def _build_compressed_transcript(cues: list[dict]) -> tuple[str, int]:
    """构造带行号字幕文本：在 >=60s 静默处插入转场标记，并对【严格连续】的纯拟声喘息段或完全重复短句做保守折叠。
    - 只要中间出现任意一句有语义的对白，立即中断折叠并原样保留该句及精确行号，绝不吞掉零星对话；
    - 保留所有原始 1-based 行号体系，供章节 start_line/end_line/quote_line 精确映射。
    返回 (transcript_text, folded_cue_count)。
    """
    lines: list[str] = []
    folded = 0
    n = len(cues)
    idx = 0
    prev_e = 0

    def _maybe_gap(cur_s: int) -> None:
        if prev_e > 0 and (cur_s - prev_e) >= 60000:
            gap_s = int(round((cur_s - prev_e) / 1000.0))
            gap_txt = f"{gap_s // 60}分{gap_s % 60}秒" if gap_s >= 60 else f"{gap_s}秒"
            lines.append(f"[--- 转场/静默约 {gap_txt} ---]")

    while idx < n:
        c = cues[idx]
        cur_s = int(c["s"])
        _maybe_gap(cur_s)

        # 1) 严格连续纯拟声/喘息段（>=3 行且中间无 >=60s 大跨度转场）
        if _is_pure_filler_cue(c["t"]):
            j = idx + 1
            while j < n:
                if (int(cues[j]["s"]) - int(cues[j - 1]["e"])) >= 60000:
                    break
                if not _is_pure_filler_cue(cues[j]["t"]):
                    break
                j += 1
            run_len = j - idx
            if run_len >= 3:
                span_s = max(0, int(round((int(cues[j - 1]["e"]) - cur_s) / 1000.0)))
                dur_part = f"，约{span_s}秒" if span_s >= 15 else ""
                lines.append(f"#{c['i']}-#{cues[j - 1]['i']} [喘息/拟声 {run_len}行{dur_part}]")
                folded += run_len - 1
                prev_e = int(cues[j - 1]["e"])
                idx = j
                continue

        # 2) 严格连续完全相同的短句复读（>=4 行，如字幕复读噪点）：首行原样输出，后续折叠，绝不丢失原文
        norm_t = _RE_FILLER_STRIP.sub("", str(c["t"] or ""))
        if 0 < len(norm_t) <= 8:
            j = idx + 1
            while j < n:
                if (int(cues[j]["s"]) - int(cues[j - 1]["e"])) >= 60000:
                    break
                if _RE_FILLER_STRIP.sub("", str(cues[j]["t"] or "")) != norm_t:
                    break
                j += 1
            run_len = j - idx
            if run_len >= 4:
                lines.append(f"#{c['i']} {c['t']}")
                lines.append(f"#{cues[idx + 1]['i']}-#{cues[j - 1]['i']} [重复同上 {run_len - 1}行]")
                folded += run_len - 2
                prev_e = int(cues[j - 1]["e"])
                idx = j
                continue

        lines.append(f"#{c['i']} {c['t']}")
        prev_e = int(c["e"])
        idx += 1

    return "\n".join(lines), folded


def _backfill_offpeak_blocked() -> tuple[bool, str]:
    """检查当前是否因「后台回填仅闲时（5折）执行」策略而应挂起。
    仅当用户开启 backfill_offpeak_only=1 且当前模型支持官方闲时折扣且处于高峰期时返回 True。
    """
    cfg = get_ai_settings()
    if cfg.get("backfill_offpeak_only", "0") != "1":
        return False, ""
    try:
        with A.user_db() as conn:
            p_ctx = _LEDGER.load_pricing_context(conn)
    except Exception:
        return False, ""
    if not p_ctx.get("supports_offpeak") or p_ctx.get("is_offpeak_now"):
        return False, ""
    from datetime import datetime, timezone, timedelta
    bj_now = datetime.now(timezone.utc) + timedelta(hours=8)
    next_slot = "12:00" if bj_now.hour < 12 else "18:00"
    return True, f"当前高峰期已挂起，将于 {next_slot} 闲时（5折）自动恢复"


def _light_sanitize(text: str) -> str:
    # 仅在触发 content_filter 时做极轻度脱敏，保留完整叙事语义
    reps = [
        (r"(做爱|性交|高潮|射精|插入|阴茎|阴道|肉棒|小穴|潮吹|口交|乳交|自慰)", "亲密互动"),
        (r"(セックス|絶頂|射精|挿入|ちんこ|まんこ|オナニー|フェラ)", "親密"),
    ]
    out = text
    for pat, sub in reps:
        out = re.sub(pat, sub, out)
    return out


def _call_llm_json(cfg: dict[str, str], system_prompt: str, user_prompt: str,
                   mid: int, max_tokens: int = 4096, feature: str = "chapters",
                   note: str = "") -> tuple[dict | None, int, int, str]:
    global _CONSEC_ERRORS
    base = cfg.get("llm_base_url", "").strip().rstrip("/")
    key = cfg.get("llm_api_key", "").strip()
    model = cfg.get("llm_model", "deepseek-chat").strip() or "deepseek-chat"
    if not base or not key:
        return None, 0, 0, "未配置 LLM 接口或 API Key"
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"

    def _do_req(u_prompt: str, include_thinking: bool = True) -> tuple[int, str]:
        payload: dict = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": u_prompt},
            ],
            "temperature": 0.3,
            "max_tokens": max(1024, min(int(max_tokens), 8192)),
            "response_format": {"type": "json_object"},
        }
        if include_thinking:
            payload["thinking"] = {"type": "disabled"}
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=raw_body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as he:
            err_body = ""
            try:
                err_body = he.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            return he.code, err_body
        except Exception as exc:
            return 0, str(exc)

    code, body = _do_req(user_prompt, include_thinking=True)
    # 某些兼容端点不识别 thinking 字段 → 自动剥离重试一次
    if code == 400 and ("thinking" in body.lower() or "response_format" in body.lower()):
        code, body = _do_req(user_prompt, include_thinking=False)

    # 熔断 #3：401/402/403 立即停机
    if code in (401, 402, 403):
        set_ai_setting("paused", "1")
        set_ai_setting("pause_reason", f"API 鉴权/余额错误 (HTTP {code})，已自动暂停")
        _log_usage(mid, base[:32], model, 0, 0, "auth_error", f"HTTP {code}: {body[:120]}", feature=feature, note=note)
        return None, 0, 0, f"HTTP {code} 鉴权或余额异常，已自动熔断暂停"

    # content_filter 轻度脱敏重试一次
    if (code == 400 or code == 422) and ("content_filter" in body.lower() or "safety" in body.lower() or "policy" in body.lower()):
        code, body = _do_req(_light_sanitize(user_prompt), include_thinking=False)

    if code != 200:
        _CONSEC_ERRORS += 1
        _log_usage(mid, base[:32], model, 0, 0, "http_error", f"HTTP {code}: {body[:120]}", feature=feature, note=note)
        if _CONSEC_ERRORS >= 3:
            set_ai_setting("paused", "1")
            set_ai_setting("pause_reason", f"连续 {_CONSEC_ERRORS} 次调用失败（HTTP {code}），已触发熔断")
        return None, 0, 0, f"LLM 调用失败 (HTTP {code})"

    try:
        data = json.loads(body)
        choices = data.get("choices") or []
        content = str(((choices[0].get("message") or {}).get("content")) or "").strip()
        tok_in, tok_out, tok_cached = _LEDGER.extract_usage_tokens(data, system_prompt + user_prompt, content)
        if not content:
            raise ValueError("empty content")
        # 剥离可能残留的 ```json ... ```
        if content.startswith("```"):
            content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
            content = re.sub(r"\s*```$", "", content)
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError("JSON root must be object")
        _CONSEC_ERRORS = 0
        _log_usage(mid, base[:32], model, tok_in, tok_out, "ok", "", tok_cached=tok_cached, feature=feature, note=note)
        return parsed, tok_in, tok_out, ""
    except Exception as exc:
        _CONSEC_ERRORS += 1
        _log_usage(mid, base[:32], model, 0, 0, "parse_error", str(exc)[:160], feature=feature, note=note)
        if _CONSEC_ERRORS >= 3:
            set_ai_setting("paused", "1")
            set_ai_setting("pause_reason", f"连续 {_CONSEC_ERRORS} 次返回解析异常，已触发熔断")
        return None, 0, 0, f"响应解析失败: {exc}"


# ---- 章节关键帧抽帧（quote_ms ± 1.5s 择优）----------------------------------

def _extract_chapter_thumb(video_path: str, mid: int, idx: int, target_ms: int) -> int:
    """在 target_ms ± 1.2s 抽最多 3 帧，择清晰/非黑帧保存到 /data/chapter_thumbs/<mid>_<idx>.jpg。"""
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg or not video_path or not os.path.isfile(video_path):
        return target_ms
    # 远端挂载仅抽 1 帧，本地盘抽 3 帧择优
    offsets = (0,) if video_path.startswith("/media2") else (-1200, 0, 1200)
    best_bytes = b""
    best_score = -1.0
    best_ms = max(0, target_ms)
    for off in offsets:
        ms = max(1000, target_ms + off)
        sec = f"{ms / 1000.0:.2f}"
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", sec, "-i", video_path,
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=35 if video_path.startswith("/media2") else 12,
            )
            raw = proc.stdout
            if proc.returncode != 0 or len(raw) < 2048:
                continue
            sc = float(len(raw))
            try:
                from PIL import Image, ImageStat
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                st = ImageStat.Stat(im)
                luma = 0.299 * st.mean[0] + 0.587 * st.mean[1] + 0.114 * st.mean[2]
                std = sum(st.stddev) / 3.0
                # 剔除黑屏/过曝，偏好高细节清晰画面
                if luma < 18 or luma > 242:
                    sc = std * 0.2
                else:
                    sc = std * 100.0 + len(raw) * 0.01
            except Exception:
                pass
            if sc > best_score:
                best_score = sc
                best_bytes = raw
                best_ms = ms
        except Exception:
            continue
    if best_bytes:
        out_path = os.path.join(_thumb_dir(), f"{mid}_{idx}.jpg")
        try:
            with open(out_path, "wb") as fh:
                fh.write(best_bytes)
        except OSError:
            pass
    return best_ms


# ---- 受控桥段词库归并与自增长 -----------------------------------------------

def _resolve_and_bind_tags(conn: sqlite3.Connection, mid: int,
                           formal_tags: list[str], candidate_tags: list[str]) -> list[str]:
    now = A.now_iso()
    alias_map: dict[str, str] = {}
    for r in conn.execute("SELECT alias, canonical FROM plot_tag_aliases").fetchall():
        alias_map[str(r["alias"]).strip().lower()] = str(r["canonical"]).strip()
    existing_map: dict[str, tuple[int, str]] = {}
    for r in conn.execute("SELECT id, name, status FROM plot_tags").fetchall():
        existing_map[str(r["name"]).strip().lower()] = (int(r["id"]), str(r["status"]))

    conn.execute("DELETE FROM media_plot_tags WHERE metadata_id = ?", (int(mid),))
    bound_names: list[str] = []
    bound_ids: set[int] = set()

    def _norm(raw: str) -> str:
        t = re.sub(r"[#\[\]《》「」\s]+", "", str(raw or "")).strip()
        if not t or len(t) > 16:
            return ""
        canon = alias_map.get(t.lower())
        return canon if canon else t

    for raw in (formal_tags or [])[:10]:
        name = _norm(raw)
        if not name:
            continue
        hit = existing_map.get(name.lower())
        if hit:
            tid = hit[0]
        else:
            # 模糊子串匹配已有正式词
            tid = 0
            for k, (eid, st) in existing_map.items():
                if st in ("seed", "promoted") and (name.lower() in k or k in name.lower()):
                    tid = eid
                    break
            if tid == 0:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO plot_tags(name, category, status, count, source, updated_at) "
                    "VALUES(?, 'ai', 'candidate', 0, 'llm', ?)",
                    (name, now),
                )
                row = conn.execute("SELECT id FROM plot_tags WHERE name = ?", (name,)).fetchone()
                tid = int(row["id"]) if row else 0
                if tid:
                    existing_map[name.lower()] = (tid, "candidate")
        if tid and tid not in bound_ids:
            bound_ids.add(tid)
            conn.execute("INSERT OR IGNORE INTO media_plot_tags(metadata_id, tag_id) VALUES(?, ?)", (int(mid), tid))
            bound_names.append(name)

    for raw in (candidate_tags or [])[:4]:
        name = _norm(raw)
        if not name:
            continue
        hit = existing_map.get(name.lower())
        if hit:
            tid = hit[0]
        else:
            conn.execute(
                "INSERT OR IGNORE INTO plot_tags(name, category, status, count, source, updated_at) "
                "VALUES(?, 'ai', 'candidate', 0, 'llm', ?)",
                (name, now),
            )
            row = conn.execute("SELECT id FROM plot_tags WHERE name = ?", (name,)).fetchone()
            tid = int(row["id"]) if row else 0
            if tid:
                existing_map[name.lower()] = (tid, "candidate")
        if tid and tid not in bound_ids:
            bound_ids.add(tid)
            conn.execute("INSERT OR IGNORE INTO media_plot_tags(metadata_id, tag_id) VALUES(?, ?)", (int(mid), tid))

    # 重算受影响标签的计数，candidate 达到 2 部自动晋升为 promoted（随拆解自然生长）
    for tid in bound_ids:
        cnt = int(conn.execute("SELECT COUNT(*) FROM media_plot_tags WHERE tag_id = ?", (tid,)).fetchone()[0] or 0)
        conn.execute(
            "UPDATE plot_tags SET count = ?, status = CASE WHEN status='candidate' AND ? >= 2 THEN 'promoted' ELSE status END, "
            "updated_at = ? WHERE id = ?",
            (cnt, cnt, now, tid),
        )
    return bound_names


# ---- 单片完整分析流水线 ----------------------------------------------------

def analyze_item(mid: int, force: bool = False) -> dict:
    mid = int(mid)
    now = A.now_iso()
    cfg = get_ai_settings()

    if cfg.get("paused", "0") == "1" and not force:
        return {"ok": False, "status": "paused", "error": cfg.get("pause_reason") or "已暂停 LLM 剧情拆解"}

    # 熔断 #1：日上限
    max_films = int(float(cfg.get("daily_max_films") or 20))
    max_tokens = int(float(cfg.get("daily_max_tokens") or 200000))
    day_films, day_tokens, _ = _today_usage()
    if day_films >= max_films or day_tokens >= max_tokens:
        return {"ok": False, "status": "quota_exceeded",
                "error": f"已达今日预算上限（{day_films}/{max_films} 部，{day_tokens}/{max_tokens} tokens）"}

    raw_sub, sub_src, video_path = fetch_subtitle_for_item(mid)
    if not raw_sub:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO media_plot_meta(metadata_id, status, source, error, updated_at) "
                "VALUES(?, 'no_sub', '', '未找到本地/缓存/内封字幕', ?) "
                "ON CONFLICT(metadata_id) DO UPDATE SET status='no_sub', error='未找到本地/缓存/内封字幕', updated_at=excluded.updated_at",
                (mid, now),
            )
            conn.commit()
        return {"ok": False, "status": "no_sub", "error": "该影片暂无可用字幕（0 token 消耗）"}

    _bf_stage(mid, f"正在解析字幕（来源：{sub_src}）…")
    cues = parse_subtitle_cues(raw_sub)
    # 熔断 #5：有效台词 < 30 行 → 判为 no_plot（0 token）
    if len(cues) < 30:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO media_plot_meta(metadata_id, status, source, error, updated_at) "
                "VALUES(?, 'no_plot', ?, '有效台词少于30行，跳过拆解', ?) "
                "ON CONFLICT(metadata_id) DO UPDATE SET status='no_plot', source=excluded.source, error=excluded.error, updated_at=excluded.updated_at",
                (mid, sub_src, now),
            )
            conn.commit()
        return {"ok": False, "status": "no_plot", "error": "台词过少（<30行），判定无明显剧情（0 token 消耗）"}

    sha = hashlib.sha256(raw_sub.encode("utf-8", errors="ignore")).hexdigest()[:32]
    # 熔断 #4：幂等去重 & 失败重试次数上限（最多 1 次重试，fail_count >= 2 永不再试）
    with A.user_db() as conn:
        prev = conn.execute("SELECT * FROM media_plot_meta WHERE metadata_id = ?", (mid,)).fetchone()
        if prev and not force:
            if prev["status"] == "done" and prev["subtitle_sha256"] == sha and prev["prompt_ver"] == PROMPT_VER:
                return {"ok": True, "status": "cached", "metadata_id": mid}
            if int(prev["fail_count"] or 0) >= 2:
                return {"ok": False, "status": "failed", "error": "该影片已连续失败 2 次，自动跳过（可手动强制重试）"}

    # 构造压缩行号制台词：保留全部有语义对话，仅保守折叠连续纯拟声喘息段/复读短句，并在 >=60s 静默处插入转场提示
    transcript, folded_cues = _build_compressed_transcript(cues)
    est_tokens = int(len(transcript) * 0.72)
    # 熔断 #5：超长拦截 > 45,000 tokens（兼容 2.5-3 小时完整长剧情片，不再误伤）
    if est_tokens > 45000:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO media_plot_meta(metadata_id, subtitle_sha256, prompt_ver, status, source, error, updated_at) "
                "VALUES(?, ?, ?, 'too_long', ?, '字幕过长(>45000 tokens)，跳过拆解', ?) "
                "ON CONFLICT(metadata_id) DO UPDATE SET status='too_long', error=excluded.error, updated_at=excluded.updated_at",
                (mid, sha, PROMPT_VER, sub_src, now),
            )
            conn.commit()
        return {"ok": False, "status": "too_long", "error": f"字幕估算约 {est_tokens} tokens，超过 45000 上限，已跳过"}

    meta = _meta_row(mid)
    vocab = _active_vocab()
    vocab_str = "、".join(vocab[:80])
    # 整理影片元数据（标题 + 简介 + 演员 + 标签），与字幕一并喂给 LLM 提升人物关系与章节一致性
    plot_txt = str(meta.get("plot") or "").strip()[:800]
    actors_raw = str(meta.get("actors") or "").strip()
    tags_raw = str(meta.get("tags") or "").strip()
    try:
        a_arr = json.loads(actors_raw) if actors_raw.startswith("[") else [actors_raw]
        actors_txt = "、".join(str(x).strip() for x in a_arr if str(x).strip())[:160]
    except Exception:
        actors_txt = actors_raw[:160]
    try:
        t_arr = json.loads(tags_raw) if tags_raw.startswith("[") else [tags_raw]
        tags_txt = "、".join(str(x).strip() for x in t_arr if str(x).strip())[:240]
    except Exception:
        tags_txt = tags_raw[:240]

    dur_min = max(1, int(round((cues[-1]["e"] - cues[0]["s"]) / 60000.0))) if len(cues) >= 2 else 60
    if len(cues) < 160 and dur_min < 70:
        chapter_guide = "约 6-10 个（按剧情自然起伏增减，不必凑数）"
    elif len(cues) < 380 and dur_min < 130:
        chapter_guide = "约 10-15 个（长剧情自然展开，不强行压缩）"
    else:
        chapter_guide = "约 12-20 个（充分呈现完整起承转合与多场过渡，最多不超过 22 个）"

    # 严格静态化 sys_prompt（不含任何单部影片变量），确保跨片 100% 命中 DeepSeek 前缀 KV Cache
    sys_prompt = (
        "你是资深电影剪辑师与剧情编导。请结合「影片标题、官方简介」与「带行号(#1,#2...)的完整字幕台词」，输出严格合法的 JSON 对象（不要任何多余解释）。\n"
        "核心叙事准则（极重要）：\n"
        "- 务必完全忽略任何残留的片头免责声明、版权警告、未成年提示、字幕组署名、网址或广告水印，绝不要把这类无关内容拆成章节！\n"
        "- 人物称谓、关系设定与故事走向必须与影片标题和官方简介保持一致，不要凭空臆造与简介矛盾的设定。\n"
        "- **不要机械固定段数 & 一章一场景**：优先在 `[--- 转场/静默 ---]` 标记处自然切分场景边界，按真实的「时间推移 / 地点切换 / 关系转折 / 情绪递进」自然分幕；避免把两个不同地点硬塞在同一章，也避免把同一连续对话硬拆成碎章。\n"
        "- 注：字幕中的 `#A-#B [喘息/拟声 N行]` 表示连续纯拟声喘息段（中间所有实义对话已原样保留），其起止行号正常计入对应章节范围及 `nsfw` 亲密高潮判定。\n"
        "- **必须完整覆盖至片尾结局**：从正片第一句有效剧情对白一路顺畅推进到影片末尾（最后一章的 end_line 须覆盖至接近字幕最后一行），绝不能在中途戛然而止！相邻章节须首尾衔接，不要留下大段未交代的剧情空白。\n"
        "JSON 字段要求：\n"
        "1. summary: 两三句话精炼概括影片核心人物关系、关键转折与故事收束（克制、电影感、中文，60-110字）。\n"
        "2. plot_tags: 按本片实际包含的剧情桥段自然挑选（不凑数、不机械截断：剧情单一可只选 1-2 个，多线或情节丰富可选 5-10 个）。\n"
        "3. candidate_tags: 若词库不足，可按需提议最多 4 个新的2-6字高区分度中文成人剧情桥段词（贴合中文老司机常用表述，如相部屋共处、肉体偿债、战败恶堕、温泉调教、当面NTR、醉后失控、职场潜规则、秘密要挟等；否则空数组）。\n"
        "4. chapters: 按时间升序、首尾衔接、不重叠的自然分幕数组（参考规模见下方影片信息），每项包含：\n"
        "   - start_line (int): 起始台词行号（第一章从正片第一句有效剧情对白开始，后续章紧接前章之后）\n"
        "   - end_line (int): 结束台词行号（最后一章须覆盖至影片结尾对白）\n"
        "   - kind (str): 'plot'（剧情推进/人物冲突/对话铺垫/结局收束）或 'nsfw'（大段亲密互动/高潮片段）\n"
        "   - title (str): 4-10字精炼章节短标题（中文，无标点）\n"
        "   - detail (str): 30-70字完整说明本幕地点、事件起因、人物反应与情绪推进（承上启下，不跳脱）\n"
        "   - quote_line (int): 本章内最具戏剧张力或代表性的一句真实台词行号（优先选实义对白，不要选纯喘息行）\n"
        "   - spoiler (bool): 若属于核心结局反转或终章剧透点则为 true，否则 false。\n"
        f"可选受控桥段词库：[{vocab_str}]"
    )
    meta_block = [
        f"影片番号：{meta.get('number', '')}",
        f"影片标题：{meta.get('title', '')}",
    ]
    if actors_txt:
        meta_block.append(f"主要演员：{actors_txt}")
    if tags_txt:
        meta_block.append(f"影片标签：{tags_txt}")
    if plot_txt:
        meta_block.append(f"影片简介：{plot_txt}")
    meta_block.append(f"字幕跨度：约 {dur_min} 分钟，有效台词共 {len(cues)} 行（#1 ~ #{len(cues)}，最后一章 end_line 须覆盖至接近 #{len(cues)}）")
    meta_block.append(f"参考章节规模：{chapter_guide}")
    user_prompt = "\n".join(meta_block) + f"\n--- 字幕台词 ---\n{transcript}"

    _bf_stage(mid, f"正在调用 LLM 拆解剧情章节（{len(cues)} 行台词）…")
    parsed, tok_in, tok_out, err = _call_llm_json(cfg, sys_prompt, user_prompt, mid, max_tokens=4096)
    if parsed is None:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO media_plot_meta(metadata_id, subtitle_sha256, prompt_ver, status, fail_count, source, error, updated_at) "
                "VALUES(?, ?, ?, 'failed', 1, ?, ?, ?) "
                "ON CONFLICT(metadata_id) DO UPDATE SET status='failed', fail_count=fail_count+1, error=excluded.error, updated_at=excluded.updated_at",
                (mid, sha, PROMPT_VER, sub_src, err, A.now_iso()),
            )
            conn.commit()
        return {"ok": False, "status": "failed", "error": err}

    cue_map = {c["i"]: c for c in cues}
    max_i = len(cues)
    raw_chapters = parsed.get("chapters") or []
    total_ch_n = min(len(raw_chapters), 24)
    clean_chapters: list[dict] = []
    for idx, ch in enumerate(raw_chapters[:24], start=1):
        if not isinstance(ch, dict):
            continue
        _bf_stage(mid, f"正在抽取章节关键帧（{idx}/{total_ch_n}）…")
        sl = max(1, min(max_i, int(ch.get("start_line") or 1)))
        el = max(sl, min(max_i, int(ch.get("end_line") or sl)))
        ql = max(sl, min(el, int(ch.get("quote_line") or sl)))
        s_ms = int(cue_map[sl]["s"])
        e_ms = int(cue_map[el]["e"])
        q_ms = int(cue_map[ql]["s"])
        q_txt = str(cue_map[ql]["t"])[:140]
        kind = "nsfw" if str(ch.get("kind") or "").lower() == "nsfw" else "plot"
        title = str(ch.get("title") or f"第{idx}幕").strip()[:28]
        detail = str(ch.get("detail") or "").strip()[:220]
        spoiler = 1 if bool(ch.get("spoiler")) else 0
        thumb_ms = _extract_chapter_thumb(video_path, mid, idx, q_ms if kind == "plot" else s_ms)
        clean_chapters.append({
            "idx": idx, "start_ms": s_ms, "end_ms": max(e_ms, s_ms + 3000),
            "kind": kind, "title": title, "detail": detail,
            "quote_line": ql, "quote_ms": q_ms, "quote_text": q_txt,
            "spoiler": spoiler, "thumb_ms": thumb_ms,
        })

    if not clean_chapters:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO media_plot_meta(metadata_id, subtitle_sha256, prompt_ver, status, fail_count, source, error, updated_at) "
                "VALUES(?, ?, ?, 'failed', 1, ?, '未解析出有效章节', ?) "
                "ON CONFLICT(metadata_id) DO UPDATE SET status='failed', fail_count=fail_count+1, error=excluded.error, updated_at=excluded.updated_at",
                (mid, sha, PROMPT_VER, sub_src, A.now_iso()),
            )
            conn.commit()
        return {"ok": False, "status": "failed", "error": "LLM 未输出有效章节"}

    summary = str(parsed.get("summary") or "").strip()[:300]
    p_tags = [str(x) for x in (parsed.get("plot_tags") or []) if isinstance(x, str)]
    c_tags = [str(x) for x in (parsed.get("candidate_tags") or []) if isinstance(x, str)]

    with A.user_db() as conn:
        conn.execute("DELETE FROM media_chapters WHERE metadata_id = ?", (mid,))
        # 章节重拆后同步作废旧轻小说缓存，确保轻小说幕数与新章节严格对齐
        conn.execute("DELETE FROM story_scripts WHERE metadata_id = ?", (mid,))
        try:
            conn.execute("DELETE FROM story_scripts_v2 WHERE metadata_id = ?", (mid,))
        except Exception:
            pass
        for ch in clean_chapters:
            conn.execute(
                "INSERT INTO media_chapters(metadata_id, idx, start_ms, end_ms, kind, title, detail, "
                "quote_line, quote_ms, quote_text, spoiler, thumb_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, ch["idx"], ch["start_ms"], ch["end_ms"], ch["kind"], ch["title"], ch["detail"],
                 ch["quote_line"], ch["quote_ms"], ch["quote_text"], ch["spoiler"], ch["thumb_ms"]),
            )
        _resolve_and_bind_tags(conn, mid, p_tags, c_tags)
        conn.execute(
            "INSERT INTO media_plot_meta(metadata_id, summary, subtitle_sha256, prompt_ver, status, fail_count, source, error, updated_at) "
            "VALUES(?, ?, ?, ?, 'done', 0, ?, '', ?) "
            "ON CONFLICT(metadata_id) DO UPDATE SET summary=excluded.summary, subtitle_sha256=excluded.subtitle_sha256, "
            "prompt_ver=excluded.prompt_ver, status='done', fail_count=0, source=excluded.source, error='', updated_at=excluded.updated_at",
            (mid, summary, sha, PROMPT_VER, sub_src, A.now_iso()),
        )
        conn.commit()
    return {"ok": True, "status": "done", "metadata_id": mid, "chapters": len(clean_chapters),
            "tok_in": tok_in, "tok_out": tok_out}


def _schedule_analyze(mid: int, force: bool = False) -> bool:
    with _LOCK:
        if mid in _INFLIGHT:
            return False
        _INFLIGHT.add(mid)

    def _run():
        try:
            analyze_item(mid, force=force)
        finally:
            with _LOCK:
                _INFLIGHT.discard(mid)

    _ANALYZE_POOL.submit(_run)
    return True


# ---- 后台分批预热与费用估算 ------------------------------------------------

def _pending_mids_for_backfill(limit: int = 100) -> list[int]:
    """智能排优待回填影片：
      1. 优先挑「已有缓存字幕（subtitle_item / subtitle_choice）」或「带外挂字幕标记（has_external_subtitle=1）」的影片；
      2. 若某片此前判过 no_sub，只有在其后真的新补了字幕（字幕时间戳晚于 no_sub 记录）时才重新纳入，彻底杜绝老无效缓存导致的 1/1 死循环；
      3. 全库顺序扫描（不再硬截断前 600 部），保证存量片库全部能被回填覆盖。
    """
    done_hard: set[int] = set()
    no_sub_at: dict[int, str] = {}
    has_cached_sub: list[int] = []
    try:
        with A.user_db() as conn:
            for r in conn.execute(
                "SELECT metadata_id, status, fail_count, updated_at FROM media_plot_meta"
            ).fetchall():
                mid = int(r["metadata_id"])
                st = str(r["status"] or "")
                fc = int(r["fail_count"] or 0)
                if st in ("done", "no_plot", "too_long") or fc >= 2:
                    done_hard.add(mid)
                elif st == "no_sub":
                    no_sub_at[mid] = str(r["updated_at"] or "")
            sub_rows = conn.execute(
                "SELECT item_id, MAX(ts) AS latest_ts FROM ("
                "  SELECT item_id, COALESCE(updated_at, '') AS ts FROM subtitle_choice "
                "  UNION ALL "
                "  SELECT item_id, COALESCE(created_at, '') AS ts FROM subtitle_item"
                ") WHERE item_id > 0 GROUP BY item_id ORDER BY item_id DESC"
            ).fetchall()
            for r in sub_rows:
                iid = int(r[0] or 0)
                latest_ts = str(r[1] or "")
                if iid <= 0 or iid in done_hard:
                    continue
                if iid in no_sub_at:
                    # 只有字幕在判为 no_sub 之后被重新写入/更新，才重新纳入候选
                    if not latest_ts or latest_ts <= no_sub_at[iid]:
                        continue
                has_cached_sub.append(iid)
    except Exception:
        pass
    out: list[int] = []
    seen: set[int] = set()
    # 1. 已有 SubtitleStore 有效缓存字幕的影片绝对优先
    for mid in has_cached_sub:
        if mid not in seen:
            seen.add(mid)
            out.append(mid)
            if len(out) >= limit:
                return out
    # 2. 全库按「有外挂字幕优先 → 新入库优先」遍历，跳过已处理/已判无字幕的影片，不再写死 LIMIT 600
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT m.id, MAX(CASE WHEN f.has_external_subtitle = 1 THEN 1 ELSE 0 END) AS has_ext "
                "FROM metadata m JOIN media_files f ON f.metadata_id = m.id "
                "WHERE f.metadata_id IS NOT NULL "
                "GROUP BY m.id ORDER BY has_ext DESC, m.id DESC"
            ).fetchall()
            for r in rows:
                mid = int(r["id"])
                if mid in seen or mid in done_hard or mid in no_sub_at:
                    continue
                seen.add(mid)
                out.append(mid)
                if len(out) >= limit:
                    break
    except Exception:
        pass
    return out


def _run_backfill(limit: int, explicit_mids: list[int] | None = None) -> None:
    global _BACKFILL_RUNNING
    _BACKFILL_STOP.clear()
    _BACKFILL_LIVE.update({
        "current_mid": 0, "current_number": "", "current_stage": "正在筛选待回填影片…",
        "last_status": "starting", "last_error": "", "recent_log": [],
    })
    mids = explicit_mids if explicit_mids is not None else _pending_mids_for_backfill(limit)
    done = skipped = failed = 0
    quota_hit = False
    offpeak_wait_note = ""
    num_map: dict[int, str] = {}
    if mids:
        try:
            ph = ",".join("?" for _ in mids)
            with A.amane_db() as conn:
                for r in conn.execute(f"SELECT id, number FROM metadata WHERE id IN ({ph})", mids).fetchall():
                    num_map[int(r["id"])] = str(r["number"] or "")
        except Exception:
            pass
    with A.user_db() as conn:
        conn.execute(
            "UPDATE chapters_backfill_state SET status='running', total=?, done=0, skipped=0, failed=0, updated_at=? WHERE id=1",
            (len(mids), A.now_iso()),
        )
        conn.commit()
    try:
        for mid in mids:
            if _BACKFILL_STOP.is_set() or get_ai_settings().get("paused", "0") == "1":
                break
            op_blk, op_note = _backfill_offpeak_blocked()
            if op_blk:
                offpeak_wait_note = op_note
                _BACKFILL_LIVE["current_stage"] = op_note
                break
            cur_num = num_map.get(mid, f"#{mid}")
            _BACKFILL_LIVE.update({
                "current_mid": mid, "current_number": cur_num,
                "current_stage": "准备分析…", "last_status": "analyzing", "last_error": "",
            })
            res = analyze_item(mid, force=False)
            st = str(res.get("status") or "")
            err_s = str(res.get("error") or "")
            log_detail = ""
            if st in ("done", "cached"):
                done += 1
                ch_n = int(res.get("chapters") or 0)
                log_detail = f"已拆 {ch_n} 幕" if ch_n > 0 else "命中缓存"
            elif st in ("no_sub", "no_plot", "too_long"):
                skipped += 1
                log_detail = "无字幕" if st == "no_sub" else ("台词过少" if st == "no_plot" else "字幕过长")
            elif st in ("paused", "quota_exceeded"):
                if st == "quota_exceeded":
                    quota_hit = True
                    _BACKFILL_LIVE["last_error"] = err_s or "已触发今日预算或片数上限"
                break
            else:
                failed += 1
                log_detail = err_s[:36] or "分析失败"
            rlog = list(_BACKFILL_LIVE.get("recent_log") or [])
            rlog.insert(0, {"number": cur_num, "status": st, "detail": log_detail})
            _BACKFILL_LIVE.update({
                "last_status": st,
                "last_error": err_s[:120],
                "current_stage": f"{cur_num} · {log_detail}",
                "recent_log": rlog[:5],
            })
            with A.user_db() as conn:
                conn.execute(
                    "UPDATE chapters_backfill_state SET done=?, skipped=?, failed=?, updated_at=? WHERE id=1",
                    (done, skipped, failed, A.now_iso()),
                )
                conn.commit()
        if quota_hit:
            final_st = "quota_exceeded"
        elif offpeak_wait_note:
            final_st = "waiting_offpeak"
        elif _BACKFILL_STOP.is_set() or get_ai_settings().get("paused", "0") == "1":
            final_st = "paused"
        else:
            final_st = "done"
        _BACKFILL_LIVE.update({"current_mid": 0, "current_number": "", "current_stage": offpeak_wait_note})
        with A.user_db() as conn:
            conn.execute(
                "UPDATE chapters_backfill_state SET status=?, done=?, skipped=?, failed=?, updated_at=? WHERE id=1",
                (final_st, done, skipped, failed, A.now_iso()),
            )
            conn.commit()
    finally:
        _BACKFILL_RUNNING = False


def _start_backfill_async(limit: int, explicit_mids: list[int] | None = None) -> bool:
    """统一异步启动入口：同步写入 status='running' 再启线程，彻底消灭前端首次轮询的竞态。"""
    global _BACKFILL_RUNNING
    if _BACKFILL_RUNNING:
        return False
    _BACKFILL_RUNNING = True
    _BACKFILL_STOP.clear()
    _BACKFILL_LIVE.update({
        "current_mid": 0, "current_number": "", "current_stage": "正在筛选待回填影片…",
        "last_status": "starting", "last_error": "", "recent_log": [],
    })
    try:
        with A.user_db() as conn:
            conn.execute(
                "UPDATE chapters_backfill_state SET status='running', total=?, done=0, skipped=0, failed=0, updated_at=? WHERE id=1",
                (len(explicit_mids) if explicit_mids is not None else int(limit), A.now_iso()),
            )
            conn.commit()
    except Exception:
        pass
    t = threading.Thread(target=_run_backfill, args=(limit, explicit_mids), daemon=True, name="plot-backfill")
    t.start()
    return True


def _recent_new_mids(limit: int = 10) -> list[int]:
    """warm_mode='new_only'：查找最近 48 小时新入库且尚未拆解的影片。"""
    done_ids: set[int] = set()
    try:
        with A.user_db() as conn:
            for r in conn.execute("SELECT metadata_id FROM media_plot_meta WHERE status IN ('done','no_plot','too_long') OR fail_count >= 2").fetchall():
                done_ids.add(int(r["metadata_id"]))
    except Exception:
        pass
    out: list[int] = []
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT DISTINCT m.id FROM metadata m JOIN media_files f ON f.metadata_id = m.id "
                "WHERE m.created_at >= datetime('now', '-2 days') ORDER BY m.id DESC LIMIT 40"
            ).fetchall()
            for r in rows:
                mid = int(r["id"])
                if mid not in done_ids:
                    out.append(mid)
                    if len(out) >= limit:
                        break
    except Exception:
        pass
    return out


def _auto_warm_scheduler_loop() -> None:
    """后台温和预热调度线程：让 warm_mode='backfill'（分批回填）与 'new_only'（仅新入库）真正生效。"""
    _WARM_WAKE.wait(timeout=25.0)
    while True:
        _WARM_WAKE.clear()
        try:
            if not _BACKFILL_RUNNING and time.time() >= _AUTO_WARM_SUPPRESS_UNTIL:
                cfg = _public_ai_config()
                mode = str(cfg.get("warm_mode") or "on_demand")
                if cfg["llm_configured"] and not cfg["paused"] and mode in ("backfill", "new_only"):
                    op_blk, op_note = _backfill_offpeak_blocked()
                    if op_blk:
                        _BACKFILL_LIVE["current_stage"] = op_note
                    else:
                        day_films, day_tokens, _ = _today_usage()
                        rem_films = int(cfg["daily_max_films"]) - day_films
                        if rem_films > 0 and day_tokens < int(cfg["daily_max_tokens"]):
                            if mode == "backfill":
                                batch_n = max(1, min(10, rem_films))
                                mids = _pending_mids_for_backfill(batch_n)
                                if mids:
                                    A.log(f"INFO plot_chapters 自动分批回填启动: {len(mids)} 部")
                                    _start_backfill_async(len(mids), explicit_mids=mids)
                            elif mode == "new_only":
                                mids = _recent_new_mids(min(6, rem_films))
                                if mids:
                                    A.log(f"INFO plot_chapters 自动新片拆解启动: {len(mids)} 部")
                                    _start_backfill_async(len(mids), explicit_mids=mids)
        except Exception as exc:
            A.log(f"WARN plot_chapters 自动预热调度异常: {exc}")
        _WARM_WAKE.wait(timeout=90.0)


def _start_warm_scheduler_once() -> None:
    global _WARM_DAEMON_STARTED
    if _WARM_DAEMON_STARTED:
        return
    _WARM_DAEMON_STARTED = True
    threading.Thread(target=_auto_warm_scheduler_loop, daemon=True, name="plot-warm-sched").start()


# ---- HTTP 路由 --------------------------------------------------------------

def _read_chapters_payload(mid: int) -> dict:
    cfg = _public_ai_config()
    with A.user_db() as conn:
        meta = conn.execute("SELECT * FROM media_plot_meta WHERE metadata_id = ?", (mid,)).fetchone()
        ch_rows = conn.execute(
            "SELECT idx, start_ms, end_ms, kind, title, detail, quote_line, quote_ms, quote_text, spoiler, thumb_ms "
            "FROM media_chapters WHERE metadata_id = ? ORDER BY idx ASC",
            (mid,),
        ).fetchall()
        tag_rows = conn.execute(
            "SELECT t.id, t.name, t.status FROM plot_tags t "
            "JOIN media_plot_tags mpt ON mpt.tag_id = t.id "
            "WHERE mpt.metadata_id = ? ORDER BY t.count DESC, t.id ASC",
            (mid,),
        ).fetchall()
    chapters = []
    for r in ch_rows:
        idx = int(r["idx"])
        tfile = os.path.join(_thumb_dir(), f"{mid}_{idx}.jpg")
        chapters.append({
            "idx": idx,
            "start_ms": int(r["start_ms"]),
            "end_ms": int(r["end_ms"]),
            "kind": str(r["kind"]),
            "title": str(r["title"]),
            "detail": str(r["detail"]),
            "quote_line": int(r["quote_line"]),
            "quote_ms": int(r["quote_ms"]),
            "quote_text": str(r["quote_text"]),
            "spoiler": bool(r["spoiler"]),
            "thumb_ms": int(r["thumb_ms"]),
            "thumb": f"/api/user/chapters/{mid}/thumb/{idx}" if os.path.isfile(tfile) else "",
        })
    with _LOCK:
        analyzing = mid in _INFLIGHT
    return {
        "ok": True,
        "metadata_id": mid,
        "status": "analyzing" if analyzing else (str(meta["status"]) if meta else "none"),
        "summary": str(meta["summary"]) if meta else "",
        "source": str(meta["source"]) if meta else "",
        "error": str(meta["error"]) if meta else "",
        "tags": [{"id": int(t["id"]), "name": str(t["name"]), "status": str(t["status"])} for t in tag_rows],
        "chapters": chapters,
        "llm_configured": cfg["llm_configured"],
        "paused": cfg["paused"],
    }


def route_get_chapters(handler, query, mid_s):
    mid = int(mid_s)
    return handler._json(_read_chapters_payload(mid))


def route_analyze_chapters(handler, query, *_):
    body = handler._body()
    try:
        mid = int(body.get("metadata_id") or 0)
    except (TypeError, ValueError):
        return handler._error(422, "metadata_id 必填")
    if mid <= 0:
        return handler._error(422, "metadata_id 无效")
    force = bool(body.get("force", False))
    sync = bool(body.get("sync", False))
    cfg = _public_ai_config()
    if not cfg["llm_configured"]:
        return handler._json({"ok": False, "status": "unconfigured", "error": "请先在「设置 → AI 与智能分析」配置 LLM API Key"})
    if sync:
        res = analyze_item(mid, force=force)
        payload = _read_chapters_payload(mid)
        payload["result"] = res
        return handler._json(payload)
    started = _schedule_analyze(mid, force=force)
    return handler._json({"ok": True, "metadata_id": mid, "status": "analyzing", "started": started})


_FRAME_LOCKS: dict[str, threading.Lock] = {}
_FRAME_LOCKS_GUARD = threading.Lock()


def _frame_lock(key: str) -> threading.Lock:
    with _FRAME_LOCKS_GUARD:
        lk = _FRAME_LOCKS.get(key)
        if lk is None:
            if len(_FRAME_LOCKS) > 2000:
                _FRAME_LOCKS.clear()
            lk = threading.Lock()
            _FRAME_LOCKS[key] = lk
        return lk


def _primary_video_for(mid: int) -> str:
    files = _media_files_for(mid)
    if not files:
        return ""
    files_sorted = sorted(files, key=lambda f: (0 if str(f.get("path") or "").startswith("/media/") else 1, int(f["id"])))
    for f in files_sorted:
        vp = _map_media_path(f["path"])
        if vp and os.path.isfile(vp):
            return vp
    return _map_media_path(files_sorted[0]["path"])


def _extract_frame_bytes(video_path: str, target_ms: int, min_ms: int, max_ms: int) -> tuple[bytes, float]:
    """在严格限定区间 [min_ms, max_ms] 内抽取一帧清晰非黑画面，返回 (jpeg_bytes, clarity_score)。"""
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg or not video_path or not os.path.isfile(video_path):
        return b"", -1.0
    lo = max(0, int(min_ms))
    hi = max(lo, int(max_ms))
    base_ms = max(lo, min(hi, int(target_ms)))
    offsets = (0,) if video_path.startswith("/media2") else (0, 800, -800)
    best_bytes = b""
    best_score = -1.0
    for off in offsets:
        ms = max(lo, min(hi, base_ms + off))
        sec = f"{ms / 1000.0:.2f}"
        try:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", sec, "-i", video_path,
                 "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=35 if video_path.startswith("/media2") else 12,
            )
            raw = proc.stdout
            if proc.returncode != 0 or len(raw) < 2048:
                continue
            sc = float(len(raw))
            try:
                from PIL import Image, ImageStat
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                st = ImageStat.Stat(im)
                luma = 0.299 * st.mean[0] + 0.587 * st.mean[1] + 0.114 * st.mean[2]
                std = sum(st.stddev) / 3.0
                if luma < 18 or luma > 242:
                    sc = std * 0.2
                else:
                    sc = std * 100.0 + len(raw) * 0.01
            except Exception:
                pass
            if sc > best_score:
                best_score = sc
                best_bytes = raw
            if best_score > 1200.0:
                break
        except Exception:
            continue
    return best_bytes, best_score


def _frame_sig(jpg_bytes: bytes) -> tuple[list[float], int] | None:
    """计算低开销视觉指纹：(16x12 归一化 RGB 特征向量, 64-bit 水平 dHash)，用于同章 3 帧去重。"""
    if not jpg_bytes:
        return None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(jpg_bytes)).convert("RGB")
        small = im.resize((16, 12), Image.Resampling.BILINEAR)
        px = list(small.getdata())
        vec = [float(c) / 255.0 for rgb in px for c in rgb]
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vec = [v / norm for v in vec]
        gray = im.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
        gp = list(gray.getdata())
        dh = 0
        bit = 0
        for row in range(8):
            base = row * 9
            for col in range(8):
                if gp[base + col] > gp[base + col + 1]:
                    dh |= (1 << bit)
                bit += 1
        return vec, dh
    except Exception:
        return None


def _frame_max_sim(sig: tuple[list[float], int] | None, others: list[tuple[list[float], int]]) -> tuple[float, int]:
    """返回与同章已有帧之间的 (最高余弦相似度, 最小 dHash 汉明距离)。"""
    if not sig or not others:
        return 0.0, 64
    v0, h0 = sig
    max_cos = 0.0
    min_ham = 64
    for v1, h1 in others:
        cos = sum(a * b for a, b in zip(v0, v1))
        ham = (h0 ^ h1).bit_count()
        if cos > max_cos:
            max_cos = cos
        if ham < min_ham:
            min_ham = ham
    return max_cos, min_ham


def _is_dup_frame(sig: tuple[list[float], int] | None, others: list[tuple[list[float], int]]) -> bool:
    if not sig or not others:
        return False
    cos, ham = _frame_max_sim(sig, others)
    return cos >= 0.915 or ham <= 10


def _sibling_frame_sigs(mid: int, idx: int, cur_slot: int) -> list[tuple[list[float], int]]:
    """读取同一章节已落盘的其他槽位帧指纹，供视觉去重比对。"""
    tdir = _thumb_dir()
    prefix = f"{mid}_{idx}_f"
    out: list[tuple[list[float], int]] = []
    try:
        for fn in os.listdir(tdir):
            if not (fn.startswith(prefix) and fn.endswith(".jpg")):
                continue
            rest = fn[len(prefix):]
            m = re.match(r"^(\d+)_", rest)
            if not m or int(m.group(1)) == cur_slot:
                continue
            fp = os.path.join(tdir, fn)
            try:
                sig = _frame_sig(open(fp, "rb").read())
                if sig:
                    out.append(sig)
            except OSError:
                continue
    except OSError:
        pass
    return out


def _extract_frame_at_ms(video_path: str, out_path: str, target_ms: int, min_ms: int, max_ms: int,
                         avoid_sigs: list[tuple[list[float], int]] | None = None) -> bool:
    """在严格限定区间 [min_ms, max_ms] 内抽取一帧清晰且与同章其他帧视觉差异明显的画面保存到 out_path。"""
    lo = max(0, int(min_ms))
    hi = max(lo + 1000, int(max_ms))
    span = max(3000, hi - lo)
    base_ms = max(lo, min(hi, int(target_ms)))

    raw0, sc0 = _extract_frame_bytes(video_path, base_ms, lo, hi)
    if not raw0:
        return False

    best_raw = raw0
    if avoid_sigs:
        sig0 = _frame_sig(raw0)
        if _is_dup_frame(sig0, avoid_sigs):
            cos0, ham0 = _frame_max_sim(sig0, avoid_sigs)
            # 画面过于雷同：在同章区间内探测最多 5 个错位时间点，挑差异最大且清晰的一帧
            best_div = (1.0 - cos0) * 1.2 + (ham0 / 64.0)
            shifts = (
                int(span * 0.14), -int(span * 0.14),
                int(span * 0.27), -int(span * 0.27),
                int(span * 0.40),
            )
            tried: set[int] = {base_ms}
            for sh in shifts:
                cand_ms = max(lo + 500, min(hi - 500, base_ms + sh))
                if abs(cand_ms - base_ms) < 2500 or cand_ms in tried:
                    continue
                tried.add(cand_ms)
                raw_c, sc_c = _extract_frame_bytes(video_path, cand_ms, lo, hi)
                if not raw_c or sc_c < 200.0:
                    continue
                sig_c = _frame_sig(raw_c)
                cos_c, ham_c = _frame_max_sim(sig_c, avoid_sigs)
                div_c = (1.0 - cos_c) * 1.2 + (ham_c / 64.0)
                if div_c > best_div:
                    best_div = div_c
                    best_raw = raw_c
                if not _is_dup_frame(sig_c, avoid_sigs):
                    break
    try:
        with open(out_path, "wb") as fh:
            fh.write(best_raw)
        return True
    except OSError:
        return False


def _pick_chapter_three_times(start_ms: int, end_ms: int, cues: list[dict], seed_val: int | None = None) -> list[int]:
    """在对应章节的严格时间区间 [start_ms, end_ms] 内，按前/中/后三段挑选 3 个视觉与时间充分错开的递进时间点。"""
    import random
    rng = random.Random(seed_val) if seed_val is not None else random.Random()
    lo = max(0, int(start_ms))
    hi = max(lo + 3000, int(end_ms))
    span = hi - lo
    # 拉开前/中/后三段间隔，降低同机位连续帧撞脸概率
    bands = ((0.06, 0.26), (0.40, 0.60), (0.74, 0.94))
    in_cues = [int(c["s"]) for c in cues if lo <= int(c["s"]) <= hi]
    min_gap = max(3500, span // 5)
    picked: list[int] = []
    for a, b in bands:
        b_lo = lo + int(span * a)
        b_hi = max(b_lo + 200, lo + int(span * b))
        band_cues = [t for t in in_cues if b_lo <= t <= b_hi]
        if band_cues:
            t = rng.choice(band_cues) + rng.randint(-400, 600)
        else:
            t = rng.randint(b_lo, b_hi)
        t = max(lo, min(hi, t))
        if picked and t <= picked[-1] + min_gap:
            t = min(hi, picked[-1] + min_gap)
        picked.append(int(t))
    return picked


def _build_story_frame_urls(mid: int, idx: int, start_ms: int, end_ms: int, cues: list[dict], seed_val: int | None = None) -> list[str]:
    times = _pick_chapter_three_times(start_ms, end_ms, cues, seed_val=seed_val)
    return [f"/api/user/chapters/{mid}/frame/{idx}?slot={slot}&t={t_ms}" for slot, t_ms in enumerate(times)]


def _prewarm_story_frames_bg(mid: int, frame_specs: list[tuple[int, int, int, int, int]]) -> None:
    """后台按章顺序预热前几幕的 3 帧去重分镜图，让翻页秒出且同章不撞脸。"""
    def _worker():
        vpath = _primary_video_for(mid)
        if not vpath or not os.path.isfile(vpath):
            return
        for idx, slot, t_ms, s_ms, e_ms in frame_specs[:9]:
            out_path = os.path.join(_thumb_dir(), f"{mid}_{idx}_f{slot}_{t_ms}.jpg")
            if os.path.isfile(out_path):
                continue
            lk = _frame_lock(f"ch:{mid}:{idx}")
            with lk:
                if not os.path.isfile(out_path):
                    avoid = _sibling_frame_sigs(mid, idx, slot)
                    _extract_frame_at_ms(vpath, out_path, t_ms, s_ms, e_ms, avoid_sigs=avoid)
    threading.Thread(target=_worker, daemon=True, name=f"story-frames-{mid}").start()


def route_chapter_thumb(handler, query, mid_s, idx_s):
    path = os.path.join(_thumb_dir(), f"{int(mid_s)}_{int(idx_s)}.jpg")
    if not os.path.isfile(path):
        return handler._error(404, "章节缩略图不存在")
    data = open(path, "rb").read()
    handler.send_response(200)
    handler.send_header("Content-Type", "image/jpeg")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "public, max-age=86400")
    handler.end_headers()
    handler.wfile.write(data)


def route_chapter_frame(handler, query, mid_s, idx_s):
    """GET /api/user/chapters/{mid}/frame/{idx}?slot=0..2&t=<ms>
    按需抽取并缓存指定章节时间区间 [start_ms, end_ms] 内的真实画面帧（严格不跨章越界）。
    """
    mid = int(mid_s)
    idx = int(idx_s)
    try:
        slot = max(0, min(int((query.get("slot") or ["0"])[0]), 5))
    except ValueError:
        slot = 0
    try:
        req_ms = max(0, int((query.get("t") or ["0"])[0]))
    except ValueError:
        req_ms = 0

    with A.user_db() as conn:
        ch = conn.execute(
            "SELECT start_ms, end_ms, quote_ms FROM media_chapters WHERE metadata_id = ? AND idx = ?",
            (mid, idx),
        ).fetchone()
    if not ch:
        return handler._error(404, "章节不存在")
    s_ms = max(0, int(ch["start_ms"] or 0))
    e_ms = max(s_ms + 3000, int(ch["end_ms"] or (s_ms + 3000)))
    # 严格钳制在对应章节 [start_ms, end_ms] 内，绝不抽到其他章节的画面！
    t_ms = max(s_ms, min(e_ms, req_ms if req_ms > 0 else int(ch["quote_ms"] or s_ms)))

    out_path = os.path.join(_thumb_dir(), f"{mid}_{idx}_f{slot}_{t_ms}.jpg")
    if not os.path.isfile(out_path):
        # 使用按章级锁，确保同章 3 个槽位依次落盘并相互完成视觉去重
        lk = _frame_lock(f"ch:{mid}:{idx}")
        with lk:
            if not os.path.isfile(out_path):
                vpath = _primary_video_for(mid)
                avoid = _sibling_frame_sigs(mid, idx, slot)
                ok = _extract_frame_at_ms(vpath, out_path, t_ms, s_ms, e_ms, avoid_sigs=avoid) if vpath else False
                if not ok:
                    fallback = os.path.join(_thumb_dir(), f"{mid}_{idx}.jpg")
                    if os.path.isfile(fallback):
                        out_path = fallback
                    else:
                        return handler._error(404, "视频文件暂不可读")

    data = open(out_path, "rb").read()
    handler.send_response(200)
    handler.send_header("Content-Type", "image/jpeg")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "public, max-age=604800")
    handler.end_headers()
    handler.wfile.write(data)


def _first_img(raw: str) -> str:
    if not raw:
        return ""
    s = str(raw).strip()
    if s.startswith("http") or s.startswith("/"):
        return s
    try:
        obj = json.loads(s)
        if isinstance(obj, list):
            for u in obj:
                if isinstance(u, str) and u.strip():
                    return u.strip()
        elif isinstance(obj, dict):
            for v in obj.values():
                if isinstance(v, str) and v.strip():
                    return v.strip()
                if isinstance(v, list):
                    for u in v:
                        if isinstance(u, str) and u.strip():
                            return u.strip()
    except Exception:
        pass
    return ""


def _parse_score(raw: str) -> float:
    if not raw:
        return 0.0
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            for k in ("javdb", "r18dev", "javbus", "avg"):
                v = float(obj.get(k) or 0)
                if v > 0:
                    return v
    except Exception:
        pass
    return 0.0


def route_plot_tags(handler, query, *_):
    featured = (query.get("featured") or ["0"])[0] == "1"
    q = (query.get("q") or [""])[0].strip()
    try:
        limit = max(1, min(int((query.get("limit") or ["40"])[0]), 200))
    except ValueError:
        limit = 40
    with A.user_db() as conn:
        where = "WHERE status IN ('seed', 'promoted')"
        params: list = []
        if featured:
            where += " AND count > 0"
        if q:
            where += " AND name LIKE ?"
            params.append(f"%{q}%")
        rows = conn.execute(
            f"SELECT id, name, category, status, count FROM plot_tags {where} "
            "ORDER BY count DESC, id ASC LIMIT ?",
            params + [limit],
        ).fetchall()
        items = []
        tag_mids_map: dict[int, list[int]] = {}
        all_need_mids: set[int] = set()
        tdir = _thumb_dir()
        for r in rows:
            tid = int(r["id"])
            cnt = int(r["count"])
            sample_mid = 0
            hook_quote = ""
            covers: list[str] = []
            seen_cov: set[str] = set()
            cand_mids: list[int] = []
            if cnt > 0:
                mrows = conn.execute(
                    "SELECT metadata_id FROM media_plot_tags WHERE tag_id = ? ORDER BY metadata_id DESC LIMIT 12",
                    (tid,),
                ).fetchall()
                cand_mids = [int(x["metadata_id"]) for x in mrows]
                tag_mids_map[tid] = cand_mids
                if cand_mids:
                    sample_mid = cand_mids[0]
                    ph_m = ",".join("?" for _ in cand_mids)
                    crows = conn.execute(
                        f"SELECT metadata_id, idx, quote_text, title FROM media_chapters "
                        f"WHERE metadata_id IN ({ph_m}) AND kind = 'plot' "
                        f"ORDER BY metadata_id DESC, idx ASC",
                        cand_mids,
                    ).fetchall()
                    by_mid: dict[int, list[dict]] = {}
                    for cr in crows:
                        by_mid.setdefault(int(cr["metadata_id"]), []).append(dict(cr))
                    for mid in cand_mids:
                        clist = by_mid.get(mid) or []
                        for cr in clist:
                            if not hook_quote:
                                hq = str(cr.get("quote_text") or cr.get("title") or "").strip()
                                if hq:
                                    hook_quote = hq[:60]
                            idx_v = cr.get("idx")
                            if idx_v is not None and len(covers) < 5:
                                tf = os.path.join(tdir, f"{mid}_{int(idx_v)}.jpg")
                                if os.path.isfile(tf):
                                    cu = f"/api/user/chapters/{mid}/thumb/{int(idx_v)}"
                                    if cu not in seen_cov:
                                        covers.append(cu)
                                        seen_cov.add(cu)
                                        break
                    if len(covers) < 5:
                        all_need_mids.update(cand_mids)
            items.append({
                "id": tid,
                "name": str(r["name"]),
                "category": str(r["category"]),
                "status": str(r["status"]),
                "count": cnt,
                "sample_mid": sample_mid,
                "hook_quote": hook_quote,
                "cover": covers[0] if covers else "",
                "covers": covers,
            })
    # 用代表影片的横向封面（优先 thumb_urls，其次 poster_urls）补齐至最多 5 张轮播封面
    if all_need_mids:
        try:
            need_list = list(all_need_mids)
            ph = ",".join("?" for _ in need_list)
            mid_img: dict[int, str] = {}
            with A.amane_db() as conn:
                for r in conn.execute(f"SELECT id, thumb_urls, poster_urls FROM metadata WHERE id IN ({ph})", need_list).fetchall():
                    img = _first_img(r["thumb_urls"]) or _first_img(r["poster_urls"])
                    if img:
                        pub = A.public_image(img)
                        if pub:
                            mid_img[int(r["id"])] = pub
            for it in items:
                covs: list[str] = list(it.get("covers") or [])
                seen_c = set(covs)
                if len(covs) < 5:
                    for mid in tag_mids_map.get(int(it["id"]), []):
                        pub = mid_img.get(mid)
                        if pub and pub not in seen_c:
                            covs.append(pub)
                            seen_c.add(pub)
                            if len(covs) >= 5:
                                break
                it["covers"] = covs[:5]
                it["cover"] = covs[0] if covs else ""
        except Exception:
            pass
    return handler._json({"ok": True, "items": items, "total": len(items)})


def _score_chapter_for_tag(ch: dict, tag_name: str) -> float:
    """按桥段名称对章节正文/标题/台词的相关度打分，用于从影片章节池精准捞出对应桥段片段。"""
    t = str(ch.get("title") or "")
    d = str(ch.get("detail") or "")
    q = str(ch.get("quote_text") or "")
    hay = f"{t} {d} {q}".lower()
    tn = (tag_name or "").strip().lower()
    sc = 0.0
    if tn and tn in t.lower():
        sc += 6.0
    elif tn and tn in hay:
        sc += 4.0
    # 拆 2 字子词做细粒度命中（例如「把柄胁迫」拆「把柄」「胁迫」）
    if len(tn) >= 4:
        for i in range(0, len(tn) - 1, 2):
            sub = tn[i:i + 2]
            if len(sub) == 2 and sub in hay:
                sc += 1.6 if sub in t.lower() else 1.0
    elif len(tn) == 3:
        for sub in (tn[:2], tn[1:]):
            if sub in hay:
                sc += 1.2
    if str(ch.get("kind") or "plot") == "plot":
        sc += 0.9
    if q.strip():
        sc += 0.45
    if d.strip():
        sc += 0.25
    return sc


def route_plot_tag_media(handler, query, tid_s):
    tid = int(tid_s)
    try:
        page = max(1, int((query.get("page") or ["1"])[0]))
        size = max(1, min(int((query.get("page_size") or ["30"])[0]), 100))
    except ValueError:
        page, size = 1, 30
    with A.user_db() as conn:
        tag = conn.execute("SELECT id, name, category, count FROM plot_tags WHERE id = ?", (tid,)).fetchone()
        if not tag:
            return handler._error(404, "桥段标签不存在")
        tag_name = str(tag["name"] or "")
        mids = [int(r["metadata_id"]) for r in conn.execute(
            "SELECT metadata_id FROM media_plot_tags WHERE tag_id = ? ORDER BY metadata_id DESC", (tid,)
        ).fetchall()]
        total = len(mids)
        page_mids = mids[(page - 1) * size: page * size]
        chaps_by_mid: dict[int, list[dict]] = {}
        summary_by_mid: dict[int, str] = {}
        if page_mids:
            ph = ",".join("?" for _ in page_mids)
            for r in conn.execute(
                f"SELECT metadata_id, idx, start_ms, end_ms, kind, title, detail, quote_text "
                f"FROM media_chapters WHERE metadata_id IN ({ph}) ORDER BY metadata_id, idx ASC",
                page_mids,
            ).fetchall():
                chaps_by_mid.setdefault(int(r["metadata_id"]), []).append(dict(r))
            for r in conn.execute(
                f"SELECT metadata_id, summary FROM media_plot_meta WHERE metadata_id IN ({ph})",
                page_mids,
            ).fetchall():
                summary_by_mid[int(r["metadata_id"])] = str(r["summary"] or "")

    items = []
    scenes = []
    tdir = _thumb_dir()
    if page_mids:
        ph = ",".join("?" for _ in page_mids)
        with A.amane_db() as conn:
            rows = conn.execute(
                f"SELECT id, number, title, actors, studio, release, runtime, scores, poster_urls, thumb_urls, updated_at "
                f"FROM metadata WHERE id IN ({ph})",
                page_mids,
            ).fetchall()
            by_id = {int(r["id"]): dict(r) for r in rows}
        for mid in page_mids:
            r = by_id.get(mid)
            if not r:
                continue
            try:
                acts = json.loads(r.get("actors") or "[]")
                if not isinstance(acts, list):
                    acts = []
            except Exception:
                acts = [x.strip() for x in str(r.get("actors") or "").split(",") if x.strip()]
            actors_clean = [str(x) for x in acts[:8]]
            poster_u = A.public_image(_first_img(str(r.get("poster_urls") or "")))
            fanart_u = A.public_image(_first_img(str(r.get("thumb_urls") or "")))
            m_chaps = chaps_by_mid.get(mid) or []
            scored = sorted(
                ((_score_chapter_for_tag(c, tag_name), int(c["idx"]), c) for c in m_chaps),
                key=lambda x: (-x[0], x[1]),
            )
            matched_ch_obj = None
            if scored:
                best_sc, _, best_c = scored[0]
                b_idx = int(best_c["idx"])
                b_tfile = os.path.join(tdir, f"{mid}_{b_idx}.jpg")
                b_thumb = f"/api/user/chapters/{mid}/thumb/{b_idx}" if os.path.isfile(b_tfile) else ""
                matched_ch_obj = {
                    "idx": b_idx,
                    "title": str(best_c.get("title") or ""),
                    "start_ms": int(best_c.get("start_ms") or 0),
                    "end_ms": int(best_c.get("end_ms") or 0),
                    "kind": str(best_c.get("kind") or "plot"),
                    "quote_text": _clean_story_quote(str(best_c.get("quote_text") or "")),
                    "detail": str(best_c.get("detail") or ""),
                    "thumb": b_thumb,
                }
                # 每部片挑 1~2 个最契合该桥段的代表片段（若第 2 幕也明显命中桥段关键词一并收录）
                picks = [scored[0]]
                if len(scored) > 1 and scored[1][0] >= 2.2:
                    picks.append(scored[1])
                for sc_val, _, ch_c in picks:
                    c_idx = int(ch_c["idx"])
                    c_tfile = os.path.join(tdir, f"{mid}_{c_idx}.jpg")
                    c_thumb = f"/api/user/chapters/{mid}/thumb/{c_idx}" if os.path.isfile(c_tfile) else ""
                    scenes.append({
                        "metadata_id": mid,
                        "number": str(r.get("number") or ""),
                        "title": str(r.get("title") or ""),
                        "actors": actors_clean[:3],
                        "studio": str(r.get("studio") or ""),
                        "score": _parse_score(str(r.get("scores") or "")),
                        "poster": poster_u,
                        "fanart": fanart_u,
                        "chapter_idx": c_idx,
                        "chapter_title": str(ch_c.get("title") or ""),
                        "start_ms": int(ch_c.get("start_ms") or 0),
                        "end_ms": int(ch_c.get("end_ms") or 0),
                        "kind": str(ch_c.get("kind") or "plot"),
                        "quote_text": _clean_story_quote(str(ch_c.get("quote_text") or "")),
                        "detail": str(ch_c.get("detail") or ""),
                        "thumb": c_thumb,
                        "match_score": round(float(sc_val), 2),
                    })
            item_obj = {
                "id": mid,
                "number": str(r.get("number") or ""),
                "title": str(r.get("title") or ""),
                "actors": actors_clean,
                "tags": [],
                "studio": str(r.get("studio") or ""),
                "series": "",
                "release": str(r.get("release") or ""),
                "runtime": int(r.get("runtime") or 0),
                "content_type": "",
                "score": _parse_score(str(r.get("scores") or "")),
                "poster": poster_u,
                "fanart": fanart_u,
                "updated_at": str(r.get("updated_at") or ""),
                "position": 0,
                "duration": 0,
                "marks": [],
                "plot_summary": summary_by_mid.get(mid, ""),
            }
            if matched_ch_obj is not None:
                item_obj["matched_chapter"] = matched_ch_obj
            items.append(item_obj)
    # 片段列表按桥段相关度优先（相同分保持影片倒序）
    scenes.sort(key=lambda s: (-float(s.get("match_score") or 0.0), -int(s.get("metadata_id") or 0)))
    return handler._json({
        "ok": True,
        "tag": {"id": int(tag["id"]), "name": tag_name, "count": total},
        "scenes": scenes,
        "items": items,
        "total": total,
        "page": page,
        "page_size": size,
    })


def _resolve_llm_creds(body: dict) -> tuple[str, str, str]:
    cfg = get_ai_settings()
    base = str(body.get("llm_base_url") or cfg.get("llm_base_url") or "").strip().rstrip("/")
    raw_key = str(body.get("llm_api_key") or "").strip()
    if not raw_key or "..." in raw_key or raw_key == "****":
        key = cfg.get("llm_api_key", "").strip()
    else:
        key = raw_key
    model = str(body.get("llm_model") or cfg.get("llm_model") or "deepseek-chat").strip()
    return base, key, model


def _fetch_provider_models(base: str, key: str) -> tuple[list[str], str]:
    if not base or not key:
        return [], "Base URL 或 API Key 未填写"
    url = base[:-len("/chat/completions")] + "/models" if base.endswith("/chat/completions") else f"{base}/models"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        arr = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        ids: list[str] = []
        for x in (arr or []):
            if isinstance(x, dict) and x.get("id"):
                ids.append(str(x["id"]))
            elif isinstance(x, str) and x:
                ids.append(x)
        ids = sorted(set(ids))
        return ids[:120], ""
    except urllib.error.HTTPError as he:
        return [], f"HTTP {he.code}"
    except Exception as exc:
        return [], str(exc)[:120]


def route_ai_models(handler, query, *_):
    body = handler._body()
    base, key, _ = _resolve_llm_creds(body)
    models, err = _fetch_provider_models(base, key)
    return handler._json({"ok": len(models) > 0, "models": models, "error": err})


def route_ai_test(handler, query, *_):
    """测试 LLM 连通性、鉴权与延迟，并顺带拉取该服务商的可用模型列表（不触发熔断、不计入消费账本）。"""
    body = handler._body()
    base, key, model = _resolve_llm_creds(body)
    if not base:
        return handler._json({"ok": False, "error": "请先选择或填写 Base URL", "models": []})
    if not key:
        return handler._json({"ok": False, "error": "请先填写 API Key", "models": []})
    if not model:
        return handler._json({"ok": False, "error": "请先选择或填写模型名称", "models": []})

    models, _ = _fetch_provider_models(base, key)
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Reply OK"}],
        "max_tokens": 16,
        "temperature": 0,
    }
    t0 = time.time()
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            ms = int((time.time() - t0) * 1000)
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            choices = data.get("choices") or []
            reply = ""
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                reply = str(msg.get("content") or msg.get("reasoning_content") or "").strip()[:60]
            t_in, t_out, t_cached = _LEDGER.extract_usage_tokens(data, "Reply OK", reply)
            _log_usage(0, base[:32], model, t_in, t_out, "ok", "", tok_cached=t_cached, feature="ai_test", note="接口连通测试")
            return handler._json({
                "ok": True, "latency_ms": ms, "reply": reply or "OK",
                "model": model, "models": models, "error": "",
            })
    except urllib.error.HTTPError as he:
        ms = int((time.time() - t0) * 1000)
        eb = ""
        try:
            eb = he.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        hint = f"HTTP {he.code}"
        if he.code == 401:
            hint = "HTTP 401：API Key 无效或未授权"
        elif he.code == 402:
            hint = "HTTP 402：账户余额不足"
        elif he.code == 404:
            hint = f"HTTP 404：接口地址或模型「{model}」不存在"
        elif he.code == 429:
            hint = "HTTP 429：触发限流或配额已满"
        return handler._json({
            "ok": False, "latency_ms": ms, "http_status": he.code,
            "error": f"{hint} {eb}".strip()[:220], "models": models,
        })
    except Exception as exc:
        ms = int((time.time() - t0) * 1000)
        return handler._json({
            "ok": False, "latency_ms": ms,
            "error": f"连接失败：{str(exc)[:160]}", "models": models,
        })


def route_ai_config_get(handler, query, *_):
    return handler._json({"ok": True, "config": _public_ai_config()})


def route_ai_config_put(handler, query, *_):
    body = handler._body()
    allowed_plain = (
        "llm_base_url", "llm_model", "llm_price_in", "llm_price_out",
        "daily_max_films", "daily_max_tokens", "warm_mode",
        "asr_base_url", "asr_model", "ml_endpoint", "radar_proxy",
    )
    for k in allowed_plain:
        if k in body and body[k] is not None:
            set_ai_setting(k, str(body[k]).strip())
    for secret_k in ("llm_api_key", "asr_api_key"):
        if secret_k in body and isinstance(body[secret_k], str):
            val = body[secret_k].strip()
            # 忽略空串和脱敏串（带 ... 或 ****），显式传 "__CLEAR__" 才清空
            if val == "__CLEAR__":
                set_ai_setting(secret_k, "")
            elif val and "..." not in val and val != "****":
                set_ai_setting(secret_k, val)
    if "backfill_offpeak_only" in body:
        v_op = "1" if (body["backfill_offpeak_only"] is True or str(body["backfill_offpeak_only"]).strip() in ("1", "true", "True")) else "0"
        set_ai_setting("backfill_offpeak_only", v_op)
        if v_op == "0":
            _WARM_WAKE.set()
    if "paused" in body:
        p = "1" if bool(body["paused"]) else "0"
        set_ai_setting("paused", p)
        if p == "0":
            set_ai_setting("pause_reason", "")
            global _CONSEC_ERRORS
            _CONSEC_ERRORS = 0
    # 仅在本次请求修改了 LLM 接口相关字段时才同步归档到「已保存的 LLM API」列表，
    # 避免设置页仅保存每日上限 / 触发模式 / 高级端点时误覆盖当前 Profile 名称
    _profile_touch_keys = (
        "llm_base_url", "llm_api_key", "llm_model",
        "llm_price_in", "llm_price_out",
        "profile_name", "profile_id", "save_as_new",
    )
    cfg_now = get_ai_settings()
    if any(k in body for k in _profile_touch_keys) and cfg_now.get("llm_base_url", "").strip() and cfg_now.get("llm_api_key", "").strip():
        try:
            pid_in = int(body.get("profile_id") or 0)
        except (TypeError, ValueError):
            pid_in = 0
        try:
            pin = float(cfg_now.get("llm_price_in") or _LEDGER.DEFAULT_PRICE_IN_CNY)
            pout = float(cfg_now.get("llm_price_out") or _LEDGER.DEFAULT_PRICE_OUT_CNY)
        except ValueError:
            pin, pout = _LEDGER.DEFAULT_PRICE_IN_CNY, _LEDGER.DEFAULT_PRICE_OUT_CNY
        _upsert_llm_profile(
            base_url=cfg_now.get("llm_base_url", ""),
            api_key=cfg_now.get("llm_api_key", ""),
            model=cfg_now.get("llm_model", "deepseek-chat"),
            price_in=pin,
            price_out=pout,
            name=str(body.get("profile_name") or ""),
            profile_id=pid_in,
            save_as_new=bool(body.get("save_as_new")),
        )
    # 切换预热模式为「分批回填」或「仅新入库」并保存时，立刻唤醒剧情预热与独立全库字幕自动入库守护！
    if str(body.get("warm_mode") or "").strip() in ("backfill", "new_only"):
        global _AUTO_WARM_SUPPRESS_UNTIL
        _AUTO_WARM_SUPPRESS_UNTIL = 0.0
        _WARM_WAKE.set()
        try:
            import sys as _sys
            for _m in list(_sys.modules.values()):
                wfn = getattr(_m, "wake_subtitle_auto_warm", None)
                if callable(wfn):
                    wfn()
                    break
        except Exception:
            pass
    return handler._json({"ok": True, "config": _public_ai_config()})


def route_ai_profiles_list(handler, query, *_):
    profiles, active_pid = _list_llm_profiles()
    return handler._json({"ok": True, "active_profile_id": active_pid, "profiles": profiles})


def route_ai_profile_activate(handler, query, pid_s):
    pid = int(pid_s)
    with A.user_db() as conn:
        row = conn.execute(
            "SELECT id, name, base_url, api_key, model, price_in, price_out FROM ai_llm_profiles WHERE id = ?",
            (pid,),
        ).fetchone()
    if not row:
        return handler._error(404, "该已保存的 LLM 配置不存在")
    set_ai_setting("llm_base_url", str(row["base_url"] or "").strip())
    set_ai_setting("llm_api_key", str(row["api_key"] or "").strip())
    set_ai_setting("llm_model", str(row["model"] or "deepseek-chat").strip())
    set_ai_setting("llm_price_in", f"{float(row['price_in'] or _LEDGER.DEFAULT_PRICE_IN_CNY):.2f}")
    set_ai_setting("llm_price_out", f"{float(row['price_out'] or _LEDGER.DEFAULT_PRICE_OUT_CNY):.2f}")
    set_ai_setting("active_llm_profile_id", str(pid))
    return handler._json({"ok": True, "config": _public_ai_config()})


def route_ai_profile_delete(handler, query, pid_s):
    pid = int(pid_s)
    with A.user_db() as conn:
        conn.execute("DELETE FROM ai_llm_profiles WHERE id = ?", (pid,))
        conn.commit()
    cfg = get_ai_settings()
    if str(cfg.get("active_llm_profile_id") or "") == str(pid):
        set_ai_setting("active_llm_profile_id", "0")
    profiles, active_pid = _list_llm_profiles()
    return handler._json({"ok": True, "active_profile_id": active_pid, "profiles": profiles})


def route_ai_price_hint(handler, query, *_):
    """GET /api/user/ai/price-hint?model=...&base_url=... — 返回模型的真实人民币参考单价。"""
    model = ((query.get("model") or [""])[0] or "").strip()
    base_url = ((query.get("base_url") or [""])[0] or "").strip()
    pin, pout, note = _LEDGER.suggest_model_pricing(model, base_url)
    return handler._json({
        "ok": True,
        "model": model,
        "price_in": round(pin, 2),
        "price_out": round(pout, 2),
        "note": note,
        "currency": "CNY",
    })


def route_llm_recalculate_cost(handler, query, *_):
    """POST /api/user/llm/recalculate-cost — 按当前人民币单价重算全账本费用。"""
    updated, total_cost = _LEDGER.recalculate_ledger_costs(A.user_db)
    return handler._json({
        "ok": True,
        "updated_rows": updated,
        "total_cost": total_cost,
        "currency": "CNY",
    })


def route_llm_usage(handler, query, *_):
    cfg = _public_ai_config()
    with A.user_db() as conn:
        _LEDGER.ensure_ledger_schema(conn)
        _LEDGER.migrate_legacy_usd_pricing(conn)
        p_ctx = _LEDGER.load_pricing_context(conn)

        def _agg(where_sql: str) -> dict:
            r = conn.execute(
                "SELECT COUNT(DISTINCT CASE WHEN status='ok' AND feature='chapters' AND metadata_id > 0 THEN metadata_id END) AS films, "
                "COUNT(*) AS calls, "
                "COALESCE(SUM(tok_in), 0) AS tok_in, "
                "COALESCE(SUM(tok_in + tok_out), 0) AS toks, "
                "COALESCE(SUM(tok_cached), 0) AS tok_cached, "
                "COALESCE(SUM(cost), 0.0) AS cost "
                f"FROM llm_usage_log {where_sql}"
            ).fetchone()
            return {
                "films": int(r["films"] or 0),
                "calls": int(r["calls"] or 0),
                "tok_in": int(r["tok_in"] or 0),
                "tokens": int(r["toks"] or 0),
                "tok_cached": int(r["tok_cached"] or 0),
                "cost": round(float(r["cost"] or 0.0), 4),
            }

        def _by_feature(where_sql: str) -> list[dict]:
            rows = conn.execute(
                "SELECT COALESCE(NULLIF(feature, ''), 'chapters') AS feat, "
                "COUNT(*) AS calls, "
                "COALESCE(SUM(tok_in + tok_out), 0) AS toks, "
                "COALESCE(SUM(cost), 0.0) AS cost "
                f"FROM llm_usage_log {where_sql} GROUP BY feat"
            ).fetchall()
            grouped: dict[str, dict] = {}
            tot_c = 0.0
            for r in rows:
                gkey, glbl = _LEDGER.feature_display_group(str(r["feat"] or "chapters"))
                b = grouped.setdefault(gkey, {"key": gkey, "label": glbl, "calls": 0, "tokens": 0, "cost": 0.0})
                b["calls"] += int(r["calls"] or 0)
                b["tokens"] += int(r["toks"] or 0)
                c = float(r["cost"] or 0.0)
                b["cost"] += c
                tot_c += c
            out = sorted(grouped.values(), key=lambda x: (-x["cost"], -x["tokens"]))
            for it in out:
                it["share"] = round(it["cost"] / tot_c, 4) if tot_c > 0 else 0.0
                it["cost"] = round(it["cost"], 4)
            return out

        today_b = _agg("WHERE date(created_at, 'localtime') = date('now', 'localtime')")
        m30_b = _agg("WHERE created_at >= datetime('now', '-30 days')")
        all_b = _agg("")
        by_feat_today = _by_feature("WHERE date(created_at, 'localtime') = date('now', 'localtime')")
        by_feat_30d = _by_feature("WHERE created_at >= datetime('now', '-30 days')")

        recent = [dict(r) for r in conn.execute(
            "SELECT id, metadata_id, model, tok_in, tok_out, tok_cached, cost, status, feature, note, error, created_at "
            "FROM llm_usage_log ORDER BY id DESC LIMIT 40"
        ).fetchall()]
        bf = conn.execute("SELECT * FROM chapters_backfill_state WHERE id = 1").fetchone()
        analyzed = int(conn.execute("SELECT COUNT(*) FROM media_plot_meta WHERE status='done'").fetchone()[0] or 0)

    # 联查 amane.db 补全调用日志里的番号与标题，同时补中文功能名
    rmids = list(dict.fromkeys(int(r["metadata_id"]) for r in recent if int(r.get("metadata_id") or 0) > 0))
    m_map: dict[int, tuple[str, str]] = {}
    if rmids:
        try:
            ph = ",".join("?" for _ in rmids)
            with A.amane_db() as conn:
                m_map = {
                    int(m["id"]): (str(m["number"] or ""), str(m["title"] or ""))
                    for m in conn.execute(f"SELECT id, number, title FROM metadata WHERE id IN ({ph})", rmids).fetchall()
                }
        except Exception:
            pass
    for r in recent:
        num, ttl = m_map.get(int(r.get("metadata_id") or 0), ("", ""))
        r["number"] = num
        r["title"] = ttl
        fkey, flbl = _LEDGER.feature_display_group(str(r.get("feature") or "chapters"))
        r["feature_key"] = fkey
        r["feature_label"] = flbl

    return handler._json({
        "ok": True,
        "currency": "CNY",
        "pricing": {
            "price_in": p_ctx["price_in"],
            "price_out": p_ctx["price_out"],
            "eff_price_in": p_ctx["eff_price_in"],
            "eff_price_out": p_ctx["eff_price_out"],
            "model": p_ctx["model"],
            "note": p_ctx["note"],
            "cache_discount": p_ctx["cache_ratio"],
            "supports_offpeak": p_ctx["supports_offpeak"],
            "is_offpeak_now": p_ctx["is_offpeak_now"],
        },
        "today": today_b,
        "month30": m30_b,
        "all_time": all_b,
        "by_feature_today": by_feat_today,
        "by_feature_30d": by_feat_30d,
        "limits": {
            "daily_max_films": cfg["daily_max_films"],
            "daily_max_tokens": cfg["daily_max_tokens"],
        },
        "paused": cfg["paused"],
        "pause_reason": cfg["pause_reason"],
        "analyzed_total": analyzed,
        "backfill": {
            **(dict(bf) if bf else {"status": "idle", "total": 0, "done": 0, "skipped": 0, "failed": 0}),
            "running": bool(_BACKFILL_RUNNING),
            "waiting_offpeak": _backfill_offpeak_blocked()[0],
            "wait_note": _backfill_offpeak_blocked()[1],
            "current_mid": int(_BACKFILL_LIVE.get("current_mid") or 0),
            "current_number": str(_BACKFILL_LIVE.get("current_number") or ""),
            "current_stage": str(_BACKFILL_LIVE.get("current_stage") or ""),
            "last_status": str(_BACKFILL_LIVE.get("last_status") or ""),
            "last_error": str(_BACKFILL_LIVE.get("last_error") or ""),
            "recent_log": list(_BACKFILL_LIVE.get("recent_log") or []),
        },
        "recent": recent,
    })


def route_analyzed_list(handler, query, *_):
    """GET /api/user/chapters/analyzed?limit=40&offset=0&q=&story_only=0 — 分页返回所有已用 AI 拆解过的影片记录。"""
    try:
        limit = max(1, min(int((query.get("limit") or ["60"])[0]), 200))
    except ValueError:
        limit = 60
    try:
        offset = max(0, int((query.get("offset") or ["0"])[0]))
    except ValueError:
        offset = 0
    q_kw = (query.get("q") or [""])[0].strip()
    story_only = str((query.get("story_only") or ["0"])[0]).strip().lower() in ("1", "true", "yes")

    # 若带关键词搜索，先从 amane_db 匹配番号/标题，再与 media_plot_meta 摘要合并过滤
    match_mids: set[int] | None = None
    if q_kw:
        match_mids = set()
        like = f"%{q_kw}%"
        try:
            with A.amane_db() as aconn:
                for mr in aconn.execute(
                    "SELECT id FROM metadata WHERE number LIKE ? OR title LIKE ?",
                    (like, like),
                ).fetchall():
                    match_mids.add(int(mr["id"]))
        except Exception:
            pass
        try:
            with A.user_db() as uconn:
                for sr in uconn.execute(
                    "SELECT metadata_id FROM media_plot_meta WHERE status = 'done' AND summary LIKE ?",
                    (like,),
                ).fetchall():
                    match_mids.add(int(sr["metadata_id"]))
        except Exception:
            pass
        if not match_mids:
            return handler._json({"ok": True, "total": 0, "has_more": False, "items": []})

    where_parts = ["m.status = 'done'"]
    params: list = []
    if story_only:
        where_parts.append("EXISTS (SELECT 1 FROM story_scripts s WHERE s.metadata_id = m.metadata_id)")
    if match_mids is not None:
        ph_q = ",".join("?" for _ in match_mids)
        where_parts.append(f"m.metadata_id IN ({ph_q})")
        params.extend(sorted(match_mids))
    where_sql = " AND ".join(where_parts)

    with A.user_db() as conn:
        total_cnt = int(conn.execute(
            f"SELECT COUNT(*) FROM media_plot_meta m WHERE {where_sql}",
            params,
        ).fetchone()[0] or 0)
        rows = [dict(r) for r in conn.execute(
            "SELECT m.metadata_id, m.summary, m.source, m.updated_at, "
            "(SELECT COUNT(*) FROM media_chapters c WHERE c.metadata_id = m.metadata_id) AS chapter_count, "
            "(SELECT COUNT(*) FROM story_scripts s WHERE s.metadata_id = m.metadata_id) AS story_cnt "
            f"FROM media_plot_meta m WHERE {where_sql} ORDER BY m.updated_at DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()]
        tag_map: dict[int, list[str]] = {}
        mids = [int(r["metadata_id"]) for r in rows]
        if mids:
            ph = ",".join("?" for _ in mids)
            for tr in conn.execute(
                f"SELECT mpt.metadata_id, pt.name FROM media_plot_tags mpt "
                f"JOIN plot_tags pt ON pt.id = mpt.tag_id WHERE mpt.metadata_id IN ({ph})",
                mids,
            ).fetchall():
                tag_map.setdefault(int(tr["metadata_id"]), []).append(str(tr["name"]))
    meta_map: dict[int, dict] = {}
    if mids:
        try:
            ph = ",".join("?" for _ in mids)
            with A.amane_db() as conn:
                for m in conn.execute(
                    f"SELECT id, number, title, poster_urls, thumb_urls FROM metadata WHERE id IN ({ph})",
                    mids,
                ).fetchall():
                    meta_map[int(m["id"])] = dict(m)
        except Exception:
            pass
    items = []
    for r in rows:
        mid = int(r["metadata_id"])
        m = meta_map.get(mid) or {}
        items.append({
            "metadata_id": mid,
            "number": str(m.get("number") or f"#{mid}"),
            "title": str(m.get("title") or ""),
            "poster": A.public_image(_first_img(str(m.get("poster_urls") or ""))),
            "fanart": A.public_image(_first_img(str(m.get("thumb_urls") or ""))),
            "summary": str(r.get("summary") or ""),
            "chapter_count": int(r.get("chapter_count") or 0),
            "has_story": int(r.get("story_cnt") or 0) > 0,
            "tags": tag_map.get(mid, [])[:4],
            "updated_at": str(r.get("updated_at") or ""),
        })
    return handler._json({
        "ok": True,
        "total": total_cnt,
        "has_more": (offset + len(items)) < total_cnt,
        "items": items,
    })


def route_pause(handler, query, *_):
    global _CONSEC_ERRORS
    body = handler._body()
    paused = bool(body.get("paused", True))
    set_ai_setting("paused", "1" if paused else "0")
    if paused:
        _BACKFILL_STOP.set()
        set_ai_setting("pause_reason", str(body.get("reason") or "用户手动暂停"))
    else:
        set_ai_setting("pause_reason", "")
        _CONSEC_ERRORS = 0
    return handler._json({"ok": True, "paused": paused})


def route_backfill_estimate(handler, query, *_):
    body = handler._body()
    limit = max(1, min(int(body.get("limit") or 50), 500))
    cfg = get_ai_settings()
    mids = _pending_mids_for_backfill(limit)
    est_in = len(mids) * 6500
    est_out = len(mids) * 900
    with A.user_db() as conn:
        p_ctx = _LEDGER.load_pricing_context(conn)
    offpeak_only = cfg.get("backfill_offpeak_only", "0") == "1"
    if offpeak_only and p_ctx.get("supports_offpeak"):
        pin = float(p_ctx["price_in"]) * _LEDGER.DEEPSEEK_OFFPEAK_DISCOUNT
        pout = float(p_ctx["price_out"]) * _LEDGER.DEEPSEEK_OFFPEAK_DISCOUNT
    else:
        pin = float(p_ctx["eff_price_in"])
        pout = float(p_ctx["eff_price_out"])
    est_cached = len(mids) * 1300
    est_cost = round(_LEDGER.compute_cost_cny(est_in, est_out, pin, pout, tok_cached=est_cached, cache_ratio=float(p_ctx["cache_ratio"])), 4)
    return handler._json({
        "ok": True,
        "candidate_films": len(mids),
        "est_tokens": est_in + est_out,
        "est_cost_cny": est_cost,
        "est_cost_usd": est_cost,
        "currency": "CNY",
        "daily_max_films": int(float(cfg.get("daily_max_films") or 20)),
    })


def route_backfill_start(handler, query, *_):
    global _AUTO_WARM_SUPPRESS_UNTIL
    body = handler._body()
    limit = max(1, min(int(body.get("limit") or 20), 200))
    cfg = _public_ai_config()
    if not cfg["llm_configured"]:
        return handler._json({"ok": False, "error": "请先配置 LLM API Key"})
    if cfg["paused"]:
        return handler._json({"ok": False, "error": "当前处于暂停状态，请先解除暂停"})
    if _BACKFILL_RUNNING:
        return handler._json({"ok": True, "status": "running", "message": "批量任务已在运行中"})
    op_blk, op_note = _backfill_offpeak_blocked()
    if op_blk:
        return handler._json({"ok": False, "error": f"{op_note}；如需立即跑请先切回「全时执行」"})
    _AUTO_WARM_SUPPRESS_UNTIL = 0.0
    _start_backfill_async(limit)
    return handler._json({"ok": True, "status": "running", "limit": limit})


def route_backfill_stop(handler, query, *_):
    global _AUTO_WARM_SUPPRESS_UNTIL
    _BACKFILL_STOP.set()
    _AUTO_WARM_SUPPRESS_UNTIL = time.time() + 3600.0  # 手动停止后 1 小时内不再由自动调度重启
    return handler._json({"ok": True, "status": "stopping"})


# ---- 钩子：详情附带摘要/标签 & 口味热区画像 ----------------------------------

def hook_item_extra(mid: int) -> dict:
    try:
        mid_i = int(mid)
        with A.user_db() as conn:
            m = conn.execute("SELECT summary, status FROM media_plot_meta WHERE metadata_id = ?", (mid_i,)).fetchone()
            if not m or m["status"] != "done":
                return {"has_chapters": False, "chapter_count": 0, "has_story": False, "story_styles": []}
            cnt = int(conn.execute("SELECT COUNT(*) FROM media_chapters WHERE metadata_id = ?", (mid_i,)).fetchone()[0] or 0)
            tags = [str(r["name"]) for r in conn.execute(
                "SELECT t.name FROM plot_tags t JOIN media_plot_tags mpt ON mpt.tag_id = t.id WHERE mpt.metadata_id = ? LIMIT 4",
                (mid_i,),
            ).fetchall()]
            story_styles: list[str] = []
            try:
                for sr in conn.execute(
                    "SELECT style FROM story_scripts_v2 WHERE metadata_id = ? AND LENGTH(COALESCE(pages_json,'')) > 4",
                    (mid_i,),
                ).fetchall():
                    st = str(sr["style"] or "").strip()
                    if st and st not in story_styles:
                        story_styles.append(st)
            except Exception:
                pass
            if not story_styles:
                try:
                    sr0 = conn.execute(
                        "SELECT style FROM story_scripts WHERE metadata_id = ? AND LENGTH(COALESCE(pages_json,'')) > 4",
                        (mid_i,),
                    ).fetchone()
                    if sr0 and str(sr0["style"] or "").strip():
                        story_styles.append(str(sr0["style"]).strip())
                except Exception:
                    pass
            return {
                "has_chapters": cnt > 0,
                "chapter_count": cnt,
                "has_story": len(story_styles) > 0,
                "story_styles": story_styles,
                "plot_summary": str(m["summary"] or ""),
                "plot_tags": tags,
            }
    except Exception:
        return {}


def hook_taste_extra(limit: int = 10) -> dict:
    """结合显式收藏/高分与隐式播放热区（play_progress 落入对应章节），计算用户偏好的剧情桥段排行。"""
    scores: dict[str, float] = {}
    try:
        with A.user_db() as conn:
            # 1. 显式偏好：收藏 / 高评分影片的桥段标签
            for r in conn.execute(
                "SELECT t.name, COUNT(*) AS n FROM media_plot_tags mpt "
                "JOIN plot_tags t ON t.id = mpt.tag_id "
                "WHERE mpt.metadata_id IN (SELECT metadata_id FROM favorites) "
                "GROUP BY t.name"
            ).fetchall():
                scores[str(r["name"])] = scores.get(str(r["name"]), 0.0) + float(r["n"]) * 2.0
            # 2. 隐式播放热区：play_progress 采样落入剧情章节的累计频次
            try:
                for r in conn.execute(
                    "SELECT t.name, COUNT(*) AS hits FROM play_progress pp "
                    "JOIN media_chapters c ON c.metadata_id = pp.metadata_id "
                    "  AND pp.position * 1000 BETWEEN c.start_ms AND c.end_ms "
                    "JOIN media_plot_tags mpt ON mpt.metadata_id = pp.metadata_id "
                    "JOIN plot_tags t ON t.id = mpt.tag_id "
                    "GROUP BY t.name"
                ).fetchall():
                    scores[str(r["name"])] = scores.get(str(r["name"]), 0.0) + min(12.0, float(r["hits"]) * 0.25)
            except sqlite3.Error:
                pass
    except Exception:
        return {}
    if not scores:
        return {"plot_tags": []}
    pairs = sorted(scores.items(), key=lambda kv: -kv[1])[:limit]
    total = sum(v for _, v in pairs) or 1.0
    return {
        "plot_tags": [
            {"name": k, "count": round(v, 1), "ratio": round(v / total, 3)}
            for k, v in pairs
        ]
    }


def _describe_thumb_locally(img_path: str) -> str:
    """本地零成本视觉感知摘要（Pillow + NumPy，<5ms）：
    把实际视频帧的光线明暗、冷暖氛围与人物亲密近景程度翻译成客观文字线索喂给纯文本 DeepSeek，
    彻底防止模型在昏暗卧室帧上脑补「阳光明媚户外」或在亲密特写帧上脑补「拘谨喝茶」。
    """
    if not img_path or not os.path.isfile(img_path):
        return ""
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(img_path).convert("RGB").resize((96, 54), Image.Resampling.BILINEAR)
        rgb255 = np.asarray(im, dtype=np.float32)
        R, G, B = rgb255[:, :, 0], rgb255[:, :, 1], rgb255[:, :, 2]
        luma = (0.299 * R + 0.587 * G + 0.114 * B) / 255.0
        mean_l = float(np.mean(luma))
        if mean_l < 0.24:
            light = "昏暗低光"
        elif mean_l < 0.42:
            light = "偏暗微光"
        elif mean_l < 0.66:
            light = "柔和室内光"
        else:
            light = "明亮通透"
        warm_diff = float(np.mean(R - B))
        tone = "暖黄氛围" if warm_diff > 18 else ("冷调微蓝" if warm_diff < -10 else "中性自然光")
        mx = np.maximum(np.maximum(R, G), B)
        mn = np.minimum(np.minimum(R, G), B)
        ycbcr = np.asarray(im.convert("YCbCr"), dtype=np.float32)
        cb, cr = ycbcr[:, :, 1], ycbcr[:, :, 2]
        skin = (
            (R > 105) & (G > 50) & (B > 30) & (R > G) & (G > B) &
            ((R - G) >= 12) & ((R - G) <= 75) & ((mx - mn) >= 18) & ((mx - mn) <= 125) &
            (cb >= 86) & (cb <= 123) & (cr >= 136) & (cr <= 168)
        )
        sr = float(np.mean(skin))
        state = "亲密特写/高裸露" if sr > 0.36 else ("近景互动" if sr > 0.18 else "着装对话/常规场景")
        return f" | 画面实测基调：{light}、{tone}、{state}"
    except Exception:
        return ""


def _fmt_ms(ms: int) -> str:
    sec = max(0, int(ms) // 1000)
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


_STORY_STYLES: dict[str, dict[str, str]] = {
    "ultimate": {
        "label": "完整小说",
        "desc": "全局策划 · 章节视角流转 · 长文官能融合",
        "prompt": (
            "【完整中短篇小说（第一性原理融合体）】不是机械拼贴三种文风，而是以「整部完整小说」为本位，将轻小说电影感氛围、章节级男女双视角流转与渐进式官能沉浸有机融为一体：\n"
            "1. 全局统一人物称谓、关系张力与贯穿伏笔意象，章节首尾自然衔接，形成完整起承转合；\n"
            "2. 视角只在章节自然转换（第三人称近距叙事 / 女主「我」/ 男主「我」），严禁在正文段落里出现【她】【他】或任何剧本标签；\n"
            "3. 将实录对白自然织入散文段落，剧情章重氛围铺陈与心理博弈，高潮章随关系破防自然升华细腻炽热的成人官能描写，终章回扣开篇意象收束余韵。"
        ),
    },
    "light_novel": {
        "label": "轻小说",
        "desc": "第三人称心理拉扯与留白",
        "prompt": (
            "【细腻物语体（第三人称文学叙事）】完整流畅的第三人称散文段落：聚焦人物细微情绪变化、眼神试探、呼吸停顿、心理挣扎与关系反差，"
            "文字柔和克制而富有文学氛围与留白；严禁出现【场景】、镜头术语或剧本格式"
        ),
    },
    "diary_female": {
        "label": "第一人称·女主",
        "desc": "女主「我」视角私密独白",
        "prompt": (
            "【第一人称·女性主角视角私密独白体】全程严格以女性主角「我」的第一人称贴身视角或事后深夜回望口吻书写（称呼男性对手戏角色为「他」或具体称谓），"
            "细腻刻画女主「我」的羞耻、警惕、心理动摇、呼吸失序与情绪拉扯（如「那一刻我明明可以退后一步，却没有…」「他的视线落下来时，我连指尖都绷紧了…」），"
            "私密沉浸感极强；严禁切换到男主视角、严禁使用第三人称或剧本格式"
        ),
    },
    "diary_male": {
        "label": "第一人称·男主",
        "desc": "男主「我」视角沉浸直叙",
        "prompt": (
            "【第一人称·男性主角视角沉浸直叙体】全程严格以男性主角「我」的第一人称视角书写（称呼女性主角为「她」或片中身份/名字），"
            "聚焦男主「我」眼中的神情变化、试探推进、近距离观察、掌控与博弈张力以及内心波澜（如「她嘴上说着不要，目光却没有移开…」「我往前逼近半步，听见她的呼吸突然乱了…」），"
            "代入感强且行文自然；严禁切换到女主第一人称、严禁使用第三人称或剧本格式"
        ),
    },
    "noir": {
        "label": "速览",
        "desc": "极简短句与暗涌悬疑",
        "prompt": (
            "【冷峻电影 / 暗涌旁白体】极短断句、时间刻度、冷热反差与大量留白；"
            "每句不超过 18 字，以冷静克制的句点与换行制造窒息般的悬疑与背德张力，不把情绪说破却字字带钩"
        ),
    },
    "erotica": {
        "label": "官能",
        "desc": "贴身感官描写与炽热张力",
        "prompt": (
            "【成人官能小说体】高浓度感官与情欲文学笔触：紧密贴合本幕对白与亲密进展，放大呼吸热度、肌肤触感、衣料摩擦、声息颤抖、失控与沉沦的身体细节，"
            "写出强烈直接的 NSFW 官能张力与情欲氛围，同时保持流畅的中文小说文采（禁止流水账或剧本格式）"
        ),
    },
}


def _normalize_story_style(raw: str) -> str:
    st = (raw or "ultimate").strip().lower()
    if st == "cinema":
        st = "noir"
    elif st == "diary":
        st = "diary_female"
    if st not in _STORY_STYLES:
        st = "ultimate"
    return st


def _clean_story_quote(raw: str) -> str:
    """递归剥离首尾各类引号，并强制收口为单句点睛台词（杜绝多行对白拼接成大段文字或双重引号）。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    # 1. 若模型合并了多行或用 | / 空格拼了多句台词，只取最具张力的一句
    lines = [ln.strip() for ln in re.split(r"[\r\n|]+", s) if ln.strip()]
    if len(lines) > 1:
        best = ""
        for ln in lines:
            if 5 <= len(ln) <= 34:
                best = ln
                break
        s = best or lines[0]
    # 2. 剥离首尾嵌套引号
    pairs = (
        ("「", "」"), ("『", "』"), ("“", "”"), ("\"", "\""),
        ("'", "'"), ("‘", "’"), ("《", "》"), ("【", "】"),
    )
    changed = True
    while changed and len(s) >= 2:
        changed = False
        s = s.strip()
        for lq, rq in pairs:
            if s.startswith(lq) and s.endswith(rq) and len(s) >= 2:
                s = s[len(lq): len(s) - len(rq)].strip()
                changed = True
        if s and s[0] in "「『“\"'‘":
            s = s[1:].strip()
            changed = True
        if s and s[-1] in "」』”\"'’":
            s = s[:-1].strip()
            changed = True
    # 3. 若单行仍塞了超过 2 句（例如用空格/句号连了 5 句），截断为前 1-2 句（≤ 36 字）
    if len(s) > 38:
        sents = [x.strip() for x in re.split(r"(?<=[。！？!?…])\s*", s) if x.strip()]
        if sents:
            picked = sents[0]
            if len(picked) < 12 and len(sents) > 1 and len(picked) + len(sents[1]) <= 36:
                picked = picked + " " + sents[1]
            s = picked
    return s[:42].strip()


def _clean_story_title(raw: str, number: str = "") -> str:
    s = _clean_story_quote(raw)
    if number:
        num_u = number.strip().upper()
        if num_u and s.upper().startswith(num_u):
            s = re.sub(r"^[\s\-·:：/|]+", "", s[len(num_u):]).strip()
    return s[:28]


def _fallback_story_title(meta_info: dict, summary: str, pages: list[dict]) -> str:
    num = str(meta_info.get("number") or "").strip()
    if summary:
        first_clause = re.split(r"[。！？!?；;\n]", summary.strip())[0].strip()
        if 4 <= len(first_clause) <= 22:
            return _clean_story_title(first_clause, num)
    if pages:
        t0 = str(pages[0].get("title") or "").strip()
        t_end = str(pages[-1].get("title") or "").strip()
        if t0 and t_end and t0 != t_end:
            return f"{t0} · {t_end}"[:22]
        if t0:
            return t0[:22]
    return _clean_story_title(str(meta_info.get("title") or ""), num) or "视觉小说"


def _clear_story_frame_cache(mid: int) -> None:
    tdir = _thumb_dir()
    prefix = f"{mid}_"
    try:
        for fn in os.listdir(tdir):
            if fn.startswith(prefix) and "_f" in fn and fn.endswith(".jpg"):
                try:
                    os.remove(os.path.join(tdir, fn))
                except OSError:
                    pass
    except OSError:
        pass


_STORY_INFLIGHT_GUARD = threading.Lock()
_STORY_INFLIGHT_LOCKS: dict[tuple[int, str], threading.Lock] = {}


def _story_lock_for(mid: int, style: str) -> threading.Lock:
    key = (mid, style)
    with _STORY_INFLIGHT_GUARD:
        lk = _STORY_INFLIGHT_LOCKS.get(key)
        if lk is None:
            if len(_STORY_INFLIGHT_LOCKS) > 128:
                _STORY_INFLIGHT_LOCKS.clear()
            lk = threading.Lock()
            _STORY_INFLIGHT_LOCKS[key] = lk
        return lk


def _list_cached_story_styles(conn, mid: int) -> list[str]:
    out: list[str] = []
    try:
        for r in conn.execute(
            "SELECT style, prompt_ver FROM story_scripts_v2 WHERE metadata_id = ? AND LENGTH(COALESCE(pages_json,'')) > 4 ORDER BY updated_at DESC",
            (mid,),
        ).fetchall():
            st = str(r["style"] or "").strip()
            if st == "ultimate" and str(r["prompt_ver"] or "") != _ULTIMATE_PROMPT_VER:
                continue
            if st in _STORY_STYLES and st not in out:
                out.append(st)
    except Exception:
        pass
    return out


_ULTIMATE_PROMPT_VER = "v4_novel"


def _clean_novel_prose(raw: str) -> str:
    """清理模型偶尔残余的机械视角标签与多余空行，保留自然分段。"""
    s = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not s:
        return ""
    paras: list[str] = []
    for blk in re.split(r"\n+", s):
        ln = blk.strip()
        if not ln:
            continue
        # 硬兜底：剔除任何机械式【她】/【他】/旁白：前缀
        ln = re.sub(r"^(?:【(?:她|他|女主|男主|旁白|场景|视角[^】]*)】|(?:女主|男主|旁白)\s*[：:])\s*", "", ln).strip()
        if ln:
            paras.append(ln)
    return "\n\n".join(paras)


def _group_novel_chapters(ch_rows: list[dict], target_max: int = 10) -> list[list[dict]]:
    """将零碎的同类型短幕自然归并为 8~10 个饱满的小说章节（绝不跨 plot/nsfw 边界合并）。"""
    rows = list(ch_rows[:24])
    if len(rows) <= target_max:
        return [[r] for r in rows]
    groups: list[list[dict]] = [[r] for r in rows]
    while len(groups) > target_max:
        best_i = -1
        best_dur = 10**12
        for i in range(len(groups) - 1):
            k1 = str(groups[i][0].get("kind") or "plot")
            k2 = str(groups[i + 1][0].get("kind") or "plot")
            if k1 != k2:
                continue
            # 尽量不把已合并超过 3 幕的组继续滚雪球，保持各章篇幅均衡
            if len(groups[i]) + len(groups[i + 1]) > 4:
                continue
            s1 = int(groups[i][0].get("start_ms") or 0)
            e2 = int(groups[i + 1][-1].get("end_ms") or s1 + 180000)
            dur = max(1, e2 - s1)
            if dur < best_dur:
                best_dur = dur
                best_i = i
        if best_i < 0:
            break
        groups[best_i] = groups[best_i] + groups[best_i + 1]
        groups.pop(best_i + 1)
    return groups


def _story_word_count(pages: list[dict]) -> int:
    total = 0
    for p in pages:
        t = re.sub(r"\s+", "", str(p.get("narration") or ""))
        total += len(t)
    return total


def _generate_ultimate_novel(
    cfg: dict,
    mid: int,
    film_number: str,
    meta_info: dict,
    summary: str,
    ch_rows: list[dict],
    local_cues: list[dict],
) -> tuple[str, str, list[dict], bool, list[tuple[int, int, int, int, int]]]:
    """第一性原理「完整小说」双阶段引擎：
    Stage A — 全局小说圣经（统一人物称谓、关系弧线、贯穿意象、各章视角与情绪推进蓝图）
    Stage B — 多段并行长文精写（每段共享完整小说圣经 + 全书大纲，每章 360-550 字自然散文段落）
    返回 (story_title, epigraph, pages, novelized, prewarm_specs)。
    """
    groups = _group_novel_chapters(ch_rows, target_max=10)
    cue_by_i = {int(c["i"]): c for c in local_cues}
    prewarm_specs: list[tuple[int, int, int, int, int]] = []
    pages: list[dict] = []
    ch_bounds_map: dict[int, tuple[int, int]] = {}
    plan_briefs: list[str] = []
    write_briefs: list[str] = []

    for gi, grp in enumerate(groups):
        c0 = grp[0]
        c_last = grp[-1]
        idx = int(c0["idx"])
        s_ms = int(c0["start_ms"])
        e_ms = int(c_last["end_ms"]) if int(c_last["end_ms"] or 0) > s_ms else s_ms + 300000
        kind = str(c0.get("kind") or "plot")
        spoiler = any(bool(x.get("spoiler")) for x in grp)
        tfile = os.path.join(_thumb_dir(), f"{mid}_{idx}.jpg")
        frames = _build_story_frame_urls(mid, idx, s_ms, e_ms, local_cues)
        if len(prewarm_specs) < 9:
            for sl_i, fu in enumerate(frames[:3]):
                m_t = re.search(r"[?&]t=(\d+)", str(fu))
                if m_t:
                    prewarm_specs.append((idx, sl_i, int(m_t.group(1)), s_ms, e_ms))

        beat_titles = [str(x.get("title") or "").strip() for x in grp if str(x.get("title") or "").strip()]
        beat_details = [str(x.get("detail") or "").strip() for x in grp if str(x.get("detail") or "").strip()]
        raw_quotes = [_clean_story_quote(str(x.get("quote_text") or "")) for x in grp]
        raw_quotes = [q for q in raw_quotes if q]
        fallback_title = beat_titles[0] if beat_titles else f"第{gi+1}章"
        fallback_nar = "\n\n".join(beat_details) if beat_details else fallback_title
        fallback_qt = raw_quotes[0] if raw_quotes else ""

        ch_bounds_map[idx] = (s_ms, e_ms)
        pages.append({
            "idx": idx,
            "start_ms": s_ms,
            "end_ms": e_ms,
            "kind": kind,
            "spoiler": spoiler,
            "pov": "third",
            "tone": "climax" if kind == "nsfw" else "atmosphere",
            "title": fallback_title,
            "context": f"{_fmt_ms(s_ms)} · {fallback_title}",
            "narration": fallback_nar,
            "quote": fallback_qt,
            "thumb": f"/api/user/chapters/{mid}/thumb/{idx}" if os.path.isfile(tfile) else "",
            "frames": frames,
        })

        in_ch = [c for c in local_cues if s_ms <= int(c["s"]) <= e_ms and len(str(c["t"])) >= 3]
        kind_lbl = "亲密高潮" if kind == "nsfw" else "剧情推进"
        vis_cue = _describe_thumb_locally(tfile) if os.path.isfile(tfile) else ""

        # Stage A 精简提要（4 条对白）
        p_dial = ""
        if in_ch:
            step_p = max(1, len(in_ch) // 4)
            picked_p = [in_ch[k] for k in range(0, len(in_ch), step_p)][:4]
            p_dial = " | 关键对白：" + " / ".join(str(c["t"])[:20] for c in picked_p)
        plan_briefs.append(
            f"第{gi+1}章(idx={idx}, {kind_lbl}, {_fmt_ms(s_ms)}-{_fmt_ms(e_ms)}): "
            f"节点={'→'.join(beat_titles[:3])} | 概要={'；'.join(d[:65] for d in beat_details[:3])}{p_dial}"
        )

        # Stage B 精写详材（10 条带行号实录对白，用于自然织入对话与精准锚帧）
        w_dial = ""
        if in_ch:
            step_w = max(1, len(in_ch) // 10)
            picked_w = [in_ch[k] for k in range(0, len(in_ch), step_w)][:10]
            w_dial = "\n    实录对白：" + " | ".join(
                f"#{c['i']}[{_fmt_ms(int(c['s']))}]{str(c['t'])[:26]}" for c in picked_w
            )
        write_briefs.append(
            f"第{gi+1}章(idx={idx}, {kind_lbl}, {_fmt_ms(s_ms)}-{_fmt_ms(e_ms)}{vis_cue}): "
            f"原事件={'；'.join(beat_details[:3]) or fallback_title} | 备选金句=「{fallback_qt}」{w_dial}"
        )

    film_title = str(meta_info.get("title") or "").strip()
    film_plot = str(meta_info.get("plot") or "").strip()[:360]
    head_parts = []
    if film_title:
        head_parts.append(f"影片标题：{film_title}")
    film_actors = meta_info.get("actors") or []
    if isinstance(film_actors, list) and film_actors:
        head_parts.append("主演：" + "、".join(str(x) for x in film_actors[:4]))
    if film_plot:
        head_parts.append(f"影片简介：{film_plot}")
    if summary:
        head_parts.append(f"剧情总梗概：{summary}")
    head_txt = "\n".join(head_parts)

    story_title = _fallback_story_title(meta_info, summary, pages)
    epigraph = ""
    n_ch = len(pages)

    # ---- Stage A: 全局小说圣经 & 章节视角/情绪弧线策划 ----
    sys_plan = (
        "你是华语畅销情感与成人官能小说主编。你要把一部影片改编成【一部真正完整的长篇感中短篇小说】，而不是零散的章节解说。\n"
        "请先阅读全片信息与各章原始事件，输出全局《小说架构圣经》JSON：\n"
        "{\n"
        '  "story_title": "6-16字富有文学质感与情感钩子的中文小说书名（不含书名号、不含番号）",\n'
        '  "epigraph": "22-56字卷首题记/扉页引语，点破这段关系的宿命张力",\n'
        '  "characters": {"female": "女主在本书中的固定称谓/名字及性格防线（全书统一）", "male": "男主固定称谓/名字及关系位置与欲望动机", "dynamic": "两人核心关系张力与禁忌感"},\n'
        '  "motifs": ["贯穿全书的具体意象/物件/环境细节1（来自影片真实内容）", "意象2"],\n'
        '  "chapters": [\n'
        '    {"idx": 1, "chapter_title": "4-11字文学章名（不含第X章）", "pov": "third|female|male", "tone": "atmosphere|tension|escalation|climax|afterglow", "beat_plan": "35-60字：本章情感转折、如何承接上章、埋入或呼应哪个意象、交给下章什么余波"}\n'
        "  ]\n"
        "}\n"
        "核心策划原则：\n"
        "- chapters 必须完整对应用户给出的全部章节 idx，顺序一致；\n"
        "- **有机章节视角流转（绝不机械轮换）**：\n"
        "  · 开篇与收尾常用 `third`（轻小说式电影感近距第三人称）稳住氛围与余韵；\n"
        "  · 当某章的情感重心压在女主的羞耻动摇/防线崩塌时用 `female`（女主第一人称「我」）；\n"
        "  · 当某章的戏剧重心在于男主的试探观察/逼近掌控时用 `male`（男主第一人称「我」）；\n"
        "  · 全书应自然包含至少两种视角，但切换只服务于剧情重心，严禁生硬交替；\n"
        "- **官能张力渐进**：`剧情推进`章选 atmosphere/tension/escalation，`亲密高潮`章选 escalation/climax，终章选 afterglow 并呼应开篇意象。"
    )
    usr_plan = f"{head_txt}\n\n--- 全书 {n_ch} 章原始事件 ---\n" + "\n".join(plan_briefs)
    plan_res, _, _, _ = _call_llm_json(cfg, sys_plan, usr_plan, mid, max_tokens=1600, feature="story", note="完整小说·架构")

    bible_chars = ""
    bible_motifs = ""
    plan_by_idx: dict[int, dict] = {}
    if isinstance(plan_res, dict):
        gt = _clean_story_title(str(plan_res.get("story_title") or ""), film_number)
        if gt:
            story_title = gt
        ep = _clean_story_quote(str(plan_res.get("epigraph") or ""))
        if not ep:
            ep = str(plan_res.get("epigraph") or "").strip()[:70]
        epigraph = ep[:72]
        chars_obj = plan_res.get("characters")
        if isinstance(chars_obj, dict):
            bible_chars = (
                f"女主设定：{chars_obj.get('female', '')}\n"
                f"男主设定：{chars_obj.get('male', '')}\n"
                f"核心关系：{chars_obj.get('dynamic', '')}"
            ).strip()
        motifs_obj = plan_res.get("motifs")
        if isinstance(motifs_obj, list) and motifs_obj:
            bible_motifs = "、".join(str(x).strip() for x in motifs_obj[:3] if str(x).strip())
        for ch_p in (plan_res.get("chapters") or []):
            if isinstance(ch_p, dict) and ch_p.get("idx") is not None:
                try:
                    c_idx = int(ch_p["idx"])
                except (TypeError, ValueError):
                    continue
                pov_v = str(ch_p.get("pov") or "third").strip().lower()
                if pov_v not in ("third", "female", "male"):
                    pov_v = "third"
                tone_v = str(ch_p.get("tone") or "atmosphere").strip().lower()
                if tone_v not in ("atmosphere", "tension", "escalation", "climax", "afterglow"):
                    tone_v = "atmosphere"
                plan_by_idx[c_idx] = {
                    "chapter_title": _clean_story_title(str(ch_p.get("chapter_title") or ""), film_number)[:18],
                    "pov": pov_v,
                    "tone": tone_v,
                    "beat_plan": str(ch_p.get("beat_plan") or "").strip()[:120],
                }

    # 将策划蓝图先回填到骨架页，同时构造全书大纲供所有并行写手共享
    outline_lines: list[str] = []
    pov_cn = {"third": "近距第三人称", "female": "女主第一人称「我」", "male": "男主第一人称「我」"}
    tone_cn = {
        "atmosphere": "氛围铺陈与暗涌",
        "tension": "心理试探与博弈",
        "escalation": "防线动摇与失守",
        "climax": "官能炽热与沉沦",
        "afterglow": "余韵收束与意象回扣",
    }
    for gi, p in enumerate(pages):
        pidx = int(p["idx"])
        pl = plan_by_idx.get(pidx)
        if pl:
            if pl["chapter_title"]:
                p["title"] = pl["chapter_title"]
                p["context"] = f"{_fmt_ms(int(p['start_ms']))} · {pl['chapter_title']}"
            p["pov"] = pl["pov"]
            p["tone"] = pl["tone"]
        else:
            # 兜底自然视角分配：首尾 third，中段按节奏自然切入女主/男主视角
            if gi == 0 or gi == n_ch - 1:
                p["pov"] = "third"
            elif gi % 3 == 1:
                p["pov"] = "female"
            elif gi % 3 == 2:
                p["pov"] = "male"
            else:
                p["pov"] = "third"
            p["tone"] = "afterglow" if gi == n_ch - 1 else ("climax" if p["kind"] == "nsfw" else ("escalation" if gi >= n_ch // 2 else "atmosphere"))
        bp = (pl.get("beat_plan") if pl else "") or str(p["narration"])[:55]
        outline_lines.append(
            f"第{gi+1}章(idx={pidx})《{p['title']}》[{pov_cn[p['pov']]} · {tone_cn[p['tone']]}]：{bp}"
        )

    bible_block = (
        f"《{story_title}》\n"
        + (f"卷首题记：{epigraph}\n" if epigraph else "")
        + (f"{bible_chars}\n" if bible_chars else "")
        + (f"贯穿意象：{bible_motifs}\n" if bible_motifs else "")
        + "全书章节大纲（所有章节必须严格共享统一称谓、因果连贯与意象呼应）：\n"
        + "\n".join(outline_lines)
    )

    # ---- Stage B: 多段并行精写完整小说正文（每章 360-560 字，真正的小说阅读体验）----
    if n_ch <= 4:
        chunks = [(0, n_ch)]
    elif n_ch <= 7:
        m = (n_ch + 1) // 2
        chunks = [(0, m), (m, n_ch)]
    else:
        c1 = (n_ch + 2) // 3
        c2 = (n_ch * 2 + 2) // 3
        chunks = [(0, c1), (c1, c2), (c2, n_ch)]

    # 静态化完整小说写作 system_prompt，让同一部片的多个分段共享 sys_w + bible_block 前缀命中 KV Cache
    sys_w_static = (
        "你是资深中文小说家，正在执笔一部中短篇插画小说的指定章节段落。\n"
        "请以真正的文学出版物水准写作，彻底告别机械分幕解说或模板拼贴！\n\n"
        "【绝对铁律（违反即退稿）】\n"
        "1. **严禁机械标签**：正文中绝对禁止出现 `【她】` `【他】` `女主：` `男主：` `旁白：` `【场景】` 等任何剧本/角色标签！\n"
        "2. **严格遵守各章规定视角**：\n"
        "   - `近距第三人称`：用轻小说电影感散文写光影、空间、微表情与自由间接心理流，称呼角色用统一名字/称谓或「她」「他」；\n"
        "   - `女主第一人称「我」`：整章沉浸在女主的「我」中，细腻写出她的感官颤栗、羞耻拉扯、心理失防，称男主用固定称谓或「他」；\n"
        "   - `男主第一人称「我」`：整章沉浸在男主的「我」中，写出他的贴身观察、步步试探、掌控欲与呼吸压迫，称女主用固定称谓或「她」；\n"
        "3. **像真正的小说一样自然融合**：\n"
        "   - 每章 360–560 字，自然分成 4–6 段（段落间用 \\n\\n 分隔），节奏有呼吸感，长短句错落；\n"
        "   - 把影片实录对白自然融入动作与心理描写之中（使用「……」中文引号，像真正的小说对话），切忌生硬罗列；\n"
        "   - 剧情章注重氛围、留白、身份禁忌与心理暗涌；`防线动摇`与`官能炽热`章（nsfw）则让情欲描写从前文积蓄的心理张力中自然爆发——大胆而细腻地写出体温炙烤、呼吸凌乱、衣料摩擦、肌肤触碰、声息失控与理智融化的沉浸官能质感，同时扣紧人物关系与贯穿意象，绝不写成廉价流水账；\n"
        "   - 本段首章自然承接前章余韵；若包含全书终章，必须用余韵与开篇意象形成文学闭环。\n\n"
        "严格输出 JSON：\n"
        '{"pages": [{"idx": 1, "narration": "360-560字完整小说章节正文（4-6自然段，\\n\\n分段，零标签）", '
        '"quote": "本章最具灵魂的1句点睛台词（8-26字，无外层引号）", "frame_lines": [12, 28, 45]}]}\n'
        "必须完整输出下方「本次执笔章节详材」中列出的全部章节 idx（顺序一致），并从各章实录对白行号中按时间升序选 3 个错开的 frame_lines（无对白则空数组）。"
    )

    def _write_novel_chunk(arg: tuple[int, tuple[int, int]]) -> dict | None:
        ci, (lo, hi) = arg
        if ci > 0:
            time.sleep(0.55)  # 轻微错峰让首段先写入 sys_w + bible_block KV Cache，后续分段直接享受 98% 缓存折扣
        seg_n = hi - lo
        seg_specs: list[str] = []
        for k in range(lo, hi):
            pk = pages[k]
            seg_specs.append(
                f"▶ 第{k+1}章(idx={pk['idx']}) 规定章名=《{pk['title']}》 | 规定视角={pov_cn[pk['pov']]} | 规定基调={tone_cn[pk['tone']]}\n"
                f"  {write_briefs[k]}"
            )
        usr_w = (
            f"=== 全书《小说架构圣经》（全书共 {n_ch} 章） ===\n{bible_block}\n\n"
            f"=== 本次执笔章节详材（第 {lo+1}–{hi} 章，共 {seg_n} 章） ===\n"
            + "\n\n".join(seg_specs)
        )
        p_res, _, _, _ = _call_llm_json(cfg, sys_w_static, usr_w, mid, max_tokens=3600, feature="story", note=f"完整小说·第{lo+1}-{hi}章")
        return p_res if isinstance(p_res, dict) else None

    from concurrent.futures import ThreadPoolExecutor
    if len(chunks) == 1:
        chunk_results = [_write_novel_chunk((0, chunks[0]))]
    else:
        with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
            chunk_results = list(pool.map(_write_novel_chunk, list(enumerate(chunks))))

    by_idx: dict[int, dict] = {}
    for p_res in chunk_results:
        if not isinstance(p_res, dict):
            continue
        for item in (p_res.get("pages") or []):
            if isinstance(item, dict) and item.get("idx") is not None:
                try:
                    by_idx[int(item["idx"])] = item
                except (TypeError, ValueError):
                    pass

    novelized = False
    if len(by_idx) >= max(1, len(pages) // 2):
        anchored_prewarm: list[tuple[int, int, int, int, int]] = []
        for p in pages:
            pidx = int(p["idx"])
            hit = by_idx.get(pidx)
            if not hit:
                continue
            nar = _clean_novel_prose(str(hit.get("narration") or ""))
            qt = _clean_story_quote(hit.get("quote") or "")
            if nar:
                p["narration"] = nar[:1800]
            if qt:
                p["quote"] = qt[:120]
            flines = hit.get("frame_lines")
            s_ms, e_ms = ch_bounds_map.get(pidx, (int(p["start_ms"]), int(p.get("end_ms") or p["start_ms"] + 3000)))
            span_ch = max(3000, e_ms - s_ms)
            min_gap = max(3500, span_ch // 5)
            if isinstance(flines, list) and len(flines) >= 3 and cue_by_i:
                pts: list[int] = []
                for fl in flines[:3]:
                    try:
                        c_obj = cue_by_i.get(int(fl))
                    except (TypeError, ValueError):
                        c_obj = None
                    if c_obj is not None:
                        t_ms = max(s_ms, min(e_ms, int(c_obj["s"])))
                        pts.append(t_ms)
                if len(pts) == 3:
                    pts.sort()
                    for k in range(1, 3):
                        if pts[k] - pts[k - 1] < min_gap:
                            pts[k] = min(e_ms, pts[k - 1] + min_gap)
                    p["frames"] = [
                        f"/api/user/chapters/{mid}/frame/{pidx}?slot={sl}&t={tm}"
                        for sl, tm in enumerate(pts)
                    ]
                    if len(anchored_prewarm) < 9:
                        for sl, tm in enumerate(pts):
                            anchored_prewarm.append((pidx, sl, tm, s_ms, e_ms))
        if anchored_prewarm:
            prewarm_specs = anchored_prewarm
        if epigraph and pages:
            pages[0]["epigraph"] = epigraph
        novelized = True

    return story_title, epigraph, pages, novelized, prewarm_specs


def route_get_story(handler, query, mid_s):
    """Phase 5a：GET /api/user/story/{mid}?style=ultimate|light_novel|diary_female|diary_male|noir|erotica&regen=0&auto=0
    修复超 24 章缓存永远失效与重进反复编排的问题；ultimate 采用双阶段完整小说架构引擎，其余文风多段并行提速。
    """
    mid = int(mid_s)
    req_style_raw = (query.get("style") or [""])[0].strip()
    style = _normalize_story_style(req_style_raw or "ultimate")
    regen = (query.get("regen") or ["0"])[0] == "1"
    auto_prefer_cached = (query.get("auto") or ["0"])[0] == "1"

    meta_info = _meta_row(mid)
    film_number = str(meta_info.get("number") or "").strip()

    def _try_load_cached(target_style: str, allow_any_fallback: bool) -> dict | None:
        with A.user_db() as conn:
            ch_rows_c = [dict(r) for r in conn.execute(
                "SELECT idx, start_ms, end_ms, kind, title, detail, quote_ms, quote_text, spoiler "
                "FROM media_chapters WHERE metadata_id = ? ORDER BY idx ASC", (mid,)
            ).fetchall()]
            meta_row_c = conn.execute("SELECT summary FROM media_plot_meta WHERE metadata_id = ?", (mid,)).fetchone()
            avail = _list_cached_story_styles(conn, mid)
            if not ch_rows_c:
                return None
            expected_n = min(len(ch_rows_c), 24)
            min_valid_n = max(1, expected_n - 2)
            ch_by_idx_c = {int(r["idx"]): r for r in ch_rows_c}

            cand_styles = [target_style]
            if allow_any_fallback:
                for av in avail:
                    if av not in cand_styles:
                        cand_styles.append(av)

            for st_try in cand_styles:
                cached = None
                try:
                    cached = conn.execute(
                        "SELECT style, story_title, pages_json, prompt_ver FROM story_scripts_v2 WHERE metadata_id = ? AND style = ?",
                        (mid, st_try),
                    ).fetchone()
                except Exception:
                    cached = None
                if not cached or str(cached["pages_json"] or "[]") == "[]":
                    continue
                # 完整小说 v4 升级：淘汰旧版机械拼接的 v3 ultimate 缓存
                if st_try == "ultimate" and str(cached["prompt_ver"] or "") != _ULTIMATE_PROMPT_VER:
                    continue
                try:
                    pages_c = json.loads(cached["pages_json"])
                    valid_len = (len(pages_c) >= 1) if st_try == "ultimate" else (len(pages_c) >= min_valid_n)
                    if isinstance(pages_c, list) and valid_len:
                        local_cues = None
                        need_save = False
                        prewarm_specs: list[tuple[int, int, int, int, int]] = []
                        epigraph_c = ""
                        for p in pages_c:
                            if not epigraph_c and p.get("epigraph"):
                                epigraph_c = str(p.get("epigraph") or "").strip()
                            pidx = int(p.get("idx") or 0)
                            c_ref = ch_by_idx_c.get(pidx)
                            s_ms = int(p.get("start_ms") or (c_ref["start_ms"] if c_ref else 0))
                            e_ms = int(p.get("end_ms") or (c_ref["end_ms"] if c_ref else s_ms + 300000))
                            cleaned_q = _clean_story_quote(p.get("quote") or "")
                            if cleaned_q != str(p.get("quote") or ""):
                                p["quote"] = cleaned_q
                                need_save = True
                            if not isinstance(p.get("frames"), list) or len(p.get("frames") or []) < 3:
                                if local_cues is None:
                                    local_cues, _ = get_cues_for_item(mid)
                                p["frames"] = _build_story_frame_urls(mid, pidx, s_ms, e_ms, local_cues)
                                need_save = True
                            if len(prewarm_specs) < 9:
                                for sl_i, fu in enumerate(p["frames"][:3]):
                                    m_t = re.search(r"[?&]t=(\d+)", str(fu))
                                    if m_t:
                                        prewarm_specs.append((pidx, sl_i, int(m_t.group(1)), s_ms, e_ms))
                        st_title = _clean_story_title(str(cached["story_title"] or ""), film_number)
                        if not st_title:
                            st_title = _fallback_story_title(meta_info, str(meta_row_c["summary"]) if meta_row_c else "", pages_c)
                        if need_save:
                            try:
                                conn.execute(
                                    "UPDATE story_scripts_v2 SET pages_json=?, story_title=?, updated_at=? WHERE metadata_id=? AND style=?",
                                    (json.dumps(pages_c, ensure_ascii=False), st_title, A.now_iso(), mid, st_try),
                                )
                                conn.commit()
                            except Exception:
                                pass
                        if prewarm_specs:
                            _prewarm_story_frames_bg(mid, prewarm_specs)
                        return {
                            "ok": True, "metadata_id": mid, "style": st_try,
                            "story_title": st_title,
                            "epigraph": epigraph_c,
                            "word_count": _story_word_count(pages_c),
                            "cached": True, "novelized": True,
                            "available_styles": avail,
                            "pages": pages_c,
                        }
                except Exception:
                    continue
        return None

    # 1) 极速无锁直读缓存（进页面若已有该文风或 auto 模式下已有任意已编排文风，直接 <15ms 秒开，绝不重编！）
    if not regen:
        hit_cached = _try_load_cached(style, allow_any_fallback=auto_prefer_cached)
        if hit_cached is not None:
            return handler._json(hit_cached)

    # 2) 单飞锁：避免重复进出页面或连点导致并发跑多份 LLM 编排
    with _story_lock_for(mid, style):
        if not regen:
            hit_cached2 = _try_load_cached(style, allow_any_fallback=auto_prefer_cached)
            if hit_cached2 is not None:
                return handler._json(hit_cached2)

        with A.user_db() as conn:
            ch_rows = [dict(r) for r in conn.execute(
                "SELECT idx, start_ms, end_ms, kind, title, detail, quote_ms, quote_text, spoiler "
                "FROM media_chapters WHERE metadata_id = ? ORDER BY idx ASC", (mid,)
            ).fetchall()]
            meta_row = conn.execute("SELECT summary FROM media_plot_meta WHERE metadata_id = ?", (mid,)).fetchone()
            avail_now = _list_cached_story_styles(conn, mid)

        if not ch_rows:
            return handler._json({
                "ok": True, "metadata_id": mid, "style": style,
                "story_title": "", "cached": False, "novelized": False,
                "available_styles": avail_now, "pages": [],
            })

        if regen:
            _clear_story_frame_cache(mid)

        local_cues, _ = get_cues_for_item(mid)
        summary = str(meta_row["summary"]) if meta_row else ""
        cfg = get_ai_settings()
        llm_ready = bool(cfg.get("llm_base_url", "").strip() and cfg.get("llm_api_key", "").strip())
        paused = cfg.get("paused", "0") == "1"
        day_films, day_tokens, _ = _today_usage()
        within_budget = (day_films < int(float(cfg.get("daily_max_films") or 20)) and
                         day_tokens < int(float(cfg.get("daily_max_tokens") or 200000)))

        # ---- 完整小说引擎专用通路（style == "ultimate"）----
        if style == "ultimate":
            epigraph = ""
            if llm_ready and not paused and within_budget:
                story_title, epigraph, pages, novelized, prewarm_u = _generate_ultimate_novel(
                    cfg, mid, film_number, meta_info, summary, ch_rows, local_cues
                )
            else:
                story_title, epigraph, pages, novelized, prewarm_u = (
                    _fallback_story_title(meta_info, summary, []), "", [], False, []
                )
            if prewarm_u:
                _prewarm_story_frames_bg(mid, prewarm_u)
            if novelized and pages:
                now_s = A.now_iso()
                pj = json.dumps(pages, ensure_ascii=False)
                with A.user_db() as conn:
                    conn.execute(
                        "INSERT INTO story_scripts_v2(metadata_id, style, story_title, pages_json, prompt_ver, updated_at) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(metadata_id, style) DO UPDATE SET story_title=excluded.story_title, pages_json=excluded.pages_json, prompt_ver=excluded.prompt_ver, updated_at=excluded.updated_at",
                        (mid, style, story_title, pj, _ULTIMATE_PROMPT_VER, now_s),
                    )
                    conn.execute(
                        "INSERT INTO story_scripts(metadata_id, style, pages_json, prompt_ver, updated_at) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(metadata_id) DO UPDATE SET style=excluded.style, pages_json=excluded.pages_json, updated_at=excluded.updated_at",
                        (mid, style, pj, _ULTIMATE_PROMPT_VER, now_s),
                    )
                    conn.commit()
                    avail_now = _list_cached_story_styles(conn, mid)
            if pages:
                return handler._json({
                    "ok": True,
                    "metadata_id": mid,
                    "style": style,
                    "story_title": story_title,
                    "epigraph": epigraph,
                    "word_count": _story_word_count(pages),
                    "cached": False,
                    "novelized": novelized,
                    "available_styles": avail_now,
                    "pages": pages,
                })

        chosen = ch_rows[:24]
        prewarm_specs_new: list[tuple[int, int, int, int, int]] = []

        def _base_pages() -> list[dict]:
            out = []
            for c in chosen:
                idx = int(c["idx"])
                s_ms = int(c["start_ms"])
                e_ms = int(c["end_ms"])
                tfile = os.path.join(_thumb_dir(), f"{mid}_{idx}.jpg")
                frames = _build_story_frame_urls(mid, idx, s_ms, e_ms, local_cues)
                if len(prewarm_specs_new) < 9:
                    for sl_i, fu in enumerate(frames[:3]):
                        m_t = re.search(r"[?&]t=(\d+)", str(fu))
                        if m_t:
                            prewarm_specs_new.append((idx, sl_i, int(m_t.group(1)), s_ms, e_ms))
                out.append({
                    "idx": idx,
                    "start_ms": s_ms,
                    "end_ms": e_ms,
                    "kind": str(c.get("kind") or "plot"),
                    "spoiler": bool(c.get("spoiler")),
                    "title": str(c["title"]),
                    "context": f"{_fmt_ms(s_ms)} · {c['title']}",
                    "narration": str(c["detail"] or c["title"]),
                    "quote": _clean_story_quote(c["quote_text"] or ""),
                    "thumb": f"/api/user/chapters/{mid}/thumb/{idx}" if os.path.isfile(tfile) else "",
                    "frames": frames,
                })
            return out

        pages = _base_pages()
        story_title = _fallback_story_title(meta_info, summary, pages)
        if prewarm_specs_new:
            _prewarm_story_frames_bg(mid, prewarm_specs_new)

        novelized = False
        if llm_ready and not paused and within_budget:
            style_spec = _STORY_STYLES[style]
            film_title = str(meta_info.get("title") or "").strip()
            film_plot = str(meta_info.get("plot") or "").strip()[:320]
            cue_by_i = {int(c["i"]): c for c in local_cues}
            ch_bounds_map: dict[int, tuple[int, int]] = {}
            brief_lines: list[str] = []
            for i, p in enumerate(pages):
                ch_src = chosen[i] if i < len(chosen) else {}
                s_ms = int(ch_src.get("start_ms") or p["start_ms"])
                e_ms = int(ch_src.get("end_ms") or (s_ms + 300000))
                ch_bounds_map[int(p["idx"])] = (s_ms, e_ms)
                in_ch = [c for c in local_cues if s_ms <= int(c["s"]) <= e_ms and len(str(c["t"])) >= 3]
                sample_d = ""
                if in_ch:
                    # 采样 6 条关键对白，减少 35% 冗余 token，显著提升首字与输出速度
                    step = max(1, len(in_ch) // 6)
                    picked_c = [in_ch[k] for k in range(0, len(in_ch), step)][:6]
                    sample_d = "\n    实录对白：" + " | ".join(
                        f"#{c['i']}[{_fmt_ms(int(c['s']))}]{str(c['t'])[:22]}" for c in picked_c
                    )
                kind_lbl = "亲密高潮" if p.get("kind") == "nsfw" else "剧情推进"
                tfile_p = os.path.join(_thumb_dir(), f"{mid}_{p['idx']}.jpg")
                vis_cue = _describe_thumb_locally(tfile_p) if os.path.isfile(tfile_p) else ""
                brief_lines.append(
                    f"第{i+1}幕(idx={p['idx']}, {kind_lbl}, {_fmt_ms(s_ms)}-{_fmt_ms(e_ms)}{vis_cue}): "
                    f"标题「{p['title']}」 概要={p['narration']} 代表台词=「{p['quote']}」{sample_d}"
                )

            head_parts = []
            if film_title:
                head_parts.append(f"影片标题：{film_title}")
            film_actors = meta_info.get("actors") or []
            if isinstance(film_actors, list) and film_actors:
                head_parts.append("主演：" + "、".join(str(x) for x in film_actors[:4]))
            if film_plot:
                head_parts.append(f"影片简介：{film_plot}")
            if summary:
                head_parts.append(f"剧情总梗概：{summary}")
            head_txt = "\n".join(head_parts)

            # 按幕数自动切分为 1~3 个连续分段并并行调用 LLM（24 幕由 ~60s 提速至 ~15-20s！）
            n_pages = len(pages)
            if n_pages <= 7:
                chunks = [(0, n_pages)]
            elif n_pages <= 14:
                mid_pt = (n_pages + 1) // 2
                chunks = [(0, mid_pt), (mid_pt, n_pages)]
            else:
                c1 = (n_pages + 2) // 3
                c2 = (n_pages * 2 + 2) // 3
                chunks = [(0, c1), (c1, c2), (c2, n_pages)]

            len_hint = "105-185字（自然分2-3段）" if style == "ultimate" else "65-145字"

            sys_p_static = (
                "你是资深影视编剧与小说作家。请以「每幕实录对白」为核心依据，将用户给出的分幕连贯改写为严格符合以下文风的视觉小说脚本。\n"
                f"目标文风（务必特征鲜明、绝不混同其他体裁）：\n{style_spec['prompt']}\n\n"
                "严格输出 JSON：\n"
                '{"story_title": "仅当本段包含第1幕时输出6-16字贴合全篇剧情与文风的中文标题（不含书名号与番号），否则留空或省略", '
                f'"pages": [{{"idx": 1, "narration": "{len_hint}严格符合目标文风的段落", '
                '"quote": "只挑最点睛的单句原声台词（8-28字，严禁合并多句、严禁换行、不加外层引号）", "frame_lines": [12, 28, 45]}]}\n'
                "核心要求：\n"
                "- 必须完整输出下方给出的全部分幕（idx 与输入一一对应），不得遗漏或提前截断；\n"
                "- **文风界限极致清晰**：严格遵守目标文风的人称、句式与节奏；\n"
                "- **quote 只保留 1 句最点睛台词（≤28字）**：严禁合并多句或加外层引号；\n"
                "- **严格忠实实录对白与情绪动作**：不凭空捏造未出现的地点/家具/服饰；\n"
                "- **图文锚定**：每幕从实录对白行号中按时间升序选 3 个尽量错开的 `frame_lines: [l1, l2, l3]`（无对白则空数组）。"
            )

            def _gen_chunk(ch_idx_range: tuple[int, tuple[int, int]]) -> dict | None:
                ci, (lo, hi) = ch_idx_range
                if ci > 0:
                    time.sleep(0.5)
                seg_n = hi - lo
                prev_bridge = ""
                if lo > 0:
                    prev_p = pages[lo - 1]
                    prev_bridge = f"\n前情衔接（第{lo}幕）：「{prev_p['title']}」— {str(prev_p['narration'])[:80]}\n"
                title_hint = "（本段含第 1 幕，请输出 story_title）" if ci == 0 else "（非首段，story_title 可省略）"
                usr_p = f"{head_txt}{prev_bridge}\n--- 本段分幕（第 {lo+1}–{hi} 幕，共 {seg_n} 幕 / 全篇 {n_pages} 幕）{title_hint} ---\n" + "\n".join(brief_lines[lo:hi])
                max_tok = 2600 if style == "ultimate" else 2200
                p_res, _, _, _ = _call_llm_json(cfg, sys_p_static, usr_p, mid, max_tokens=max_tok, feature="story", note=style_spec["label"])
                return p_res if isinstance(p_res, dict) else None

            from concurrent.futures import ThreadPoolExecutor
            if len(chunks) == 1:
                chunk_results = [_gen_chunk((0, chunks[0]))]
            else:
                with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
                    chunk_results = list(pool.map(_gen_chunk, list(enumerate(chunks))))

            by_idx: dict[int, dict] = {}
            for ci, p_res in enumerate(chunk_results):
                if not isinstance(p_res, dict):
                    continue
                if ci == 0:
                    gen_title = _clean_story_title(str(p_res.get("story_title") or ""), film_number)
                    if gen_title:
                        story_title = gen_title
                for item in (p_res.get("pages") or []):
                    if isinstance(item, dict) and item.get("idx") is not None:
                        try:
                            by_idx[int(item["idx"])] = item
                        except (TypeError, ValueError):
                            pass

            if len(by_idx) >= max(1, len(pages) // 2):
                nar_cap = 520 if style == "ultimate" else 340
                anchored_prewarm: list[tuple[int, int, int, int, int]] = []
                for p in pages:
                    pidx = int(p["idx"])
                    hit = by_idx.get(pidx)
                    if hit:
                        nar = str(hit.get("narration") or "").strip()
                        qt = _clean_story_quote(hit.get("quote") or "")
                        if nar:
                            p["narration"] = nar[:nar_cap]
                        if qt:
                            p["quote"] = qt[:120]
                        flines = hit.get("frame_lines")
                        s_ms, e_ms = ch_bounds_map.get(pidx, (int(p["start_ms"]), int(p.get("end_ms") or p["start_ms"] + 3000)))
                        span_ch = max(3000, e_ms - s_ms)
                        min_gap = max(3500, span_ch // 5)
                        if isinstance(flines, list) and len(flines) >= 3 and cue_by_i:
                            pts: list[int] = []
                            for fl in flines[:3]:
                                try:
                                    c_obj = cue_by_i.get(int(fl))
                                except (TypeError, ValueError):
                                    c_obj = None
                                if c_obj is not None:
                                    t_ms = max(s_ms, min(e_ms, int(c_obj["s"])))
                                    pts.append(t_ms)
                            if len(pts) == 3:
                                pts.sort()
                                for k in range(1, 3):
                                    if pts[k] - pts[k - 1] < min_gap:
                                        pts[k] = min(e_ms, pts[k - 1] + min_gap)
                                p["frames"] = [
                                    f"/api/user/chapters/{mid}/frame/{pidx}?slot={sl}&t={tm}"
                                    for sl, tm in enumerate(pts)
                                ]
                                if len(anchored_prewarm) < 9:
                                    for sl, tm in enumerate(pts):
                                        anchored_prewarm.append((pidx, sl, tm, s_ms, e_ms))
                if anchored_prewarm:
                    _prewarm_story_frames_bg(mid, anchored_prewarm)
                novelized = True
                now_s = A.now_iso()
                pj = json.dumps(pages, ensure_ascii=False)
                with A.user_db() as conn:
                    conn.execute(
                        "INSERT INTO story_scripts_v2(metadata_id, style, story_title, pages_json, prompt_ver, updated_at) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(metadata_id, style) DO UPDATE SET story_title=excluded.story_title, pages_json=excluded.pages_json, prompt_ver=excluded.prompt_ver, updated_at=excluded.updated_at",
                        (mid, style, story_title, pj, "v3", now_s),
                    )
                    conn.execute(
                        "INSERT INTO story_scripts(metadata_id, style, pages_json, prompt_ver, updated_at) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(metadata_id) DO UPDATE SET style=excluded.style, pages_json=excluded.pages_json, updated_at=excluded.updated_at",
                        (mid, style, pj, "v3", now_s),
                    )
                    conn.commit()
                    avail_now = _list_cached_story_styles(conn, mid)

        return handler._json({
            "ok": True,
            "metadata_id": mid,
            "style": style,
            "story_title": story_title,
            "cached": False,
            "novelized": novelized,
            "available_styles": avail_now,
            "pages": pages,
        })


def _jpeg_file_to_data_uri(path: str, max_w: int = 720, quality: int = 76) -> str:
    """将本地剧照压缩为适配移动端的 data:image/jpeg;base64 字符串，兼顾画质与单文件体积。"""
    if not path or not os.path.isfile(path):
        return ""
    try:
        from PIL import Image  # type: ignore
        with Image.open(path) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w > max_w and w > 0:
                nh = max(1, int(h * max_w / w))
                im = im.resize((max_w, nh), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            raw = buf.getvalue()
    except Exception:
        try:
            raw = open(path, "rb").read()
        except OSError:
            return ""
    if not raw:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def _resolve_story_frame_paths(mid: int, page: dict, max_imgs: int = 2) -> list[str]:
    """为导出单页收集已缓存的本地章节剧照路径（优先 frames 槽位，回退章节主缩略图）。"""
    tdir = _thumb_dir()
    idx = int(page.get("idx") or 0)
    found: list[str] = []
    seen: set[str] = set()
    for fu in (page.get("frames") or []):
        s = str(fu or "")
        ms_slot = re.search(r"[?&]slot=(\d+)", s)
        ms_t = re.search(r"[?&]t=(\d+)", s)
        if ms_slot and ms_t:
            p = os.path.join(tdir, f"{mid}_{idx}_f{int(ms_slot.group(1))}_{int(ms_t.group(1))}.jpg")
            if os.path.isfile(p) and p not in seen:
                seen.add(p)
                found.append(p)
                if len(found) >= max_imgs:
                    return found
    # 回退扫描同章已落盘帧或主缩略图
    main_t = os.path.join(tdir, f"{mid}_{idx}.jpg")
    if os.path.isfile(main_t) and main_t not in seen:
        found.append(main_t)
    return found[:max_imgs]


def _render_story_export_html(
    story_title: str,
    number: str,
    style_label: str,
    summary: str,
    pages: list[dict],
    mid: int,
) -> str:
    esc = _html.escape
    toc_items: list[str] = []
    sec_blocks: list[str] = []
    is_book = any(p.get("pov") or p.get("epigraph") for p in pages)
    unit = "章" if is_book else "幕"
    epigraph = next((str(p.get("epigraph") or "").strip() for p in pages if p.get("epigraph")), "")
    pov_map = {"female": "女主视角", "male": "男主视角"}
    for i, p in enumerate(pages, 1):
        ch_t = str(p.get("title") or f"第 {i} {unit}")
        t_str = _fmt_ms(int(p.get("start_ms") or 0))
        kind_badge = "高潮" if str(p.get("kind") or "") == "nsfw" else "剧情"
        pov_lbl = pov_map.get(str(p.get("pov") or ""), "")
        pov_html = f'<span class="ch-badge pov">{esc(pov_lbl)}</span>' if pov_lbl else ""
        toc_items.append(
            f'<a class="toc-item" href="#ch-{i}"><span class="toc-num">{i:02d}</span>'
            f'<span class="toc-title">{esc(ch_t)}</span><span class="toc-time">{esc(t_str)}</span></a>'
        )
        img_paths = _resolve_story_frame_paths(mid, p, max_imgs=2)
        imgs_html = ""
        if img_paths:
            uris = [_jpeg_file_to_data_uri(fp) for fp in img_paths]
            uris = [u for u in uris if u]
            if uris:
                cls = "gallery two" if len(uris) >= 2 else "gallery one"
                imgs_html = (
                    f'<div class="{cls}">'
                    + "".join(f'<img src="{u}" loading="lazy" alt="{esc(ch_t)}" />' for u in uris)
                    + "</div>"
                )
        raw_nar = str(p.get("narration") or "").strip()
        para_list = [x.strip() for x in re.split(r"\n+", raw_nar) if x.strip()]
        nar_html = "".join(f'<p class="nar">{esc(pa)}</p>' for pa in para_list) if para_list else ""
        qt = _clean_story_quote(str(p.get("quote") or ""))
        quote_html = f'<blockquote>「{esc(qt)}」</blockquote>' if qt else ""
        sec_blocks.append(
            f'<section class="chapter" id="ch-{i}">'
            f'<div class="ch-head"><span class="ch-idx">第 {i:02d} {unit}</span>'
            f'<span class="ch-badge {esc(str(p.get("kind") or "plot"))}">{kind_badge}</span>'
            f'{pov_html}'
            f'<span class="ch-time">{esc(t_str)}</span></div>'
            f'<h2>{esc(ch_t)}</h2>'
            f'{imgs_html}'
            f'{nar_html}'
            f'{quote_html}'
            f'</section>'
        )
    wc = _story_word_count(pages)
    sub_meta = " · ".join(x for x in [number, style_label, f"共 {len(pages)} {unit}", f"约 {wc} 字" if wc > 0 else ""] if x)
    lead_txt = epigraph or summary
    sum_html = f'<p class="summary">{esc(lead_txt)}</p>' if lead_txt else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover" />
<title>{esc(story_title)} — 视觉小说</title>
<style>
:root{{--bg:#0d0e14;--card:#161822;--text:#f1f2f6;--dim:#9ca3b4;--accent:#e879a8;--border:rgba(255,255,255,.09);--quote-bg:rgba(232,121,168,.12);}}
body.paper{{--bg:#f7f2e8;--card:#fffdf8;--text:#26211c;--dim:#766b5e;--accent:#b4536e;--border:rgba(60,45,30,.12);--quote-bg:rgba(180,83,110,.09);}}
*{{box-sizing:border-box;}}
body{{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","HarmonyOS Sans","Microsoft YaHei",sans-serif;line-height:1.82;transition:background .25s,color .25s;}}
.wrap{{max-width:740px;margin:0 auto;padding:20px 16px 64px;}}
.topbar{{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:18px;}}
.brand{{font-size:12px;letter-spacing:.12em;color:var(--dim);text-transform:uppercase;}}
.theme-btn{{border:1px solid var(--border);background:var(--card);color:var(--text);padding:6px 12px;border-radius:999px;font-size:12px;cursor:pointer;}}
header{{background:var(--card);border:1px solid var(--border);border-radius:18px;padding:24px 20px;margin-bottom:18px;}}
h1{{margin:0 0 8px;font-size:24px;line-height:1.35;}}
.meta{{font-size:13px;color:var(--accent);font-weight:600;margin-bottom:10px;}}
.summary{{margin:10px 0 0;font-size:14px;color:var(--dim);}}
.toc{{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:14px 16px;margin-bottom:22px;}}
.toc-label{{font-size:12px;color:var(--dim);margin-bottom:8px;letter-spacing:.08em;}}
.toc-grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:6px;}}
.toc-item{{display:flex;align-items:center;gap:8px;padding:7px 10px;border-radius:10px;text-decoration:none;color:var(--text);background:rgba(127,127,127,.07);font-size:13px;}}
.toc-num{{font-variant-numeric:tabular-nums;color:var(--accent);font-weight:700;font-size:12px;}}
.toc-title{{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}}
.toc-time{{font-size:11px;color:var(--dim);font-variant-numeric:tabular-nums;}}
.chapter{{background:var(--card);border:1px solid var(--border);border-radius:18px;padding:20px;margin-bottom:16px;}}
.ch-head{{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--dim);margin-bottom:6px;}}
.ch-idx{{color:var(--accent);font-weight:700;}}
.ch-badge{{padding:2px 7px;border-radius:999px;font-size:11px;background:rgba(127,127,127,.14);}}
.ch-badge.nsfw{{background:rgba(232,121,168,.18);color:var(--accent);}}
.ch-time{{margin-left:auto;font-variant-numeric:tabular-nums;}}
.chapter h2{{margin:0 0 12px;font-size:18px;line-height:1.4;}}
.gallery{{display:grid;gap:8px;margin-bottom:14px;}}
.gallery.one{{grid-template-columns:1fr;}}
.gallery.two{{grid-template-columns:1fr 1fr;}}
.gallery img{{width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:12px;display:block;background:#000;}}
.nar{{margin:0 0 12px;font-size:15.5px;text-align:justify;}}
blockquote{{margin:0;padding:10px 14px;border-left:3px solid var(--accent);background:var(--quote-bg);border-radius:0 10px 10px 0;font-size:14.5px;font-weight:500;}}
footer{{text-align:center;color:var(--dim);font-size:12px;margin-top:28px;}}
@media(max-width:520px){{.gallery.two{{grid-template-columns:1fr;}}}}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <span class="brand">AMANE · VISUAL NOVEL</span>
    <button class="theme-btn" id="tbtn" onclick="document.body.classList.toggle('paper');this.textContent=document.body.classList.contains('paper')?'夜间阅读':'暖纸阅读'">暖纸阅读</button>
  </div>
  <header>
    <div class="meta">{esc(sub_meta)}</div>
    <h1>{esc(story_title)}</h1>
    {sum_html}
  </header>
  <nav class="toc">
    <div class="toc-label">目录 · 共 {len(pages)} 幕</div>
    <div class="toc-grid">{''.join(toc_items)}</div>
  </nav>
  {''.join(sec_blocks)}
  <footer>由 Amane 视觉小说导出 · 离线单文件可直接分享阅读</footer>
</div>
</body>
</html>"""


def _render_story_export_text(
    story_title: str,
    number: str,
    style_label: str,
    summary: str,
    pages: list[dict],
    is_md: bool,
) -> str:
    lines: list[str] = []
    if is_md:
        lines.append(f"# {story_title}")
        lines.append("")
        meta_s = " · ".join(x for x in [number, style_label, f"共 {len(pages)} 幕"] if x)
        if meta_s:
            lines.append(f"> {meta_s}")
            lines.append("")
        if summary:
            lines.append(summary)
            lines.append("")
        lines.append("---")
        lines.append("")
        for i, p in enumerate(pages, 1):
            t_str = _fmt_ms(int(p.get("start_ms") or 0))
            ch_t = str(p.get("title") or f"第 {i} 幕")
            lines.append(f"## 第 {i:02d} 幕 · {ch_t}（{t_str}）")
            lines.append("")
            nar = str(p.get("narration") or "").strip()
            if nar:
                lines.append(nar)
                lines.append("")
            qt = _clean_story_quote(str(p.get("quote") or ""))
            if qt:
                lines.append(f"> 「{qt}」")
                lines.append("")
    else:
        lines.append(story_title)
        meta_s = " · ".join(x for x in [number, style_label, f"共 {len(pages)} 幕"] if x)
        if meta_s:
            lines.append(meta_s)
        if summary:
            lines.append("")
            lines.append(summary)
        lines.append("=" * 32)
        lines.append("")
        for i, p in enumerate(pages, 1):
            t_str = _fmt_ms(int(p.get("start_ms") or 0))
            ch_t = str(p.get("title") or f"第 {i} 幕")
            lines.append(f"【第 {i:02d} 幕】{ch_t} ({t_str})")
            nar = str(p.get("narration") or "").strip()
            if nar:
                lines.append(nar)
            qt = _clean_story_quote(str(p.get("quote") or ""))
            if qt:
                lines.append(f"「{qt}」")
            lines.append("")
    return "\n".join(lines).strip() + "\n"


def route_export_story(handler, query, mid_s):
    """GET /api/user/story/{mid}/export?style=...&format=html|md|txt&plot_only=0|1
    将视觉小说导出为可离线直接分享阅读的单文件（HTML 内嵌压缩剧照 / Markdown / 纯文本）。
    """
    mid = int(mid_s)
    style = _normalize_story_style((query.get("style") or ["light_novel"])[0])
    fmt = (query.get("format") or ["html"])[0].strip().lower()
    if fmt not in ("html", "md", "txt"):
        fmt = "html"
    plot_only = (query.get("plot_only") or ["0"])[0] == "1"

    meta_info = _meta_row(mid)
    film_number = str(meta_info.get("number") or "").strip()
    pages: list[dict] = []
    story_title = ""
    summary = ""

    with A.user_db() as conn:
        meta_row = conn.execute("SELECT summary FROM media_plot_meta WHERE metadata_id = ?", (mid,)).fetchone()
        summary = str(meta_row["summary"] or "") if meta_row else ""
        cached = conn.execute(
            "SELECT story_title, pages_json FROM story_scripts_v2 WHERE metadata_id = ? AND style = ?",
            (mid, style),
        ).fetchone()
        if not cached:
            # 回退读该片任意已生成文风，或使用章节原文
            cached = conn.execute(
                "SELECT story_title, pages_json, style FROM story_scripts_v2 WHERE metadata_id = ? ORDER BY updated_at DESC LIMIT 1",
                (mid,),
            ).fetchone()
        if cached and str(cached["pages_json"] or "[]") != "[]":
            try:
                pages = json.loads(cached["pages_json"]) or []
                story_title = _clean_story_title(str(cached["story_title"] or ""), film_number)
            except Exception:
                pages = []
        if not pages:
            ch_rows = [dict(r) for r in conn.execute(
                "SELECT idx, start_ms, end_ms, kind, title, detail, quote_text FROM media_chapters WHERE metadata_id = ? ORDER BY idx ASC",
                (mid,),
            ).fetchall()]
            for c in ch_rows[:24]:
                pages.append({
                    "idx": int(c["idx"]),
                    "start_ms": int(c["start_ms"] or 0),
                    "end_ms": int(c["end_ms"] or 0),
                    "kind": str(c.get("kind") or "plot"),
                    "title": str(c.get("title") or ""),
                    "narration": str(c.get("detail") or c.get("title") or ""),
                    "quote": _clean_story_quote(str(c.get("quote_text") or "")),
                    "frames": [],
                })

    if not pages:
        return handler._error(404, "暂无可导出的视觉小说内容")

    if plot_only:
        only_p = [p for p in pages if str(p.get("kind") or "plot") != "nsfw"]
        if only_p:
            pages = only_p

    if not story_title:
        story_title = _fallback_story_title(meta_info, summary, pages)

    style_label = _STORY_STYLES.get(style, {}).get("label", style)
    if fmt == "html":
        body_text = _render_story_export_html(story_title, film_number, style_label, summary, pages, mid)
        ctype = "text/html; charset=utf-8"
        ext = "html"
    elif fmt == "md":
        body_text = _render_story_export_text(story_title, film_number, style_label, summary, pages, is_md=True)
        ctype = "text/markdown; charset=utf-8"
        ext = "md"
    else:
        body_text = _render_story_export_text(story_title, film_number, style_label, summary, pages, is_md=False)
        ctype = "text/plain; charset=utf-8"
        ext = "txt"

    raw_bytes = body_text.encode("utf-8")
    safe_base = re.sub(r'[\\/:*?"<>|\r\n]+', "_", f"{film_number}_{story_title}" if film_number else story_title).strip("_ ")[:48] or f"story_{mid}"
    fname = f"{safe_base}.{ext}"
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(raw_bytes)))
    handler.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(fname)}")
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(raw_bytes)


def install(api) -> None:
    global A
    A = api
    for sql in DDL:
        api.add_ddl(sql)
    api.add_init(_init_extension)
    api.hook("item_extra", hook_item_extra)
    api.hook("taste_extra", hook_taste_extra)

    api.route("GET", r"/api/user/chapters/analyzed")(route_analyzed_list)
    api.route("GET", r"/api/user/chapters/(\d+)/thumb/(\d+)")(route_chapter_thumb)
    api.route("GET", r"/api/user/chapters/(\d+)/frame/(\d+)")(route_chapter_frame)
    api.route("GET", r"/api/user/chapters/(\d+)")(route_get_chapters)
    api.route("GET", r"/api/user/story/(\d+)/export")(route_export_story)
    api.route("GET", r"/api/user/story/(\d+)")(route_get_story)
    api.route("POST", r"/api/user/chapters/analyze")(route_analyze_chapters)
    api.route("POST", r"/api/user/chapters/pause")(route_pause)
    api.route("POST", r"/api/user/chapters/backfill/estimate")(route_backfill_estimate)
    api.route("POST", r"/api/user/chapters/backfill/start")(route_backfill_start)
    api.route("POST", r"/api/user/chapters/backfill/stop")(route_backfill_stop)
    api.route("GET", r"/api/user/plot-tags/(\d+)/media")(route_plot_tag_media)
    api.route("GET", r"/api/user/plot-tags")(route_plot_tags)
    api.route("GET", r"/api/user/ai/profiles")(route_ai_profiles_list)
    api.route("POST", r"/api/user/ai/profiles/(\d+)/activate")(route_ai_profile_activate)
    api.route("DELETE", r"/api/user/ai/profiles/(\d+)")(route_ai_profile_delete)
    api.route("GET", r"/api/user/ai/config")(route_ai_config_get)
    api.route("PUT", r"/api/user/ai/config")(route_ai_config_put)
    api.route("POST", r"/api/user/ai/test")(route_ai_test)
    api.route("POST", r"/api/user/ai/models")(route_ai_models)
    api.route("GET", r"/api/user/ai/price-hint")(route_ai_price_hint)
    api.route("POST", r"/api/user/llm/recalculate-cost")(route_llm_recalculate_cost)
    api.route("GET", r"/api/user/llm/usage")(route_llm_usage)
