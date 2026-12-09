#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全站统一 LLM 实时成本记账与真实人民币定价底座（Single Source of Truth）。

第一性原理：
  1. 单一记账入口：剧情拆解、视觉小说、智能搜索（规划/精排/口癖）、推荐搜索词、
     外语字幕翻译、接口连通测试全部统一写入 llm_usage_log，绝不漏记、绝不字段错位；
  2. 最新 2026 官方人民币口径（¥ / 1M tokens）：
     - DeepSeek V4 官方采用「峰谷分时（闲时 5 折）」+「极低价缓存命中（~2%）」：
       · deepseek-flash（V4.1-Flash）：高峰 ¥2.00 / ¥8.00（缓存命中 ¥0.04），闲时 ¥1.00 / ¥4.00（缓存命中 ¥0.02）
       · deepseek-v4-pro（V4-Pro）：高峰 ¥9.00 / ¥27.00（缓存命中 ¥0.30），闲时 ¥4.50 / ¥13.50（缓存命中 ¥0.15）
       · 高峰时段：北京时间周一至周五 09:00-12:00、14:00-18:00；其余及周末自动按闲时 5 折计费；
     - 同步内置通义千问、豆包、智谱 GLM、Kimi、OpenAI、Gemini、Claude 最新折合人民币参考价；
     - 自动识别本地/局域网免费端点（ollama / 192.168.* = ¥0.00）；
  3. 历史遗留旧单价（0.14/0.28 美元价，或旧 V3 2.00/3.00 估算价）平滑升级为准确 V4 峰谷价，并支持按每条记录真实发生时刻重算。
