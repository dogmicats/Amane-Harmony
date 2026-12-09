#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开扩展：单容器剧照视觉理解、演员人设衣橱、视觉频道与三维智能搜片（Phase 4, scope=public）。

严格遵守 3.0 媒资边界与单容器原则：
  - 仅分析影片级官方剧照（extrafanart）与封面，绝不用剧照冒充视频秒级时间戳；
  - 零强制外部容器：内置 Pillow + NumPy 64维感知视觉向量（HSV色彩分布 + 3×3空间构图 + 明暗氛围 + 清晰度/废图检测 + 0.96连拍去重），
    结合影片标签/剧情交叉校准；若用户在 AI 设置页填写可选 ml_endpoint，则无缝升级外部视觉向量；
  - 16 个内置视觉频道 + 用户自定义频道 + 以图找类似画风 + 演员「人设衣橱」 + RRF 三维智能搜片（影片/剧照双视图 + 命中章节直跳）。
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import math
import os
import re
import sqlite3
import struct
import threading
import time
import urllib.request

A = None  # type: ignore[assignment]


def _load_sibling_mod(filename: str, mod_name: str):
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
    if not os.path.isfile(p):
        return None
    try:
        spec = importlib.util.spec_from_file_location(mod_name, p)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    except Exception:
        return None
    return None


_SIGLIP = _load_sibling_mod("siglip_engine.py", "amane_vision_siglip")
_NL_SEARCH = _load_sibling_mod("nl_search.py", "amane_vision_nl_search")
_SEM_MAT_LOCK = threading.Lock()
_SEM_MAT_CACHE: tuple[int, list[str], list[int], list[str], object] = (0, [], [], [], None)
_SEM_BF_LOCK = threading.Lock()
_SEM_BF_RUNNING = False
_SEM_BF_STATE: dict = {"running": False, "done": 0, "target": 0, "rate": 0.0}

# 高精度英文+中文双语视觉短语映射（供 SigLIP 2 帧级跨模态直搜与双原子交集）
_VISUAL_CLAUSE_PROMPTS: dict[str, list[str]] = {
    "黑丝": ["a photo of a woman wearing sheer black pantyhose and black stockings", "穿黑丝袜和黑色连裤袜的女性"],
    "白丝": ["a photo of a woman wearing white pantyhose white thigh high stockings", "穿白丝袜和白色过膝袜的女性"],
    "丝袜美腿": ["a photo of a woman wearing sheer pantyhose stockings long legs", "穿丝袜连裤袜的美腿"],
    "学生制服": ["a photo of a Japanese schoolgirl wearing sailor uniform blazer pleated mini skirt", "穿学生制服校服水手服的女生"],
    "情趣内衣": ["a photo of a woman wearing sexy lace lingerie garter belt", "穿情趣内衣蕾丝内衣的女性"],
    "女仆兔女郎": ["a photo of a woman wearing French maid outfit or bunny girl costume", "穿女仆装或兔女郎装扮的女性"],
    "汗湿油光": ["a photo of a woman with shiny wet oily sweaty skin massage", "肌肤汗湿油光按摩推油"],
    "束缚调教": ["a photo of a woman tied up with rope bondage shibari", "绳子捆绑束缚拘束"],
    "恶堕反差": ["a photo of a female superheroine wearing tight bodysuit mask costume", "穿紧身战衣面具的女战士"],
    "职场女上司": ["a photo of an office lady woman wearing business suit blouse pencil skirt in office", "穿职业装西装衬衫的职场女性"],
    "人妻出轨": ["a photo of a mature Japanese housewife wearing apron or casual homewear at home", "居家穿着围裙的年轻主妇人妻"],
    "短裙绝对领域": ["a photo of a woman wearing very short mini skirt showing thighs", "穿超短裙迷你裙露大腿"],
    "蜜桃美臀": ["a photo of a woman showing curvy buttocks rear view", "翘臀美臀背影曲线"],
    "玉足恋足": ["a photo of a woman barefoot showing bare feet and toes close up", "赤脚光脚玉足特写"],
    "丰腴御姐": ["a photo of a busty curvy mature woman with voluptuous figure", "丰满肉感的成熟御姐"],
    "主观沉浸": ["first person point of view close up of a woman looking directly at camera", "第一人称主观视角直视镜头"],
    "百合双姝": ["a photo of two Japanese women together intimately", "两个女生亲密同框百合"],
    "温泉出差": ["a photo of a woman wearing Japanese kimono yukata in hot spring hotel room", "穿浴衣和服在温泉旅馆房间"],
    "师生教师": ["a photo of a female teacher wearing glasses blouse in classroom", "在教室里的女教师老师"],
    "白衣护士": ["a photo of a woman wearing white nurse uniform or doctor white coat in hospital", "穿白衣护士服或白大褂的女医生"],
    "电车密室": ["a photo of a woman standing inside a crowded Japanese commuter train", "在电车车厢里的女性"],
    "浓情深吻": ["close up photo of passionate romantic kissing", "深情接吻舌吻特写"],
    "偶像反差": ["a photo of a Japanese idol woman wearing stage outfit swimsuit bikini or qipao", "穿旗袍泳装比基尼的偶像女性"],
}


def _siglip_pref() -> str:
    try:
        with A.user_db() as conn:
            r = conn.execute("SELECT v FROM vision_meta WHERE k = 'siglip_enabled'").fetchone()
            return str(r[0]) if r else "auto"
    except Exception:
        return "auto"


def _set_siglip_pref(val: str) -> None:
    try:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO vision_meta(k, v) VALUES('siglip_enabled', ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (val,),
            )
            conn.commit()
    except Exception:
        pass


def _siglip_onboard_dismissed() -> bool:
    """用户是否已经明确表态「暂不下载语义模型」（避免首次引导反复弹窗打扰）。"""
    try:
        with A.user_db() as conn:
            r = conn.execute("SELECT v FROM vision_meta WHERE k = 'siglip_onboard_dismissed'").fetchone()
            return bool(r and str(r[0]) == "1")
    except Exception:
        return False


def _set_siglip_onboard_dismissed(val: bool) -> None:
    try:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO vision_meta(k, v) VALUES('siglip_onboard_dismissed', ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                ("1" if val else "0",),
            )
            conn.commit()
    except Exception:
        pass


def _notify_storage_invalidate(*keys: str) -> None:
    try:
        import core.storage as _st
        for k in keys:
            _st.invalidate_kind(k)
    except Exception:
        pass


def _siglip_idle_warmup() -> bool:
    """半自动闲时补足预热开关（默认开启）：开启后在无搜索请求时温和分批补齐未索引剧照。"""
    try:
        with A.user_db() as conn:
            r = conn.execute("SELECT v FROM vision_meta WHERE k = 'siglip_idle_warmup'").fetchone()
            return (str(r[0]) != "0") if r else True
    except Exception:
        return True


def _set_siglip_idle_warmup(enabled: bool) -> None:
    try:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO vision_meta(k, v) VALUES('siglip_idle_warmup', ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                ("1" if enabled else "0",),
            )
            conn.commit()
    except Exception:
        pass


_SEM_BF_STOP = threading.Event()
_SEM_BF_IS_IDLE: bool = False
_LAST_VISION_REQ_AT: float = 0.0
_IDLE_SCHED_STARTED: bool = False


def _mark_vision_activity() -> None:
    global _LAST_VISION_REQ_AT
    _LAST_VISION_REQ_AT = time.time()


def _siglip_active() -> bool:
    if _SIGLIP is None:
        return False
    if _siglip_pref() == "0":
        return False
    return bool(_SIGLIP.is_ready())


def _invalidate_sem_cache() -> None:
    global _SEM_MAT_CACHE
    with _SEM_MAT_LOCK:
        _SEM_MAT_CACHE = (0, [], [], [], None)


_SEM_MAT_TS: float = 0.0
_SEM_MAT_REFRESHING: bool = False


def _reload_sem_matrix_sync() -> tuple[list[str], list[int], list[str], Any]:
    global _SEM_MAT_CACHE, _SEM_MAT_TS, _SEM_MAT_REFRESHING
    try:
        import numpy as np
        with A.user_db() as conn:
            rows = conn.execute(
                "SELECT still_key, metadata_id, url, sem_vec_blob FROM still_attrs "
                "WHERE dup_of = '' AND sem_vec_blob IS NOT NULL AND length(sem_vec_blob) = ?",
                (_SIGLIP.DIM * 2,),
            ).fetchall()
        keys: list[str] = []
        mids: list[int] = []
        urls: list[str] = []
        vecs: list = []
        for r in rows:
            v = _SIGLIP.unpack_sem_vec(r["sem_vec_blob"])
            if v is not None:
                keys.append(str(r["still_key"]))
                mids.append(int(r["metadata_id"]))
                urls.append(str(r["url"]))
                vecs.append(v)
        if not vecs:
            return [], [], [], None
        mat = np.stack(vecs, axis=0).astype(np.float32)
        with _SEM_MAT_LOCK:
            _SEM_MAT_CACHE = (len(vecs), keys, mids, urls, mat)
            _SEM_MAT_TS = time.time()
        return keys, mids, urls, mat
    except Exception:
        return [], [], [], None
    finally:
        _SEM_MAT_REFRESHING = False


def _get_sem_matrix():
    """加载全库 768d 语义剧照矩阵到内存（45s TTL + 后台无感刷新，搜索 0ms 拿矩阵，绝不被后台回填击穿）。"""
    global _SEM_MAT_REFRESHING
    if _SIGLIP is None:
        return [], [], [], None
    now = time.time()
    with _SEM_MAT_LOCK:
        cached_mat = _SEM_MAT_CACHE[4]
        cached_tuple = (_SEM_MAT_CACHE[1], _SEM_MAT_CACHE[2], _SEM_MAT_CACHE[3], cached_mat)
        age = now - _SEM_MAT_TS
    if cached_mat is not None:
        if age > 45.0 and not _SEM_MAT_REFRESHING:
            _SEM_MAT_REFRESHING = True
            threading.Thread(target=_reload_sem_matrix_sync, daemon=True, name="sem-mat-bg").start()
        return cached_tuple
    return _reload_sem_matrix_sync()


