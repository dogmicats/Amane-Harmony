#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Amane 3.0 统一自然语言与多模态检索引擎（经典底座 + 三库宽召回 + 跨库证据档案精排）。

三层架构：
  Stage 0（经典搜索快轨，<80ms，零 AI 干预）：
    - 精确/模糊番号、演员（主名/别名/前缀按片量排）、片商、系列、精确桥段名、纯结构化条件（年龄/身高/罩杯/年份/高分/中字/无码/排除）
    - 100% 守住原有经典搜索的稳定性与准确率，并顺手补齐命中桥段与剧照。
  Stage 1（三库并行宽召回）：
    - 1 次轻量 LLM 意图规划（带 SQLite 缓存，无 LLM 自动降级）：拆出硬过滤 + 宽召回词群 + SigLIP 2 开放词表视觉短语；
    - 库 1（原有元数据）：标题 / 简介 / 标签 / 片商 / 系列 / 演员；
    - 库 2（字幕切分章节）：9,000+ 条章节标题、详情、台词、总梗概与剧情桥段；
    - 库 3（内置 SigLIP 2 剧照）：768d 跨模态直搜（支持同帧多要素交集 + 单要素视觉召回）；
    - 支持跨库拼图（如元数据 GIGA/女英雄 + 章节被迫换装 + 剧照情趣内衣）。
  Stage 2（跨库证据档案 + LLM 语义精排裁决）：
    - 为 Top 28 候选片拼装「元数据 + 最佳章节 + SigLIP 剧照分」三库档案；
    - 1 次 DeepSeek 精排（带缓存，约 1.2s，无 LLM 自动降级为三库 RRF 融合），直接给出精确分级、最佳章节与 8~18 字真实命中依据，剔除假阳性。
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any