"""
from __future__ import annotations

import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

# 通用云端默认人民币基准单价（元 / 百万 tokens，以 DeepSeek V4 Flash 高峰标准为基准，闲时自动 5 折）
DEFAULT_PRICE_IN_CNY: float = 2.00
DEFAULT_PRICE_OUT_CNY: float = 8.00
DEFAULT_CACHE_HIT_RATIO: float = 0.02   # DeepSeek V4 Flash: ¥0.04 / ¥2.00 = 2%
_CN_TZ = timezone(timedelta(hours=8))

# 主流模型人民币参考价目录：
# (匹配关键词, 高峰/标准输入 ¥/1M, 高峰/标准输出 ¥/1M, 缓存命中占比, 是否支持DeepSeek峰谷闲时5折, 展示说明)
_MODEL_PRICE_CATALOG: list[tuple[tuple[str, ...], float, float, float, bool, str]] = [
    (("deepseek-v4-pro", "deepseek-pro", "v4-pro"), 9.00, 27.00, 0.0333, True, "DeepSeek V4 Pro 官方价（高峰¥9/¥27，闲时5折）"),
    (("deepseek-flash", "v4.1-flash", "v4-flash", "deepseek-v4"), 2.00, 8.00, 0.02, True, "DeepSeek V4 Flash 官方价（高峰¥2/¥8，闲时5折）"),
    (("deepseek-reasoner", "deepseek-r1"), 4.00, 16.00, 0.10, True, "DeepSeek R1 官方价（闲时5折）"),
    (("deepseek-chat", "deepseek-v3", "deepseek"), 2.00, 8.00, 0.02, True, "DeepSeek 官方价（高峰¥2/¥8，闲时5折）"),
    (("qwen-turbo", "qwen-flash", "qwen3-8b", "qwen2.5-7b"), 0.30, 0.60, 0.20, False, "通义千问 Turbo 参考价"),
    (("qwen-plus", "qwen3-32b", "qwen2.5-72b"), 0.80, 2.00, 0.20, False, "通义千问 Plus 参考价"),
    (("qwen-max", "qwen3-max", "qwen3-235b"), 2.40, 9.60, 0.20, False, "通义千问 Max 参考价"),
    (("doubao-lite", "doubao-1.5-lite", "doubao-flash"), 0.30, 0.60, 0.20, False, "豆包 Lite 参考价"),
    (("doubao-pro", "doubao-1.5-pro", "doubao-seed", "doubao"), 0.80, 2.00, 0.20, False, "豆包 Pro 参考价"),
    (("glm-4-flash", "glm-4.5-flash"), 0.10, 0.10, 0.20, False, "智谱 GLM Flash 参考价"),
    (("glm-4-air", "glm-4.5-air"), 0.50, 0.50, 0.20, False, "智谱 GLM Air 参考价"),
    (("glm-4-plus", "glm-4.5", "glm-4"), 5.00, 5.00, 0.20, False, "智谱 GLM 参考价"),
    (("kimi-k2", "moonshot", "kimi"), 2.00, 10.00, 0.25, False, "Kimi / Moonshot 参考价"),
    (("gpt-4o-mini", "gpt-4.1-mini", "gpt-5-mini", "o4-mini", "o3-mini"), 1.10, 4.40, 0.50, False, "OpenAI Mini 折合人民币"),
    (("gpt-4o", "gpt-4.1", "gpt-5"), 18.00, 72.00, 0.50, False, "OpenAI Flagship 折合人民币"),
    (("gemini-2.5-flash", "gemini-2.0-flash", "gemini-flash"), 2.20, 18.00, 0.25, False, "Gemini Flash 折合人民币"),
    (("gemini-2.5-pro", "gemini-pro"), 9.00, 72.00, 0.25, False, "Gemini Pro 折合人民币"),
    (("claude-3.5-haiku", "claude-haiku", "haiku"), 5.80, 29.00, 0.10, False, "Claude Haiku 折合人民币"),
    (("claude-sonnet", "claude-3.5-sonnet", "claude-3.7-sonnet", "claude-4"), 21.80, 109.00, 0.10, False, "Claude Sonnet 折合人民币"),
    (("minimax", "abab"), 1.00, 4.00, 0.20, False, "MiniMax 参考价"),
]

# 功能分类中文名映射（用于账本分项统计与前端徽章）
FEATURE_META: dict[str, tuple[str, str]] = {
    "chapters": ("剧情拆解", "chapters"),
    "story": ("视觉小说", "story"),
    "search_plan": ("智能搜索", "search"),
    "search_rerank": ("智能搜索", "search"),
    "search_lexicon": ("智能搜索", "search"),
    "search_rec": ("推荐词润色", "search_rec"),
    "sub_translate": ("字幕翻译", "sub_translate"),
    "ai_test": ("接口测试", "ai_test"),
}

_LOCAL_HOST_RE = re.compile(
    r"^https?://(localhost|127\.0\.0\.1|0\.0\.0\.0|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|host\.docker\.internal)(:|/|$)",
    re.I,
)

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = False


def is_local_endpoint(base_url: str) -> bool:
    return bool(_LOCAL_HOST_RE.match((base_url or "").strip()))


def _parse_iso_to_cn(ts_iso: str = "") -> datetime:
    if ts_iso:
        try:
            s = ts_iso.strip().replace("Z", "+00:00")
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(_CN_TZ)
        except Exception:
            pass
    return datetime.now(_CN_TZ)


def is_deepseek_offpeak(ts_iso: str = "") -> bool:
    """判断给定时刻是否为 DeepSeek 官方闲时（5折）：
    高峰仅限北京时间周一至周五 09:00-12:00 及 14:00-18:00；其余时段及周末均为闲时。"""
    dt = _parse_iso_to_cn(ts_iso)
    if dt.weekday() >= 5:  # 周六、周日全天闲时
        return True
    h = dt.hour
    if (9 <= h < 12) or (14 <= h < 18):
        return False
    return True


def model_pricing_spec(model: str, base_url: str = "") -> dict[str, Any]:
    """返回完整模型定价规格（含高峰/标准单价、缓存命中折扣比例、是否支持峰谷5折、展示说明）。"""
    if is_local_endpoint(base_url):
        return {
            "price_in": 0.0,
            "price_out": 0.0,
            "cache_ratio": 0.0,
            "supports_offpeak": False,
            "note": "本地/局域网模型（免费）",
        }
    m = (model or "").strip().lower()
    bu = (base_url or "").strip().lower()
    m_tail = m.split("/")[-1] if m else ""
    for keys, pin, pout, c_ratio, offpeak, note in _MODEL_PRICE_CATALOG:
        for kw in keys:
            if kw in m_tail or kw in m:
                # 若走非官方第三方中转（如硅基流动/OpenRouter），峰谷 5 折仅对 DeepSeek 官方直连或未知直连默认启用
                third_party = any(h in bu for h in ("siliconflow", "openrouter", "volces", "dashscope", "together"))
                eff_offpeak = offpeak and not third_party
                return {
                    "price_in": pin,
                    "price_out": pout,
                    "cache_ratio": c_ratio,
                    "supports_offpeak": eff_offpeak,
                    "note": note if eff_offpeak else note.replace("（高峰¥2/¥8，闲时5折）", "参考价").replace("（高峰¥9/¥27，闲时5折）", "参考价"),
                }
    return {
        "price_in": DEFAULT_PRICE_IN_CNY,
        "price_out": DEFAULT_PRICE_OUT_CNY,
        "cache_ratio": DEFAULT_CACHE_HIT_RATIO,
        "supports_offpeak": False,
        "note": "通用云端模型默认人民币参考价",
    }


def suggest_model_pricing(model: str, base_url: str = "") -> tuple[float, float, str]:
    """根据模型名与端点返回真实人民币参考单价 (price_in, price_out, note)。"""
    sp = model_pricing_spec(model, base_url)
    return float(sp["price_in"]), float(sp["price_out"]), str(sp["note"])


def is_legacy_usd_price(pin: float, pout: float, base_url: str = "") -> bool:
    """判断单价是否仍为历史遗留的美元旧默认价（0.14 / 0.28）。"""
    if is_local_endpoint(base_url):
        return False
    return (abs(pin - 0.14) < 0.015 and abs(pout - 0.28) < 0.025) or (
        pin > 0 and pout > 0 and pin <= 0.15 and pout <= 0.30
    )


def is_outdated_v3_deepseek_price(pin: float, pout: float, model: str, base_url: str = "") -> bool:
    """判断是否仍为上一版 V3 旧参考价（2.00 / 3.00），而当前模型已是 DeepSeek V4（高峰 ¥2/¥8、闲时 ¥1/¥4）。"""
    if is_local_endpoint(base_url):
        return False
    m = (model or "").strip().lower()
    if "deepseek" not in m:
        return False
    return abs(pin - 2.0) < 0.05 and abs(pout - 3.0) < 0.05


def ensure_ledger_schema(conn: sqlite3.Connection) -> None:
    """幂等升级 llm_usage_log 表结构（新增 feature / tok_cached / note 列），零数据丢失。"""
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_READY:
            return
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS llm_usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    metadata_id INTEGER NOT NULL DEFAULT 0,
                    provider TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    tok_in INTEGER NOT NULL DEFAULT 0,
                    tok_out INTEGER NOT NULL DEFAULT 0,
                    tok_cached INTEGER NOT NULL DEFAULT 0,
                    cost REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'ok',
                    feature TEXT NOT NULL DEFAULT 'chapters',
                    note TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )"""
            )
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(llm_usage_log)").fetchall()}
            if "tok_cached" not in cols:
                conn.execute("ALTER TABLE llm_usage_log ADD COLUMN tok_cached INTEGER NOT NULL DEFAULT 0")
            if "feature" not in cols:
                conn.execute("ALTER TABLE llm_usage_log ADD COLUMN feature TEXT NOT NULL DEFAULT 'chapters'")
            if "note" not in cols:
                conn.execute("ALTER TABLE llm_usage_log ADD COLUMN note TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_usage_at ON llm_usage_log(created_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_usage_feat ON llm_usage_log(feature, created_at)")
            conn.commit()
            _SCHEMA_READY = True
        except Exception:
            pass