def _start_siglip_backfill_bg(limit: int = 4000, idle_mode: bool = False) -> bool:
    """后台把已有 still_attrs 中尚未提取 768d 语义向量的剧照增量升级，低并发防抢占 NAS 资源。"""
    global _SEM_BF_RUNNING, _SEM_BF_IS_IDLE
    if not _siglip_active():
        return False
    with _SEM_BF_LOCK:
        if _SEM_BF_RUNNING:
            return True
        _SEM_BF_RUNNING = True
        _SEM_BF_IS_IDLE = bool(idle_mode)
        _SEM_BF_STOP.clear()
        _SEM_BF_STATE.update({"running": True, "done": 0, "target": 0, "rate": 0.0, "idle_mode": bool(idle_mode)})

    def _worker() -> None:
        global _SEM_BF_RUNNING, _SEM_BF_IS_IDLE
        done = 0
        t0 = time.time()
        try:
            with A.user_db() as conn:
                rows = conn.execute(
                    "SELECT still_key, metadata_id, url FROM still_attrs "
                    "WHERE dup_of = '' AND (sem_vec_blob IS NULL OR length(sem_vec_blob) = 0) "
                    "ORDER BY clean_score DESC, metadata_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            _SEM_BF_STATE["target"] = len(rows)
            if not rows:
                return
            # 拉取 metadata.extrafanart_urls 映射还原真实原图路径
            mids = list({int(r["metadata_id"]) for r in rows})
            raw_by_pub: dict[str, str] = {}
            with A.amane_db() as mconn:
                for i in range(0, len(mids), 200):
                    chunk = mids[i: i + 200]
                    ph = ",".join("?" for _ in chunk)
                    for mr in mconn.execute(f"SELECT id, extrafanart_urls FROM metadata WHERE id IN ({ph})", chunk).fetchall():
                        for ru in _parse_stills_col(mr["extrafanart_urls"] or ""):
                            pub = A.public_image(ru)
                            if pub:
                                raw_by_pub[pub] = ru
            buf: list[tuple] = []
            from concurrent.futures import ThreadPoolExecutor

            def _fetch_one(row_item) -> tuple[str, bytes | None]:
                pub_u = str(row_item["url"] or "")
                raw_u = raw_by_pub.get(pub_u, "")
                if not raw_u:
                    return str(row_item["still_key"]), None
                return str(row_item["still_key"]), _fetch_local_image_bytes(raw_u, timeout=4.0)

            with ThreadPoolExecutor(max_workers=2 if idle_mode else 4) as pool:
                for i_chunk in range(0, len(rows), 12 if idle_mode else 24):
                    if _SEM_BF_STOP.is_set() or _siglip_pref() == "0":
                        break
                    if idle_mode and (not _siglip_idle_warmup() or (time.time() - _LAST_VISION_REQ_AT) < 30.0):
                        break
                    chunk_rows = rows[i_chunk: i_chunk + (12 if idle_mode else 24)]
                    fetched = list(pool.map(_fetch_one, chunk_rows))
                    for sk, img_b in fetched:
                        if _SEM_BF_STOP.is_set() or _siglip_pref() == "0":
                            break
                        if idle_mode and (not _siglip_idle_warmup() or (time.time() - _LAST_VISION_REQ_AT) < 30.0):
                            break
                        if not img_b:
                            continue
                        sv = _SIGLIP.encode_image_bytes(img_b)
                        if sv is None:
                            continue
                        buf.append((_SIGLIP.pack_sem_vec(sv), sk))
                        done += 1
                        _SEM_BF_STATE["done"] = done
                        _SEM_BF_STATE["rate"] = round(done / max(0.2, time.time() - t0), 2)
                        if idle_mode:
                            time.sleep(0.08)
                    if buf:
                        with A.user_db() as conn:
                            conn.executemany("UPDATE still_attrs SET sem_vec_blob = ? WHERE still_key = ?", buf)
                            conn.commit()
                        buf.clear()
                        _invalidate_sem_cache()
        except Exception:
            pass
        finally:
            with _SEM_BF_LOCK:
                _SEM_BF_RUNNING = False
                _SEM_BF_IS_IDLE = False
                _SEM_BF_STATE["running"] = False
                _SEM_BF_STATE["idle_mode"] = False

    threading.Thread(target=_worker, daemon=True, name="siglip-backfill").start()
    return True


def _start_idle_warmup_scheduler() -> None:
    """后台温和闲时预热调度器：仅当开启「允许闲时补足预热」且无活跃搜索请求时，小批推进未索引剧照。"""
    global _IDLE_SCHED_STARTED
    if _IDLE_SCHED_STARTED:
        return
    _IDLE_SCHED_STARTED = True

    def _loop() -> None:
        time.sleep(45.0)
        while True:
            try:
                if (
                    _siglip_active()
                    and _siglip_idle_warmup()
                    and not _SEM_BF_RUNNING
                    and not _WARMING
                    and (time.time() - _LAST_VISION_REQ_AT) >= 60.0
                ):
                    pending = 0
                    with A.user_db() as conn:
                        r = conn.execute(
                            "SELECT COUNT(*) FROM still_attrs WHERE dup_of = '' AND (sem_vec_blob IS NULL OR length(sem_vec_blob) = 0)"
                        ).fetchone()
                        pending = int(r[0] or 0) if r else 0
                    if pending > 0:
                        _start_siglip_backfill_bg(limit=120, idle_mode=True)
            except Exception:
                pass
            time.sleep(90.0)

    threading.Thread(target=_loop, daemon=True, name="siglip-idle-sched").start()


def _siglip_frame_search(parsed: dict, raw_q: str, hard_set: set[int] | None,
                         excluded_set: set[int] | None, limit: int = 40) -> tuple[list[dict], dict[int, float], dict[str, dict[int, float]]]:
    """开放词表真跨模态剧照直搜 + 帧级多原子交集（S_frame = (s1 * s2)^(1/k)）+ Max-Pooling 影片聚合。
    直接消费开放词表 visual_clauses（任意英文/中文视觉描述，不局限于片库固定标签），
    未开启或尚无语义向量时 0ms 自动返回空并无缝降级。
    """
    if not _siglip_active():
        return [], {}, {}
    keys, mids, urls, mat = _get_sem_matrix()
    if mat is None or len(keys) == 0:
        return [], {}, {}
    try:
        import numpy as np
        # 构建开放词表视觉原子短语组：(展示标签, [英文/中文多提示词])
        clause_specs: list[tuple[str, list[str]]] = []
        seen_cl: set[str] = set()
        # 1) 优先使用 LLM 开放词表拆解的 visual_clauses（直达 SigLIP 2，不被片库固定标签束缚）
        for vc in parsed.get("visual_clauses") or []:
            if not isinstance(vc, dict):
                continue
            lbl = str(vc.get("label") or "").strip()
            ps = [str(x).strip() for x in (vc.get("en"), vc.get("zh")) if str(x or "").strip()]
            if lbl and ps and lbl not in seen_cl:
                seen_cl.add(lbl)
                clause_specs.append((lbl, list(dict.fromkeys(ps))))
        # 2) 补充用户直接输入的视觉概念词
        for c_lbl in parsed.get("concepts") or []:
            if c_lbl in seen_cl:
                continue
            user_term = (parsed.get("concept_chips") or {}).get(c_lbl, c_lbl)
            prompts = [user_term] if user_term != c_lbl else _VISUAL_CLAUSE_PROMPTS.get(c_lbl)
            if prompts:
                seen_cl.add(c_lbl)
                clause_specs.append((c_lbl, list(prompts)))
            else:
                seen_cl.add(c_lbl)
                clause_specs.append((c_lbl, [f"a photo of {c_lbl}", c_lbl]))
        # 3) 若仍有未拆解自由视觉词，直接送进多语言 SigLIP 2，不做死板标签翻译
        for ft in (parsed.get("free_terms") or [])[:2]:
            if len(clause_specs) >= 3:
                break
            if len(ft) >= 2 and ft not in seen_cl:
                seen_cl.add(ft)
                clause_specs.append((ft, [f"a photo of {ft}", ft]))
        if not clause_specs and not parsed.get("pure_structured"):
            q_s = raw_q.strip()
            if q_s:
                clause_specs.append((q_s[:10], [f"a photo of {q_s}", q_s]))
        if not clause_specs:
            return [], {}, {}

        flat_prompts: list[str] = []
        grp_slices: list[tuple[str, int, int]] = []
        for lbl, grp in clause_specs:
            st_i = len(flat_prompts)
            flat_prompts.extend(grp)
            grp_slices.append((lbl, st_i, len(flat_prompts)))
        q_embs = _SIGLIP.encode_texts(flat_prompts)
        if q_embs is None:
            return [], {}, {}

        # 一次性矩阵乘算出所有剧照 × 所有提示词余弦相似度（2 万帧仅 ~3-6ms）
        sim_all = mat @ q_embs.T  # [N_stills, N_prompts]
        clause_scores: list = []
        clause_labels: list[str] = []
        for lbl, a, b in grp_slices:
            clause_labels.append(lbl)
            clause_scores.append(sim_all[:, a:b].max(axis=1))

        # 独立子句命中用于部分相关；精确命中由下方的同帧交集决定。
        eligible = np.ones(len(keys), dtype=bool)
        if hard_set is not None or excluded_set:
            excluded = excluded_set or set()
            eligible = np.fromiter(
                ((hard_set is None or mid in hard_set) and mid not in excluded for mid in mids),
                dtype=bool, count=len(mids),
            )
        clause_mids: dict[str, dict[int, float]] = {}
        single_th = 0.085
        for lbl, cs in zip(clause_labels, clause_scores):
            hit_i = np.where(eligible & (cs >= single_th))[0]
            best = {}
            for i in hit_i:
                mid, score = mids[int(i)], float(cs[i])
                best[mid] = max(best.get(mid, 0.0), score)
            clause_mids[lbl] = best

        if len(clause_scores) == 1:
            combined = clause_scores[0]
            mask = combined >= single_th
        else:
            # 帧级多原子交集：每个视觉原子都必须在该同一帧达标，再用几何平均防止单特征虚高
            stacked = np.stack(clause_scores, axis=0)  # [K, N_stills]
            mask = np.all(stacked >= single_th, axis=0)
            clipped = np.maximum(stacked, 1e-6)
            combined = np.power(np.prod(clipped, axis=0), 1.0 / len(clause_scores))

        cand_idx = np.where(eligible & mask)[0]
        if cand_idx.size == 0:
            return [], {}, clause_mids
        order = cand_idx[np.argsort(-combined[cand_idx])]
        frame_hits: list[dict] = []
        movie_best: dict[int, float] = {}
        seen_u: set[str] = set()
        reason_lbl = " · ".join(clause_labels[:2]) or "画面语义命中"
        for idx_i in order:
            mid = mids[int(idx_i)]
            sc = float(combined[int(idx_i)])
            if mid in movie_best:
                continue
            movie_best[mid] = sc
            u = urls[int(idx_i)]
            if u not in seen_u and len(frame_hits) < limit:
                seen_u.add(u)
                frame_hits.append({
                    "still_key": keys[int(idx_i)],
                    "url": u,
                    "metadata_id": mid,
                    "score": round(sc, 4),
                    "match_reason": reason_lbl,
                    "semantic": True,
                    "matched_facets": clause_labels,
                })
        return frame_hits, movie_best, clause_mids
    except Exception:
        return [], {}, {}

_WARM_LOCK = threading.Lock()
_WARMING = False
_WARM_STOP = threading.Event()
_WARM_STATE: dict = {
    "running": False,
    "mode": "idle",
    "processed_films": 0,
    "processed_stills": 0,
    "target_films": 0,
    "started_at": "",
    "finished_at": "",
}

DDL = [
    """CREATE TABLE IF NOT EXISTS still_attrs (
        still_key TEXT PRIMARY KEY,
        metadata_id INTEGER NOT NULL,
        url TEXT NOT NULL DEFAULT '',
        clean_score REAL NOT NULL DEFAULT 0.8,
        mood_score REAL NOT NULL DEFAULT 0.6,
        persona_tags_json TEXT NOT NULL DEFAULT '[]',
        visual_tags_json TEXT NOT NULL DEFAULT '[]',
        dup_of TEXT NOT NULL DEFAULT '',
        vec_blob BLOB,
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    "CREATE INDEX IF NOT EXISTS idx_still_attrs_mid ON still_attrs(metadata_id);",
    """CREATE TABLE IF NOT EXISTS visual_channels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        prompt_text TEXT NOT NULL DEFAULT '',
        tags_json TEXT NOT NULL DEFAULT '[]',
        color_hint TEXT NOT NULL DEFAULT '',
        is_builtin INTEGER NOT NULL DEFAULT 1,
        sort_order INTEGER NOT NULL DEFAULT 100,
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS actor_photos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_id INTEGER NOT NULL,
        source TEXT NOT NULL DEFAULT 'gravure',
        path TEXT NOT NULL,
        ratio REAL NOT NULL DEFAULT 1.5,
        face_ok INTEGER NOT NULL DEFAULT 1,
        mood_score REAL NOT NULL DEFAULT 0.7,
        created_at TEXT NOT NULL DEFAULT '',
        UNIQUE(actor_id, path)
    );""",
    "CREATE INDEX IF NOT EXISTS idx_actor_photos_aid ON actor_photos(actor_id, source);",
    """CREATE TABLE IF NOT EXISTS actor_sns_links (
        actor_id INTEGER NOT NULL,
        platform TEXT NOT NULL,
        url TEXT NOT NULL,
        handle TEXT NOT NULL DEFAULT '',
        verified INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(actor_id, platform)
    );""",
    """CREATE TABLE IF NOT EXISTS still_probe (
        raw_url TEXT PRIMARY KEY,
        ok INTEGER NOT NULL DEFAULT 1,
        byte_size INTEGER NOT NULL DEFAULT 0,
        checked_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS vision_warm_skip (
        metadata_id INTEGER PRIMARY KEY,
        reason TEXT NOT NULL DEFAULT '',
        checked_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS user_search_lexicon (
        phrase TEXT PRIMARY KEY,
        terms_json TEXT NOT NULL DEFAULT '[]',
        vec_blob BLOB,
        clicks INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT 'click',
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
    """CREATE TABLE IF NOT EXISTS search_query_cache (
        q_hash TEXT PRIMARY KEY,
        raw_q TEXT NOT NULL DEFAULT '',
        spec_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL DEFAULT ''
    );""",
]

# 12 套演员「人设衣橱」精准词典（严格去除跨类别误命中词，如绝不用「老师」去匹配「眼镜」）
WARDROBE_PROFILES: list[dict] = [
    {"key": "ol", "name": "职场 OL", "tags": ["OL", "女上司", "秘书", "秘書", "女社长", "女社長", "オフィス", "スーツ", "职业装", "スーツ・制服"], "title_kw": ["OL", "女上司", "秘书", "秘書", "女社長", "スーツ"], "visual": "cool_clean"},
    {"key": "student", "name": "清纯制服", "tags": ["女子校生", "制服", "JK", "水手服", "校服", "学生服", "セーラー服", "ブレザー"], "title_kw": ["女子校生", "JK", "水手服", "セーラー服", "制服"], "visual": "bright"},
    {"key": "glasses", "name": "眼镜知性", "tags": ["眼镜", "眼鏡", "メガネ", "めがね"], "title_kw": ["眼镜", "眼鏡", "メガネ", "めがね"], "visual": "clean"},
    {"key": "kimono", "name": "和服浴衣", "tags": ["和服", "浴衣", "着物", "和装"], "title_kw": ["和服", "浴衣", "着物"], "visual": "warm"},
    {"key": "stockings", "name": "黑丝高跟", "tags": ["黑丝", "丝袜", "パンスト", "ストッキング", "タイツ", "网袜", "ニーハイ"], "title_kw": ["黑丝", "パンスト", "ストッキング", "美脚"], "visual": "dark_mood"},
    {"key": "nurse", "name": "白衣护士", "tags": ["护士", "ナース", "白衣", "女医", "女医生", "看護婦"], "title_kw": ["护士", "ナース", "女医", "看護"], "visual": "bright"},
    {"key": "teacher", "name": "女教师", "tags": ["女教师", "女教師", "家庭教师", "家庭教師"], "title_kw": ["女教师", "女教師", "家庭教師", "家庭教师"], "visual": "clean"},
    {"key": "wife", "name": "人妻居家", "tags": ["人妻", "若妻", "新婚", "主妇", "主婦", "家政妇", "家政婦"], "title_kw": ["人妻", "若妻", "新婚", "家政婦", "家政妇"], "visual": "warm"},
    {"key": "sport", "name": "运动活力", "tags": ["体操服", "ブルマ", "競泳", "スクール水着", "死库水", "瑜伽", "ヨガ", "运动装", "スポーツウェア"], "title_kw": ["体操服", "ブルマ", "競泳", "スクール水着", "ヨガ"], "visual": "vivid"},
    {"key": "detective", "name": "搜查特工", "tags": ["搜查官", "捜査官", "潜入捜査官", "女警", "特工", "女间谍", "キャットスーツ"], "title_kw": ["搜查官", "捜査官", "女警", "特工"], "visual": "dark_mood"},
    {"key": "maid", "name": "女仆扮装", "tags": ["女仆", "メイド", "兔女郎", "バニーガール", "コスプレ", "旗袍", "チャイナドレス"], "title_kw": ["女仆", "メイド", "バニー", "コスプレ", "旗袍"], "visual": "vivid"},
    {"key": "swim", "name": "泳装假日", "tags": ["泳装", "水着", "比基尼", "ビキニ"], "title_kw": ["泳装", "水着", "比基尼", "ビキニ"], "visual": "bright"},
]

# 12 个精选「剧照图鉴」内置主题（严格对齐 amane.db 真实高频中文/日文标签，杜绝伪匹配）
BUILTIN_CHANNELS_VER = "v2"
BUILTIN_CHANNELS: list[dict] = [
    {"name": "丝袜美腿", "prompt": "连裤袜 黑丝 丝袜 迷你裙 美脚", "tags": ["连裤袜", "黑丝", "丝袜", "パンスト", "网袜", "迷你裙", "美脚", "ストッキング"], "color": "dark", "sort": 1},
    {"name": "职场制服", "prompt": "OL 女上司 秘书 职业装 办公室", "tags": ["OL", "女上司", "秘书", "秘書", "职业装", "スーツ", "女社长", "女社長"], "color": "cool", "sort": 2},
    {"name": "校园青春", "prompt": "高中女生 制服 JK 水手服 校服", "tags": ["高中女生", "女子校生", "制服", "JK", "水手服", "校服", "セーラー服", "女学生"], "color": "bright", "sort": 3},
    {"name": "女教师", "prompt": "女教师 家庭教师 教室 讲台", "tags": ["女教师", "女教師", "家庭教师", "家庭教師"], "color": "cool", "sort": 4},
    {"name": "知性眼镜", "prompt": "眼镜 眼镜娘 斯文 知性", "tags": ["眼镜", "眼鏡", "メガネ", "めがね", "眼镜娘"], "color": "cool", "sort": 5},
    {"name": "人妻居家", "prompt": "已婚妇女 人妻 主妇 新婚 居家", "tags": ["已婚妇女", "人妻", "若妻", "新婚", "主妇", "主婦", "家政妇", "家政婦"], "color": "warm", "sort": 6},
    {"name": "和风浴衣", "prompt": "和服 浴衣 温泉 和室 旅馆", "tags": ["和服", "浴衣", "着物", "温泉", "和装", "旅馆"], "color": "warm", "sort": 7},
    {"name": "白衣护士", "prompt": "护士 白衣 女医生 诊所", "tags": ["护士", "ナース", "女医", "女医生", "白衣", "看護婦"], "color": "bright", "sort": 8},
    {"name": "特摄战队", "prompt": "战队 女战士 搜查官 摘下面具", "tags": ["战队", "女战士", "搜查官", "捜査官", "潜入捜査官", "摘下面具", "特摄", "女警"], "color": "neon", "sort": 9},
    {"name": "二次元扮装", "prompt": "角色扮演 女仆 兔女郎 COS 旗袍", "tags": ["角色扮演", "COS", "コスプレ", "女仆", "メイド", "兔女郎", "バニーガール", "旗袍"], "color": "vivid", "sort": 10},
    {"name": "夏日泳装", "prompt": "泳装 比基尼 水着 泳池 死库水", "tags": ["泳装", "水着", "比基尼", "ビキニ", "死库水", "竞泳", "スクール水着"], "color": "bright", "sort": 11},
    {"name": "暗黑张力", "prompt": "拘束 恶堕 紧缚 暗调 密室", "tags": ["拘束", "恶堕", "紧缚", "緊縛", "暗黑", "密室"], "color": "dark", "sort": 12},
]

# 需要「早期着装剧照」门控的主题集合（防止制服/OL/眼镜等主题混入后期全裸剧照）
_OUTFIT_CHANNEL_NAMES = {
    "丝袜美腿", "职场制服", "校园青春", "女教师", "知性眼镜", "人妻居家", "和风浴衣", "白衣护士",
    "特摄战队", "二次元扮装", "情趣内衣", "女仆侍奉", "短裙领域", "丰腴御姐", "新婚娇妻", "清纯女大", "偶像反差",
}


def _init_extension(conn=None) -> None:
    now = A.now_iso()
    try:
        def _run(c):
            vcols = {str(r[1]) for r in c.execute("PRAGMA table_info(visual_channels)").fetchall()}
            if "hidden" not in vcols:
                c.execute("ALTER TABLE visual_channels ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
            # 升级旧版 16 个杂乱内置频道为新版 12 个精准「剧照图鉴」主题（保留用户自定义频道 is_builtin=0）
            c.execute("CREATE TABLE IF NOT EXISTS vision_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            vr = c.execute("SELECT v FROM vision_meta WHERE k = 'builtin_channels_ver'").fetchone()
            if not vr or str(vr[0]) != BUILTIN_CHANNELS_VER:
                c.execute("DELETE FROM visual_channels WHERE is_builtin = 1")
                for ch in BUILTIN_CHANNELS:
                    c.execute(
                        "INSERT OR REPLACE INTO visual_channels(name, prompt_text, tags_json, color_hint, is_builtin, sort_order, hidden, updated_at) "
                        "VALUES(?, ?, ?, ?, 1, ?, 0, ?)",
                        (ch["name"], ch["prompt"], json.dumps(ch["tags"], ensure_ascii=False), ch["color"], ch["sort"], now),
                    )
                c.execute(
                    "INSERT INTO vision_meta(k, v) VALUES('builtin_channels_ver', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (BUILTIN_CHANNELS_VER,),
                )
            else:
                for ch in BUILTIN_CHANNELS:
                    c.execute(
                        "INSERT OR IGNORE INTO visual_channels(name, prompt_text, tags_json, color_hint, is_builtin, sort_order, updated_at) "
                        "VALUES(?, ?, ?, ?, 1, ?, ?)",
                        (ch["name"], ch["prompt"], json.dumps(ch["tags"], ensure_ascii=False), ch["color"], ch["sort"], now),
                    )
            cols = {str(r[1]) for r in c.execute("PRAGMA table_info(still_attrs)").fetchall()}
            for col, ddl in (
                ("crop_box", "ALTER TABLE still_attrs ADD COLUMN crop_box TEXT NOT NULL DEFAULT ''"),
                ("outfit_tags_json", "ALTER TABLE still_attrs ADD COLUMN outfit_tags_json TEXT NOT NULL DEFAULT '[]'"),
                ("person_score", "ALTER TABLE still_attrs ADD COLUMN person_score REAL NOT NULL DEFAULT 0.0"),
                ("skin_ratio", "ALTER TABLE still_attrs ADD COLUMN skin_ratio REAL NOT NULL DEFAULT 0.0"),
                ("sem_vec_blob", "ALTER TABLE still_attrs ADD COLUMN sem_vec_blob BLOB"),
            ):
                if col not in cols:
                    c.execute(ddl)
            pcols = {str(r[1]) for r in c.execute("PRAGMA table_info(still_probe)").fetchall()}
            for col, ddl in (
                ("width", "ALTER TABLE still_probe ADD COLUMN width INTEGER NOT NULL DEFAULT 0"),
                ("height", "ALTER TABLE still_probe ADD COLUMN height INTEGER NOT NULL DEFAULT 0"),
            ):
                if col not in pcols:
                    c.execute(ddl)
            # 清理旧版纯色调摄影风自动主题，交由新版 NSFW 视觉元素自发现引擎接管
            c.execute(
                "DELETE FROM visual_channels WHERE is_builtin = 2 AND name IN ('霓虹夜色','暖光电影感','清透冷调','胶片暗影')"
            )
        if conn is not None:
            _run(conn)
        else:
            with A.user_db() as c:
                _run(c)
                c.commit()
    except Exception as exc:
        A.log(f"WARN vision init 失败: {exc}")
    _start_idle_warmup_scheduler()


# ---- 内置单容器 64维感知视觉特征提取器（Pillow + NumPy）---------------------

_NOW_PRINTING_MD5S = {"f591f3826a"}
_STILL_PROBE_MEM: dict[str, bool] = {}
_STILL_DIM_MEM: dict[str, tuple[int, int]] = {}
_STILL_PROBE_LOCK = threading.Lock()


def _probe_image_dims_batch(raw_urls: list[str], budget_s: float = 3.0) -> dict[str, tuple[int, int]]:
    """批量探测剧照真实像素宽高 (w, h)，仅抓前 64KB 图片头（本地文件 <1ms），持久化写入 still_probe 供横图筛选零延迟复用。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    uniq = list(dict.fromkeys([str(u).strip() for u in raw_urls if u and str(u).strip()]))
    if not uniq:
        return {}
    out: dict[str, tuple[int, int]] = {}
    missing: list[str] = []
    with _STILL_PROBE_LOCK:
        for u in uniq:
            if u in _STILL_DIM_MEM:
                out[u] = _STILL_DIM_MEM[u]
            else:
                missing.append(u)
    if missing:
        try:
            ph = ",".join("?" for _ in missing)
            with A.user_db() as conn:
                for r in conn.execute(
                    f"SELECT raw_url, width, height FROM still_probe WHERE raw_url IN ({ph}) AND width > 0 AND height > 0",
                    missing,
                ).fetchall():
                    u = str(r["raw_url"])
                    dim = (int(r["width"]), int(r["height"]))
                    out[u] = dim
                    with _STILL_PROBE_LOCK:
                        _STILL_DIM_MEM[u] = dim
        except Exception:
            pass
    to_probe = [u for u in missing if u not in out]
    if not to_probe:
        return out

    deadline = time.time() + max(0.8, budget_s)
    amane_data = os.environ.get("AMANE_DATA", "/amane-data")

    def _dim_one(u: str) -> tuple[str, int, int]:
        if time.time() > deadline:
            return u, 0, 0
        try:
            from PIL import Image
        except Exception:
            return u, 0, 0
        if not u.startswith("http"):
            rel = u.lstrip("/")
            for cand in (u if os.path.isfile(u) else "", os.path.join(amane_data, rel), os.path.join(amane_data, "images", rel)):
                if cand and os.path.isfile(cand):
                    try:
                        with Image.open(cand) as im:
                            w, h = im.size
                            return u, int(w), int(h)
                    except Exception:
                        return u, 0, 0
            return u, 0, 0
        if _is_dead_img(u):
            return u, 0, 0
        hdrs = {"User-Agent": _IMG_UA, "Range": "bytes=0-65535"}
        if "dmm.co.jp" in u:
            hdrs["Referer"] = "https://www.dmm.co.jp/"
        elif "jdbstatic.com" in u:
            hdrs["Referer"] = "https://javdb.com/"
        try:
            rem = max(0.8, min(2.4, deadline - time.time()))
            req = urllib.request.Request(u, headers=hdrs, method="GET")
            with urllib.request.urlopen(req, timeout=rem) as resp:
                chunk = resp.read(65536)
            if not chunk or len(chunk) < 24:
                return u, 0, 0
            with Image.open(io.BytesIO(chunk)) as im:
                w, h = im.size
                return u, int(w), int(h)
        except Exception:
            return u, 0, 0

    persist_rows: list[tuple] = []
    now = A.now_iso()
    try:
        with ThreadPoolExecutor(max_workers=16) as ex:
            futs = [ex.submit(_dim_one, u) for u in to_probe[:120]]
            rem = max(0.3, deadline - time.time())
            for fut in as_completed(futs, timeout=rem + 0.6):
                try:
                    u, w, h = fut.result(timeout=0.1)
                except Exception:
                    continue
                if w > 0 and h > 0:
                    out[u] = (w, h)
                    with _STILL_PROBE_LOCK:
                        if len(_STILL_DIM_MEM) > 12000:
                            _STILL_DIM_MEM.clear()
                        _STILL_DIM_MEM[u] = (w, h)
                    persist_rows.append((u, 1, 0, w, h, now))
    except Exception:
        pass
    if persist_rows:
        try:
            with A.user_db() as conn:
                conn.executemany(
                    "INSERT INTO still_probe(raw_url, ok, byte_size, width, height, checked_at) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(raw_url) DO UPDATE SET width=excluded.width, height=excluded.height, checked_at=excluded.checked_at",
                    persist_rows,
                )
                conn.commit()
        except Exception:
            pass
    return out


def _is_placeholder_bytes(img_bytes: bytes) -> bool:
    """识别 DMM/FANZA 'NOW PRINTING'（90x122 / 2,732B / MD5 f591f3826a）与通用灰白文字占位图。"""
    if not img_bytes or len(img_bytes) < 4200:
        return True
    if hashlib.md5(img_bytes).hexdigest()[:10] in _NOW_PRINTING_MD5S:
        return True
    try:
        from PIL import Image
        import numpy as np
        im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = im.size
        if w < 180 or h < 140:
            return True
        small = im.resize((64, 48), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32) / 255.0
        hsv = np.asarray(small.convert("HSV"), dtype=np.float32) / 255.0
        luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        sat = float(np.mean(hsv[:, :, 1]))
        white_r = float(np.mean((arr[:, :, 0] > 0.86) & (arr[:, :, 1] > 0.86) & (arr[:, :, 2] > 0.86)))
        std_l = float(np.std(luma))
        if sat < 0.025 and white_r > 0.65 and std_l < 0.14:
            return True
    except Exception:
        pass
    return False


def _probe_stills_batch(raw_urls: list[str], budget_s: float = 3.2) -> dict[str, bool]:
    """批量验活剧照并剔除 DMM 'NOW PRINTING'（Content-Length=2732 / <4500B）与死链，结果持久化到 still_probe。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    uniq = list(dict.fromkeys([str(u).strip() for u in raw_urls if u and str(u).strip()]))
    if not uniq:
        return {}
    result: dict[str, bool] = {}
    missing: list[str] = []
    with _STILL_PROBE_LOCK:
        for u in uniq:
            if u in _STILL_PROBE_MEM:
                result[u] = _STILL_PROBE_MEM[u]
            else:
                missing.append(u)
    if missing:
        try:
            ph = ",".join("?" for _ in missing)
            with A.user_db() as conn:
                for r in conn.execute(f"SELECT raw_url, ok FROM still_probe WHERE raw_url IN ({ph})", missing).fetchall():
                    u = str(r["raw_url"])
                    ok_v = bool(int(r["ok"] or 0))
                    result[u] = ok_v
                    with _STILL_PROBE_LOCK:
                        _STILL_PROBE_MEM[u] = ok_v
        except Exception:
            pass
    to_probe = [u for u in missing if u not in result]
    if not to_probe:
        return result

    deadline = time.time() + max(0.8, budget_s)
    amane_data = os.environ.get("AMANE_DATA", "/amane-data")

    def _probe_one(u: str) -> tuple[str, bool, int]:
        if time.time() > deadline:
            return u, True, -1  # 超时不误杀，也不落负缓存
        if not u.startswith("http"):
            rel = u.lstrip("/")
            for cand in (u if os.path.isfile(u) else "", os.path.join(amane_data, rel), os.path.join(amane_data, "images", rel)):
                if cand and os.path.isfile(cand):
                    sz = os.path.getsize(cand)
                    if sz < 4500:
                        return u, False, sz
                    return u, True, sz
            return u, True, 0
        if _is_dead_img(u):
            return u, False, 0
        hdrs = {"User-Agent": _IMG_UA}
        if "dmm.co.jp" in u:
            hdrs["Referer"] = "https://www.dmm.co.jp/"
        elif "jdbstatic.com" in u:
            hdrs["Referer"] = "https://javdb.com/"
        try:
            rem = max(0.8, min(2.2, deadline - time.time()))
            req = urllib.request.Request(u, headers=hdrs, method="HEAD")
            with urllib.request.urlopen(req, timeout=rem) as resp:
                cl_s = resp.headers.get("Content-Length") or "0"
                cl = int(cl_s) if cl_s.isdigit() else 0
                if cl > 0 and cl < 4500:
                    return u, False, cl  # DMM NOW PRINTING (2732 B) / 极小占位图
                return u, (200 <= resp.status < 300), cl
        except urllib.error.HTTPError as he:
            if he.code in (403, 404, 410):
                _mark_dead_img(u)
                return u, False, 0
            return u, True, -1
        except Exception:
            return u, True, -1

    persist_rows: list[tuple] = []
    now = A.now_iso()
    try:
        with ThreadPoolExecutor(max_workers=16) as ex:
            futs = [ex.submit(_probe_one, u) for u in to_probe[:64]]
            rem = max(0.3, deadline - time.time())
            for fut in as_completed(futs, timeout=rem + 0.5):
                try:
                    u, ok_v, sz = fut.result(timeout=0.1)
                except Exception:
                    continue
                result[u] = ok_v
                if sz >= 0:
                    with _STILL_PROBE_LOCK:
                        if len(_STILL_PROBE_MEM) > 12000:
                            _STILL_PROBE_MEM.clear()
                        _STILL_PROBE_MEM[u] = ok_v
                    persist_rows.append((u, 1 if ok_v else 0, sz, now))
    except Exception:
        pass
    if persist_rows:
        try:
            with A.user_db() as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO still_probe(raw_url, ok, byte_size, checked_at) VALUES(?,?,?,?)",
                    persist_rows,
                )
                conn.commit()
        except Exception:
            pass
    return result


def _extract_visual_features(img_bytes: bytes) -> tuple[list[float], float, float, list[str]]:
    """从图片字节提取 64维 L2 归一化向量 + clean_score + mood_score + 视觉色彩词。"""
    if _is_placeholder_bytes(img_bytes):
        return [], 0.05, 0.05, ["placeholder"]
    try:
        from PIL import Image
        import numpy as np
    except Exception:
        return [], 0.78, 0.55, []
    try:
        im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = im.size
        if w < 80 or h < 80:
            return [], 0.25, 0.2, []
        small = im.resize((96, 64), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32) / 255.0

        # 1. 亮度、对比度、边缘清晰度（检测废图 / 纯白文字占位图 / 极暗黑屏）
        luma = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        mean_l = float(np.mean(luma))
        std_l = float(np.std(luma))
        gx = np.abs(luma[:, 1:] - luma[:, :-1])
        gy = np.abs(luma[1:, :] - luma[:-1, :])
        sharp = float(np.mean(gx) + np.mean(gy))

        # 2. HSV 色彩直方图 (24 bins hue + 8 sat + 8 val = 40d)
        hsv = np.asarray(small.convert("HSV"), dtype=np.float32) / 255.0
        h_hist, _ = np.histogram(hsv[:, :, 0], bins=24, range=(0.0, 1.0))
        s_hist, _ = np.histogram(hsv[:, :, 1], bins=8, range=(0.0, 1.0))
        v_hist, _ = np.histogram(hsv[:, :, 2], bins=8, range=(0.0, 1.0))

        # 3. 3x3 空间网格平均 RGB/Luma (9x2 = 18d) + 全局统计 6d -> 总计 64d
        grid_feats: list[float] = []
        for r in range(3):
            for c in range(3):
                patch_l = luma[r * 21:(r + 1) * 21, c * 32:(c + 1) * 32]
                patch_s = hsv[r * 21:(r + 1) * 21, c * 32:(c + 1) * 32, 1]
                grid_feats.append(float(np.mean(patch_l)))
                grid_feats.append(float(np.mean(patch_s)))

        warm_ratio = float(np.mean(arr[:, :, 0] > arr[:, :, 2] + 0.08))
        cool_ratio = float(np.mean(arr[:, :, 2] > arr[:, :, 0] + 0.08))
        sat_mean = float(np.mean(hsv[:, :, 1]))
        dark_ratio = float(np.mean(luma < 0.22))
        bright_ratio = float(np.mean(luma > 0.78))

        raw_vec = np.concatenate([
            h_hist.astype(np.float32) / (h_hist.sum() + 1e-6),
            s_hist.astype(np.float32) / (s_hist.sum() + 1e-6),
            v_hist.astype(np.float32) / (v_hist.sum() + 1e-6),
            np.asarray(grid_feats, dtype=np.float32),
            np.asarray([mean_l, std_l, sharp, warm_ratio, cool_ratio, sat_mean], dtype=np.float32),
        ])
        norm = float(np.linalg.norm(raw_vec))
        if norm > 1e-6:
            raw_vec = raw_vec / norm

        # clean_score: 剔除纯白/纯黑占位图、低对比度糊图
        clean = 0.85
        if std_l < 0.08 or sharp < 0.025:
            clean = 0.25
        elif bright_ratio > 0.85 or dark_ratio > 0.88:
            clean = 0.35
        else:
            clean = min(1.0, 0.55 + std_l * 1.4 + min(0.25, sharp * 2.0))

        mood = min(1.0, 0.35 + std_l * 1.6 + sat_mean * 0.45)

        vtags: list[str] = []
        if dark_ratio > 0.42:
            vtags.append("dark")
        if bright_ratio > 0.38:
            vtags.append("bright")
        if warm_ratio > 0.45:
            vtags.append("warm")
        if cool_ratio > 0.35:
            vtags.append("cool")
        if sat_mean > 0.42 and dark_ratio > 0.28:
            vtags.append("neon")
        if sat_mean > 0.38:
            vtags.append("vivid")
        return [float(x) for x in raw_vec.tolist()], round(clean, 3), round(mood, 3), vtags
    except Exception:
        return [], 0.75, 0.5, []


def _pack_vec(vec: list[float]) -> bytes:
    if not vec:
        return b""
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_vec(blob: bytes | None) -> list[float]:
    if not blob or len(blob) % 4 != 0:
        return []
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob))


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 1e-9 or nb <= 1e-9:
        return 0.0
    return dot / math.sqrt(na * nb)


def _still_key(mid: int, url: str) -> str:
    h = hashlib.md5(f"{mid}:{url}".encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"{mid}_{h}"


_IMG_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
_ACTOR_WARM_INFLIGHT: set[int] = set()
_ACTOR_WARM_LOCK = threading.Lock()
_DEAD_IMG_CACHE: dict[str, float] = {}
_DEAD_IMG_LOCK = threading.Lock()
_VC_LIST_CACHE: dict[str, tuple[float, list[dict]]] = {}
_VC_STILLS_CACHE: dict[str, tuple[float, list[dict]]] = {}
_CONTRAST_CACHE: dict[str, tuple[float, dict]] = {}
_PORTRAIT_DHASH: dict[str, int] = {}


def _is_dead_img(url: str) -> bool:
    with _DEAD_IMG_LOCK:
        ts = _DEAD_IMG_CACHE.get(url)
        if ts is None:
            return False
        if time.time() - ts > 3600.0:
            _DEAD_IMG_CACHE.pop(url, None)
            return False
        return True


def _mark_dead_img(url: str) -> None:
    with _DEAD_IMG_LOCK:
        if len(_DEAD_IMG_CACHE) > 2000:
            _DEAD_IMG_CACHE.clear()
        _DEAD_IMG_CACHE[url] = time.time()


def _calc_dhash_pil(im) -> int:
    """计算 64-bit dHash（9x8 灰度水平梯度），<0.5ms，用于跨源写真视觉去重。"""
    try:
        g = im.convert("L").resize((9, 8))
        px = list(g.getdata())
        h = 0
        bit = 0
        for row in range(8):
            off = row * 9
            for col in range(8):
                if px[off + col] > px[off + col + 1]:
                    h |= (1 << bit)
                bit += 1
        return h
    except Exception:
        return 0


def _dhash_hamming(a: int, b: int) -> int:
    if not a or not b:
        return 64
    return (a ^ b).bit_count()


def _dhash_of_file(path: str) -> int:
    if not path or not os.path.isfile(path):
        return 0
    hit = _PORTRAIT_DHASH.get(path)
    if hit is not None:
        return hit
    try:
        from PIL import Image
        with Image.open(path) as im:
            dh = _calc_dhash_pil(im)
        if dh:
            if len(_PORTRAIT_DHASH) > 8000:
                _PORTRAIT_DHASH.clear()
            _PORTRAIT_DHASH[path] = dh
        return dh
    except Exception:
        return 0


def _canon_gravure_key(u: str) -> str:
    s = (u or "").strip()
    if not s:
        return ""
    # 归一化 gfriends 的 jsdelivr 与 raw.githubusercontent 路径，避免同文件双源重复
    m = re.search(r"/Content/(.+?)(?:\?.*)?$", s)
    if m:
        return "gf:" + urllib.parse.unquote(m.group(1)).lower()
    return s.split("?", 1)[0].lower()


def _invalidate_vc_cache() -> None:
    _VC_LIST_CACHE.clear()
    _VC_STILLS_CACHE.clear()


def _amane_upstream_token() -> str:
    amane_data = os.environ.get("AMANE_DATA", "/amane-data")
    for fn in ("image_token", "token", "api_token"):
        p = os.path.join(amane_data, fn)
        if os.path.isfile(p):
            try:
                t = open(p, "r", encoding="utf-8").read().strip()
                if t:
                    return t
            except OSError:
                pass
    return ""


def _fetch_local_image_bytes(raw_path: str, timeout: float = 4.5) -> bytes:
    """读取 amane 剧照/封面字节：优先本地文件 → amane-user 自身 imgcache → 上游 /api/resources → 外链（带标准浏览器头）。"""
    s = str(raw_path or "").strip()
    if not s:
        return b""
    if s.startswith("http") and _is_dead_img(s):
        return b""
    amane_data = os.environ.get("AMANE_DATA", "/amane-data")
    rel = s.lstrip("/")
    for cand in (
        s if os.path.isfile(s) else "",
        os.path.join(amane_data, rel),
        os.path.join(amane_data, "images", rel),
    ):
        if cand and os.path.isfile(cand):
            try:
                return open(cand, "rb").read()
            except OSError:
                pass
    # 通过 amane-user 本地 /img 代理或上游 /api/resources 拉图
    try:
        hdrs = {"User-Agent": _IMG_UA, "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
        if s.startswith("http"):
            url = s
            if "jdbstatic.com" in s:
                hdrs["Referer"] = "https://javdb.com/"
            elif "dmm.co.jp" in s:
                hdrs["Referer"] = "https://www.dmm.co.jp/"
            elif "javbus.com" in s:
                hdrs["Referer"] = "https://www.javbus.com/"
            elif "wikimedia.org" in s or "wikipedia.org" in s:
                # Wikimedia 强制要求标准应用标识 UA；Special:FilePath 追加 ?width=600 拉取轻缩略图，避免 8MB 原图超时黑图
                hdrs["User-Agent"] = "AmaneMediaLibrary/3.0 (https://github.com/amane-harmony; personal-library)"
                if "/Special:FilePath/" in url and "width=" not in url:
                    sep = "&" if "?" in url else "?"
                    url = f"{url}{sep}width=600"
        else:
            base = os.environ.get("AMANE_BASE", "http://127.0.0.1:8000").rstrip("/")
            url = f"{base}/{rel}"
            tok = _amane_upstream_token()
            if tok:
                hdrs["Authorization"] = f"Bearer {tok}"
                sep = "&" if "?" in url else "?"
                url = f"{url}{sep}token={tok}"
        req = urllib.request.Request(url, headers=hdrs, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            if len(data) < 256:
                if s.startswith("http"):
                    _mark_dead_img(s)
                return b""
            return data
    except urllib.error.HTTPError as he:
        if s.startswith("http") and he.code in (403, 404, 410):
            _mark_dead_img(s)
        return b""
    except Exception:
        return b""


def _parse_stills_col(raw: str) -> list[str]:
    """解析 amane.db 的 extrafanart_urls / poster_urls（JSON dict-of-lists 或 list）。
    强制将本地资源路径（/api/resources/... 或本地路径）排在远程 http URL 之前，
    彻底杜绝优先挑到 DNS 不可达或超时的外链导致拉图失败。
    """
    if not raw:
        return []
    s = str(raw).strip()
    out: list[str] = []
    if s.startswith("{") or s.startswith("["):
        try:
            obj = json.loads(s)
            if isinstance(obj, list):
                for x in obj:
                    if isinstance(x, str) and x.strip():
                        out.append(x.strip())
            elif isinstance(obj, dict):
                # 优先 local / disk 类本地源，再取其余源
                keys = sorted(obj.keys(), key=lambda k: (0 if str(k).lower() in ("local", "disk", "emby", "file") else 1, str(k)))
                for k in keys:
                    v = obj[k]
                    if isinstance(v, list):
                        for x in v:
                            if isinstance(x, str) and x.strip():
                                out.append(x.strip())
                    elif isinstance(v, str) and v.strip():
                        out.append(v.strip())
        except Exception:
            out = [x.strip() for x in re.split(r"[,\n;|]+", s) if x.strip()]
    else:
        out = [x.strip() for x in re.split(r"[,\n;|]+", s) if x.strip()]
    if not out:
        return []
    local_u = [u for u in out if not u.startswith("http")]
    remote_u = [u for u in out if u.startswith("http")]
    return list(dict.fromkeys(local_u + remote_u))


_GF_CACHE: dict = {"at": 0.0, "by_name": {}}
_GF_CDN = "https://cdn.jsdelivr.net/gh/gfriends/gfriends@master/Content"


def _gfriends_urls_for(name: str, aliases: list[str] | None = None, limit: int = 16) -> list[str]:
    """读取 /data/gfriends-index.json（32,000+ 演员），自动按演员主名 + 别名命中写真 URL。"""
    import urllib.parse
    now = time.time()
    if not _GF_CACHE["by_name"] or now - _GF_CACHE["at"] > 3600.0:
        idx_path = os.path.join(os.environ.get("DATA_DIR", "/data"), "gfriends-index.json")
        if os.path.isfile(idx_path):
            try:
                data = json.load(open(idx_path, encoding="utf-8"))
                by_name: dict[str, list[str]] = {}
                for comp, files in (data.get("Content") or {}).items():
                    if not isinstance(files, dict):
                        continue
                    for k, real in files.items():
                        if not isinstance(real, str):
                            continue
                        stem = os.path.splitext(str(k))[0]
                        tail = stem.rsplit("-", 1)
                        nm = tail[0] if len(tail) == 2 and tail[1].isdigit() else stem
                        url = f"{_GF_CDN}/{urllib.parse.quote(comp)}/{urllib.parse.quote(real.split('?')[0])}"
                        by_name.setdefault(nm, []).append(url)
                _GF_CACHE["by_name"] = by_name
                _GF_CACHE["at"] = now
            except Exception:
                pass
    by_name = _GF_CACHE["by_name"]
    if not by_name:
        return []
    out: list[str] = []
    seen: set[str] = set()
    names = [name.strip()] + [a.strip() for a in (aliases or []) if a and a.strip() != name.strip()]
    for nm in names:
        if not nm:
            continue
        hits = list(by_name.get(nm, []))
        if not hits:
            key = nm.replace(" ", "")
            for k, v in by_name.items():
                if k.replace(" ", "") == key:
                    hits = list(v)
                    break
        for u in hits:
            if u not in seen:
                seen.add(u)
                out.append(u)
                if len(out) >= limit:
                    return out
    return out


def _first_img(raw: str) -> str:
    arr = _parse_stills_col(raw)
    return arr[0] if arr else ""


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


_RE_COMPILATION = re.compile(r"(BEST|総集編|ベスト|4時間|8時間|12時間|COMPLETE|BOX|オムニバス|全\d+タイトル)", re.IGNORECASE)
# 光面（正面写真墙）严禁露骨/泳装/内衣/全裸/泡泡浴/精油类封面或剧照混入
_RE_NSFW_COVER_CUE = re.compile(
    r"(全裸|ヌード|泡姫|ソープ|ローション|オイル|エステ|マッサージ|水着|ビキニ|ランジェリー|下着|緊縛|拘束|裸エプロン|"
    r"露出|凌辱|レイプ|ハメ撮り|無修正|ノーブラ|ノーパン|混浴|露天風呂|風呂|温泉|パンスト破|食い込み|透け|おっぱい|乳首|パイパン|"
    r"巨乳揉み|パイズリ|フェラ|ぶっかけ|顔射|潮吹き|拘束|SM|監禁|輪姦|アナル|痴漢|盗撮)",
    re.IGNORECASE,
)
_PORTRAIT_METRICS: dict[str, tuple[str, float, float, float, float]] = {}


def _parse_json_list_str(raw: str) -> list[str]:
    if not raw:
        return []
    s = str(raw).strip()
    if s.startswith("["):
        try:
            arr = json.loads(s)
            return [str(x).strip() for x in arr if isinstance(x, str) and x.strip()]
        except Exception:
            pass
    return [x.strip() for x in re.split(r"[,，、;/|]+", s) if x.strip()]


def _infer_persona_tags(title: str, tags_str: str, plot: str = "", actors_str: str = "") -> list[str]:
    """精准人设归类：
      1. 剔除多人拼盘（>=4人）与合集/BEST，避免其他演员造型污染本演员衣橱；
      2. 仅依据官方标签（精确/紧匹配，权重 3.0）与标题强人设词（权重 2.0），绝不拿泛剧情 plot 乱猜；
      3. 单部影片仅归入得分最高的 1-2 个主造型，显著提升纯净度。
    """
    if _RE_COMPILATION.search(title or ""):
        return []
    actors_list = _parse_json_list_str(actors_str)
    if len(actors_list) >= 4:
        return []
    tag_list = _parse_json_list_str(tags_str)
    tag_lows = [t.lower() for t in tag_list]
    title_low = (title or "").lower()

    scored: list[tuple[float, str]] = []
    for prof in WARDROBE_PROFILES:
        sc = 0.0
        for kw in prof["tags"]:
            kl = kw.lower()
            for tl in tag_lows:
                if tl == kl or (len(kl) >= 2 and kl in tl and len(tl) <= len(kl) + 4):
                    sc += 3.0
                    break
        for kw in prof["title_kw"]:
            if kw.lower() in title_low:
                sc += 2.0
                break
        if sc >= 2.0:
            scored.append((sc, prof["name"]))
    scored.sort(key=lambda x: -x[0])
    return [name for _, name in scored[:2]]


def _warm_stills_worker(limit: int = 80, mode: str = "batch") -> dict:
    """高并发（10 线程）后台剧照视觉向量预热：跳过 NOW PRINTING 占位图，实时统计速率与预计剩余时间。"""
    global _WARMING
    from concurrent.futures import ThreadPoolExecutor, as_completed
    _WARM_STOP.clear()
    now = A.now_iso()
    t_start = time.time()
    done_mids: set[int] = set()
    try:
        with A.user_db() as conn:
            for r in conn.execute("SELECT DISTINCT metadata_id FROM still_attrs WHERE vec_blob IS NOT NULL AND length(vec_blob) > 0").fetchall():
                done_mids.add(int(r["metadata_id"]))
            for r in conn.execute("SELECT metadata_id FROM vision_warm_skip").fetchall():
                done_mids.add(int(r["metadata_id"]))
    except Exception:
        pass

    processed = 0
    stills_done = 0
    target = 100000 if mode == "all" else limit
    _WARM_STATE.update({
        "running": True, "mode": mode, "processed_films": 0,
        "processed_stills": 0, "target_films": limit if mode != "all" else 0,
        "current_number": "", "stills_per_sec": 0.0, "eta_sec": 0, "elapsed_sec": 0,
        "started_at": now, "finished_at": "",
    })

    def _process_one_film(r: dict) -> tuple[int, str, list[tuple]]:
        if _WARM_STOP.is_set():
            return int(r["id"]), str(r.get("number") or ""), []
        mid = int(r["id"])
        num = str(r.get("number") or "")
        stills = _parse_stills_col(r["extrafanart_urls"] or "")
        if not stills:
            fb = _first_img(r["thumb_urls"] or "") or _first_img(r["poster_urls"] or "")
            if fb:
                stills = [fb]
        if not stills:
            return mid, num, []
        cues = _film_outfit_cues(str(r["title"] or ""), str(r["tags"] or ""))
        prev_vecs: list[tuple[str, list[float]]] = []
        batch_rows: list[tuple] = []
        fail_streak = 0
        for s_idx, raw_u in enumerate(stills[:6]):
            if _WARM_STOP.is_set():
                break
            if _STILL_PROBE_MEM.get(raw_u) is False:
                if s_idx == 0:
                    break  # 首张即为已知占位图/死链，整片早停不浪费 5 次请求
                continue
            pub = A.public_image(raw_u)
            if not pub:
                continue
            sk = _still_key(mid, pub)
            img_b = _fetch_local_image_bytes(raw_u, timeout=3.2)
            if not img_b or _is_placeholder_bytes(img_b):
                with _STILL_PROBE_LOCK:
                    _STILL_PROBE_MEM[raw_u] = False
                fail_streak += 1
                if s_idx == 0 or fail_streak >= 2:
                    break  # 首张 NOW PRINTING 或连续 2 张不可达直接早停
                continue
            fail_streak = 0
            vec, clean, mood, vtags = _extract_visual_features(img_b)
            box_s, pscore, gfeats = _detect_person_and_garment(img_b)
            skin_r = float(gfeats.get("skin", 0.0)) if gfeats else 0.0
            outfits = [n for n, _ in _still_outfit_matches(gfeats, vtags, cues)]
            dup_of = ""
            if vec:
                for psk, pvec in prev_vecs:
                    if _cosine(vec, pvec) > 0.96:
                        dup_of = psk
                        break
                if not dup_of:
                    prev_vecs.append((sk, vec))
            sem_blob = None
            if _siglip_active():
                sv = _SIGLIP.encode_image_bytes(img_b)
                if sv is not None:
                    sem_blob = _SIGLIP.pack_sem_vec(sv)
            batch_rows.append((
                sk, mid, pub, clean, mood,
                json.dumps(outfits, ensure_ascii=False),
                json.dumps(vtags, ensure_ascii=False),
                dup_of, _pack_vec(vec), A.now_iso(), box_s,
                json.dumps(outfits, ensure_ascii=False), pscore, skin_r, sem_blob,
            ))
        return mid, num, batch_rows

    try:
        with A.amane_db() as conn:
            fetch_lim = 12000 if mode == "all" else max(limit * 6, 600)
            rows = conn.execute(
                "SELECT id, number, title, tags, extrafanart_urls, thumb_urls, poster_urls "
                "FROM metadata WHERE extrafanart_urls IS NOT NULL AND extrafanart_urls != '' AND extrafanart_urls != '{}' "
                "ORDER BY id DESC LIMIT ?",
                (fetch_lim,),
            ).fetchall()
        pending_rows = [dict(r) for r in rows if int(r["id"]) not in done_mids]
        if mode != "all":
            pending_rows = pending_rows[:limit]
        total_t = len(pending_rows)
        _WARM_STATE["target_films"] = total_t

        # 分块 20 部并发提交（10 线程同时拉图与提特征），每完成一批即落库更新进度，支持随时秒停
        chunk_sz = 20
        with ThreadPoolExecutor(max_workers=10) as ex:
            for ci in range(0, total_t, chunk_sz):
                if _WARM_STOP.is_set() or processed >= target:
                    break
                chunk = pending_rows[ci: ci + chunk_sz]
                futs = [ex.submit(_process_one_film, r) for r in chunk]
                write_buf: list[tuple] = []
                skip_buf: list[tuple] = []
                for fut in as_completed(futs):
                    if _WARM_STOP.is_set():
                        break
                    try:
                        f_mid, num, b_rows = fut.result()
                    except Exception:
                        continue
                    processed += 1
                    if b_rows:
                        write_buf.extend(b_rows)
                        stills_done += len(b_rows)
                    else:
                        skip_buf.append((f_mid, "no_valid_stills", A.now_iso()))
                    elapsed = max(0.2, time.time() - t_start)
                    sps = round(stills_done / elapsed, 2)
                    fps = processed / elapsed
                    rem_films = max(0, total_t - processed)
                    eta = int(rem_films / fps) if fps > 0.01 else 0
                    _WARM_STATE.update({
                        "processed_films": processed,
                        "processed_stills": stills_done,
                        "current_number": num,
                        "stills_per_sec": sps,
                        "elapsed_sec": int(elapsed),
                        "eta_sec": eta,
                    })
                if write_buf or skip_buf:
                    try:
                        with A.user_db() as conn:
                            if write_buf:
                                conn.executemany(
                                    "INSERT OR REPLACE INTO still_attrs(still_key, metadata_id, url, clean_score, mood_score, "
                                    "persona_tags_json, visual_tags_json, dup_of, vec_blob, updated_at, crop_box, outfit_tags_json, person_score, skin_ratio, sem_vec_blob) "
                                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                    write_buf,
                                )
                                _invalidate_sem_cache()
                            if skip_buf:
                                conn.executemany(
                                    "INSERT OR REPLACE INTO vision_warm_skip(metadata_id, reason, checked_at) VALUES(?,?,?)",
                                    skip_buf,
                                )
                            conn.commit()
                    except Exception:
                        pass
    finally:
        with _WARM_LOCK:
            _WARMING = False
        _WARM_STATE["running"] = False
        _WARM_STATE["finished_at"] = A.now_iso()
        _invalidate_vc_cache()
        if stills_done > 0:
            _sync_emergent_channels(force=True)
    return {"processed_films": processed, "processed_stills": stills_done}


def _portrait_cache_dir() -> str:
    d = os.path.join(os.environ.get("DATA_DIR", "/data"), "portrait_cache")
    os.makedirs(d, exist_ok=True)
    return d


def _detect_person_and_garment(img_bytes: bytes) -> tuple[str, float, dict]:
    """单容器剧照/封面人物主体定位 + 2:3 竖版框选 + 人物衣着视觉特征提取（Pillow + NumPy）。
    返回: (crop_box_str 'x0,y0,x1,y1', person_score 0..1, garment_feats dict)
    """
    try:
        from PIL import Image
        import numpy as np
    except Exception:
        return "0.18,0.0,0.82,1.0", 0.5, {}
    try:
        im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        W, H = im.size
        if W < 80 or H < 80:
            return "0.0,0.0,1.0,1.0", 0.1, {}
        sw, sh = 128, max(64, min(128, int(round(128 * H / float(W)))))
        small = im.resize((sw, sh), Image.Resampling.BILINEAR)
        rgb255 = np.asarray(small, dtype=np.float32)
        rgb = rgb255 / 255.0
        R, G, B = rgb255[:, :, 0], rgb255[:, :, 1], rgb255[:, :, 2]
        mx = np.maximum(np.maximum(R, G), B)
        mn = np.minimum(np.minimum(R, G), B)
        ycbcr = np.asarray(small.convert("YCbCr"), dtype=np.float32)
        Y, cb, cr = ycbcr[:, :, 0], ycbcr[:, :, 1], ycbcr[:, :, 2]
        luma = Y / 255.0

        # 1. 校准版 Kovac RGB + 紧缩 YCbCr 真实肤色掩码（彻底排除米黄墙面/木地板/暖灯/白衬衫误判！）
        skin = (
            (R > 105) & (G > 50) & (B > 30) &
            (R > G) & (G > B) &
            ((R - G) >= 12) & ((R - G) <= 75) &
            ((mx - mn) >= 18) & ((mx - mn) <= 125) &
            (cb >= 86) & (cb <= 123) &
            (cr >= 136) & (cr <= 168) &
            (Y >= 60) & (Y <= 235)
        ).astype(np.float32)
        gx = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1]))
        gy = np.abs(np.diff(luma, axis=0, prepend=luma[:1, :]))
        edge = np.clip((gx + gy) * 3.0, 0.0, 1.0)
        ys = np.linspace(0.0, 1.0, sh, dtype=np.float32)[:, None]
        head_prior = np.exp(-((ys - 0.30) ** 2) / 0.10)  # 脸/肩典型高度带
        sal = skin * (1.6 + 1.4 * head_prior) + edge * 0.45 * (0.6 + 0.6 * head_prior)

        # 2. 按目标 2:3 竖版框宽做水平滑动窗口，精确锁住人物主体中心（横版封面右半人物也能自动框正！）
        target_ratio = 2.0 / 3.0
        src_ratio = W / float(H)
        if src_ratio > target_ratio * 1.04:
            box_w_norm = min(1.0, target_ratio / src_ratio)
            win_w = max(8, int(round(sw * box_w_norm)))
            col_e = sal.mean(axis=0)
            csum = np.concatenate([[0.0], np.cumsum(col_e)])
            win_scores = csum[win_w:] - csum[:-win_w]
            # 对略靠近中心/黄金分割位给微小平局偏好
            centers = (np.arange(len(win_scores)) + win_w * 0.5) / float(sw)
            # DMM 横版封面常见人物在右侧 0.65，普通剧照常见 0.35~0.65，均不惩罚
            tie = 1.0 - 0.08 * np.abs(centers - 0.52)
            best_x = int(np.argmax(win_scores * tie))
            x0 = best_x / float(sw)
            x1 = min(1.0, (best_x + win_w) / float(sw))
            y0, y1 = 0.0, 1.0
        elif src_ratio < target_ratio * 0.92:
            # 极细长竖图：按 2:3 垂直滑窗偏上锁人头+上身
            box_h_norm = min(1.0, src_ratio / target_ratio)
            win_h = max(8, int(round(sh * box_h_norm)))
            row_e = sal.mean(axis=1)
            rsum = np.concatenate([[0.0], np.cumsum(row_e)])
            win_scores = rsum[win_h:] - rsum[:-win_h]
            best_y = int(np.argmax(win_scores))
            x0, x1 = 0.0, 1.0
            y0 = best_y / float(sh)
            y1 = min(1.0, (best_y + win_h) / float(sh))
        else:
            x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0

        # 3. 提取框内人物区域的皮肤占比与衣着视觉特征（上身衣着区 + 下身区 + 场景氛围）
        ix0, ix1 = max(0, int(x0 * sw)), min(sw, max(1, int(x1 * sw)))
        iy0, iy1 = max(0, int(y0 * sh)), min(sh, max(1, int(y1 * sh)))
        crop_rgb = rgb[iy0:iy1, ix0:ix1]
        crop_skin = skin[iy0:iy1, ix0:ix1]
        crop_luma = luma[iy0:iy1, ix0:ix1]
        crop_edge = edge[iy0:iy1, ix0:ix1]

        skin_ratio = float(np.mean(crop_skin))
        upper_skin = float(np.mean(crop_skin[: max(1, crop_skin.shape[0] // 2), :]))
        ch_s, cw_s = crop_skin.shape[0], crop_skin.shape[1]
        # 躯干/身体区（排除顶部 30% 脸部自然肤色带）+ 2x3 局部最高肤色块：精准区分穿好衣服特写与裸露 NSFW
        ty0, ty1 = int(ch_s * 0.30), max(int(ch_s * 0.92), 1)
        tx0, tx1 = int(cw_s * 0.14), max(int(cw_s * 0.86), 1)
        body_slice = crop_skin[ty0:ty1, tx0:tx1] if ty1 > ty0 and tx1 > tx0 else crop_skin
        torso_skin = float(np.mean(body_slice)) if body_slice.size > 0 else skin_ratio
        max_block_skin = torso_skin
        bh = max(1, body_slice.shape[0] // 2)
        bw = max(1, body_slice.shape[1] // 3)
        for bi in range(2):
            for bj in range(3):
                blk = body_slice[bi * bh: min(body_slice.shape[0], (bi + 1) * bh), bj * bw: min(body_slice.shape[1], (bj + 1) * bw)]
                if blk.size > 0:
                    bv = float(np.mean(blk))
                    if bv > max_block_skin:
                        max_block_skin = bv
        edge_mean = float(np.mean(crop_edge))
        # 人物清晰度/存在感评分：有合理肤色占比且画面有足够细节
        if skin_ratio < 0.025 or edge_mean < 0.04:
            person_score = 0.18
        elif skin_ratio > 0.82:
            person_score = 0.42
        else:
            person_score = min(1.0, 0.48 + min(0.32, upper_skin * 1.4) + min(0.22, edge_mean * 1.2))

        # 4. 非皮肤衣着像素特征（上身 25%~72% 高度、下身 65%~98% 高度）
        ch = crop_rgb.shape[0]
        torso = crop_rgb[int(ch * 0.24): max(int(ch * 0.72), 1), :]
        torso_sk = crop_skin[int(ch * 0.24): max(int(ch * 0.72), 1), :] < 0.5
        lower = crop_rgb[int(ch * 0.62):, :]
        lower_sk = crop_skin[int(ch * 0.62):, :] < 0.5

        hsv_all = np.asarray(small.convert("HSV"), dtype=np.float32) / 255.0
        crop_hsv = hsv_all[iy0:iy1, ix0:ix1]
        t_hsv = crop_hsv[int(ch * 0.24): max(int(ch * 0.72), 1), :]

        def _ratio(mask_arr, cond_arr) -> float:
            denom = float(np.sum(mask_arr))
            if denom < 5:
                return 0.0
            return float(np.sum(mask_arr & cond_arr)) / denom

        t_luma = 0.299 * torso[:, :, 0] + 0.587 * torso[:, :, 1] + 0.114 * torso[:, :, 2]
        l_luma = 0.299 * lower[:, :, 0] + 0.587 * lower[:, :, 1] + 0.114 * lower[:, :, 2]

        torso_white = _ratio(torso_sk, (t_luma > 0.74) & (t_hsv[:, :, 1] < 0.18))
        torso_dark = _ratio(torso_sk, t_luma < 0.26)
        torso_navy = _ratio(torso_sk, (t_hsv[:, :, 0] > 0.52) & (t_hsv[:, :, 0] < 0.74) & (t_hsv[:, :, 1] > 0.22) & (t_luma < 0.58))
        torso_red_warm = _ratio(torso_sk, ((t_hsv[:, :, 0] < 0.11) | (t_hsv[:, :, 0] > 0.88)) & (t_hsv[:, :, 1] > 0.34))
        lower_dark = _ratio(lower_sk, l_luma < 0.24)
        global_bright = float(np.mean(crop_luma > 0.72))
        global_dark = float(np.mean(crop_luma < 0.24))
        warm_bg = float(np.mean(crop_rgb[:, :, 0] > crop_rgb[:, :, 2] + 0.08))
        cool_bg = float(np.mean(crop_rgb[:, :, 2] > crop_rgb[:, :, 0] + 0.06))
        sat_mean = float(np.mean(crop_hsv[:, :, 1]))

        feats = {
            "skin": round(skin_ratio, 3),
            "torso_skin": round(torso_skin, 3),
            "max_block_skin": round(max_block_skin, 3),
            "t_white": round(torso_white, 3),
            "t_dark": round(torso_dark, 3),
            "t_navy": round(torso_navy, 3),
            "t_warm": round(torso_red_warm, 3),
            "l_dark": round(lower_dark, 3),
            "bright": round(global_bright, 3),
            "dark": round(global_dark, 3),
            "warm": round(warm_bg, 3),
            "cool": round(cool_bg, 3),
            "sat": round(sat_mean, 3),
        }
        box_s = f"{x0:.3f},{y0:.3f},{x1:.3f},{y1:.3f}"
        return box_s, round(person_score, 3), feats
    except Exception:
        return "0.18,0.0,0.82,1.0", 0.5, {}


def _still_outfit_matches(feats: dict, vtags: list[str], film_cues: dict[str, float]) -> list[tuple[str, float]]:
    """严格双门控剧照/封面造型判断（彻底剔除脱衣后期剧照与纯色误猜）：
      1. 衣着完整度门控：非泳装造型要求画面肤色占比 <= 0.36（排除已换装/大面积裸露的后期剧照）；
      2. 必须有影片级官方造型线索，并叠加单张剧照自身的人物框内衣着与光影视觉校验；
      3. 仅保留高置信度命中的单张剧照/封面。
    """
    if not film_cues:
        return []
    if not feats:
        return [(k, v * 0.6) for k, v in film_cues.items() if v >= 2.5][:1]

    tw = feats.get("t_white", 0.0)
    td = feats.get("t_dark", 0.0)
    tn = feats.get("t_navy", 0.0)
    tr = feats.get("t_warm", 0.0)
    ld = feats.get("l_dark", 0.0)
    br = feats.get("bright", 0.0)
    dk = feats.get("dark", 0.0)
    wm = feats.get("warm", 0.0)
    cl = feats.get("cool", 0.0)
    sk = feats.get("skin", 0.0)
    st = feats.get("sat", 0.0)

    vis: dict[str, float] = {
        "职场 OL": (0.85 if (td > 0.24 and tw > 0.12) else 0.0) + (0.45 if cl > 0.22 else 0.0) + (0.35 if td > 0.32 else 0.0),
        "清纯制服": (0.95 if (tw > 0.22 and (tn > 0.08 or td > 0.16)) else 0.0) + (0.45 if br > 0.26 else 0.0),
        "眼镜知性": (0.75 if (sk >= 0.06 and sk <= 0.32 and (tw > 0.16 or td > 0.18)) else 0.0),
        "和服浴衣": (1.05 if (tr > 0.22 and wm > 0.38 and st > 0.28) else 0.0) + (0.35 if wm > 0.50 else 0.0),
        "黑丝高跟": (1.10 if (ld > 0.32 and sk >= 0.06) else 0.0) + (0.45 if dk > 0.28 else 0.0),
        "白衣护士": (1.15 if (tw > 0.36 and br > 0.30) else 0.0),
        "女教师": (0.80 if (td > 0.20 and tw > 0.16) else 0.0) + (0.30 if br > 0.20 else 0.0),
        "人妻居家": (0.95 if (wm > 0.42 and br > 0.16 and dk < 0.35) else 0.0),
        "运动活力": (0.85 if ((tn > 0.18 or tw > 0.20) and st > 0.26) else 0.0),
        "搜查特工": (1.00 if (td > 0.42 and dk > 0.34) else 0.0),
        "女仆扮装": (0.90 if ((tr > 0.20 or (td > 0.26 and tw > 0.22)) and st > 0.30) else 0.0),
        "泳装假日": (1.15 if (sk > 0.26 and br > 0.26) else 0.0),
    }

    matched: list[tuple[str, float]] = []
    for prof in WARDROBE_PROFILES:
        pname = prof["name"]
        c_sc = film_cues.get(pname, 0.0)
        if c_sc < 1.5:
            continue
        # 衣着完整度门控：除泳装外，肤色占比过高（>0.36）说明已不在着装状态，直接剔除！
        if pname != "泳装假日" and sk > 0.36:
            continue
        v_sc = vis.get(pname, 0.0)
        if c_sc >= 2.5 and v_sc >= 0.35:
            matched.append((pname, round(c_sc * 0.8 + v_sc * 1.15, 3)))
        elif c_sc >= 4.0 and sk <= 0.30:
            matched.append((pname, round(c_sc * 0.65 + v_sc * 0.6, 3)))
    matched.sort(key=lambda x: -x[1])
    return matched[:1]


def _film_outfit_cues(title: str, tags_str: str) -> dict[str, float]:
    """轻量影片线索字典（仅作剧照视觉判断的交叉校准，不再单独决定归类）。"""
    tag_lows = [t.lower() for t in _parse_json_list_str(tags_str)]
    title_low = (title or "").lower()
    out: dict[str, float] = {}
    for prof in WARDROBE_PROFILES:
        sc = 0.0
        for kw in prof["tags"]:
            kl = kw.lower()
            for tl in tag_lows:
                if tl == kl or (len(kl) >= 2 and kl in tl and len(tl) <= len(kl) + 4):
                    sc += 2.5
                    break
        for kw in prof["title_kw"]:
            if kw.lower() in title_low:
                sc += 1.5
                break
        if sc > 0:
            out[prof["name"]] = sc
    return out


def _portrait_url(raw_src: str, box_s: str = "", raw_mode: bool = False) -> str:
    import urllib.parse
    q = f"src={urllib.parse.quote(raw_src, safe='')}"
    if raw_mode:
        q += "&mode=raw"
    elif box_s:
        q += f"&box={urllib.parse.quote(box_s, safe=',')}"
    return f"/api/user/vision/portrait?{q}"


def route_vision_portrait(handler, query, *_):
    """GET /api/user/vision/portrait?src=<raw_url>&box=<x0,y0,x1,y1>&mode=crop|raw
    通过 NAS 内网代理读取任意图片（含 GitHub/Wikimedia 写真与 DMM/JavDB 剧照，杜绝手机端黑图），
    默认智能裁切为 2:3 竖版人物特写，mode=raw 时保留原构图直出，带本地磁盘缓存。
    """
    src = (query.get("src") or [""])[0].strip()
    box_q = (query.get("box") or [""])[0].strip()
    mode = (query.get("mode") or ["crop"])[0].strip().lower()
    if not src:
        return handler._error(400, "src 必填")
    cache_key = hashlib.md5(f"{mode}|{src}|{box_q}".encode("utf-8", errors="ignore")).hexdigest()
    cpath = os.path.join(_portrait_cache_dir(), f"{cache_key}.jpg")
    if os.path.isfile(cpath):
        data = open(cpath, "rb").read()
        handler.send_response(200)
        handler.send_header("Content-Type", "image/jpeg")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Cache-Control", "public, max-age=604800")
        handler.end_headers()
        handler.wfile.write(data)
        return

    raw_bytes = _fetch_local_image_bytes(src, timeout=8.0)
    if not raw_bytes:
        return handler._error(404, "原图不可读")

    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        W, H = im.size
        if mode == "raw":
            im.thumbnail((720, 1080), Image.Resampling.LANCZOS)
            cropped = im
        else:
            if not box_q:
                box_q, _, _ = _detect_person_and_garment(raw_bytes)
            parts = [float(p) for p in box_q.split(",")]
            if len(parts) == 4:
                x0, y0, x1, y1 = parts
            else:
                x0, y0, x1, y1 = 0.18, 0.0, 0.82, 1.0
            px0 = max(0, min(W - 2, int(round(x0 * W))))
            py0 = max(0, min(H - 2, int(round(y0 * H))))
            px1 = max(px0 + 2, min(W, int(round(x1 * W))))
            py1 = max(py0 + 2, min(H, int(round(y1 * H))))
            cropped = im.crop((px0, py0, px1, py1))
            cropped.thumbnail((420, 630), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        cropped.save(buf, format="JPEG", quality=86, optimize=True)
        out_bytes = buf.getvalue()
        try:
            with open(cpath, "wb") as f:
                f.write(out_bytes)
        except OSError:
            pass
        handler.send_response(200)
        handler.send_header("Content-Type", "image/jpeg")
        handler.send_header("Content-Length", str(len(out_bytes)))
        handler.send_header("Cache-Control", "public, max-age=604800")
        handler.end_headers()
        handler.wfile.write(out_bytes)
    except Exception as exc:
        return handler._error(500, f"裁切失败: {exc}")


# ---- 路由 1：演员「人设衣橱」GET /api/user/actors/{id}/wardrobe --------------

def _analyze_actor_stills_batch(films: list[dict], max_new: int = 24, time_budget: float = 12.0, aid: int = 0) -> dict[str, dict]:
    """并发按需对演员的剧照与封面做单张视觉分析+人物框选+造型归类，并缓存进 still_attrs。
    带严格 time_budget 上限，保证 HTTP 请求永不超时。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    mids = [int(f["id"]) for f in films]
    attr_by_url: dict[str, dict] = {}
    if mids:
        try:
            ph = ",".join("?" for _ in mids)
            with A.user_db() as conn:
                for r in conn.execute(
                    f"SELECT still_key, metadata_id, url, clean_score, mood_score, dup_of, crop_box, outfit_tags_json, person_score "
                    f"FROM still_attrs WHERE metadata_id IN ({ph})",
                    mids,
                ).fetchall():
                    attr_by_url[str(r["url"])] = dict(r)
        except Exception:
            pass

    tasks: list[tuple[int, str, str, dict[str, float]]] = []
    for f in films:
        if len(tasks) >= max_new:
            break
        mid = int(f["id"])
        if _RE_COMPILATION.search(str(f.get("title") or "")):
            continue
        if len(_parse_json_list_str(str(f.get("actors") or ""))) >= 4:
            continue
        cues = _film_outfit_cues(str(f.get("title") or ""), str(f.get("tags") or ""))
        cands: list[str] = []
        pos = _first_img(f.get("poster_urls") or "")
        fan = _first_img(f.get("thumb_urls") or "")
        if pos:
            cands.append(pos)
        if fan and fan != pos:
            cands.append(fan)
        for su in _parse_stills_col(f.get("extrafanart_urls") or "")[:3]:
            if su and su not in cands:
                cands.append(su)
        for raw_u in cands:
            if len(tasks) >= max_new:
                break
            pub = A.public_image(raw_u)
            if not pub:
                continue
            prev = attr_by_url.get(pub)
            if prev and (prev.get("crop_box") or float(prev.get("person_score") or 0) > 0):
                continue
            tasks.append((mid, raw_u, pub, cues))

    if not tasks:
        return attr_by_url

    now = A.now_iso()
    deadline = time.time() + max(0.5, time_budget)

    def _one(item: tuple[int, str, str, dict[str, float]]):
        mid, raw_u, pub, cues = item
        if time.time() > deadline:
            return None
        img_b = _fetch_local_image_bytes(raw_u, timeout=min(3.5, max(1.0, deadline - time.time())))
        if not img_b:
            return None
        vec, clean, mood, vtags = _extract_visual_features(img_b)
        box_s, pscore, gfeats = _detect_person_and_garment(img_b)
        skin_r = float(gfeats.get("skin", 0.0)) if gfeats else 0.0
        outfits = _still_outfit_matches(gfeats, vtags, cues)
        outfit_names = [name for name, _ in outfits]
        sk = _still_key(mid, pub)
        row_dict = {
            "still_key": sk, "metadata_id": mid, "url": pub,
            "clean_score": clean, "mood_score": mood, "dup_of": "",
            "crop_box": box_s, "outfit_tags_json": json.dumps(outfit_names, ensure_ascii=False),
            "person_score": pscore, "skin_ratio": skin_r,
        }
        db_tuple = (
            sk, mid, pub, clean, mood,
            json.dumps(outfit_names, ensure_ascii=False),
            json.dumps(vtags, ensure_ascii=False),
            "", _pack_vec(vec), now, box_s,
            json.dumps(outfit_names, ensure_ascii=False), pscore, skin_r,
        )
        return pub, row_dict, db_tuple

    new_rows: list[tuple] = []
    try:
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(_one, t) for t in tasks]
            rem = max(0.3, deadline - time.time())
            for fut in as_completed(futs, timeout=rem + 0.5):
                try:
                    res = fut.result(timeout=0.1)
                    if res is not None:
                        pub, row_dict, db_tuple = res
                        attr_by_url[pub] = row_dict
                        new_rows.append(db_tuple)
                except Exception:
                    pass
    except Exception:
        pass

    if new_rows:
        try:
            with A.user_db() as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO still_attrs("
                    "still_key, metadata_id, url, clean_score, mood_score, persona_tags_json, visual_tags_json, "
                    "dup_of, vec_blob, updated_at, crop_box, outfit_tags_json, person_score, skin_ratio"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    new_rows,
                )
                conn.commit()
        except Exception:
            pass
    if aid > 0:
        with _ACTOR_WARM_LOCK:
            _ACTOR_WARM_INFLIGHT.discard(aid)
    return attr_by_url


def _kick_actor_wardrobe_bg(aid: int, films: list[dict]) -> None:
    with _ACTOR_WARM_LOCK:
        if aid in _ACTOR_WARM_INFLIGHT:
            return
        _ACTOR_WARM_INFLIGHT.add(aid)
    threading.Thread(
        target=_analyze_actor_stills_batch,
        args=(films, 80, 40.0, aid),
        daemon=True,
        name=f"wd-{aid}",
    ).start()


def route_actor_wardrobe(handler, query, aid_s):
    """基于「单张剧照 + 封面的人物视觉框选与造型判断」构建演员人设衣橱：
    每张图独立判定人物主体框选（2:3 竖裁）与衣着造型，只要有符合造型的剧照/封面就收进来。
    """
    aid = int(aid_s)
    actor_name = ""
    films: list[dict] = []
    with A.amane_db() as conn:
        ar = conn.execute("SELECT name FROM actors WHERE id = ?", (aid,)).fetchone()
        if not ar:
            return handler._json({"ok": True, "actor_id": aid, "outfits": []})
        actor_name = str(ar["name"] or "").strip()
        try:
            rows = conn.execute(
                "SELECT m.id, m.number, m.title, m.actors, m.tags, m.extrafanart_urls, m.thumb_urls, m.poster_urls "
                "FROM metadata m JOIN metadata_actors ma ON ma.metadata_id=m.id WHERE ma.actor_id=? ORDER BY m.id DESC LIMIT 180",
                (aid,),
            ).fetchall()
        except sqlite3.Error:
            rows = conn.execute(
                "SELECT id, number, title, actors, tags, extrafanart_urls, thumb_urls, poster_urls "
                "FROM metadata WHERE actors LIKE ? ORDER BY id DESC LIMIT 180",
                (f"%{actor_name}%",),
            ).fetchall()
        films = [dict(r) for r in rows]

    # 极速首屏预算（0.45s 内最多补 4 张新图），其余全交后台线程静默补齐，绝不拖慢演员详情页进入
    attr_by_url = _analyze_actor_stills_batch(films, max_new=4, time_budget=0.45)
    if len(films) > 1:
        _kick_actor_wardrobe_bg(aid, films)

    buckets: dict[str, list[dict]] = {}
    for f in films:
        mid = int(f["id"])
        if _RE_COMPILATION.search(str(f.get("title") or "")):
            continue
        if len(_parse_json_list_str(str(f.get("actors") or ""))) >= 4:
            continue
        cues = _film_outfit_cues(str(f.get("title") or ""), str(f.get("tags") or ""))
        pos = _first_img(f.get("poster_urls") or "")
        fan = _first_img(f.get("thumb_urls") or "")
        raw_cands: list[tuple[str, bool]] = []
        if pos:
            raw_cands.append((pos, True))
        if fan and fan != pos:
            raw_cands.append((fan, True))
        # 仅取封面 + 前 3 张着装期剧照（后半段通常已换装/裸露，不再误塞进人设衣橱）
        for su in _parse_stills_col(f.get("extrafanart_urls") or "")[:3]:
            if su and su != pos and su != fan:
                raw_cands.append((su, False))

        for raw_u, is_cov in raw_cands:
            pub = A.public_image(raw_u)
            if not pub:
                continue
            att = attr_by_url.get(pub)
            if att:
                if att.get("dup_of") or float(att.get("clean_score") or 1.0) < 0.48:
                    continue
                if float(att.get("person_score") or 0.5) < 0.40:
                    continue
                try:
                    outfits_hit = json.loads(att.get("outfit_tags_json") or "[]")
                except Exception:
                    outfits_hit = []
                # 兜底过滤：只保留有影片线索支撑且着装状态正常的图
                outfits_hit = [n for n in outfits_hit if cues.get(n, 0.0) >= 1.5]
                box_s = str(att.get("crop_box") or "")
                pscore = float(att.get("person_score") or 0.65)
                clean = float(att.get("clean_score") or 0.75)
                mood = float(att.get("mood_score") or 0.55)
            else:
                # 尚未轮到后台分析时，仅允许「正式封面」走强线索占位，绝不盲塞未验剧照
                if not is_cov:
                    continue
                outfits_hit = [k for k, v in sorted(cues.items(), key=lambda kv: -kv[1]) if v >= 3.0][:1]
                box_s = ""
                pscore = 0.65
                clean = 0.75
                mood = 0.55
            if not outfits_hit:
                continue
            # 封面和剧照统一经 /api/user/vision/portrait 做 2:3 竖版人物主体框选
            p_url = _portrait_url(raw_u, box_s)
            score = pscore * 1.4 + clean * 0.6 + mood * 0.4 + (0.25 if is_cov else 0.0)
            entry = {
                "still_key": att["still_key"] if att else _still_key(mid, pub),
                "url": pub,
                "portrait_url": p_url,
                "metadata_id": mid,
                "number": str(f.get("number") or ""),
                "title": str(f.get("title") or ""),
                "score": round(score, 3),
                "is_poster": is_cov,
            }
            for pname in outfits_hit:
                buckets.setdefault(pname, []).append(entry)

    outfits = []
    for pname, slist in buckets.items():
        if not slist:
            continue
        slist.sort(key=lambda x: -x["score"])
        uniq_mids = list(dict.fromkeys([x["metadata_id"] for x in slist]))
        outfits.append({
            "name": pname,
            "count": len(slist),
            "film_count": len(uniq_mids),
            "cover": slist[0]["portrait_url"],
            "stills": slist[:30],
        })
    outfits.sort(key=lambda x: (-x["count"], -x["film_count"]))
    # Phase 5c：合并本地/外部清洗后的「精修写真」与「日常 · SNS」进人设衣橱前排
    extra_shelves: list[dict] = []
    try:
        with A.user_db() as conn:
            for src_key, shelf_name in (("gravure", "精修写真"), ("sns", "日常 · SNS")):
                prows = conn.execute(
                    "SELECT id, ratio, mood_score FROM actor_photos WHERE actor_id=? AND source=? AND face_ok=1 "
                    "ORDER BY mood_score DESC, id DESC LIMIT 24",
                    (aid, src_key),
                ).fetchall()
                if len(prows) >= 2:
                    pstills = [{
                        "still_key": f"ap_{int(pr['id'])}",
                        "url": f"/api/user/actor-photos/{int(pr['id'])}",
                        "portrait_url": f"/api/user/actor-photos/{int(pr['id'])}",
                        "metadata_id": 0,
                        "number": shelf_name,
                        "title": f"{actor_name} · {shelf_name}",
                        "score": round(float(pr["mood_score"] or 0.7), 3),
                    } for pr in prows]
                    extra_shelves.append({
                        "name": shelf_name,
                        "count": len(pstills),
                        "film_count": 0,
                        "cover": pstills[0]["url"],
                        "stills": pstills,
                    })
    except Exception:
        pass
    return handler._json({"ok": True, "actor_id": aid, "actor_name": actor_name, "outfits": (extra_shelves + outfits)[:14]})


# ---- 路由 2：视觉频道 GET/POST /api/user/visual-channels ---------------------

# 视觉氛围可选辅助词（仅当用户主动输入光影词时做轻量加权，不再作为画廊独立主题）
_VISUAL_MOOD_MAP: dict[str, tuple[str, list[str]]] = {
    "dark": ("暗调", ["暗调", "暗黑", "黑夜", "夜景", "昏暗", "阴影", "深色"]),
    "bright": ("明亮", ["明亮", "阳光", "通透", "纯白", "洁白"]),
    "warm": ("暖光", ["暖光", "暖色", "暖调", "黄昏", "日落", "复古"]),
    "cool": ("冷调", ["冷调", "冷色", "清冷", "蓝调", "冷艳"]),
    "neon": ("霓虹", ["霓虹", "赛博", "夜店", "酒吧"]),
}

# 中文互联网 NSFW 高频语义同义词组（自然语言搜索无空格自动拆解 + 跨标签/桥段/画廊展开）
_NSFW_SYNONYM_GROUPS: list[tuple[str, list[str], list[str]]] = [
    # (展示概念名, 用户可能输入的中文高频词, 数据库 tags/plot_tags 扩展匹配词)
    ("黑丝", ["黑丝", "黑丝袜", "黑裤袜", "黑色连裤袜", "黑色丝袜"], ["黑丝袜", "黑丝", "连裤袜", "丝袜", "丝袜、过膝袜", "连裤袜破损"]),
    ("白丝", ["白丝", "白色连裤袜", "白袜", "白袜子", "白色丝袜"], ["白色连裤袜", "白袜子", "白丝", "过膝袜"]),
    ("丝袜美腿", ["丝袜", "网袜", "连裤袜", "过膝袜", "美腿", "腿控", "恋腿", "裤袜"], ["连裤袜", "丝袜", "黑丝袜", "网袜", "过膝袜", "丝袜、过膝袜", "恋腿癖", "美腿"]),
    ("学生制服", ["学生制服", "学生服", "校服", "水手服", "JK", "jk", "高中女生", "女高中生", "校园", "学园", "女子校生", "制服少女"], ["高中女生", "水手服", "学生服", "校服", "JK", "女高中生", "女子校生", "校园", "学园"]),
    ("情趣内衣", ["情趣内衣", "蕾丝内衣", "情趣", "内衣", "蕾丝", "透视装", "透视", "吊带袜"], ["内衣", "蕾丝", "情趣", "透视"]),
    ("女仆兔女郎", ["女仆", "女佣", "兔女郎", "侍奉", "仆人"], ["女佣", "女仆", "兔女郎", "角色扮演"]),
    ("汗湿油光", ["汗湿", "湿身", "油光", "推油", "精油", "按摩", "流汗", "出汗", "乳液"], ["流汗", "乳液", "按摩理疗", "按摩"]),
    ("束缚调教", ["束缚", "捆绑", "拘束", "调教", "紧缚", "监禁", "囚禁", "性奴", "SM", "sm", "凌辱"], ["拘束", "手部绑带", "监禁", "性奴", "囚禁调教", "凌辱", "调教"]),
    ("恶堕反差", ["恶堕", "反差", "堕落", "快乐堕落", "催眠", "洗脑", "战败", "摘面具", "面具"], ["恶堕", "快乐堕落", "摘下面具", "战队", "催眠"]),
    ("职场女上司", ["女上司", "女社长", "秘书", "职场", "办公室", "加班", "OL", "ol", "职业装", "西装"], ["OL", "女上司", "职场前辈", "上下级", "独处加班", "秘书"]),
    ("人妻出轨", ["绿帽", "NTR", "ntr", "出轨", "偷情", "寝取", "人妻", "少妇", "已婚", "娇妻", "新婚", "婚外"], ["出轨", "白天出轨", "已婚妇女", "新娘、年轻妻子", "绿帽癖", "婚外禁忌"]),
    ("短裙绝对领域", ["短裙", "迷你裙", "超短裙", "走光", "绝对领域"], ["迷你裙", "走光", "短裙", "超短裙"]),
    ("蜜桃美臀", ["美臀", "翘臀", "大屁股", "巨尻", "美尻", "后入", "蜜桃臀"], ["美臀", "大屁股", "后入"]),
    ("玉足恋足", ["足控", "恋足", "玉足", "美脚", "光脚", "裸足", "赤脚", "足交"], ["光脚", "恋腿癖", "美脚", "足交"]),
    ("丰腴御姐", ["御姐", "熟女", "姐姐", "丰满", "肉感", "巨乳", "大姐姐", "轻熟"], ["成熟的女人", "熟女", "姐姐", "肉感", "巨乳"]),
    ("主观沉浸", ["POV", "pov", "主观", "第一人称", "沉浸视角", "男友视角"], ["主观视角", "第一人称摄影"]),
    ("百合双姝", ["百合", "女同", "双飞", "双姝", "姐妹"], ["女同性恋", "百合"]),
    ("温泉出差", ["温泉", "相部屋", "出差", "同住", "旅馆", "酒店", "混浴", "浴衣", "和服"], ["温泉", "温泉调教", "和服", "浴衣", "旅馆", "酒店", "出差"]),
    ("师生教师", ["女教师", "老师", "家教", "家庭教师", "师生", "女大", "女大学生", "学姐"], ["女教师", "师生关系", "女大学生", "高中女生"]),
    ("白衣护士", ["护士", "医生", "女医", "诊所", "医院", "诊疗", "白大褂"], ["护士", "医患关系"]),
    ("电车密室", ["电车", "痴汉", "公交", "地铁", "密室", "更衣室"], ["电车痴汉", "电车", "痴汉"]),
    ("浓情深吻", ["舌吻", "深吻", "接吻", "湿吻", "纯爱", "甜宠", "告白"], ["接吻", "舌吻", "纯爱甜宠", "深情告白"]),
    ("痴女主动", ["痴女", "主动", "反攻", "骑乘", "荡妇", "花痴", "口交", "深喉", "淫语"], ["荡妇", "花痴", "骑乘位", "口交", "深喉", "淫语", "主动反攻"]),
    ("偶像反差", ["偶像", "艺人", "网红", "模特", "明星", "旗袍", "空姐", "泳装", "比基尼", "死库水", "瑜伽", "健身"], ["偶像艺人", "旗袍", "空姐", "泳装", "比基尼", "死库水"]),
]

# 有机生长 NSFW 画廊视觉元素谱系（随向量预热进度逐步点亮，绝不凭空造「暖光电影感」这类无聊摄影主题）
_EMERGENT_NSFW_MOTIFS: list[dict] = [
    {"name": "情趣内衣", "tags": ["内衣", "蕾丝", "情趣内衣", "ランジェリー", "透视"], "prompt": "情趣内衣 蕾丝 吊带 透视诱惑", "min_films": 6, "outfit": True, "sort": 110},
    {"name": "女仆侍奉", "tags": ["女佣", "女仆", "メイド", "兔女郎", "バニー"], "prompt": "女仆 女佣 兔女郎 侍奉扮装", "min_films": 6, "outfit": True, "sort": 112},
    {"name": "汗湿油光", "tags": ["流汗", "乳液", "精油", "オイル", "汗だく"], "prompt": "流汗 乳液 精油 光泽 湿身张力", "min_films": 8, "outfit": False, "sort": 114},
    {"name": "束缚调教", "tags": ["拘束", "手部绑带", "监禁", "性奴", "紧缚", "捆绑"], "prompt": "拘束 绑带 紧缚 监禁 支配张力", "min_films": 10, "outfit": False, "sort": 116},
    {"name": "短裙领域", "tags": ["迷你裙", "走光", "超短裙", "绝对领域", "恋腿癖"], "prompt": "迷你裙 走光 超短裙 美腿绝对领域", "min_films": 8, "outfit": True, "sort": 118},
    {"name": "恶堕反差", "tags": ["恶堕", "快乐堕落", "摘下面具", "催眠"], "prompt": "恶堕 堕落 摘下面具 强反差张力", "min_films": 8, "outfit": False, "sort": 120},
    {"name": "主观沉浸", "tags": ["主观视角", "第一人称摄影", "POV", "主観"], "prompt": "第一人称 主观视角 沉浸贴脸互动", "min_films": 10, "outfit": False, "sort": 122},
    {"name": "蜜桃美臀", "tags": ["美臀", "大屁股", "巨尻", "美尻"], "prompt": "美臀 翘臀 曲线特写 视觉焦点", "min_films": 8, "outfit": False, "sort": 124},
    {"name": "玉足恋足", "tags": ["光脚", "裸足", "赤脚", "美脚", "足交"], "prompt": "光脚 玉足 恋足 足部线条", "min_films": 8, "outfit": False, "sort": 126},
    {"name": "丰腴御姐", "tags": ["成熟的女人", "熟女", "姐姐", "肉感"], "prompt": "成熟御姐 肉感曲线 轻熟魅力", "min_films": 10, "outfit": True, "sort": 128},
    {"name": "新婚娇妻", "tags": ["新娘、年轻妻子", "新娘", "新婚", "婚纱", "若妻"], "prompt": "新婚 娇妻 婚纱 禁忌反差", "min_films": 6, "outfit": True, "sort": 130},
    {"name": "禁忌出轨", "tags": ["白天出轨", "出轨", "偷情", "NTR"], "prompt": "白天出轨 禁忌越界 暗流背德", "min_films": 12, "outfit": False, "sort": 132},
    {"name": "清纯女大", "tags": ["女大学生", "女子大生"], "prompt": "女大学生 青春校园 纯欲反差", "min_films": 8, "outfit": True, "sort": 134},
    {"name": "偶像反差", "tags": ["偶像艺人", "芸能人", "模特"], "prompt": "偶像艺人 舞台光环 幕后反差", "min_films": 10, "outfit": True, "sort": 136},
    {"name": "百合双姝", "tags": ["女同性恋", "百合", "レズ"], "prompt": "百合 双姝 贴身魅惑 姐妹情挑", "min_films": 8, "outfit": False, "sort": 138},
    {"name": "浓情深吻", "tags": ["接吻", "舌吻", "深吻"], "prompt": "接吻 舌吻 贴唇氛围 亲密特写", "min_films": 12, "outfit": False, "sort": 140},
    {"name": "痴女挑逗", "tags": ["荡妇", "花痴", "淫语"], "prompt": "痴女 主动掌控 眼神挑逗 进攻张力", "min_films": 14, "outfit": False, "sort": 142},
]

_EMERGENT_LAST_SYNC: float = 0.0
_EMERGENT_SYNC_LOCK = threading.Lock()


def _sync_emergent_channels(force: bool = False) -> int:
    """随向量预热进度自然生长 NSFW 画廊主题（is_builtin=2）：
    仅当已向量化片库中某高辨识度 NSFW 视觉元素达到门槛（>= min_films 部预热影片）时自动解锁；
    配合 64d 视觉原型质心精排 + 跨片向量相似召回，让画廊随片库预热越来越丰富、精准且贴合用户真实收藏。
    """
    global _EMERGENT_LAST_SYNC
    now_t = time.time()
    if not force and (now_t - _EMERGENT_LAST_SYNC) < 300.0:
        return 0
    with _EMERGENT_SYNC_LOCK:
        if not force and (time.time() - _EMERGENT_LAST_SYNC) < 300.0:
            return 0
        _EMERGENT_LAST_SYNC = time.time()
    created = 0
    try:
        with A.user_db() as uconn:
            indexed_mids = [
                int(r[0]) for r in uconn.execute(
                    "SELECT DISTINCT metadata_id FROM still_attrs WHERE vec_blob IS NOT NULL AND length(vec_blob) > 0 AND clean_score >= 0.50"
                ).fetchall()
            ]
            if len(indexed_mids) < 20:
                return 0
            exist_rows = uconn.execute("SELECT id, name, tags_json, is_builtin FROM visual_channels").fetchall()
            exist_names = {str(r["name"]).strip() for r in exist_rows}

            # 统计已向量化影片中各真实标签的覆盖部数（分批避免 SQLite 999 变量上限）
            tag_film_cnt: dict[str, int] = {}
            with A.amane_db() as mconn:
                for i in range(0, min(len(indexed_mids), 2400), 400):
                    chunk = indexed_mids[i:i + 400]
                    ph = ",".join("?" for _ in chunk)
                    for r in mconn.execute(
                        f"SELECT t.name, COUNT(DISTINCT mt.metadata_id) AS c "
                        f"FROM metadata_tags mt JOIN tags t ON t.id = mt.tag_id "
                        f"WHERE mt.metadata_id IN ({ph}) GROUP BY t.id",
                        chunk,
                    ).fetchall():
                        nm = str(r["name"]).strip()
                        tag_film_cnt[nm] = tag_film_cnt.get(nm, 0) + int(r["c"] or 0)

            now_iso = A.now_iso()
            # 按真实命中的预热影片数降序筛选，让最贴合当前片库口味的 NSFW 元素优先自然生长
            candidates: list[tuple[int, dict]] = []
            for spec in _EMERGENT_NSFW_MOTIFS:
                if spec["name"] in exist_names:
                    continue
                hit_c = sum(tag_film_cnt.get(t, 0) for t in spec["tags"])
                if hit_c >= int(spec["min_films"]):
                    candidates.append((hit_c, spec))
            candidates.sort(key=lambda x: -x[0])

            cur_emergent_cnt = int(uconn.execute(
                "SELECT COUNT(*) FROM visual_channels WHERE is_builtin = 2"
            ).fetchone()[0] or 0)
            max_emergent = 14
            for hit_c, spec in candidates:
                if cur_emergent_cnt >= max_emergent:
                    break
                uconn.execute(
                    "INSERT OR IGNORE INTO visual_channels(name, prompt_text, tags_json, color_hint, is_builtin, sort_order, hidden, updated_at) "
                    "VALUES(?, ?, ?, '', 2, ?, 0, ?)",
                    (
                        spec["name"],
                        spec["prompt"],
                        json.dumps(spec["tags"], ensure_ascii=False),
                        int(spec["sort"]),
                        now_iso,
                    ),
                )
                exist_names.add(spec["name"])
                cur_emergent_cnt += 1
                created += 1
            if created > 0:
                uconn.commit()
                _VC_LIST_CACHE.clear()
    except Exception as exc:
        A.log(f"WARN emergent channels sync: {exc}")
    return created


def _mean_vec(vecs: list[list[float]]) -> list[float]:
    if not vecs:
        return []
    dim = len(vecs[0])
    acc = [0.0] * dim
    n = 0
    for v in vecs:
        if len(v) == dim:
            for i in range(dim):
                acc[i] += v[i]
            n += 1
    if n == 0:
        return []
    norm = math.sqrt(sum(x * x for x in acc)) or 1.0
    return [x / norm for x in acc]


def _channel_stills_query(
    ch: dict, limit: int = 40, shuffle: bool = False, include_raw: bool = False, fast_cover: bool = False,
) -> list[dict]:
    """向量增强版「画廊」主题剧照检索：
    - 纯视觉氛围频道（tags 为空、有 color_hint）：直接按 64d 向量池 visual_tags + clean/mood 聚类检索；
    - 语义主题频道：精确标签召回 + 计算频道 64d 视觉原型质心 + 视觉相似度精排与跨片向量扩展；
    - 统一剔除 DMM 'NOW PRINTING' 占位图、死链与总集篇群演片。
    """
    import random
    ch_name = str(ch.get("name") or "").strip()
    try:
        tags = json.loads(ch.get("tags_json") or "[]")
    except Exception:
        tags = []
    color_hint = str(ch.get("color_hint") or "").strip().lower()
    prompt_words = [w.strip() for w in re.split(r"[\s,，、/]+", str(ch.get("prompt_text") or "")) if len(w.strip()) >= 2]
    exact_tags = [str(x).strip() for x in tags if str(x).strip()]
    title_kws = list(dict.fromkeys(exact_tags + prompt_words))[:12]
    is_outfit_ch = ch_name in _OUTFIT_CHANNEL_NAMES

    # 分支 A：纯视觉向量氛围频道（如 霓虹夜色 / 暖光电影感 / 清透冷调 / 胶片暗影）
    if not exact_tags and color_hint:
        with A.user_db() as uconn:
            vrows = uconn.execute(
                "SELECT still_key, metadata_id, url, clean_score, mood_score, visual_tags_json, vec_blob "
                "FROM still_attrs WHERE dup_of = '' AND vec_blob IS NOT NULL AND clean_score >= 0.62 "
                "AND visual_tags_json LIKE ? ORDER BY (mood_score * 0.6 + clean_score * 0.4) DESC LIMIT 220",
                (f'%"{color_hint}"%',),
            ).fetchall()
        if not vrows:
            return []
        mids_v = list(dict.fromkeys([int(r["metadata_id"]) for r in vrows]))
        meta_v: dict[int, dict] = {}
        raw_by_pub: dict[str, str] = {}
        if mids_v:
            ph_v = ",".join("?" for _ in mids_v)
            with A.amane_db() as mconn:
                for mr in mconn.execute(
                    f"SELECT id, number, title, actors, extrafanart_urls FROM metadata WHERE id IN ({ph_v})",
                    mids_v,
                ).fetchall():
                    d = dict(mr)
                    meta_v[int(mr["id"])] = d
                    for ru in _parse_stills_col(d.get("extrafanart_urls") or ""):
                        pu = A.public_image(ru)
                        if pu:
                            raw_by_pub[pu] = ru
        # 计算该氛围通道的 64d 视觉质心，按质心内聚度 + 美学分综合精排
        seed_vecs = [_unpack_vec(r["vec_blob"]) for r in vrows[:24] if r["vec_blob"]]
        centroid = _mean_vec([v for v in seed_vecs if v])
        cands_v: list[dict] = []
        per_mid: dict[int, int] = {}
        for r in vrows:
            mid = int(r["metadata_id"])
            if per_mid.get(mid, 0) >= 2:
                continue
            md = meta_v.get(mid)
            if not md or _RE_COMPILATION.search(str(md.get("title") or "")):
                continue
            pu = str(r["url"] or "")
            ru = raw_by_pub.get(pu, pu)
            v = _unpack_vec(r["vec_blob"])
            coh = _cosine(centroid, v) if (centroid and v) else 0.75
            sc = 0.50 * coh + 0.30 * float(r["mood_score"] or 0.6) + 0.20 * float(r["clean_score"] or 0.7)
            if shuffle:
                sc += random.uniform(0.0, 0.35)
            per_mid[mid] = per_mid.get(mid, 0) + 1
            cands_v.append({
                "still_key": str(r["still_key"]),
                "url": pu,
                "raw_url": ru,
                "metadata_id": mid,
                "number": str(md.get("number") or ""),
                "title": str(md.get("title") or ""),
                "ratio": 1.5,
                "score": round(sc, 3),
            })
        cands_v.sort(key=lambda x: -x["score"])
        p_ok = _probe_stills_batch([c["raw_url"] for c in cands_v[: max(limit * 2, 32)]], budget_s=1.8)
        out_v: list[dict] = []
        for c in cands_v:
            if p_ok.get(c["raw_url"]) is False:
                continue
            item_d = {
                "still_key": c["still_key"], "url": c["url"], "metadata_id": c["metadata_id"],
                "number": c["number"], "title": c["title"], "ratio": c["ratio"], "score": c["score"],
            }
            if include_raw:
                item_d["raw_url"] = c["raw_url"]
            out_v.append(item_d)
            if len(out_v) >= limit:
                break
        return out_v

    results: list[dict] = []
    seen_urls: set[str] = set()
    rows: list[dict] = []

    if exact_tags or title_kws:
        with A.amane_db() as conn:
            seen_mids: set[int] = set()
            # 1. 优先精确匹配 metadata_tags -> tags.name（最高纯度，零 plot 误命中！）
            if exact_tags:
                ph = ",".join("?" for _ in exact_tags)
                try:
                    trows = conn.execute(
                        f"SELECT DISTINCT m.id, m.number, m.title, m.actors, m.extrafanart_urls, m.thumb_urls, m.poster_urls "
                        f"FROM metadata m JOIN metadata_tags mt ON mt.metadata_id = m.id "
                        f"JOIN tags t ON t.id = mt.tag_id "
                        f"WHERE t.name IN ({ph}) AND m.extrafanart_urls IS NOT NULL AND m.extrafanart_urls != '' AND m.extrafanart_urls != '{{}}' "
                        f"ORDER BY m.id DESC LIMIT 180",
                        exact_tags,
                    ).fetchall()
                    for r in trows:
                        mid = int(r["id"])
                        if mid not in seen_mids:
                            seen_mids.add(mid)
                            rows.append(dict(r))
                except Exception:
                    pass
            # 2. 若精确标签不足，再按标题关键词补足（绝不做 plot 宽泛子串匹配！）
            if len(rows) < 40 and title_kws:
                conds = []
                params: list = []
                for kw in title_kws[:8]:
                    conds.append("title LIKE ?")
                    params.append(f"%{kw}%")
                qrows = conn.execute(
                    f"SELECT id, number, title, actors, extrafanart_urls, thumb_urls, poster_urls "
                    f"FROM metadata WHERE ({' OR '.join(conds)}) "
                    f"AND extrafanart_urls IS NOT NULL AND extrafanart_urls != '' AND extrafanart_urls != '{{}}' "
                    f"ORDER BY id DESC LIMIT 120",
                    params,
                ).fetchall()
                for r in qrows:
                    mid = int(r["id"])
                    if mid not in seen_mids:
                        seen_mids.add(mid)
                        rows.append(dict(r))

    if shuffle and rows:
        random.shuffle(rows)

    mids = [int(r["id"]) for r in rows]
    attr_map: dict[str, dict] = {}
    dim_map: dict[str, float] = {}
    seed_vecs: list[list[float]] = []
    if mids:
        ph = ",".join("?" for _ in mids)
        try:
            with A.user_db() as conn:
                for a in conn.execute(
                    f"SELECT still_key, url, clean_score, mood_score, visual_tags_json, dup_of, vec_blob, COALESCE(skin_ratio, 0) AS sr "
                    f"FROM still_attrs WHERE metadata_id IN ({ph})",
                    mids,
                ).fetchall():
                    ad = dict(a)
                    attr_map[str(a["url"])] = ad
                    if a["vec_blob"] and not a["dup_of"] and float(a["clean_score"] or 0) >= 0.65:
                        v = _unpack_vec(a["vec_blob"])
                        if v and len(seed_vecs) < 36:
                            seed_vecs.append(v)
        except Exception:
            pass
    centroid = _mean_vec(seed_vecs)

    # 先收集候选剧照，再结合 64d 视觉质心相似度精排 + 跨片向量召回补全
    raw_candidates: list[dict] = []
    seen_cand_mids: set[int] = set()
    for r in rows:
        mid = int(r["id"])
        title_s = str(r.get("title") or "")
        # 过滤总集篇合集与 4 人以上群演片（此类剧照主题极杂、分类准确度差）
        if _RE_COMPILATION.search(title_s):
            continue
        if len(_parse_json_list_str(str(r.get("actors") or ""))) >= 4:
            continue
        stills = _parse_stills_col(r.get("extrafanart_urls") or "")
        if not stills:
            continue
        # 着装/场景主题仅取前 3 张着装期剧照（后半段通常已换装/裸露），每片最多收 2 张防单片刷屏
        take_slice = stills[:3] if is_outfit_ch else stills[:5]
        per_film = 0
        for raw_u in take_slice:
            if per_film >= 2:
                break
            pub = A.public_image(raw_u)
            if not pub or pub in seen_urls:
                continue
            att = attr_map.get(pub)
            if att:
                if att.get("dup_of") or float(att.get("clean_score") or 1.0) < 0.48:
                    continue
                if is_outfit_ch and float(att.get("sr") or 0.0) > 0.65:
                    continue
            sc = 1.0
            if att:
                sc = float(att.get("clean_score") or 0.72) + float(att.get("mood_score") or 0.5)
                if color_hint and color_hint in str(att.get("visual_tags_json") or ""):
                    sc += 0.35
                if centroid and att.get("vec_blob"):
                    sc += 0.55 * _cosine(centroid, _unpack_vec(att["vec_blob"]))
            if shuffle:
                sc += random.uniform(0.0, 0.75)
            seen_urls.add(pub)
            seen_cand_mids.add(mid)
            per_film += 1
            raw_candidates.append({
                "still_key": att["still_key"] if att else _still_key(mid, pub),
                "url": pub,
                "raw_url": raw_u,
                "metadata_id": mid,
                "number": str(r.get("number") or ""),
                "title": title_s,
                "ratio": dim_map.get(pub, 1.5),
                "score": round(sc, 3),
            })
            if len(raw_candidates) >= max(limit * 3, 60):
                break
        if len(raw_candidates) >= max(limit * 3, 60):
            break

    # 向量扩展召回（仅完整瀑布流非 fast_cover 且 limit >= 12 且拥有足够质心时触发）
    if centroid and not fast_cover and limit >= 12 and len(seed_vecs) >= 6:
        try:
            with A.user_db() as uconn:
                extra_rows = uconn.execute(
                    "SELECT still_key, metadata_id, url, clean_score, mood_score, visual_tags_json, vec_blob, COALESCE(skin_ratio, 0) AS sr "
                    "FROM still_attrs WHERE dup_of = '' AND vec_blob IS NOT NULL AND clean_score >= 0.72 LIMIT 1600"
                ).fetchall()
            vec_hits: list[tuple[float, dict]] = []
            for er in extra_rows:
                emid = int(er["metadata_id"])
                epu = str(er["url"] or "")
                if emid in seen_cand_mids or epu in seen_urls:
                    continue
                if is_outfit_ch and float(er["sr"] or 0.0) > 0.58:
                    continue
                if color_hint and color_hint not in str(er["visual_tags_json"] or ""):
                    continue
                sim = _cosine(centroid, _unpack_vec(er["vec_blob"]))
                if sim >= 0.905:
                    vec_hits.append((sim, dict(er)))
            vec_hits.sort(key=lambda x: -x[0])
            exp_cap = min(6, max(2, limit // 6))
            exp_mids = list(dict.fromkeys([int(x[1]["metadata_id"]) for x in vec_hits[:exp_cap * 2]]))
            if exp_mids:
                ph_e = ",".join("?" for _ in exp_mids)
                emeta: dict[int, dict] = {}
                eraw: dict[str, str] = {}
                with A.amane_db() as mconn:
                    for mr in mconn.execute(
                        f"SELECT id, number, title, extrafanart_urls FROM metadata WHERE id IN ({ph_e})",
                        exp_mids,
                    ).fetchall():
                        d = dict(mr)
                        emeta[int(mr["id"])] = d
                        for ru in _parse_stills_col(d.get("extrafanart_urls") or ""):
                            pu = A.public_image(ru)
                            if pu:
                                eraw[pu] = ru
                added_exp = 0
                for sim, er in vec_hits:
                    if added_exp >= exp_cap:
                        break
                    emid = int(er["metadata_id"])
                    if emid in seen_cand_mids:
                        continue
                    md = emeta.get(emid)
                    if not md or _RE_COMPILATION.search(str(md.get("title") or "")):
                        continue
                    epu = str(er["url"])
                    seen_cand_mids.add(emid)
                    seen_urls.add(epu)
                    raw_candidates.append({
                        "still_key": str(er["still_key"]),
                        "url": epu,
                        "raw_url": eraw.get(epu, epu),
                        "metadata_id": emid,
                        "number": str(md.get("number") or ""),
                        "title": str(md.get("title") or ""),
                        "ratio": 1.5,
                        "score": round(1.15 + 0.55 * sim, 3),
                    })
                    added_exp += 1
        except Exception:
            pass

    raw_candidates.sort(key=lambda x: -x["score"])
    # 验活策略：
    #  - fast_cover（画廊列表首图）：0ms 读缓存过滤已知死链，未知图交后台异步验活，绝不在列表页阻塞 26×2.8s！
    #  - 瀑布流详情：紧缩同步预算至 0.65s（命中缓存 0ms），其余交后台异步验活。
    probe_cap = 8 if fast_cover else max(limit * 2 + 8, 40)
    probe_list = [c["raw_url"] for c in raw_candidates[:probe_cap]]
    if fast_cover:
        probe_ok = _probe_stills_batch(probe_list, budget_s=0.05)
        unprobed = [u for u in probe_list if u not in probe_ok]
        if unprobed:
            threading.Thread(
                target=_probe_stills_batch, args=(unprobed[:16], 2.0), daemon=True, name="vc-probe-bg"
            ).start()
    else:
        probe_ok = _probe_stills_batch(probe_list, budget_s=0.65)
        unprobed = [u for u in probe_list if u not in probe_ok]
        if unprobed:
            threading.Thread(
                target=_probe_stills_batch, args=(unprobed[:32], 2.5), daemon=True, name="vc-probe-bg"
            ).start()
    bad_mids: set[int] = set()
    for c in raw_candidates:
        if probe_ok.get(c["raw_url"]) is False:
            bad_mids.add(c["metadata_id"])

    for c in raw_candidates:
        if c["metadata_id"] in bad_mids or probe_ok.get(c["raw_url"]) is False:
            continue
        item_d = {
            "still_key": c["still_key"],
            "url": c["url"],
            "metadata_id": c["metadata_id"],
            "number": c["number"],
            "title": c["title"],
            "ratio": c["ratio"],
            "score": c["score"],
        }
        if include_raw:
            item_d["raw_url"] = c["raw_url"]
        results.append(item_d)
        if len(results) >= limit:
            break

    return results[:limit]


def _portrait_cache_path(src: str, box_q: str = "", mode: str = "crop") -> str:
    cache_key = hashlib.md5(f"{mode}|{src}|{box_q}".encode("utf-8", errors="ignore")).hexdigest()
    return os.path.join(_portrait_cache_dir(), f"{cache_key}.jpg")


def _ensure_portrait_cached(src: str, box_q: str = "", raw_bytes: bytes | None = None, timeout: float = 4.0) -> tuple[bool, str, float, float, float, float]:
    """验证图片可读 + 提取人物框/全图肤色/躯干肤色/局部最高肤色 + 同步写入 2:3 竖版磁盘缓存，杜绝黑图与 NSFW 漏网。
    返回 (ok, box_s, skin_ratio, torso_skin, max_block_skin, person_score)。
    """
    if not src:
        return False, "", 1.0, 1.0, 1.0, 0.0
    mhit = _PORTRAIT_METRICS.get(src)
    if mhit is not None:
        mb, msr, mts, mbs, mps = mhit
        if os.path.isfile(_portrait_cache_path(src, mb, "crop")):
            return True, mb, msr, mts, mbs, mps
    data = raw_bytes if raw_bytes is not None else _fetch_local_image_bytes(src, timeout=timeout)
    if not data:
        return False, "", 1.0, 1.0, 1.0, 0.0
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        W, H = im.size
        if W < 80 or H < 80:
            return False, "", 1.0, 1.0, 1.0, 0.0
        det_box, pscore, gfeats = _detect_person_and_garment(data)
        dh = _calc_dhash_pil(im)
        if dh:
            if len(_PORTRAIT_DHASH) > 8000:
                _PORTRAIT_DHASH.clear()
            _PORTRAIT_DHASH[src] = dh
        skin_r = float(gfeats.get("skin", 0.0)) if gfeats else 0.0
        torso_r = float(gfeats.get("torso_skin", skin_r)) if gfeats else skin_r
        block_r = float(gfeats.get("max_block_skin", skin_r)) if gfeats else skin_r
        use_box = box_q or det_box
        cpath = _portrait_cache_path(src, use_box, "crop")
        if not os.path.isfile(cpath):
            parts = [float(p) for p in use_box.split(",")]
            if len(parts) == 4:
                x0, y0, x1, y1 = parts
            else:
                x0, y0, x1, y1 = 0.18, 0.0, 0.82, 1.0
            px0 = max(0, min(W - 2, int(round(x0 * W))))
            py0 = max(0, min(H - 2, int(round(y0 * H))))
            px1 = max(px0 + 2, min(W, int(round(x1 * W))))
            py1 = max(py0 + 2, min(H, int(round(y1 * H))))
            cropped = im.crop((px0, py0, px1, py1))
            cropped.thumbnail((420, 630), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            cropped.save(buf, format="JPEG", quality=86, optimize=True)
            try:
                with open(cpath, "wb") as f:
                    f.write(buf.getvalue())
            except OSError:
                pass
        if len(_PORTRAIT_METRICS) > 4000:
            _PORTRAIT_METRICS.clear()
        _PORTRAIT_METRICS[src] = (use_box, skin_r, torso_r, block_r, pscore)
        return True, use_box, skin_r, torso_r, block_r, pscore
    except Exception:
        return False, "", 1.0, 1.0, 1.0, 0.0


def route_visual_channels_list(handler, query, *_):
    include_hidden = (query.get("include_hidden") or ["0"])[0] == "1"
    ckey = "all" if include_hidden else "vis"
    cached = _VC_LIST_CACHE.get(ckey)
    if cached and (time.time() - cached[0]) < 300.0:
        return handler._json({
            "ok": True, "items": cached[1],
            "indexed_movies": _VC_LIST_CACHE.get("_idx_n", (0, 0))[1],
            "pool_ready": _VC_LIST_CACHE.get("_idx_n", (0, 0))[1] >= 20,
            "warming": _WARMING,
        })
    indexed_movies = 0
    try:
        with A.user_db() as conn:
            indexed_movies = int(conn.execute(
                "SELECT COUNT(DISTINCT metadata_id) FROM still_attrs WHERE vec_blob IS NOT NULL AND length(vec_blob) > 0"
            ).fetchone()[0] or 0)
    except Exception:
        pass
    pool_ready = indexed_movies >= 20
    if pool_ready:
        _sync_emergent_channels(force=False)
    # 统一全量构建一次并同时写入 all 与 vis 缓存，避免首页与画廊页缓存分裂重算
    with A.user_db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, name, prompt_text, tags_json, color_hint, is_builtin, sort_order, COALESCE(hidden, 0) AS hidden "
            "FROM visual_channels ORDER BY CASE WHEN is_builtin = 0 THEN 0 WHEN is_builtin = 2 THEN 1 ELSE 2 END, sort_order ASC, id ASC"
        ).fetchall()]
    from concurrent.futures import ThreadPoolExecutor
    def _sample_one(ch: dict) -> tuple[dict, list[dict]]:
        return ch, _channel_stills_query(ch, limit=8, include_raw=True, fast_cover=True)
    with ThreadPoolExecutor(max_workers=6) as ex:
        sampled = list(ex.map(_sample_one, rows))
    # 优先读取已缓存宽高（0.05s 预算，不阻塞 3.2s），未知图尺寸交后台线程静默补齐
    all_raws: list[str] = []
    for _, smp in sampled:
        for st in smp[:8]:
            ru = str(st.get("raw_url") or "")
            if ru:
                all_raws.append(ru)
    dims = _probe_image_dims_batch(all_raws, budget_s=0.08)
    missing_dims = [u for u in all_raws if u not in dims]
    if missing_dims:
        threading.Thread(
            target=_probe_image_dims_batch, args=(missing_dims[:80], 3.5), daemon=True, name="vc-dims-bg"
        ).start()

    all_out: list[dict] = []
    vis_out: list[dict] = []
    for ch, sample in sampled:
        try:
            tags = json.loads(ch.get("tags_json") or "[]")
        except Exception:
            tags = []
        strict_land: list[dict] = []
        mild_land: list[dict] = []
        unknown_dim: list[dict] = []
        for st in sample:
            ru = str(st.get("raw_url") or "")
            wh = dims.get(ru)
            if wh and wh[0] > 0 and wh[1] > 0:
                ratio = wh[0] / float(wh[1])
                if ratio >= 1.15:
                    strict_land.append(st)
                elif ratio >= 1.03:
                    mild_land.append(st)
            else:
                unknown_dim.append(st)

        pool = strict_land if strict_land else (mild_land if mild_land else unknown_dim)
        covers: list[str] = []
        seen_mids: set[int] = set()
        seen_cov_u: set[str] = set()
        for st in pool:
            u = str(st.get("url") or "")
            m = int(st.get("metadata_id") or 0)
            if not u or u in seen_cov_u or (m > 0 and m in seen_mids):
                continue
            covers.append(u)
            seen_cov_u.add(u)
            if m > 0:
                seen_mids.add(m)
            if len(covers) >= 5:
                break
        if len(covers) < 5:
            for st in (strict_land + mild_land + unknown_dim):
                u = str(st.get("url") or "")
                if u and u not in seen_cov_u:
                    covers.append(u)
                    seen_cov_u.add(u)
                    if len(covers) >= 5:
                        break
        ib = int(ch.get("is_builtin") or 0)
        src_kind = "emergent" if ib == 2 else ("curated" if ib == 1 else "custom")
        item_obj = {
            "id": int(ch["id"]),
            "name": str(ch["name"]),
            "prompt_text": str(ch["prompt_text"]),
            "tags": tags,
            "color_hint": str(ch["color_hint"]),
            "is_builtin": ib == 1,
            "source": src_kind,
            "hidden": bool(ch.get("hidden")),
            "cover": covers[0] if covers else "",
            "covers": covers,
            "preview_count": len(covers),
        }
        all_out.append(item_obj)
        if not bool(ch.get("hidden")) and covers:
            vis_out.append(item_obj)
    now_t = time.time()
    _VC_LIST_CACHE["all"] = (now_t, all_out)
    _VC_LIST_CACHE["vis"] = (now_t, vis_out)
    _VC_LIST_CACHE["_idx_n"] = (now_t, indexed_movies)  # type: ignore[assignment]
    return handler._json({
        "ok": True, "items": all_out if include_hidden else vis_out,
        "indexed_movies": indexed_movies, "pool_ready": pool_ready, "warming": _WARMING,
    })


def route_visual_channel_update(handler, query, cid_s):
    cid = int(cid_s)
    body = handler._body()
    with A.user_db() as conn:
        cur = conn.execute("SELECT * FROM visual_channels WHERE id = ?", (cid,)).fetchone()
        if not cur:
            return handler._error(404, "视觉频道不存在")
        name = str(body.get("name") if "name" in body else cur["name"]).strip()[:20] or str(cur["name"])
        prompt = str(body.get("prompt_text") if "prompt_text" in body else cur["prompt_text"]).strip()[:120]
        color_hint = str(body.get("color_hint") if "color_hint" in body else cur["color_hint"]).strip()[:20]
        hidden = int(bool(body["hidden"])) if "hidden" in body else int(cur["hidden"] or 0)
        if "tags" in body and isinstance(body["tags"], list):
            tags_js = json.dumps([str(x).strip() for x in body["tags"] if str(x).strip()][:12], ensure_ascii=False)
        elif "prompt_text" in body and prompt:
            tags_js = json.dumps([w.strip() for w in re.split(r"[\s,，、/]+", prompt) if w.strip()][:8], ensure_ascii=False)
        else:
            tags_js = str(cur["tags_json"] or "[]")
        conn.execute(
            "UPDATE visual_channels SET name=?, prompt_text=?, tags_json=?, color_hint=?, hidden=?, updated_at=? WHERE id=?",
            (name, prompt, tags_js, color_hint, hidden, A.now_iso(), cid),
        )
        conn.commit()
    _invalidate_vc_cache()
    return handler._json({"ok": True, "id": cid, "name": name, "hidden": bool(hidden)})


def route_visual_channel_delete(handler, query, cid_s):
    cid = int(cid_s)
    with A.user_db() as conn:
        cur = conn.execute("SELECT is_builtin FROM visual_channels WHERE id = ?", (cid,)).fetchone()
        if not cur:
            return handler._error(404, "视觉频道不存在")
        if int(cur["is_builtin"] or 0) == 1:
            conn.execute("UPDATE visual_channels SET hidden=1, updated_at=? WHERE id=?", (A.now_iso(), cid))
        else:
            conn.execute("DELETE FROM visual_channels WHERE id=?", (cid,))
        conn.commit()
    _invalidate_vc_cache()
    return handler._json({"ok": True, "id": cid})


def route_vision_status(handler, query, *_):
    """GET /api/user/vision/status — 剧照向量索引池覆盖率与预热状态。"""
    tot_movies = with_stills = 0
    try:
        with A.amane_db() as conn:
            tot_movies = int(conn.execute("SELECT COUNT(*) FROM metadata").fetchone()[0] or 0)
            with_stills = int(conn.execute(
                "SELECT COUNT(*) FROM metadata WHERE extrafanart_urls IS NOT NULL AND extrafanart_urls != '' AND extrafanart_urls != '{}'"
            ).fetchone()[0] or 0)
    except Exception:
        pass
    indexed_movies = total_stills = vec_stills = 0
    try:
        with A.user_db() as conn:
            total_stills = int(conn.execute("SELECT COUNT(*) FROM still_attrs").fetchone()[0] or 0)
            indexed_movies = int(conn.execute("SELECT COUNT(DISTINCT metadata_id) FROM still_attrs").fetchone()[0] or 0)
            vec_stills = int(conn.execute(
                "SELECT COUNT(*) FROM still_attrs WHERE vec_blob IS NOT NULL AND length(vec_blob) > 0"
            ).fetchone()[0] or 0)
    except Exception:
        pass
    denom = max(1, with_stills)
    pct = round(min(100.0, indexed_movies * 100.0 / denom), 1)
    sem_stills = 0
    try:
        with A.user_db() as conn:
            sem_stills = int(conn.execute(
                "SELECT COUNT(*) FROM still_attrs WHERE sem_vec_blob IS NOT NULL AND length(sem_vec_blob) > 0"
            ).fetchone()[0] or 0)
    except Exception:
        pass
    eng_st = _SIGLIP.status() if _SIGLIP is not None else {"ready": False, "active_tier": "fallback_64d"}
    eng_st["pref"] = _siglip_pref()
    eng_st["sem_stills"] = sem_stills
    eng_st["backfill"] = dict(_SEM_BF_STATE)
    return handler._json({
        "ok": True,
        "total_movies": tot_movies,
        "movies_with_stills": with_stills,
        "indexed_movies": indexed_movies,
        "total_stills": total_stills,
        "vectorized_stills": vec_stills,
        "sem_vectorized_stills": sem_stills,
        "progress_pct": pct,
        "warming": _WARMING,
        "warm_state": dict(_WARM_STATE),
        "engine": eng_st,
    })


def _dir_bytes_fast(path: str) -> int:
    if not path or not os.path.isdir(path):
        return 0
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for ent in it:
                    try:
                        if ent.is_dir(follow_symlinks=False):
                            stack.append(ent.path)
                        else:
                            total += ent.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _build_engine_status_payload() -> dict:
    sem_stills = total_stills = 0
    output_bytes = 0
    try:
        with A.user_db() as conn:
            total_stills = int(conn.execute("SELECT COUNT(*) FROM still_attrs WHERE dup_of = ''").fetchone()[0] or 0)
            r_sem = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(sem_vec_blob)), 0) "
                "FROM still_attrs WHERE dup_of = '' AND sem_vec_blob IS NOT NULL AND length(sem_vec_blob) > 0"
            ).fetchone()
            if r_sem:
                sem_stills = int(r_sem[0] or 0)
                output_bytes = int(r_sem[1] or 0)
    except Exception:
        pass
    st = _SIGLIP.status() if _SIGLIP is not None else {
        "ready": False, "files_ready": False, "loaded": False,
        "active_tier": "fallback_64d", "hardware": {"best_tier": "fallback_64d", "best_tier_label": "轻量 64d（降级）"},
        "download": {"downloading": False, "pct": 0, "error": ""},
    }
    pref = _siglip_pref()
    dismissed = _siglip_onboard_dismissed()
    model_dir_p = _SIGLIP.model_dir() if _SIGLIP is not None else os.path.join(os.environ.get("DATA_DIR", "/data"), "models", "siglip2")
    model_bytes = _dir_bytes_fast(model_dir_p)
    free_mb = 0.0
    try:
        sv = os.statvfs(os.environ.get("DATA_DIR", "/data"))
        free_mb = round(sv.f_bavail * sv.f_frsize / 1048576, 1)
    except Exception:
        free_mb = 0.0
    hw_tier = str((st.get("hardware") or {}).get("best_tier") or "fallback_64d")
    downloading = bool((st.get("download") or {}).get("downloading"))
    st["ok"] = True
    st["pref"] = pref
    st["enabled"] = (pref != "0") and bool(st.get("files_ready") or downloading)
    st["idle_warmup"] = _siglip_idle_warmup()
    st["sem_stills"] = sem_stills
    st["total_stills"] = total_stills
    st["model_mb"] = round(model_bytes / 1048576, 1)
    st["output_mb"] = round(output_bytes / 1048576, 1)
    st["free_mb"] = free_mb
    st["onboard_dismissed"] = dismissed
    st["need_onboarding"] = bool(
        (not st.get("files_ready"))
        and (not downloading)
        and (not dismissed)
        and (hw_tier != "fallback_64d")
    )
    st["backfill"] = dict(_SEM_BF_STATE)
    if not st["enabled"]:
        st["active_tier"] = "fallback_64d"
    return st


def route_vision_engine_status(handler, query, *_):
    """GET /api/user/vision/engine — 返回内置 SigLIP 2 硬件分级、下载状态、闲时预热开关与语义剧照覆盖率。"""
    if _SIGLIP is not None:
        _SIGLIP.maybe_idle_unload()
    return handler._json(_build_engine_status_payload())


def route_vision_engine_enable(handler, query, *_):
    """POST /api/user/vision/engine/enable — 一键开启内置 SigLIP 2（缺模型自动后台下载，开启闲时预热时按需推进索引）。"""
    if _SIGLIP is None:
        return handler._error(500, "视觉语义引擎模块不可用")
    hw = _SIGLIP.detect_hardware()
    if hw["best_tier"] == "fallback_64d":
        return handler._json({"ok": False, "error": hw.get("reason") or "当前硬件不支持，保持轻量 64d 模式", "hardware": hw})
    _set_siglip_pref("1")
    _set_siglip_onboard_dismissed(False)
    _SEM_BF_STOP.clear()
    if _SIGLIP.files_ready():
        if _siglip_idle_warmup():
            _start_siglip_backfill_bg(limit=120, idle_mode=True)
        st = _build_engine_status_payload()
        st["backfill_started"] = bool(_SEM_BF_RUNNING)
        return handler._json(st)
    def _after_dl() -> None:
        _notify_storage_invalidate("models")
        if _siglip_idle_warmup():
            _start_siglip_backfill_bg(limit=120, idle_mode=True)
    dl = _SIGLIP.start_download(on_complete=_after_dl)
    st = _build_engine_status_payload()
    if dl.get("download"):
        st["download"] = dl.get("download")
    return handler._json(st)


def route_vision_engine_uninstall(handler, query, *_):
    """POST /api/user/vision/engine/uninstall — 卸载本地 SigLIP 2 模型权重释放磁盘，自动降级轻量 64d，保留剧照产出与用户数据。"""
    import shutil
    _set_siglip_pref("0")
    _set_siglip_onboard_dismissed(True)
    _SEM_BF_STOP.set()
    _SEM_BF_STATE["running"] = False
    _invalidate_sem_cache()
    if _SIGLIP is not None:
        try:
            _SIGLIP.unload()
        except Exception:
            pass
    model_dir_p = _SIGLIP.model_dir() if _SIGLIP is not None else os.path.join(os.environ.get("DATA_DIR", "/data"), "models", "siglip2")
    freed = _dir_bytes_fast(model_dir_p)
    if os.path.isdir(model_dir_p):
        for name in os.listdir(model_dir_p):
            fp = os.path.join(model_dir_p, name)
            try:
                if os.path.isdir(fp):
                    shutil.rmtree(fp, ignore_errors=True)
                else:
                    os.remove(fp)
            except OSError:
                pass
    _notify_storage_invalidate("models")
    st = _build_engine_status_payload()
    st["freed_mb"] = round(freed / 1048576, 1)
    return handler._json(st)


def route_vision_engine_clear_outputs(handler, query, *_):
    """POST /api/user/vision/engine/clear-outputs — 清空语义引擎产出的 768 维剧照向量并 VACUUM 压缩库空间（保留模型权重）。"""
    _SEM_BF_STOP.set()
    _SEM_BF_STATE["running"] = False
    _invalidate_sem_cache()
    before_bytes = 0
    cleared = 0
    try:
        with A.user_db() as conn:
            r = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(sem_vec_blob)), 0) "
                "FROM still_attrs WHERE sem_vec_blob IS NOT NULL AND length(sem_vec_blob) > 0"
            ).fetchone()
            if r:
                cleared = int(r[0] or 0)
                before_bytes = int(r[1] or 0)
            conn.execute("UPDATE still_attrs SET sem_vec_blob = NULL WHERE sem_vec_blob IS NOT NULL")
            conn.commit()
            conn.execute("VACUUM")
    except Exception as exc:
        return handler._error(500, f"清空语义产出失败：{exc}")
    _notify_storage_invalidate("vision_outputs", "db")
    st = _build_engine_status_payload()
    st["cleared"] = cleared
    st["freed_mb"] = round(before_bytes / 1048576, 1)
    return handler._json(st)


def route_vision_engine_onboard_dismiss(handler, query, *_):
    """POST /api/user/vision/engine/onboard-dismiss — 用户决定暂不下载语义模型，记录偏好并静音首次引导。"""
    _set_siglip_onboard_dismissed(True)
    _set_siglip_pref("0")
    return handler._json(_build_engine_status_payload())


def route_vision_engine_disable(handler, query, *_):
    """POST /api/user/vision/engine/disable — 立即关闭语义引擎并异步卸载 ONNX，避免回填锁阻塞前端刷新。"""
    _set_siglip_pref("0")
    _SEM_BF_STOP.set()
    _SEM_BF_STATE["running"] = False
    _invalidate_sem_cache()
    if _SIGLIP is not None:
        threading.Thread(target=_SIGLIP.unload, daemon=True, name="siglip-unload").start()
    st = _build_engine_status_payload()
    st["enabled"] = False
    st["loaded"] = False
    st["active_tier"] = "fallback_64d"
    return handler._json(st)


def route_vision_engine_idle_warmup(handler, query, *_):
    """POST /api/user/vision/engine/idle-warmup — 半自动开关：是否允许闲时自动补足语义预热。"""
    body = handler._body()
    enabled = bool(body.get("enabled"))
    _set_siglip_idle_warmup(enabled)
    if not enabled and _SEM_BF_IS_IDLE:
        _SEM_BF_STOP.set()
        _SEM_BF_STATE["running"] = False
    elif enabled and _siglip_active() and not _SEM_BF_RUNNING:
        _start_siglip_backfill_bg(limit=120, idle_mode=True)
    return handler._json(_build_engine_status_payload())


def route_vision_engine_backfill_stop(handler, query, *_):
    """POST /api/user/vision/engine/backfill/stop — 暂停当前剧照语义补齐任务。"""
    _SEM_BF_STOP.set()
    _SEM_BF_STATE["running"] = False
    return handler._json(_build_engine_status_payload())


def route_vision_engine_backfill(handler, query, *_):
    """POST /api/user/vision/engine/backfill — 手动触发全库剧照索引补齐。"""
    if _siglip_active():
        started = _start_siglip_backfill_bg(limit=6000, idle_mode=False)
        st = _build_engine_status_payload()
        st.update({"started": started, "mode": "siglip2"})
        return handler._json(st)
    started_w = _start_warm_bg("batch", 300)
    st = _build_engine_status_payload()
    st.update({"started": started_w, "mode": "fallback_64d"})
    return handler._json(st)


def route_vision_warm_stop(handler, query, *_):
    _WARM_STOP.set()
    return handler._json({"ok": True, "stopping": True})


def route_visual_channels_create(handler, query, *_):
    body = handler._body()
    name = str(body.get("name") or "").strip()[:20]
    prompt = str(body.get("prompt_text") or "").strip()[:120]
    raw_tags = body.get("tags") or []
    if not name:
        return handler._error(422, "频道名称必填")
    tags = [str(x).strip() for x in raw_tags if isinstance(x, str) and x.strip()]
    if not tags and prompt:
        tags = [w.strip() for w in re.split(r"[\s,，、/]+", prompt) if w.strip()][:8]
    with A.user_db() as conn:
        conn.execute(
            "INSERT INTO visual_channels(name, prompt_text, tags_json, color_hint, is_builtin, sort_order, updated_at) "
            "VALUES(?, ?, ?, '', 0, 50, ?) "
            "ON CONFLICT(name) DO UPDATE SET prompt_text=excluded.prompt_text, tags_json=excluded.tags_json, updated_at=excluded.updated_at",
            (name, prompt, json.dumps(tags, ensure_ascii=False), A.now_iso()),
        )
        r = conn.execute("SELECT id, name, prompt_text FROM visual_channels WHERE name=?", (name,)).fetchone()
        conn.commit()
    _invalidate_vc_cache()
    return handler._json({"ok": True, "channel": dict(r) if r else {"name": name}})


def route_visual_channel_stills(handler, query, cid_s):
    cid = int(cid_s)
    try:
        limit = max(6, min(int((query.get("limit") or ["40"])[0]), 120))
    except ValueError:
        limit = 40
    shuffle = (query.get("shuffle") or ["0"])[0] in ("1", "true")
    ckey = f"{cid}:{limit}"
    with A.user_db() as conn:
        ch = conn.execute("SELECT * FROM visual_channels WHERE id = ?", (cid,)).fetchone()
    if not ch:
        return handler._error(404, "主题不存在")
    if not shuffle:
        hit = _VC_STILLS_CACHE.get(ckey)
        if hit and (time.time() - hit[0]) < 300.0:
            return handler._json({"ok": True, "channel": {"id": cid, "name": str(ch["name"])}, "items": hit[1]})
    stills = _channel_stills_query(dict(ch), limit=limit, shuffle=shuffle)
    if not shuffle:
        if len(_VC_STILLS_CACHE) > 64:
            _VC_STILLS_CACHE.clear()
        _VC_STILLS_CACHE[ckey] = (time.time(), stills)
    return handler._json({"ok": True, "channel": {"id": cid, "name": str(ch["name"])}, "items": stills})


# ---- 路由 3：以图找类似画风 GET /api/user/stills/similar ---------------------

def _norm_still_url(raw: str) -> str:
    """把客户端传入的完整/缩略剧照 URL 归一化为 still_attrs.url 形态（/img?b=... 或 /api/...）。"""
    u = (raw or "").strip()
    if not u:
        return ""
    if u.startswith(("http://", "https://")):
        from urllib.parse import urlsplit
        sp = urlsplit(u)
        u = sp.path + (("?" + sp.query) if sp.query else "")
    if "?" in u:
        path_part, qs = u.split("?", 1)
        from urllib.parse import parse_qsl, urlencode
        kept = [(k, v) for k, v in parse_qsl(qs, keep_blank_values=True)
                if k not in ("w", "token", "_r", "ct")]
        u = path_part + (("?" + urlencode(kept)) if kept else "")
    return u


def _fetch_bytes_for_similar(url_norm: str) -> bytes | None:
    """按归一化 URL 取图片字节，供尚未入库向量的剧照/截帧做即时 SigLIP 2 编码。"""
    if not url_norm:
        return None
    try:
        if url_norm.startswith("/img?"):
            import base64
            from urllib.parse import parse_qs, urlsplit
            qs = parse_qs(urlsplit(url_norm).query)
            b_val = (qs.get("b") or [""])[0]
            if b_val:
                pad = "=" * (-len(b_val) % 4)
                raw_u = base64.urlsafe_b64decode(b_val + pad).decode("utf-8", "ignore")
                if raw_u:
                    data, _ = A.serve_image(raw_u)
                    return data
        if url_norm.startswith("/api/user/"):
            port = int(os.environ.get("PORT", "8770") or "8770")
            tok = getattr(A, "AMANE_TOKEN", "") or os.environ.get("AMANE_TOKEN", "")
            sep = "&" if "?" in url_norm else "?"
            full = f"http://127.0.0.1:{port}{url_norm}" + (f"{sep}token={tok}" if tok else "")
            import urllib.request
            with urllib.request.urlopen(full, timeout=4.0) as resp:
                return resp.read(8 * 1024 * 1024)
        return _fetch_local_image_bytes(url_norm, timeout=4.0)
    except Exception:
        return None


def route_stills_similar(handler, query, *_):
    key = (query.get("key") or [""])[0].strip()
    raw_url = (query.get("url") or [""])[0].strip()
    try:
        hint_mid = int((query.get("mid") or ["0"])[0] or "0")
    except ValueError:
        hint_mid = 0
    try:
        limit = max(4, min(int((query.get("limit") or ["24"])[0]), 60))
    except ValueError:
        limit = 24
    if not key and not raw_url:
        return handler._error(422, "key 或 url 必填")

    url_norm = _norm_still_url(raw_url)
    src = None
    with A.user_db() as conn:
        if key:
            src = conn.execute("SELECT * FROM still_attrs WHERE still_key = ?", (key,)).fetchone()
        if src is None and url_norm:
            src = conn.execute("SELECT * FROM still_attrs WHERE url = ? LIMIT 1", (url_norm,)).fetchone()
            if src is None and "/img?b=" in url_norm:
                src = conn.execute(
                    "SELECT * FROM still_attrs WHERE url LIKE ? LIMIT 1",
                    (url_norm[:96] + "%",),
                ).fetchone()

    src_key = str(src["still_key"]) if src is not None else key
    src_mid = int(src["metadata_id"]) if src is not None else hint_mid

    # 优先走 768 维 SigLIP 2 语义向量矩阵（全库 <15ms，按场景/穿搭/构图/氛围真语义匹配）；
    # 若该图尚未预热出语义向量，自动即时推理一张（~170ms），彻底兼容详情页/搜索/小说截帧等任意剧照。
    q_sem = None
    if _SIGLIP is not None and _SIGLIP.is_ready():
        if src is not None and src["sem_vec_blob"]:
            q_sem = _SIGLIP.unpack_sem_vec(src["sem_vec_blob"])
        if q_sem is None:
            probe_url = str(src["url"]) if (src is not None and src["url"]) else url_norm
            img_b = _fetch_bytes_for_similar(probe_url)
            if img_b:
                q_sem = _SIGLIP.encode_image_bytes(img_b)

    scored: list[tuple[float, float, dict]] = []
    if q_sem is not None:
        s_keys, s_mids, s_urls, mat = _get_sem_matrix()
        if mat is not None and len(s_keys) > 0:
            import numpy as np
            sims = mat @ q_sem.astype(np.float32)
            # 略微倾向跨影片发现，避免全返回同一部片
            penalties = np.where(np.array(s_mids, dtype=np.int64) == src_mid, -0.05, 0.0) if src_mid > 0 else 0.0
            rank_scores = sims + penalties
            top_k = min(len(s_keys), max(limit * 3, 96))
            if top_k < len(s_keys):
                part = np.argpartition(-rank_scores, top_k - 1)[:top_k]
                order = part[np.argsort(-rank_scores[part])]
            else:
                order = np.argsort(-rank_scores)
            seen_u: set[str] = set()
            if url_norm:
                seen_u.add(url_norm)
            for idx in order:
                sk = s_keys[int(idx)]
                if src_key and sk == src_key:
                    continue
                su = s_urls[int(idx)]
                if su in seen_u:
                    continue
                seen_u.add(su)
                sim = float(sims[int(idx)])
                scored.append((float(rank_scores[int(idx)]), sim, {
                    "still_key": sk,
                    "metadata_id": int(s_mids[int(idx)]),
                    "url": su,
                }))
                if len(scored) >= limit:
                    break

    # 兜底：若 SigLIP 尚未建索引，回退到 50 维色彩/构图特征向量
    if not scored:
        if src is None or not src["vec_blob"]:
            return handler._json({"ok": True, "items": [], "hint": "该剧照尚未提取视觉特征，请先运行视觉预热"})
        qvec = _unpack_vec(src["vec_blob"])
        with A.user_db() as conn:
            cands = conn.execute(
                "SELECT still_key, metadata_id, url, clean_score, vec_blob FROM still_attrs "
                "WHERE dup_of = '' AND clean_score >= 0.45 AND vec_blob IS NOT NULL LIMIT 3000"
            ).fetchall()
        for c in cands:
            if src_key and str(c["still_key"]) == src_key:
                continue
            sim = _cosine(qvec, _unpack_vec(c["vec_blob"]))
            bonus = 0.0 if (src_mid <= 0 or int(c["metadata_id"]) != src_mid) else -0.05
            scored.append((sim + bonus, sim, dict(c)))
        scored.sort(key=lambda x: -x[0])
        scored = scored[:limit]

    top = scored[:limit]
    mids = list(dict.fromkeys([int(x[2]["metadata_id"]) for x in top]))
    meta_map: dict[int, dict] = {}
    if mids:
        ph = ",".join("?" for _ in mids)
        with A.amane_db() as conn:
            for m in conn.execute(f"SELECT id, number, title FROM metadata WHERE id IN ({ph})", mids).fetchall():
                meta_map[int(m["id"])] = dict(m)
    items = []
    for _, sim, c in top:
        m = meta_map.get(int(c["metadata_id"])) or {}
        items.append({
            "still_key": str(c["still_key"]),
            "url": str(c["url"]),
            "metadata_id": int(c["metadata_id"]),
            "number": str(m.get("number") or ""),
            "title": str(m.get("title") or ""),
            "similarity": round(sim, 3),
        })
    return handler._json({"ok": True, "items": items})


def route_vision_warm(handler, query, *_):
    global _WARMING
    body = handler._body()
    mode = str(body.get("mode") or "batch").strip().lower()
    if mode not in ("batch", "all"):
        mode = "batch"
    limit = max(5, min(int(body.get("limit") or 200), 1000))
    with _WARM_LOCK:
        if _WARMING:
            return handler._json({"ok": True, "warming": True, "message": "视觉预热已在后台运行"})
        _WARMING = True
    threading.Thread(target=_warm_stills_worker, args=(limit, mode), daemon=True, name="vision-warm").start()
    return handler._json({"ok": True, "warming": True, "mode": mode, "limit": limit})


# ---- 路由 4：四维智能自然语言搜片 POST /api/user/search/smart ----------------

_ACTOR_IDX_CACHE: tuple[float, dict, list] = (0.0, {}, [])
_ACTOR_IDX_LOCK = threading.Lock()


def _norm_cjk(s: str) -> str:
    t = str(s or "").strip().lower()
    if not t:
        return ""
    try:
        from core.logic import norm_query
        n = norm_query(t)
        if n:
            return n.strip().lower()
    except Exception:
        pass
    return t


def _get_actor_index() -> tuple[dict[int, dict], list[tuple[str, int]]]:
    """构建带 10 分钟缓存的全库演员与别名索引（actors.name + actor_aliases + user.db search_alias/name_variant + 简繁归一）。"""
    global _ACTOR_IDX_CACHE
    now = time.time()
    if _ACTOR_IDX_CACHE[1] and (now - _ACTOR_IDX_CACHE[0]) < 600.0:
        return _ACTOR_IDX_CACHE[1], _ACTOR_IDX_CACHE[2]
    with _ACTOR_IDX_LOCK:
        if _ACTOR_IDX_CACHE[1] and (time.time() - _ACTOR_IDX_CACHE[0]) < 600.0:
            return _ACTOR_IDX_CACHE[1], _ACTOR_IDX_CACHE[2]
        by_id: dict[int, dict] = {}
        alias_map: dict[str, tuple[int, int]] = {}  # norm_name -> (actor_id, work_count)
        try:
            with A.amane_db() as mconn:
                for r in mconn.execute(
                    "SELECT a.id, a.name, a.image_urls, COUNT(ma.metadata_id) AS cnt "
                    "FROM actors a LEFT JOIN metadata_actors ma ON ma.actor_id = a.id "
                    "GROUP BY a.id"
                ).fetchall():
                    aid = int(r["id"])
                    nm = str(r["name"] or "").strip()
                    cnt = int(r["cnt"] or 0)
                    av = A.public_image(_first_img(str(r["image_urls"] or "")))
                    by_id[aid] = {"id": aid, "name": nm, "avatar": av, "count": cnt}
                    for raw_k in (nm, _norm_cjk(nm)):
                        k = raw_k.strip().lower()
                        if k and (k not in alias_map or cnt > alias_map[k][1]):
                            alias_map[k] = (aid, cnt)
                for r in mconn.execute("SELECT actor_id, name FROM actor_aliases").fetchall():
                    aid = int(r["actor_id"] or 0)
                    if aid not in by_id:
                        continue
                    cnt = by_id[aid]["count"]
                    al = str(r["name"] or "").strip()
                    for raw_k in (al, _norm_cjk(al)):
                        k = raw_k.strip().lower()
                        if k and (k not in alias_map or cnt > alias_map[k][1]):
                            alias_map[k] = (aid, cnt)
        except Exception:
            pass
        # 合并 user.db search_alias 与 name_variant 中的演员别名
        try:
            name_to_id = {v["name"].lower(): aid for aid, v in by_id.items() if v["name"]}
            with A.user_db() as uconn:
                for tbl in ("search_alias", "name_variant"):
                    try:
                        for r in uconn.execute(f"SELECT alias, target FROM {tbl} WHERE kind = 'actor'").fetchall():
                            tgt = str(r["target"] or "").strip().lower()
                            aid = name_to_id.get(tgt, 0)
                            if aid > 0:
                                cnt = by_id[aid]["count"]
                                al = _norm_cjk(str(r["alias"] or ""))
                                if al and (al not in alias_map or cnt > alias_map[al][1]):
                                    alias_map[al] = (aid, cnt)
                    except Exception:
                        pass
        except Exception:
            pass
        # 按长度降序、作品数降序排列，保证长名优先命中
        pairs = sorted([(k, v[0]) for k, v in alias_map.items()], key=lambda x: (-len(x[0]), -by_id.get(x[1], {}).get("count", 0)))
        _ACTOR_IDX_CACHE = (time.time(), by_id, pairs)
        return by_id, pairs


_COMPILATION_KEYWORDS: tuple[str, ...] = (
    "合集", "总集", "总集编", "精选", "精选集", "作品集", "剪辑", "拼盘", "4小时", "8小时", "12小时", "ベスト", "総集編",
)

_STORY_FTS_LOCK = threading.Lock()
_STORY_FTS_STAMP: tuple[float, str] = (0.0, "")


def _cjk_bigrams(text: str) -> str:
    """将中/日文连续字符切分为空格分隔的 2-gram，同时保留 ASCII 词元，适配任意 SQLite FTS5 unicode61。"""
    s = str(text or "").strip().lower()
    if not s:
        return ""
    tokens: list[str] = []
    for run in re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]+|[a-z0-9]+", s):
        if run.isascii():
            if len(run) >= 2:
                tokens.append(run)
        else:
            if len(run) == 1:
                tokens.append(run)
            else:
                for i in range(len(run) - 1):
                    tokens.append(run[i:i + 2])
    return " ".join(tokens)


_STORY_FTS_REBUILDING = False


def _rebuild_story_fts_sync(stamp: str) -> None:
    global _STORY_FTS_STAMP, _STORY_FTS_REBUILDING
    try:
        with _STORY_FTS_LOCK:
            with A.user_db() as uconn:
                uconn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS story_fts USING fts5("
                    "metadata_id UNINDEXED, source UNINDEXED, chapter_idx UNINDEXED, "
                    "start_ms UNINDEXED, title UNINDEXED, excerpt UNINDEXED, body, tokenize='unicode61')"
                )
                uconn.execute("DELETE FROM story_fts")
                batch: list[tuple] = []
                for r in uconn.execute(
                    "SELECT metadata_id, idx, start_ms, title, detail, quote_text FROM media_chapters"
                ).fetchall():
                    raw_b = f"{r['title'] or ''} {r['detail'] or ''} {r['quote_text'] or ''}"
                    bg = _cjk_bigrams(raw_b)
                    if bg:
                        batch.append((
                            int(r["metadata_id"]), "chapter", int(r["idx"]), int(r["start_ms"] or 0),
                            str(r["title"] or ""), str(r["quote_text"] or r["detail"] or "")[:90], bg,
                        ))
                for r in uconn.execute(
                    "SELECT metadata_id, summary FROM media_plot_meta WHERE summary IS NOT NULL AND summary != ''"
                ).fetchall():
                    bg = _cjk_bigrams(str(r["summary"] or ""))
                    if bg:
                        batch.append((
                            int(r["metadata_id"]), "summary", 0, 0, "剧情梗概", str(r["summary"] or "")[:90], bg,
                        ))
                try:
                    for r in uconn.execute(
                        "SELECT metadata_id, story_title, pages_json FROM story_scripts_v2"
                    ).fetchall():
                        st_title = str(r["story_title"] or "")
                        try:
                            pgs = json.loads(r["pages_json"] or "[]")
                        except Exception:
                            pgs = []
                        if not isinstance(pgs, list):
                            continue
                        for pg in pgs:
                            if not isinstance(pg, dict):
                                continue
                            raw_b = f"{st_title} {pg.get('title','')} {pg.get('narration','')} {pg.get('quote','')}"
                            bg = _cjk_bigrams(raw_b)
                            if bg:
                                batch.append((
                                    int(r["metadata_id"]), "story", int(pg.get("idx") or 0),
                                    int(pg.get("start_ms") or 0),
                                    str(pg.get("title") or st_title or "视觉小说"),
                                    str(pg.get("quote") or pg.get("narration") or "")[:90],
                                    bg,
                                ))
                except Exception:
                    pass
                if batch:
                    uconn.executemany(
                        "INSERT INTO story_fts(metadata_id, source, chapter_idx, start_ms, title, excerpt, body) VALUES(?,?,?,?,?,?,?)",
                        batch,
                    )
                uconn.commit()
                _STORY_FTS_STAMP = (time.time(), stamp)
    except Exception:
        pass
    finally:
        _STORY_FTS_REBUILDING = False


def _ensure_story_fts() -> bool:
    """惰性维护 story_fts 全文索引：若索引表已存在，过期重建一律放后台线程，绝不阻塞实时搜索请求！"""
    global _STORY_FTS_STAMP, _STORY_FTS_REBUILDING
    now = time.time()
    if now - _STORY_FTS_STAMP[0] < 60.0 and _STORY_FTS_STAMP[1]:
        return True
    try:
        with A.user_db() as uconn:
            has_tbl = bool(uconn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='story_fts'"
            ).fetchone())
            c1 = uconn.execute("SELECT COUNT(*), COALESCE(MAX(id),0) FROM media_chapters").fetchone()
            c2 = uconn.execute("SELECT COUNT(*), COALESCE(MAX(updated_at),'') FROM media_plot_meta").fetchone()
            try:
                c3 = uconn.execute("SELECT COUNT(*), COALESCE(MAX(updated_at),'') FROM story_scripts_v2").fetchone()
            except Exception:
                c3 = (0, "")
            stamp = f"{c1[0]}:{c1[1]}|{c2[0]}:{c2[1]}|{c3[0]}:{c3[1]}"
            if has_tbl and stamp == _STORY_FTS_STAMP[1]:
                _STORY_FTS_STAMP = (now, stamp)
                return True
            if has_tbl:
                # 已有索引表：先服务当前搜索，异步后台重建防阻塞
                _STORY_FTS_STAMP = (now, _STORY_FTS_STAMP[1] or "existing")
                if not _STORY_FTS_REBUILDING:
                    _STORY_FTS_REBUILDING = True
                    threading.Thread(target=_rebuild_story_fts_sync, args=(stamp,), daemon=True, name="story-fts-bg").start()
                return True
        _rebuild_story_fts_sync(stamp)
        return True
    except Exception:
        return False


def _search_scope_sql(column: str, allowed: set[int] | None, excluded: set[int]) -> tuple[str, list[str]]:
    """用 JSON 传入 ID 集合，在取 Top-K 前过滤且不占用大量 SQLite 参数。"""
    predicates = []
    params = []
    if allowed is not None:
        predicates.append(f"{column} IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(allowed)))
    if excluded:
        predicates.append(f"{column} NOT IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(excluded)))
    return " AND ".join(predicates), params


_CHAPTER_NEGATION = re.compile(r"(?:没有|没|并未|从未|未曾|未能|不曾|不会|不存在)(?:发生|出现|去过|经历)?$")


def _chapter_phrase_offset(text: str, phrase: str) -> int:
    """返回字面证据位置，跳过被直接否定的出现。"""
    if not phrase:
        return -1
    for match in re.finditer(re.escape(phrase), text):
        if not _CHAPTER_NEGATION.search(text[max(0, match.start() - 8):match.start()]):
            return match.start()
    return -1


def _search_story_fts(terms: list[str], hard_set: set[int] | None = None,
                      excluded_set: set[int] | None = None, limit: int = 48) -> list[dict]:
    """通过 FTS5 在章节、梗概与视觉小说正文中毫秒级检索剧情与台词证据。"""
    if not terms or not _ensure_story_fts():
        return []
    q_parts: list[str] = []
    for t in terms[:8]:
        bg = _cjk_bigrams(t)
        if not bg:
            continue
        toks = [x for x in bg.split() if len(x) >= 2]
        if len(toks) == 1:
            q_parts.append(f'"{toks[0]}"')
        elif len(toks) >= 2:
            q_parts.append('"' + " ".join(toks) + '"')
    if not q_parts:
        return []
    fts_q = " OR ".join(q_parts)
    out: list[dict] = []
    try:
        scope_sql, scope_params = _search_scope_sql("metadata_id", hard_set, excluded_set or set())
        where = "story_fts MATCH ?" + (f" AND {scope_sql}" if scope_sql else "")
        with A.user_db() as uconn:
            rows = uconn.execute(
                "SELECT metadata_id, source, chapter_idx, start_ms, title, excerpt, bm25(story_fts) AS rank_s "
                f"FROM story_fts WHERE {where} ORDER BY rank_s ASC LIMIT ?",
                [fts_q, *scope_params, limit],
            ).fetchall()
        for r in rows:
            mid = int(r["metadata_id"])
            out.append({
                "metadata_id": mid,
                "source": str(r["source"] or "chapter"),
                "chapter_idx": int(r["chapter_idx"] or 0),
                "start_ms": int(r["start_ms"] or 0),
                "title": str(r["title"] or ""),
                "excerpt": str(r["excerpt"] or ""),
            })
    except Exception:
        pass
    return out


def _parse_natural_query(raw_q: str) -> dict:
    """结构化优先 + 布尔否定排除 + 实体验证 + 中文 NSFW 自然语言解析：
    0) 精确番号；
    0.5) 布尔否定排除（不要/不看/排除/除了/以外/-，支持排合集、排演员、排标签/题材）；
    1) 真实演员（含 actor_aliases / 简繁 / 日中别名）；
    2) 真实结构化硬条件（出演年龄 / 罩杯 / 身高 / 年份 / 中文字幕 / 无码破解 / 时长 / 评分）；
    3) NSFW 高频概念 + 剧情桥段 + 可选氛围 + 剩余自由词；
    输出带确定性 id 的白盒 chip_objs，供前端一键删除微调。
    """
    q = raw_q.strip()
    q_norm = _norm_cjk(q)
    work = q
    chip_objs: list[dict] = []
    seen_cids: set[str] = set()

    def _add_chip(cid: str, kind: str, label: str, negated: bool = False) -> None:
        if cid not in seen_cids and label:
            seen_cids.add(cid)
            chip_objs.append({"id": cid, "kind": kind, "label": label, "negated": negated})

    # 0. 精确番号检测
    if re.fullmatch(r"[A-Za-z]{2,10}[-_\s]?\d{1,6}[A-Za-z]?", q):
        code_query = q.upper().replace(" ", "-")
        _add_chip(f"code:{code_query}", "code", code_query)
        return {
            "code_query": code_query,
            "terms": [code_query],
            "free_terms": [],
            "concepts": [],
            "concept_chips": {},
            "actors": [],
            "actor_objs": [],
            "plot_tags": [],
            "moods": [],
            "mood_labels": [],
            "constraints": {},
            "exclude": {"compilations": False, "actor_ids": [], "actor_names": [], "tags": [], "uncensored": False, "items": []},
            "chips": [code_query],
            "chip_objs": chip_objs,
            "year": "",
            "pure_structured": True,
        }

    actor_by_id, actor_pairs = _get_actor_index()

    # 0.5 布尔否定排除（不要/不看/排除/不含/去掉/别看/除了/以外/-）
    exclude: dict = {
        "compilations": False,
        "actor_ids": [],
        "actor_names": [],
        "tags": [],
        "uncensored": False,
        "items": [],
    }
    neg_raw_tokens: list[str] = []

    def _collect_neg(m: re.Match) -> str:
        tok = (m.group(1) or "").strip()
        if tok:
            neg_raw_tokens.append(tok)
        return " "

    neg_prefix = r"(?:不要|不看|排除|不含|去掉|剔除|别看|除了)\s*"
    work = re.sub(
        neg_prefix + r"(合集|总集|精选|作品集|拼盘|无码|無碼|破解|流出)(?=的|但)",
        _collect_neg, work,
    )
    work = re.sub(neg_prefix + r"([^\s,，、。;；]+)", _collect_neg, work)
    work = re.sub(r"([^\s,，、。;；]{2,10})\s*(?:以外|除外)", _collect_neg, work)
    work = re.sub(r"(?:^|\s)-([^\s,，、。;；\d][^\s,，、。;；]{0,12})", _collect_neg, work)

    def _register_exclusion(tok: str) -> None:
        t = tok.strip()
        if not t:
            return
        t_norm = _norm_cjk(t)
        # a) 合集/总集编快捷排除
        if any(ck in t for ck in ("合集", "总集", "精选", "作品集", "剪辑", "拼盘")):
            exclude["compilations"] = True
            ex_id = "ex:compilations"
            if not any(it["id"] == ex_id for it in exclude["items"]):
                exclude["items"].append({"id": ex_id, "kind": "compilations", "label": "合集", "tags": list(_COMPILATION_KEYWORDS)})
                _add_chip(ex_id, "exclude", "排除 合集", negated=True)
            return
        # b) 无码排除
        if t in ("无码", "無碼", "破解", "流出"):
            exclude["uncensored"] = True
            ex_id = "ex:uncensored"
            if not any(it["id"] == ex_id for it in exclude["items"]):
                exclude["items"].append({"id": ex_id, "kind": "uncensored", "label": "无码", "tags": []})
                _add_chip(ex_id, "exclude", "排除 无码", negated=True)
            return
        # c) 排除演员（单人或由明确连接词串起的已知演员）。
        actor_terms = [t_norm]
        if not any(k == t_norm for k, _ in actor_pairs):
            actor_terms = re.split(r"\s*(?:或者|以及|或|和|与)\s*", t_norm)
        matched_aids = [next((aid for k, aid in actor_pairs if k == term), None) for term in actor_terms]
        if all(aid is not None for aid in matched_aids):
            for aid in matched_aids:
                ao = actor_by_id[aid]
                if aid not in exclude["actor_ids"]:
                    exclude["actor_ids"].append(aid)
                    exclude["actor_names"].append(ao["name"])
                    ex_id = f"ex:actor:{aid}"
                    exclude["items"].append({"id": ex_id, "kind": "actor", "actor_id": aid, "label": ao["name"], "tags": []})
                    _add_chip(ex_id, "exclude", f"排除 {ao['name']}", negated=True)
            return
        # d) 排除同义词组或普通标签/关键词（如 不要NTR -> 排除 NTR/出轨/绿帽/寝取/白天出轨）
        exp_tags: list[str] = [t]
        for label, triggers, expansions in _NSFW_SYNONYM_GROUPS:
            if t.lower() in [tr.lower() for tr in triggers] or t.lower() == label.lower():
                for x in triggers + expansions:
                    if x not in exp_tags:
                        exp_tags.append(x)
                break
        ex_id = f"ex:tag:{t}"
        if not any(it["id"] == ex_id for it in exclude["items"]):
            exclude["items"].append({"id": ex_id, "kind": "tag", "label": t, "tags": exp_tags[:10]})
            for tg in exp_tags[:10]:
                if tg not in exclude["tags"]:
                    exclude["tags"].append(tg)
            _add_chip(ex_id, "exclude", f"排除 {t}", negated=True)

    for nt in neg_raw_tokens:
        _register_exclusion(nt)

    # 1. 真实演员识别（actors.name + actor_aliases + 简繁归一，最优先命中！）
    hit_actor_objs: list[dict] = []
    hit_actor_ids: set[int] = set()
    work_norm = _norm_cjk(work)
    actor_text = work_norm
    actor_spans: list[tuple[int, int, int]] = []
    actor_groups: list[list[int]] = []

    if work_norm:
        for k, aid in actor_pairs:
            if k == work_norm and aid not in hit_actor_ids and aid not in exclude["actor_ids"]:
                hit_actor_ids.add(aid)
                hit_actor_objs.append(actor_by_id[aid])
                work = ""
                work_norm = ""
                break
    if work_norm:
        for k, aid in actor_pairs:
            if len(k) < 2 or (k.isascii() and len(k) < 4):
                continue
            if aid in exclude["actor_ids"]:
                continue
            offset = work_norm.find(k)
            if offset >= 0:
                if aid not in hit_actor_ids:
                    hit_actor_ids.add(aid)
                    hit_actor_objs.append(actor_by_id[aid])
                    actor_spans.append((offset, offset + len(k), aid))
                work_norm = work_norm.replace(k, " " * len(k))
                work = re.sub(re.escape(k), " ", work, flags=re.IGNORECASE)
                if len(hit_actor_objs) >= 3:
                    break
    if not hit_actor_objs and not exclude["items"] and 2 <= len(work_norm) <= 8 and not re.search(r"\d", work_norm):
        prefix_cands: dict[int, tuple[int, int, int, int, dict]] = {}
        for k, aid in actor_pairs:
            if len(k) < 2 or not k.startswith(work_norm) or aid in exclude["actor_ids"]:
                continue
            ao = actor_by_id.get(aid)
            if not ao:
                continue
            pname_norm = _norm_cjk(str(ao.get("name") or ""))
            is_primary = 0 if pname_norm.startswith(work_norm) else 1
            cnt = int(ao.get("count") or 0)
            rank_key = (is_primary, -cnt, len(pname_norm or k), aid, ao)
            prev = prefix_cands.get(aid)
            if prev is None or rank_key[:4] < prev[:4]:
                prefix_cands[aid] = rank_key
        if prefix_cands:
            ordered_p = sorted(prefix_cands.values(), key=lambda x: x[:4])
            if any(x[1] < 0 for x in ordered_p):
                ordered_p = [x for x in ordered_p if x[1] < 0]
            for _, _, _, aid, ao in ordered_p[:6]:
                hit_actor_ids.add(aid)
                hit_actor_objs.append(ao)
            work = ""
            work_norm = ""
            actor_groups = [[int(ao["id"]) for ao in hit_actor_objs]]

    if actor_spans:
        last_end = 0
        for start, end, aid in sorted(actor_spans):
            connector = actor_text[last_end:start].strip()
            if actor_groups and connector in ("或", "或者", "or"):
                actor_groups[-1].append(aid)
                work = re.sub(r"(?<!\S)(?:或者|或|or)(?!\S)", " ", work, count=1, flags=re.IGNORECASE)
            else:
                actor_groups.append([aid])
            last_end = end

    for ao in hit_actor_objs:
        _add_chip(f"actor:{ao['id']}", "actor", ao["name"])

    # 2. 真实结构化硬条件解析（年龄 / 罩杯 / 身高 / 年份 / 字幕 / 无码破解 / 时长 / 高分）
    constraints: dict = {}
    cur_year = time.localtime().tm_year

    m_age_rng = re.search(r"(\d{2})\s*[-~到至]\s*(\d{2})\s*岁", work)
    if m_age_rng:
        a1, a2 = int(m_age_rng.group(1)), int(m_age_rng.group(2))
        constraints["age_min"], constraints["age_max"] = min(a1, a2), max(a1, a2)
        _add_chip("age", "filter", f"{constraints['age_min']}–{constraints['age_max']}岁")
        work = work.replace(m_age_rng.group(0), " ")
    else:
        m_age_max = re.search(r"(?:小于|不到|不超过|低于|未满)\s*(\d{2})\s*岁|(\d{2})\s*岁\s*(?:以下|以内|之下|之前)", work)
        if m_age_max:
            val = int(m_age_max.group(1) or m_age_max.group(2))
            constraints["age_max"] = val
            _add_chip("age", "filter", f"≤ {val}岁")
            work = work.replace(m_age_max.group(0), " ")
        m_age_min = re.search(r"(?:大于|超过|高于|满)\s*(\d{2})\s*岁|(\d{2})\s*岁\s*(?:以上|之后|之上)", work)
        if m_age_min:
            val = int(m_age_min.group(1) or m_age_min.group(2))
            constraints["age_min"] = val
            _add_chip("age", "filter", f"≥ {val}岁")
            work = work.replace(m_age_min.group(0), " ")
        if "age_min" not in constraints and "age_max" not in constraints:
            m_age_eq = re.search(r"(\d{2})\s*岁", work)
            if m_age_eq:
                val = int(m_age_eq.group(1))
                constraints["age_min"] = val
                constraints["age_max"] = val
                _add_chip("age", "filter", f"{val}岁")
                work = work.replace(m_age_eq.group(0), " ")

    m_cup_rng = re.search(r"([A-Ka-k])\s*[-~到至]\s*([A-Ka-k])\s*(?:罩杯|杯)", work)
    if m_cup_rng:
        c1, c2 = m_cup_rng.group(1).upper(), m_cup_rng.group(2).upper()
        constraints["cup_min"], constraints["cup_max"] = min(c1, c2), max(c1, c2)
        _add_chip("cup", "filter", f"{constraints['cup_min']}–{constraints['cup_max']}杯")
        work = work.replace(m_cup_rng.group(0), " ")
    else:
        m_cup_min = re.search(r"([A-Ka-k])\s*(?:罩杯|杯)\s*(?:以上|\+)", work)
        if m_cup_min:
            c1 = m_cup_min.group(1).upper()
            constraints["cup_min"] = c1
            _add_chip("cup", "filter", f"≥ {c1}杯")
            work = work.replace(m_cup_min.group(0), " ")
        else:
            m_cup_max = re.search(r"([A-Ka-k])\s*(?:罩杯|杯)\s*(?:以下)", work)
            if m_cup_max:
                c1 = m_cup_max.group(1).upper()
                constraints["cup_max"] = c1
                _add_chip("cup", "filter", f"≤ {c1}杯")
                work = work.replace(m_cup_max.group(0), " ")
            else:
                m_cup_eq = re.search(r"([A-Ka-k])\s*(?:罩杯|杯)", work)
                if m_cup_eq:
                    c1 = m_cup_eq.group(1).upper()
                    constraints["cup_min"] = c1
                    constraints["cup_max"] = c1
                    _add_chip("cup", "filter", f"{c1}杯")
                    work = work.replace(m_cup_eq.group(0), " ")

    m_h_min = re.search(r"(?:身高)?\s*(1[4-9]\d)\s*(?:cm|厘米)?\s*(?:以上|\+)", work, flags=re.IGNORECASE)
    if m_h_min:
        constraints["height_min"] = int(m_h_min.group(1))
        _add_chip("height", "filter", f"≥ {constraints['height_min']}cm")
        work = work.replace(m_h_min.group(0), " ")
    m_h_max = re.search(r"(?:身高)?\s*(1[4-9]\d)\s*(?:cm|厘米)?\s*(?:以下)", work, flags=re.IGNORECASE)
    if m_h_max:
        constraints["height_max"] = int(m_h_max.group(1))
        _add_chip("height", "filter", f"≤ {constraints['height_max']}cm")
        work = work.replace(m_h_max.group(0), " ")

    year_filter = ""
    m_yr_rng = re.search(r"(20\d{2})\s*[-~到至]\s*(20\d{2})\s*年?", work)
    if m_yr_rng:
        y1, y2 = int(m_yr_rng.group(1)), int(m_yr_rng.group(2))
        constraints["year_min"], constraints["year_max"] = min(y1, y2), max(y1, y2)
        _add_chip("year", "filter", f"{constraints['year_min']}–{constraints['year_max']}")
        work = work.replace(m_yr_rng.group(0), " ")
    else:
        m_yr_min = re.search(r"(20\d{2})\s*年?\s*(?:以后|之后|以来|以上)", work)
        if m_yr_min:
            constraints["year_min"] = int(m_yr_min.group(1))
            _add_chip("year", "filter", f"{constraints['year_min']}+")
            work = work.replace(m_yr_min.group(0), " ")
        else:
            m_yr_max = re.search(r"(20\d{2})\s*年?\s*(?:以前|之前|以下)", work)
            if m_yr_max:
                constraints["year_max"] = int(m_yr_max.group(1))
                _add_chip("year", "filter", f"≤ {constraints['year_max']}")
                work = work.replace(m_yr_max.group(0), " ")
            else:
                m_yr = re.search(r"(20\d{2}|19\d{2})\s*年?", work)
                if m_yr:
                    year_filter = m_yr.group(1)
                    constraints["year_min"] = int(year_filter)
                    constraints["year_max"] = int(year_filter)
                    _add_chip("year", "filter", year_filter)
                    work = work.replace(m_yr.group(0), " ")
                elif any(w in work for w in ("近两年", "近2年", "最近两年")):
                    constraints["year_min"] = cur_year - 1
                    _add_chip("year", "filter", f"{cur_year - 1}+")
                    work = re.sub(r"近两年|近2年|最近两年", " ", work)
                elif "今年" in work:
                    constraints["year_min"] = cur_year
                    _add_chip("year", "filter", f"{cur_year}")
                    work = work.replace("今年", " ")

    if re.search(r"中文字幕|有中字|带字幕|有字幕|中字", work):
        constraints["has_subtitle"] = True
        _add_chip("sub", "filter", "中文字幕")
        work = re.sub(r"中文字幕|有中字|带字幕|有字幕|中字", " ", work)
    if re.search(r"无码|無碼|破解|流出|去码", work):
        constraints["uncensored"] = True
        _add_chip("uncensored", "filter", "无码/破解")
        work = re.sub(r"无码|無碼|破解|流出|去码", " ", work)
    m_rt = re.search(r"(\d+)\s*小时以上|(\d{2,3})\s*分钟以上", work)
    if m_rt:
        rt_v = int(m_rt.group(1)) * 60 if m_rt.group(1) else int(m_rt.group(2))
        constraints["runtime_min"] = rt_v
        _add_chip("runtime", "filter", f"≥ {rt_v}分")
        work = work.replace(m_rt.group(0), " ")
    m_sc = re.search(r"(\d(?:\.\d)?)\s*分以上", work)
    if m_sc:
        constraints["score_min"] = float(m_sc.group(1))
        _add_chip("score", "filter", f"≥ {m_sc.group(1)}分")
        work = work.replace(m_sc.group(0), " ")
    elif re.search(r"高分|口碑|好评", work):
        constraints["sort_by_score"] = True
        _add_chip("score", "filter", "高分")
        work = re.sub(r"高分|口碑|好评", " ", work)

    # 3. 剩余语义：NSFW 高频概念 + 同义展开
    concepts: list[str] = []
    concept_chips: dict[str, str] = {}
    expanded_terms: list[str] = []
    for label, triggers, expansions in _NSFW_SYNONYM_GROUPS:
        hit_this = False
        matched_kw = ""
        for kw in sorted(triggers, key=lambda s: -len(s)):
            if kw.lower() in work.lower():
                hit_this = True
                if not matched_kw:
                    matched_kw = kw
                if kw not in expanded_terms:
                    expanded_terms.append(kw)
                work = re.sub(re.escape(kw), " ", work, flags=re.IGNORECASE)
        if hit_this:
            if label not in concepts:
                concepts.append(label)
                lbl_c = matched_kw if len(matched_kw) >= 2 else label
                concept_chips[label] = lbl_c
                _add_chip(f"concept:{label}", "concept", lbl_c)
            for ex in expansions:
                if ex not in expanded_terms:
                    expanded_terms.append(ex)

    # 4. 剧情桥段子串匹配
    hit_plot_tags: list[str] = []
    if work.strip():
        try:
            with A.user_db() as uconn:
                for r in uconn.execute("SELECT name FROM plot_tags WHERE count > 0 ORDER BY length(name) DESC LIMIT 160").fetchall():
                    nm = str(r["name"]).strip()
                    if nm and len(nm) >= 2 and nm in work:
                        hit_plot_tags.append(nm)
                        _add_chip(f"plot:{nm}", "plot", nm)
                        work = work.replace(nm, " ")
        except Exception:
            pass

    # 5. 可选视觉氛围词
    moods: list[str] = []
    mood_labels: list[str] = []
    if work.strip():
        for mkey, (mlabel, kws) in _VISUAL_MOOD_MAP.items():
            for kw in kws:
                if kw in work:
                    if mkey not in moods:
                        moods.append(mkey)
                        mood_labels.append(mlabel)
                        _add_chip(f"mood:{mkey}", "mood", mlabel)
                    work = work.replace(kw, " ")

    # 6. 剩余自由分片 + 去停用词
    stop = {"的", "里", "在", "有", "和", "与", "及", "以及", "带", "被", "住", "风格", "画风", "质感", "片", "影片", "电影", "那种", "一个", "一些", "画面", "场景", "想要", "找", "搜", "看", "作品", "演员", "女优", "但是", "但", "而且", "并且", "然后", "很", "非常"}
    rem_tokens = [w.strip() for w in re.split(r"[\s,，、。/+\-_]+", work) if len(w.strip()) >= 1]
    free_terms: list[str] = []
    for t in rem_tokens:
        if t in stop or t == year_filter:
            continue
        if len(t) >= 5 and all("\u4e00" <= ch <= "\u9fff" for ch in t):
            parts = [p.strip() for p in re.split(r"[的在里和与带被住]+", t) if len(p.strip()) >= 2 and p.strip() not in stop]
            for p0 in (parts or [t]):
                if p0 not in free_terms:
                    free_terms.append(p0)
        else:
            if t not in free_terms:
                free_terms.append(t)
    for ft in free_terms[:4]:
        if len(ft) >= 2:
            _add_chip(f"free:{ft}", "free", ft)

    has_hard = bool(hit_actor_objs or constraints or exclude["items"])
    has_sem = bool(concepts or hit_plot_tags or moods or free_terms)
    pure_structured = has_hard and not has_sem

    hit_actors = [ao["name"] for ao in hit_actor_objs]
    all_terms = list(dict.fromkeys(hit_actors + hit_plot_tags + expanded_terms + free_terms))
    if not all_terms and not moods and not has_hard and not exclude["items"]:
        all_terms = [q]
    return {
        "code_query": "",
        "terms": all_terms[:16],
        "free_terms": free_terms[:6],
        "concepts": concepts[:6],
        "concept_chips": concept_chips,
        "actors": hit_actors[:3],
        "actor_objs": hit_actor_objs[:6],
        "actor_groups": actor_groups,
        "plot_tags": hit_plot_tags[:4],
        "moods": moods[:2],
        "mood_labels": mood_labels[:2],
        "constraints": constraints,
        "exclude": exclude,
        "chips": [c["label"] for c in chip_objs][:10],
        "chip_objs": chip_objs[:10],
        "year": year_filter,
        "pure_structured": pure_structured,
        "ai_tag_groups": [],
    }


def _apply_drop_chips(parsed: dict, drop_ids: list[str]) -> dict:
    """支持前端白盒胶囊一键点 × 剔除任意条件后零改字重查。"""
    drops = {str(x).strip() for x in (drop_ids or []) if str(x).strip()}
    if not drops:
        return parsed
    cons = dict(parsed.get("constraints") or {})
    if "age" in drops:
        cons.pop("age_min", None)
        cons.pop("age_max", None)
    if "cup" in drops:
        cons.pop("cup_min", None)
        cons.pop("cup_max", None)
    if "height" in drops:
        cons.pop("height_min", None)
        cons.pop("height_max", None)
    if "year" in drops:
        cons.pop("year_min", None)
        cons.pop("year_max", None)
        parsed["year"] = ""
    if "sub" in drops:
        cons.pop("has_subtitle", None)
    if "uncensored" in drops:
        cons.pop("uncensored", None)
    if "runtime" in drops:
        cons.pop("runtime_min", None)
    if "score" in drops:
        cons.pop("score_min", None)
        cons.pop("sort_by_score", None)
    parsed["constraints"] = cons

    # 剔除演员
    actor_objs = [ao for ao in (parsed.get("actor_objs") or []) if f"actor:{ao['id']}" not in drops]
    parsed["actor_objs"] = actor_objs
    parsed["actors"] = [ao["name"] for ao in actor_objs]
    kept_actor_ids = {int(ao["id"]) for ao in actor_objs}
    parsed["actor_groups"] = [
        remaining for group in (parsed.get("actor_groups") or [])
        if (remaining := [aid for aid in group if aid in kept_actor_ids])
    ]

    # 剔除概念 / 剧情桥段 / 氛围 / 自由词 / AI 分组
    concepts = [c for c in (parsed.get("concepts") or []) if f"concept:{c}" not in drops]
    parsed["concepts"] = concepts
    plot_tags = [pt for pt in (parsed.get("plot_tags") or []) if f"plot:{pt}" not in drops]
    parsed["plot_tags"] = plot_tags
    moods = []
    mood_labels = []
    for mk, ml in zip(parsed.get("moods") or [], parsed.get("mood_labels") or []):
        if f"mood:{mk}" not in drops:
            moods.append(mk)
            mood_labels.append(ml)
    parsed["moods"] = moods
    parsed["mood_labels"] = mood_labels
    free_terms = [ft for ft in (parsed.get("free_terms") or []) if f"free:{ft}" not in drops]
    parsed["free_terms"] = free_terms
    ai_groups = [g for g in (parsed.get("ai_tag_groups") or []) if f"ai:{g[0]}" not in drops]
    parsed["ai_tag_groups"] = ai_groups
    vis_clauses = [vc for vc in (parsed.get("visual_clauses") or []) if isinstance(vc, dict) and f"vis:{vc.get('label','')}" not in drops]
    parsed["visual_clauses"] = vis_clauses
    story_clauses = [sc for sc in (parsed.get("story_clauses") or []) if isinstance(sc, dict) and f"story:{sc.get('label','')}" not in drops]
    parsed["story_clauses"] = story_clauses

    # 剔除布尔排除项
    ex = parsed.get("exclude") or {}
    kept_ex = [it for it in (ex.get("items") or []) if it.get("id") not in drops]
    new_ex = {
        "compilations": any(it.get("kind") == "compilations" for it in kept_ex),
        "actor_ids": [int(it["actor_id"]) for it in kept_ex if it.get("kind") == "actor" and it.get("actor_id")],
        "actor_names": [str(it["label"]) for it in kept_ex if it.get("kind") == "actor"],
        "tags": list(dict.fromkeys([tg for it in kept_ex if it.get("kind") == "tag" for tg in (it.get("tags") or [])])),
        "uncensored": any(it.get("kind") == "uncensored" for it in kept_ex),
        "items": kept_ex,
    }
    parsed["exclude"] = new_ex

    # 重算 expanded terms & chip_objs
    exp_terms: list[str] = []
    for label, triggers, expansions in _NSFW_SYNONYM_GROUPS:
        if label in concepts:
            for x in triggers[:3] + expansions:
                if x not in exp_terms:
                    exp_terms.append(x)
    for _, kws in ai_groups:
        for kw in kws:
            if kw not in exp_terms:
                exp_terms.append(kw)
    for sc in story_clauses:
        for kw in (sc.get("keywords") or []):
            if kw not in exp_terms:
                exp_terms.append(kw)
    parsed["terms"] = list(dict.fromkeys(parsed["actors"] + plot_tags + exp_terms + free_terms + (parsed.get("soft_tags") or [])))[:16]
    chip_objs = [c for c in (parsed.get("chip_objs") or []) if c.get("id") not in drops]
    parsed["chip_objs"] = chip_objs
    parsed["chips"] = [c["label"] for c in chip_objs]
    has_hard = bool(actor_objs or cons or kept_ex)
    has_sem = bool(concepts or plot_tags or moods or free_terms or ai_groups or vis_clauses or story_clauses)
    parsed["pure_structured"] = has_hard and not has_sem
    return parsed


def _build_exclude_sql(exclude: dict, alias: str = "m") -> tuple[list[str], list]:
    """把布尔排除规则编译为 SQL NOT EXISTS / NOT LIKE 子句。"""
    clauses: list[str] = []
    params: list = []
    if not exclude:
        return clauses, params
    if exclude.get("compilations"):
        t_or = " OR ".join("t_ex.name LIKE ?" for _ in _COMPILATION_KEYWORDS)
        clauses.append(
            f"NOT EXISTS (SELECT 1 FROM metadata_tags mt_ex JOIN tags t_ex ON t_ex.id = mt_ex.tag_id "
            f"WHERE mt_ex.metadata_id = {alias}.id AND ({t_or}))"
        )
        params.extend([f"%{k}%" for k in _COMPILATION_KEYWORDS])
        for tk in ("合集", "精选", "総集編", "ベスト", "4小时", "8小时", "12小时"):
            clauses.append(f"COALESCE({alias}.title,'') NOT LIKE ?")
            params.append(f"%{tk}%")
    if exclude.get("uncensored"):
        clauses.append(
            f"NOT EXISTS (SELECT 1 FROM media_files f_ex WHERE f_ex.metadata_id = {alias}.id "
            f"AND UPPER(COALESCE(f_ex.mosaic,'')) IN ('UNCENSORED','LEAKED','CRACKED'))"
        )
        clauses.append(
            f"NOT EXISTS (SELECT 1 FROM metadata_tags mt_ex JOIN tags t_ex ON t_ex.id = mt_ex.tag_id "
            f"WHERE mt_ex.metadata_id = {alias}.id AND (t_ex.name LIKE '%无码%' OR t_ex.name LIKE '%破解%'))"
        )
    for ex_aid in (exclude.get("actor_ids") or [])[:5]:
        clauses.append(f"NOT EXISTS (SELECT 1 FROM metadata_actors ma_ex WHERE ma_ex.metadata_id = {alias}.id AND ma_ex.actor_id = ?)")
        params.append(int(ex_aid))
    ex_tags = [str(t).strip() for t in (exclude.get("tags") or []) if str(t).strip()][:16]
    if ex_tags:
        t_or = " OR ".join("t_ex2.name LIKE ?" for _ in ex_tags)
        clauses.append(
            f"NOT EXISTS (SELECT 1 FROM metadata_tags mt_ex2 JOIN tags t_ex2 ON t_ex2.id = mt_ex2.tag_id "
            f"WHERE mt_ex2.metadata_id = {alias}.id AND ({t_or}))"
        )
        params.extend([f"%{t}%" for t in ex_tags])
        # 同时排除标题中直接包含首个核心排除词的片
        for item in (exclude.get("items") or []):
            if item.get("kind") == "tag" and item.get("label"):
                clauses.append(f"COALESCE({alias}.title,'') NOT LIKE ?")
                params.append(f"%{item['label']}%")
    return clauses, params


def _get_excluded_mids(exclude: dict) -> set[int]:
    """当仅有布尔排除 + 纯语义搜索时，快速计算被排除的 metadata_id 集合（覆盖标签 + 桥段 + 演员 + 合集）。"""
    if not exclude or not (exclude.get("items") or []):
        return set()
    ex_set: set[int] = set()
    try:
        with A.amane_db() as mconn:
            if exclude.get("compilations"):
                t_or = " OR ".join("t.name LIKE ?" for _ in _COMPILATION_KEYWORDS)
                for r in mconn.execute(
                    f"SELECT DISTINCT mt.metadata_id FROM metadata_tags mt JOIN tags t ON t.id = mt.tag_id WHERE {t_or}",
                    [f"%{k}%" for k in _COMPILATION_KEYWORDS],
                ).fetchall():
                    ex_set.add(int(r[0]))
                for r in mconn.execute(
                    "SELECT id FROM metadata WHERE title LIKE '%合集%' OR title LIKE '%精选%' OR title LIKE '%総集編%' OR title LIKE '%ベスト%' OR title LIKE '%4小时%' OR title LIKE '%8小时%'"
                ).fetchall():
                    ex_set.add(int(r[0]))
            if exclude.get("uncensored"):
                for r in mconn.execute(
                    "SELECT DISTINCT metadata_id FROM media_files WHERE UPPER(COALESCE(mosaic,'')) IN ('UNCENSORED','LEAKED','CRACKED')"
                ).fetchall():
                    ex_set.add(int(r[0]))
            for aid in (exclude.get("actor_ids") or [])[:5]:
                for r in mconn.execute("SELECT metadata_id FROM metadata_actors WHERE actor_id = ?", (int(aid),)).fetchall():
                    ex_set.add(int(r[0]))
            ex_tags = [str(t).strip() for t in (exclude.get("tags") or []) if str(t).strip()][:16]
            if ex_tags:
                t_or = " OR ".join("t.name LIKE ?" for _ in ex_tags)
                for r in mconn.execute(
                    f"SELECT DISTINCT mt.metadata_id FROM metadata_tags mt JOIN tags t ON t.id = mt.tag_id WHERE {t_or}",
                    [f"%{t}%" for t in ex_tags],
                ).fetchall():
                    ex_set.add(int(r[0]))
                for it in (exclude.get("items") or []):
                    if it.get("kind") == "tag" and it.get("label"):
                        for r in mconn.execute("SELECT id FROM metadata WHERE title LIKE ?", (f"%{it['label']}%",)).fetchall():
                            ex_set.add(int(r[0]))
    except Exception:
        pass
    # 同步排除 user.db 的 plot_tags 命中
    ex_tags = [str(t).strip() for t in (exclude.get("tags") or []) if str(t).strip()][:12]
    if ex_tags:
        try:
            with A.user_db() as uconn:
                p_or = " OR ".join("pt.name LIKE ?" for _ in ex_tags)
                for r in uconn.execute(
                    f"SELECT DISTINCT mpt.metadata_id FROM media_plot_tags mpt JOIN plot_tags pt ON pt.id = mpt.tag_id WHERE {p_or}",
                    [f"%{t}%" for t in ex_tags],
                ).fetchall():
                    ex_set.add(int(r[0]))
        except Exception:
            pass
    return ex_set


def _resolve_hard_constraints(parsed: dict) -> list[int] | None:
    """将演员 / 出演年龄 / 罩杯 / 身高 / 年份 / 中文字幕 / 无码破解 / 时长 / 评分 + 布尔排除编译为真实 SQL 精确筛选。
    无任何硬条件时返回 None；有硬条件时返回满足全部硬条件的 metadata_id 列表。
    """
    actor_objs: list[dict] = parsed.get("actor_objs") or []
    cons: dict = parsed.get("constraints") or {}
    exclude: dict = parsed.get("exclude") or {}
    if not actor_objs and not cons and not exclude.get("items"):
        return None

    where_parts: list[str] = ["1=1"]
    params: list = []

    actor_ids = [int(ao["id"]) for ao in actor_objs]
    # 同组演员是 OR，各组之间是 AND。
    for group in parsed.get("actor_groups") or [[aid] for aid in actor_ids]:
        placeholders = ",".join("?" for _ in group)
        where_parts.append(
            "EXISTS (SELECT 1 FROM metadata_actors ma0 WHERE ma0.metadata_id = m.id "
            f"AND ma0.actor_id IN ({placeholders}))"
        )
        params.extend(group)

    # 2. 演员生理/属性硬约束（出演年龄 / 罩杯 / 身高，限定非男优）
    actor_sub: list[str] = ["ma1.metadata_id = m.id", "UPPER(COALESCE(a1.gender,'FEMALE')) != 'MALE'"]
    actor_sub_p: list = []
    if "age_min" in cons or "age_max" in cons:
        actor_sub.append("length(a1.birthday) >= 10")
        age_expr = "(julianday(CASE WHEN length(m.release) >= 10 THEN substr(m.release,1,10) ELSE date('now') END) - julianday(substr(a1.birthday,1,10))) / 365.25"
        lo_a = float(cons.get("age_min", 16))
        hi_a = float(cons.get("age_max", 70))
        actor_sub.append(f"({age_expr} BETWEEN ? AND ?)")
        actor_sub_p.extend([lo_a, hi_a])
    if "cup_min" in cons:
        actor_sub.append("length(a1.cup) = 1 AND UPPER(a1.cup) >= ?")
        actor_sub_p.append(str(cons["cup_min"]).upper())
    if "cup_max" in cons:
        actor_sub.append("length(a1.cup) = 1 AND UPPER(a1.cup) <= ?")
        actor_sub_p.append(str(cons["cup_max"]).upper())
    if "height_min" in cons:
        actor_sub.append("CAST(a1.height AS INTEGER) >= ?")
        actor_sub_p.append(int(cons["height_min"]))
    if "height_max" in cons:
        actor_sub.append("CAST(a1.height AS INTEGER) BETWEEN 120 AND ?")
        actor_sub_p.append(int(cons["height_max"]))
    if len(actor_sub) > 2:
        if actor_ids:
            placeholders = ",".join("?" for _ in actor_ids)
            actor_sub.append(f"ma1.actor_id IN ({placeholders})")
            actor_sub_p.extend(actor_ids)
        where_parts.append(
            f"EXISTS (SELECT 1 FROM metadata_actors ma1 JOIN actors a1 ON a1.id = ma1.actor_id WHERE {' AND '.join(actor_sub)})"
        )
        params.extend(actor_sub_p)

    # 3. 发行年份
    if "year_min" in cons:
        where_parts.append("substr(m.release,1,4) >= ?")
        params.append(str(int(cons["year_min"])))
    if "year_max" in cons:
        where_parts.append("length(m.release) >= 4 AND substr(m.release,1,4) <= ?")
        params.append(str(int(cons["year_max"])))

    # 4. 中文字幕
    if cons.get("has_subtitle"):
        where_parts.append(
            "(EXISTS (SELECT 1 FROM media_files f1 WHERE f1.metadata_id = m.id AND (f1.has_subtitle_in_name = 1 OR f1.has_external_subtitle = 1)) "
            "OR EXISTS (SELECT 1 FROM metadata_tags mt_s JOIN tags t_s ON t_s.id = mt_s.tag_id WHERE mt_s.metadata_id = m.id AND t_s.name LIKE '%中文字幕%'))"
        )

    # 5. 无码 / 破解
    if cons.get("uncensored"):
        where_parts.append(
            "(EXISTS (SELECT 1 FROM media_files f2 WHERE f2.metadata_id = m.id AND UPPER(COALESCE(f2.mosaic,'')) IN ('UNCENSORED','LEAKED','CRACKED')) "
            "OR EXISTS (SELECT 1 FROM metadata_tags mt_u JOIN tags t_u ON t_u.id = mt_u.tag_id WHERE mt_u.metadata_id = m.id AND (t_u.name LIKE '%无码%' OR t_u.name LIKE '%破解%')))"
        )

    # 6. 时长
    if "runtime_min" in cons:
        where_parts.append("CAST(m.runtime AS INTEGER) >= ?")
        params.append(int(cons["runtime_min"]))

    # 7. 布尔否定排除（NOT EXISTS）
    ex_clauses, ex_params = _build_exclude_sql(exclude, alias="m")
    where_parts.extend(ex_clauses)
    params.extend(ex_params)

    try:
        with A.amane_db() as mconn:
            rows = mconn.execute(
                f"SELECT m.id, m.scores, m.release FROM metadata m WHERE {' AND '.join(where_parts)} "
                "ORDER BY m.release DESC, m.id DESC",
                params,
            ).fetchall()
    except Exception:
        return []

    score_min = float(cons.get("score_min") or 0.0)
    sort_sc = bool(cons.get("sort_by_score") or score_min > 0)
    if not sort_sc:
        return [int(r["id"]) for r in rows]
    filtered: list[tuple[float, str, int]] = []
    for r in rows:
        sc = _parse_score(str(r["scores"] or ""))
        if score_min > 0 and sc < score_min:
            continue
        filtered.append((sc, str(r["release"] or ""), int(r["id"])))
    filtered.sort(key=lambda x: x[0], reverse=True)
    return [x[2] for x in filtered]


def _lookup_user_lexicon(raw_q: str, free_terms: list[str]) -> tuple[list[str], list[float], list[str], list[float]]:
    """0ms 检索用户个人口癖记忆（user_search_lexicon）+ 全局视觉审美质心（__GLOBAL_TASTE__）。"""
    q_norm = raw_q.strip().lower()
    learned_terms: list[str] = []
    learned_vecs: list[list[float]] = []
    matched_phrases: list[str] = []
    global_taste: list[float] = []
    try:
        with A.user_db() as uconn:
            gt = uconn.execute("SELECT vec_blob FROM user_search_lexicon WHERE phrase = '__GLOBAL_TASTE__'").fetchone()
            if gt and gt["vec_blob"]:
                global_taste = _unpack_vec(gt["vec_blob"])
            rows = uconn.execute(
                "SELECT phrase, terms_json, vec_blob, clicks FROM user_search_lexicon "
                "WHERE phrase != '__GLOBAL_TASTE__' ORDER BY clicks DESC, updated_at DESC LIMIT 200"
            ).fetchall()
        for r in rows:
            ph = str(r["phrase"] or "").strip().lower()
            if not ph or len(ph) < 2:
                continue
            # 仅精确命中整句，或命中尚未识别的自由口癖，避免旧历史词污染标准多词组合（如「学生制服 黑丝」）
            hit_free = any(len(ft) >= 2 and (ph == ft.lower() or ph in ft.lower()) for ft in free_terms)
            if ph == q_norm or hit_free:
                matched_phrases.append(str(r["phrase"]))
                try:
                    ts = json.loads(r["terms_json"] or "[]")
                    for t in ts[:6]:
                        t_s = str(t).strip()
                        if t_s and t_s not in learned_terms:
                            learned_terms.append(t_s)
                except Exception:
                    pass
                if r["vec_blob"]:
                    v = _unpack_vec(r["vec_blob"])
                    if v:
                        learned_vecs.append(v)
    except Exception:
        pass
    return learned_terms[:8], _mean_vec(learned_vecs), matched_phrases[:3], global_taste


def _fuzzy_bigram_tags(free_terms: list[str]) -> list[str]:
    """0ms 中文字符 2-gram 模糊匹配：即使口癖没精确撞上标签名，也能召回最相近的真实标签与剧情桥段。"""
    bigrams: set[str] = set()
    chars: set[str] = set()
    for ft in free_terms:
        s = re.sub(r"\s+", "", ft)
        for i in range(len(s) - 1):
            bigrams.add(s[i:i + 2])
        for ch in s:
            if "\u4e00" <= ch <= "\u9fff":
                chars.add(ch)
    if not bigrams and len(chars) < 2:
        return []
    scored: list[tuple[float, str]] = []
    try:
        with A.amane_db() as mconn:
            trows = mconn.execute(
                "SELECT t.name, COUNT(mt.metadata_id) AS c FROM tags t "
                "JOIN metadata_tags mt ON mt.tag_id = t.id "
                "GROUP BY t.id HAVING c >= 3 ORDER BY c DESC LIMIT 320"
            ).fetchall()
        for r in trows:
            nm = str(r["name"] or "").strip()
            if not nm or len(nm) < 2 or nm in ("单体作品", "高画质", "DMM独家", "数位马赛克", "中文字幕", "无码破解", "薄马赛克"):
                continue
            bg_hit = sum(1 for bg in bigrams if bg in nm)
            ch_hit = sum(1 for ch in chars if ch in nm)
            if bg_hit > 0 or ch_hit >= 2:
                sc = bg_hit * 2.5 + ch_hit * 0.8 + min(0.6, math.log1p(int(r["c"] or 1)) * 0.1)
                scored.append((sc, nm))
    except Exception:
        pass
    try:
        with A.user_db() as uconn:
            for r in uconn.execute("SELECT name, count FROM plot_tags WHERE count > 0 LIMIT 120").fetchall():
                nm = str(r["name"] or "").strip()
                if not nm:
                    continue
                bg_hit = sum(1 for bg in bigrams if bg in nm)
                ch_hit = sum(1 for ch in chars if ch in nm)
                if bg_hit > 0 or ch_hit >= 2:
                    scored.append((bg_hit * 3.0 + ch_hit * 0.9 + 0.5, nm))
    except Exception:
        pass
    scored.sort(key=lambda x: -x[0])
    out: list[str] = []
    for _, nm in scored:
        if nm not in out:
            out.append(nm)
        if len(out) >= 6:
            break
    return out


def _llm_expand_slang(raw_q: str, free_terms: list[str]) -> list[str]:
    """当用户输入未命中词典/个人记忆的生僻口癖或隐晦表述时，复用用户已配置的 LLM 做 160 token 极速语义翻译，并落库记忆。"""
    if not free_terms:
        return []
    try:
        with A.user_db() as uconn:
            cfg = {str(r["key"]): str(r["val"]) for r in uconn.execute("SELECT key, val FROM ai_settings").fetchall()}
        base_url = cfg.get("llm_base_url", "").strip().rstrip("/")
        api_key = cfg.get("llm_api_key", "").strip()
        model = cfg.get("llm_model", "deepseek-chat").strip() or "deepseek-chat"
        if not base_url or not api_key or cfg.get("paused", "0") == "1":
            return []
        # 收集片库高频真实标签 + 桥段词作为上下文约束，防止模型胡编库里不存在的词
        vocab: list[str] = []
        with A.amane_db() as mconn:
            for r in mconn.execute(
                "SELECT t.name FROM tags t JOIN metadata_tags mt ON mt.tag_id = t.id "
                "GROUP BY t.id ORDER BY COUNT(mt.metadata_id) DESC LIMIT 70"
            ).fetchall():
                nm = str(r["name"]).strip()
                if nm and nm not in ("单体作品", "高画质", "DMM独家", "数位马赛克", "无码破解", "薄马赛克", "4K", "中文字幕"):
                    vocab.append(nm)
        with A.user_db() as uconn:
            for r in uconn.execute("SELECT name FROM plot_tags WHERE count > 0 ORDER BY count DESC LIMIT 35").fetchall():
                nm = str(r["name"]).strip()
                if nm and nm not in vocab:
                    vocab.append(nm)
        prompt = (
            f"用户在一个中文成人影片私人片库里搜索了：「{raw_q}」（其中未直接命中的个人口癖：{', '.join(free_terms[:4])}）。\n"
            f"本片库真实常用标签与剧情桥段有：{'、'.join(vocab[:85])}。\n"
            "请理解用户的隐晦表述/性癖口癖，从中选出 3-5 个最贴合本片库的检索词，只输出严格 JSON：{\"terms\":[\"词1\",\"词2\"]}"
        )
        payload = json.dumps({
            "model": model,
            "temperature": 0.2,
            "max_tokens": 900,
            "messages": [{"role": "user", "content": prompt}],
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "Amane/3.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        msg_obj = ((data.get("choices") or [{}])[0].get("message") or {})
        content = str(msg_obj.get("content") or msg_obj.get("reasoning_content") or "")
        try:
            import core.llm_ledger as _L
            ti, to, tc = _L.extract_usage_tokens(data, prompt, content)
            _L.record_llm_usage(
                A.user_db, provider=base_url[:32], model=model,
                tok_in=ti, tok_out=to, tok_cached=tc, status="ok",
                feature="search_lexicon", note=raw_q[:40], now_iso=A.now_iso(),
            )
        except Exception:
            pass
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            return []
        obj = json.loads(m.group(0))
        terms = [str(x).strip() for x in (obj.get("terms") or []) if isinstance(x, str) and 1 <= len(str(x).strip()) <= 10][:5]
        if terms:
            # 持久化记住这条口癖翻译，下次 0ms 零费用直接命中
            key_phrase = raw_q.strip()[:40]
            with A.user_db() as uconn:
                uconn.execute(
                    "INSERT INTO user_search_lexicon(phrase, terms_json, clicks, source, updated_at) VALUES(?,?,1,'llm',?) "
                    "ON CONFLICT(phrase) DO UPDATE SET terms_json=excluded.terms_json, updated_at=excluded.updated_at",
                    (key_phrase, json.dumps(terms, ensure_ascii=False), A.now_iso()),
                )
                uconn.commit()
        return terms
    except Exception:
        return []


def _llm_decompose_query(raw_q: str) -> dict | None:
    """开放词表多模态意图拆解器（SQLite search_query_cache v3 缓存）：
    不再把用户的自然语言硬翻译成片库固定标签，而是按检索模态原样拆解为：
      1) visual_clauses：开放词表画面描述（中/英双语，直接喂给内置 SigLIP 2 直搜剧照）
      2) story_clauses：开放词表情节/关系/动作/台词描述（直接喂给 story_fts 章节与视觉小说全文检索）
      3) exclude_tags：布尔排除词
      4) optional_tags：仅作辅助召回加分（不替代用户的开放意图）
    """
    q_clean = raw_q.strip()
    if not q_clean or len(q_clean) < 4:
        return None
    q_hash = hashlib.sha256(("v3:" + q_clean.lower()).encode("utf-8")).hexdigest()[:24]
    try:
        with A.user_db() as uconn:
            cr = uconn.execute("SELECT spec_json FROM search_query_cache WHERE q_hash = ?", (q_hash,)).fetchone()
            if cr and cr["spec_json"]:
                obj = json.loads(cr["spec_json"])
                if isinstance(obj, dict):
                    return obj
    except Exception:
        pass
    try:
        with A.user_db() as uconn:
            cfg = {str(r["key"]): str(r["val"]) for r in uconn.execute("SELECT key, val FROM ai_settings").fetchall()}
        base_url = cfg.get("llm_base_url", "").strip().rstrip("/")
        api_key = cfg.get("llm_api_key", "").strip()
        model = cfg.get("llm_model", "deepseek-chat").strip() or "deepseek-chat"
        if not base_url or not api_key or cfg.get("paused", "0") == "1":
            return None
        prompt = (
            f"用户在私人影片库中输入了自然语言搜索：「{q_clean}」。\n"
            "请勿把用户的意图粗暴压缩成几个死板的固定标签！请保留原意，按『画面视觉 / 剧情桥段 / 排除项』拆解为严格 JSON（只输出 JSON）：\n"
            '{\n'
            '  "visual_clauses": [\n'
            '    {"label": "2-6字画面要素", "en": "concise English visual photo description for CLIP/SigLIP image search", "zh": "直观中文画面描述"}\n'
            '  ],\n'
            '  "story_clauses": [\n'
            '    {"label": "简短剧情要素", "keywords": ["用于找候选的中文词"], '
            '"evidence_phrases": ["保留主客体、行为、场所和顺序的完整原意短语或台词"]}\n'
            '  ],\n'
            '  "exclude_tags": ["仅当用户明确说了不要/排除时填词，否则空数组"],\n'
            '  "optional_tags": ["最多3个极贴合的辅助标签词，仅作加分参考，不确定可留空"]\n'
            '}\n'
            "规则：\n"
            "1) visual_clauses 最多 3 条，专注外观/服装/发型/场所/光线/构图等肉眼可见画面；en 字段必须是自然精准的英文视觉短语；\n"
            "2) story_clauses 最多 3 条，专注关系/情绪/情境/行为/台词（如办公室训斥、趁丈夫睡着、久别重逢）；若查询纯属外观可留空数组；\n"
            "3) 片级硬条件不重复放进语义子句。若原句明确说谁参与某个动作，证据短语要保留该角色或演员及其动作。\n"
            "4) 同一事件的主客体、否定、顺序、场所及条件须留在同一个完整子句中。场所限定动作时属于剧情子句；"
            "不要拆成相互独立的关键词。引用的台词须保留原文作为证据短语。"
            "5) 同画面里的相对关系须保留在同一个视觉描述中。偏好可留在 optional_tags，禁止凭空增加条件。"
        )
        url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"

        def _do_call(with_thinking: bool) -> tuple[int, str]:
            pl: dict = {
                "model": model,
                "temperature": 0.15,
                "max_tokens": 700,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            }
            if with_thinking:
                pl["thinking"] = {"type": "disabled"}
            req = urllib.request.Request(
                url,
                data=json.dumps(pl, ensure_ascii=False).encode("utf-8"),
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "Amane/3.0"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=12.0) as resp:
                    return resp.status, resp.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as he:
                return he.code, he.read().decode("utf-8", "replace")[:300]
            except Exception:
                return 0, ""

        st_code, raw_body = _do_call(True)
        if st_code == 400 and ("thinking" in raw_body.lower() or "response_format" in raw_body.lower()):
            st_code, raw_body = _do_call(False)
        if st_code != 200 or not raw_body:
            return None
        data = json.loads(raw_body)
        msg_obj = ((data.get("choices") or [{}])[0].get("message") or {})
        content = str(msg_obj.get("content") or msg_obj.get("reasoning_content") or "")
        try:
            import core.llm_ledger as _L
            ti, to, tc = _L.extract_usage_tokens(data, prompt, content)
            _L.record_llm_usage(
                A.user_db, provider=base_url[:32], model=model,
                tok_in=ti, tok_out=to, tok_cached=tc, status="ok",
                feature="search_plan", note=q_clean[:40], now_iso=A.now_iso(),
            )
        except Exception:
            pass
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            return None
        obj = json.loads(m.group(0))
        if not isinstance(obj, dict):
            return None
        vis_out: list[dict] = []
        for vc in (obj.get("visual_clauses") or [])[:3]:
            if not isinstance(vc, dict):
                continue
            lbl = str(vc.get("label") or "").strip()[:12]
            en = str(vc.get("en") or "").strip()[:120]
            zh = str(vc.get("zh") or "").strip()[:60]
            if lbl and (en or zh):
                vis_out.append({"label": lbl, "en": en, "zh": zh or lbl})
        story_out: list[dict] = []
        for sc in (obj.get("story_clauses") or [])[:3]:
            if not isinstance(sc, dict):
                continue
            lbl = str(sc.get("label") or "").strip()[:14]
            kws = [str(w).strip() for w in (sc.get("keywords") or []) if isinstance(w, str) and 2 <= len(str(w).strip()) <= 10][:6]
            phrases = [p.strip() for p in (sc.get("evidence_phrases") or [])
                       if isinstance(p, str) and 2 <= len(p.strip()) <= 80][:4]
            if lbl and (kws or phrases):
                story_out.append({"label": lbl, "keywords": kws, "evidence_phrases": phrases})
        spec = {
            "visual_clauses": vis_out,
            "story_clauses": story_out,
            "exclude_tags": [str(x).strip() for x in (obj.get("exclude_tags") or []) if isinstance(x, str) and 1 <= len(str(x).strip()) <= 10][:4],
            "optional_tags": [str(x).strip() for x in (obj.get("optional_tags") or []) if isinstance(x, str) and 1 <= len(str(x).strip()) <= 12][:4],
        }
        with A.user_db() as uconn:
            uconn.execute(
                "INSERT INTO search_query_cache(q_hash, raw_q, spec_json, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(q_hash) DO UPDATE SET spec_json=excluded.spec_json, updated_at=excluded.updated_at",
                (q_hash, q_clean[:120], json.dumps(spec, ensure_ascii=False), A.now_iso()),
            )
            uconn.commit()
        return spec
    except Exception:
        return None


def _collect_chapters_for_mids(
    mids: list[int],
    query_terms: list[str],
    by_id: dict[int, dict] | None = None,
    limit: int = 16,
    existing_keys: set[tuple[int, int]] | None = None,
) -> list[dict]:
    """为指定影片列表提取最具代表性的命中桥段/章节（附带真实剧情标签与 ▶ MM:SS 跳转信息）。"""
    if not mids:
        return []
    seen = set(existing_keys or ())
    m_order = {int(m): idx for idx, m in enumerate(mids)}
    mids_q = list(dict.fromkeys([int(m) for m in mids[:80]]))
    q_lows = [str(t).strip().lower() for t in (query_terms or []) if len(str(t).strip()) >= 2]
    try:
        ph = ",".join("?" for _ in mids_q)
        with A.user_db() as uconn:
            crows = uconn.execute(
                f"SELECT metadata_id, idx, title, start_ms, detail, quote_text "
                f"FROM media_chapters WHERE metadata_id IN ({ph}) ORDER BY metadata_id DESC, idx ASC",
                mids_q,
            ).fetchall()
            pt_by_mid: dict[int, list[str]] = {}
            for pr in uconn.execute(
                f"SELECT mpt.metadata_id, pt.name FROM media_plot_tags mpt "
                f"JOIN plot_tags pt ON pt.id = mpt.tag_id WHERE mpt.metadata_id IN ({ph}) ORDER BY pt.count DESC",
                mids_q,
            ).fetchall():
                pm = int(pr["metadata_id"])
                lst = pt_by_mid.setdefault(pm, [])
                nm = str(pr["name"] or "").strip()
                if nm and nm not in lst and len(lst) < 3:
                    lst.append(nm)
        if not crows:
            return []
        meta_map = dict(by_id or {})
        missing = [m for m in mids_q if m not in meta_map]
        if missing:
            ph_m = ",".join("?" for _ in missing)
            with A.amane_db() as mconn:
                for mr in mconn.execute(f"SELECT id, number, title FROM metadata WHERE id IN ({ph_m})", missing).fetchall():
                    meta_map[int(mr["id"])] = dict(mr)

        scored: list[tuple[float, int, dict]] = []
        for c in crows:
            mid = int(c["metadata_id"])
            cidx = int(c["idx"])
            if (mid, cidx) in seen:
                continue
            title_s = str(c["title"] or "").strip()
            detail_s = str(c["detail"] or "").strip()
            quote_s = str(c["quote_text"] or "").strip()
            pts = pt_by_mid.get(mid) or []
            hay = f"{title_s} {detail_s} {quote_s} {' '.join(pts)}".lower()
            kw_hits = sum(1 for kw in q_lows if kw in hay)
            sc = kw_hits * 3.0 + (0.6 if quote_s else 0.0) + (0.3 if pts else 0.0) - m_order.get(mid, 99) * 0.04
            md = meta_map.get(mid) or {}
            scored.append((sc, cidx, {
                "metadata_id": mid,
                "chapter_idx": cidx,
                "chapter_title": title_s or f"章节 {cidx}",
                "start_ms": int(c["start_ms"] or 0),
                "quote_text": (quote_s or detail_s)[:80],
                "thumb": f"/api/user/chapters/{mid}/thumb/{cidx}",
                "number": str(md.get("number") or ""),
                "title": str(md.get("title") or ""),
                "plot_tags": pts,
            }))
        scored.sort(key=lambda x: (-x[0], x[1]))
        out: list[dict] = []
        per_mid: dict[int, int] = {}
        for _, _, it in scored:
            mid = int(it["metadata_id"])
            if per_mid.get(mid, 0) >= 2:
                continue
            per_mid[mid] = per_mid.get(mid, 0) + 1
            out.append(it)
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []


def _build_pin_spec(raw_q: str, parsed: dict) -> dict:
    """为结果页「一键存为画廊」生成简洁频道名与检索标签。"""
    pos_chips = [c["label"] for c in (parsed.get("chip_objs") or []) if not c.get("negated") and c.get("kind") != "code"]
    name = " · ".join(pos_chips[:2]) if pos_chips else raw_q.strip()
    name = name[:16].strip() or "自定义画廊"
    tags = [t for t in (parsed.get("terms") or []) if len(str(t)) >= 2][:10]
    return {"name": name, "prompt_text": raw_q.strip()[:80], "tags": tags}


def route_smart_search(handler, query, *_):
    """快慢双轨检索：先限定候选范围，再用真实章节或剧照验证精确命中。
    1) 快轨 0ms：精确番号 / 演员别名 / 结构化硬过滤 / 标准同义词与布尔排除；
    2) 慢轨（带 SQLite 缓存）：复杂口语长句走 DeepSeek 结构化拆解；
    3) 四路融合（metadata_tags AND 优先 + FTS5 章节/梗概/视觉小说 + 画廊 + 64d 视觉质心）；
    4) 保留部分命中、继续探索建议与画廊 pin_spec。
    """
    _mark_vision_activity()
    body = handler._body()
    raw_q = str(body.get("q") or "").strip()
    limit = max(5, min(int(body.get("limit") or 30), 60))
    drop_chips = [str(x).strip() for x in (body.get("drop_chips") or []) if isinstance(x, str) and x.strip()]
    if _NL_SEARCH is not None:
        from types import SimpleNamespace
        return handler._json(_NL_SEARCH.run_smart_search(SimpleNamespace(**globals()), raw_q, limit=limit, drop_chips=drop_chips))
    if not raw_q:
        return handler._json({"ok": True, "q": "", "parsed": {}, "movies": [], "stills": [], "relaxed_reason": ""})

    parsed = _parse_natural_query(raw_q)
    if drop_chips:
        parsed = _apply_drop_chips(parsed, drop_chips)

    # 慢轨（开放词表多模态拆解）：只要含自由口语，或含自然语言场景/关系描述长句，就拆成 visual_clauses(直达 SigLIP 2) + story_clauses(直达 FTS5 剧情)
    llm_decomposed = False
    _nl_hints = ("的", "在", "里", "穿", "被", "趁", "偷偷", "高冷", "温柔", "训斥", "撒娇", "雨天", "阳光", "卧室", "办公室", "电车", "旅馆", "沙发", "短发", "长发")
    need_llm = (
        not parsed.get("code_query")
        and not parsed.get("pure_structured")
        and (bool(parsed.get("free_terms")) or (len(raw_q) >= 6 and any(h in raw_q for h in _nl_hints)))
    )
    if need_llm:
        spec = _llm_decompose_query(raw_q)
        if spec:
            llm_decomposed = True
            ex_d = parsed.get("exclude") or {}
            chip_objs = list(parsed.get("chip_objs") or [])
            seen_ids = {c["id"] for c in chip_objs}
            seen_lbls = {c["label"] for c in chip_objs}
            for et in (spec.get("exclude_tags") or []):
                ex_id = f"ex:tag:{et}"
                ex_lbl = f"排除 {et}"
                if ex_id not in drop_chips and ex_id not in seen_ids and ex_lbl not in seen_lbls:
                    ex_d.setdefault("items", []).append({"id": ex_id, "kind": "tag", "label": et, "tags": [et]})
                    if et not in ex_d.setdefault("tags", []):
                        ex_d["tags"].append(et)
                    seen_ids.add(ex_id)
                    seen_lbls.add(ex_lbl)
                    chip_objs.append({"id": ex_id, "kind": "exclude", "label": ex_lbl, "negated": True})
            parsed["exclude"] = ex_d

            vis_clauses: list[dict] = []
            vis_lbls: set[str] = set()
            for vc in (spec.get("visual_clauses") or []):
                lbl = str(vc.get("label") or "").strip()
                cid = f"vis:{lbl}"
                if not lbl or cid in drop_chips or f"concept:{lbl}" in drop_chips or cid in seen_ids:
                    continue
                vis_clauses.append(vc)
                vis_lbls.add(lbl)
                seen_ids.add(cid)
                chip_objs = [
                    c for c in chip_objs
                    if not (c.get("kind") == "concept" and (c.get("label") == lbl or str(c.get("label") or "") in lbl or lbl in str(c.get("label") or "")))
                ]
                chip_objs.append({"id": cid, "kind": "visual", "label": f"画面·{lbl}", "negated": False})
            parsed["visual_clauses"] = vis_clauses
            parsed["concepts"] = [
                lbl for lbl in parsed.get("concepts", [])
                if lbl not in vis_lbls and f"vis:{lbl}" not in drop_chips
            ]

            story_clauses: list[dict] = []
            for sc in (spec.get("story_clauses") or []):
                lbl = str(sc.get("label") or "").strip()
                cid = f"story:{lbl}"
                if not lbl or cid in drop_chips or cid in seen_ids:
                    continue
                story_clauses.append(sc)
                seen_ids.add(cid)
                chip_objs.append({"id": cid, "kind": "story", "label": f"桥段·{lbl}", "negated": False})
                for kw in (sc.get("keywords") or []):
                    if kw not in parsed["terms"]:
                        parsed["terms"].append(kw)
            parsed["story_clauses"] = story_clauses

            # optional_tags 仅作为软加分召回，绝不强行替代用户的开放词表意图，也不冒充白盒胶囊
            soft_tags = [str(x).strip() for x in (spec.get("optional_tags") or []) if str(x).strip()]
            parsed["soft_tags"] = soft_tags
            for stg in soft_tags:
                if stg not in parsed["terms"]:
                    parsed["terms"].append(stg)

            if spec.get("visual_clauses") or spec.get("story_clauses"):
                chip_objs = [c for c in chip_objs if c.get("kind") != "free"]
                # 原句碎片保留作召回词，精确判定使用拆出的子句。
                parsed["free_terms"] = []
            parsed["chip_objs"] = chip_objs[:10]
            parsed["chips"] = [c["label"] for c in chip_objs[:10]]
            if drop_chips:
                parsed = _apply_drop_chips(parsed, drop_chips)
    parsed["llm_decomposed"] = llm_decomposed

    code_query: str = str(parsed.get("code_query") or "")
    terms: list[str] = list(parsed["terms"])
    free_terms: list[str] = list(parsed.get("free_terms") or [])
    moods: list[str] = parsed["moods"]
    mood_labels: list[str] = parsed["mood_labels"]
    year_filter: str = parsed["year"]
    hit_actors: list[str] = parsed["actors"]
    hit_actor_objs: list[dict] = list(parsed.get("actor_objs") or [])
    hit_plot_tags: list[str] = parsed["plot_tags"]
    pure_structured: bool = bool(parsed.get("pure_structured"))
    exclude_obj: dict = parsed.get("exclude") or {}
    excluded_set: set[int] = _get_excluded_mids(exclude_obj)
    relaxed_reason = ""
    pin_spec = _build_pin_spec(raw_q, parsed)

    # 快速通道 0：精确番号直出（绝不走模糊/LLM）
    if code_query:
        compact = re.sub(r"[^A-Z0-9]", "", code_query.upper())
        with A.amane_db() as conn:
            crows = conn.execute(
                "SELECT id, number, title, actors, studio, series, release, runtime, scores, poster_urls, thumb_urls, extrafanart_urls, updated_at "
                "FROM metadata WHERE REPLACE(REPLACE(UPPER(number),'-',''),' ','') LIKE ? ORDER BY length(number) ASC, id DESC LIMIT ?",
                (f"%{compact}%", limit),
            ).fetchall()
        movies_c: list[dict] = []
        stills_c: list[dict] = []
        seen_sc: set[str] = set()
        for r in crows:
            r = dict(r)
            mid = int(r["id"])
            try:
                acts = json.loads(r.get("actors") or "[]")
                if not isinstance(acts, list):
                    acts = []
            except Exception:
                acts = []
            movies_c.append({
                "id": mid, "number": str(r.get("number") or ""), "title": str(r.get("title") or ""),
                "plot": "", "actors": [str(x) for x in acts[:8]], "tags": [],
                "studio": str(r.get("studio") or ""), "series": str(r.get("series") or ""),
                "release": str(r.get("release") or ""), "runtime": int(r.get("runtime") or 0),
                "content_type": "", "score": _parse_score(str(r.get("scores") or "")),
                "poster": A.public_image(_first_img(str(r.get("poster_urls") or ""))),
                "fanart": A.public_image(_first_img(str(r.get("thumb_urls") or ""))),
                "evidence_img": "", "evidence_ms": 0, "evidence_label": "",
                "updated_at": str(r.get("updated_at") or ""), "position": 0, "duration": 0, "marks": [],
                "match_tier": "exact", "match_reasons": [],
            })
            for raw_u in _parse_stills_col(r.get("extrafanart_urls") or "")[:4]:
                pub = A.public_image(raw_u)
                if pub and pub not in seen_sc and len(stills_c) < 24:
                    seen_sc.add(pub)
                    stills_c.append({"still_key": _still_key(mid, pub), "url": pub, "metadata_id": mid, "number": str(r.get("number") or ""), "title": str(r.get("title") or ""), "score": 1.0})
        return handler._json({
            "ok": True, "q": raw_q, "parsed": parsed, "entities": [], "scenes": [],
            "movies": movies_c, "stills": stills_c, "relaxed_reason": "", "pin_spec": pin_spec,
        })

    hard_mids = _resolve_hard_constraints(parsed)
    hard_set = set(hard_mids) - excluded_set if hard_mids is not None else None
    if hard_set is not None and not hard_set:
        return handler._json({
            "ok": True, "q": raw_q, "parsed": parsed, "entities": [], "scenes": [],
            "movies": [], "stills": [], "suggestions": [], "relaxed_reason": relaxed_reason,
            "pin_spec": pin_spec,
        })

    # 快速通道 1：纯结构化查询（如「桃乃木香奈」「25岁以下」「25岁以下 不要合集」）
    if pure_structured and hard_mids is not None:
        ents_s: list[dict] = []
        for ao in hit_actor_objs:
            ents_s.append({
                "kind": "actor",
                "id": int(ao["id"]),
                "name": str(ao["name"]),
                "cover": str(ao.get("avatar") or ""),
                "subtitle": f"{int(ao.get('count') or 0)} 部",
            })
        pick_mids = [m for m in hard_mids if m not in excluded_set][:limit]
        movies_s: list[dict] = []
        stills_s: list[dict] = []
        seen_ss: set[str] = set()
        if pick_mids:
            ph_s = ",".join("?" for _ in pick_mids)
            with A.amane_db() as conn:
                by_id_s = {
                    int(r["id"]): dict(r)
                    for r in conn.execute(
                        f"SELECT id, number, title, actors, studio, series, release, runtime, scores, poster_urls, thumb_urls, extrafanart_urls, updated_at "
                        f"FROM metadata WHERE id IN ({ph_s})",
                        pick_mids,
                    ).fetchall()
                }
            for mid in pick_mids:
                r = by_id_s.get(mid)
                if not r:
                    continue
                try:
                    acts = json.loads(r.get("actors") or "[]")
                    if not isinstance(acts, list):
                        acts = []
                except Exception:
                    acts = []
                movies_s.append({
                    "id": mid, "number": str(r.get("number") or ""), "title": str(r.get("title") or ""),
                    "plot": "", "actors": [str(x) for x in acts[:8]], "tags": [],
                    "studio": str(r.get("studio") or ""), "series": str(r.get("series") or ""),
                    "release": str(r.get("release") or ""), "runtime": int(r.get("runtime") or 0),
                    "content_type": "", "score": _parse_score(str(r.get("scores") or "")),
                    "poster": A.public_image(_first_img(str(r.get("poster_urls") or ""))),
                    "fanart": A.public_image(_first_img(str(r.get("thumb_urls") or ""))),
                    "evidence_img": "", "evidence_ms": 0, "evidence_label": "",
                    "updated_at": str(r.get("updated_at") or ""), "position": 0, "duration": 0, "marks": [],
                    "match_tier": "exact", "match_reasons": [],
                })
                if len(stills_s) < 36:
                    for raw_u in _parse_stills_col(r.get("extrafanart_urls") or "")[:2]:
                        pub = A.public_image(raw_u)
                        if pub and pub not in seen_ss:
                            seen_ss.add(pub)
                            stills_s.append({
                                "still_key": _still_key(mid, pub), "url": pub, "metadata_id": mid,
                                "number": str(r.get("number") or ""), "title": str(r.get("title") or ""), "score": 1.0,
                            })
        scenes_s = _collect_chapters_for_mids(pick_mids[:24], [], by_id=by_id_s if pick_mids else None, limit=16)
        return handler._json({
            "ok": True, "q": raw_q, "parsed": parsed,
            "entities": ents_s, "scenes": scenes_s, "movies": movies_s, "stills": stills_s[:36],
            "suggestions": [],
            "relaxed_reason": relaxed_reason, "pin_spec": pin_spec,
        })

    # A. 0ms 检索个人口癖记忆（点击学习）与全局审美偏好向量
    lex_terms, lex_vec, matched_phrases, global_taste_vec = _lookup_user_lexicon(raw_q, free_terms)
    fuzzy_terms: list[str] = []
    llm_terms: list[str] = []
    if free_terms:
        for lt in lex_terms:
            if lt not in terms:
                terms.append(lt)
    else:
        lex_terms = []

    if free_terms:
        fuzzy_terms = _fuzzy_bigram_tags(free_terms)
        for ft in fuzzy_terms:
            if ft not in terms:
                terms.append(ft)

    parsed["learned"] = lex_terms[:4]
    parsed["fuzzy"] = (llm_terms or fuzzy_terms)[:4]
    parsed["terms"] = terms[:16]

    rrf_scores: dict[int, float] = {}
    source_scores: dict[tuple[int, str], float] = {}
    reasons_by_mid: dict[int, list[str]] = {}
    matched_scenes: list[dict] = []
    matched_entities: list[dict] = []
    seed_still_keys: list[str] = []

    def _add_rrf(mid: int, rank: int, reason: str, *, source: str, weight: float = 1.0) -> None:
        if hard_set is not None and mid not in hard_set:
            return
        if excluded_set and mid in excluded_set:
            return
        key = (mid, source)
        score = weight / (50.0 + rank)
        previous = source_scores.get(key, 0.0)
        if score > previous:
            source_scores[key] = score
            rrf_scores[mid] = rrf_scores.get(mid, 0.0) + score - previous
        rs = reasons_by_mid.setdefault(mid, [])
        if reason and reason not in rs and len(rs) < 3:
            rs.append(reason)

    # 构建用户多模态意图分面（演员 / 显式桥段 / 视觉概念 / 开放词表视觉子句 / 开放词表剧情子句）
    # 注意：optional_tags 仅作软召回加分，绝不强行挤入硬 AND 分面成为“固定标签翻译枷锁”！
    intent_facets: list[tuple[str, list[str]]] = []
    visual_facet_labels: set[str] = set()
    story_proofs: dict[str, list[str]] = {}
    chapter_candidates: dict[tuple[int, int], dict] = {}
    explicit_plot_hits: set[int] = set()
    seen_fl: set[str] = set()
    for a in hit_actors:
        if a not in seen_fl:
            seen_fl.add(a)
            intent_facets.append((a, [a]))
    for pt in hit_plot_tags:
        if pt not in seen_fl:
            seen_fl.add(pt)
            story_proofs[pt] = [pt]
            intent_facets.append((pt, [pt]))
    for vc in (parsed.get("visual_clauses") or []):
        lbl = str(vc.get("label") or "").strip()
        if lbl and lbl not in seen_fl:
            seen_fl.add(lbl)
            visual_facet_labels.add(lbl)
            kws_v = [lbl]
            for c_l, c_t, c_e in _NSFW_SYNONYM_GROUPS:
                if c_l == lbl or lbl in c_t:
                    kws_v.extend(c_t + c_e)
            intent_facets.append((lbl, list(dict.fromkeys(kws_v))))
    for sc in (parsed.get("story_clauses") or []):
        lbl = str(sc.get("label") or "").strip()
        kws_s = [str(w).strip() for w in (sc.get("keywords") or []) if str(w).strip()]
        if lbl:
            phrases = sc.get("evidence_phrases") or []
            story_proofs[lbl] = list(dict.fromkeys(story_proofs.get(lbl, []) + phrases))
            if lbl not in seen_fl:
                seen_fl.add(lbl)
                intent_facets.append((lbl, list(dict.fromkeys(phrases + [lbl] + kws_s))))
    for label, triggers, expansions in _NSFW_SYNONYM_GROUPS:
        if label in (parsed.get("concepts") or []) and label not in seen_fl:
            seen_fl.add(label)
            if label in _VISUAL_CLAUSE_PROMPTS and label not in ("人妻出轨", "恶堕反差", "职场女上司", "师生教师"):
                visual_facet_labels.add(label)
            else:
                story_proofs[label] = [label]
            intent_facets.append((label, list(dict.fromkeys(triggers + expansions))))
    for glbl, gkws in (parsed.get("ai_tag_groups") or []):
        if glbl not in seen_fl:
            seen_fl.add(glbl)
            intent_facets.append((glbl, gkws))
    for ft in free_terms:
        if len(ft) >= 2 and ft not in seen_fl:
            seen_fl.add(ft)
            story_proofs[ft] = [ft]
            intent_facets.append((ft, [ft]))
    for ml in mood_labels:
        if ml not in seen_fl:
            seen_fl.add(ml)
            visual_facet_labels.add(ml)
            intent_facets.append((ml, [ml]))

    sem_facets = [(lbl, kws) for lbl, kws in intent_facets if lbl not in hit_actors]
    required_labels = {lbl for lbl, _ in sem_facets}
    metadata_scope, metadata_scope_params = _search_scope_sql("id", hard_set, excluded_set)

    # 路 1：结构化 + 元数据文本检索（有演员/子集硬约束时直接下推 id IN (...)，绝不被全库热门挤掉；先显式跑 AND 交集再跑 OR 补全）
    try:
        if terms or year_filter:
            in_clause = metadata_scope
            in_params = metadata_scope_params
            with A.amane_db() as conn:
                and_mids: set[int] = set()
                if len(sem_facets) >= 2:
                    and_clauses: list[str] = []
                    and_params: list = []
                    if in_clause:
                        and_clauses.append(in_clause)
                        and_params.extend(in_params)
                    for _, kws in sem_facets[:4]:
                        sub_or = []
                        for kw in kws[:10]:
                            lk = f"%{kw}%"
                            sub_or.append(
                                "(number LIKE ? OR title LIKE ? OR actors LIKE ? OR plot LIKE ? OR series LIKE ? "
                                "OR EXISTS (SELECT 1 FROM metadata_tags mt_q JOIN tags t_q ON t_q.id = mt_q.tag_id WHERE mt_q.metadata_id = metadata.id AND t_q.name LIKE ?))"
                            )
                            and_params.extend([lk, lk, lk, lk, lk, lk])
                        if sub_or:
                            and_clauses.append("(" + " OR ".join(sub_or) + ")")
                    if and_clauses:
                        and_where = " AND ".join(and_clauses)
                        if year_filter:
                            and_where = f"({and_where}) AND release LIKE ?"
                            and_params.append(f"{year_filter}%")
                        arows = conn.execute(
                            f"SELECT id, scores FROM metadata WHERE {and_where} ORDER BY id DESC LIMIT 160",
                            and_params,
                        ).fetchall()
                        arows_s = sorted(arows, key=lambda r: (-_parse_score(str(r["scores"] or "")), -int(r["id"])))
                        for rank, r in enumerate(arows_s, start=1):
                            mid = int(r["id"])
                            and_mids.add(mid)
                            _add_rrf(mid, rank, "", source="metadata", weight=2.2)

                conds = []
                params: list = []
                # 混合查询时只拿非演员语义词查元数据，避免演员名拉回全部作品冲淡语义匹配
                q_terms = [t for t in terms[:12] if not (hard_set is not None and t in hit_actors)]
                for t in q_terms[:10]:
                    like = f"%{t}%"
                    conds.append(
                        "(number LIKE ? OR title LIKE ? OR actors LIKE ? OR plot LIKE ? OR series LIKE ? "
                        "OR EXISTS (SELECT 1 FROM metadata_tags mt_q JOIN tags t_q ON t_q.id = mt_q.tag_id WHERE mt_q.metadata_id = metadata.id AND t_q.name LIKE ?))"
                    )
                    params.extend([like, like, like, like, like, like])
                if conds or year_filter:
                    where_sql = "(" + " OR ".join(conds) + ")" if conds else "1=1"
                    if in_clause:
                        where_sql = f"{in_clause} AND {where_sql}"
                        params = in_params + params
                    if year_filter:
                        where_sql = f"({where_sql}) AND release LIKE ?"
                        params.append(f"{year_filter}%")
                    mrows = conn.execute(
                        f"SELECT id, number, title, actors, tags, plot, release, scores FROM metadata WHERE {where_sql} ORDER BY id DESC LIMIT 220",
                        params,
                    ).fetchall()
                else:
                    mrows = []
            def _dec_json_list(raw_v) -> str:
                s = str(raw_v or "")
                if not s:
                    return ""
                if s.startswith("["):
                    try:
                        arr = json.loads(s)
                        if isinstance(arr, list):
                            return " ".join(str(x) for x in arr)
                    except Exception:
                        pass
                return s
            concept_groups_hit: list[list[str]] = [[w.lower() for w in kws] for _, kws in sem_facets]
            scored_meta = []
            for r in mrows:
                hay = f"{r['number']} {r['title']} {_dec_json_list(r['actors'])} {_dec_json_list(r['tags'])} {r['plot']}".lower()
                grp_hits = sum(1 for grp in concept_groups_hit if any(w in hay for w in grp))
                raw_hits = sum(1 for t in q_terms[:10] if t.lower() in hay)
                total_h = grp_hits * 2 + min(raw_hits, 4)
                if total_h > 0 or (year_filter and not q_terms):
                    scored_meta.append((grp_hits, total_h, _parse_score(str(r["scores"] or "")), int(r["id"])))
            scored_meta.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3]))
            for rank, (grp_hits, total_h, _, mid) in enumerate(scored_meta[:120], start=1):
                _add_rrf(mid, rank, "", source="metadata", weight=1.15 + 0.25 * min(grp_hits, 4))
    except Exception:
        pass

    # 路 2：真实章节、梗概、剧情标签与衍生故事召回。
    story_clauses_list: list[dict] = list(parsed.get("story_clauses") or [])
    story_kws_all = list(dict.fromkeys(
        [phrase for phrases in story_proofs.values() for phrase in phrases]
        + [kw for sc in story_clauses_list for kw in sc.get("keywords", [])]
    ))
    sem_q_terms = list(dict.fromkeys(
        story_kws_all + [t for t in terms if t not in hit_actors]
    ))
    ch_in, ch_in_p = _search_scope_sql("metadata_id", hard_set, excluded_set)
    try:
        with A.user_db() as conn:
            if sem_q_terms:
                phrase_pred = "(instr(lower(title), ?) > 0 OR instr(lower(detail), ?) > 0 OR instr(lower(quote_text), ?) > 0)"
                search_terms = list(dict.fromkeys(story_kws_all + sem_q_terms[:10]))
                c_where = "(" + " OR ".join(phrase_pred for _ in search_terms) + ")"
                c_params = [value for t in search_terms for value in [t.lower()] * 3]
                if ch_in:
                    c_where = f"{ch_in} AND {c_where}"
                    c_params = ch_in_p + c_params
                proof_groups = [terms for terms in story_proofs.values() if terms]
                order_sql = "metadata_id DESC, idx ASC"
                if proof_groups:
                    proof_where = " AND ".join(
                        "(" + " OR ".join(phrase_pred for _ in group) + ")" for group in proof_groups
                    )
                    order_sql = f"CASE WHEN {proof_where} THEN 0 ELSE 1 END, {order_sql}"
                    c_params.extend(value for group in proof_groups for t in group for value in [t.lower()] * 3)
                crows = conn.execute(
                    f"SELECT metadata_id, idx, title, start_ms, detail, quote_text FROM media_chapters "
                    f"WHERE {c_where} ORDER BY {order_sql} LIMIT 160",
                    c_params,
                ).fetchall()
                chapter_ranks: dict[int, int] = {}
                for c in crows:
                    mid = int(c["metadata_id"])
                    chapter_candidates[(mid, int(c["idx"]))] = dict(c)
                    rank = chapter_ranks.setdefault(mid, len(chapter_ranks) + 1)
                    _add_rrf(mid, rank, "", source="chapter", weight=1.45 if story_clauses_list else 1.30)
            pt_terms = list(dict.fromkeys(hit_plot_tags + sem_q_terms))[:8]
            if pt_terms:
                t_conds = " OR ".join("pt.name LIKE ?" for _ in pt_terms)
                t_params = [f"%{t}%" for t in pt_terms]
                pt_where = f"({t_conds})"
                pt_scope, pt_scope_params = _search_scope_sql("mpt.metadata_id", hard_set, excluded_set)
                if pt_scope:
                    pt_where = f"{pt_scope} AND {pt_where}"
                    t_params = pt_scope_params + t_params
                trows = conn.execute(
                    f"SELECT mpt.metadata_id, pt.name FROM media_plot_tags mpt "
                    f"JOIN plot_tags pt ON pt.id = mpt.tag_id WHERE {pt_where} LIMIT 120",
                    t_params,
                ).fetchall()
                for rank, tr in enumerate(trows, start=1):
                    tmid = int(tr["metadata_id"])
                    _add_rrf(tmid, rank, f"#{tr['name']}", source="plot_tag", weight=1.35)
                    if required_labels == {str(tr["name"])} and str(tr["name"]) in hit_plot_tags:
                        explicit_plot_hits.add(tmid)
    except Exception:
        pass

    # 路 2b：SQLite FTS5 开放词表全文检索（覆盖章节台词、总梗概与视觉小说正文，挖出「标签未标但剧情真演过」的宝藏片）
    try:
        if sem_q_terms:
            fts_hits = _search_story_fts(sem_q_terms, hard_set=hard_set, excluded_set=excluded_set, limit=80)
            missing_chapters: set[tuple[int, int]] = set()
            fts_ranks: dict[int, int] = {}
            for fh in fts_hits:
                mid = int(fh["metadata_id"])
                src = str(fh["source"])
                rank = fts_ranks.setdefault(mid, len(fts_ranks) + 1)
                if src == "chapter":
                    _add_rrf(mid, rank, "", source="chapter", weight=1.45 if story_clauses_list else 1.30)
                    key = (mid, int(fh["chapter_idx"] or 0))
                    if key[1] > 0 and key not in chapter_candidates:
                        missing_chapters.add(key)
                else:
                    # 梗概与视觉小说用于发现候选，没有真实章节身份。
                    _add_rrf(mid, rank, "", source="chapter", weight=0.65)
            if missing_chapters:
                pair_sql = ",".join("(?,?)" for _ in missing_chapters)
                pair_params = [value for key in sorted(missing_chapters) for value in key]
                with A.user_db() as uconn:
                    for c in uconn.execute(
                        "WITH hits(mid, idx) AS (VALUES " + pair_sql + ") "
                        "SELECT c.metadata_id, c.idx, c.title, c.start_ms, c.detail, c.quote_text "
                        "FROM hits JOIN media_chapters c ON c.metadata_id = hits.mid AND c.idx = hits.idx",
                        pair_params,
                    ).fetchall():
                        chapter_candidates[(int(c["metadata_id"]), int(c["idx"]))] = dict(c)
    except Exception:
        pass

    # 路 3：画廊主题检索（含内置 + 向量自发现 + 自定义主题）
    try:
        with A.user_db() as conn:
            ch_rows = [dict(r) for r in conn.execute("SELECT * FROM visual_channels WHERE COALESCE(hidden, 0) = 0").fetchall()]
        hit_channels = []
        q_low = raw_q.lower() if not drop_chips else ""
        for ch in ch_rows:
            hay = f"{ch['name']} {ch['prompt_text']} {ch['tags_json']} {ch['color_hint']}".lower()
            name = str(ch["name"] or "").lower()
            if any(t.lower() in hay for t in terms) or (name and name in q_low) or (ch["color_hint"] and ch["color_hint"].lower() in moods):
                hit_channels.append(ch)
        for ch in hit_channels[:3]:
            st_list = _channel_stills_query(ch, limit=18)
            for rank, st in enumerate(st_list, start=1):
                mid = int(st["metadata_id"])
                if (hard_set is not None and mid not in hard_set) or mid in excluded_set:
                    continue
                _add_rrf(mid, rank, f"画廊「{ch['name']}」", source="gallery", weight=1.0)
                key = str(st.get("still_key") or "")
                if key and key not in seed_still_keys:
                    seed_still_keys.append(key)
    except Exception:
        pass

    # 路 4：直接 64d 视觉向量与光影氛围检索（按 mood 过滤 + 跨片向量质心扩展！）
    visual_scope, visual_scope_params = _search_scope_sql("metadata_id", hard_set, excluded_set)
    visual_where = f" AND {visual_scope}" if visual_scope else ""
    mood_labels_by_key = dict(zip(moods, mood_labels))
    mood_frames: list[dict] = []
    try:
        with A.user_db() as uconn:
            # 4a. 视觉氛围词直接命中 64d 向量池
            if moods:
                m_conds = " OR ".join("visual_tags_json LIKE ?" for _ in moods)
                m_params = [f'%"{m}"%' for m in moods]
                vrows = uconn.execute(
                    f"SELECT still_key, metadata_id, url, clean_score, mood_score, visual_tags_json "
                    f"FROM still_attrs WHERE dup_of = '' AND vec_blob IS NOT NULL AND clean_score >= 0.60 "
                    f"AND ({m_conds}){visual_where} "
                    "ORDER BY (mood_score * 0.6 + clean_score * 0.4) DESC LIMIT 90",
                    m_params + visual_scope_params,
                ).fetchall()
                mood_txt = "/".join(mood_labels[:2]) if mood_labels else moods[0]
                m_meta_ids = list(dict.fromkeys([int(r["metadata_id"]) for r in vrows]))
                vmeta: dict[int, dict] = {}
                if m_meta_ids:
                    ph_vm = ",".join("?" for _ in m_meta_ids)
                    with A.amane_db() as mconn:
                        for mr in mconn.execute(f"SELECT id, number, title FROM metadata WHERE id IN ({ph_vm})", m_meta_ids).fetchall():
                            vmeta[int(mr["id"])] = dict(mr)
                for rank, vr in enumerate(vrows, start=1):
                    mid = int(vr["metadata_id"])
                    # 若同时存在文本命中，氛围与文本交叉命中的影片会获得双路 RRF 强加权
                    _add_rrf(mid, rank, f"视觉氛围·{mood_txt}", source="visual_mood", weight=1.05)
                    pu = str(vr["url"] or "")
                    if pu:
                        md = vmeta.get(mid) or {}
                        keys = _parse_json_list_str(str(vr["visual_tags_json"] or ""))
                        mood_frames.append({
                            "still_key": str(vr["still_key"]),
                            "url": pu,
                            "metadata_id": mid,
                            "number": str(md.get("number") or ""),
                            "title": str(md.get("title") or ""),
                            "score": round(float(vr["mood_score"] or 0.7), 3),
                            "matched_facets": [mood_labels_by_key[k] for k in keys if k in mood_labels_by_key],
                        })
                        seed_still_keys.append(str(vr["still_key"]))

            # 4b. 视觉质心向量扩展：用前排命中影片/剧照的 64d 质心，跨库搜寻画风高度相似的隐藏佳作
            top_seed_mids = [mid for mid, _ in sorted(rrf_scores.items(), key=lambda kv: -kv[1])[:10]]
            seed_vecs: list[list[float]] = []
            if seed_still_keys:
                ph_sk = ",".join("?" for _ in seed_still_keys[:16])
                for sr in uconn.execute(f"SELECT vec_blob FROM still_attrs WHERE still_key IN ({ph_sk}) AND vec_blob IS NOT NULL", seed_still_keys[:16]).fetchall():
                    v = _unpack_vec(sr["vec_blob"])
                    if v:
                        seed_vecs.append(v)
            if len(seed_vecs) < 6 and top_seed_mids:
                ph_sm = ",".join("?" for _ in top_seed_mids)
                for sr in uconn.execute(
                    f"SELECT vec_blob FROM still_attrs WHERE metadata_id IN ({ph_sm}) AND vec_blob IS NOT NULL AND clean_score >= 0.60 LIMIT 20",
                    top_seed_mids,
                ).fetchall():
                    v = _unpack_vec(sr["vec_blob"])
                    if v:
                        seed_vecs.append(v)
            q_centroid = _mean_vec(seed_vecs + ([lex_vec] if lex_vec else []))
            if q_centroid:
                pool_rows = uconn.execute(
                    "SELECT still_key, metadata_id, url, clean_score, vec_blob "
                    "FROM still_attrs WHERE dup_of = '' AND vec_blob IS NOT NULL "
                    f"AND clean_score >= 0.65{visual_where} LIMIT 1500",
                    visual_scope_params,
                ).fetchall()
                sim_hits: list[tuple[float, dict]] = []
                for pr in pool_rows:
                    pv = _unpack_vec(pr["vec_blob"])
                    sim = _cosine(q_centroid, pv)
                    # 融入用户长期审美向量做温和个性化微调（越用越贴合用户口味）
                    if global_taste_vec and pv:
                        sim = sim + 0.06 * _cosine(global_taste_vec, pv)
                    if sim >= 0.89:
                        sim_hits.append((sim, dict(pr)))
                sim_hits.sort(key=lambda x: -x[0])
                sim_mids = list(dict.fromkeys(int(row["metadata_id"]) for _, row in sim_hits))
                for rank, mid in enumerate(sim_mids[:18], start=1):
                    _add_rrf(mid, rank, "视觉相似", source="visual_similarity", weight=0.80 if lex_vec else 0.72)
    except Exception:
        pass

    # 路 4c：只把画面要求交给 SigLIP；剧情条件仍由真实章节验证。
    visual_query = {
        "visual_clauses": list(parsed.get("visual_clauses", [])) + [
            {"label": ml, "zh": ml} for ml in mood_labels
        ],
        "concepts": [lbl for lbl in parsed.get("concepts", []) if lbl in visual_facet_labels],
        "concept_chips": parsed.get("concept_chips") or {},
        "free_terms": free_terms if not visual_facet_labels and not story_clauses_list and not hit_plot_tags else [],
        "pure_structured": True,
    }
    siglip_ready = bool(visual_facet_labels or visual_query["free_terms"]) and _siglip_active()
    siglip_frames: list[dict] = []
    if siglip_ready:
        siglip_frames, siglip_movie_scores, siglip_clause_scores = _siglip_frame_search(
            visual_query, raw_q, hard_set, excluded_set, limit=max(limit, 36),
        )
        if siglip_frames:
            sm_mids = list(dict.fromkeys([int(x["metadata_id"]) for x in siglip_frames]))
            smeta_s: dict[int, dict] = {}
            if sm_mids:
                try:
                    ph_sl = ",".join("?" for _ in sm_mids)
                    with A.amane_db() as mconn:
                        for mr in mconn.execute(f"SELECT id, number, title FROM metadata WHERE id IN ({ph_sl})", sm_mids).fetchall():
                            smeta_s[int(mr["id"])] = dict(mr)
                except Exception:
                    pass
            for sf in siglip_frames:
                md = smeta_s.get(int(sf["metadata_id"])) or {}
                sf["number"] = str(md.get("number") or "")
                sf["title"] = str(md.get("title") or "")
            for rank, smid in enumerate(list(siglip_movie_scores)[:max(limit, 40)], start=1):
                _add_rrf(smid, rank, "画面语义命中", source="siglip", weight=1.75)
        partial_visual: dict[int, list[tuple[float, str]]] = {}
        for label in visual_facet_labels:
            for mid, score in siglip_clause_scores.get(label, {}).items():
                if mid not in siglip_movie_scores:
                    partial_visual.setdefault(mid, []).append((score, label))
        partial_visual_ranks = sorted(
            partial_visual, key=lambda mid: (-len(partial_visual[mid]), -max(partial_visual[mid])[0], mid),
        )
        for rank, mid in enumerate(partial_visual_ranks[:40], start=1):
            label = max(partial_visual[mid])[1]
            _add_rrf(mid, rank, f"部分画面·{label}", source="siglip", weight=0.8)

    # 每条证据保留自己的章节或剧照身份。跨章节/跨模态的影片级命中只参与召回。
    normalized_proofs = {lbl: [_norm_cjk(p) for p in phrases] for lbl, phrases in story_proofs.items()}
    confirmed_chapters: dict[int, list[dict]] = {}
    if required_labels and required_labels <= normalized_proofs.keys() and required_labels.isdisjoint(visual_facet_labels):
        for (mid, idx), c in sorted(chapter_candidates.items()):
            if idx <= 0:
                continue
            fields = [str(c[key] or "") for key in ("quote_text", "detail", "title")]
            normalized_fields = [_norm_cjk(field) for field in fields]
            hits_by_field: list[dict[str, int]] = []
            for field in normalized_fields:
                hits_by_field.append({
                    lbl: min(offsets) for lbl, phrases in normalized_proofs.items()
                    if (offsets := [i for p in phrases if (i := _chapter_phrase_offset(field, p)) >= 0])
                })
            if not required_labels <= set().union(*(hits.keys() for hits in hits_by_field)):
                continue
            chapters = confirmed_chapters.setdefault(mid, [])
            if len(chapters) >= 2:
                continue
            best_field = max(range(len(fields)), key=lambda i: len(hits_by_field[i]))
            text_start = max(0, min(hits_by_field[best_field].values()) - 32)
            chapters.append({
                "idx": idx,
                "title": str(c["title"] or f"章节 {idx}"),
                "start_ms": int(c["start_ms"] or 0),
                "quote_text": fields[best_field][text_start:text_start + 160],
                "thumb": f"/api/user/chapters/{mid}/thumb/{idx}",
            })

    confirmed_frames: dict[int, dict] = {}
    if required_labels and required_labels <= visual_facet_labels and required_labels.isdisjoint(story_proofs) and not hit_actor_objs:
        for frame in siglip_frames + mood_frames:
            if required_labels <= set(frame["matched_facets"]):
                confirmed_frames.setdefault(int(frame["metadata_id"]), frame)

    confirmed_mids = confirmed_chapters.keys() | confirmed_frames.keys() | explicit_plot_hits
    cand_mids = sorted(
        rrf_scores, key=lambda mid: (mid not in confirmed_mids, -rrf_scores[mid], mid),
    )[:max(limit * 3, 120)]
    by_id: dict[int, dict] = {}
    if cand_mids:
        ph_all = ",".join("?" for _ in cand_mids)
        with A.amane_db() as conn:
            mrows = conn.execute(
                f"SELECT id, number, title, actors, tags, plot, studio, series, release, runtime, scores, poster_urls, thumb_urls, extrafanart_urls, updated_at "
                f"FROM metadata WHERE id IN ({ph_all})",
                cand_mids,
            ).fetchall()
            by_id = {int(r["id"]): dict(r) for r in mrows}
        exact_title = _norm_cjk(raw_q)
        if exact_title and not drop_chips and not visual_facet_labels and not story_clauses_list:
            confirmed_mids.update(mid for mid, row in by_id.items() if _norm_cjk(row.get("title")) == exact_title)

    # 路 5：直达实体卡片（已精确识别的演员置最前，其次画廊主题与剧情桥段）
    seen_ent: set[str] = set()
    for ao in hit_actor_objs:
        ek = f"actor:{ao['id']}"
        if ek not in seen_ent:
            seen_ent.add(ek)
            matched_entities.append({
                "kind": "actor",
                "id": int(ao["id"]),
                "name": str(ao["name"]),
                "cover": str(ao.get("avatar") or ""),
                "subtitle": f"{int(ao.get('count') or 0)} 部",
            })
    # 5b. 命中画廊主题（最多 2 张，避免喧宾夺主）
    try:
        vis_cached = (_VC_LIST_CACHE.get("vis") or (0, []))[1]
        if vis_cached:
            q_l = raw_q.lower() if not drop_chips else ""
            vc_added = 0
            for vc in vis_cached:
                vname = str(vc.get("name") or "")
                vhay = f"{vname} {vc.get('prompt_text','')} {' '.join(vc.get('tags') or [])}".lower()
                if len(intent_facets) >= 2:
                    facet_m = sum(1 for _, kws in intent_facets if any(kw.lower() in vhay for kw in kws))
                    hit_vc = (bool(vname) and vname.lower() in q_l) or (facet_m >= 2)
                else:
                    hit_vc = (bool(vname) and vname.lower() in q_l) or any(t.lower() in vhay for t in terms[:6])
                if hit_vc:
                    ek = f"gallery:{vc['id']}"
                    if ek not in seen_ent and vc.get("cover"):
                        seen_ent.add(ek)
                        matched_entities.append({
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
    # 5c. 仅当用户明确搜了该桥段名时，才放到顶部直达 entities；
    #     从本次命中影片反推聚合出的关联桥段，改为放到页面底部的 suggestions（类似 LLM 的「继续探索」发散引导，绝不挤占顶部精确结果空间！）
    follow_suggestions: list[dict] = []
    seen_sug: set[str] = set()
    try:
        with A.user_db() as uconn:
            # 5c. 只要用户查询直接命中某个真实剧情桥段名（含 story_clauses 标签、hit_plot_tags 或直接关键词），置顶显示「#桥段」直达卡
            trope_exact_names = list(dict.fromkeys(
                list(hit_plot_tags)
                + [str(sc.get("label") or "").strip() for sc in story_clauses_list if str(sc.get("label") or "").strip()]
                + [str(t).strip() for t in terms if 2 <= len(str(t).strip()) <= 8]
            ))[:8]
            if trope_exact_names:
                pt_conds = []
                pt_params: list = []
                for tn in trope_exact_names:
                    pt_conds.append("name = ?")
                    pt_params.append(tn)
                for tn in trope_exact_names[:4]:
                    if len(tn) >= 2:
                        pt_conds.append("name LIKE ?")
                        pt_params.append(f"%{tn}%")
                pt_sql = " OR ".join(pt_conds)
                for pr in uconn.execute(
                    f"SELECT id, name, count FROM plot_tags WHERE count >= 3 AND ({pt_sql}) "
                    f"ORDER BY CASE WHEN name IN ({','.join('?' for _ in trope_exact_names)}) THEN 0 ELSE 1 END, count DESC LIMIT 3",
                    pt_params + trope_exact_names,
                ).fetchall():
                    ek = f"trope:{pr['id']}"
                    if ek not in seen_ent:
                        seen_ent.add(ek)
                        matched_entities.append({
                            "kind": "trope",
                            "id": int(pr["id"]),
                            "name": str(pr["name"]),
                            "cover": "",
                            "subtitle": f"{int(pr['count'] or 0)} 部",
                        })
            agg_pool = cand_mids[:80]
            if agg_pool:
                ph_ag = ",".join("?" for _ in agg_pool)
                for pr in uconn.execute(
                    f"SELECT pt.id, pt.name, COUNT(DISTINCT mpt.metadata_id) AS hit_c, pt.count "
                    f"FROM media_plot_tags mpt JOIN plot_tags pt ON pt.id = mpt.tag_id "
                    f"WHERE mpt.metadata_id IN ({ph_ag}) AND pt.count >= 3 "
                    f"GROUP BY pt.id ORDER BY hit_c DESC, pt.count DESC LIMIT 5",
                    agg_pool,
                ).fetchall():
                    nm = str(pr["name"]).strip()
                    if not nm or nm in hit_plot_tags or nm in seen_sug:
                        continue
                    seen_sug.add(nm)
                    # 发散建议：叠加到当前查询进一步细分，或直接切入该桥段
                    follow_suggestions.append({
                        "kind": "refine",
                        "id": int(pr["id"]),
                        "label": f"+ {nm}",
                        "query": f"{raw_q} {nm}".strip(),
                        "subtitle": f"{int(pr['hit_c'] or 0)} 部含此桥段",
                    })
                    if len(follow_suggestions) >= 4:
                        break
    except Exception:
        pass
    # 再补 1-2 条实用细化建议（如尚未加「不要合集」或「25岁以下」或「中文字幕」）
    cons_now = parsed.get("constraints") or {}
    if not (exclude_obj.get("compilations")) and len(follow_suggestions) < 5:
        follow_suggestions.append({"kind": "refine", "id": 0, "label": "排除合集", "query": f"{raw_q} 不要合集".strip(), "subtitle": ""})
    if "has_subtitle" not in cons_now and len(follow_suggestions) < 5:
        follow_suggestions.append({"kind": "refine", "id": 0, "label": "+ 中文字幕", "query": f"{raw_q} 中文字幕".strip(), "subtitle": ""})
    if "age_max" not in cons_now and "age_min" not in cons_now and len(follow_suggestions) < 6:
        follow_suggestions.append({"kind": "refine", "id": 0, "label": "+ 25岁以下", "query": f"{raw_q} 25岁以下".strip(), "subtitle": ""})

    exact_ranked = [mid for mid in cand_mids if mid in by_id and mid in confirmed_mids]
    partial_ranked = [mid for mid in cand_mids if mid in by_id and mid not in confirmed_mids]
    ranked_mids = exact_ranked[:limit]
    ranked_mids.extend(partial_ranked[:min(12 if exact_ranked else 18, limit - len(ranked_mids))])

    for mid in ranked_mids:
        row = by_id[mid]
        for ch in confirmed_chapters.get(mid, []):
            matched_scenes.append({
                "metadata_id": mid,
                "chapter_idx": ch["idx"],
                "chapter_title": ch["title"],
                "start_ms": ch["start_ms"],
                "quote_text": ch["quote_text"],
                "thumb": ch["thumb"],
                "number": str(row.get("number") or ""),
                "title": str(row.get("title") or ""),
            })
    # 当查询未限定特定剧情事件（story_proofs 为空）但存在精确命中影片（如「学生制服 黑丝」「温泉」），
    # 从精确命中影片中提取已拆解的精选桥段（附 plot_tags），保证「桥段」页签不会无故消失
    if not matched_scenes and not story_proofs and (exact_ranked or ranked_mids):
        sc_mids_fb = list(dict.fromkeys(exact_ranked[:80] + ranked_mids[:40] + cand_mids[:80]))
        matched_scenes.extend(
            _collect_chapters_for_mids(sc_mids_fb, terms, by_id=by_id, limit=12)
        )
    matched_scenes = matched_scenes[:16]

    # 给所有最终命中的桥段补齐剧情标签（plot_tags），让「桥段」页展示真实剧情脉络
    if matched_scenes:
        need_pt = [int(s["metadata_id"]) for s in matched_scenes if not s.get("plot_tags")]
        if need_pt:
            try:
                uniq_pt = list(dict.fromkeys(need_pt))
                ph_pt = ",".join("?" for _ in uniq_pt)
                pt_map: dict[int, list[str]] = {}
                with A.user_db() as uconn:
                    for pr in uconn.execute(
                        f"SELECT mpt.metadata_id, pt.name FROM media_plot_tags mpt "
                        f"JOIN plot_tags pt ON pt.id = mpt.tag_id WHERE mpt.metadata_id IN ({ph_pt}) ORDER BY pt.count DESC",
                        uniq_pt,
                    ).fetchall():
                        pm = int(pr["metadata_id"])
                        lst = pt_map.setdefault(pm, [])
                        nm = str(pr["name"] or "").strip()
                        if nm and nm not in lst and len(lst) < 3:
                            lst.append(nm)
                for s in matched_scenes:
                    if not s.get("plot_tags"):
                        s["plot_tags"] = pt_map.get(int(s["metadata_id"]), [])
            except Exception:
                pass

    movies = []
    if ranked_mids:
        for mid in ranked_mids:
            if excluded_set and mid in excluded_set:
                continue
            r = by_id.get(mid)
            if not r:
                continue
            try:
                acts = json.loads(r.get("actors") or "[]")
                if not isinstance(acts, list):
                    acts = []
            except Exception:
                acts = [x.strip() for x in str(r.get("actors") or "").split(",") if x.strip()]
            tier = "exact" if mid in confirmed_mids else "partial"
            chapters = confirmed_chapters.get(mid, [])
            chapter = chapters[0] if chapters else None
            frame = confirmed_frames.get(mid)
            ev_img, ev_ms, ev_lbl = "", 0, ""
            if chapter:
                ev_img, ev_ms, ev_lbl = chapter["thumb"], chapter["start_ms"], chapter["title"]
            elif frame:
                ev_img, ev_lbl = frame["url"], str(frame.get("match_reason") or "")
            item = {
                "id": mid,
                "number": str(r.get("number") or ""),
                "title": str(r.get("title") or ""),
                "plot": "",
                "actors": [str(x) for x in acts[:8]],
                "tags": [],
                "studio": str(r.get("studio") or ""),
                "series": str(r.get("series") or ""),
                "release": str(r.get("release") or ""),
                "runtime": int(r.get("runtime") or 0),
                "content_type": "",
                "score": _parse_score(str(r.get("scores") or "")),
                "poster": A.public_image(_first_img(str(r.get("poster_urls") or ""))),
                "fanart": A.public_image(_first_img(str(r.get("thumb_urls") or ""))),
                "evidence_img": ev_img,
                "evidence_ms": ev_ms,
                "evidence_label": ev_lbl,
                "updated_at": str(r.get("updated_at") or ""),
                "position": 0,
                "duration": 0,
                "marks": [],
                "match_tier": tier,
                "match_reasons": reasons_by_mid.get(mid, []),
            }
            if chapter:
                item["matched_chapter"] = chapter
            movies.append(item)

    matched_stills = [confirmed_frames[mid] for mid in ranked_mids if mid in confirmed_frames][:36]
    return handler._json({
        "ok": True,
        "q": raw_q,
        "parsed": parsed,
        "entities": matched_entities[:8],
        "suggestions": follow_suggestions[:6],
        "scenes": matched_scenes[:16],
        "movies": movies,
        "stills": matched_stills,
        "relaxed_reason": relaxed_reason,
        "pin_spec": pin_spec,
        "engine_tier": (_SIGLIP.status().get("active_tier") if siglip_ready and _SIGLIP else "fallback_64d"),
    })


def route_search_feedback(handler, query, *_):
    """隐式点击反馈学习（POST /api/user/search/feedback）：
    用户在智能搜索结果中点开任意影片/剧照时，自动把该片的真实标签、剧情桥段与 64d 视觉向量
    沉淀到该用户的个人口癖词典（user_search_lexicon）和全局审美向量（__GLOBAL_TASTE__），实现越搜越懂你。
    """
    _mark_vision_activity()
    body = handler._body()
    raw_q = str(body.get("q") or "").strip()[:48]
    try:
        mid = int(body.get("metadata_id") or 0)
    except (TypeError, ValueError):
        mid = 0
    if not raw_q or mid <= 0:
        return handler._json({"ok": False})

    # 1. 提取被点击影片的高区分度标签 + 桥段 + 64d 视觉质心
    ignore_tags = {
        "单体作品", "高画质", "DMM独家", "数位马赛克", "无码破解", "薄马赛克",
        "4K", "中文字幕", "DVD多士炉", "纪录片", "企画", "戏剧", "美少女电影",
    }
    film_terms: list[str] = []
    try:
        with A.amane_db() as mconn:
            for r in mconn.execute(
                "SELECT t.name FROM metadata_tags mt JOIN tags t ON t.id = mt.tag_id WHERE mt.metadata_id = ? LIMIT 12",
                (mid,),
            ).fetchall():
                nm = str(r["name"]).strip()
                if nm and nm not in ignore_tags and len(nm) <= 8:
                    film_terms.append(nm)
    except Exception:
        pass
    film_vecs: list[list[float]] = []
    try:
        with A.user_db() as uconn:
            for r in uconn.execute(
                "SELECT pt.name FROM media_plot_tags mpt JOIN plot_tags pt ON pt.id = mpt.tag_id WHERE mpt.metadata_id = ? LIMIT 6",
                (mid,),
            ).fetchall():
                nm = str(r["name"]).strip()
                if nm and nm not in film_terms:
                    film_terms.insert(0, nm)
            for r in uconn.execute(
                "SELECT vec_blob FROM still_attrs WHERE metadata_id = ? AND vec_blob IS NOT NULL AND clean_score >= 0.55 LIMIT 6",
                (mid,),
            ).fetchall():
                v = _unpack_vec(r["vec_blob"])
                if v:
                    film_vecs.append(v)
    except Exception:
        pass

    film_vec = _mean_vec(film_vecs)
    now = A.now_iso()

    def _blend_vec(old_blob: bytes | None, new_v: list[float], alpha: float = 0.30) -> bytes | None:
        if not new_v:
            return old_blob
        old_v = _unpack_vec(old_blob) if old_blob else []
        if not old_v or len(old_v) != len(new_v):
            return _pack_vec(new_v)
        blended = [(1.0 - alpha) * old_v[i] + alpha * new_v[i] for i in range(len(new_v))]
        norm = math.sqrt(sum(x * x for x in blended)) or 1.0
        return _pack_vec([x / norm for x in blended])

    try:
        with A.user_db() as uconn:
            # 更新当前搜索句的个人口癖映射
            cur = uconn.execute("SELECT terms_json, vec_blob, clicks FROM user_search_lexicon WHERE phrase = ?", (raw_q,)).fetchone()
            merged_terms: list[str] = []
            if cur:
                try:
                    merged_terms = [str(x) for x in json.loads(cur["terms_json"] or "[]")]
                except Exception:
                    merged_terms = []
            for t in film_terms[:6]:
                if t not in merged_terms:
                    merged_terms.append(t)
            merged_terms = merged_terms[-10:]
            next_blob = _blend_vec(cur["vec_blob"] if cur else None, film_vec, alpha=0.35)
            clicks = int(cur["clicks"] or 0) + 1 if cur else 1
            uconn.execute(
                "INSERT INTO user_search_lexicon(phrase, terms_json, vec_blob, clicks, source, updated_at) VALUES(?,?,?,?,'click',?) "
                "ON CONFLICT(phrase) DO UPDATE SET terms_json=excluded.terms_json, vec_blob=excluded.vec_blob, clicks=excluded.clicks, updated_at=excluded.updated_at",
                (raw_q, json.dumps(merged_terms, ensure_ascii=False), next_blob, clicks, now),
            )
            # 更新全局个人审美偏好向量（缓慢 EMA 演化，防止单次点击带偏）
            if film_vec:
                gt = uconn.execute("SELECT vec_blob, clicks FROM user_search_lexicon WHERE phrase = '__GLOBAL_TASTE__'").fetchone()
                gt_blob = _blend_vec(gt["vec_blob"] if gt else None, film_vec, alpha=0.12)
                gt_clicks = int(gt["clicks"] or 0) + 1 if gt else 1
                uconn.execute(
                    "INSERT INTO user_search_lexicon(phrase, terms_json, vec_blob, clicks, source, updated_at) VALUES('__GLOBAL_TASTE__','[]',?,?,'taste',?) "
                    "ON CONFLICT(phrase) DO UPDATE SET vec_blob=excluded.vec_blob, clicks=excluded.clicks, updated_at=excluded.updated_at",
                    (gt_blob, gt_clicks, now),
                )
            uconn.commit()
    except Exception:
        pass
    return handler._json({"ok": True, "learned_terms": film_terms[:6]})


# ---- Phase 5c：外部写真目录扫描、官方 SNS 链接与反差翻卡盲盒 -----------------

_IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp")


def _scan_local_actor_photos(actor_id: int, actor_name: str) -> int:
    """扫描 /photos/<演员名>/{gravure,sns}/ 与 /data/photos/<演员名>/，过视觉清洗入库。"""
    if not actor_name:
        return 0
    roots = [
        os.environ.get("ACTOR_PHOTOS_DIR", "/photos"),
        os.path.join(os.environ.get("DATA_DIR", "/data"), "photos"),
    ]
    added = 0
    now = A.now_iso()
    seen_vecs: list[list[float]] = []
    for root in roots:
        base = os.path.join(root, actor_name)
        if not os.path.isdir(base):
            continue
        sub_specs = [
            ("gravure", os.path.join(base, "gravure")),
            ("sns", os.path.join(base, "sns")),
            ("gravure", base),
        ]
        for src_kind, folder in sub_specs:
            if not os.path.isdir(folder):
                continue
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for ent in entries[:80]:
                if not ent.is_file() or not ent.name.lower().endswith(_IMG_EXTS):
                    continue
                try:
                    raw = open(ent.path, "rb").read()
                except OSError:
                    continue
                ratio = 1.5
                try:
                    from PIL import Image
                    im = Image.open(io.BytesIO(raw))
                    w, h = im.size
                    if w > 0 and h > 0:
                        ratio = round(w / float(h), 3)
                except Exception:
                    pass
                vec, clean, mood, _ = _extract_visual_features(raw)
                if clean < 0.42:
                    continue
                if vec and any(_cosine(vec, v) > 0.96 for v in seen_vecs):
                    continue
                if vec:
                    seen_vecs.append(vec)
                with A.user_db() as conn:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO actor_photos(actor_id, source, path, ratio, face_ok, mood_score, created_at) "
                        "VALUES(?,?,?,?,1,?,?)",
                        (actor_id, src_kind, ent.path, ratio, mood, now),
                    )
                    if cur.rowcount > 0:
                        added += 1
                    conn.commit()
    return added


def route_actor_photo_file(handler, query, pid_s):
    pid = int(pid_s)
    with A.user_db() as conn:
        r = conn.execute("SELECT path FROM actor_photos WHERE id = ?", (pid,)).fetchone()
    if not r or not os.path.isfile(str(r["path"])):
        return handler._error(404, "写真文件不存在")
    path = str(r["path"])
    data = open(path, "rb").read()
    ctype = "image/jpeg"
    low = path.lower()
    if low.endswith(".png"):
        ctype = "image/png"
    elif low.endswith(".webp"):
        ctype = "image/webp"
    handler.send_response(200)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "public, max-age=86400")
    handler.end_headers()
    handler.wfile.write(data)


def route_actor_photos_scan(handler, query, aid_s):
    aid = int(aid_s)
    with A.amane_db() as conn:
        ar = conn.execute("SELECT name FROM actors WHERE id = ?", (aid,)).fetchone()
    name = str(ar["name"]).strip() if ar else ""
    added = _scan_local_actor_photos(aid, name)
    return handler._json({"ok": True, "actor_id": aid, "added": added})


def route_actor_sns_get(handler, query, aid_s):
    aid = int(aid_s)
    pids: dict = {}
    with A.amane_db() as conn:
        ar = conn.execute("SELECT name, provider_ids FROM actors WHERE id = ?", (aid,)).fetchone()
    name = str(ar["name"]).strip() if ar else ""
    if ar and ar["provider_ids"]:
        try:
            pids = json.loads(ar["provider_ids"] or "{}")
            if not isinstance(pids, dict):
                pids = {}
        except Exception:
            pids = {}
    with A.user_db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT platform, url, handle, verified FROM actor_sns_links WHERE actor_id = ? ORDER BY platform",
            (aid,),
        ).fetchall()]
    import urllib.parse
    q = urllib.parse.quote(name) if name else ""
    existing_p = {r["platform"] for r in rows}
    # 优先自动填充 amane.db 里已有的官方 Twitter / Instagram 账号
    tw = str(pids.get("twitter") or "").strip().lstrip("@")
    if tw and "x" not in existing_p:
        rows.append({"platform": "x", "url": f"https://x.com/{tw}", "handle": f"@{tw}", "verified": 1})
        existing_p.add("x")
    ig = str(pids.get("instagram") or "").strip().lstrip("@")
    if ig and "instagram" not in existing_p:
        rows.append({"platform": "instagram", "url": f"https://www.instagram.com/{ig}/", "handle": f"@{ig}", "verified": 1})
        existing_p.add("instagram")
    if q:
        defaults = [
            ("minnano", f"https://www.minnano-av.com/search_result.php?search_scope=actress&search_word={q}", "公式百科"),
            ("x", f"https://x.com/search?q={q}&f=user", "X / Twitter"),
            ("instagram", f"https://www.instagram.com/explore/search/keyword/?q={q}", "Instagram"),
        ]
        for plat, url, label in defaults:
            if plat not in existing_p:
                rows.append({"platform": plat, "url": url, "handle": label, "verified": 0})
    return handler._json({"ok": True, "actor_id": aid, "actor_name": name, "links": rows})


def route_actor_sns_post(handler, query, aid_s):
    aid = int(aid_s)
    body = handler._body()
    plat = str(body.get("platform") or "").strip().lower()[:24]
    url = str(body.get("url") or "").strip()[:300]
    handle = str(body.get("handle") or "").strip()[:60]
    if not plat or not url.startswith("http"):
        return handler._error(422, "platform 与合法 http url 必填")
    with A.user_db() as conn:
        conn.execute(
            "INSERT INTO actor_sns_links(actor_id, platform, url, handle, verified, updated_at) VALUES(?,?,?,?,1,?) "
            "ON CONFLICT(actor_id, platform) DO UPDATE SET url=excluded.url, handle=excluded.handle, verified=1, updated_at=excluded.updated_at",
            (aid, plat, url, handle, A.now_iso()),
        )
        conn.commit()
    return handler._json({"ok": True, "actor_id": aid, "platform": plat, "url": url})


def route_actor_contrast_box(handler, query, aid_s):
    """Phase 5c：演员页「光影双面」GET /api/user/actors/{id}/contrast-box?count=12
    严格检验与三池均衡随机混排（写真 + 着装海报 + 着装剧照 = 12），面向全库所有演员统一生效：
      - 正面（美美的写真墙，100% 实测可达 + 校准版 Kovac+YCbCr 躯干去脸严格 SFW 门控）：
        1. 写真池（gravure）：本地 actor_photos + 磁盘实存 actor_gallery + 自动匹配 gfriends-index.json (32,000+ 演员) + actors.image_urls；
        2. 海报池（poster）：优先本地 /api/resources 封面，排除合集/群演/露骨主题，经校准肤色门控验证着装完整；
        3. 着装剧照池（still_clean）：优先本地前段剧照（idx < 4），经校准肤色门控验证着装完整；
        三池按随机配比（各 3~5 张动态补齐至 count=12）打散混排，每抽一次比例与顺序都自然变化。
      - 背面（翻转强反差剧照）：
        严格仅取 extrafanart_urls 中后段实拍剧照（idx >= 3 优先），与正面形成鲜明反差。
    """
    import random
    from concurrent.futures import ThreadPoolExecutor, as_completed
    aid = int(aid_s)
    try:
        count = max(4, min(int((query.get("count") or ["12"])[0]), 24))
    except ValueError:
        count = 12
    force_refresh = (query.get("refresh") or ["0"])[0] in ("1", "true")
    cb_ckey = f"{aid}:{count}"
    if not force_refresh:
        cb_hit = _CONTRAST_CACHE.get(cb_ckey)
        if cb_hit and (time.time() - cb_hit[0]) < 600.0:
            return handler._json(cb_hit[1])

    aliases: list[str] = []
    with A.amane_db() as conn:
        ar = conn.execute("SELECT name, image_urls FROM actors WHERE id = ?", (aid,)).fetchone()
        if not ar:
            return handler._json({"ok": True, "actor_id": aid, "pairs": [], "has_external": False})
        actor_name = str(ar["name"] or "").strip()
        try:
            aliases = [
                str(r["name"]).strip()
                for r in conn.execute("SELECT name FROM actor_aliases WHERE actor_id = ?", (aid,)).fetchall()
                if r["name"] and str(r["name"]).strip()
            ]
        except Exception:
            aliases = []
        db_avatars = _parse_stills_col(str(ar["image_urls"] or ""))
        try:
            frows = conn.execute(
                "SELECT m.id, m.number, m.title, m.tags, m.actors, m.extrafanart_urls, m.thumb_urls, m.poster_urls "
                "FROM metadata m JOIN metadata_actors ma ON ma.metadata_id=m.id WHERE ma.actor_id=? ORDER BY m.id DESC LIMIT 160",
                (aid,),
            ).fetchall()
        except sqlite3.Error:
            frows = conn.execute(
                "SELECT id, number, title, tags, actors, extrafanart_urls, thumb_urls, poster_urls FROM metadata WHERE actors LIKE ? ORDER BY id DESC LIMIT 160",
                (f"%{actor_name}%",),
            ).fetchall()

    _scan_local_actor_photos(aid, actor_name)

    # 自动匹配 gfriends-index.json（全库 32,000+ 演员，无需手动抓图！）
    gf_urls = _gfriends_urls_for(actor_name, aliases, limit=14)
    raw_avatars: list[str] = list(gf_urls)
    for u in db_avatars:
        if gf_urls and "raw.githubusercontent.com/gfriends/" in u:
            continue  # 已有稳定 jsdelivr gfriends 源时跳过易 404 的旧 raw 链接
        if u not in raw_avatars:
            raw_avatars.append(u)

    # 1. 本地挂载写真目录 + 演员写真库（actor_gallery: 仅取磁盘实存图，杜绝 404 黑图）
    ext_fronts: list[dict] = []
    with A.user_db() as conn:
        for pr in conn.execute(
            "SELECT id, source, ratio, mood_score FROM actor_photos WHERE actor_id=? AND face_ok=1 ORDER BY mood_score DESC LIMIT 40",
            (aid,),
        ).fetchall():
            ext_fronts.append({
                "url": f"/api/user/actor-photos/{int(pr['id'])}",
                "ratio": 0.74,
                "source": str(pr["source"] or "gravure"),
                "metadata_id": 0,
                "raw_src": "",
                "pub_url": "",
            })
        try:
            pdir = os.path.join(os.environ.get("DATA_DIR", "/data"), "photos")
            for gr in conn.execute(
                "SELECT url FROM actor_gallery WHERE actor_id=? ORDER BY id DESC LIMIT 30",
                (aid,),
            ).fetchall():
                gu = str(gr["url"] or "").strip()
                if not gu:
                    continue
                if gu.startswith("/api/user/photo/"):
                    fn = gu.split("/api/user/photo/", 1)[1].split("?", 1)[0].strip()
                    if not fn or not os.path.isfile(os.path.join(pdir, fn)):
                        continue
                    ext_fronts.append({
                        "url": gu,
                        "ratio": 0.74,
                        "source": "gravure",
                        "metadata_id": 0,
                        "raw_src": gu,
                        "pub_url": gu,
                    })
                elif gu.startswith("http") and gu not in raw_avatars:
                    raw_avatars.append(gu)
        except Exception:
            pass

    # 2. 收集三类正面候选（写真 / 海报 / 前段剧照）与背面池（后段实拍剧照）
    # 注意：不再使用历史 still_attrs.skin_ratio 预过滤（旧算法误判墙面为肤色），统一走校准版 Kovac+YCbCr 实测！
    # candidate tuple: (kind, raw_src, pub_url, mid)
    raw_front_cands: list[tuple[str, str, str, int]] = []
    for raw_av in raw_avatars:
        if raw_av and not _is_dead_img(raw_av):
            raw_front_cands.append(("gravure", raw_av, raw_av, 0))

    poster_cands: list[tuple[str, str, str, int]] = []
    relaxed_poster_cands: list[tuple[str, str, str, int]] = []
    clothed_still_cands: list[tuple[str, str, str, int]] = []
    relaxed_still_cands: list[tuple[str, str, str, int]] = []
    spicy_backs: list[dict] = []
    normal_backs: list[dict] = []
    fallback_backs: list[dict] = []

    for r in frows:
        mid = int(r["id"])
        title_s = str(r["title"] or "")
        tags_s = str(r["tags"] or "")
        is_comp = bool(_RE_COMPILATION.search(title_s))
        is_nsfw_theme = bool(_RE_NSFW_COVER_CUE.search(f"{title_s} {tags_s}"))
        cast_n = len(_parse_json_list_str(str(r["actors"] or "")))
        pos = _first_img(r["poster_urls"] or "")
        if pos and not is_comp:
            pub_pos = A.public_image(pos)
            if not is_nsfw_theme and cast_n <= 2:
                poster_cands.append(("poster", pos, pub_pos, mid))
            elif cast_n <= 3:
                relaxed_poster_cands.append(("poster", pos, pub_pos, mid))

        stills = _parse_stills_col(r["extrafanart_urls"] or "")
        for idx_s, raw_u in enumerate(stills[:12]):
            pub = A.public_image(raw_u)
            if not pub:
                continue
            # 前段剧照进入着装候选池（严格视觉门控在下方执行）
            if not is_comp and idx_s < 4:
                if not is_nsfw_theme and cast_n <= 2 and idx_s < 3:
                    clothed_still_cands.append(("still_clean", raw_u, pub, mid))
                elif cast_n <= 3 and idx_s < 3:
                    relaxed_still_cands.append(("still_clean", raw_u, pub, mid))
            # 背面池：中后段剧照（idx >= 3）优先，最大化反差！
            bk_item = {
                "url": pub,
                "raw_src": raw_u,
                "ratio": 0.74,
                "metadata_id": mid,
                "number": str(r["number"] or ""),
                "title": title_s,
                "spice": (0.75 + min(0.35, idx_s * 0.05)) if idx_s >= 3 else (0.35 if idx_s >= 2 else 0.15),
            }
            if idx_s >= 3:
                spicy_backs.append(bk_item)
            elif idx_s >= 1:
                normal_backs.append(bk_item)
            else:
                fallback_backs.append(bk_item)

    if len(poster_cands) < 10 and relaxed_poster_cands:
        poster_cands.extend(relaxed_poster_cands[: max(0, 14 - len(poster_cands))])
    if len(clothed_still_cands) < 14 and relaxed_still_cands:
        clothed_still_cands.extend(relaxed_still_cands[: max(0, 20 - len(clothed_still_cands))])

    random.shuffle(ext_fronts)
    random.shuffle(raw_front_cands)
    random.shuffle(poster_cands)
    random.shuffle(clothed_still_cands)

    # 精选三池并行校验批：优先本地海报（20ms/张）+ 官方 gfriends 肖像（1.5s 并发）+ 前段剧照（上限 14 张防拖慢）
    local_posters = [c for c in poster_cands if not c[1].startswith("http")]
    remote_posters = [c for c in poster_cands if c[1].startswith("http")]
    local_stills = [c for c in clothed_still_cands if not c[1].startswith("http")]
    remote_stills = [c for c in clothed_still_cands if c[1].startswith("http")]

    verify_batch: list[tuple[str, str, str, int]] = []
    verify_batch.extend(local_posters[:24])          # 本地海报毫秒直出，先铺满着装海报池
    verify_batch.extend(raw_front_cands[:12])        # 官方 gfriends / Wikimedia 写真紧随其后并行拉取
    verify_batch.extend(local_stills[:14])           # 本地前段剧照（如有）
    verify_batch.extend(remote_posters[:4])          # 少量远端海报兜底
    verify_batch.extend(remote_stills[:12])          # 适量远端前段剧照，避免阻塞写真校验

    # 3. 并发校验候选图连通性 + 校准版三道 SFW 着装门控（Kovac RGB + 紧缩 YCbCr 去脸躯干肤色）
    verified_gravure: list[dict] = []
    verified_posters: list[dict] = []
    verified_stills: list[dict] = []
    used_front_raw: set[str] = set()
    deadline = time.time() + 2.2

    def _verify_one(cand: tuple[str, str, str, int]):
        kind, raw_src, pub_u, mid = cand
        rem = deadline - time.time()
        if rem <= 0.15:
            return None
        ok, box_s, skin_r, torso_r, block_r, pscore = _ensure_portrait_cached(
            raw_src, box_q="", timeout=min(4.2, max(1.0, rem))
        )
        if not ok:
            return None
        # 校准版严格 SFW 门控：
        # - gravure（gfriends 经纪公司大头/半身肖像 & Wikimedia 官图）：脸部天然占满画面中段，验活+有像素即放行！
        # - poster / still_clean（影片封面与前段剧照）：严格三道肤色门控，彻底拦截裸露/泳装/擦边漏网进光面！
        if kind == "gravure":
            pass
        elif kind == "poster":
            if skin_r > 0.34 or torso_r > 0.34 or block_r > 0.62 or pscore < 0.30:
                return None
        else:  # still_clean
            if skin_r > 0.28 or torso_r > 0.30 or block_r > 0.56 or pscore < 0.30:
                return None
        return kind, raw_src, pub_u, mid, box_s

    if verify_batch:
        try:
            with ThreadPoolExecutor(max_workers=14) as ex:
                futs = [ex.submit(_verify_one, c) for c in verify_batch]
                rem = max(0.4, deadline - time.time())
                for fut in as_completed(futs, timeout=rem + 0.6):
                    try:
                        res = fut.result(timeout=0.1)
                    except Exception:
                        continue
                    if not res:
                        continue
                    kind, raw_src, pub_u, mid, box_s = res
                    if raw_src in used_front_raw:
                        continue
                    used_front_raw.add(raw_src)
                    item = {
                        "url": _portrait_url(raw_src, box_s=box_s, raw_mode=False),
                        "ratio": 0.74,
                        "source": kind,
                        "metadata_id": mid,
                        "raw_src": raw_src,
                        "pub_url": pub_u,
                    }
                    if kind == "gravure":
                        verified_gravure.append(item)
                    elif kind == "poster":
                        verified_posters.append(item)
                    else:
                        verified_stills.append(item)
        except Exception:
            pass

    # 4. 跨源写真去重（归一化 URL + 64-bit 视觉 dHash 汉明距 <= 8，彻底消除 gfriends 多厂牌/本地重复写真）
    raw_gravure_all = list(ext_fronts) + list(verified_gravure)
    gravure_pool: list[dict] = []
    seen_g_canon: set[str] = set()
    seen_g_dhash: list[int] = []
    pdir_local = os.path.join(os.environ.get("DATA_DIR", "/data"), "photos")
    for git in raw_gravure_all:
        rs = str(git.get("raw_src") or git.get("url") or "")
        ck = _canon_gravure_key(rs)
        if ck and ck in seen_g_canon:
            continue
        dh = 0
        if rs.startswith("/api/user/photo/"):
            fn = rs.split("/api/user/photo/", 1)[1].split("?", 1)[0].strip()
            dh = _dhash_of_file(os.path.join(pdir_local, fn))
        elif rs:
            dh = _PORTRAIT_DHASH.get(rs, 0)
        if dh and any(_dhash_hamming(dh, prev_dh) <= 8 for prev_dh in seen_g_dhash):
            continue
        if ck:
            seen_g_canon.add(ck)
        if dh:
            seen_g_dhash.append(dh)
        gravure_pool.append(git)
    poster_pool = list(verified_posters)
    still_pool = list(verified_stills)
    random.shuffle(gravure_pool)
    random.shuffle(poster_pool)
    random.shuffle(still_pool)

    # 随机分配目标配额（count=12 时写真 3~5 + 海报 3~5 + 剧照 2~6）
    lo_q = max(2, count // 4)
    hi_q = max(lo_q + 1, min(count - 4, (count * 5) // 12))
    q_g = random.randint(lo_q, hi_q)
    q_p = random.randint(lo_q, hi_q)
    q_s = max(2, count - q_g - q_p)

    # 先按配额从三池抽取（海报和剧照按影片去重，避免同一部片连出多张）
    picked: list[dict] = []
    used_mids_picked: set[int] = set()
    used_urls_picked: set[str] = set()

    def _take_from(pool: list[dict], quota: int, dedup_mid: bool = True) -> tuple[list[dict], list[dict]]:
        taken: list[dict] = []
        rest: list[dict] = []
        for it in pool:
            u = str(it.get("url") or "")
            m = int(it.get("metadata_id") or 0)
            if not u or u in used_urls_picked:
                continue
            if len(taken) < quota and (not dedup_mid or m == 0 or m not in used_mids_picked):
                taken.append(it)
                used_urls_picked.add(u)
                if m > 0:
                    used_mids_picked.add(m)
            else:
                rest.append(it)
        return taken, rest

    t_g, r_g = _take_from(gravure_pool, q_g, dedup_mid=False)
    t_p, r_p = _take_from(poster_pool, q_p, dedup_mid=True)
    t_s, r_s = _take_from(still_pool, q_s, dedup_mid=True)
    picked.extend(t_g)
    picked.extend(t_p)
    picked.extend(t_s)

    # 若某一池样本不足，交替从其余两池未用项补齐（先保影片不重复）
    leftover: list[dict] = []
    for i_l in range(max(len(r_g), len(r_p), len(r_s))):
        if i_l < len(r_g):
            leftover.append(r_g[i_l])
        if i_l < len(r_p):
            leftover.append(r_p[i_l])
        if i_l < len(r_s):
            leftover.append(r_s[i_l])
    if len(picked) < count:
        for it in leftover:
            if len(picked) >= count:
                break
            u = str(it.get("url") or "")
            m = int(it.get("metadata_id") or 0)
            if u in used_urls_picked:
                continue
            if m > 0 and m in used_mids_picked:
                continue
            picked.append(it)
            used_urls_picked.add(u)
            if m > 0:
                used_mids_picked.add(m)
    # 极端小片量演员（总片数 < count）最后放宽同片限制，仍保每张图 URL 唯一
    if len(picked) < count:
        for it in leftover:
            if len(picked) >= count:
                break
            u = str(it.get("url") or "")
            if u in used_urls_picked:
                continue
            picked.append(it)
            used_urls_picked.add(u)

    fronts = picked[:count]
    random.shuffle(fronts)

    spicy_backs.sort(key=lambda x: -(x["spice"] + random.uniform(0.0, 0.30)))
    random.shuffle(normal_backs)
    random.shuffle(fallback_backs)
    back_pool_raw = spicy_backs + normal_backs + fallback_backs
    # 剔除背面池中的 DMM NOW PRINTING 占位图与死链（紧缩同步预算至 0.6s，未探完交后台）
    bk_probe_list = [b["raw_src"] for b in back_pool_raw[: max(count * 2 + 4, 24)]]
    bk_probe = _probe_stills_batch(bk_probe_list, budget_s=0.6)
    bk_unprobed = [u for u in bk_probe_list if u not in bk_probe]
    if bk_unprobed:
        threading.Thread(target=_probe_stills_batch, args=(bk_unprobed[:20], 2.0), daemon=True, name="cb-bk-probe").start()
    back_pool = [b for b in back_pool_raw if bk_probe.get(b["raw_src"]) is not False]
    if not back_pool:
        back_pool = back_pool_raw

    pairs: list[dict] = []
    used_back: set[str] = set()
    front_pub_urls: set[str] = {str(f.get("pub_url") or "") for f in fronts if f.get("pub_url")}
    comp_counts: dict[str, int] = {"gravure": 0, "poster": 0, "still_clean": 0}

    for i, fr in enumerate(fronts):
        if len(pairs) >= count:
            break
        fmid = int(fr.get("metadata_id") or 0)
        best_bk = None
        for bk in back_pool:
            if bk["url"] in used_back or bk["url"] in front_pub_urls:
                continue
            if fmid > 0 and bk["metadata_id"] == fmid and len(back_pool) > count:
                continue
            best_bk = bk
            break
        if best_bk is None:
            for bk in back_pool:
                if bk["url"] not in used_back and bk["url"] not in front_pub_urls:
                    best_bk = bk
                    break
        if best_bk is None:
            for bk in back_pool:
                if bk["url"] not in used_back:
                    best_bk = bk
                    break
        if best_bk is None:
            continue
        used_back.add(best_bk["url"])
        fsrc = str(fr.get("source") or "gravure")
        comp_counts[fsrc] = comp_counts.get(fsrc, 0) + 1
        pairs.append({
            "id": f"cb_{aid}_{i}_{best_bk['metadata_id']}",
            "front": fr["url"],
            "back": best_bk["url"],
            "ratio": 0.74,
            "back_ratio": 1.5,
            "front_source": fsrc,
            "metadata_id": int(best_bk["metadata_id"]),
            "number": str(best_bk["number"]),
            "title": str(best_bk["title"]),
        })

    resp_payload = {
        "ok": True,
        "actor_id": aid,
        "has_external": len(gravure_pool) > 0,
        "composition": comp_counts,
        "pairs": pairs,
    }
    if pairs:
        if len(_CONTRAST_CACHE) > 200:
            _CONTRAST_CACHE.clear()
        _CONTRAST_CACHE[cb_ckey] = (time.time(), resp_payload)
    return handler._json(resp_payload)


def route_search_recommendations(handler, query, *_):
    """个性化自然语言搜索推荐（GET /api/user/search/recommendations?mode=smart|classic&refresh=0|1&exclude=...）。
    融合用户喜好、观看/搜索历史、真实库藏与可控随机性，返回搜索框灰色推荐占位词 + 动态推荐发现列表。
    """
    _mark_vision_activity()
    mode = ((query.get("mode") or ["smart"])[0] or "smart").strip().lower()
    if mode not in ("smart", "classic"):
        mode = "smart"
    refresh = ((query.get("refresh") or ["0"])[0] or "0").strip() == "1"
    raw_excl = ((query.get("exclude") or [""])[0] or "").strip()
    exclude = [x.strip() for x in raw_excl.split("|") if x.strip()][:30] if raw_excl else []
    if _NL_SEARCH is None or not hasattr(_NL_SEARCH, "recommend_search_queries"):
        return handler._json({
            "ok": True,
            "mode": mode,
            "llm_enriched": False,
            "placeholders": [],
            "featured": [],
            "pills": [],
        })
    import sys as _sys
    V = _sys.modules[__name__]
    res = _NL_SEARCH.recommend_search_queries(V, mode=mode, exclude=exclude, refresh=refresh)
    return handler._json(res)


def install(api) -> None:
    global A
    A = api
    for sql in DDL:
        api.add_ddl(sql)
    api.add_init(_init_extension)

    api.route("GET", r"/api/user/vision/portrait")(route_vision_portrait)
    api.route("GET", r"/api/user/actors/(\d+)/wardrobe")(route_actor_wardrobe)
    api.route("GET", r"/api/user/actors/(\d+)/contrast-box")(route_actor_contrast_box)
    api.route("GET", r"/api/user/actors/(\d+)/sns")(route_actor_sns_get)
    api.route("POST", r"/api/user/actors/(\d+)/sns")(route_actor_sns_post)
    api.route("POST", r"/api/user/actors/(\d+)/photos/scan")(route_actor_photos_scan)
    api.route("GET", r"/api/user/actor-photos/(\d+)")(route_actor_photo_file)
    api.route("GET", r"/api/user/visual-channels/(\d+)/stills")(route_visual_channel_stills)
    api.route("PUT", r"/api/user/visual-channels/(\d+)")(route_visual_channel_update)
    api.route("DELETE", r"/api/user/visual-channels/(\d+)")(route_visual_channel_delete)
    api.route("GET", r"/api/user/visual-channels")(route_visual_channels_list)
    api.route("POST", r"/api/user/visual-channels")(route_visual_channels_create)
    api.route("GET", r"/api/user/stills/similar")(route_stills_similar)
    api.route("GET", r"/api/user/vision/status")(route_vision_status)
    api.route("GET", r"/api/user/vision/engine")(route_vision_engine_status)
    api.route("POST", r"/api/user/vision/engine/enable")(route_vision_engine_enable)
    api.route("POST", r"/api/user/vision/engine/disable")(route_vision_engine_disable)
    api.route("POST", r"/api/user/vision/engine/uninstall")(route_vision_engine_uninstall)
    api.route("POST", r"/api/user/vision/engine/clear-outputs")(route_vision_engine_clear_outputs)
    api.route("POST", r"/api/user/vision/engine/onboard-dismiss")(route_vision_engine_onboard_dismiss)
    api.route("POST", r"/api/user/vision/engine/idle-warmup")(route_vision_engine_idle_warmup)
    api.route("POST", r"/api/user/vision/engine/backfill/stop")(route_vision_engine_backfill_stop)
    api.route("POST", r"/api/user/vision/engine/backfill")(route_vision_engine_backfill)
    api.route("POST", r"/api/user/vision/warm/stop")(route_vision_warm_stop)
    api.route("POST", r"/api/user/vision/warm")(route_vision_warm)
    api.route("GET", r"/api/user/search/recommendations")(route_search_recommendations)
    api.route("POST", r"/api/user/search/smart")(route_smart_search)
    api.route("POST", r"/api/user/search/feedback")(route_search_feedback)