def _fmt_mmss(ms: int) -> str:
    sec = max(0, int(ms or 0) // 1000)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _dec_json_list(raw_v: Any) -> list[str]:
    if isinstance(raw_v, list):
        return [str(x).strip() for x in raw_v if str(x).strip()]
    s = str(raw_v or "").strip()
    if not s:
        return []
    if s.startswith("["):
        try:
            arr = json.loads(s)
            if isinstance(arr, list):
                return [str(x).strip() for x in arr if str(x).strip()]
        except Exception:
            pass
    return [x.strip() for x in re.split(r"[,，、/]", s) if x.strip()]


def _get_llm_cfg(V) -> tuple[str, str, str] | None:
    try:
        with V.A.user_db() as uconn:
            cfg = {str(r["key"]): str(r["val"]) for r in uconn.execute("SELECT key, val FROM ai_settings").fetchall()}
        base_url = cfg.get("llm_base_url", "").strip().rstrip("/")
        api_key = cfg.get("llm_api_key", "").strip()
        model = cfg.get("llm_model", "deepseek-chat").strip() or "deepseek-chat"
        if not base_url or not api_key or cfg.get("paused", "0") == "1":
            return None
        return base_url, api_key, model
    except Exception:
        return None


_NO_THINKING_ENDPOINTS: set[str] = set()
_NON_VISUAL_KEYWORDS: tuple[str, ...] = (
    "出轨", "胁迫", "把柄", "背叛", "调教", "凌辱", "屈辱", "羞耻", "被迫", "强迫",
    "反差", "剧情", "人妻", "上司", "继父", "公公", "邻居", "师生", "堕落", "恶堕",
    "战败", "沦陷", "催眠", "时间停止", "NTR", "ntr",
)


def _call_llm_json(base_url: str, api_key: str, model: str, prompt: str,
                   max_tokens: int = 900, timeout: float = 12.0,
                   *, V=None, feature: str = "search_plan", note: str = "",
                   metadata_id: int = 0, system_prompt: str = "") -> dict | None:
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    ep_key = f"{url}|{model}"

    def _log_nl(tok_in: int, tok_out: int, tok_cached: int, status: str, err: str = "") -> None:
        if V is None or getattr(V, "A", None) is None:
            return
        try:
            import core.llm_ledger as _L
            _L.record_llm_usage(
                V.A.user_db,
                metadata_id=metadata_id,
                provider=base_url[:32],
                model=model,
                tok_in=tok_in,
                tok_out=tok_out,
                tok_cached=tok_cached,
                status=status,
                feature=feature,
                note=note[:64],
                error=err[:160],
                now_iso=V.A.now_iso(),
            )
        except Exception:
            pass

    def _do(with_thinking: bool) -> tuple[int, str]:
        msgs: list[dict[str, str]] = []
        if system_prompt:
            msgs.append({"role": "system", "content": system_prompt})
        msgs.append({"role": "user", "content": prompt})
        pl: dict[str, Any] = {
            "model": model,
            "temperature": 0.0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
            "messages": msgs,
        }
        if with_thinking:
            pl["thinking"] = {"type": "disabled"}
        req = urllib.request.Request(
            url,
            data=json.dumps(pl, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "Amane/3.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as he:
            return he.code, he.read().decode("utf-8", "replace")[:300]
        except Exception:
            return 0, ""

    use_thinking = ep_key not in _NO_THINKING_ENDPOINTS
    st, body = _do(use_thinking)
    if use_thinking and st == 400 and ("thinking" in body.lower() or "response_format" in body.lower()):
        _NO_THINKING_ENDPOINTS.add(ep_key)
        st, body = _do(False)
    if st != 200 or not body:
        _log_nl(0, 0, 0, "http_error", f"HTTP {st}")
        return None
    try:
        data = json.loads(body)
        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        content = str(msg.get("content") or msg.get("reasoning_content") or "")
        try:
            import core.llm_ledger as _L
            ti, to, tc = _L.extract_usage_tokens(data, (system_prompt + "\n" + prompt) if system_prompt else prompt, content)
        except Exception:
            usage = data.get("usage") or {}
            ti, to, tc = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), 0
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            _log_nl(ti, to, tc, "parse_error", "no json")
            return None
        obj = json.loads(m.group(0))
        _log_nl(ti, to, tc, "ok")
        return obj if isinstance(obj, dict) else None
    except Exception as exc:
        _log_nl(0, 0, 0, "parse_error", str(exc)[:120])
        return None


def _cache_get(V, key: str) -> dict | None:
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    try:
        with V.A.user_db() as uconn:
            r = uconn.execute("SELECT spec_json FROM search_query_cache WHERE q_hash = ?", (h,)).fetchone()
            if r and r["spec_json"]:
                obj = json.loads(r["spec_json"])
                if isinstance(obj, dict):
                    return obj
    except Exception:
        pass
    return None


def _cache_set(V, key: str, raw_q: str, obj: dict) -> None:
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    try:
        with V.A.user_db() as uconn:
            uconn.execute(
                "INSERT INTO search_query_cache(q_hash, raw_q, spec_json, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(q_hash) DO UPDATE SET spec_json=excluded.spec_json, updated_at=excluded.updated_at",
                (h, raw_q[:120], json.dumps(obj, ensure_ascii=False), V.A.now_iso()),
            )
            uconn.commit()
    except Exception:
        pass


_NICHE_TROPE_LEXICON: list[tuple[str, tuple[str, ...], tuple[str, ...], str]] = [
    (
        "股绳",
        ("走绳子", "走绳", "两腿间", "腿间拉绳", "胯下绳", "跨绳", "骑绳", "股绳", "股縄", "绳渡", "麻绳摩擦"),
        ("股绳", "股縄", "またなわ", "縄渡り", "绳渡", "跨绳", "紧缚", "緊縛", "麻绳", "麻縄", "縄", "拘束", "亀甲縛り", "SM"),
        "Japanese rope bondage shibari hemp rope tied between thighs and waist",
    ),
    (
        "三角木马",
        ("三角木马", "三角木馬", "骑木马", "木马"),
        ("三角木马", "三角木馬", "木马", "木馬", "紧缚", "緊縛", "拘束", "SM"),
        "woman restrained sitting on a wooden triangular horse bondage device",
    ),
    (
        "挠痒",
        ("挠痒", "挠痒痒", "胳肢", "怕痒", "痒刑", "搔痒"),
        ("挠痒", "挠痒痒", "くすぐり", "痒刑", "拘束", "拷问"),
        "woman restrained laughing being tickled on feet and waist",
    ),
    (
        "寸止",
        ("寸止", "吊着不让", "不让高潮", "忍耐高潮", "高潮管理", "憋着不让"),
        ("寸止", "寸止め", "焦らし", "高潮管理", "忍耐", "禁欲", "挑逗"),
        "",
    ),
    (
        "时间停止",
        ("定身", "时间停止", "时间暂停", "时停", "时间静止"),
        ("时间停止", "時間停止", "时停", "定身", "静止", "时间暂停", "タイムストップ"),
        "",
    ),
    (
        "石化人偶",
        ("石化", "变石头", "变成雕塑", "人偶化", "蜡像", "人体家具", "木头人"),
        ("石化", "石像", "人形化", "人偶", "蜡像", "マネキン", "人体家具", "状態変化", "固定"),
        "woman frozen motionless like a mannequin statue or doll",
    ),
    (
        "灵魂互换",
        ("灵魂互换", "互换身体", "交换身体", "附身", "夺舍", "凭依", "身体互换"),
        ("凭依", "憑依", "灵魂互换", "入れ替わり", "身体互换", "TSF", "男女逆転", "乗っ取り"),
        "",
    ),
    (
        "透明人",
        ("隐身", "透明人", "隐形人", "看不见的人"),
        ("透明人", "透明人間", "隐身", "光学迷彩", "透明"),
        "",
    ),
    (
        "催眠洗脑",
        ("催眠", "洗脑", "常识修改", "常识改变", "精神控制", "控制思想"),
        ("催眠", "洗脑", "洗脳", "常识修改", "常識改変", "精神控制", "悪堕ち", "マインドコントロール"),
        "",
    ),
    (
        "滴蜡",
        ("滴蜡", "蜡烛", "蜡油"),
        ("滴蜡", "蝋燭", "蜡烛", "SM", "紧缚", "緊縛", "调教"),
        "melted candle wax dripping on skin in bondage scene",
    ),
    (
        "口球",
        ("口球", "塞嘴", "堵嘴", "咬球"),
        ("口球", "猿轡", "ボールギャグ", "口枷", "拘束", "紧缚", "緊縛"),
        "woman wearing a ball gag restrained with rope",
    ),
    (
        "项圈牵引",
        ("项圈", "狗链", "牵狗", "宠物调教", "拴狗链", "戴项圈"),
        ("项圈", "首輪", "狗链", "宠物", "ペット", "犬", "调教", "SM"),
        "woman wearing a leather collar and leash kneeling",
    ),
    (
        "放置",
        ("放置", "绑着不管", "丢在那里", "晾在一边"),
        ("放置", "放置プレイ", "放置play", "拘束", "紧缚", "羞耻"),
        "",
    ),
    (
        "野外露出",
        ("野外露出", "街边露出", "公共场合露出", "户外露出", "车震露出"),
        ("露出", "野外", "野外露出", "青姦", "公共场合", "羞耻", "屋外"),
        "woman outdoors in public street park or forest exposure scene",
    ),
    (
        "恶堕改造",
        ("恶堕", "黑化堕落", "反派改造", "女战士堕落", "洗脑黑化"),
        ("恶堕", "悪堕ち", "堕落", "黑化", "洗脑", "洗脳", "女战士", "GIGA", "特摄"),
        "female superheroine in battle costume defeated or captured",
    ),
]


def _match_niche_lexicon(raw_q: str) -> list[tuple[str, list[str], str]]:
    """识别口语化癖好/小众玩法描述，返回 [(标准学名, [中日学名与片库原词...], 英文视觉描述)]。"""
    q_low = (raw_q or "").strip().lower()
    if not q_low:
        return []
    hits: list[tuple[str, list[str], str]] = []
    for label, triggers, terms, vis_en in _NICHE_TROPE_LEXICON:
        matched = any(t.lower() in q_low for t in triggers)
        # 特殊组合规则：如「腿」+「绳」+「走」也命中股绳
        if not matched and label == "股绳":
            if ("绳" in q_low or "縄" in q_low) and ("腿" in q_low or "胯" in q_low or "走" in q_low or "跨" in q_low):
                matched = True
        if matched:
            hits.append((label, list(terms), vis_en))
    return hits


def _enrich_plan_with_niche_lexicon(raw_q: str, plan: dict) -> dict:
    """将口语癖好词典还原出的中日学名/片库原词注入规划结果（保留规划层所有结构化字段与反义护栏）。"""
    hits = _match_niche_lexicon(raw_q)
    if not hits:
        return plan
    out = dict(plan)
    reqs = list(out.get("requirements") or [])
    groups = [list(g) for g in (out.get("recall_groups") or [])]
    vqs = [dict(v) for v in (out.get("visual_queries") or [])]
    for label, terms, vis_en in hits:
        if label not in reqs:
            reqs = [label] + [r for r in reqs if r != label]
        merged = False
        for gi, grp in enumerate(groups):
            if any((t in grp) or any(t in w or w in t for w in grp) for t in terms[:5]):
                groups[gi] = list(dict.fromkeys(terms + grp))[:16]
                merged = True
                break
        if not merged:
            groups = [list(dict.fromkeys(terms))[:16]] + groups
        if vis_en and not any(v.get("label") == label for v in vqs):
            vqs = [{"label": label, "en": vis_en, "zh": label}] + vqs
    out["requirements"] = reqs[:3]
    out["recall_groups"] = groups[:3]
    out["visual_queries"] = vqs[:3]
    return out


def _humanize_reason(raw: str) -> str:
    """将推荐理由统一净化为自然口语小助手风格，严格清除任何评分数字、小数及生硬 AI/检索术语。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    # 1. 彻底清除任何小数/分数/评分/相似度表达
    s = re.sub(r"[（(][^）)]*(?:\d+\.\d+|\d+\s*分|评分|得分|分数|相似度|置信度)[^）)]*[）)]", "", s)
    s = re.sub(r"(?:评分|得分|分数|相似度|置信度|匹配度|同帧|视觉)\s*[:：=＝]?\s*\d+(?:\.\d+)?\s*(?:分|%)?", "", s)
    s = re.sub(r"\b\d+\.\d+\b\s*(?:分|%)?", "", s)
    s = re.sub(r"\d+\s*分(?:以上|左右|高分)?", "", s)
    # 2. 替换生硬 AI / 检索机器术语为自然口语
    repls = (
        ("剧照同帧命中", "剧照里正好拍到"),
        ("同帧命中", "剧照里同时拍到"),
        ("多维跨库命中", "剧情和画面都挺对味"),
        ("跨库互补命中", "剧情和画面合起来正好对上"),
        ("跨库命中", "剧情和画面挺贴近"),
        ("剧照命中", "剧照里能看到"),
        ("视觉命中", "剧照里能看到"),
        ("精准命中", "很贴合你要找的"),
        ("直接命中", "正好对上"),
        ("标签匹配", "题材很贴近"),
        ("同帧交集", "同个画面里"),
        ("同帧", "同个画面里"),
        ("跨库", ""),
        ("多维", ""),
        ("召回", ""),
        ("精排", ""),
        ("RRF", ""),
        ("SigLIP", "剧照"),
    )
    for old, new in repls:
        s = s.replace(old, new)
    s = re.sub(r"[，,、;；:：\s]+$", "", re.sub(r"^[，,、;；:：\s]+", "", s))
    s = re.sub(r"\s{2,}", " ", s).strip()
    if len(s) < 3:
        return ""
    return s[:26]


_COMPILATION_RE = re.compile(
    r"(?:合集|总集|总集编|精选集|精选|作品集|拼盘|剪辑版|ベスト|総集編|4時間|8時間|12時間|4小时|8小时|12小时|BEST|Best\s*Selection)",
    re.I,
)


def _resolve_cast_count_mids(V, min_n: int = 0, max_n: int = 0, exclude_comp: bool = True) -> set[int]:
    """通用结构化演员数筛选：从 amane.db 筛出女主演人数满足 [min_n, max_n]（且排除拼盘合集）的影片 ID 集合。"""
    if min_n <= 0 and max_n <= 0:
        return set()
    out: set[int] = set()
    try:
        with V.A.amane_db() as mconn:
            counts_by_mid: dict[int, int] = {}
            try:
                for r in mconn.execute(
                    "SELECT metadata_id, COUNT(DISTINCT actor_id) AS c FROM metadata_actors GROUP BY metadata_id"
                ).fetchall():
                    counts_by_mid[int(r[0])] = int(r[1] or 0)
            except Exception:
                counts_by_mid = {}

            if counts_by_mid:
                cand_ids = [
                    mid for mid, c in counts_by_mid.items()
                    if (min_n <= 0 or c >= min_n) and (max_n <= 0 or (0 < c <= max_n))
                ]
                if not exclude_comp:
                    return set(cand_ids)
                for i in range(0, len(cand_ids), 500):
                    chunk = cand_ids[i:i + 500]
                    ph_c = ",".join("?" for _ in chunk)
                    for r in mconn.execute(f"SELECT id, title FROM metadata WHERE id IN ({ph_c})", chunk).fetchall():
                        if not _COMPILATION_RE.search(str(r["title"] or "")):
                            out.add(int(r["id"]))
            else:
                for r in mconn.execute("SELECT id, title, actors FROM metadata").fetchall():
                    if exclude_comp and _COMPILATION_RE.search(str(r["title"] or "")):
                        continue
                    c = len(_dec_json_list(r["actors"]))
                    if (min_n <= 0 or c >= min_n) and (max_n <= 0 or (0 < c <= max_n)):
                        out.add(int(r["id"]))
    except Exception:
        pass
    return out


def _match_terms_mids(V, terms: list[str], candidate_scope: set[int]) -> set[int]:
    """通用词集快速匹配（用于 Stage 1 正向 boost_terms 加权与负向 anti_terms 降权，仅扫 candidate_scope 内候选片）。"""
    clean_t = [str(t).strip() for t in (terms or []) if isinstance(t, str) and len(str(t).strip()) >= 1][:12]
    if not clean_t or not candidate_scope:
        return set()
    hits: set[int] = set()
    try:
        with V.A.amane_db() as mconn:
            t_or = " OR ".join("name LIKE ?" for _ in clean_t)
            tag_ids = [int(tr[0]) for tr in mconn.execute(
                f"SELECT id FROM tags WHERE {t_or}", [f"%{t}%" for t in clean_t]
            ).fetchall()]
            if tag_ids:
                ph_t = ",".join("?" for _ in tag_ids[:60])
                for mr in mconn.execute(
                    f"SELECT DISTINCT metadata_id FROM metadata_tags WHERE tag_id IN ({ph_t})",
                    tag_ids[:60],
                ).fetchall():
                    mid = int(mr[0])
                    if mid in candidate_scope:
                        hits.add(mid)
            # 顺手检查标题/简介（仅限尚未命中的候选片，分批防超参）
            rem = [m for m in candidate_scope if m not in hits]
            t_lows = [t.lower() for t in clean_t]
            for i in range(0, min(len(rem), 1500), 400):
                chunk = rem[i:i + 400]
                ph_m = ",".join("?" for _ in chunk)
                for r in mconn.execute(f"SELECT id, title, plot FROM metadata WHERE id IN ({ph_m})", chunk).fetchall():
                    hay = f"{r['title'] or ''} {r['plot'] or ''}".lower()
                    if any(tl in hay for tl in t_lows):
                        hits.add(int(r["id"]))
    except Exception:
        pass
    return hits


def _collect_query_aliases(V, raw_q: str) -> dict:
    """增量读取「检索别名」体系（用户自建 search_alias + 出厂 alias.tsv + 写法折叠 name_variant），
    支持整词与自然语言长句内子串命中，零破坏、随时生效。"""
    q_s = str(raw_q or "").strip()
    out: dict[str, Any] = {
        "pairs": [],        # list[tuple[alias_word, kind, target]]
        "actors": [],
        "tags": [],
        "series": [],
        "studios": [],
        "sig": "",
        "prompt_hint": "",
    }
    if len(q_s) < 2:
        return out
    q_low = q_s.lower()
    seen: set[tuple[str, str, str]] = set()

    def _add(al: str, kind: str, target: str) -> None:
        al_c = str(al or "").strip()
        k_c = str(kind or "").strip().lower()
        t_c = str(target or "").strip()
        if not al_c or not t_c:
            return
        tup = (al_c, k_c, t_c)
        if tup in seen or len(out["pairs"]) >= 16:
            return
        seen.add(tup)
        out["pairs"].append(tup)
        if k_c == "actor" and t_c not in out["actors"]:
            out["actors"].append(t_c)
        elif k_c == "tag" and t_c not in out["tags"]:
            out["tags"].append(t_c)
        elif k_c == "series" and t_c not in out["series"]:
            out["series"].append(t_c)
        elif k_c == "studio" and t_c not in out["studios"]:
            out["studios"].append(t_c)

    try:
        # 1) 用户自建 search_alias（高优先级，允许在自然语言长句里做 >=2 字子串命中）
        extra = V.A.extra_aliases() if hasattr(V.A, "extra_aliases") else {}
        if isinstance(extra, dict):
            # 长词优先匹配，避免短词抢跑
            for ak in sorted(extra.keys(), key=lambda s: -len(s)):
                ak_l = str(ak or "").strip().lower()
                if len(ak_l) < 2:
                    continue
                if ak_l == q_low or ak_l in q_low:
                    for kind, target in (extra.get(ak) or []):
                        _add(ak, kind, target)
    except Exception:
        pass

    try:
        # 2) 出厂 alias.tsv（按整句与分词命中，防止单字/短英文误命中）
        tbl = V.A.cjk_tables().alias if hasattr(V.A, "cjk_tables") else {}
        if isinstance(tbl, dict):
            tokens = [q_low] + [
                t.strip().lower()
                for t in re.split(r"[\s,，、。/|+·的在里和与又且被让把]+", q_s)
                if len(t.strip()) >= 2
            ]
            # 补充出厂别名的 >=2 字中文/常见词子串扫描
            for tk in dict.fromkeys(tokens):
                for kind, target in (tbl.get(tk) or []):
                    _add(tk, kind, target)
            for ak in sorted(tbl.keys(), key=lambda s: -len(s)):
                ak_l = str(ak or "").strip().lower()
                if len(ak_l) >= 2 and ak_l in q_low:
                    # 纯英文词要求边界，避免在长英文单词中间误切
                    if ak_l.isascii() and ak_l.isalnum():
                        if not re.search(rf"(?<![a-z0-9]){re.escape(ak_l)}(?![a-z0-9])", q_low):
                            continue
                    for kind, target in (tbl.get(ak) or []):
                        _add(ak, kind, target)
    except Exception:
        pass

    try:
        # 3) 写法折叠表 name_variant（如 女搜查官 → 女捜査官）
        if hasattr(V.A, "variant_pairs"):
            tokens = [q_s] + [
                t.strip()
                for t in re.split(r"[\s,，、。/|+·的在里和与又且被让把]+", q_s)
                if len(t.strip()) >= 2
            ]
            for tk in list(dict.fromkeys(tokens))[:6]:
                for kind, target in (V.A.variant_pairs(tk, limit=6) or []):
                    if target.lower() != tk.lower():
                        _add(tk, kind, target)
    except Exception:
        pass

    if out["pairs"]:
        sig_raw = "|".join(f"{a}>{k}:{t}" for a, k, t in out["pairs"][:12])
        out["sig"] = hashlib.sha256(sig_raw.encode("utf-8")).hexdigest()[:10]
        kind_cn = {"actor": "演员", "tag": "标签", "series": "系列", "studio": "片商"}
        parts = [f"「{a}」→{kind_cn.get(k, k)}「{t}」" for a, k, t in out["pairs"][:8]]
        out["prompt_hint"] = "、".join(parts)
    return out


def _enrich_plan_with_aliases(plan: dict, alias_info: dict) -> dict:
    """将命中的用户/系统检索别名增量并入 recall_groups 与 boost_terms，绝不覆盖原有规划。"""
    pairs = alias_info.get("pairs") or []
    if not pairs:
        return plan
    out = dict(plan)
    groups = [list(g) for g in (out.get("recall_groups") or [])]
    boosts = list(out.get("boost_terms") or [])
    for al_word, kind, target in pairs:
        if kind == "actor":
            # 演员别名单独走结构化演员筛选/召回，不污染题材词群
            continue
        if target not in boosts and len(boosts) < 16:
            boosts.append(target)
        merged = False
        al_l = al_word.lower()
        t_l = target.lower()
        for gi, grp in enumerate(groups):
            if any(al_l in w.lower() or w.lower() in al_l or t_l == w.lower() for w in grp):
                if target not in grp:
                    groups[gi] = [target] + grp
                groups[gi] = list(dict.fromkeys(groups[gi]))[:16]
                merged = True
                break
        if not merged:
            if len(groups) < 3:
                groups.append(list(dict.fromkeys([target, al_word])))
            else:
                groups[0] = list(dict.fromkeys([target] + groups[0]))[:16]
    out["recall_groups"] = groups[:3]
    out["boost_terms"] = boosts[:16]
    return out


def _alias_direct_recall(V, alias_info: dict, hard_set: set[int] | None, excluded_set: set[int] | None) -> list[tuple[int, str]]:
    """对命中的检索别名目标（标签/系列/片商/演员）做一次极速精确直连召回，增量并入 Stage 1 RRF。"""
    pairs = alias_info.get("pairs") or []
    if not pairs:
        return []
    hits: list[tuple[int, str]] = []
    seen_m: set[int] = set()
    try:
        with V.A.amane_db() as mconn:
            for al_word, kind, target in pairs[:10]:
                rows = []
                if kind == "tag":
                    rows = mconn.execute(
                        "SELECT DISTINCT mt.metadata_id FROM metadata_tags mt "
                        "JOIN tags t ON t.id = mt.tag_id WHERE t.name = ? ORDER BY mt.metadata_id DESC LIMIT 60",
                        (target,),
                    ).fetchall()
                elif kind == "series":
                    rows = mconn.execute(
                        "SELECT id FROM metadata WHERE series = ? ORDER BY id DESC LIMIT 60",
                        (target,),
                    ).fetchall()
                elif kind == "studio":
                    rows = mconn.execute(
                        "SELECT id FROM metadata WHERE studio = ? ORDER BY id DESC LIMIT 60",
                        (target,),
                    ).fetchall()
                elif kind == "actor":
                    rows = mconn.execute(
                        "SELECT id FROM metadata WHERE actors LIKE ? ORDER BY id DESC LIMIT 60",
                        (f"%{target}%",),
                    ).fetchall()
                for r in rows:
                    mid = int(r[0])
                    if hard_set is not None and mid not in hard_set:
                        continue
                    if excluded_set and mid in excluded_set:
                        continue
                    if mid not in seen_m:
                        seen_m.add(mid)
                        hits.append((mid, f"{al_word}→{target}"))
    except Exception:
        pass
    return hits


def _llm_plan_query(V, raw_q: str, alias_info: dict | None = None) -> dict | None:
    """阶段 1a：原子探针 + 通用反义护栏规划器（永久缓存 v8plan，含用户别名签名防脏缓存）。
    核心原则：规划层**绝不改写原句语义**，只做两件事：
      1) 拆出互不串味的「原子概念词群」（附中日学名与片库原词）用于宽召回；
      2) 提炼「忠实原意 + 最易搜反的误解 wrong_interpretation + 正向关系词 boost_terms + 反向错配词 anti_terms + 通用结构条件」，
         从架构上防止主被动颠倒、定语/人数归属错位、转折语义丢失等一切拆词曲解！
    """
    q_clean = raw_q.strip()
    if len(q_clean) < 2:
        return None
    al_sig = str((alias_info or {}).get("sig") or "")
    al_hint = str((alias_info or {}).get("prompt_hint") or "")
    ckey = f"v11plan:{q_clean.lower()}" + (f":al={al_sig}" if al_sig else "")
    cached = _cache_get(V, ckey)
    if cached is not None:
        return cached
    cfg = _get_llm_cfg(V)
    if not cfg:
        return None
    alias_block = f"\n【用户检索别名映射（必须视为等价目标词优先纳入 recall_groups）】：{al_hint}" if al_hint else ""
    sys_prompt = (
        "你在为私人中文/日文影片库做「原子检索规划」。\n"
        "影库拥有三大信息源：① 元数据（中/日文片名、简介、片商、系列、中/日文标签、主演女演员列表）② 字幕拆解出的中文剧情章节与台词 ③ SigLIP 2 剧照向量。\n"
        "【架构红线 — 严禁把原句改写成会丢失语法关系的新词】：\n"
        "1. `recall_groups` 只放**纯原子概念**（身份/动作/场景/道具各自独立成组），**严禁把A成分的修饰语嫁接到B成分上造新词**！\n"
        "   - 例如把「多个A一起被B」拆成「多人B」，或把「A主动B」拆成「被B」，都是严重曲解！\n"
        "2. 必须主动思考「如果按词袋直接搜，最容易把原句搜反/搜偏成什么错误结果？」写入 `wrong_interpretation`，并给出：\n"
        "   - `boost_terms`：能证明关系/主被动/人数/情感方向正确的强特征词（如 共演/W/2人/姉妹，或 痴女/M男/女王様/逆調教，或 反转/先冷后热）；\n"
        "   - `anti_terms`：命中后极大概率属于「搜反/错配」的负向词（绝不填用户自己要的词！例如搜「女上司调教男下属」时填 [凌辱,強姦,レイプ]；搜「多个女角色一起被调教」时填 [輪姦,3P,多男]）；\n"
        "   - `min_actresses` / `max_actresses`：仅当原句明确要求多名女角色共演（如多个女XX/双女主/姐妹一起）填 `min_actresses=2`；明确要求单女主独角戏填 `max_actresses=1`；否则填 0；\n"
        "   - `must_have_plot`：当原句包含人物关系反转、心理拉扯、因果或前后变化时填 true。\n"
        "3. 【癖好/题材学名还原】：若用户用口语或画面动作描述小众玩法，必须先还原出中日片库（DMM/FANZA/JavDB）的正式学名、广泛俗名与日文汉字/假名原词放进 `recall_groups` 最前面！\n"
        "请严格输出 JSON：\n"
        "{\n"
        '  "intent_summary": "一句话忠实复述原句完整语义（保留主被动、人数归属与转折）",\n'
        '  "wrong_interpretation": "最容易把原句搜反/搜偏的错误理解（无歧义可留空）",\n'
        '  "requirements": ["2-6字忠实原句的核心原子要素，严禁歪曲原意造词，最多3条"],\n'
        '  "recall_groups": [\n'
        '    ["原子概念1的6-14个词：中文学名/俗名/日文汉字/假名原词/近义词"],\n'
        '    ["原子概念2的6-14个词..."]\n'
        '  ],\n'
        '  "boost_terms": ["能证明语法关系/人数/主被动正确的2-8个中/日特征词"],\n'
        '  "anti_terms": ["能识别搜反/主客颠倒的0-6个负向词"],\n'
        '  "min_actresses": 0,\n'
        '  "max_actresses": 0,\n'
        '  "must_have_plot": false,\n'
        '  "visual_queries": [\n'
        '    {"label": "2-6字视觉要素", "en": "vivid English visual photo description for SigLIP 2", "zh": "直观中文画面描述"}\n'
        '  ],\n'
        '  "exclude_terms": ["仅用户明确说不要/排除的词"],\n'
        '  "follow_ups": [\n'
        '    "第1句(极近·细化)：6-12字，紧扣原句补一个精准切入点",\n'
        '    "第2句(近邻·换景)：6-12字，保留核心元素换个新场景或身份",\n'
        '    "第3句(中距·反差)：6-12字，把主被动或人物关系做一次反转",\n'
        '    "第4句(远距·延伸)：6-12字，跳出原词延伸到相近癖好或情绪张力",\n'
        '    "第5句(脑洞·跨界)：6-12字，保留底层爽点大胆跨界一个新鲜题材"\n'
        '  ]\n'
        "}\n"
        "注意：`follow_ups` 必须恰好 5 条简短利落的中文搜索短句（每条严格 6-13 字，像人随手敲进搜索框，绝不写长定语或「完整剧情片/高分代表作」等凑字数尾巴！），从第 1 句到第 5 句明显逐级发散，严禁雷同、绝不写加号标签！"
    )
    prompt = f"用户原句：「{q_clean}」{alias_block}"
    obj = _call_llm_json(cfg[0], cfg[1], cfg[2], prompt, max_tokens=1050, timeout=9.5, V=V, feature="search_plan", note=raw_q[:40], system_prompt=sys_prompt)
    if not obj:
        return None

    def _clean_terms(arr, cap: int = 14) -> list[str]:
        if not isinstance(arr, list):
            return []
        ws = [str(w).strip()[:18] for w in arr if isinstance(w, str) and 1 <= len(str(w).strip()) <= 18]
        ws = [w for w in ws if len(w) >= 2 or w in ("縄", "鞭", "绳", "W")]
        return list(dict.fromkeys(ws))[:cap]

    try:
        min_act = int(obj.get("min_actresses") or 0)
    except Exception:
        min_act = 0
    try:
        max_act = int(obj.get("max_actresses") or 0)
    except Exception:
        max_act = 0
    intent_s = str(obj.get("intent_summary") or "").strip()[:120]
    wrong_s = str(obj.get("wrong_interpretation") or "").strip()[:120]
    must_plot = bool(obj.get("must_have_plot"))
    reqs = [re.sub(r"[（(][^）)]*[）)]", "", str(x)).strip()[:10] for x in (obj.get("requirements") or []) if isinstance(x, str) and str(x).strip()]
    reqs = [r for r in reqs if r][:3]
    groups: list[list[str]] = []
    for grp in (obj.get("recall_groups") or [])[:3]:
        ws = _clean_terms(grp, cap=14)
        if ws:
            groups.append(ws)
    boost_terms = _clean_terms(obj.get("boost_terms"), cap=10)
    anti_terms = _clean_terms(obj.get("anti_terms"), cap=8)
    # 防护：绝不把用户原句里自己明确出现的词当成 anti_terms
    q_low = q_clean.lower()
    anti_terms = [a for a in anti_terms if a.lower() not in q_low]

    vqs: list[dict] = []
    for vq in (obj.get("visual_queries") or [])[:3]:
        if not isinstance(vq, dict):
            continue
        lbl = str(vq.get("label") or "").strip()[:12]
        en = str(vq.get("en") or "").strip()[:120]
        zh = str(vq.get("zh") or "").strip()[:60]
        if lbl and (en or zh):
            vqs.append({"label": lbl, "en": en, "zh": zh or lbl})
    exs = _clean_terms(obj.get("exclude_terms"), cap=4)
    fups_raw = obj.get("follow_ups") if isinstance(obj.get("follow_ups"), list) else []
    fups: list[str] = []
    for fu in fups_raw:
        if not isinstance(fu, str):
            continue
        s_fu = re.sub(r"^[+＋\-\d.、\s]+", "", fu.strip()).strip("。！？!? ")
        s_fu = re.sub(r"^第\s*[1-5一二三四五]\s*句\s*[（(][^）)]*[）)]\s*[:：]?\s*", "", s_fu).strip()
        if 5 <= len(s_fu) <= 16 and s_fu.lower() != q_low and s_fu not in fups:
            fups.append(s_fu)
        if len(fups) >= 5:
            break
    plan = {
        "intent_summary": intent_s,
        "wrong_interpretation": wrong_s,
        "requirements": reqs,
        "recall_groups": groups,
        "boost_terms": boost_terms,
        "anti_terms": anti_terms,
        "min_actresses": 2 if min_act >= 2 else 0,
        "max_actresses": 1 if max_act == 1 else 0,
        "must_have_plot": must_plot,
        "visual_queries": vqs,
        "exclude_terms": exs,
        "follow_ups": fups,
    }
    _cache_set(V, ckey, q_clean, plan)
    return plan


def _fallback_plan(V, raw_q: str, parsed: dict) -> dict:
    """无 LLM / 离线降级规划器：从已解析概念与自由分词构建宽召回词群与视觉查询。"""
    reqs: list[str] = []
    groups: list[list[str]] = []
    vqs: list[dict] = []
    for label, triggers, expansions in V._NSFW_SYNONYM_GROUPS:
        if label in (parsed.get("concepts") or []):
            reqs.append(label)
            groups.append(list(dict.fromkeys([label] + list(triggers) + list(expansions)))[:10])
            vp = V._VISUAL_CLAUSE_PROMPTS.get(label)
            if vp:
                vqs.append({"label": label, "en": vp[0], "zh": vp[-1]})
    for pt in (parsed.get("plot_tags") or []):
        reqs.append(pt)
        groups.append([pt])
    for ft in (parsed.get("free_terms") or []):
        parts = [p.strip() for p in re.split(r"[，,、\s又和与且的在里被]+", ft) if len(p.strip()) >= 2]
        if not parts and len(ft.strip()) >= 2:
            parts = [ft.strip()]
        for p in parts[:3]:
            if p not in reqs:
                reqs.append(p)
                groups.append([p])
                vqs.append({"label": p[:10], "en": f"a photo of {p}", "zh": p})
    if not groups and raw_q.strip():
        q_s = raw_q.strip()
        reqs.append(q_s[:16])
        groups.append([q_s])
        vqs.append({"label": q_s[:10], "en": f"a photo of {q_s}", "zh": q_s})
    return {
        "requirements": reqs[:4],
        "recall_groups": groups[:3],
        "visual_queries": vqs[:3],
        "exclude_terms": [],
    }


def _lookup_classic_entities(V, raw_q: str, parsed: dict, extra_terms: list[str]) -> list[dict]:
    """经典实体直达卡（演员按片量排、片商、系列、高频 #桥段、匹配画廊）——绝不乱聚无关项。"""
    ents: list[dict] = []
    seen: set[str] = set()
    q_s = raw_q.strip()
    q_low = q_s.lower()

    # 1. 演员头像卡（已按主名优先 + 片量降序排好）
    for ao in (parsed.get("actor_objs") or [])[:6]:
        ek = f"actor:{ao['id']}"
        if ek not in seen:
            seen.add(ek)
            ents.append({
                "kind": "actor",
                "id": int(ao["id"]),
                "name": str(ao["name"]),
                "cover": str(ao.get("avatar") or ""),
                "subtitle": f"{int(ao.get('count') or 0)} 部",
            })

    # 2. 片商 / 系列直达卡（仅当单短词直接命中片商或系列时，守住经典搜索体验）
    if 2 <= len(q_s) <= 18 and not re.search(r"[，,。？?!！\s]", q_s):
        try:
            with V.A.amane_db() as mconn:
                srow = mconn.execute(
                    "SELECT studio, COUNT(*) AS c FROM metadata WHERE studio != '' AND LOWER(studio) = ? GROUP BY studio LIMIT 1",
                    (q_low,),
                ).fetchone()
                if srow and int(srow["c"] or 0) > 0:
                    snm = str(srow["studio"])
                    ents.append({"kind": "studio", "id": 0, "name": snm, "cover": "", "subtitle": f"片商 · {int(srow['c'])} 部"})
                ser_row = mconn.execute(
                    "SELECT series, COUNT(*) AS c FROM metadata WHERE series != '' AND LOWER(series) = ? GROUP BY series LIMIT 1",
                    (q_low,),
                ).fetchone()
                if ser_row and int(ser_row["c"] or 0) > 0:
                    ser_nm = str(ser_row["series"])
                    ents.append({"kind": "series", "id": 0, "name": ser_nm, "cover": "", "subtitle": f"系列 · {int(ser_row['c'])} 部"})
        except Exception:
            pass

    # 3. 高频 #桥段 直达卡（仅当用户查询直接命中真实桥段名，count >= 3）
    trope_cands = list(dict.fromkeys(
        list(parsed.get("plot_tags") or [])
        + ([q_s] if 2 <= len(q_s) <= 8 else [])
        + [t for t in extra_terms if 2 <= len(t) <= 8]
    ))[:6]
    if trope_cands and not (parsed.get("actor_objs") and parsed.get("pure_structured")):
        try:
            conds = ["name = ?" for _ in trope_cands]
            params = list(trope_cands)
            for t in trope_cands[:3]:
                if len(t) >= 2:
                    conds.append("name LIKE ?")
                    params.append(f"%{t}%")
            ph_ex = ",".join("?" for _ in trope_cands)
            with V.A.user_db() as uconn:
                for pr in uconn.execute(
                    f"SELECT id, name, count FROM plot_tags WHERE count >= 3 AND ({' OR '.join(conds)}) "
                    f"ORDER BY CASE WHEN name IN ({ph_ex}) THEN 0 ELSE 1 END, count DESC LIMIT 3",
                    params + trope_cands,
                ).fetchall():
                    ek = f"trope:{pr['id']}"
                    if ek not in seen:
                        seen.add(ek)
                        ents.append({
                            "kind": "trope",
                            "id": int(pr["id"]),
                            "name": str(pr["name"]),
                            "cover": "",
                            "subtitle": f"{int(pr['count'] or 0)} 部",
                        })
        except Exception:
            pass

    # 4. 匹配画廊（最多 2 张）
    try:
        vis_cached = (V._VC_LIST_CACHE.get("vis") or (0, []))[1]
        if vis_cached and not parsed.get("pure_structured"):
            vc_added = 0
            for vc in vis_cached:
                vname = str(vc.get("name") or "")
                if not vname or not vc.get("cover"):
                    continue
                if vname.lower() in q_low or q_low in vname.lower():
                    ek = f"gallery:{vc['id']}"
                    if ek not in seen:
                        seen.add(ek)
                        ents.append({
                            "kind": "gallery",
                            "id": int(vc["id"]),
                            "name": vname,
                            "cover": str(vc.get("cover") or ""),
                            "subtitle": "画廊",
                        })
                        vc_added += 1
                        if vc_added >= 2:
                            break
    except Exception:
        pass
    return ents[:8]