def compute_cost_cny(
    tok_in: int,
    tok_out: int,
    price_in: float,
    price_out: float,
    tok_cached: int = 0,
    *,
    cache_ratio: float = DEFAULT_CACHE_HIT_RATIO,
    supports_offpeak: bool = False,
    ts_iso: str = "",
) -> float:
    """精确人民币计费（支持 DeepSeek V4 峰谷分时 5 折 + 缓存命中极低价折算）。"""
    ti = max(0, int(tok_in or 0))
    to = max(0, int(tok_out or 0))
    tc = max(0, min(ti, int(tok_cached or 0)))
    uncached_in = ti - tc
    mult = 0.5 if (supports_offpeak and is_deepseek_offpeak(ts_iso)) else 1.0
    eff_in = float(price_in) * mult
    eff_out = float(price_out) * mult
    cost = (
        uncached_in * eff_in
        + tc * eff_in * float(cache_ratio)
        + to * eff_out
    ) / 1_000_000.0
    return round(max(0.0, cost), 6)


def migrate_legacy_usd_pricing(conn: sqlite3.Connection) -> bool:
    """一次性迁移旧版美元价（0.14/0.28）及旧版 V3 参考价（2.00/3.00）→ 最新 DeepSeek V4 峰谷人民币价，
    并按每条日志真实发生时间（峰/谷）重算历史账本金额。"""
    ensure_ledger_schema(conn)
    try:
        done = conn.execute(
            "SELECT val FROM ai_settings WHERE key = 'price_cny_migrated_v2'"
        ).fetchone()
        if done and str(done[0]) == "1":
            return False

        cfg = {str(r[0]): str(r[1]) for r in conn.execute("SELECT key, val FROM ai_settings").fetchall()}
        base_url = cfg.get("llm_base_url", "").strip()
        model = cfg.get("llm_model", "deepseek-flash").strip() or "deepseek-flash"
        try:
            cur_in = float(cfg.get("llm_price_in") or 0.0)
            cur_out = float(cfg.get("llm_price_out") or 0.0)
        except ValueError:
            cur_in, cur_out = 0.0, 0.0

        changed = False
        sp = model_pricing_spec(model, base_url)
        new_in, new_out = float(sp["price_in"]), float(sp["price_out"])
        if (
            cur_in <= 0
            or cur_out <= 0
            or is_legacy_usd_price(cur_in, cur_out, base_url)
            or is_outdated_v3_deepseek_price(cur_in, cur_out, model, base_url)
        ):
            conn.execute(
                "INSERT INTO ai_settings(key, val) VALUES('llm_price_in', ?) "
                "ON CONFLICT(key) DO UPDATE SET val=excluded.val",
                (f"{new_in:.2f}",),
            )
            conn.execute(
                "INSERT INTO ai_settings(key, val) VALUES('llm_price_out', ?) "
                "ON CONFLICT(key) DO UPDATE SET val=excluded.val",
                (f"{new_out:.2f}",),
            )
            changed = True

        try:
            profs = conn.execute(
                "SELECT id, base_url, model, price_in, price_out FROM ai_llm_profiles"
            ).fetchall()
            for pr in profs:
                p_in = float(pr["price_in"] or 0.0)
                p_out = float(pr["price_out"] or 0.0)
                pm = str(pr["model"] or "")
                pb = str(pr["base_url"] or "")
                if is_legacy_usd_price(p_in, p_out, pb) or is_outdated_v3_deepseek_price(p_in, p_out, pm, pb):
                    si, so, _ = suggest_model_pricing(pm, pb)
                    conn.execute(
                        "UPDATE ai_llm_profiles SET price_in = ?, price_out = ? WHERE id = ?",
                        (si, so, int(pr["id"])),
                    )
                    changed = True
        except Exception:
            pass

        if changed and new_in > 0 and new_out > 0:
            rows = conn.execute(
                "SELECT id, tok_in, tok_out, tok_cached, created_at FROM llm_usage_log WHERE (tok_in + tok_out) > 0"
            ).fetchall()
            updates: list[tuple[float, int]] = []
            for r in rows:
                real_c = compute_cost_cny(
                    int(r["tok_in"] or 0),
                    int(r["tok_out"] or 0),
                    new_in,
                    new_out,
                    int(r["tok_cached"] or 0),
                    cache_ratio=float(sp["cache_ratio"]),
                    supports_offpeak=bool(sp["supports_offpeak"]),
                    ts_iso=str(r["created_at"] or ""),
                )
                updates.append((real_c, int(r["id"])))
            if updates:
                conn.executemany("UPDATE llm_usage_log SET cost = ? WHERE id = ?", updates)

        conn.execute(
            "INSERT INTO ai_settings(key, val) VALUES('price_cny_migrated_v2', '1') "
            "ON CONFLICT(key) DO UPDATE SET val='1'"
        )
        conn.commit()
        return changed
    except Exception:
        return False