def _build_movie_card(V, mid: int, r: dict, match_tier: str, match_reasons: list[str],
                      matched_ch: dict | None, ev_img: str = "", ev_ms: int = 0, ev_lbl: str = "") -> dict:
    acts = _dec_json_list(r.get("actors"))
    item: dict[str, Any] = {
        "id": mid,
        "number": str(r.get("number") or ""),
        "title": str(r.get("title") or ""),
        "plot": "",
        "actors": acts[:8],
        "tags": [],
        "studio": str(r.get("studio") or ""),
        "series": str(r.get("series") or ""),
        "release": str(r.get("release") or ""),
        "runtime": int(r.get("runtime") or 0),
        "content_type": "",
        "score": V._parse_score(str(r.get("scores") or "")),
        "poster": V.A.public_image(V._first_img(str(r.get("poster_urls") or ""))),
        "fanart": V.A.public_image(V._first_img(str(r.get("thumb_urls") or ""))),
        "evidence_img": ev_img,
        "evidence_ms": ev_ms,
        "evidence_label": ev_lbl,
        "updated_at": str(r.get("updated_at") or ""),
        "position": 0,
        "duration": 0,
        "marks": [],
        "match_tier": match_tier,
        "match_reasons": [str(x) for x in match_reasons if str(x).strip()][:2],
    }
    if matched_ch:
        item["matched_chapter"] = matched_ch
    return item


def _build_suggestions(
    V,
    raw_q: str,
    parsed: dict,
    exclude_obj: dict,
    cand_mids: list[int],
    plan_follow_ups: list[str] | None = None,
) -> list[dict]:
    """底部「继续探索」：从第 1 句到第 5 句由近及远渐进发散的 5 条完整中文联想句子。"""
    out: list[dict] = []
    seen: set[str] = set()
    q_s = raw_q.strip()
    q_low = q_s.lower()

    def _push_sentence(sent: str, kind: str = "sentence", item_id: int = 0) -> None:
        s = re.sub(r"^[+＋\-\d.、\s]+", "", str(sent or "").strip()).strip("。！？!? ")
        s = re.sub(r"^第\s*[1-5一二三四五]\s*句\s*[（(][^）)]*[）)]\s*[:：]?\s*", "", s).strip()
        if not s or len(s) < 5 or len(s) > 18 or s.lower() == q_low or s in seen or len(out) >= 5:
            return
        seen.add(s)
        out.append({
            "kind": kind,
            "id": item_id,
            "label": s,
            "query": s,
            "subtitle": "",
        })

    # 1) 优先采用 Stage 1 LLM 按 1→5 渐进发散阶梯生成的完整联想句
    for fu in (plan_follow_ups or []):
        _push_sentence(fu, kind="llm")

    # 2) 不足 5 条时（如快速路径/缓存），结合命中片库的真实共现桥段、共现演员与片商按 1→5 渐进发散补齐
    if len(out) < 5:
        top_tags: list[tuple[int, str]] = []
        co_actors: list[str] = []
        co_studios: list[str] = []
        actors = [str(a).strip() for a in (parsed.get("actors") or []) if str(a).strip()]
        if cand_mids:
            pool = cand_mids[:60]
            ph = ",".join("?" for _ in pool)
            try:
                with V.A.user_db() as uconn:
                    for pr in uconn.execute(
                        f"SELECT pt.id, pt.name, COUNT(DISTINCT mpt.metadata_id) AS hit_c "
                        f"FROM media_plot_tags mpt JOIN plot_tags pt ON pt.id = mpt.tag_id "
                        f"WHERE mpt.metadata_id IN ({ph}) AND pt.count >= 2 "
                        f"GROUP BY pt.id ORDER BY hit_c DESC, pt.count DESC LIMIT 6",
                        pool,
                    ).fetchall():
                        nm = str(pr["name"] or "").strip()
                        if nm and nm not in q_s:
                            top_tags.append((int(pr["id"]), nm))
            except Exception:
                pass
            try:
                with V.A.amane_db() as mconn:
                    ac_cnt: dict[str, int] = {}
                    st_cnt: dict[str, int] = {}
                    for mr in mconn.execute(f"SELECT actors, studio FROM metadata WHERE id IN ({ph})", pool).fetchall():
                        st_v = str(mr["studio"] or "").strip()
                        if st_v and st_v not in q_s:
                            st_cnt[st_v] = st_cnt.get(st_v, 0) + 1
                        for a_nm in _dec_json_list(mr["actors"]):
                            if a_nm and a_nm not in actors and a_nm not in q_s:
                                ac_cnt[a_nm] = ac_cnt.get(a_nm, 0) + 1
                    co_actors = [k for k, _ in sorted(ac_cnt.items(), key=lambda kv: -kv[1])[:3]]
                    co_studios = [k for k, _ in sorted(st_cnt.items(), key=lambda kv: -kv[1])[:2]]
            except Exception:
                pass

        tag1 = top_tags[0][1] if len(top_tags) >= 1 else ""
        tag2 = top_tags[1][1] if len(top_tags) >= 2 else ""
        tag3 = top_tags[2][1] if len(top_tags) >= 3 else ""
        act1 = co_actors[0] if len(co_actors) >= 1 else ""
        act2 = co_actors[1] if len(co_actors) >= 2 else ""
        stu1 = co_studios[0] if len(co_studios) >= 1 else ""

        if actors and len(q_s) <= 12:
            act = actors[0]
            ladder = [
                f"{act} 中文字幕高分",
                f"{act} {tag1}剧情" if tag1 else f"{act} 职场反差",
                f"{act}和{act1}共演" if act1 else f"{act} 高冷到沦陷",
                f"{tag2}心理拉扯" if tag2 else (f"{stu1}细腻剧情片" if stu1 else "温泉出差同住一室"),
                f"{act2}同款氛围作品" if act2 else "表面清纯私下反差",
            ]
        else:
            q_short = q_s[:10]
            ladder = [
                f"{q_short} 中文字幕",
                f"{q_short} {tag1}" if tag1 else f"{q_short} 职场出差",
                f"{act1}同类氛围片" if act1 else "主被动关系反转剧情",
                f"{tag2 or tag1} 强剧情张力" if (tag2 or tag1) else (f"{stu1}高口碑剧情" if stu1 else "把柄胁迫暗中屈服"),
                f"{tag3} 深夜反差" if tag3 else "表面正经私下失控",
            ]
        for s in ladder:
            _push_sentence(s, kind="diverge")
            if len(out) >= 5:
                break
    return out[:5]


def _refine_visual_queries(V, visual_queries: list[dict], parsed: dict) -> list[dict]:
    """用人工精调高分离度词表 _VISUAL_CLAUSE_PROMPTS 优先锚定视觉查询，并剔除抽象剧情词防止稀释同帧交集。"""
    curated = getattr(V, "_VISUAL_CLAUSE_PROMPTS", {}) or {}
    syn_groups = getattr(V, "_NSFW_SYNONYM_GROUPS", ()) or ()
    # 建 trigger -> curated_label 映射
    trig_to_label: dict[str, str] = {}
    for lbl, triggers, _exps in syn_groups:
        if lbl in curated:
            trig_to_label[lbl.lower()] = lbl
            for tg in triggers:
                if tg:
                    trig_to_label[str(tg).lower()] = lbl

    refined: list[dict] = []
    seen_lbl: set[str] = set()
    for vq in (visual_queries or [])[:3]:
        lbl = str(vq.get("label") or "").strip()
        if not lbl:
            continue
        # 跳过纯剧情/关系类非视觉抽象词，避免拖垮 SigLIP 同帧交集
        if any(nw in lbl for nw in _NON_VISUAL_KEYWORDS) and lbl.lower() not in trig_to_label:
            continue
        matched_cur = None
        low = lbl.lower()
        if low in trig_to_label:
            matched_cur = trig_to_label[low]
        else:
            for tk, clbl in trig_to_label.items():
                if len(tk) >= 2 and (tk in low or low in tk):
                    matched_cur = clbl
                    break
        if matched_cur and matched_cur in curated:
            if matched_cur in seen_lbl:
                continue
            seen_lbl.add(matched_cur)
            prompts = list(curated[matched_cur])
            refined.append({
                "label": lbl,
                "prompts": prompts[:3],
                "en": prompts[0] if prompts else str(vq.get("en") or ""),
                "zh": prompts[-1] if prompts else str(vq.get("zh") or lbl),
            })
        else:
            if lbl in seen_lbl:
                continue
            seen_lbl.add(lbl)
            en = str(vq.get("en") or "").strip()
            zh = str(vq.get("zh") or lbl).strip()
            ps = list(dict.fromkeys([x for x in (en, zh) if x]))
            if ps:
                refined.append({"label": lbl, "prompts": ps[:2], "en": en, "zh": zh})
    return refined[:3]


def _siglip_wide_recall(V, visual_queries: list[dict], hard_set: set[int] | None,
                        excluded_set: set[int] | None) -> tuple[list[dict], dict[int, float], dict[int, dict[str, float]], dict[int, dict]]:
    """库 3：内置 SigLIP 2 跨模态宽召回（严格高置信度 + 分布 Z-score 门禁 + 瓶颈加权同帧交集）。"""
    if not visual_queries or not V._siglip_active():
        return [], {}, {}, {}
    keys, mids, urls, mat = V._get_sem_matrix()
    if mat is None or len(keys) == 0:
        return [], {}, {}, {}
    try:
        import numpy as np
        flat_prompts: list[str] = []
        slices: list[tuple[str, int, int]] = []
        for vq in visual_queries[:3]:
            lbl = str(vq.get("label") or "").strip()
            raw_ps = vq.get("prompts") if isinstance(vq.get("prompts"), list) else [vq.get("en"), vq.get("zh")]
            ps = list(dict.fromkeys([str(x).strip() for x in raw_ps if str(x or "").strip()]))[:3]
            if not lbl or not ps:
                continue
            a = len(flat_prompts)
            flat_prompts.extend(ps)
            slices.append((lbl, a, len(flat_prompts)))
        if not slices:
            return [], {}, {}, {}

        q_embs = V._SIGLIP.encode_texts(flat_prompts)
        if q_embs is None:
            return [], {}, {}, {}

        sim_all = mat @ q_embs.T  # [N_stills, N_prompts]
        scope_mask = np.ones(len(mids), dtype=bool)
        if hard_set is not None:
            scope_mask &= np.array([m in hard_set for m in mids], dtype=bool)
        if excluded_set:
            scope_mask &= np.array([m not in excluded_set for m in mids], dtype=bool)
        if not np.any(scope_mask):
            return [], {}, {}, {}

        clause_scores: list[tuple[str, Any, float]] = []
        per_mid_clauses: dict[int, dict[str, float]] = {}
        best_frame_by_mid: dict[int, dict] = {}
        frame_hits: list[dict] = []

        for lbl, a, b in slices:
            cs = sim_all[:, a:b].max(axis=1)
            # 严格动态底噪门禁：既要求绝对余弦 >= 0.100，又要求高于本词全库均值 + 1.55σ，杜绝局部蹭分
            scoped_vals = cs[scope_mask]
            mu = float(np.mean(scoped_vals)) if scoped_vals.size > 0 else 0.05
            sd = float(np.std(scoped_vals)) if scoped_vals.size > 0 else 0.02
            dyn_th = max(0.100, min(0.155, mu + 1.55 * sd))
            clause_scores.append((lbl, cs, dyn_th))
            valid_i = np.where(scope_mask & (cs >= dyn_th))[0]
            if valid_i.size > 0:
                top_i = valid_i[np.argsort(-cs[valid_i])[:160]]
                for ii in top_i:
                    mid = int(mids[int(ii)])
                    sc = float(cs[int(ii)])
                    d = per_mid_clauses.setdefault(mid, {})
                    if sc > d.get(lbl, 0.0):
                        d[lbl] = round(sc, 4)
                    if mid not in best_frame_by_mid or sc > float(best_frame_by_mid[mid]["score"]):
                        best_frame_by_mid[mid] = {
                            "still_key": keys[int(ii)],
                            "url": urls[int(ii)],
                            "metadata_id": mid,
                            "score": round(sc, 4),
                            "match_reason": lbl,
                            "semantic": True,
                            "same_frame": False,
                        }

        # 严格同帧交集（AND 门禁）：
        #  - 单视觉词：必须 >= max(0.095, mu + 1.50*sd)；
        #  - 多视觉词（2~3 个）：**每一个视觉词都必须同时跨过该词的 dyn_th (>= 0.090 且 >= mu + 1.35σ)**，
        #    并用「0.60 * min_clause + 0.40 * geo_mean」打分，彻底封杀「单强 + 单噪」假同帧！
        same_frame_movie: dict[int, float] = {}
        if len(clause_scores) == 1:
            lbl0, cs0, th0 = clause_scores[0]
            s_th = max(0.108, th0 + 0.008)
            cand_i = np.where(scope_mask & (cs0 >= s_th))[0]
            order = cand_i[np.argsort(-cs0[cand_i])[:120]]
            combined = cs0
            reason_all = lbl0
        else:
            pass_mask = scope_mask.copy()
            for _, cs_c, th_c in clause_scores:
                pass_mask &= (cs_c >= th_c)
            cand_i = np.where(pass_mask)[0]
            stacked = np.stack([cs_c for _, cs_c, _ in clause_scores], axis=0)
            min_s = np.min(stacked, axis=0)
            clipped = np.maximum(stacked, 1e-6)
            geo_s = np.power(np.prod(clipped, axis=0), 1.0 / len(clause_scores))
            combined = 0.60 * min_s + 0.40 * geo_s
            order = cand_i[np.argsort(-combined[cand_i])[:120]]
            reason_all = " + ".join(lbl for lbl, _, _ in clause_scores[:3])

        seen_u: set[str] = set()
        per_mid_cnt: dict[int, int] = {}
        is_multi = len(clause_scores) >= 2
        for ii in order:
            mid = int(mids[int(ii)])
            sc = float(combined[int(ii)])
            if sc > same_frame_movie.get(mid, 0.0):
                same_frame_movie[mid] = round(sc, 4)
            u = urls[int(ii)]
            fr_obj = {
                "still_key": keys[int(ii)],
                "url": u,
                "metadata_id": mid,
                "score": round(sc, 4),
                "match_reason": reason_all,
                "semantic": True,
                "same_frame": is_multi,
            }
            prev_bf = best_frame_by_mid.get(mid)
            if prev_bf is None:
                best_frame_by_mid[mid] = fr_obj
            elif is_multi and not prev_bf.get("same_frame"):
                best_frame_by_mid[mid] = fr_obj
            elif bool(prev_bf.get("same_frame")) == is_multi and sc > float(prev_bf.get("score") or 0.0):
                best_frame_by_mid[mid] = fr_obj
            if u not in seen_u and per_mid_cnt.get(mid, 0) < 2 and len(frame_hits) < 36:
                seen_u.add(u)
                per_mid_cnt[mid] = per_mid_cnt.get(mid, 0) + 1
                frame_hits.append(fr_obj)

        return frame_hits, same_frame_movie, per_mid_clauses, best_frame_by_mid
    except Exception:
        return [], {}, {}, {}