def extract_usage_tokens(
    resp_obj: dict[str, Any] | None,
    prompt_text: str = "",
    completion_text: str = "",
) -> tuple[int, int, int]:
    """从任意 OpenAI 兼容响应体提取 (tok_in, tok_out, tok_cached)；若接口未回 usage 则按字符数兜底估算。"""
    usage = (resp_obj.get("usage") if isinstance(resp_obj, dict) else None) or {}
    if not isinstance(usage, dict):
        usage = {}
    tok_in = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    tok_out = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)

    tok_cached = int(usage.get("prompt_cache_hit_tokens") or 0)
    if tok_cached <= 0:
        ptd = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
        if isinstance(ptd, dict):
            tok_cached = int(ptd.get("cached_tokens") or 0)
    tok_cached = max(0, min(tok_in, tok_cached))

    if tok_in <= 0 and prompt_text:
        tok_in = max(1, int(len(prompt_text) / 1.8))
    if tok_out <= 0 and completion_text:
        tok_out = max(1, int(len(completion_text) / 1.8))
    return tok_in, tok_out, tok_cached


def load_pricing_context(conn: sqlite3.Connection, model_override: str = "") -> dict[str, Any]:
    """读取当前生效的完整人民币定价上下文（单价 + 缓存命中比例 + 峰谷状态）。"""
    try:
        cfg = {str(r[0]): str(r[1]) for r in conn.execute("SELECT key, val FROM ai_settings").fetchall()}
    except Exception:
        cfg = {}
    base_url = cfg.get("llm_base_url", "").strip()
    model = (model_override or cfg.get("llm_model") or "deepseek-flash").strip()
    sp = model_pricing_spec(model, base_url)
    try:
        pin = float(cfg.get("llm_price_in")) if cfg.get("llm_price_in") not in (None, "") else -1.0
    except ValueError:
        pin = -1.0
    try:
        pout = float(cfg.get("llm_price_out")) if cfg.get("llm_price_out") not in (None, "") else -1.0
    except ValueError:
        pout = -1.0
    if pin < 0 or pout < 0 or is_legacy_usd_price(pin, pout, base_url):
        pin, pout = float(sp["price_in"]), float(sp["price_out"])
    offpeak_now = bool(sp["supports_offpeak"]) and is_deepseek_offpeak()
    return {
        "price_in": round(pin, 2),
        "price_out": round(pout, 2),
        "eff_price_in": round(pin * (0.5 if offpeak_now else 1.0), 2),
        "eff_price_out": round(pout * (0.5 if offpeak_now else 1.0), 2),
        "cache_ratio": float(sp["cache_ratio"]),
        "supports_offpeak": bool(sp["supports_offpeak"]),
        "is_offpeak_now": offpeak_now,
        "model": model,
        "note": str(sp["note"]),
    }


def load_pricing_from_conn(conn: sqlite3.Connection, model_override: str = "") -> tuple[float, float]:
    ctx = load_pricing_context(conn, model_override=model_override)
    return float(ctx["eff_price_in"]), float(ctx["eff_price_out"])


def record_llm_usage(
    user_db_fn,
    *,
    metadata_id: int = 0,
    provider: str = "",
    model: str = "",
    tok_in: int = 0,
    tok_out: int = 0,
    tok_cached: int = 0,
    status: str = "ok",
    feature: str = "chapters",
    note: str = "",
    error: str = "",
    now_iso: str = "",
) -> float:
    """全站唯一 LLM 记账写入入口：同步落盘 llm_usage_log，返回本次真实人民币费用。"""
    ts = now_iso or datetime.now(timezone.utc).isoformat(timespec="seconds")
    feat = (feature or "chapters").strip()[:24]
    cost = 0.0
    try:
        with user_db_fn() as conn:
            ensure_ledger_schema(conn)
            ctx = load_pricing_context(conn, model_override=model)
            cost = compute_cost_cny(
                tok_in,
                tok_out,
                ctx["price_in"],
                ctx["price_out"],
                tok_cached,
                cache_ratio=ctx["cache_ratio"],
                supports_offpeak=ctx["supports_offpeak"],
                ts_iso=ts,
            )
            conn.execute(
                "INSERT INTO llm_usage_log"
                "(metadata_id, provider, model, tok_in, tok_out, tok_cached, cost, status, feature, note, error, created_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(metadata_id or 0),
                    str(provider or "")[:40],
                    str(model or "")[:64],
                    int(tok_in or 0),
                    int(tok_out or 0),
                    int(tok_cached or 0),
                    cost,
                    str(status or "ok")[:24],
                    feat,
                    str(note or "")[:80],
                    str(error or "")[:240],
                    ts,
                ),
            )
            conn.commit()
    except Exception:
        pass
    return cost