def _llm_rerank_dossiers(
    V,
    raw_q: str,
    requirements: list[str],
    cand_mids: list[int],
    by_id: dict[int, dict],
    tags_by_mid: dict[int, list[str]],
    chaps_by_mid: dict[int, list[dict]],
    ptags_by_mid: dict[int, list[str]],
    vis_clauses_by_mid: dict[int, dict[str, float]],
    same_frame_scores: dict[int, float],
    intent_summary: str = "",
    wrong_interpretation: str = "",
    min_actresses: int = 0,
    max_actresses: int = 0,
    alias_hint: str = "",
    alias_sig: str = "",
) -> list[dict] | None:
    """阶段 2：原句语义 + 反向排雷精排裁决（48 席超紧凑档案，直接对照用户原句与 wrong_interpretation，不被前置拆词误导）。"""
    if not cand_mids:
        return None
    cfg = _get_llm_cfg(V)
    if not cfg:
        return None
    sig = f"rr9:{raw_q.strip().lower()}:{min_actresses}:{max_actresses}:{alias_sig}:{','.join(str(m) for m in cand_mids[:16])}"
    cached = _cache_get(V, sig)
    if cached and isinstance(cached.get("ranked"), list):
        return cached["ranked"]

    # 超紧凑 48 份单行档案（~1.9k input tokens，只输出通过核验的影片，输出极轻且覆盖宽一倍！）
    lines: list[str] = []
    for mid in cand_mids[:48]:
        r = by_id.get(mid)
        if not r:
            continue
        num = str(r.get("number") or "")
        title = str(r.get("title") or "").replace("\n", " ")[:36]
        studio = str(r.get("studio") or "")
        acts = _dec_json_list(r.get("actors"))
        act_cnt = len(acts)
        tgs = ",".join((tags_by_mid.get(mid) or [])[:5])
        pts = ",".join((ptags_by_mid.get(mid) or [])[:2])
        plot_s = str(r.get("plot") or "").replace("\n", " ").strip()[:36]
        ch_parts: list[str] = []
        for ch in (chaps_by_mid.get(mid) or [])[:1]:
            det = str(ch.get("detail") or ch.get("quote_text") or "").replace("\n", " ").strip()[:40]
            ch_parts.append(f"#{ch['idx']}({_fmt_mmss(ch['start_ms'])}){ch['title']}:{det}")
        v_labels = [vlbl for vlbl, _ in sorted((vis_clauses_by_mid.get(mid) or {}).items(), key=lambda x: -x[1])[:2]]
        vis_note = ""
        if mid in same_frame_scores and len(v_labels) >= 2:
            vis_note = "同张剧照拍到" + "和".join(v_labels[:2])
        elif v_labels:
            vis_note = "剧照拍到" + "、".join(v_labels[:2])
        seg = f"id={mid}|{num}|{title}"
        if act_cnt > 0:
            seg += f"|女主演({act_cnt}人):{','.join(acts[:3])}"
        if studio:
            seg += f"|{studio}"
        if tgs:
            seg += f"|标:{tgs}"
        if pts:
            seg += f"|桥:{pts}"
        if plot_s and not ch_parts:
            seg += f"|简:{plot_s}"
        if ch_parts:
            seg += f"|章:{ch_parts[0]}"
        if vis_note:
            seg += f"|画:{vis_note}"
        lines.append(seg)

    if not lines:
        return None
    intent_line = f"\n【完整原意】：{intent_summary}" if intent_summary else ""
    wrong_line = f"\n【反向排雷 — 严禁选入】：{wrong_interpretation}" if wrong_interpretation else ""
    alias_line = f"\n【用户检索别名】：{alias_hint}（命中右侧目标即等价命中左侧别称）" if alias_hint else ""
    sys_rerank = (
        "你是用户的贴心看片小助手。请**严格对照用户原句**逐部审核给定的候选影片！\n"
        "请只输出真正符合原句语义的影片（最多 24 部，按契合度降序，明显不符/搜反/主客颠倒/人数不对的**直接丢弃不输出**），严格 JSON：\n"
        '{"ranked": [{"id": 123, "grade": 3, "best_ch": 5, "reason": "8-16字自然口语汇报"}]}\n'
        "裁决铁律：\n"
        "1. **逐字核对语法关系**：谁施动/谁受动、谁是复数（看 `女主演(N人)`）、修饰语修饰谁、是否有前后转折，绝不把「A对B」和「B对A」搞混，也绝不把总集篇/拼盘合集当成剧情共演；\n"
        "2. grade=3：完全对上原句语义；grade=2：基本贴近值得一看；一旦落入【反向排雷】或主被动/人数相反，**坚决剔除不输出**；\n"
        "3. best_ch 填最相关章节的#号（无则 0）；\n"
        "4. **reason 必须像小助手口头汇报一样自然亲切**，**严禁**出现任何数字评分、小数、分数、相似度，**严禁**出现“同帧/命中/跨库/多维/交集/召回/标签匹配”等机器术语！"
    )
    prompt = (
        f"用户原句：「{raw_q}」（候选共 {len(lines)} 部）{intent_line}{wrong_line}{alias_line}\n\n"
        + "\n".join(lines)
    )
    obj = _call_llm_json(cfg[0], cfg[1], cfg[2], prompt, max_tokens=1150, timeout=11.0, V=V, feature="search_rerank", note=raw_q[:40], system_prompt=sys_rerank)
    if not obj or not isinstance(obj.get("ranked"), list):
        return None
    valid_ids = set(cand_mids)
    cleaned: list[dict] = []
    seen_id: set[int] = set()
    for it in obj["ranked"]:
        if not isinstance(it, dict):
            continue
        try:
            mid = int(it.get("id") or 0)
            grade = int(it.get("grade") or 0)
            best_ch = int(it.get("best_ch") or 0)
        except Exception:
            continue
        if mid not in valid_ids or mid in seen_id or grade < 2:
            continue
        if min_actresses >= 2 or max_actresses == 1:
            r_chk = by_id.get(mid) or {}
            if min_actresses >= 2 and _COMPILATION_RE.search(str(r_chk.get("title") or "")):
                continue
            acts_chk = _dec_json_list(r_chk.get("actors"))
            if acts_chk:
                if min_actresses >= 2 and len(acts_chk) < min_actresses:
                    continue
                if max_actresses == 1 and len(acts_chk) > 1:
                    continue
        seen_id.add(mid)
        reason = _humanize_reason(str(it.get("reason") or ""))
        cleaned.append({"id": mid, "grade": 3 if grade >= 3 else 2, "best_ch": best_ch, "reason": reason})
    if cleaned:
        _cache_set(V, sig, raw_q, {"ranked": cleaned})
    return cleaned


def _fetch_metadata_bundle(V, mids: list[int]) -> tuple[dict[int, dict], dict[int, list[str]], dict[int, list[str]]]:
    """批量拉取元数据、真实标签列表（metadata_tags）与剧情桥段标签（media_plot_tags）。"""
    if not mids:
        return {}, {}, {}
    uniq = list(dict.fromkeys([int(m) for m in mids]))
    ph = ",".join("?" for _ in uniq)
    by_id: dict[int, dict] = {}
    tags_by_mid: dict[int, list[str]] = {}
    ptags_by_mid: dict[int, list[str]] = {}
    try:
        with V.A.amane_db() as mconn:
            for r in mconn.execute(
                f"SELECT id, number, title, actors, tags, plot, studio, series, release, runtime, scores, "
                f"poster_urls, thumb_urls, extrafanart_urls, updated_at FROM metadata WHERE id IN ({ph})",
                uniq,
            ).fetchall():
                by_id[int(r["id"])] = dict(r)
            for tr in mconn.execute(
                f"SELECT mt.metadata_id, t.name FROM metadata_tags mt JOIN tags t ON t.id = mt.tag_id "
                f"WHERE mt.metadata_id IN ({ph})",
                uniq,
            ).fetchall():
                nm = str(tr["name"] or "").strip()
                if nm and nm not in ("单体作品", "高画质", "DMM独家", "数位马赛克"):
                    lst = tags_by_mid.setdefault(int(tr["metadata_id"]), [])
                    if nm not in lst and len(lst) < 12:
                        lst.append(nm)
    except Exception:
        pass
    try:
        with V.A.user_db() as uconn:
            for pr in uconn.execute(
                f"SELECT mpt.metadata_id, pt.name FROM media_plot_tags mpt JOIN plot_tags pt ON pt.id = mpt.tag_id "
                f"WHERE mpt.metadata_id IN ({ph}) ORDER BY pt.count DESC",
                uniq,
            ).fetchall():
                nm = str(pr["name"] or "").strip()
                if nm:
                    lst = ptags_by_mid.setdefault(int(pr["metadata_id"]), [])
                    if nm not in lst and len(lst) < 4:
                        lst.append(nm)
    except Exception:
        pass
    return by_id, tags_by_mid, ptags_by_mid


def _is_classic_studio_or_series(V, raw_q: str) -> tuple[str, str] | None:
    q_s = raw_q.strip()
    if not (2 <= len(q_s) <= 20) or re.search(r"[，,。？?!！\s]", q_s):
        return None
    q_low = q_s.lower()
    try:
        with V.A.amane_db() as mconn:
            r = mconn.execute("SELECT studio FROM metadata WHERE studio != '' AND LOWER(studio) = ? LIMIT 1", (q_low,)).fetchone()
            if r:
                return ("studio", str(r["studio"]))
            r2 = mconn.execute("SELECT series FROM metadata WHERE series != '' AND LOWER(series) = ? LIMIT 1", (q_low,)).fetchone()
            if r2:
                return ("series", str(r2["series"]))
    except Exception:
        pass
    return None


def _is_classic_exact_plot_tag(V, raw_q: str) -> dict | None:
    q_s = raw_q.strip()
    if not (2 <= len(q_s) <= 10) or re.search(r"[，,。？?!！\s]", q_s):
        return None
    try:
        with V.A.user_db() as uconn:
            r = uconn.execute("SELECT id, name, count FROM plot_tags WHERE count >= 3 AND name = ? LIMIT 1", (q_s,)).fetchone()
            if r:
                return dict(r)
    except Exception:
        pass
    return None


def run_smart_search(V, raw_q: str, limit: int = 30, drop_chips: list[str] | None = None) -> dict:
    """统一搜索入口：Stage 0 经典快轨 + Stage 1 三库宽召回 + Stage 2 跨库档案精排。"""
    raw_q = str(raw_q or "").strip()
    limit = max(5, min(int(limit or 30), 60))
    drop_chips = [str(x).strip() for x in (drop_chips or []) if isinstance(x, str) and x.strip()]
    if not raw_q:
        return {"ok": True, "q": "", "parsed": {}, "entities": [], "scenes": [], "movies": [], "stills": [], "suggestions": [], "relaxed_reason": ""}

    parsed = V._parse_natural_query(raw_q)
    if drop_chips:
        parsed = V._apply_drop_chips(parsed, drop_chips)

    # 增量接入「检索别名」（用户自建 search_alias + 出厂 alias.tsv + 写法折叠 name_variant）
    alias_info = _collect_query_aliases(V, raw_q)
    if alias_info.get("actors"):
        existing_actors = list(parsed.get("actors") or [])
        added_actor = False
        for an in alias_info["actors"]:
            if an not in existing_actors and f"actor:{an}" not in drop_chips:
                existing_actors.append(an)
                added_actor = True
                parsed.setdefault("chip_objs", []).append({
                    "id": f"actor:{an}", "kind": "actor", "label": f"演员·{an}", "negated": False
                })
        if added_actor:
            parsed["actors"] = existing_actors
            # 若原句仅由一个演员别名构成且无其他条件，直接走 Stage 0b 纯结构化演员快轨
            if not (parsed.get("concepts") or []) and not (parsed.get("plot_tags") or []):
                ft_rem = [
                    ft for ft in (parsed.get("free_terms") or [])
                    if not any(al.lower() == ft.lower() for al, k, _ in (alias_info.get("pairs") or []) if k == "actor")
                ]
                if not ft_rem:
                    parsed["free_terms"] = []
                    parsed["pure_structured"] = True

    code_query: str = str(parsed.get("code_query") or "")
    exclude_obj: dict = parsed.get("exclude") or {}
    excluded_set: set[int] = V._get_excluded_mids(exclude_obj)
    pin_spec = V._build_pin_spec(raw_q, parsed)
    siglip_ready = V._siglip_active()
    engine_tier = (V._SIGLIP.status().get("active_tier") if siglip_ready and V._SIGLIP else "fallback_64d")

    # =========================================================================
    # Stage 0a: 精确/模糊番号快轨（<20ms，绝不走 AI）
    # =========================================================================
    if code_query:
        compact = re.sub(r"[^A-Z0-9]", "", code_query.upper())
        with V.A.amane_db() as conn:
            crows = conn.execute(
                "SELECT id, number, title, actors, studio, series, release, runtime, scores, poster_urls, thumb_urls, extrafanart_urls, updated_at "
                "FROM metadata WHERE REPLACE(REPLACE(UPPER(number),'-',''),' ','') LIKE ? ORDER BY length(number) ASC, id DESC LIMIT ?",
                (f"%{compact}%", limit),
            ).fetchall()
        mids_c = [int(r["id"]) for r in crows]
        by_id_c = {int(r["id"]): dict(r) for r in crows}
        movies_c: list[dict] = []
        stills_c: list[dict] = []
        seen_sc: set[str] = set()
        for mid in mids_c:
            r = by_id_c[mid]
            movies_c.append(_build_movie_card(V, mid, r, "exact", [], None))
            for raw_u in V._parse_stills_col(r.get("extrafanart_urls") or "")[:4]:
                pub = V.A.public_image(raw_u)
                if pub and pub not in seen_sc and len(stills_c) < 24:
                    seen_sc.add(pub)
                    stills_c.append({"still_key": V._still_key(mid, pub), "url": pub, "metadata_id": mid, "number": str(r.get("number") or ""), "title": str(r.get("title") or ""), "score": 1.0})
        scenes_c = V._collect_chapters_for_mids(mids_c[:12], [], by_id=by_id_c, limit=12)
        return {
            "ok": True, "q": raw_q, "parsed": parsed, "entities": [], "scenes": scenes_c,
            "movies": movies_c, "stills": stills_c, "suggestions": [], "relaxed_reason": "",
            "pin_spec": pin_spec, "engine_tier": engine_tier,
        }

    # 硬结构化条件（演员/年龄/身高/罩杯/年份/字幕/无码/评分/布尔排除）
    hard_mids = V._resolve_hard_constraints(parsed)
    hard_set: set[int] | None = set(hard_mids) if hard_mids is not None else None

    if hard_mids is not None and len(hard_mids) == 0:
        return {
            "ok": True, "q": raw_q, "parsed": parsed, "entities": _lookup_classic_entities(V, raw_q, parsed, []),
            "scenes": [], "movies": [], "stills": [], "suggestions": [], "relaxed_reason": "",
            "pin_spec": pin_spec, "engine_tier": engine_tier,
        }

    # =========================================================================
    # Stage 0b: 纯结构化 / 演员名（如「石原」「桃乃木香奈」「25岁以下」「8分以上 不要合集」）
    # =========================================================================
    if parsed.get("pure_structured") and hard_mids is not None:
        ents_s = _lookup_classic_entities(V, raw_q, parsed, [])
        pick_mids = [m for m in hard_mids if m not in excluded_set][:limit]
        by_id_s, _, _ = _fetch_metadata_bundle(V, pick_mids)
        movies_s: list[dict] = []
        stills_s: list[dict] = []
        seen_ss: set[str] = set()
        for mid in pick_mids:
            r = by_id_s.get(mid)
            if not r:
                continue
            movies_s.append(_build_movie_card(V, mid, r, "exact", [], None))
            if len(stills_s) < 36:
                for raw_u in V._parse_stills_col(r.get("extrafanart_urls") or "")[:2]:
                    pub = V.A.public_image(raw_u)
                    if pub and pub not in seen_ss:
                        seen_ss.add(pub)
                        stills_s.append({
                            "still_key": V._still_key(mid, pub), "url": pub, "metadata_id": mid,
                            "number": str(r.get("number") or ""), "title": str(r.get("title") or ""), "score": 1.0,
                        })
        scenes_s = V._collect_chapters_for_mids(pick_mids[:30], [], by_id=by_id_s, limit=16)
        return {
            "ok": True, "q": raw_q, "parsed": parsed, "entities": ents_s, "scenes": scenes_s,
            "movies": movies_s, "stills": stills_s[:36], "suggestions": _build_suggestions(V, raw_q, parsed, exclude_obj, pick_mids),
            "relaxed_reason": "", "pin_spec": pin_spec, "engine_tier": engine_tier,
        }

    # =========================================================================
    # Stage 0c: 精确片商 / 系列快轨（如「GIGA」「S1」「MOODYZ」）
    # =========================================================================
    if not drop_chips and hard_set is None and not excluded_set:
        ss_hit = _is_classic_studio_or_series(V, raw_q)
        if ss_hit:
            kind_ss, name_ss = ss_hit
            col_ss = "studio" if kind_ss == "studio" else "series"
            with V.A.amane_db() as mconn:
                rows_ss = mconn.execute(
                    f"SELECT id FROM metadata WHERE {col_ss} = ? ORDER BY id DESC LIMIT ?",
                    (name_ss, limit),
                ).fetchall()
            mids_ss = [int(r["id"]) for r in rows_ss]
            by_id_ss, _, _ = _fetch_metadata_bundle(V, mids_ss)
            movies_ss = [_build_movie_card(V, m, by_id_ss[m], "exact", [], None) for m in mids_ss if m in by_id_ss]
            stills_ss: list[dict] = []
            seen_u = set()
            for m in mids_ss[:18]:
                r = by_id_ss.get(m) or {}
                for raw_u in V._parse_stills_col(r.get("extrafanart_urls") or "")[:2]:
                    pub = V.A.public_image(raw_u)
                    if pub and pub not in seen_u and len(stills_ss) < 36:
                        seen_u.add(pub)
                        stills_ss.append({"still_key": V._still_key(m, pub), "url": pub, "metadata_id": m, "number": str(r.get("number") or ""), "title": str(r.get("title") or ""), "score": 1.0})
            scenes_ss = V._collect_chapters_for_mids(mids_ss[:30], [], by_id=by_id_ss, limit=16)
            return {
                "ok": True, "q": raw_q, "parsed": parsed, "entities": _lookup_classic_entities(V, raw_q, parsed, []),
                "scenes": scenes_ss, "movies": movies_ss, "stills": stills_ss,
                "suggestions": _build_suggestions(V, raw_q, parsed, exclude_obj, mids_ss),
                "relaxed_reason": "", "pin_spec": pin_spec, "engine_tier": engine_tier,
            }

    # =========================================================================
    # Stage 0d: 精确剧情桥段名快轨（如「把柄胁迫」「秘密要挟」）
    # =========================================================================
    if not drop_chips and hard_set is None and not excluded_set:
        pt_hit = _is_classic_exact_plot_tag(V, raw_q)
        if pt_hit:
            pt_id, pt_name = int(pt_hit["id"]), str(pt_hit["name"])
            with V.A.user_db() as uconn:
                mids_pt = [
                    int(r["metadata_id"]) for r in uconn.execute(
                        "SELECT metadata_id FROM media_plot_tags WHERE tag_id = ? ORDER BY metadata_id DESC LIMIT ?",
                        (pt_id, limit),
                    ).fetchall()
                ]
            by_id_pt, _, _ = _fetch_metadata_bundle(V, mids_pt)
            scenes_pt = V._collect_chapters_for_mids(mids_pt[:40], [pt_name], by_id=by_id_pt, limit=16)
            chap_by_mid_pt: dict[int, dict] = {}
            for sc in scenes_pt:
                cm = int(sc["metadata_id"])
                if cm not in chap_by_mid_pt:
                    chap_by_mid_pt[cm] = {
                        "idx": sc["chapter_idx"], "title": sc["chapter_title"],
                        "start_ms": sc["start_ms"], "quote_text": sc["quote_text"], "thumb": sc["thumb"],
                    }
            movies_pt = [_build_movie_card(V, m, by_id_pt[m], "exact", [f"#{pt_name}"], chap_by_mid_pt.get(m)) for m in mids_pt if m in by_id_pt]
            stills_pt: list[dict] = []
            seen_u = set()
            for m in mids_pt[:16]:
                r = by_id_pt.get(m) or {}
                for raw_u in V._parse_stills_col(r.get("extrafanart_urls") or "")[:2]:
                    pub = V.A.public_image(raw_u)
                    if pub and pub not in seen_u and len(stills_pt) < 30:
                        seen_u.add(pub)
                        stills_pt.append({"still_key": V._still_key(m, pub), "url": pub, "metadata_id": m, "number": str(r.get("number") or ""), "title": str(r.get("title") or ""), "score": 1.0})
            ents_pt = _lookup_classic_entities(V, raw_q, parsed, [pt_name])
            return {
                "ok": True, "q": raw_q, "parsed": parsed, "entities": ents_pt, "scenes": scenes_pt,
                "movies": movies_pt, "stills": stills_pt,
                "suggestions": _build_suggestions(V, raw_q, parsed, exclude_obj, mids_pt),
                "relaxed_reason": "", "pin_spec": pin_spec, "engine_tier": engine_tier,
            }

    # =========================================================================
    # Stage 1: 自然语言 / 多条件三库真正并行宽召回
    # =========================================================================
    # 0ms 快速本地规划：若所有查询词均已被内置高精同义词库/桥段词库完整覆盖且无长尾自然语言短句，
    # 跳过远程 LLM Call 1（直省 1.5~4s），直接复用精调视觉提示词与同义词群！
    has_curated_only = (
        not (parsed.get("free_terms") or [])
        and bool((parsed.get("concepts") or []) or (parsed.get("plot_tags") or []))
    )
    if has_curated_only and not (alias_info.get("pairs") or []):
        plan = _fallback_plan(V, raw_q, parsed)
        llm_planned = False
    else:
        plan = _llm_plan_query(V, raw_q, alias_info=alias_info)
        llm_planned = plan is not None
        if not plan:
            plan = _fallback_plan(V, raw_q, parsed)
    # 叠加口语癖好→中日学名/片库原词词典增强 + 用户检索别名增量增强
    plan = _enrich_plan_with_niche_lexicon(raw_q, plan)
    plan = _enrich_plan_with_aliases(plan, alias_info)
    intent_summary = str(plan.get("intent_summary") or "").strip()
    wrong_interpretation = str(plan.get("wrong_interpretation") or "").strip()
    boost_terms = [str(x).strip() for x in (plan.get("boost_terms") or []) if str(x).strip()]
    anti_terms = [str(x).strip() for x in (plan.get("anti_terms") or []) if str(x).strip()]
    min_actresses = int(plan.get("min_actresses") or 0)
    max_actresses = int(plan.get("max_actresses") or 0)
    must_have_plot = bool(plan.get("must_have_plot"))

    # 通用结构化演员人数约束：满足多女主共演（min_actresses>=2）或单女主（max_actresses==1）时自动收窄检索域
    if min_actresses >= 2 or max_actresses == 1:
        cast_mids = _resolve_cast_count_mids(V, min_n=min_actresses, max_n=max_actresses, exclude_comp=(min_actresses >= 2))
        if cast_mids:
            if hard_set is None:
                hard_set = cast_mids
            else:
                inter = hard_set & cast_mids
                if inter:
                    hard_set = inter

    # 合并 LLM 识别出的额外排除词
    for et in (plan.get("exclude_terms") or []):
        ex_id = f"ex:tag:{et}"
        if ex_id not in drop_chips and et not in (exclude_obj.get("tags") or []):
            exclude_obj.setdefault("items", []).append({"id": ex_id, "kind": "tag", "label": et, "tags": [et]})
            exclude_obj.setdefault("tags", []).append(et)
            excluded_set = V._get_excluded_mids(exclude_obj)

    raw_reqs = list(plan.get("requirements") or [])
    raw_groups = list(plan.get("recall_groups") or [])
    requirements: list[str] = []
    recall_groups: list[list[str]] = []
    for i_r, r_lbl in enumerate(raw_reqs):
        if f"req:{r_lbl}" in drop_chips:
            continue
        requirements.append(r_lbl)
        if i_r < len(raw_groups):
            recall_groups.append(raw_groups[i_r])
    if not recall_groups:
        recall_groups = list(raw_groups)
    raw_vqs: list[dict] = [vq for vq in (plan.get("visual_queries") or []) if f"vis:{vq.get('label','')}" not in drop_chips]
    visual_queries: list[dict] = _refine_visual_queries(V, raw_vqs, parsed)

    # 更新清爽直观的白盒胶囊（只展示硬条件 + 核心要求，绝不展示一堆杂乱的内部翻译词）
    chip_objs: list[dict] = [
        c for c in (parsed.get("chip_objs") or [])
        if c.get("kind") in ("actor", "filter", "exclude") and c.get("id") not in drop_chips
    ]
    seen_cids = {c["id"] for c in chip_objs}
    for req_lbl in requirements[:4]:
        cid = f"req:{req_lbl}"
        if cid not in seen_cids and cid not in drop_chips:
            seen_cids.add(cid)
            chip_objs.append({"id": cid, "kind": "story", "label": req_lbl, "negated": False})
    if not requirements:
        for vq in visual_queries[:3]:
            lbl = str(vq.get("label") or "")
            cid = f"vis:{lbl}"
            if lbl and cid not in seen_cids and cid not in drop_chips:
                seen_cids.add(cid)
                chip_objs.append({"id": cid, "kind": "visual", "label": f"画面·{lbl}", "negated": False})
    parsed["chip_objs"] = chip_objs[:10]
    parsed["chips"] = [c["label"] for c in chip_objs[:10]]
    parsed["llm_decomposed"] = llm_planned

    all_recall_kws = list(dict.fromkeys([w for grp in recall_groups for w in grp]))
    scope_sql, scope_params = V._search_scope_sql("id", hard_set, excluded_set)
    ch_scope_sql, ch_scope_params = V._search_scope_sql("metadata_id", hard_set, excluded_set)

    rrf_scores: dict[int, float] = {}
    group_hits_by_mid: dict[int, set[int]] = {}
    chaps_by_mid: dict[int, list[dict]] = {}

    def _add_score(mid: int, rank: int, w: float = 1.0, grp_idx: int | None = None) -> None:
        if hard_set is not None and mid not in hard_set:
            return
        if excluded_set and mid in excluded_set:
            return
        rrf_scores[mid] = rrf_scores.get(mid, 0.0) + w / (40.0 + rank)
        if grp_idx is not None:
            group_hits_by_mid.setdefault(mid, set()).add(grp_idx)

    # --- 三库真正并发宽召回（ThreadPoolExecutor 3 路并行：元数据 + 章节/FTS5 + SigLIP 2） ---
    from concurrent.futures import ThreadPoolExecutor

    def _run_lib1_meta() -> tuple[list[set[int]], list[tuple[int, int, float, int]]]:
        dm: list[set[int]] = [set() for _ in recall_groups[:3]]
        sc_events: list[tuple[int, int, float, int]] = []
        try:
            with V.A.amane_db() as mconn:
                for gi, grp in enumerate(recall_groups[:3]):
                    kws = grp[:14]
                    if not kws:
                        continue
                    # 预解析匹配 tag_id 集合，彻底消除每行相关 EXISTS 子查询（SQLite 提速 5~10x）
                    t_or = " OR ".join("name LIKE ?" for _ in kws)
                    tag_ids = [int(tr[0]) for tr in mconn.execute(
                        f"SELECT id FROM tags WHERE {t_or}", [f"%{k}%" for k in kws]
                    ).fetchall()]
                    tag_mids: set[int] = set()
                    if tag_ids:
                        ph_t = ",".join("?" for _ in tag_ids[:80])
                        for mr in mconn.execute(
                            f"SELECT DISTINCT metadata_id FROM metadata_tags WHERE tag_id IN ({ph_t})",
                            tag_ids[:80],
                        ).fetchall():
                            tag_mids.add(int(mr[0]))

                    or_subs = []
                    g_params: list = []
                    if scope_sql:
                        g_params.extend(scope_params)
                    for kw in kws:
                        lk = f"%{kw}%"
                        or_subs.append("(title LIKE ? OR plot LIKE ? OR studio LIKE ? OR series LIKE ?)")
                        g_params.extend([lk, lk, lk, lk])
                    where_g = f"({' OR '.join(or_subs)})"
                    if scope_sql:
                        where_g = f"{scope_sql} AND {where_g}"
                    grows = mconn.execute(
                        f"SELECT id, scores FROM metadata WHERE {where_g} ORDER BY id DESC LIMIT 1800",
                        g_params,
                    ).fetchall()
                    score_by_m: dict[int, float] = {}
                    for r in grows:
                        mid = int(r["id"])
                        if (hard_set is None or mid in hard_set) and (not excluded_set or mid not in excluded_set):
                            dm[gi].add(mid)
                            score_by_m[mid] = V._parse_score(str(r["scores"] or ""))
                    # 合并标签命中的影片
                    extra_tm = [m for m in tag_mids if m not in dm[gi] and (hard_set is None or m in hard_set) and (not excluded_set or m not in excluded_set)]
                    for m in extra_tm:
                        dm[gi].add(m)
                        score_by_m[m] = 0.0
                    top_g = sorted(score_by_m.items(), key=lambda kv: (-kv[1], -kv[0]))[:60]
                    for rank, (mid, _) in enumerate(top_g, start=1):
                        sc_events.append((mid, rank, 1.0, gi))
        except Exception:
            pass
        return dm, sc_events

    def _run_lib2_chapters() -> tuple[list[set[int]], list[tuple[int, int, float, int | None]], dict[int, list[dict]]]:
        dm2: list[set[int]] = [set() for _ in recall_groups[:3]]
        sc_events2: list[tuple[int, int, float, int | None]] = []
        ch_map: dict[int, list[dict]] = {}
        try:
            with V.A.user_db() as uconn:
                for gi, grp in enumerate(recall_groups[:3]):
                    kws = grp[:14]
                    if not kws:
                        continue
                    c_subs = []
                    c_params: list = []
                    if ch_scope_sql:
                        c_params.extend(ch_scope_params)
                    for kw in kws:
                        lk = f"%{kw}%"
                        c_subs.append("(title LIKE ? OR detail LIKE ? OR quote_text LIKE ?)")
                        c_params.extend([lk, lk, lk])
                    c_where = f"({' OR '.join(c_subs)})"
                    if ch_scope_sql:
                        c_where = f"{ch_scope_sql} AND {c_where}"
                    crows = uconn.execute(
                        f"SELECT metadata_id, idx, title, start_ms, detail, quote_text FROM media_chapters "
                        f"WHERE {c_where} ORDER BY metadata_id DESC LIMIT 320",
                        c_params,
                    ).fetchall()
                    for rank, c in enumerate(crows, start=1):
                        mid = int(c["metadata_id"])
                        if (hard_set is not None and mid not in hard_set) or (excluded_set and mid in excluded_set):
                            continue
                        dm2[gi].add(mid)
                        sc_events2.append((mid, min(rank, 80), 1.45, gi))
                        lst = ch_map.setdefault(mid, [])
                        cidx = int(c["idx"])
                        if not any(x["idx"] == cidx for x in lst):
                            lst.append({
                                "idx": cidx,
                                "title": str(c["title"] or ""),
                                "start_ms": int(c["start_ms"] or 0),
                                "detail": str(c["detail"] or ""),
                                "quote_text": str(c["quote_text"] or ""),
                                "thumb": f"/api/user/chapters/{mid}/thumb/{cidx}",
                            })
                if all_recall_kws:
                    pt_subs = " OR ".join("pt.name LIKE ?" for _ in all_recall_kws[:10])
                    pt_params = [f"%{k}%" for k in all_recall_kws[:10]]
                    pt_w = f"({pt_subs})"
                    if ch_scope_sql:
                        pt_w = f"mpt.{ch_scope_sql} AND {pt_w}"
                        pt_params = ch_scope_params + pt_params
                    for rank, pr in enumerate(
                        uconn.execute(
                            f"SELECT mpt.metadata_id, pt.name FROM media_plot_tags mpt "
                            f"JOIN plot_tags pt ON pt.id = mpt.tag_id WHERE {pt_w} LIMIT 120",
                            pt_params,
                        ).fetchall(),
                        start=1,
                    ):
                        sc_events2.append((int(pr["metadata_id"]), rank, 1.15, None))
        except Exception:
            pass
        try:
            if all_recall_kws:
                fts_hits = V._search_story_fts(all_recall_kws[:8], hard_set=hard_set, excluded_set=excluded_set, limit=50)
                for rank, fh in enumerate(fts_hits, start=1):
                    mid = int(fh["metadata_id"])
                    sc_events2.append((mid, rank, 1.35, None))
                    cidx = int(fh.get("chapter_idx") or 0)
                    if cidx > 0:
                        lst = ch_map.setdefault(mid, [])
                        if not any(x["idx"] == cidx for x in lst):
                            lst.append({
                                "idx": cidx,
                                "title": str(fh.get("title") or "剧情"),
                                "start_ms": int(fh.get("start_ms") or 0),
                                "detail": str(fh.get("excerpt") or ""),
                                "quote_text": str(fh.get("excerpt") or ""),
                                "thumb": f"/api/user/chapters/{mid}/thumb/{cidx}",
                            })
        except Exception:
            pass
        return dm2, sc_events2, ch_map

    with ThreadPoolExecutor(max_workers=1) as _pool:
        f_lib3 = _pool.submit(_siglip_wide_recall, V, visual_queries, hard_set, excluded_set)
        dm1, sc1 = _run_lib1_meta()
        dm2, sc2, chaps_by_mid = _run_lib2_chapters()
        siglip_frames, same_frame_scores, vis_clauses_by_mid, best_frame_by_mid = f_lib3.result()

    dim_mids: list[set[int]] = [set() for _ in recall_groups[:3]]
    for gi in range(len(dim_mids)):
        if gi < len(dm1):
            dim_mids[gi].update(dm1[gi])
        if gi < len(dm2):
            dim_mids[gi].update(dm2[gi])
    for mid, rank, w, gi in sc1:
        _add_score(mid, rank, w=w, grp_idx=gi)
    for mid, rank, w, gi in sc2:
        _add_score(mid, rank, w=w, grp_idx=gi)
    # 检索别名直连增量召回：用户配的俗称/别称直接命中对应标签/系列/片商/演员，确保 100% 进候选池
    for r_al, (al_mid, _al_lbl) in enumerate(_alias_direct_recall(V, alias_info, hard_set, excluded_set), start=1):
        _add_score(al_mid, r_al, w=1.45, grp_idx=0 if dim_mids else None)
        if dim_mids:
            dim_mids[0].add(al_mid)
    for rank, (mid, sc) in enumerate(sorted(same_frame_scores.items(), key=lambda kv: -kv[1])[:60], start=1):
        _add_score(mid, rank, w=2.2 if len(visual_queries) >= 2 else 1.5)
    for mid, vmap in vis_clauses_by_mid.items():
        if mid not in same_frame_scores and vmap:
            _add_score(mid, 15, w=0.95 * len(vmap))
        for v_idx, vq in enumerate(visual_queries[:3]):
            vlbl = str(vq.get("label") or "")
            if vlbl in vmap:
                # 若视觉短语对应某个召回维度，并入该维度集合实现「元数据维度0 ∩ 剧照维度1」真正跨库交集！
                matched_gi = None
                for gi, grp in enumerate(recall_groups[:3]):
                    if any((vlbl in w or w in vlbl) for w in grp):
                        matched_gi = gi
                        break
                if matched_gi is not None:
                    dim_mids[matched_gi].add(mid)
                elif v_idx < len(dim_mids):
                    dim_mids[v_idx].add(mid)

    # 真正的跨库多维度交集计分：同时满足所有维度（或 主维度0 ∩ 维度1）的影片直接获得最高优先级！
    all_dim_union: set[int] = set(rrf_scores.keys())
    for ds in dim_mids:
        all_dim_union.update(ds)
    for mid in all_dim_union:
        hit_dims = [gi for gi, ds in enumerate(dim_mids) if mid in ds]
        if len(hit_dims) >= 2:
            for gi in hit_dims:
                group_hits_by_mid.setdefault(mid, set()).add(gi)
            # 跨库多维度同时命中（例如：元数据命中 GIGA/女战士 + 章节或SigLIP剧照命中情趣内衣/换装）给强加分！
            bonus = 2.8 if len(hit_dims) == len(dim_mids) else 1.8
            if 0 in hit_dims and mid in chaps_by_mid:
                bonus += 0.9
            if 0 in hit_dims and mid in vis_clauses_by_mid:
                bonus += 0.7
            _add_score(mid, 1, w=bonus)

    # 通用正/反义关系调权（解决词袋错配片挤爆精排窗口的架构瓶颈！）：
    #   - boost_terms 命中的影片显著提权（如 共演/W/2人 或 痴女/M男/女王様）
    #   - anti_terms 命中的疑似搜反影片显著降权（绝不硬删，但让真正符合关系的片优先进入 48 席精排！）
    cand_pool_all = set(rrf_scores.keys())
    boost_mids: set[int] = _match_terms_mids(V, boost_terms, cand_pool_all) if boost_terms else set()
    anti_mids: set[int] = _match_terms_mids(V, anti_terms, cand_pool_all) if anti_terms else set()
    for mid in boost_mids:
        rrf_scores[mid] = rrf_scores.get(mid, 0.0) + 0.065
    for mid in anti_mids:
        if mid not in boost_mids:
            rrf_scores[mid] = max(0.0, rrf_scores.get(mid, 0.0) - 0.060)

    # 48 席分层宽筛候选池（确保多维交集 / 正向关系词 / 剧情章节 / 剧照同帧四类候选各自保底席位，不再被单类词袋淹没！）
    def _recall_rank_key(mid: int) -> tuple:
        hits = group_hits_by_mid.get(mid) or set()
        dim_cov = sum(1 for gi in range(len(dim_mids)) if gi in hits)
        is_boost = 1 if mid in boost_mids else 0
        is_anti = 1 if (mid in anti_mids and mid not in boost_mids) else 0
        has_dim0 = 1 if (len(dim_mids) >= 2 and 0 in hits) else 0
        has_same_fr = 1 if (len(visual_queries) >= 2 and mid in same_frame_scores) else 0
        has_chap = 1 if mid in chaps_by_mid else 0
        return (is_anti, -is_boost, -dim_cov, -has_dim0, -has_same_fr, -has_chap, -rrf_scores.get(mid, 0.0))

    all_sorted_mids = sorted(rrf_scores.keys(), key=_recall_rank_key)
    cand_mids: list[int] = []
    seen_cm: set[int] = set()

    def _take_mids(src: list[int], quota: int, cap: int = 48) -> None:
        added = 0
        for m in src:
            if len(cand_mids) >= cap or added >= quota:
                break
            if m not in seen_cm:
                seen_cm.add(m)
                cand_mids.append(m)
                added += 1

    # 分层配额：24 席综合/正向关系优先 + 12 席字幕章节剧情（主被动与反转判断关键）+ 6 席严格视觉同帧 + 补满 48 席
    _take_mids(all_sorted_mids, 24, 48)
    chap_ranked = [m for m in all_sorted_mids if m in chaps_by_mid and (m not in anti_mids or m in boost_mids)]
    _take_mids(chap_ranked, 16 if must_have_plot else 12, 48)
    sf_ranked_mids = [m for m, _ in sorted(same_frame_scores.items(), key=lambda kv: -kv[1])]
    _take_mids(sf_ranked_mids, 6, 48)
    _take_mids(all_sorted_mids, 48, 48)

    # 溢出确认池：仅当原句无主被动/反义排雷约束时启用（有歧义约束的句子必须全部经过 Stage 2 48 席原句核验，绝不混入未审片！）
    strict_semantic_mode = bool(wrong_interpretation or anti_terms or min_actresses >= 2 or max_actresses == 1)
    overflow_mids: list[int] = []
    if not strict_semantic_mode:
        for m in all_sorted_mids:
            if m in seen_cm:
                continue
            hits = group_hits_by_mid.get(m) or set()
            dim_cov = sum(1 for gi in range(len(dim_mids)) if gi in hits)
            if (len(dim_mids) >= 2 and dim_cov >= len(dim_mids)) or (same_frame_scores.get(m, 0.0) >= 0.105):
                overflow_mids.append(m)
                if len(overflow_mids) >= 20:
                    break

    # 补齐候选池与溢出池的元数据、真实标签、剧情桥段与已拆解章节
    by_id, tags_by_mid, ptags_by_mid = _fetch_metadata_bundle(V, cand_mids + overflow_mids)
    # 若某候选片有章节但前面章节召回没捞到（比如它是靠元数据/剧照进来的），顺手捞它前 2 条最相关章节进档案！
    need_ch_mids = [m for m in cand_mids if m not in chaps_by_mid]
    if need_ch_mids:
        try:
            ph_nc = ",".join("?" for _ in need_ch_mids)
            with V.A.user_db() as uconn:
                for c in uconn.execute(
                    f"SELECT metadata_id, idx, title, start_ms, detail, quote_text FROM media_chapters "
                    f"WHERE metadata_id IN ({ph_nc}) ORDER BY metadata_id, idx ASC",
                    need_ch_mids,
                ).fetchall():
                    cm = int(c["metadata_id"])
                    lst = chaps_by_mid.setdefault(cm, [])
                    if len(lst) < 6:
                        lst.append({
                            "idx": int(c["idx"]),
                            "title": str(c["title"] or ""),
                            "start_ms": int(c["start_ms"] or 0),
                            "detail": str(c["detail"] or ""),
                            "quote_text": str(c["quote_text"] or ""),
                            "thumb": f"/api/user/chapters/{cm}/thumb/{int(c['idx'])}",
                        })
        except Exception:
            pass

    # 对每部片的章节按关键词相关性排序，把最相关的 2 章排最前面喂给精排档案
    kws_low = [k.lower() for k in all_recall_kws]
    for mid, clist in chaps_by_mid.items():
        clist.sort(key=lambda ch: (
            -sum(1 for kw in kws_low if kw in f"{ch['title']} {ch['detail']} {ch['quote_text']}".lower()),
            ch["idx"],
        ))

    # =========================================================================
    # Stage 2: 跨库证据档案 + DeepSeek 语义精排裁决（无 LLM 自动降级为三库 RRF）
    # =========================================================================
    reranked = _llm_rerank_dossiers(
        V, raw_q, requirements, cand_mids, by_id, tags_by_mid, chaps_by_mid, ptags_by_mid,
        vis_clauses_by_mid, same_frame_scores,
        intent_summary=intent_summary, wrong_interpretation=wrong_interpretation,
        min_actresses=min_actresses, max_actresses=max_actresses,
        alias_hint=str(alias_info.get("prompt_hint") or ""),
        alias_sig=str(alias_info.get("sig") or ""),
    )

    final_movies: list[dict] = []
    final_scenes: list[dict] = []
    seen_sc_k: set[tuple[int, int]] = set()
    ranked_mids_out: list[int] = []
    exact_mids_set: set[int] = set()

    if reranked is not None and len(reranked) > 0:
        for rr in reranked[:limit]:
            mid = int(rr["id"])
            r = by_id.get(mid)
            if not r:
                continue
            ranked_mids_out.append(mid)
            tier = "exact" if rr["grade"] >= 3 else "partial"
            if tier == "exact":
                exact_mids_set.add(mid)
            reason = str(rr.get("reason") or "").strip()
            best_ch_idx = int(rr.get("best_ch") or 0)
            chosen_ch = None
            for ch in (chaps_by_mid.get(mid) or []):
                if best_ch_idx > 0 and ch["idx"] == best_ch_idx:
                    chosen_ch = ch
                    break
            if chosen_ch is None and best_ch_idx > 0 and (chaps_by_mid.get(mid) or []):
                chosen_ch = chaps_by_mid[mid][0]
            ch_card = None
            if chosen_ch:
                ch_card = {
                    "idx": chosen_ch["idx"], "title": chosen_ch["title"],
                    "start_ms": chosen_ch["start_ms"],
                    "quote_text": (chosen_ch["quote_text"] or chosen_ch["detail"])[:80],
                    "thumb": chosen_ch["thumb"],
                }
                if (mid, chosen_ch["idx"]) not in seen_sc_k and len(final_scenes) < 16:
                    seen_sc_k.add((mid, chosen_ch["idx"]))
                    final_scenes.append({
                        "metadata_id": mid, "chapter_idx": chosen_ch["idx"],
                        "chapter_title": chosen_ch["title"], "start_ms": chosen_ch["start_ms"],
                        "quote_text": (chosen_ch["quote_text"] or chosen_ch["detail"])[:80],
                        "thumb": chosen_ch["thumb"], "number": str(r.get("number") or ""),
                        "title": str(r.get("title") or ""), "plot_tags": (ptags_by_mid.get(mid) or [])[:3],
                    })
            bf = best_frame_by_mid.get(mid)
            ev_img = str(bf["url"]) if bf else ""
            final_movies.append(_build_movie_card(V, mid, r, tier, [reason] if reason else [], ch_card, ev_img=ev_img))
        # 追加排在 45 名精排窗口之外、但仍满足全维度交集或 SigLIP 同帧高分的溢出片，保证大库结果量充足！
        if len(final_movies) < limit and overflow_mids:
            seen_out = set(ranked_mids_out)
            for mid in overflow_mids:
                if len(final_movies) >= limit or mid in seen_out:
                    continue
                r = by_id.get(mid)
                if not r:
                    continue
                seen_out.add(mid)
                ranked_mids_out.append(mid)
                bf = best_frame_by_mid.get(mid)
                if bf and bf.get("same_frame"):
                    mr_txt = str(bf.get("match_reason") or "").replace(" + ", "和").replace(" · ", "和").strip()
                    rs_ov = [f"剧照里正好拍到{mr_txt}的画面" if mr_txt else "剧照里正好有你要找的画面"]
                    ov_tier = "exact"
                    exact_mids_set.add(mid)
                else:
                    rs_ov = ["题材和内容都挺贴近你的描述"]
                    ov_tier = "partial"
                final_movies.append(_build_movie_card(V, mid, r, ov_tier, rs_ov, None, ev_img=str(bf["url"]) if bf else ""))
    else:
        # 降级路径（无 LLM 或精排超时）：使用三库覆盖度 + RRF 融合排序
        need_cov = min(2, max(1, len(recall_groups)))
        for mid in cand_mids[:limit]:
            r = by_id.get(mid)
            if not r:
                continue
            ranked_mids_out.append(mid)
            cov = len(group_hits_by_mid.get(mid) or ())
            is_ex = (cov >= need_cov) or (len(visual_queries) >= 2 and mid in same_frame_scores)
            tier = "exact" if is_ex else "partial"
            if is_ex:
                exact_mids_set.add(mid)
            ch_list = chaps_by_mid.get(mid) or []
            chosen_ch = ch_list[0] if ch_list else None
            ch_card = None
            if chosen_ch:
                ch_card = {
                    "idx": chosen_ch["idx"], "title": chosen_ch["title"],
                    "start_ms": chosen_ch["start_ms"],
                    "quote_text": (chosen_ch["quote_text"] or chosen_ch["detail"])[:80],
                    "thumb": chosen_ch["thumb"],
                }
                if (mid, chosen_ch["idx"]) not in seen_sc_k and len(final_scenes) < 16:
                    seen_sc_k.add((mid, chosen_ch["idx"]))
                    final_scenes.append({
                        "metadata_id": mid, "chapter_idx": chosen_ch["idx"],
                        "chapter_title": chosen_ch["title"], "start_ms": chosen_ch["start_ms"],
                        "quote_text": (chosen_ch["quote_text"] or chosen_ch["detail"])[:80],
                        "thumb": chosen_ch["thumb"], "number": str(r.get("number") or ""),
                        "title": str(r.get("title") or ""), "plot_tags": (ptags_by_mid.get(mid) or [])[:3],
                    })
            bf = best_frame_by_mid.get(mid)
            ev_img = str(bf["url"]) if bf else ""
            if bf:
                mr_txt = str(bf.get("match_reason") or "").replace(" + ", "和").replace(" · ", "和").strip()
                rs = [f"剧照里能看到{mr_txt}的画面" if mr_txt else "剧照里有你要找的画面"]
            else:
                rs = []
            final_movies.append(_build_movie_card(V, mid, r, tier, rs, ch_card, ev_img=ev_img))

    # 若命中影片有拆解章节但精排未选够桥段，仅补齐**真正包含查询/召回关键词**的章节（减少误差，绝不塞无关开场章！）
    if len(final_scenes) < 10 and ranked_mids_out:
        extra_sc = V._collect_chapters_for_mids(
            ranked_mids_out[:36], all_recall_kws, by_id=by_id, limit=18, existing_keys=seen_sc_k,
        )
        for esc in extra_sc:
            hay_e = f"{esc.get('chapter_title','')} {esc.get('quote_text','')} {' '.join(esc.get('plot_tags') or [])}".lower()
            if not kws_low or any(kw in hay_e for kw in kws_low):
                final_scenes.append(esc)
                if len(final_scenes) >= 12:
                    break

    # 组装「剧照」墙（严格与影片精确命中对齐，宁缺毋滥，彻底杜绝局部命中污染！）：
    #  1) 若本次查询包含非视觉要素（人物身份/演员/剧情桥段/主被动语义/排除条件），剧照**必须**来自精确命中的影片 exact_mids_set，
    #     严禁把 partial 局部命中影片或库外无关片的剧照塞进剧照墙！
    #  2) 若本次查询为纯多视觉词搜索（>=2 视觉要素），只允许通过严格全要素同帧 AND 门禁（same_frame=True）的帧进入；
    #     若影片精排已明确给出 exact_mids_set，也仅从精确命中的影片与同帧高分中取，绝不放行单要素局部命中！
    #  3) 纯非视觉搜索时，仅从 exact_mids_set 取实拍剧照（绝不从 partial 影片凑数）。
    final_stills: list[dict] = []
    seen_st_u: set[str] = set()
    has_vis_q = len(visual_queries) > 0
    multi_vis_q = len(visual_queries) >= 2
    has_non_visual_reqs = bool(
        strict_semantic_mode
        or len(requirements) > len(visual_queries)
        or len(recall_groups) > len(visual_queries)
        or (parsed.get("actors") or [])
        or (parsed.get("plot_tags") or [])
        or (parsed.get("studios") or [])
        or (parsed.get("series") or [])
    )

    if has_vis_q:
        # 当存在非视觉核心条件时，严格把剧照墙限定在精确命中影片集合 exact_mids_set 内
        if has_non_visual_reqs:
            allowed_sf = [sf for sf in siglip_frames if int(sf.get("metadata_id") or 0) in exact_mids_set]
        elif exact_mids_set:
            # 纯视觉查询且精排已有精确影片集合：优先取精确影片的严格帧，避免局部命中的 partial 影片混入
            exact_sf = [sf for sf in siglip_frames if int(sf.get("metadata_id") or 0) in exact_mids_set]
            # 若为多视觉词严格同帧高分帧且影片未在精排被降为 partial，可一并保留
            partial_only_set = set(ranked_mids_out) - exact_mids_set
            extra_sf = [
                sf for sf in siglip_frames
                if int(sf.get("metadata_id") or 0) not in exact_mids_set
                and int(sf.get("metadata_id") or 0) not in partial_only_set
                and (not multi_vis_q or sf.get("same_frame"))
                and float(sf.get("score") or 0.0) >= 0.120
            ]
            allowed_sf = exact_sf + extra_sf
        else:
            allowed_sf = [sf for sf in siglip_frames if float(sf.get("score") or 0.0) >= 0.118]

        miss_mids = [int(sf["metadata_id"]) for sf in allowed_sf if int(sf["metadata_id"]) not in by_id]
        if miss_mids:
            extra_meta, _, _ = _fetch_metadata_bundle(V, miss_mids[:30])
            by_id.update(extra_meta)

        for sf in allowed_sf:
            if multi_vis_q and not sf.get("same_frame"):
                continue
            sm = int(sf.get("metadata_id") or 0)
            u = str(sf.get("url") or "")
            if u and u not in seen_st_u and len(final_stills) < 36:
                seen_st_u.add(u)
                md = by_id.get(sm) or {}
                sf_c = dict(sf)
                sf_c["number"] = str(md.get("number") or "")
                sf_c["title"] = str(md.get("title") or "")
                final_stills.append(sf_c)
    else:
        # 纯非视觉搜索：仅从精确命中影片 exact_mids_set 展示实拍剧照（绝不拿 partial 影片充数）
        src_mids = [m for m in ranked_mids_out if m in exact_mids_set]
        for m in src_mids[:18]:
            r = by_id.get(m) or {}
            added_m = 0
            for raw_u in V._parse_stills_col(r.get("extrafanart_urls") or "")[:4]:
                pub = V.A.public_image(raw_u)
                if pub and pub not in seen_st_u and len(final_stills) < 36:
                    seen_st_u.add(pub)
                    final_stills.append({
                        "still_key": V._still_key(m, pub), "url": pub, "metadata_id": m,
                        "number": str(r.get("number") or ""), "title": str(r.get("title") or ""), "score": 0.9,
                    })
                    added_m += 1
                    if added_m >= 2:
                        break

    entities_out = _lookup_classic_entities(V, raw_q, parsed, requirements)
    plan_fups = plan.get("follow_ups") if isinstance(plan, dict) else None
    suggestions_out = _build_suggestions(V, raw_q, parsed, exclude_obj, ranked_mids_out or cand_mids, plan_fups)

    return {
        "ok": True,
        "q": raw_q,
        "parsed": parsed,
        "entities": entities_out,
        "suggestions": suggestions_out,
        "scenes": final_scenes[:16],
        "movies": final_movies,
        "stills": final_stills[:36],
        "relaxed_reason": "",
        "pin_spec": pin_spec,
        "engine_tier": engine_tier,
        "reranked": reranked is not None and len(reranked) > 0,
        "llm_configured": _get_llm_cfg(V) is not None,
    }