def recalculate_ledger_costs(user_db_fn) -> tuple[int, float]:
    """按当前生效的人民币单价 + 每条记录发生时刻的峰谷时段重算全账本费用。"""
    updated = 0
    total_cost = 0.0
    try:
        with user_db_fn() as conn:
            ensure_ledger_schema(conn)
            ctx = load_pricing_context(conn)
            rows = conn.execute(
                "SELECT id, tok_in, tok_out, tok_cached, created_at FROM llm_usage_log WHERE (tok_in + tok_out) > 0"
            ).fetchall()
            batch: list[tuple[float, int]] = []
            for r in rows:
                c = compute_cost_cny(
                    int(r["tok_in"] or 0),
                    int(r["tok_out"] or 0),
                    ctx["price_in"],
                    ctx["price_out"],
                    int(r["tok_cached"] or 0),
                    cache_ratio=ctx["cache_ratio"],
                    supports_offpeak=ctx["supports_offpeak"],
                    ts_iso=str(r["created_at"] or ""),
                )
                total_cost += c
                batch.append((c, int(r["id"])))
            if batch:
                conn.executemany("UPDATE llm_usage_log SET cost = ? WHERE id = ?", batch)
                conn.commit()
                updated = len(batch)
    except Exception:
        pass
    return updated, round(total_cost, 4)


def feature_display_group(feature: str) -> tuple[str, str]:
    """返回 (分组 key, 中文名)。"""
    f = (feature or "chapters").strip().lower()
    if f in FEATURE_META:
        lbl, grp = FEATURE_META[f]
        return grp, lbl
    return "other", f or "其他"