# =========================================================================
# 个性化自然语言推荐搜索（用户喜好 + 历史记录 + 真实库存 + 可控随机性 + 异步LLM润色）
# =========================================================================

_REC_INV_LOCK = threading.Lock()
_REC_INV_CACHE: tuple[float, dict[str, Any]] = (0.0, {})
_REC_LLM_LOCK = threading.Lock()
_REC_LLM_RUNNING = False

_REC_NOISE_TAGS: set[str] = {
    "单体作品", "高画质", "高畫質", "DMM独家", "DMM獨家", "数位马赛克", "數位馬賽克",
    "薄马赛克", "薄馬賽克", "无码破解", "無碼破解", "4K", "1080p", "HD", "VR",
    "中文字幕", "中文", "DVD多士炉", "纪录片", "紀錄片", "企画", "企劃", "戏剧", "戲劇",
    "美少女电影", "精选", "精選", "合集", "合輯", "4小时以上作品", "4小時以上作品",
    "高清", "未分类", "其他", "独占配信", "獨占配信", "配信专用", "配信專用",
    "其他恋物", "羞辱", "辱骂", "竖屏", "豎屏", "心里的声音", "好舒服", "苗条", "花痴",
    "中出", "内射", "內射", "潮吹", "颜射", "顏射", "口交", "肛交", "自慰", "手淫",
    "放尿", "失禁", "吞精", "乳交", "足交", "深喉", "骑乘", "騎乘", "后入", "後入",
    "手指插入", "按摩棒", "跳蛋", "电动按摩器", "玩具", "多P", "3P", "4P", "群交",
    "美乳", "巨乳", "贫乳", "微乳", "爆乳", "美臀", "巨尻", "美少女", "熟女", "痴女",
    "色白", "皮肤白皙", "白虎", "剃毛", "多毛", "汗", "汗水", "湿身", "接吻", "舌吻",
    "淫语", "淫語", "恶作剧", "惡作劇", "恶搞", "采访", "采訪", "出道作", "引退作",
    "粉丝感谢祭", "感謝祭", "总集篇", "總集篇", "精选集", "Best", "BEST", "肉体沉沦",
}

_REC_NOISE_SUBSTRS: tuple[str, ...] = (
    "马赛克", "馬賽克", "破解", "小时", "小時", "合集", "合輯", "精选", "精選",
    "字幕", "配信", "独家", "獨家", "画质", "畫質", "竖屏", "中出", "潮吹",
    "颜射", "口交", "肛交", "自慰", "手淫", "放尿", "失禁", "吞精", "3P", "4P",
)


def _is_clean_rec_tag(t: str) -> bool:
    if not (2 <= len(t) <= 8):
        return False
    if t in _REC_NOISE_TAGS:
        return False
    for sub in _REC_NOISE_SUBSTRS:
        if sub in t:
            return False
    return True

_REC_CODE_RE = re.compile(r"^[A-Za-z]{2,10}[-_\s]?\d{1,6}[A-Za-z]?$")


def _parse_meta_score(raw_scores: Any) -> float:
    if isinstance(raw_scores, (int, float)):
        v = float(raw_scores)
        return v * 2.0 if 0 < v <= 5.0 else v
    s = str(raw_scores or "").strip()
    if not s:
        return 0.0
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            best = 0.0
            for val in obj.values():
                try:
                    fv = float(val)
                    if 0 < fv <= 5.0:
                        fv *= 2.0
                    if fv > best:
                        best = fv
                except (TypeError, ValueError):
                    pass
            return best
    except Exception:
        pass
    try:
        fv = float(s)
        return fv * 2.0 if 0 < fv <= 5.0 else fv
    except Exception:
        return 0.0


def _load_rec_inventory(V) -> dict[str, Any]:
    """加载可播放库存倒排快照（内存缓存 5 分钟，保证推荐接口 <30ms 秒回且 100% 真有货）。"""
    global _REC_INV_CACHE
    now = time.time()
    with _REC_INV_LOCK:
        if now - _REC_INV_CACHE[0] < 300.0 and _REC_INV_CACHE[1]:
            return _REC_INV_CACHE[1]

    actor_mids: dict[str, set[int]] = {}
    tag_mids: dict[str, set[int]] = {}
    studio_mids: dict[str, set[int]] = {}
    year_mids: dict[str, set[int]] = {}
    high_score_mids: set[int] = set()
    recent_mids: set[int] = set()
    film_meta: dict[int, dict[str, Any]] = {}
    actor_id_to_name: dict[int, str] = {}
    female_actors: set[str] = set()
    male_actors: set[str] = set()

    try:
        with V.A.amane_db() as mconn:
            try:
                for ar in mconn.execute(
                    "SELECT id, name, LOWER(TRIM(COALESCE(gender, ''))) AS g FROM actors"
                ).fetchall():
                    nm = str(ar["name"] or "").strip()
                    if not nm:
                        continue
                    g = str(ar["g"] or "")
                    if g == "male":
                        male_actors.add(nm)
                    else:
                        actor_id_to_name[int(ar["id"])] = nm
                        if g == "female":
                            female_actors.add(nm)
            except Exception:
                pass

            rows = mconn.execute(
                "SELECT m.id, m.actors, m.tags, m.studio, m.release, m.scores "
                "FROM metadata m "
                "WHERE m.id IN (SELECT DISTINCT metadata_id FROM media_files) "
                "ORDER BY m.id DESC"
            ).fetchall()
            has_female_dict = len(female_actors) >= 20
            for idx_r, r in enumerate(rows):
                mid = int(r["id"])
                raw_actors = _dec_json_list(r["actors"])
                actors: list[str] = []
                for a in raw_actors:
                    if not (1 <= len(a) <= 14) or a in male_actors:
                        continue
                    if has_female_dict and a not in female_actors:
                        continue
                    actors.append(a)
                tags = [t for t in _dec_json_list(r["tags"]) if _is_clean_rec_tag(t)]
                studio = str(r["studio"] or "").strip()
                rel = str(r["release"] or "").strip()
                yr = rel[:4] if len(rel) >= 4 and rel[:4].isdigit() else ""
                sc = _parse_meta_score(r["scores"])
                film_meta[mid] = {
                    "actors": actors,
                    "tags": tags,
                    "studio": studio,
                    "year": yr,
                    "score": sc,
                }
                if idx_r < 150:
                    recent_mids.add(mid)
                if sc >= 8.0:
                    high_score_mids.add(mid)
                for a in actors:
                    actor_mids.setdefault(a, set()).add(mid)
                for t in tags:
                    tag_mids.setdefault(t, set()).add(mid)
                if studio and len(studio) <= 16:
                    studio_mids.setdefault(studio, set()).add(mid)
                if yr and yr >= "2018":
                    year_mids.setdefault(yr, set()).add(mid)
    except Exception:
        pass

    trope_mids: dict[str, set[int]] = {}
    mid_to_tropes: dict[int, list[str]] = {}
    sub_mids: set[int] = set()
    channels_list: list[tuple[str, list[str]]] = []
    try:
        with V.A.user_db() as uconn:
            try:
                for r in uconn.execute(
                    "SELECT pt.name, mpt.metadata_id FROM media_plot_tags mpt "
                    "JOIN plot_tags pt ON pt.id = mpt.tag_id"
                ).fetchall():
                    mid = int(r["metadata_id"])
                    if mid in film_meta:
                        nm = str(r["name"] or "").strip()
                        if _is_clean_rec_tag(nm):
                            trope_mids.setdefault(nm, set()).add(mid)
                            mid_to_tropes.setdefault(mid, []).append(nm)
            except Exception:
                pass
            try:
                for r in uconn.execute("SELECT DISTINCT item_id FROM subtitle_owned").fetchall():
                    mid = int(r["item_id"])
                    if mid in film_meta:
                        sub_mids.add(mid)
            except Exception:
                pass
            try:
                for r in uconn.execute("SELECT name, tags_json FROM visual_channels ORDER BY id ASC LIMIT 30").fetchall():
                    cn = str(r["name"] or "").strip()
                    ctags = _dec_json_list(r["tags_json"])
                    if cn and 2 <= len(cn) <= 10:
                        channels_list.append((cn, ctags))
            except Exception:
                pass
    except Exception:
        pass

    snap = {
        "total": len(film_meta),
        "film_meta": film_meta,
        "actor_mids": actor_mids,
        "tag_mids": tag_mids,
        "studio_mids": studio_mids,
        "year_mids": year_mids,
        "trope_mids": trope_mids,
        "mid_to_tropes": mid_to_tropes,
        "sub_mids": sub_mids,
        "high_score_mids": high_score_mids,
        "recent_mids": recent_mids,
        "channels": channels_list,
        "actor_id_to_name": actor_id_to_name,
    }
    with _REC_INV_LOCK:
        _REC_INV_CACHE = (now, snap)
    return snap


def _load_rec_user_signals(V, inv: dict[str, Any]) -> dict[str, Any]:
    """实时聚合用户喜好（收藏/评分/观看/想看/心动剧照/关注演员）与搜索历史。"""
    film_meta = inv["film_meta"]
    actor_id_to_name = inv["actor_id_to_name"]
    film_w: dict[int, float] = {}
    recent_watch_mids: list[int] = []
    boosted_actors: dict[str, float] = {}
    search_hist: list[str] = []
    lexicon_terms: list[str] = []

    def _add_fw(mid: int, w: float) -> None:
        if mid in film_meta:
            film_w[mid] = film_w.get(mid, 0.0) + w

    try:
        with V.A.user_db() as uconn:
            for tbl, col, w in (
                ("favorites", "metadata_id", 4.5),
                ("watch_later", "metadata_id", 2.2),
            ):
                try:
                    for r in uconn.execute(f"SELECT {col} FROM {tbl}").fetchall():
                        _add_fw(int(r[0]), w)
                except Exception:
                    pass
            try:
                for r in uconn.execute("SELECT metadata_id, score FROM user_ratings").fetchall():
                    sc = int(r["score"] or 0)
                    if sc >= 5:
                        _add_fw(int(r["metadata_id"]), 5.5)
                    elif sc == 4:
                        _add_fw(int(r["metadata_id"]), 3.5)
                    elif sc <= 2 and sc > 0:
                        _add_fw(int(r["metadata_id"]), -3.5)
            except Exception:
                pass
            try:
                for i, r in enumerate(
                    uconn.execute(
                        "SELECT metadata_id, finished FROM history ORDER BY played_at DESC LIMIT 60"
                    ).fetchall()
                ):
                    mid = int(r["metadata_id"])
                    if mid in film_meta:
                        if i < 14:
                            recent_watch_mids.append(mid)
                        base = 3.2 if i < 12 else 1.5
                        if int(r["finished"] or 0) == 1:
                            base += 1.0
                        _add_fw(mid, base)
            except Exception:
                pass
            try:
                for r in uconn.execute("SELECT DISTINCT metadata_id FROM still_likes LIMIT 120").fetchall():
                    _add_fw(int(r[0]), 2.5)
            except Exception:
                pass
            try:
                for r in uconn.execute("SELECT actor_id FROM actor_favorites").fetchall():
                    nm = actor_id_to_name.get(int(r[0]), "")
                    if nm:
                        boosted_actors[nm] = boosted_actors.get(nm, 0.0) + 8.0
            except Exception:
                pass
            try:
                for r in uconn.execute("SELECT actor_name FROM radar_follows").fetchall():
                    nm = str(r["actor_name"] or "").strip()
                    if nm:
                        boosted_actors[nm] = boosted_actors.get(nm, 0.0) + 6.0
            except Exception:
                pass
            try:
                for r in uconn.execute(
                    "SELECT q FROM search_history ORDER BY used_at DESC LIMIT 24"
                ).fetchall():
                    q = str(r["q"] or "").strip()
                    if q:
                        search_hist.append(q)
            except Exception:
                pass
            try:
                for r in uconn.execute(
                    "SELECT phrase, terms_json FROM user_search_lexicon "
                    "WHERE phrase != '__GLOBAL_TASTE__' ORDER BY clicks DESC LIMIT 16"
                ).fetchall():
                    for t in _dec_json_list(r["terms_json"])[:3]:
                        if 2 <= len(t) <= 8 and t not in _REC_NOISE_TAGS:
                            lexicon_terms.append(t)
            except Exception:
                pass
    except Exception:
        pass

    actor_scores: dict[str, float] = dict(boosted_actors)
    tag_scores: dict[str, float] = {}
    trope_scores: dict[str, float] = {}
    studio_scores: dict[str, float] = {}

    mid_to_tropes: dict[int, list[str]] = inv.get("mid_to_tropes") or {}

    for mid, w in film_w.items():
        if w <= 0:
            continue
        fm = film_meta.get(mid)
        if not fm:
            continue
        for a in fm["actors"][:4]:
            actor_scores[a] = actor_scores.get(a, 0.0) + w
        for t in fm["tags"][:8]:
            tag_scores[t] = tag_scores.get(t, 0.0) + w
        st = fm["studio"]
        if st:
            studio_scores[st] = studio_scores.get(st, 0.0) + w * 0.6
        for tr in mid_to_tropes.get(mid, [])[:4]:
            trope_scores[tr] = trope_scores.get(tr, 0.0) + w * 1.2

    for lt in lexicon_terms:
        if lt in inv["tag_mids"]:
            tag_scores[lt] = tag_scores.get(lt, 0.0) + 2.5
        if lt in inv["trope_mids"]:
            trope_scores[lt] = trope_scores.get(lt, 0.0) + 2.5

    recent_actors: list[str] = []
    recent_tags: list[str] = []
    recent_tropes: list[str] = []
    for mid in recent_watch_mids:
        fm = film_meta.get(mid)
        if not fm:
            continue
        for a in fm["actors"][:2]:
            if a not in recent_actors:
                recent_actors.append(a)
        for t in fm["tags"][:4]:
            if t not in recent_tags:
                recent_tags.append(t)
        for tr in mid_to_tropes.get(mid, [])[:2]:
            if tr not in recent_tropes:
                recent_tropes.append(tr)

    return {
        "actor_scores": actor_scores,
        "tag_scores": tag_scores,
        "trope_scores": trope_scores,
        "studio_scores": studio_scores,
        "recent_actors": recent_actors[:10],
        "recent_tags": recent_tags[:12],
        "recent_tropes": recent_tropes[:10],
        "search_hist": search_hist,
    }


def _trigger_llm_rec_deck_bg(V, inv: dict[str, Any], sig: dict[str, Any]) -> None:
    """后台异步生成 16 条高度自然口语化的个性化推荐搜索词（零阻塞，4 小时缓存）。"""
    global _REC_LLM_RUNNING
    llm_cfg = _get_llm_cfg(V)
    if llm_cfg is None:
        return
    with _REC_LLM_LOCK:
        if _REC_LLM_RUNNING:
            return
        _REC_LLM_RUNNING = True

    def _worker() -> None:
        global _REC_LLM_RUNNING
        try:
            base_url, api_key, model = llm_cfg
            actor_mids = inv["actor_mids"]
            tag_mids = inv["tag_mids"]
            trope_mids = inv["trope_mids"]
            recent_mids = inv["recent_mids"]

            def _fast_co(mids_s: set[int], use_tropes: bool, min_c: int = 1, skip: set[str] | None = None) -> list[tuple[str, int]]:
                cnt: dict[str, int] = {}
                fm_map = inv["film_meta"]
                mt_map = inv.get("mid_to_tropes") or {}
                for m in mids_s:
                    seq = mt_map.get(m, ()) if use_tropes else (fm_map.get(m) or {}).get("tags", ())
                    for x in seq:
                        if skip and x in skip:
                            continue
                        cnt[x] = cnt.get(x, 0) + 1
                return sorted(((k, v) for k, v in cnt.items() if v >= min_c), key=lambda kv: -kv[1])

            # 组装完全真实且经库存校验的女演员与题材画像事实
            top_actors = sorted(
                ((a, sc) for a, sc in sig["actor_scores"].items() if len(actor_mids.get(a, ())) >= 2),
                key=lambda x: -x[1],
            )[:8]
            actor_facts: list[str] = []
            for a, _ in top_actors:
                am = actor_mids.get(a, set())
                co_tags = _fast_co(am, False, min_c=1)[:4]
                co_tr = _fast_co(am, True, min_c=1)[:3]
                traits = [tr for tr, _ in co_tr] + [t for t, _ in co_tags]
                actor_facts.append(f"{a}({len(am)}部: {'/'.join(traits[:5])})")

            top_tags = [
                f"{t}({len(tag_mids.get(t, ()))})"
                for t, _ in sorted(sig["tag_scores"].items(), key=lambda x: -x[1])
                if len(tag_mids.get(t, ())) >= 3
            ][:10]
            top_tropes = [
                f"{tr}({len(trope_mids.get(tr, ()))})"
                for tr, _ in sorted(trope_mids.items(), key=lambda x: -(sig["trope_scores"].get(x[0], 0.0) * 3 + len(x[1])))
                if len(trope_mids.get(tr, ())) >= 2
            ][:10]
            new_tags = _fast_co(recent_mids, False, min_c=3)[:6]
            fresh_tags = sorted(
                (
                    (t, len(ms))
                    for t, ms in tag_mids.items()
                    if len(ms) >= 6 and sig["tag_scores"].get(t, 0.0) <= 1.0 and t not in sig["recent_tags"]
                ),
                key=lambda x: -x[1],
            )[:8]
            hist_clean = [q for q in sig["search_hist"][:8] if not _REC_CODE_RE.match(q)]

            sys_rec = (
                "你是私人影视库智能搜索栏的「推荐词策划师」。请严格基于用户提供的真实偏好、观看历史与库存事实，"
                "创作 16 条优雅、自然、有画面感、让人一眼想点的中文搜索短语（用于搜索框灰色占位提示和「推荐搜索」发现区）。\n\n"
                "严格输出 JSON：\n"
                '{"items": [{"query": "6-13字自然搜索词", "reason": "2-4字标签如常看偏好/近期延伸/新入库/剧情宝藏/换换口味", '
                '"bucket": "taste|history|inventory|explore"}]}\n'
                "硬性规则：\n"
                "1. 每条 query 必须 6-13 字，词与词之间保持自然空格或中文语序（如「沙月恵奈 秘密要挟」「穿黑丝的职场女上司」「不要合集 高分温泉剧情」「25岁以下 中文字幕」），严禁把多个标签无空格硬拼成怪词；\n"
                "2. 所有演员必须严格来自下面提供的女演员，严禁出现男演员或编造库里没有的演员；\n"
                "3. 保持审美品味：聚焦人物身份、穿搭造型、氛围场景与剧情张力，严禁使用「竖屏/心里的声音/好舒服」等杂乱标签或粗俗生理词；\n"
                "4. 四个 bucket（taste / history / inventory / explore）各 4 条，严禁照抄搜索历史原词。"
            )
            prompt = (
                f"- 常看/收藏女演员及库内真实题材：{'; '.join(actor_facts) or '暂无明显偏好'}\n"
                f"- 偏好题材/造型标签：{', '.join(top_tags) or '综合'}\n"
                f"- 库内真实剧情桥段：{', '.join(top_tropes) or '暂无'}\n"
                f"- 近期观看延伸：女演员={','.join(sig['recent_actors'][:4]) or '无'} | 标签={','.join(sig['recent_tags'][:5]) or '无'}\n"
                f"- 最近搜索过（请延伸而非照抄原词）：{', '.join(hist_clean) or '无'}\n"
                f"- 近期新入库热门：{', '.join(f'{t}({c}部)' for t, c in new_tags) or '无'}\n"
                f"- 库内有货但较少涉足（换换口味）：{', '.join(f'{t}({c}部)' for t, c in fresh_tags) or '无'}"
            )
            obj = _call_llm_json(base_url, api_key, model, prompt, max_tokens=900, timeout=14.0, V=V, feature="search_rec", note="推荐搜索词润色", system_prompt=sys_rec)
            if isinstance(obj, dict) and isinstance(obj.get("items"), list):
                cleaned: list[dict[str, Any]] = []
                seen_q: set[str] = set()
                for it in obj["items"]:
                    if not isinstance(it, dict):
                        continue
                    q = str(it.get("query") or "").strip().strip("「」\"' ")
                    if not (4 <= len(q) <= 18) or q in seen_q:
                        continue
                    if any(sub in q for sub in _REC_NOISE_SUBSTRS):
                        continue
                    bk = str(it.get("bucket") or "taste").strip().lower()
                    if bk not in ("taste", "history", "inventory", "explore"):
                        bk = "taste"
                    rs = str(it.get("reason") or "").strip()[:6]
                    if not rs:
                        rs = {"taste": "懂你偏好", "history": "近期延伸", "inventory": "库内宝藏", "explore": "换换口味"}[bk]
                    seen_q.add(q)
                    cleaned.append({"query": q, "label": q, "reason": rs, "bucket": bk, "hits": 0, "src": "llm"})
                if len(cleaned) >= 6:
                    payload = json.dumps({"ts": time.time(), "items": cleaned[:20]}, ensure_ascii=False)
                    with V.A.user_db() as uconn:
                        uconn.execute(
                            "INSERT INTO vision_meta(k, v) VALUES('search_rec_llm_deck_v2', ?) "
                            "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                            (payload,),
                        )
                        uconn.commit()
        except Exception:
            pass
        finally:
            with _REC_LLM_LOCK:
                _REC_LLM_RUNNING = False

    threading.Thread(target=_worker, daemon=True, name="search-rec-llm").start()


def _load_cached_llm_rec_deck(V, max_age_s: float = 14400.0) -> tuple[list[dict[str, Any]], bool]:
    try:
        with V.A.user_db() as uconn:
            r = uconn.execute("SELECT v FROM vision_meta WHERE k = 'search_rec_llm_deck_v2'").fetchone()
            if r and r[0]:
                obj = json.loads(str(r[0]))
                ts = float(obj.get("ts") or 0.0)
                items = obj.get("items") or []
                if isinstance(items, list) and items:
                    fresh = (time.time() - ts) < max_age_s
                    return items, fresh
    except Exception:
        pass
    return [], False


def recommend_search_queries(
    V,
    mode: str = "smart",
    exclude: list[str] | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """融合用户喜好、历史记录、真实库存与可控随机性，返回搜索栏灰色推荐词 + 丰富动态推荐搜索。"""
    inv = _load_rec_inventory(V)
    sig = _load_rec_user_signals(V, inv)

    is_smart = (mode != "classic")
    excl_set = {str(x).strip().lower() for x in (exclude or []) if str(x).strip()}
    hist_exact = {q.strip().lower() for q in sig["search_hist"]}

    actor_mids: dict[str, set[int]] = inv["actor_mids"]
    tag_mids: dict[str, set[int]] = inv["tag_mids"]
    studio_mids: dict[str, set[int]] = inv["studio_mids"]
    year_mids: dict[str, set[int]] = inv["year_mids"]
    trope_mids: dict[str, set[int]] = inv["trope_mids"]
    sub_mids: set[int] = inv["sub_mids"]
    high_score_mids: set[int] = inv["high_score_mids"]
    recent_mids: set[int] = inv["recent_mids"]

    candidates: dict[str, list[dict[str, Any]]] = {
        "taste": [],
        "history": [],
        "inventory": [],
        "explore": [],
    }
    seen_q: set[str] = set()

    def _add_cand(bucket: str, query: str, reason: str, hits: int, weight: float = 1.0, anchor: str = "") -> None:
        q = re.sub(r"\s+", " ", query).strip()
        ql = q.lower()
        if not (2 <= len(q) <= 18) or ql in seen_q or ql in hist_exact:
            return
        seen_q.add(ql)
        candidates[bucket].append({
            "query": q,
            "label": q,
            "reason": reason,
            "bucket": bucket,
            "hits": int(hits),
            "weight": max(0.2, float(weight)),
            "anchor": anchor or q[:4],
            "src": "inv",
        })

    film_meta: dict[int, dict[str, Any]] = inv["film_meta"]
    mid_to_tropes: dict[int, list[str]] = inv.get("mid_to_tropes") or {}

    def _co_terms(mids_s: set[int], use_tropes: bool, min_c: int = 1, skip: set[str] | None = None) -> list[tuple[str, int]]:
        """O(len(mids_s)) 极速共现统计（取代全库 tag 集交集扫描，提速 80x）。"""
        cnt: dict[str, int] = {}
        for m in mids_s:
            seq = mid_to_tropes.get(m, ()) if use_tropes else (film_meta.get(m) or {}).get("tags", ())
            for x in seq:
                if skip and x in skip:
                    continue
                cnt[x] = cnt.get(x, 0) + 1
        return sorted(((k, v) for k, v in cnt.items() if v >= min_c), key=lambda kv: -kv[1])

    # ---------- 1) TASTE（用户喜好画像：收藏 / 高分 / 关注女演员 / 常看标签） ----------
    fav_actors = sorted(
        ((a, sc) for a, sc in sig["actor_scores"].items() if len(actor_mids.get(a, ())) >= 2),
        key=lambda x: -x[1],
    )[:12]
    fav_tags = sorted(
        ((t, sc) for t, sc in sig["tag_scores"].items() if len(tag_mids.get(t, ())) >= 3),
        key=lambda x: -x[1],
    )[:14]
    fav_tropes = sorted(
        ((tr, sc) for tr, sc in sig["trope_scores"].items() if len(trope_mids.get(tr, ())) >= 2),
        key=lambda x: -x[1],
    )[:10]

    for a, asc in fav_actors[:8]:
        am = actor_mids[a]
        co_tr = _co_terms(am, True, min_c=1)
        co_tg = _co_terms(am, False, min_c=2)
        if co_tr:
            tr_nm, tr_h = random.choice(co_tr[: min(3, len(co_tr))])
            q_txt = f"{a} {tr_nm}" if not is_smart else random.choice([f"{a} {tr_nm}", f"{a} {tr_nm}剧情"])
            _add_cand("taste", q_txt, "常看偏好", tr_h, weight=2.2 + min(2.0, asc * 0.1), anchor=a)
        if co_tg:
            tg_nm, tg_h = random.choice(co_tg[: min(4, len(co_tg))])
            q_txt = f"{a} {tg_nm}" if not is_smart else random.choice([f"{a} {tg_nm}", f"{a} {tg_nm} 中字"])
            _add_cand("taste", q_txt, "收藏偏好", tg_h, weight=2.0 + min(2.0, asc * 0.1), anchor=a)
        sub_h = len(am & sub_mids)
        if sub_h >= 2:
            q_txt = f"{a} 中文字幕" if is_smart else a
            _add_cand("taste", q_txt, "常看女演员", sub_h, weight=1.6, anchor=a)

    for t, tsc in fav_tags[:8]:
        tm = tag_mids[t]
        co_tr = _co_terms(tm, True, min_c=2, skip={t})
        if co_tr and is_smart:
            tr_nm, tr_h = random.choice(co_tr[: min(3, len(co_tr))])
            _add_cand("taste", f"{t} {tr_nm}", "懂你偏好", tr_h, weight=2.1, anchor=t)
        hi_h = len(tm & high_score_mids)
        if hi_h >= 3 and is_smart:
            _add_cand("taste", random.choice([f"高分{t} 中文字幕", f"{t} 不要合集"]), "偏好精选", hi_h, weight=1.7, anchor=t)
        elif not is_smart:
            _add_cand("taste", t, "常看标签", len(tm), weight=1.8, anchor=t)

    for tr, _ in fav_tropes[:5]:
        trm = trope_mids[tr]
        if is_smart:
            _add_cand("taste", random.choice([f"{tr} 剧情向", f"高分 {tr}"]), "偏好桥段", len(trm), weight=1.9, anchor=tr)

    # ---------- 2) HISTORY（观看历史与搜索历史的自然延伸，绝不复读原词） ----------
    recent_tag_skip = set(sig["recent_tags"][:2])
    for a in sig["recent_actors"][:6]:
        am = actor_mids.get(a)
        if not am or len(am) < 2:
            continue
        co_tg = _co_terms(am, False, min_c=1, skip=recent_tag_skip)
        if co_tg:
            tg_nm, tg_h = random.choice(co_tg[: min(4, len(co_tg))])
            _add_cand("history", f"{a} {tg_nm}", "近期延伸", tg_h, weight=2.3, anchor=a)
        else:
            _add_cand("history", f"{a} 高分作品" if is_smart else a, "近期常看", len(am), weight=1.6, anchor=a)

    for t in sig["recent_tags"][:6]:
        tm = tag_mids.get(t)
        if not tm or len(tm) < 4:
            continue
        co_tg2 = _co_terms(tm, False, min_c=3, skip={t})
        if co_tg2:
            t2, h2 = random.choice(co_tg2[: min(4, len(co_tg2))])
            _add_cand("history", f"{t} {t2}", "顺着看", h2, weight=2.0, anchor=t)

    for hq in sig["search_hist"][:8]:
        if _REC_CODE_RE.match(hq) or len(hq) > 10:
            continue
        if hq in tag_mids and len(tag_mids[hq]) >= 3:
            hm = tag_mids[hq]
            co_t = _co_terms(hm, False, min_c=2, skip={hq})
            if co_t:
                t2, h2 = random.choice(co_t[: min(4, len(co_t))])
                _add_cand("history", f"{hq} {t2}", "搜索延伸", h2, weight=2.2, anchor=hq)
            if is_smart and len(hm & sub_mids) >= 2:
                _add_cand("history", f"{hq} 不要合集", "精细过滤", len(hm & sub_mids), weight=1.5, anchor=hq)
        elif hq in actor_mids and len(actor_mids[hq]) >= 2:
            am = actor_mids[hq]
            co_t = _co_terms(am, False, min_c=1)
            if co_t:
                t2, h2 = random.choice(co_t[: min(3, len(co_t))])
                _add_cand("history", f"{hq} {t2}", "搜索延伸", h2, weight=2.3, anchor=hq)

    # ---------- 3) INVENTORY（库存驱动：新入库 + 剧情桥段宝藏 + 视觉画廊 + 条件组合） ----------
    new_tags = _co_terms(recent_mids, False, min_c=3)[:10]
    for t, nh in new_tags[:5]:
        q_txt = random.choice([f"近期新入库 {t}", f"新入库 {t} 中字"]) if is_smart else t
        _add_cand("inventory", q_txt, "新入库", nh, weight=2.1, anchor=t)

    new_actor_cnt: dict[str, int] = {}
    for m in recent_mids:
        for a in (film_meta.get(m) or {}).get("actors", ()):
            new_actor_cnt[a] = new_actor_cnt.get(a, 0) + 1
    new_actors = sorted(((a, c) for a, c in new_actor_cnt.items() if c >= 2), key=lambda x: -x[1])[:8]
    for a, nh in new_actors[:4]:
        q_txt = f"{a} 最新入库" if is_smart else a
        _add_cand("inventory", q_txt, "新片上架", nh, weight=1.8, anchor=a)

    rich_tropes = sorted(
        ((tr, len(ms)) for tr, ms in trope_mids.items() if len(ms) >= 3),
        key=lambda x: -x[1],
    )[:14]
    for tr, th in rich_tropes[:8]:
        q_txt = random.choice([f"{tr}", f"{tr} 高分桥段", f"{tr} 中文字幕"]) if is_smart else tr
        _add_cand("inventory", q_txt, "剧情宝藏", th, weight=2.0, anchor=tr)

    latest_years = sorted(year_mids.keys(), reverse=True)
    if latest_years:
        top_yr = latest_years[0]
        yr_m = year_mids[top_yr]
        if is_smart and len(yr_m & sub_mids) >= 4:
            _add_cand("inventory", f"{top_yr}年 中文字幕高分", "年度精选", len(yr_m & sub_mids), weight=1.7, anchor=top_yr)
        if is_smart and len(yr_m) >= 5:
            _add_cand("inventory", f"25岁以下 {top_yr}年 中字", "条件组合", len(yr_m), weight=1.6, anchor="25岁")

    top_studios = sorted(((s, len(ms)) for s, ms in studio_mids.items() if len(ms) >= 6), key=lambda x: -x[1])[:6]
    for st, sh in top_studios[:3]:
        q_txt = f"{st} 高分精选" if is_smart else st
        _add_cand("inventory", q_txt, "库内厂牌", sh, weight=1.4, anchor=st)

    for cn, ctags in inv["channels"][:10]:
        if is_smart:
            _add_cand("inventory", cn, "视觉画廊", max(4, len(ctags) * 3), weight=1.5, anchor=cn)

    # ---------- 4) EXPLORE（可控随机性 / 换换口味：高库存低涉足宝藏 + 跨界混搭） ----------
    fresh_tags = [
        (t, len(ms))
        for t, ms in tag_mids.items()
        if len(ms) >= 6 and sig["tag_scores"].get(t, 0.0) <= 1.5 and t not in sig["recent_tags"]
    ]
    random.shuffle(fresh_tags)
    for t, th in fresh_tags[:8]:
        tm = tag_mids[t]
        co_tr = _co_terms(tm, True, min_c=2, skip={t})
        if co_tr and is_smart:
            tr_nm, h_tr = random.choice(co_tr[: min(4, len(co_tr))])
            _add_cand("explore", f"{t} {tr_nm}", "换换口味", h_tr, weight=2.1, anchor=t)
        elif is_smart:
            _add_cand("explore", random.choice([f"高分{t} 不要合集", f"25岁以下 {t}", f"{t} 剧情向"]), "换换口味", th, weight=1.7, anchor=t)
        else:
            _add_cand("explore", t, "发现标签", th, weight=1.6, anchor=t)

    fresh_actors = [
        (a, len(ms))
        for a, ms in actor_mids.items()
        if len(ms) >= 4 and sig["actor_scores"].get(a, 0.0) <= 1.0 and a not in sig["recent_actors"]
    ]
    random.shuffle(fresh_actors)
    for a, ah in fresh_actors[:6]:
        am = actor_mids[a]
        co_t = _co_terms(am, False, min_c=2)
        if co_t and is_smart:
            tg, th = random.choice(co_t[: min(3, len(co_t))])
            _add_cand("explore", f"{a} {tg}", "灵感盲盒", th, weight=1.9, anchor=a)
        else:
            _add_cand("explore", f"{a} 代表作" if is_smart else a, "发现女演员", ah, weight=1.5, anchor=a)

    if is_smart and inv["total"] >= 10:
        _add_cand("explore", "不要NTR 甜宠剧情", "换换口味", max(3, inv["total"] // 20), weight=1.2, anchor="不要NTR")
        _add_cand("explore", "E杯以上 中文字幕", "条件探索", max(3, len(sub_mids) // 10), weight=1.3, anchor="E杯")

    # ---------- 5) 混入异步缓存的 LLM 自然语言润色池（零阻塞） ----------
    llm_enriched = False
    if is_smart:
        llm_items, llm_fresh = _load_cached_llm_rec_deck(V)
        if not llm_fresh:
            _trigger_llm_rec_deck_bg(V, inv, sig)
        if llm_items:
            llm_enriched = True
            for lit in llm_items:
                q = str(lit.get("query") or "").strip()
                ql = q.lower()
                if not q or ql in seen_q or ql in hist_exact:
                    continue
                bk = str(lit.get("bucket") or "taste")
                if bk not in candidates:
                    bk = "taste"
                seen_q.add(ql)
                candidates[bk].append({
                    "query": q,
                    "label": q,
                    "reason": str(lit.get("reason") or "推荐"),
                    "bucket": bk,
                    "hits": int(lit.get("hits") or 0),
                    "weight": 2.6,  # 略高于纯规则拼接，同时保留实时库存候选混排
                    "anchor": q[:4],
                    "src": "llm",
                })

    # ---------- 6) 加权随机抽样（去重、避开 exclude、避免同一锚点霸屏） ----------
    def _weighted_pick(pool: list[dict[str, Any]], k: int, used_q: set[str], used_anchors: set[str]) -> list[dict[str, Any]]:
        # 第一轮优先跳过 exclude 与已用锚点；不够时放宽
        picked: list[dict[str, Any]] = []
        for relax in (0, 1, 2):
            if len(picked) >= k:
                break
            elig: list[dict[str, Any]] = []
            for it in pool:
                ql = it["query"].lower()
                if ql in used_q:
                    continue
                if relax == 0 and (ql in excl_set or it["anchor"] in used_anchors):
                    continue
                if relax == 1 and ql in excl_set:
                    continue
                elig.append(it)
            # 带温度抖动的加权排序（每次进入与「换一批」都有新鲜随机性）
            scored = [
                (it["weight"] * random.uniform(0.55, 1.55) + (0.35 if refresh and it["src"] == "inv" else 0.0), it)
                for it in elig
            ]
            scored.sort(key=lambda x: -x[0])
            for _, it in scored:
                if len(picked) >= k:
                    break
                ql = it["query"].lower()
                if ql in used_q:
                    continue
                if relax == 0 and it["anchor"] in used_anchors:
                    continue
                used_q.add(ql)
                used_anchors.add(it["anchor"])
                picked.append({
                    "query": it["query"],
                    "label": it["label"],
                    "reason": it["reason"],
                    "bucket": it["bucket"],
                    "hits": it["hits"],
                })
        return picked

    used_q: set[str] = set()
    used_anchors: set[str] = set()
    featured: list[dict[str, Any]] = []
    # 4 张精选发现卡：优先 4 大支柱各 1 条（喜好 / 历史延伸 / 库存宝藏 / 换换口味）
    for bk in ("taste", "history", "inventory", "explore"):
        got = _weighted_pick(candidates[bk], 1, used_q, used_anchors)
        featured.extend(got)
    if len(featured) < 4:
        all_pool = candidates["taste"] + candidates["inventory"] + candidates["history"] + candidates["explore"]
        featured.extend(_weighted_pick(all_pool, 4 - len(featured), used_q, used_anchors))

    # 8 条发现胶囊：跨 4 大支柱均衡混排
    pills: list[dict[str, Any]] = []
    for bk, quota in (("taste", 2), ("inventory", 2), ("explore", 2), ("history", 2)):
        pills.extend(_weighted_pick(candidates[bk], quota, used_q, used_anchors))
    if len(pills) < 8:
        all_pool = candidates["taste"] + candidates["inventory"] + candidates["explore"] + candidates["history"]
        pills.extend(_weighted_pick(all_pool, 8 - len(pills), used_q, used_anchors))
    random.shuffle(pills)

    # 5 条搜索框灰色推荐占位词：优先从 featured + pills 挑出简短自然（<= 14 字）的优质词轮播
    ph_pool: list[str] = []
    for it in (featured + pills):
        q = it["query"]
        if 3 <= len(q) <= 14 and q not in ph_pool:
            ph_pool.append(q)
    # 若库极小/空库时的温和兜底
    if not ph_pool:
        ph_pool = ["高分 中文字幕", "25岁以下 中文字幕", "剧情向 不要合集"] if is_smart else ["中文字幕", "2024"]
    random.shuffle(ph_pool)
    placeholders = ph_pool[:5]

    return {
        "ok": True,
        "mode": "smart" if is_smart else "classic",
        "llm_enriched": llm_enriched,
        "inventory_total": inv["total"],
        "placeholders": placeholders,
        "featured": featured[:4],
        "pills": pills[:8],
    }
