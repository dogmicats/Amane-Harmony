#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开扩展：演员页数据代理（scope=public，随公版一起发布）。

数据源是 amane 上游自带的 /api/actors* 与 /api/metadata，本服务不建表、不写库，
只做三件事：

  1. 只透传白名单参数 —— 扩展不能变成任意上游查询入口；
  2. 把 image_urls / poster_urls / thumb_urls 里的外链统一转成
     `/img?b=<base64url>&t=...`（由核心 public_image() 处理），
     客户端 Store.img() 直接补前缀即可，绕开 ArkUI 对 % 的二次编码；
  3. 裁剪成页面真正需要的字段 —— 列表不带 overview / raw / provider 快照，
     外网流量下省掉大半响应体。

不 import server.py：所有依赖由 ExtensionHost 通过 install(api) 注入。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.parse
import urllib.request
from datetime import date

A = None  # type: ignore[assignment]

# 核心是否提供 amane_rel（关键词相关性分档）：None = 还没检测过
_REL_OK: bool | None = None

SORT_VALUES = {
    "name", "count", "updated_at", "has_image",
    "birthday", "height", "bust", "waist", "hip", "cup",
    "my_rating",
}
MEDIA_SORT = {
    "number", "title", "studio", "release",
    "created_at", "updated_at", "file_count", "score",
}


def _one(query: dict, key: str, default: str = "") -> str:
    return (query.get(key) or [default])[0]


def _int(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(n, hi))


def _num(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _str_list(value) -> list[str]:
    return [x for x in (value or []) if isinstance(x, str)] if isinstance(value, list) else []


def _images(urls) -> list[str]:
    """外链头像 → 代理 URL；白名单外的主机（如 commons.wikimedia.org）直接丢掉。"""
    out: list[str] = []
    for u in _str_list(urls):
        p = A.public_image(u)
        if p and p not in out:
            out.append(p)
    return out


def _poster(item: dict) -> str:
    """影片海报：统一交给核心 `public_image`（本地资源也会转成旁挂代理，外网可看）。"""
    for key in ("poster_urls", "thumb_urls"):
        for u in _str_list(item.get(key)):
            p = A.public_image(u)
            if p:
                return p
    return ""


def _card(a: dict) -> dict:
    imgs = _images(a.get("image_urls"))
    return {
        "id": _num(a.get("id")),
        "name": _text(a.get("name")),
        "count": _num(a.get("count")),
        "gender": (_text(a.get("gender")) or "unknown").strip().lower(),
        "birthday": _text(a.get("birthday")),
        "birthplace": _text(a.get("birthplace")),
        "height": _num(a.get("height")),
        "bust": _num(a.get("bust")),
        "waist": _num(a.get("waist")),
        "hip": _num(a.get("hip")),
        "cup": _text(a.get("cup")),
        "avatar": imgs[0] if imgs else "",
    }


def _upstream(path: str, params: dict, handler):
    try:
        return A.amane_get(path, params)
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 上游 {path} 失败: {exc}")
        handler._error(502, f"amane 演员数据不可用: {exc}")
        return None


_CUP = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _range(params: dict, query: dict, key: str, lo: int = 0, hi: int = 300) -> None:
    """把 `<key>_min` / `<key>_max` 这类数值筛选从 query 抄进上游参数。"""
    for edge in ("min", "max"):
        raw = _one(query, f"{key}_{edge}")
        if raw == "":
            continue
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        params[f"{key}_{edge}"] = max(lo, min(value, hi))


def _date_range(params: dict, query: dict, key: str) -> None:
    for edge in ("min", "max"):
        raw = _one(query, f"{key}_{edge}")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            params[f"{key}_{edge}"] = raw


# --------------------------------------------------------------------- 路由
def _marks_of(ids: list) -> dict:
    """一次性汇总这些影片的媒体标记：无码 / 破解 / 流出 / 中字。

    分类页、演员作品、共演结果都要显示，所以统一在服务端算好，
    别让客户端为 20 张卡片各查一次。
    """
    ids = [int(i) for i in ids if int(i or 0) > 0]
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT metadata_id, "
                "MAX(CASE WHEN UPPER(mosaic)='CRACKED' THEN 1 ELSE 0 END) c, "
                "MAX(CASE WHEN UPPER(mosaic)='LEAKED' THEN 1 ELSE 0 END) l, "
                "MAX(CASE WHEN UPPER(mosaic)='UNCENSORED' THEN 1 ELSE 0 END) u, "
                "MAX(CASE WHEN has_subtitle_in_name=1 OR has_external_subtitle=1 "
                "THEN 1 ELSE 0 END) s "
                "FROM media_files WHERE metadata_id IN (" + ph + ") "
                "GROUP BY metadata_id",
                ids,
            ).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN 取媒体标记失败: {exc}")
        return {}
    out: dict = {}
    for r in rows:
        marks: list = []
        if r["u"]:
            marks.append("无码")
        if r["c"]:
            marks.append("破解")
        if r["l"]:
            marks.append("流出")
        if r["s"]:
            marks.append("中字")
        if marks:
            out[r["metadata_id"]] = marks
    return out


def _has_rel() -> bool:
    """核心 1.3.41+ 在 amane_db() 连接上注册了 amane_rel(name, kw)（相关性分档）。

    只检测一次：老核心没有这个函数时搜索退回上游代理，不因为排序升级把搜索打挂。
    """
    global _REL_OK
    if _REL_OK is None:
        try:
            with A.amane_db() as conn:
                conn.execute("SELECT amane_rel('a', 'a')").fetchone()
            _REL_OK = True
        except Exception:  # noqa: BLE001
            _REL_OK = False
            A.log("WARN actors: 核心未提供 amane_rel，搜索退回上游")
    return _REL_OK


# 搜索分支的排序键：只映射确定存在的列，其余（updated_at / has_image）退回名字，
# 免得因为猜错列名让整个搜索 500。作品数用 SELECT 里算好的别名 cnt。
_SEARCH_SORT = {
    "count": "cnt",
    "name": "a.name COLLATE NOCASE",
    "birthday": "a.birthday",
    "height": "a.height",
    "bust": "a.bust",
    "waist": "a.waist",
    "hip": "a.hip",
    "cup": "a.cup",
}


def _search_actors(handler, params: dict, query: dict) -> bool:
    """搜索演员：本地库按相关性排序 + 精确分页（2.4.6.21）。

    为什么不能直接透传上游：`/api/actors?search=` 只有「包含匹配」，排序是作品数
    / 名字。排序必须发生在 LIMIT 之前才有意义（否则只有第一页是对的），所以这里
    在 actors + actor_aliases 上一次算好档位，分页在 SQL 里做。

    卡片字段仍用上游 `ids=` 批量取：头像代理、count 口径、字段裁剪与列表其它分支
    保持一致，不在这里另造一套。返回 True = 已写响应。
    """
    kw = params.get("search") or ""
    if not _has_rel() or not kw:
        return False

    where: list[str] = [
        "(amane_rel(a.name, ?) IS NOT NULL "
        "OR EXISTS (SELECT 1 FROM actor_aliases ax WHERE ax.actor_id = a.id "
        "AND amane_rel(ax.name, ?) IS NOT NULL))"
    ]
    args: list = [kw, kw]

    gender = [g for g in (query.get("gender") or []) if g in ("female", "male", "unknown")]
    if gender:
        where.append(f"LOWER(a.gender) IN ({','.join('?' * len(gender))})")
        args.extend(gender)
    if _one(query, "has_image", "true") in ("true", "1"):
        where.append("a.image_urls IS NOT NULL AND a.image_urls NOT IN ('', '[]', 'null')")
    for key in ("height", "bust", "waist", "hip"):
        for edge, op in (("min", ">="), ("max", "<=")):
            raw = _one(query, f"{key}_{edge}")
            if raw.isdigit():
                where.append(f"a.{key} {op} ?")
                args.append(int(raw))
    for edge, op in (("min", ">="), ("max", "<=")):
        raw = _one(query, f"birthday_{edge}")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            where.append(f"substr(a.birthday, 1, 10) {op} ?")
            args.append(raw)
    for edge, op in (("min", ">="), ("max", "<=")):
        cup = _one(query, f"cup_{edge}").strip().upper()
        if len(cup) == 1 and cup in _CUP:
            where.append(f"UPPER(a.cup) {op} ?")
            args.append(cup)
    place = _one(query, "birthplace").strip()
    if place:
        where.append("a.birthplace LIKE ?")
        args.append(f"%{place[:40]}%")

    cond = " AND ".join(where)
    order = params["order"].upper()
    sort_col = _SEARCH_SORT.get(params["sort_by"], "a.name COLLATE NOCASE")
    # rel 越小越准；同档按用户选的排序，再按名字长度（更短的通常更接近）
    order_sql = f"rel ASC, {sort_col} {order}, LENGTH(a.name) ASC, a.id ASC"
    sql = (
        "SELECT a.id AS id, "
        "(SELECT COUNT(*) FROM metadata_actors ma "
        " JOIN media_files f ON f.metadata_id = ma.metadata_id "
        " WHERE ma.actor_id = a.id) AS cnt, "
        "COALESCE(amane_rel(a.name, ?), "
        "(SELECT MIN(amane_rel(al.name, ?)) FROM actor_aliases al "
        " WHERE al.actor_id = a.id)) AS rel "
        "FROM actors a "
        f"WHERE {cond} ORDER BY {order_sql} LIMIT ? OFFSET ?"
    )
    count_sql = f"SELECT COUNT(*) FROM actors a WHERE {cond}"
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                sql, (kw, kw, *args, params["limit"], params["offset"])).fetchall()
            total = _num(conn.execute(count_sql, args).fetchone()[0])
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 搜索失败: {exc}")
        return False

    ids = [_num(r["id"]) for r in rows]
    if not ids:
        handler._json({"items": [], "total": total, "offset": params["offset"],
                       "limit": params["limit"]})
        return True
    _up = _upstream("/api/actors", {"ids": ids, "limit": len(ids)}, handler)
    if _up is None:
        return True
    by_id: dict = {}
    for a in (_up.get("items") or []):
        if isinstance(a, dict):
            by_id[_num(a.get("id"))] = a
    fav = _fav_set()
    items: list = []
    for aid in ids:              # 相关性顺序由本地 SQL 决定，上游 IN 查询不保序
        raw = by_id.get(aid)
        if raw is None:
            continue
        card = _card(raw)
        card["isFavorite"] = aid in fav
        items.append(card)
    handler._json({"items": items, "total": total, "offset": params["offset"],
                   "limit": params["limit"]})
    return True


def _ratings_of(ids: list) -> dict:
    """一次取出这些演员的星级（{id: stars}），避免逐条查。"""
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    try:
        with A.user_db() as conn:
            rows = conn.execute(
                f"SELECT facet_id, stars FROM facet_rating "
                f"WHERE kind = 'actor' AND facet_id IN ({ph})", list(ids)).fetchall()
        return {_num(r[0]): _num(r[1]) for r in rows}
    except Exception:  # noqa: BLE001
        return {}


def _local_rating_page(params: dict, rating: str) -> tuple[list[int], int]:
    """按「我的评分」筛 / 排演员（本地 SQL，评分在 user.db 的 facet_rating）。

    为什么单独走一条本地路径：演员列表默认是**上游**分页（`/api/actors`），
    上游不认识我们的评分。评分条件一旦出现就必须自己在本地算，才能保证分页正确。
    """
    where: list[str] = []
    args: list = []
    if rating == "none":
        where.append("r.stars IS NULL")
    elif rating.isdigit():
        where.append("r.stars = ?")
        args.append(int(rating))
    cond = ("WHERE " + " AND ".join(where) + " ") if where else ""
    order = "DESC" if params["order"] == "desc" else "ASC"
    order_sql = f"(r.stars IS NULL) ASC, r.stars {order}, a.name COLLATE NOCASE ASC"
    db = os.path.join(os.environ.get("DATA_DIR", "/data"), "user.db")
    try:
        with A.amane_db() as conn:
            try:
                conn.execute("ATTACH DATABASE ? AS u", (db,))
            except Exception:  # noqa: BLE001 - 已挂载就继续
                pass
            join = ("FROM actors a LEFT JOIN u.facet_rating r "
                    "ON r.kind = 'actor' AND r.facet_id = a.id ")
            total = _num(conn.execute(
                f"SELECT COUNT(*) {join}{cond}", args).fetchone()[0])
            rows = conn.execute(
                f"SELECT a.id AS id {join}{cond} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                args + [params["limit"], params["offset"]]).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 评分筛选失败: {exc}")
        return [], 0
    return [_num(r["id"]) for r in rows], total


def actors_list(handler, query, *_):
    """GET /api/user/actors —— 演员网格，分页 + 搜索 + 排序 + 多维筛选。

    上游 ActorBrowseParams 支持的筛选比这里多得多（出生地包含匹配、user_tag_ids、
    saved_query_id 等），这里只透传页面真正会用的几类，并逐个做白名单校验 ——
    扩展不能变成任意上游查询入口。
    """
    params: dict = {
        "offset": _int(_one(query, "offset", "0"), 0, 0, 100000),
        "limit": _int(_one(query, "limit", "30"), 30, 1, 200),
        "sort_by": _one(query, "sort_by", "count"),
        "order": _one(query, "order", "desc"),
    }
    if params["sort_by"] not in SORT_VALUES:
        params["sort_by"] = "count"
    if params["order"] not in ("asc", "desc"):
        params["order"] = "desc"
    search = _one(query, "search")
    if search:
        params["search"] = search
    if _one(query, "has_image", "true") in ("true", "1"):
        params["has_image"] = "true"
    if _one(query, "has_person") in ("true", "1"):
        params["has_person"] = "true"
    gender = query.get("gender") or []
    if gender:
        picked = [g for g in gender if g in ("female", "male", "unknown")]
        if picked:
            params["gender"] = picked

    # 数值区间：身高 / 三围
    for key in ("height", "bust", "waist", "hip"):
        _range(params, query, key)
    # 罩杯区间：字母序，上游大小写不敏感
    for edge in ("min", "max"):
        cup = _one(query, f"cup_{edge}").strip().upper()
        if len(cup) == 1 and cup in _CUP:
            params[f"cup_{edge}"] = cup
    _date_range(params, query, "birthday")
    place = _one(query, "birthplace").strip()
    if place:
        params["birthplace"] = place[:40]

    # 只看收藏：上游没有这个筛选条件，走本地的收藏表
    if _one(query, "favorite") in ("true", "1"):
        return _favorite_actors(handler, params)

    # 我的评分：上游不认这个条件，必须走本地 SQL 才能保证分页正确
    rating = _one(query, "rating").strip()
    if rating not in ("none", "1", "2", "3", "4", "5"):
        rating = ""
    if rating or params["sort_by"] == "my_rating":
        ids, total = _local_rating_page(params, rating)
        if not ids:
            handler._json({"items": [], "total": total, "offset": params["offset"],
                           "limit": params["limit"]})
            return
        up = _upstream("/api/actors", {"ids": ids, "limit": len(ids)}, handler)
        if up is None:
            return
        by_id: dict = {}
        for a in (up.get("items") or []):
            if isinstance(a, dict):
                by_id[_num(a.get("id"))] = a
        fav = _fav_set()
        stars = _ratings_of(ids)
        items: list = []
        for aid in ids:
            raw = by_id.get(aid)
            if raw is None:
                continue
            card = _card(raw)
            card["isFavorite"] = aid in fav
            card["myRating"] = stars.get(aid, 0)
            items.append(card)
        handler._json({"items": items, "total": total, "offset": params["offset"],
                       "limit": params["limit"]})
        return

    # 有关键词：本地按相关性排序（越精准越靠前），分页仍然准
    if search and _search_actors(handler, params, query):
        return

    data = _upstream("/api/actors", params, handler)
    if data is None:
        return
    items = [_card(a) for a in (data.get("items") or []) if isinstance(a, dict)]
    fav = _fav_set()
    for it in items:
        it["isFavorite"] = int(it.get("id") or 0) in fav
    handler._json({
        "items": items,
        "total": _num(data.get("total")),
        "offset": params["offset"],
        "limit": params["limit"],
    })


def _photo_file_exists(url: str) -> bool:
    """过滤掉 actor_gallery 里磁盘文件已丢失的 /api/user/photo/<name> 死链，杜绝写真库出现黑图 404。"""
    if not url.startswith("/api/user/photo/"):
        return True
    fname = url.split("/api/user/photo/", 1)[1].split("?", 1)[0].strip()
    if not fname or "/" in fname or "\\" in fname:
        return False
    pdir = getattr(A, "photo_dir", None) or os.path.join(os.environ.get("DATA_DIR", "/data"), "photos")
    return os.path.isfile(os.path.join(pdir, fname))


def _actor_extra_photos(actor_id: int) -> list[str]:
    """合并 actor_gallery（gfriends/手动加图，过滤已丢失文件）与 actor_photos（本地挂载精修/SNS）进入演员页写真库。"""
    out: list[str] = [u for u in gallery_of(actor_id) if _photo_file_exists(u)]
    seen = set(out)
    try:
        with A.user_db() as conn:
            rows = conn.execute(
                "SELECT id FROM actor_photos WHERE actor_id = ? AND face_ok = 1 ORDER BY mood_score DESC, id DESC LIMIT 40",
                (actor_id,),
            ).fetchall()
            for r in rows:
                u = f"/api/user/actor-photos/{int(r['id'])}"
                if u not in seen:
                    seen.add(u)
                    out.append(u)
    except Exception:
        pass
    return out


def _gf_urls_for_actor(name: str, aliases: list[str], limit: int = 16) -> list[str]:
    """从本地已缓存的 gfriends-index.json（32,000+ 演员）O(1) 命中主名+别名写真 URL。"""
    index = _gf_index(blocking=False)
    if not index:
        return []
    compact = _GF.get("by_compact") or {}
    out: list[str] = []
    seen: set[str] = set()
    names = [name.strip()] + [a.strip() for a in aliases if a and a.strip() != name.strip()]
    for nm in names:
        if not nm:
            continue
        hits = list(index.get(nm, []))
        if not hits:
            key = nm.replace(" ", "")
            hits = list(compact.get(key, []))
        for u in hits:
            if u not in seen:
                seen.add(u)
                out.append(u)
                if len(out) >= limit:
                    return out
    return out


# 缓存 (ts, ok, etag, content_length)：利用 HEAD 响应头免费拿 ETag 与 Content-Length，零像素下载即可去重 gfriends 跨厂牌同图！
_GF_PROBE_CACHE: dict[str, tuple[float, bool, str, int]] = {}
_GF_PROBE_INFLIGHT: set[str] = set()
_PHOTO_DHASH_CACHE: dict[str, int] = {}


def _calc_dhash_bytes(blob: bytes) -> int:
    try:
        import io
        from PIL import Image  # type: ignore
        with Image.open(io.BytesIO(blob)) as im:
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


def _file_dhash(path: str) -> int:
    if not path or not os.path.isfile(path):
        return 0
    hit = _PHOTO_DHASH_CACHE.get(path)
    if hit is not None:
        return hit
    try:
        dh = _calc_dhash_bytes(open(path, "rb").read())
        if dh:
            if len(_PHOTO_DHASH_CACHE) > 4000:
                _PHOTO_DHASH_CACHE.clear()
            _PHOTO_DHASH_CACHE[path] = dh
        return dh
    except OSError:
        return 0


def _portrait_cached_dhash_for_src(src: str) -> int:
    """若 vision 扩展已经缓存过该远端写真，直接复用其缓存 JPEG 计算 dHash 做跨源视觉去重。"""
    pdir = os.path.join(os.path.dirname(getattr(A, "photo_dir", "/data/photos")), "portrait_cache")
    for mode in ("raw", "crop"):
        ck = hashlib.md5(f"{mode}|{src}|".encode("utf-8", errors="ignore")).hexdigest()
        p = os.path.join(pdir, f"{ck}.jpg")
        if os.path.isfile(p):
            return _file_dhash(p)
    return 0


def _probe_gf_urls_worker(urls: list[str]) -> None:
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor
    now = time.time()

    def _probe(u: str) -> tuple[str, bool, str, int]:
        try:
            req = urllib.request.Request(
                u,
                headers={"User-Agent": "AmaneMediaLibrary/3.0"},
                method="HEAD",
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                ok = 200 <= resp.status < 300
                etag = str(resp.headers.get("ETag") or "").strip().strip('"')
                try:
                    clen = int(resp.headers.get("Content-Length") or "0")
                except ValueError:
                    clen = 0
                return u, ok, etag, clen
        except Exception:
            return u, False, "", 0

    try:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for u, ok, etag, clen in ex.map(_probe, urls[:24]):
                if len(_GF_PROBE_CACHE) > 8000:
                    _GF_PROBE_CACHE.clear()
                _GF_PROBE_CACHE[u] = (now, ok, etag, clen)
    except Exception:
        pass
    finally:
        for u in urls:
            _GF_PROBE_INFLIGHT.discard(u)


def _filter_live_gf_urls(urls: list[str], max_keep: int = 16, blocking: bool = False) -> list[str]:
    """gfriends 外链验活 + 按 ETag / Content-Length 跨厂牌去重：
    默认 non-blocking（演员详情页 0ms 返回不卡 2.5~5s，未缓存链接交给后台并发 HEAD 验活与指纹采集）。
    """
    if not urls:
        return []
    import threading
    now = time.time()
    need_probe: list[str] = []
    for u in urls:
        hit = _GF_PROBE_CACHE.get(u)
        if (not hit or (now - hit[0]) > 21600.0) and u not in _GF_PROBE_INFLIGHT:
            need_probe.append(u)

    if need_probe:
        if blocking:
            for u in need_probe[:20]:
                _GF_PROBE_INFLIGHT.add(u)
            _probe_gf_urls_worker(need_probe[:20])
        else:
            batch = need_probe[:20]
            for u in batch:
                _GF_PROBE_INFLIGHT.add(u)
            threading.Thread(target=_probe_gf_urls_worker, args=(batch,), daemon=True, name="gf-probe-bg").start()

    live: list[str] = []
    seen_etags: set[str] = set()
    seen_lens: set[int] = set()
    for u in urls:
        hit = _GF_PROBE_CACHE.get(u)
        if hit is not None:
            _, ok, etag, clen = hit
            if not ok:
                continue
            if etag and etag in seen_etags:
                continue
            if clen > 2048 and clen in seen_lens:
                continue
            if etag:
                seen_etags.add(etag)
            if clen > 2048:
                seen_lens.add(clen)
        live.append(u)
        if len(live) >= max_keep:
            break
    return live


def _detail_avatars(actor_id: int, raw_urls, name: str = "", aliases: list[str] | None = None) -> list[str]:
    """演员详情页「写真库」全量汇总（0ms 非阻塞 + 跨源 URL/ETag/Content-Length/dHash 四重去重）：
      1. 本地已入库的写真（actor_gallery + actor_photos）；
      2. actors.image_urls 有效头像；
      3. gfriends-index.json 官方写真（非阻塞验活 + 跨厂牌指纹与视觉 dHash 去重）。
    """
    out: list[str] = []
    seen: set[str] = set()
    seen_dhashes: list[int] = []
    seen_canon: set[str] = set()
    pdir = getattr(A, "photo_dir", os.path.join(os.environ.get("DATA_DIR", "/data"), "photos"))

    def _canon_gf(u: str) -> str:
        m = re.search(r"/Content/(.+?)(?:\?.*)?$", u or "")
        return ("gf:" + urllib.parse.unquote(m.group(1)).lower()) if m else ""

    def _is_dup_dhash(dh: int) -> bool:
        return bool(dh and any(_dhash_hamming(dh, prev) <= 8 for prev in seen_dhashes))

    # 1. 本地已有写真优先（毫秒直出 + 提取 dHash 避免后续远端源重复出现同一张写真）
    for u in _actor_extra_photos(actor_id):
        if not u or u in seen:
            continue
        dh = 0
        if u.startswith("/api/user/photo/"):
            fn = u.split("/api/user/photo/", 1)[1].split("?", 1)[0].strip()
            dh = _file_dhash(os.path.join(pdir, fn))
        if _is_dup_dhash(dh):
            continue
        seen.add(u)
        if dh:
            seen_dhashes.append(dh)
        out.append(u)

    # 2. actors.image_urls
    gf_fallback_raw: list[str] = []
    for u in _str_list(raw_urls):
        s = u.strip()
        if not s:
            continue
        if "raw.githubusercontent.com/gfriends/" in s:
            gf_fallback_raw.append(s)
            continue
        ck = _canon_gf(s)
        if ck and ck in seen_canon:
            continue
        dh = _portrait_cached_dhash_for_src(s)
        if _is_dup_dhash(dh):
            continue
        if s.startswith("http") and ("wikimedia.org" in s or "wikipedia.org" in s):
            p = f"/api/user/vision/portrait?src={urllib.parse.quote(s, safe='')}&mode=raw"
        else:
            p = A.public_image(s)
        if p and p not in seen:
            seen.add(p)
            if ck:
                seen_canon.add(ck)
            if dh:
                seen_dhashes.append(dh)
            out.append(p)

    # 3. 自动命中 gfriends-index.json（非阻塞验活 + 跨厂牌 ETag/Content-Length/dHash 去重）
    gf_hits = _filter_live_gf_urls(_gf_urls_for_actor(name, aliases or [], limit=24), max_keep=16, blocking=False)
    for gu in gf_hits:
        ck = _canon_gf(gu)
        if ck and ck in seen_canon:
            continue
        dh = _portrait_cached_dhash_for_src(gu)
        if _is_dup_dhash(dh):
            continue
        p = f"/api/user/vision/portrait?src={urllib.parse.quote(gu, safe='')}&mode=raw"
        if p not in seen:
            seen.add(p)
            if ck:
                seen_canon.add(ck)
            if dh:
                seen_dhashes.append(dh)
            out.append(p)

    if not gf_hits:
        for s in gf_fallback_raw:
            ck = _canon_gf(s)
            if ck and ck in seen_canon:
                continue
            p = A.public_image(s)
            if p and p not in seen:
                seen.add(p)
                if ck:
                    seen_canon.add(ck)
                out.append(p)
    return out[:24]


def actors_detail(handler, query, actor_id, *_):
    """GET /api/user/actors/{id} —— 详情，列表刻意不返回的字段在这里补齐。"""
    aid = int(actor_id)
    data = _upstream(f"/api/actors/{aid}", {}, handler)
    if data is None:
        return
    out = _card(data)
    aliases = _str_list(data.get("aliases"))
    avatars = _detail_avatars(aid, data.get("image_urls"), name=_text(data.get("name")), aliases=aliases)
    if avatars:
        # 优先使用有效可用的首张写真作为头图（避免旧死链导致黑头图）
        if not out.get("avatar") or "raw.githubusercontent.com" in str(data.get("image_urls") or ""):
            out["avatar"] = avatars[0]
    out.update({
        "aliases": aliases,
        "overview": _text(data.get("overview")),
        "tagline": _text(data.get("tagline")),
        "birthplace": _text(data.get("birthplace")),
        "bust": _num(data.get("bust")),
        "waist": _num(data.get("waist")),
        "hip": _num(data.get("hip")),
        "avatars": avatars,
        "updated_at": _text(data.get("updated_at")),
        "isFavorite": aid in _fav_set(),
        "myRating": _ratings_of([aid]).get(aid, 0),
    })
    handler._json(out)


def actors_media(handler, query, actor_id, *_):
    """GET /api/user/actors/{id}/media —— 该演员参演的影片（复用上游筛选）。

    除了本人，还允许追加：`tag_id`（按标签收窄）、`co_actor_id`（合作演员，
    上游多值 actor_id 是 AND）、`has_subtitle` / `mosaic` / `definition`。
    演员详情页的「更多筛选」子界面就靠这些参数。
    """
    params: dict = {
        "actor_id": [int(actor_id)],
        "offset": _int(_one(query, "offset", "0"), 0, 0, 100000),
        "limit": _int(_one(query, "limit", "24"), 24, 1, 200),
        "sort_by": _one(query, "sort_by", "release"),
        "order": _one(query, "order", "desc"),
    }
    if params["sort_by"] not in MEDIA_SORT:
        params["sort_by"] = "release"
    if params["order"] not in ("asc", "desc"):
        params["order"] = "desc"

    for extra in _ids(query, "co_actor_id"):
        if extra not in params["actor_id"]:
            params["actor_id"].append(extra)
    tags = _ids(query, "tag_id")
    if tags:
        params["tag_id"] = tags
    if _one(query, "has_subtitle") in ("true", "1"):
        params["has_subtitle"] = "true"
    mosaic = _one(query, "mosaic")
    if mosaic in ("uncensored", "cracked", "leaked"):
        params["mosaic"] = mosaic
    definition = _one(query, "definition")
    if definition:
        params["definition"] = definition

    data = _upstream("/api/metadata", params, handler)
    if data is None:
        return
    rows = [m for m in (data.get("items") or []) if isinstance(m, dict)]
    marks_map = _marks_of([_num(m.get("id")) for m in rows])
    items = []
    for m in rows:
        try:
            score = float(m.get("score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        items.append({
            "id": _num(m.get("id")),
            "number": _text(m.get("number")),
            "title": _text(m.get("title")),
            "release": _text(m.get("release")),
            "score": round(score, 2),
            "poster": _poster(m),
            "marks": marks_map.get(_num(m.get("id")), []),
        })
    # 覆盖层（2.5.5.7）：换过的封面 / 片名在演员作品里也要生效
    try:
        if hasattr(A, "apply_overrides"):
            A.apply_overrides(items)
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors 套覆盖层失败: {exc}")
    handler._json({
        "items": items,
        "total": _num(data.get("total")),
        "offset": params["offset"],
        "limit": params["limit"],
    })


def actors_lookup(handler, query, *_):
    """GET /api/user/actors/lookup?name=... —— 影片详情里的演员名反查实体 id。

    /api/user/item/{id} 只给名字数组，没有 actor_ids；点演员名进演员页要先解析。
    先精确匹配展示名，再在少量候选里找别名，找不到回 id=0 让客户端提示。
    """
    name = _one(query, "name")
    if not name:
        return handler._error(400, "缺少 name")
    data = _upstream("/api/actors", {"search": name, "limit": 50}, handler)
    if data is None:
        return
    candidates = [a for a in (data.get("items") or []) if isinstance(a, dict)]
    for a in candidates:
        if _text(a.get("name")) == name:
            return handler._json({"id": _num(a.get("id")), "name": name})
    for a in candidates[:10]:
        aid = _num(a.get("id"))
        if not aid:
            continue
        try:
            full = A.amane_get(f"/api/actors/{aid}")
        except Exception:  # noqa: BLE001
            continue
        if name in _str_list(full.get("aliases")):
            return handler._json({"id": aid, "name": _text(a.get("name")) or name})
    return handler._json({"id": 0, "name": name})


# --------------------------------------------------------------------- 阵容 / 共演

def _poster_of(row) -> str:
    """从 metadata 行取海报：本地缓存优先，其次外链代理。"""
    for key in ("poster_urls", "thumb_urls"):
        raw = row[key]
        try:
            urls = A.json.loads(raw) if isinstance(raw, str) else (raw or [])
        except (TypeError, ValueError):
            urls = []
        if not isinstance(urls, list):
            continue
        for u in urls:
            if not isinstance(u, str):
                continue
            # ★ 一律过 `public_image`（2026-11-17 修）：库里存的是 `/api/resources/<hash>`
            # （上游内网路径），这里原样返回的话客户端按前缀分流到上游，外网/非上游端口
            # 就是 404 —— 用户报「筛选列表的海报很多不显示」正是这一条。
            # `public_image` 会把它改成旁挂的 `/api/user/res/<hash>`；外链转 `/img?b=`。
            p = A.public_image(u)
            if p:
                return p
    return ""


def _avatars_for(ids: list[int]) -> dict:
    """批量取头像：一次上游 /api/actors?ids=…，避免逐个演员发 N 次请求。"""
    if not ids:
        return {}
    try:
        data = A.amane_get("/api/actors", {"ids": ids, "limit": len(ids)})
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors 批量取头像失败: {exc}")
        return {}
    out: dict = {}
    for a in (data.get("items") or []):
        if not isinstance(a, dict):
            continue
        imgs = _images(a.get("image_urls"))
        out[_num(a.get("id"))] = imgs[0] if imgs else ""
    return out


def _age_of(release, birthday) -> int:
    """发行日 − 生日 = 这位演员出演本片时的周岁。0 = 资料不足，不显示。

    上游 amane 没有「出演时岁数」字段，只有 metadata.release 与 actors.birthday。
    口径必须与核心 /api/user/browse 的 cast_age_min/max 里的 SQL 完全一致：
    年份差，若发行日还没到当年生日再减一岁。异常日期 / 超出 18~90 一律当 0：
    客户端年龄分桶从 18 起，低于 18 的岁数不展示、不参与筛选与排序
    （2026-11-10 2.4.4.1 收紧，原先 10~90 会让脏生日算出 12 岁这种值）。
    """
    try:
        r = date.fromisoformat(str(release)[:10])
        b = date.fromisoformat(str(birthday)[:10])
    except (TypeError, ValueError):
        return 0
    age = r.year - b.year - (1 if (r.month, r.day) < (b.month, b.day) else 0)
    return age if 18 <= age <= 90 else 0


def _cast_rows(metadata_ids: list[int]) -> dict:
    """一次查出这些影片的演员（含性别、出演时岁数），用于结果卡片上直接展示阵容。"""
    if not metadata_ids:
        return {}
    ph = ",".join("?" * len(metadata_ids))
    out: dict = {}
    with A.amane_db() as conn:
        rows = conn.execute(
            "SELECT ma.metadata_id, a.id, a.name, a.gender, a.birthday, m.release "
            "FROM metadata_actors ma "
            "JOIN actors a ON a.id = ma.actor_id "
            "JOIN metadata m ON m.id = ma.metadata_id "
            f"WHERE ma.metadata_id IN ({ph}) ORDER BY ma.position, a.id",
            metadata_ids,
        ).fetchall()
    for r in rows:
        # 库里存的是大写 FEMALE/MALE，客户端一律按小写比较性别，
        # 这里统一小写，否则「只看女演员」会把整个阵容过滤空、头像全消失。
        gender = (r["gender"] or "unknown").strip().lower()
        out.setdefault(r["metadata_id"], []).append({
            "id": r["id"],
            "name": r["name"] or "",
            "gender": gender,
            "age": _age_of(r["release"], r["birthday"]),
        })
    return out


def _director_names(metadata_ids: list[int]) -> dict:
    """一次查出这些影片的导演名（结果卡上要写「导演：xxx」，方便判断要不要排除）。"""
    if not metadata_ids:
        return {}
    ph = ",".join("?" * len(metadata_ids))
    out: dict = {}
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT md.metadata_id, d.name FROM metadata_directors md "
                "JOIN directors d ON d.id = md.director_id "
                f"WHERE md.metadata_id IN ({ph}) ORDER BY d.id", metadata_ids).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN 取导演名失败: {exc}")
        return {}
    for r in rows:
        name = (r["name"] or "").strip()
        if name:
            out.setdefault(r["metadata_id"], []).append(name)
    return out


def item_cast(handler, query, metadata_id, *_):
    """GET /api/user/item/{id}/cast —— 影片出演阵容（带头像）。

    核心 /api/user/item/{id} 只有演员名，没 id 也没头像；Emby 式的「头像+姓名」
    需要实体 id，这里按 position 取一次阵容，再用一次批量请求补齐头像。
    """
    mid = _int(metadata_id, 0, 1, 10 ** 9)
    cast = _cast_rows([mid]).get(mid, [])
    if not cast:
        return handler._json({"items": []})
    avatars = _avatars_for([c["id"] for c in cast])
    for c in cast:
        c["avatar"] = avatars.get(c["id"], "")
    handler._json({"items": cast})


CAST_SORT = {
    "release": "m.release",
    "number": "m.number COLLATE NOCASE",
    "updated_at": "m.updated_at",
    "runtime": "m.runtime",
    "score": "CAST(json_extract(m.scores, '$.javdb') AS REAL)",
    "random": "RANDOM()",
}


def _ids(query: dict, key: str) -> list[int]:
    out: list[int] = []
    for raw in (query.get(key) or []):
        for part in str(raw).split(","):
            part = part.strip()
            if part.isdigit():
                n = int(part)
                if 0 < n < 10 ** 9 and n not in out:
                    out.append(n)
    return out[:20]


def _sizes(query: dict, key: str) -> list[int]:
    """人数离散集合：`female_n=1,2` = 「1 个女演员 或 2 个女演员」。

    和 `_ids` 的区别是**允许 0**（`male_n=0` 就是「这部片没有男演员」），
    而 `_ids` 会把 0 当无效值丢掉。
    """
    out: list[int] = []
    for raw in (query.get(key) or []):
        for part in str(raw).split(","):
            part = part.strip()
            if not part.isdigit():
                continue
            n = int(part)
            if 0 <= n <= 99 and n not in out:
                out.append(n)
    return out[:8]


def _cast_filter(query: dict) -> dict:
    """共演筛选参数 → SQL 片段。**这是唯一来源**。

    cast_find 用它出结果列表，stills 扩展的 `scope=cast`（走 `stills_where` 钩子）
    用它抽剧照 —— 以后加筛选条件只改这里，两边不会漂。
    （「结果页按条件筛了、抽卡却还是全库」就是两处各写一份的典型后果。）

    返回 where / params / having / extra / body + 回显用的 echo。
    """
    actor_ids = _ids(query, "actor_id")
    fmin = _int(_one(query, "female_min", "0"), 0, 0, 99)
    fmax = _int(_one(query, "female_max", "99"), 99, 0, 99)
    mmin = _int(_one(query, "male_min", "0"), 0, 0, 99)
    mmax = _int(_one(query, "male_max", "99"), 99, 0, 99)
    cmin = _int(_one(query, "cast_min", "0"), 0, 0, 99)
    cmax = _int(_one(query, "cast_max", "99"), 99, 0, 99)
    if fmin > fmax:
        fmin, fmax = fmax, fmin
    if mmin > mmax:
        mmin, mmax = mmax, mmin
    if cmin > cmax:
        cmin, cmax = cmax, cmin
    # 离散人数集合（「1 女 或 2 女」）：非空时在 HAVING 里再加一条 IN，
    # 与上面的 BETWEEN 并存（区间保持 0~99 时两者不会互相打架）。
    female_n = _sizes(query, "female_n")
    male_n = _sizes(query, "male_n")
    director_ids = _ids(query, "director_id")
    skip_dirs = _ids(query, "exclude_director_id")

    where = ["EXISTS (SELECT 1 FROM media_files f WHERE f.metadata_id = m.id)"]
    params: list = []
    # 2.6.1.78（用户 23:51）：「在某个指定媒体库搜共演」。
    # 原来 cast_find 只要求「这部片有文件」，不分库，所以「库里 A 有、库 B 没有」的片
    # 一起混在结果里，做不出「只看这个库的共演」。
    # 加在这里（而不是 cast_find 自己拼 SQL）是因为 `_cast_filter` 是**唯一来源**：
    # stills 扩展的 `scope=cast`（抽卡墙）走的也是它，改一处两边一起生效，
    # 不会出现「列表按库筛了、抽卡却还是全库」这种两套逻辑。
    lib = _int(_one(query, "library_id", "0"), 0, 0, 10 ** 9)
    if lib > 0:
        where.append("EXISTS (SELECT 1 FROM media_files f2 "
                     "WHERE f2.metadata_id = m.id AND f2.library_id = ?)")
        params.append(lib)
    if actor_ids:
        ph = ",".join("?" * len(actor_ids))
        where.append(
            "m.id IN (SELECT metadata_id FROM metadata_actors "
            f"WHERE actor_id IN ({ph}) GROUP BY metadata_id HAVING COUNT(DISTINCT actor_id) = {len(actor_ids)})"
        )
        params.extend(actor_ids)

    # 与影片库同口径的附加筛选：标签（AND）/ 字幕 / 马赛克 / 年份区间
    # 导演：包含=只要这几位（多选为「或」，与「演员必须同时出现」不同 ——
    # 导演栏是用来收窄/剔除流水线厂的，选两个导演想看的是这两人的片子合集）；
    # 排除=这几位导演的片子整片剔掉，正好用来干掉「n女n男 + 某导演」的固定搭配。
    if director_ids:
        ph = ",".join("?" * len(director_ids))
        where.append(
            "m.id IN (SELECT metadata_id FROM metadata_directors "
            f"WHERE director_id IN ({ph}))")
        params.extend(director_ids)
    if skip_dirs:
        ph = ",".join("?" * len(skip_dirs))
        where.append(
            "m.id NOT IN (SELECT metadata_id FROM metadata_directors "
            f"WHERE director_id IN ({ph}))")
        params.extend(skip_dirs)
    tag_ids = _ids(query, "tag_id")
    if tag_ids:
        ph = ",".join("?" * len(tag_ids))
        where.append(
            "m.id IN (SELECT metadata_id FROM metadata_tags "
            f"WHERE tag_id IN ({ph}) GROUP BY metadata_id HAVING COUNT(DISTINCT tag_id) = {len(tag_ids)})"
        )
        params.extend(tag_ids)
    if _one(query, "has_subtitle") in ("true", "1"):
        where.append(
            "EXISTS (SELECT 1 FROM media_files f2 WHERE f2.metadata_id = m.id "
            "AND (f2.has_subtitle_in_name = 1 OR f2.has_external_subtitle = 1))"
        )
    mosaic = _one(query, "mosaic")
    if mosaic in ("uncensored", "cracked", "leaked"):
        # 库里存的是大写 CRACKED / LEAKED / UNCENSORED，直接比小写永远为空
        where.append(
            "EXISTS (SELECT 1 FROM media_files f3 WHERE f3.metadata_id = m.id "
            "AND UPPER(f3.mosaic) = UPPER(?))")
        params.append(mosaic)
    year_from = _one(query, "year_from")
    year_to = _one(query, "year_to")
    if year_from.isdigit() or year_to.isdigit():
        lo = int(year_from) if year_from.isdigit() else 0
        hi = int(year_to) if year_to.isdigit() else 9999
        if lo > hi:
            lo, hi = hi, lo
        where.append("CAST(substr(m.release, 1, 4) AS INTEGER) BETWEEN ? AND ?")
        params.extend([lo, hi])

    # ── 与影片库对齐的其余筛选（2026-11-17）────────────────────────────────
    # 用户原话：「我们不是有共演筛选吗？把这个功能扩展成全功能筛选不就好了」。
    # 共演筛选（cast_find）本来就支持 演员同时出现（AND）/ 人数 / 导演 / 标签 id / 字幕 /
    # 马赛克 / 年份 / 关键词 / 单库，缺的只是 browse 那几项。这里一并补齐，
    # **参数名与 browse 完全一致**，客户端以后可以用同一套面板打两个端点。
    libs_raw = _one(query, "libs") or ""
    lib_ids: list[int] = []
    for part in libs_raw.split(","):
        part = part.strip()
        if part.isdigit():
            lib_ids.append(int(part))
    # 多库语义与 browse 一致：**同时出现在每个所选库**（AND），不是「任一」
    for lid in lib_ids:
        where.append("EXISTS (SELECT 1 FROM media_files f4 "
                     "WHERE f4.metadata_id = m.id AND f4.library_id = ?)")
        params.append(lid)

    ctype = (_one(query, "ctype") or "").upper()
    if ctype:
        vals = [v for v in ctype.split(",") if v]
        if vals:
            marks = ",".join("?" * len(vals))
            where.append(f"UPPER(m.content_type) IN ({marks})")
            params.extend(vals)

    multi = _one(query, "multi")
    if multi == "1":
        where.append("(SELECT COUNT(*) FROM media_files x WHERE x.metadata_id = m.id) >= 2")
    elif multi == "0":
        where.append("(SELECT COUNT(*) FROM media_files x WHERE x.metadata_id = m.id) = 1")

    min_score = _one(query, "min_score")
    if min_score:
        try:
            where.append("CAST(json_extract(m.scores, '$.javdb') AS REAL) >= ?")
            params.append(float(min_score))
        except ValueError:
            pass

    # 按分类名字筛（系列 / 制片商 / 标签）：自建分类没有 id，只能按名字。
    # 这里不处理「覆盖层改到该名字下」的那部分（browse 里走 `override_ids_for`），
    # 共演筛选先按库里原本归属算 —— 差异记在 TODO-ADVANCED-FILTER.md。
    #
    # ★ 2026-11-17：三个维度改成**互相独立、同时生效（AND）**。
    # 之前只有一个 `facet_kind` + `facet_name`，选了标签就没法再选系列 ——
    # 用户原话「标签、系列、制片商应该是与的关系」。现在各有自己的参数：
    #   tag_id=1,2（多值，AND）  series_name=<名字>   studio_name=<名字>
    # `facet_kind/facet_name` 保留给老客户端，语义不变。
    series_name = _one(query, "series_name")
    if series_name:
        where.append("m.series = ?")
        params.append(series_name)
    studio_name = _one(query, "studio_name")
    if studio_name:
        where.append("m.studio = ?")
        params.append(studio_name)

    facet_kind = (_one(query, "facet_kind") or "").lower()
    facet_name = _one(query, "facet_name")
    if facet_name and facet_kind in ("series", "studio", "tag"):
        if facet_kind in ("series", "studio"):
            where.append("m.%s = ?" % facet_kind)
            params.append(facet_name)
        else:
            where.append("m.id IN (SELECT mt.metadata_id FROM metadata_tags mt "
                         "JOIN tags t ON t.id = mt.tag_id WHERE t.name = ?)")
            params.append(facet_name)

    # 清单内关键词（2.4.6.26 起）：番号 / 标题。
    # 演员作品页以前只能一路往下翻，找「TA 演的 IPZZ-436」得靠记番号前缀。
    # amane_rel 做归一化（全角、大小写、少个连字符都能命中），老核心没有这个
    # 标量函数时退回 LIKE —— 别为了搜索把整个列表打成 500。
    kw = (_one(query, "search") or _one(query, "q") or "").strip()[:40]
    if kw:
        if _has_rel():
            where.append("(amane_rel(m.number, ?) IS NOT NULL "
                         "OR amane_rel(m.title, ?) IS NOT NULL)")
            params.extend([kw, kw])
        else:
            like = f"%{kw}%"
            where.append("(m.number LIKE ? OR m.title LIKE ?)")
            params.extend([like, like])

    # HAVING 里不能用 SELECT 别名：COUNT 查询的投影里没有这些别名，SQLite 会直接报
    # "no such column"，所以条件写完整聚合表达式。
    female_sum = "SUM(CASE WHEN LOWER(a.gender) = 'female' THEN 1 ELSE 0 END)"
    male_sum = "SUM(CASE WHEN LOWER(a.gender) = 'male' THEN 1 ELSE 0 END)"
    having = [f"{female_sum} BETWEEN ? AND ?", f"{male_sum} BETWEEN ? AND ?",
              "COUNT(ma.actor_id) BETWEEN ? AND ?"]
    extra = [fmin, fmax, mmin, mmax, cmin, cmax]
    if female_n:
        having.append(f"{female_sum} IN ({','.join('?' * len(female_n))})")
        extra.extend(female_n)
    if male_n:
        having.append(f"{male_sum} IN ({','.join('?' * len(male_n))})")
        extra.extend(male_n)

    # 本地筛选（我的评分 / 收藏夹）：直接复用核心 browse_where 钩子的 clauses。
    # 那些条件的锚点就是 `m.id`，而这里的 SQL 也把 metadata 别名成 m，所以能原样拼进去；
    # 放在 body 之前追加，WHERE 才对 total 与分页查询同时生效。
    for fn in getattr(A, "hooks", {}).get("browse_where", []):
        try:
            out = fn(query) or {}
        except Exception as exc:  # noqa: BLE001
            A.log(f"ERROR 扩展 hook browse_where: {exc}")
            continue
        for clause in out.get("clauses", []):
            if isinstance(clause, (tuple, list)) and len(clause) == 2:
                where.append(str(clause[0]))
                params.extend(clause[1])

    body = (
        "FROM metadata m "
        "JOIN metadata_actors ma ON ma.metadata_id = m.id "
        "JOIN actors a ON a.id = ma.actor_id "
        "WHERE " + " AND ".join(where) + " "
        "GROUP BY m.id "
        "HAVING " + " AND ".join(having)
    )
    return {
        "where": where,
        "params": params,
        "having": having,
        "extra": extra,
        "body": body,
        "echo": {
            "female_min": fmin, "female_max": fmax,
            "male_min": mmin, "male_max": mmax,
            "cast_min": cmin, "cast_max": cmax,
            "female_n": female_n, "male_n": male_n,
            "director_id": director_ids, "exclude_director_id": skip_dirs,
            "library_id": lib,
        },
    }


def cast_find(handler, query, *_):
    """GET /api/user/cast/find —— 按演员阵容找片（共演 / 女演员人数）。

    上游 /api/metadata 只能按 actor_id 做 AND 过滤，答不了「这部片有 N 个女演员」
    这类问题，所以这里直接对 amane 只读库做一次聚合查询：

      * `actor_id=1&actor_id=2`  这些演员必须同时出现（具体 N 男 N 女共演）
      * `female_min/female_max`  女演员人数区间
      * `male_min/male_max`      男演员人数区间
      * `female_n=1,2` / `male_n=0,1` 人数离散集合（客户端「1女 2女 3女 4女」
        方形多选就是它：勾了几个就是「这几个数量里的任意一个」，不是区间）
      * `cast_min/cast_max`      总人数区间
      * `director_id=…` / `exclude_director_id=…` 按导演收窄 / 排除
        （「n女n男 + 某导演」的组合可以从结果里整片剔掉）

    筛选条件全部来自 _cast_filter()，与抽卡墙的 `scope=cast` 共用同一份 SQL。
    只返回有文件的条目，默认按发行日期倒序。
    """
    f = _cast_filter(query)
    params: list = f["params"]
    extra: list = f["extra"]
    body: str = f["body"]

    sort_by = _one(query, "sort_by", "release")
    # 我的评分：核心 SORTS 里没有这一档，由 ratings 扩展的求值钩子给出分档 CASE
    myrating_expr = ""
    if sort_by == "myrating":
        got = A.call_hook("browse_sort", "myrating")
        if isinstance(got, dict) and got.get("expr"):
            myrating_expr = str(got["expr"])
    if sort_by not in CAST_SORT and not myrating_expr:
        sort_by = "release"
    order = "ASC" if _one(query, "order", "desc") == "asc" else "DESC"
    order_sql = (f"{myrating_expr} {order}" if myrating_expr
                 else f"{CAST_SORT[sort_by]} {order}")
    offset = _int(_one(query, "offset", "0"), 0, 0, 100000)
    limit = _int(_one(query, "limit", "30"), 30, 1, 100)

    agg = (
        "SUM(CASE WHEN LOWER(a.gender) = 'female' THEN 1 ELSE 0 END) AS female_count, "
        "SUM(CASE WHEN LOWER(a.gender) = 'male' THEN 1 ELSE 0 END) AS male_count, "
        "COUNT(ma.actor_id) AS cast_total"
    )

    try:
        with A.amane_db() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM (SELECT m.id " + body + ")", params + extra
            ).fetchone()[0]
            rows = conn.execute(
                "SELECT m.id, m.number, m.title, m.release, m.runtime, m.content_type, "
                "m.poster_urls, m.thumb_urls, m.scores, " + agg + " " + body +
                f" ORDER BY {order_sql}, m.id DESC LIMIT ? OFFSET ?",
                params + extra + [limit, offset],
            ).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR cast_find 查询失败: {exc}")
        return handler._error(500, f"共演查询失败: {exc}")

    mids = [r["id"] for r in rows]
    marks_map = _marks_of(mids)
    cast_map = _cast_rows(mids)
    avatars = _avatars_for(sorted({c["id"] for lst in cast_map.values() for c in lst}))
    dir_map = _director_names(mids)

    items = []
    for r in rows:
        cast = cast_map.get(r["id"], [])
        for c in cast:
            c["avatar"] = avatars.get(c["id"], "")
        try:
            score = float((A.json.loads(r["scores"]) if isinstance(r["scores"], str) else {}).get("javdb") or 0)
        except (TypeError, ValueError):
            score = 0.0
        items.append({
            "id": r["id"],
            "number": _text(r["number"]),
            "title": _text(r["title"]),
            "release": _text(r["release"]),
            "runtime": _num(r["runtime"]),
            "content_type": _text(r["content_type"]),
            "score": round(score, 2),
            "poster": _poster_of(r),
            "marks": marks_map.get(r["id"], []),
            "female_count": _num(r["female_count"]),
            "male_count": _num(r["male_count"]),
            "cast_total": _num(r["cast_total"]),
            "cast": cast[:8],
            "directors": dir_map.get(r["id"], [])[:3],
        })
    # ratings / collections 扩展在这里补 my_rating / collection_ids：
    # 海报角标要显示「我的评价」，这两项不走核心 attach_marks，得手动问一次。
    try:
        A.call("marks_extra", items)
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN cast_find marks_extra: {exc}")

    handler._json({
        "items": items,
        "total": _num(total),
        "offset": offset,
        "limit": limit,
        **f["echo"],
    })


def stills_where(scope: str, query: dict):
    """求值钩子（stills 扩展调）：`scope=cast` 的「metadata m」过滤片段。

    返回 None = 不归我管，stills 会继续问下一个扩展、都没有就回 400。
    抽卡墙因此能按**同一套共演筛选条件**抽片，而不是退回全库。
    """
    if scope != "cast":
        return None
    f = _cast_filter(query)
    return {
        "where": "m.id IN (SELECT m.id " + f["body"] + ")",
        "args": list(f["params"]) + list(f["extra"]),
        "note": f["echo"],
    }


def actors_stills(handler, query, actor_id, *_):
    """GET /api/user/actors/{id}/stills —— 该演员作品的随机剧照墙。

    两条硬要求（用户实测反馈）：
      1. **首帧就要摆对**：以前不下发比例，客户端只能先按 3:2 铺、图片加载完再重排，
         看到的就是「先方块罗列、再变成瀑布流」。现在每条带 `ratio`（核心的
         img_dims 缓存，命中零网络；没量过只取图片头 128KB）。
      2. **「再抽一次」要快**：一次多给（limit 的 3 倍，上限 36），客户端自己轮换池子，
         换一批不再等网络。

    随机口径不变：先随机挑若干部片，再在每部片内部随机挑一张，避免一屏全是同一部。
    """
    aid = _int(actor_id, 0, 1, 10 ** 9)
    limit = _int(_one(query, "limit", "12"), 12, 1, 36)
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT m.id, m.number, m.extrafanart_urls FROM metadata m "
                "WHERE m.id IN (SELECT metadata_id FROM metadata_actors WHERE actor_id = ?) "
                "AND EXISTS (SELECT 1 FROM media_files f WHERE f.metadata_id = m.id) "
                "AND m.extrafanart_urls IS NOT NULL "
                "AND m.extrafanart_urls NOT IN ('', '[]', '{}') "
                "ORDER BY RANDOM() LIMIT ?",
                (aid, max(limit * 3, 24)),
            ).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 取剧照失败: {exc}")
        return handler._error(500, f"剧照查询失败: {exc}")

    # 每部片一组候选 URL（打乱），按「轮转」方式各取一张，保证一屏里片名分散
    lanes: list[tuple[dict, list[str]]] = []
    for r in rows:
        raw = r["extrafanart_urls"]
        try:
            extra = A.json.loads(raw) if isinstance(raw, str) else {}
        except (TypeError, ValueError):
            extra = {}
        urls: list[str] = []
        if isinstance(extra, dict):
            for group in extra.values():
                urls.extend([u for u in (group or []) if isinstance(u, str) and u.startswith("http")])
        elif isinstance(extra, list):
            urls = [u for u in extra if isinstance(u, str) and u.startswith("http")]
        urls = list(dict.fromkeys(urls))
        if not urls:
            continue
        random.shuffle(urls)
        lanes.append(({"id": _num(r["id"]), "number": _text(r["number"])}, urls))

    items: list = []
    used: set[str] = set()

    deadline = time.time() + 2.0   # 全局预算：别每轮各算一次，否则 4 轮能拖到 6 秒

    def measure(pairs: list[tuple[dict, str]], cap: int) -> None:
        """并行量尺寸并把合格的收进 items。

        只量「还需要的那几张」：以前每轮都把整池（90 部）全量一遍，limit=1 也要
        量 90 张 → 3.7 秒。现在按需取，全程共用 2 秒预算，超时先返回已有的，
        剩下交给后台预热，下次直接命中缓存。
        """
        if not pairs:
            return
        chunk = 20
        for start in range(0, len(pairs), chunk):
            if len(items) >= cap or time.time() > deadline:
                break
            part = pairs[start:start + chunk]
            with ThreadPoolExecutor(max_workers=16) as pool:
                sizes = list(pool.map(lambda pair: A.image_dims(pair[1]), part))
            for (row, url), size in zip(part, sizes):
                if len(items) >= cap or not size:
                    continue
                if url in used:
                    continue
                proxied = A.public_image(url)
                if not proxied:
                    continue
                used.add(url)
                w, h = size
                items.append({
                    "id": row["id"],
                    "number": row["number"],
                    "url": proxied,
                    "ratio": round(w / h, 3),
                })

    # 第一轮：每部片各取第一张，按需（limit + 余量）量
    for round_no in range(4):
        if len(items) >= limit:
            break
        pairs: list[tuple[dict, str]] = []
        for row, urls in lanes:
            if len(urls) <= round_no:
                continue
            pairs.append((row, urls[round_no]))
        need = limit - len(items)
        measure(pairs[:max(need + 4, 8)], limit)

    # 没量到比例的先照样返回（客户端会自己量），后台补进 img_dims，下一批就准了
    leftover: list[str] = []
    for _row, urls in lanes:
        for url in urls:
            if url not in used:
                leftover.append(url)
                break
    if leftover and len(items) < limit:
        def warm() -> None:
            for url in leftover[:40]:
                try:
                    A.image_dims(url)
                except Exception:  # noqa: BLE001
                    pass

        try:
            threading.Thread(target=warm, daemon=True, name="still-warm").start()
        except RuntimeError:
            pass

    handler._json({"items": items, "actor_id": aid})


# --------------------------------------------------------------------- 写真库

GALLERY_DDL = (
    "CREATE TABLE IF NOT EXISTS actor_gallery ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " actor_id INTEGER NOT NULL,"
    " url TEXT NOT NULL,"
    " created_at TEXT NOT NULL,"
    " UNIQUE(actor_id, url));"
)

# ---- 演员收藏 --------------------------------------------------------------- #
# 上游 actors 表**没有** is_favorite 列（标签 / 系列 / 导演有），所以演员收藏
# 只能落在旁挂 user.db，不写上游、不影响刮削。收藏顺序按时间倒序，
# 「最近收藏的演员」排在前面 —— 与影片收藏的时间序一致。
FAV_DDL = (
    "CREATE TABLE IF NOT EXISTS actor_favorites ("
    " actor_id INTEGER PRIMARY KEY,"
    " created_at TEXT NOT NULL);"
)


def _fav_ids() -> list[int]:
    """收藏的演员 id，最近收藏在前。"""
    try:
        with A.user_db() as conn:
            return [int(r["actor_id"]) for r in conn.execute(
                "SELECT actor_id FROM actor_favorites ORDER BY created_at DESC")]
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors 取收藏失败: {exc}")
        return []


def _fav_set() -> set:
    return set(_fav_ids())


def _actor_posters(ids: list, per: int = 12) -> dict:
    """每位演员最近几部作品的海报（带影片 id）——收藏页横版行里点海报直接进影片。

    一次窗口函数取完，不做 N 次查询；只算「有媒体文件」的片子，避免海报指向空条目。
    库里 poster_urls/thumb_urls 是 JSON 字符串，_poster() 只吃列表，所以先解析。
    """
    out: dict = {}
    if not ids:
        return out
    ph = ",".join("?" * len(ids))
    sql = (
        "SELECT actor_id, mid, poster_urls, thumb_urls FROM ("
        " SELECT ma.actor_id AS actor_id, m.id AS mid, m.poster_urls, m.thumb_urls,"
        "  ROW_NUMBER() OVER (PARTITION BY ma.actor_id"
        "   ORDER BY m.release DESC, m.id DESC) AS rn"
        " FROM metadata_actors ma JOIN metadata m ON m.id = ma.metadata_id"
        f" WHERE ma.actor_id IN ({ph})"
        "  AND EXISTS (SELECT 1 FROM media_files f WHERE f.metadata_id = m.id)"
        ") WHERE rn <= ?"
    )
    try:
        with A.amane_db() as conn:
            rows = conn.execute(sql, (*ids, per)).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors 取收藏海报失败: {exc}")
        return out
    for r in rows:
        d = dict(r)
        for key in ("poster_urls", "thumb_urls"):
            raw = d.get(key)
            if isinstance(raw, str):
                try:
                    d[key] = A.json.loads(raw)
                except (TypeError, ValueError):
                    d[key] = []
        p = _poster(d)
        if not p:
            continue
        out.setdefault(int(d["actor_id"]), []).append(
            {"id": int(d["mid"]), "url": p})
    return out


def _favorite_actors(handler, params: dict) -> None:
    """只看收藏：上游不支持这个筛选，直接按 user.db 的顺序查只读库。

    不走 `/api/actors` 有两个原因：上游没有收藏列；按 id 逐个回源会是 N 次请求。
    这里一次 IN 查询就够，分页在本地按收藏顺序切。
    """
    ids = _fav_ids()
    total = len(ids)
    start = params["offset"]
    page = ids[start:start + params["limit"]]
    items: list = []
    if not page:
        handler._json({"items": [], "total": total, "offset": start,
                       "limit": params["limit"]})
        return
    ph = ",".join("?" * len(page))
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT a.id, a.name, a.gender, a.birthday, a.birthplace, a.height, "
                "a.bust, a.waist, a.hip, a.cup, a.image_urls, "
                "(SELECT COUNT(*) FROM metadata_actors ma "
                " JOIN media_files f ON f.metadata_id = ma.metadata_id "
                " WHERE ma.actor_id = a.id) AS cnt "
                f"FROM actors a WHERE a.id IN ({ph})", page).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 收藏列表: {exc}")
        return handler._error(500, f"读取演员收藏失败: {exc}")
    by_id: dict = {}
    for r in rows:
        d = dict(r)
        d["count"] = d.pop("cnt", 0)
        # image_urls 在库里是 JSON 字符串，_card()/_images() 只吃列表
        raw = d.get("image_urls")
        if isinstance(raw, str):
            try:
                d["image_urls"] = A.json.loads(raw)
            except (TypeError, ValueError):
                d["image_urls"] = []
        by_id[int(d["id"])] = d
    for aid in page:               # 保持「最近收藏在前」，不被 IN 查询的顺序打乱
        d = by_id.get(aid)
        if d is None:              # 演员被上游删了：跳过，不占位
            continue
        card = _card(d)
        card["isFavorite"] = True
        items.append(card)
    posters = _actor_posters([int(it["id"]) for it in items])
    for it in items:
        it["posters"] = posters.get(int(it["id"]), [])
    handler._json({"items": items, "total": total, "offset": start,
                   "limit": params["limit"]})


def actor_favorite(handler, query, actor_id, *_):
    """POST /api/user/actors/{id}/favorite —— 收藏 / 取消收藏演员。

    body: {favorite: true|false}；与影片收藏、分类收藏都是独立的数据。
    """
    aid = _int(actor_id, 0, 1, 10 ** 9)
    body = handler._body() or {}
    raw = body.get("favorite")
    if isinstance(raw, bool):
        want = raw
    elif isinstance(raw, (int, float)):
        want = bool(raw)
    else:
        want = str(raw).strip().lower() in ("1", "true", "yes", "on")
    try:
        with A.user_db() as conn:
            if want:
                conn.execute(
                    "INSERT INTO actor_favorites(actor_id, created_at) VALUES(?, ?) "
                    "ON CONFLICT(actor_id) DO NOTHING", (aid, A.now_iso()))
            else:
                conn.execute("DELETE FROM actor_favorites WHERE actor_id = ?", (aid,))
            total = int(conn.execute(
                "SELECT COUNT(*) AS c FROM actor_favorites").fetchone()["c"])
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 收藏 {aid}: {exc}")
        return handler._error(500, f"保存失败: {exc}")
    handler._json({"ok": True, "id": aid, "favorite": want, "total": total})



def gallery_of(actor_id: int) -> list[str]:
    """用户自己补的写真（存在旁挂 user.db，不动 amane 的上游数据）。"""
    try:
        with A.user_db() as conn:
            rows = conn.execute(
                "SELECT url FROM actor_gallery WHERE actor_id = ? ORDER BY id DESC",
                (actor_id,)).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors 读写真库失败: {exc}")
        return []
    out: list[str] = []
    for r in rows:
        url = r["url"] if not isinstance(r, tuple) else r[0]
        # 上传入库的图存在旁挂服务自己的 /api/user/photo/ 下，已经是可直接访问的
        # 相对地址，不能再过 public_image（那是给外链转 /img?b= 用的）。
        if url.startswith("/api/user/photo/"):
            out.append(url)
            continue
        proxied = A.public_image(url)
        if proxied:
            out.append(proxied)
    return out


def gallery_list(handler, query, actor_id, *_):
    """GET /api/user/actors/{id}/gallery —— 只回自定义写真（上游头像另算）。"""
    aid = _int(actor_id, 0, 1, 10 ** 9)
    handler._json({"actor_id": aid, "items": gallery_of(aid)})


def gallery_add(handler, query, actor_id, *_):
    """POST /api/user/actors/{id}/gallery —— 粘一个图片 URL 就收进写真库。"""
    aid = _int(actor_id, 0, 1, 10 ** 9)
    body = handler._body()
    url = str(body.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return handler._error(400, "只接受 http(s) 图片地址")
    if not A.public_image(url):
        return handler._error(400, "这个域名不在图片白名单里，客户端加载不了")
    try:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO actor_gallery(actor_id, url, created_at) VALUES(?,?,?) "
                "ON CONFLICT(actor_id, url) DO NOTHING",
                (aid, url, A.now_iso()))
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 写写真库失败: {exc}")
        return handler._error(500, f"保存失败: {exc}")
    handler._json({"ok": True, "items": gallery_of(aid)})


def gallery_remove(handler, query, actor_id, *_):
    """DELETE /api/user/actors/{id}/gallery?url=... —— 只删自定义条目。"""
    aid = _int(actor_id, 0, 1, 10 ** 9)
    url = _one(query, "url").strip()
    if not url:
        return handler._error(400, "缺少 url")
    with A.user_db() as conn:
        conn.execute("DELETE FROM actor_gallery WHERE actor_id = ? AND url = ?", (aid, url))
    handler._json({"ok": True, "items": gallery_of(aid)})


def gallery_upload(handler, query, actor_id, *_):
    """POST /api/user/actors/{id}/gallery/upload —— 手机相册里的图直接入库。

    body: {"data": "<base64（可带 data:image/...;base64, 前缀）>", "ext": "jpg"}
    图片落到 DATA_DIR/photos/<sha1>.<ext>，由核心的 /api/user/photo/<name> 提供访问，
    不经过图片白名单（本来就是自家文件）。
    """
    aid = _int(actor_id, 0, 1, 10 ** 9)
    body = handler._body()
    raw = str(body.get("data") or "")
    if raw.startswith("data:"):
        comma = raw.find(",")
        raw = raw[comma + 1:] if comma > 0 else raw
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception:  # noqa: BLE001
        return handler._error(400, "图片数据无法解析")
    if not blob:
        return handler._error(400, "空图片")
    if len(blob) > 12 * 1024 * 1024:
        return handler._error(413, "图片太大（上限 12MB）")

    ext = str(body.get("ext") or "").lower().lstrip(".")
    if ext in ("jpeg",):
        ext = "jpg"
    if ext not in ("jpg", "png", "webp", "gif"):
        # 用文件头猜
        if blob[:3] == b"\xff\xd8\xff":
            ext = "jpg"
        elif blob[:8] == b"\x89PNG\r\n\x1a\n":
            ext = "png"
        elif blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
            ext = "webp"
        elif blob[:3] == b"GIF":
            ext = "gif"
        else:
            return handler._error(400, "只支持 jpg / png / webp / gif")

    digest = hashlib.sha1(blob).hexdigest()
    name = f"{digest}.{ext}"
    try:
        A.save_photo(name, blob)
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 写真保存失败: {exc}")
        return handler._error(500, f"保存失败: {exc}")

    url = f"/api/user/photo/{name}"
    try:
        with A.user_db() as conn:
            conn.execute(
                "INSERT INTO actor_gallery(actor_id, url, created_at) VALUES(?,?,?) "
                "ON CONFLICT(actor_id, url) DO NOTHING",
                (aid, url, A.now_iso()))
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 写真入库失败: {exc}")
        return handler._error(500, f"入库失败: {exc}")
    handler._json({"ok": True, "url": url, "items": gallery_of(aid)})


# --------------------------------------------------------------------- 写真来源

# gfriends 是社区维护的演员头像/写真库（GitHub: gfriends/gfriends），
# 同一个人在不同厂牌目录下常有 -1 / -2 这类多张变体，正好当写真素材。
GF_INDEX_URL = "https://cdn.jsdelivr.net/gh/gfriends/gfriends@master/Filetree.json"
GF_CDN = "https://cdn.jsdelivr.net/gh/gfriends/gfriends@master/Content"
GF_TTL = 24 * 3600
_GF = {"at": 0.0, "by_name": {}, "by_compact": {}, "refreshing": False}


def _gf_cache_path() -> str:
    base = os.path.dirname(getattr(A, "photo_dir", "/data/photos"))
    return os.path.join(base, "gfriends-index.json")


def _parse_gf_raw(raw: str) -> tuple[dict, dict]:
    data = json.loads(raw)
    by_name: dict = {}
    by_compact: dict = {}
    for company, files in (data.get("Content") or {}).items():
        if not isinstance(files, dict):
            continue
        for key, real in files.items():
            if not isinstance(real, str):
                continue
            stem = os.path.splitext(str(key))[0]
            name = stem
            tail = stem.rsplit("-", 1)
            if len(tail) == 2 and tail[1].isdigit():
                name = tail[0]
            url = f"{GF_CDN}/{urllib.parse.quote(company)}/{urllib.parse.quote(real.split('?')[0])}"
            by_name.setdefault(name, []).append(url)
            ck = name.replace(" ", "")
            if ck != name:
                by_compact.setdefault(ck, []).append(url)
            else:
                by_compact.setdefault(ck, []).append(url)
    return by_name, by_compact


def _refresh_gf_disk_bg(path: str) -> None:
    try:
        req = urllib.request.Request(GF_INDEX_URL, headers={"User-Agent": "amane-user"})
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(raw)
        by_name, by_compact = _parse_gf_raw(raw)
        _GF["by_name"] = by_name
        _GF["by_compact"] = by_compact
        _GF["at"] = time.time()
        A.log(f"actors gfriends 索引后台刷新完成：{len(by_name)} 位演员")
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors gfriends 索引后台刷新失败: {exc}")
    finally:
        _GF["refreshing"] = False


def _gf_index(blocking: bool = True) -> dict:
    """索引（约 6MB JSON）→ {演员名: [候选路径]}，进程内 + 磁盘双层缓存 + O(1) 紧缩名索引；
    演员详情页传 blocking=False 时优先读盘秒出、过期走后台静默刷新，绝不卡 45s！
    """
    if _GF["by_name"] and time.time() - _GF["at"] < GF_TTL:
        return _GF["by_name"]

    path = _gf_cache_path()
    raw = ""
    stale_disk = False
    try:
        if os.path.isfile(path):
            stale_disk = (time.time() - os.path.getmtime(path)) >= GF_TTL
            with open(path, encoding="utf-8") as fh:
                raw = fh.read()
    except OSError:
        raw = ""

    if raw:
        try:
            by_name, by_compact = _parse_gf_raw(raw)
            _GF["by_name"] = by_name
            _GF["by_compact"] = by_compact
            _GF["at"] = time.time() - (GF_TTL - 120 if stale_disk else 0)
            if stale_disk and not _GF["refreshing"]:
                import threading
                _GF["refreshing"] = True
                threading.Thread(target=_refresh_gf_disk_bg, args=(path,), daemon=True, name="gf-idx-bg").start()
            return by_name
        except ValueError:
            raw = ""

    if not blocking:
        if not _GF["refreshing"]:
            import threading
            _GF["refreshing"] = True
            threading.Thread(target=_refresh_gf_disk_bg, args=(path,), daemon=True, name="gf-idx-bg").start()
        return _GF["by_name"]

    try:
        req = urllib.request.Request(GF_INDEX_URL, headers={"User-Agent": "amane-user"})
        with urllib.request.urlopen(req, timeout=45) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(raw)
        by_name, by_compact = _parse_gf_raw(raw)
        _GF["by_name"] = by_name
        _GF["by_compact"] = by_compact
        _GF["at"] = time.time()
        A.log(f"actors gfriends 索引就绪：{len(by_name)} 位演员")
        return by_name
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors gfriends 索引拉取失败: {exc}")
        return _GF["by_name"]


def _download(url: str, limit: int = 8 * 1024 * 1024) -> tuple[bytes, str] | None:
    try:
        fetch_url = url
        ua = "amane-user"
        if "wikimedia.org" in url or "wikipedia.org" in url:
            ua = "AmaneMediaLibrary/3.0 (https://github.com/amane-harmony; personal-library)"
            if "/Special:FilePath/" in fetch_url and "width=" not in fetch_url:
                sep = "&" if "?" in fetch_url else "?"
                fetch_url = f"{fetch_url}{sep}width=900"
        req = urllib.request.Request(fetch_url, headers={"User-Agent": ua})
        with urllib.request.urlopen(req, timeout=30) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "image" not in ctype:
                return None
            blob = resp.read(limit)
    except Exception:  # noqa: BLE001
        return None
    if not blob:
        return None
    ext = "jpg"
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    elif blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        ext = "webp"
    elif blob[:3] == b"GIF":
        ext = "gif"
    return blob, ext


def gallery_fetch(handler, query, actor_id, *_):
    """POST /api/user/actors/{id}/gallery/fetch —— 按演员名从 gfriends 拉写真。

    body: {"limit": 8}（默认 8，上限 24）
    图会**下载到本地**再入库，这样 CDN 挂了也不影响已入库的写真，
    也不受图片白名单限制（自家文件）。
    """
    aid = _int(actor_id, 0, 1, 10 ** 9)
    body = handler._body()
    limit = _int(str(body.get("limit") or "8"), 8, 1, 24)

    name = ""
    aliases: list[str] = []
    raw_img_urls: list[str] = []
    try:
        with A.amane_db() as conn:
            row = conn.execute("SELECT name, image_urls FROM actors WHERE id = ?", (aid,)).fetchone()
            if row is not None:
                name = (row["name"] if not isinstance(row, tuple) else row[0]) or ""
                iu = row["image_urls"] if not isinstance(row, tuple) else row[1]
                if iu:
                    try:
                        parsed = json.loads(iu)
                        if isinstance(parsed, list):
                            raw_img_urls = [str(x).strip() for x in parsed if isinstance(x, str) and x.strip()]
                    except Exception:
                        pass
            for ar in conn.execute("SELECT name FROM actor_aliases WHERE actor_id = ?", (aid,)).fetchall():
                an = (ar["name"] if not isinstance(ar, tuple) else ar[0]) or ""
                if an.strip() and an.strip() != name.strip():
                    aliases.append(an.strip())
    except Exception as exc:  # noqa: BLE001
        A.log(f"ERROR actors 查演员名失败: {exc}")
    if not name:
        return handler._error(404, "演员不存在")

    index = _gf_index()
    candidates: list[str] = []
    seen_c: set[str] = set()
    # 同步查主名 + 全部别名（例如 新ありな 合并后也能拉到 橋本ありな 的 gfriends 写真）
    if index:
        for nm in [name.strip()] + aliases:
            if not nm:
                continue
            hits = list(index.get(nm, []))
            if not hits:
                key = nm.replace(" ", "")
                for k, v in index.items():
                    if k.replace(" ", "") == key:
                        hits = list(v)
                        break
            for u in hits:
                if u not in seen_c:
                    seen_c.add(u)
                    candidates.append(u)
    # 补充演员库里的 Wikimedia 生活照一并下载归档到本地写真库
    for u in raw_img_urls:
        if ("wikimedia.org" in u or "wikipedia.org" in u) and u not in seen_c:
            seen_c.add(u)
            candidates.append(u)
    if not candidates:
        if not index:
            return handler._error(502, "写真索引不可用（拉不到 gfriends 索引）")
        return handler._json({"ok": True, "added": 0, "items": gallery_of(aid),
                              "note": f"gfriends 里没有「{name}」的图"})

    have = set(gallery_of(aid))
    pdir = getattr(A, "photo_dir", os.path.join(os.environ.get("DATA_DIR", "/data"), "photos"))
    have_dhashes: list[int] = []
    for hu in have:
        if hu.startswith("/api/user/photo/"):
            hfn = hu.split("/api/user/photo/", 1)[1].split("?", 1)[0].strip()
            dh0 = _file_dhash(os.path.join(pdir, hfn))
            if dh0:
                have_dhashes.append(dh0)
    added = 0
    for url in candidates:
        if added >= limit:
            break
        got = _download(url)
        if got is None:
            continue
        blob, ext = got
        digest = hashlib.sha1(blob).hexdigest()
        fname = f"{digest}.{ext}"
        rel = f"/api/user/photo/{fname}"
        if rel in have:
            continue
        # 64-bit 感知哈希视觉去重：跳过 gfriends 不同厂牌目录下仅重压缩/缩放的重复写真
        dh = _calc_dhash_bytes(blob)
        if dh and any(_dhash_hamming(dh, prev_dh) <= 8 for prev_dh in have_dhashes):
            continue
        try:
            A.save_photo(fname, blob)
            with A.user_db() as conn:
                conn.execute(
                    "INSERT INTO actor_gallery(actor_id, url, created_at) VALUES(?,?,?) "
                    "ON CONFLICT(actor_id, url) DO NOTHING", (aid, rel, A.now_iso()))
        except Exception as exc:  # noqa: BLE001
            A.log(f"WARN actors 写真入库失败（{url}）: {exc}")
            continue
        have.add(rel)
        if dh:
            have_dhashes.append(dh)
        added += 1

    handler._json({"ok": True, "added": added, "total": len(candidates),
                   "items": gallery_of(aid), "source": "gfriends"})


def actor_series(handler, query, actor_id, *_):
    """GET /api/user/actors/{id}/series —— 这位演员参演过哪些系列。

    系列在 metadata 上是名字列，series 表里才有 id，所以按名字聚合后再回连 id。
    返回按参演片数倒序；同数量的按最近发行排，新片多的系列更值得看。
    """
    aid = _int(actor_id, 0, 0, 10 ** 9)
    limit = _int(_one(query, "limit", "24"), 24, 1, 60)
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT m.series AS name, COUNT(*) n, MAX(m.release) last, MIN(m.id) sample_id "
                "FROM metadata_actors ma JOIN metadata m ON m.id = ma.metadata_id "
                "WHERE ma.actor_id = ? AND m.series IS NOT NULL AND TRIM(m.series) <> '' "
                "GROUP BY m.series ORDER BY n DESC, last DESC LIMIT ?",
                (aid, limit),
            ).fetchall()
            ids = [r["name"] for r in rows]
            id_map = {}
            if ids:
                ph = ",".join("?" * len(ids))
                for r in conn.execute(f"SELECT id, name FROM series WHERE name IN ({ph})", ids):
                    id_map[r["name"]] = int(r["id"])
            sample_ids = [int(r["sample_id"]) for r in rows]
            posters = {}
            if sample_ids:
                ph2 = ",".join("?" * len(sample_ids))
                for r in conn.execute(
                        f"SELECT id, poster_urls, thumb_urls FROM metadata WHERE id IN ({ph2})",
                        sample_ids):
                    posters[int(r["id"])] = _poster_of(r)
    except Exception as exc:  # noqa: BLE001
        return handler._error(500, f"取参演系列失败: {exc}")
    items = []
    for r in rows:
        items.append({
            "id": id_map.get(r["name"], 0),
            "name": r["name"] or "",
            "count": int(r["n"]),
            "poster": posters.get(int(r["sample_id"]), ""),
        })
    handler._json({"items": items})

def actor_co_actors(handler, query, actor_id, *_):
    """GET /api/user/actors/{id}/co-actors —— 和这位演员同片出现过的人 + 共演片数。

    演员作品筛选页的「合作演员」候选原来只有名字，挑人全凭记忆猜「跟谁的片子多」；
    这里给的是**与本人共演**的片数（不是对方的全部作品数），选之前就知道能收到几部，
    也让「共演筛选」这件事在点之前就有个预期。

    没给关键词时按共演片数倒序 —— 那正好是「最常合作的人」，比按名字或总作品数排有用。
    """
    aid = _int(actor_id, 0, 0, 10 ** 9)
    if aid <= 0:
        return handler._error(400, "actor_id 不合法")
    limit = _int(_one(query, "limit", "24"), 24, 1, 60)
    offset = _int(_one(query, "offset", "0"), 0, 0, 100000)
    kw = (_one(query, "search") or "").strip()[:40]
    # 候选分男女（2.4.6.26 起）：挑合作演员时绝大多数时候只想看女演员，
    # 男演员（监督 / 男优）混在几十个人里得翻半天。
    gender = (_one(query, "gender") or "").strip().lower()
    rel_on = bool(kw) and _has_rel()

    where = ["ma.actor_id <> ?"]
    search_args: list = []
    if gender in ("female", "male"):
        # 库里这两个值的大小写不统一（上游某些条是 Male / Female），直接比会全空
        where.append("LOWER(TRIM(a.gender)) = ?")
        search_args.append(gender)
    if kw:
        if rel_on:
            # 姓名与别名同级：中文圈叫的「蕾」是「つぼみ」的别名
            where.append(
                "(amane_rel(a.name, ?) IS NOT NULL OR EXISTS ("
                "SELECT 1 FROM actor_aliases ax WHERE ax.actor_id = a.id "
                "AND amane_rel(ax.name, ?) IS NOT NULL))")
            search_args.extend([kw, kw])
        else:                       # 老核心没有 amane_rel：退回包含匹配，别把搜索打挂
            where.append("a.name LIKE ?")
            search_args.append(f"%{kw}%")
    cond = " AND ".join(where)

    rel_sql = ("COALESCE(amane_rel(a.name, ?), "
               "(SELECT MIN(amane_rel(al.name, ?)) FROM actor_aliases al "
               "WHERE al.actor_id = a.id)) AS rel") if rel_on else "0 AS rel"
    base = (
        "FROM metadata_actors ma "
        "JOIN (SELECT DISTINCT metadata_id FROM metadata_actors WHERE actor_id = ?) mine "
        "ON mine.metadata_id = ma.metadata_id "
        "JOIN actors a ON a.id = ma.actor_id "
        f"WHERE {cond} "
    )
    order = "rel ASC, shared DESC, a.id ASC" if rel_on else "shared DESC, a.id ASC"
    sql = (
        "SELECT a.id AS id, a.name AS name, a.gender AS gender, "
        f"a.image_urls AS image_urls, COUNT(*) AS shared, {rel_sql} "
        f"{base} GROUP BY a.id ORDER BY {order} LIMIT ? OFFSET ?"
    )
    count_sql = "SELECT COUNT(DISTINCT ma.actor_id) " + base
    args: list = ([kw, kw] if rel_on else []) + [aid, aid] + search_args + [limit, offset]
    # COUNT 复用同一个 base：两个 aid 占位（mine 子查询 + ma.actor_id <> ?）
    count_args: list = [aid, aid] + search_args
    try:
        with A.amane_db() as conn:
            rows = conn.execute(sql, args).fetchall()
            total = _num(conn.execute(count_sql, count_args).fetchone()[0])
    except Exception as exc:  # noqa: BLE001
        return handler._error(500, f"取合作演员失败: {exc}")

    items = []
    for r in rows:
        raw = r["image_urls"]
        imgs = raw
        if isinstance(raw, str):
            try:
                imgs = A.json.loads(raw)
            except (TypeError, ValueError):
                imgs = []
        if not isinstance(imgs, list):
            imgs = []
        # 候选只显示一张头像：只代理前两个，别为 24 个人把整串图都转一遍
        avatar = ""
        for u in imgs[:2]:
            if isinstance(u, str):
                p = A.public_image(u)
                if p:
                    avatar = p
                    break
        items.append({
            "id": _num(r["id"]),
            "name": _text(r["name"]),
            "gender": (_text(r["gender"]) or "unknown").strip().lower(),
            "avatar": avatar,
            "shared": _num(r["shared"]),
        })
    handler._json({"items": items, "total": total,
                   "offset": offset, "limit": limit})

ROUTES = [
    ("GET", r"/api/user/actors", actors_list),
    ("GET", r"/api/user/actors/lookup", actors_lookup),
    ("GET", r"/api/user/actors/(\d+)", actors_detail),
    ("POST", r"/api/user/actors/(\d+)/favorite", actor_favorite),
    ("GET", r"/api/user/actors/(\d+)/media", actors_media),
    ("GET", r"/api/user/actors/(\d+)/stills", actors_stills),
    ("GET", r"/api/user/actors/(\d+)/series", actor_series),
    ("GET", r"/api/user/actors/(\d+)/co-actors", actor_co_actors),
    ("GET", r"/api/user/actors/(\d+)/gallery", gallery_list),
    ("POST", r"/api/user/actors/(\d+)/gallery", gallery_add),
    ("POST", r"/api/user/actors/(\d+)/gallery/upload", gallery_upload),
    ("POST", r"/api/user/actors/(\d+)/gallery/fetch", gallery_fetch),
    ("DELETE", r"/api/user/actors/(\d+)/gallery", gallery_remove),
    ("GET", r"/api/user/cast/find", cast_find),
    ("GET", r"/api/user/item/(\d+)/cast", item_cast),
]


# --------------------------------------------------------------------- 搜索联想
# 核心 /api/user/suggest 的 `suggest_entities` 钩子。演员是核心唯一认不出来的
# 实体（metadata.actors 只是一串名字，点不进任何页面），所以按名字命中演员表，
# 交给核心排在影片后面；客户端点它进的是演员作品列表。
SUGGEST_LIMIT = 6


def _suggest_actors(raw: str, limit: int) -> dict:
    """名字命中优先，其次别名命中，再按作品数 —— 排序必须在 SQL 里做，LIMIT 之后再排会漏人。

    amane 认演员靠「actors.name + actor_aliases」两处：中文圈习惯叫的「蕾」是
    「つぼみ」的别名。只按 name 匹配就会出现「演员列表里搜得到、搜索联想里搜不到」
    （演员列表走上游 /api/actors?search=，那边是认别名的）。
    """
    esc = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{esc}%"
    prefix = f"{esc}%"
    sql = (
        "SELECT a.id AS id, a.name AS name, a.gender AS gender, "
        "(SELECT COUNT(*) FROM metadata_actors ma WHERE ma.actor_id = a.id) AS cnt, "
        # 0 名字前缀 · 1 别名完全相同 · 2 名字包含 · 3 别名前缀/包含 · 4 兜底
        # 「蕾」这种完全等于别名的命中必须排在「名字里恰好带这个字」的人前面，
        # 否则搜 蕾 会先给出一堆莲实克蕾儿，真正叫这个名的 つぼみ 排到后面。
        "CASE WHEN a.name LIKE ? ESCAPE '\\' THEN 0 "
        "WHEN EXISTS (SELECT 1 FROM actor_aliases ae WHERE ae.actor_id = a.id "
        "AND ae.name = ? COLLATE NOCASE) THEN 1 "
        "WHEN a.name LIKE ? ESCAPE '\\' THEN 2 "
        "WHEN EXISTS (SELECT 1 FROM actor_aliases ap WHERE ap.actor_id = a.id "
        "AND ap.name LIKE ? ESCAPE '\\') THEN 3 ELSE 4 END AS pre, "
        # 命中的那个别名（按名字命中时留空），卡片上标一句「别名 蕾」才不莫名其妙
        "(SELECT al.name FROM actor_aliases al WHERE al.actor_id = a.id "
        "AND al.name LIKE ? ESCAPE '\\' ORDER BY al.position, al.id LIMIT 1) AS ali "
        "FROM actors a "
        "WHERE a.name LIKE ? ESCAPE '\\' "
        "OR EXISTS (SELECT 1 FROM actor_aliases ax WHERE ax.actor_id = a.id "
        "AND ax.name LIKE ? ESCAPE '\\') "
        "ORDER BY pre ASC, cnt DESC, LENGTH(a.name) ASC, a.id ASC LIMIT ?"
    )
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                sql, (prefix, raw, like, prefix, like, like, like, limit)).fetchall()
            total = _num(conn.execute(
                "SELECT COUNT(*) FROM actors a WHERE a.name LIKE ? ESCAPE '\\' "
                "OR EXISTS (SELECT 1 FROM actor_aliases ax WHERE ax.actor_id = a.id "
                "AND ax.name LIKE ? ESCAPE '\\')", (like, like)).fetchone()[0])
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors 联想失败: {exc}")
        return {"total": 0, "items": []}

    avatars = _avatars_for([_num(r["id"]) for r in rows])
    items = []
    for r in rows:
        aid = _num(r["id"])
        pre = _num(r["pre"])
        items.append({
            "type": "actor",
            "id": aid,
            "name": _text(r["name"]),
            "count": _num(r["cnt"]),
            "gender": (_text(r["gender"]) or "unknown").strip().lower(),
            # 按别名命中的才带出来；名字自己命中时留空，免得「つぼみ 别名 つぼみ」
            "alias": "" if pre == 0 else _text(r["ali"]),
            "image": avatars.get(aid, ""),
            "tier": 1 if pre <= 1 else (2 if pre <= 3 else 3),
        })
    return {"total": total, "items": items}


def suggest_entities(raw: str, kinds: list) -> dict:
    """返回 {kind: {"total": n, "items": [...]}}；没被要求的 kind 不出现。"""
    if "actor" not in (kinds or []):
        return {}
    return {"actor": _suggest_actors(raw, SUGGEST_LIMIT)}


def suggest_kinds() -> dict:
    """告诉核心「我这一摊能联想哪些类型」，核心据此回答 supported。"""
    return {"actors": ["actor"]}


def suggest_films(raw: str, limit: int) -> dict:
    """按**演员别名**回查影片 id，补进影片联想。

    `metadata.actors` 存的是规范名（つぼみ），别名（蕾）只在 `actor_aliases` 里 ——
    所以搜「蕾」按普通影片条件是命中不了的。核心不认演员表，这里按别名把 id 解析出来，
    核心只管「这些 id 也要出现在影片里」。只回 id，海报/标题仍由核心统一取。
    """
    esc = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{esc}%"
    try:
        with A.amane_db() as conn:
            rows = conn.execute(
                "SELECT DISTINCT m.id AS id, m.release AS rel "
                "FROM actor_aliases al "
                "JOIN metadata_actors ma ON ma.actor_id = al.actor_id "
                "JOIN metadata m ON m.id = ma.metadata_id "
                "WHERE al.name LIKE ? ESCAPE '\\' "
                "AND m.id IN (SELECT metadata_id FROM media_files) "
                "ORDER BY m.release DESC, m.id DESC LIMIT ?",
                (like, max(1, min(limit, 12))),
            ).fetchall()
    except Exception as exc:  # noqa: BLE001
        A.log(f"WARN actors 别名回查影片失败: {exc}")
        return {"ids": []}
    return {"ids": [_num(r["id"]) for r in rows if _num(r["id"]) > 0]}


def on_browse_where(query: dict) -> dict:
    """把「指定演员」与「演员人数」接进 `browse`（2026-11-17 · 全功能高级筛选）。

    为什么加在这里：共演筛选（`/api/user/cast/find`）本来就会**同时出现**与人数，
    但它有自己的结果结构（`CastFindItem`），排序/分页也不如 `browse` 全。
    用户要的是「一个面板筛所有东西」，所以把这两个维度做成 `browse_where` 钩子 ——
    `browse` 立刻支持，客户端不用为它换一套列表。

    参数与 `cast/find` 完全一致：
      * `actor_id=1&actor_id=2`  这些演员**必须同时出现**（AND，与共演页同一口径）
      * `female_n=1,2` / `male_n=0,1`  女/男演员人数离散集合
      * `cast_min` / `cast_max`  总人数区间

    返回 clauses 而不是自己查 id 列表：条件写成子查询，`browse` 的 SQL 里
    metadata 别名就是 `m`，拼进去即可；也就不用把几千个 id 塞进 IN (...)。
    """
    out: list = []
    actor_ids = _ids(query, "actor_id")
    if actor_ids:
        ph = ",".join("?" * len(actor_ids))
        out.append((
            "m.id IN (SELECT metadata_id FROM metadata_actors "
            f"WHERE actor_id IN ({ph}) GROUP BY metadata_id "
            f"HAVING COUNT(DISTINCT actor_id) = {len(actor_ids)})",
            actor_ids,
        ))

    female_n = _sizes(query, "female_n")
    male_n = _sizes(query, "male_n")
    cmin = _int(_one(query, "cast_min", "0"), 0, 0, 99)
    cmax = _int(_one(query, "cast_max", "99"), 99, 0, 99)
    if cmin > cmax:
        cmin, cmax = cmax, cmin
    need_count = bool(female_n or male_n or cmin > 0 or cmax < 99)
    if need_count:
        fsum = "SUM(CASE WHEN LOWER(a.gender) = 'female' THEN 1 ELSE 0 END)"
        msum = "SUM(CASE WHEN LOWER(a.gender) = 'male' THEN 1 ELSE 0 END)"
        having: list = []
        args: list = []
        if female_n:
            having.append(f"{fsum} IN ({','.join('?' * len(female_n))})")
            args.extend(female_n)
        if male_n:
            having.append(f"{msum} IN ({','.join('?' * len(male_n))})")
            args.extend(male_n)
        if cmin > 0 or cmax < 99:
            having.append("COUNT(ma.actor_id) BETWEEN ? AND ?")
            args.extend([cmin, cmax])
        out.append((
            "m.id IN (SELECT ma.metadata_id FROM metadata_actors ma "
            "JOIN actors a ON a.id = ma.actor_id "
            f"GROUP BY ma.metadata_id HAVING {' AND '.join(having)})",
            args,
        ))

    if not out:
        return {}
    return {"clauses": out}


def install(api) -> dict:
    global A  # noqa: PLW0603
    A = api
    api.add_ddl(GALLERY_DDL)
    api.add_ddl(FAV_DDL)
    for method, pattern, fn in ROUTES:
        api.route(method, pattern)(fn)
    api.hook("browse_where", on_browse_where)
    api.hook("suggest_entities", suggest_entities)
    api.hook("suggest_kinds", suggest_kinds)
    api.hook("suggest_films", suggest_films)
    # stills 扩展的「求值钩子」：共演筛选结果页要按同一套条件抽剧照，
    # 筛选 SQL 只留 _cast_filter 一份，别在抽卡里再抄一遍。
    api.hook("stills_where", stills_where)
    api.log(f"扩展 actors 已启用（{len(ROUTES)} 个公开端点 + 搜索联想 + 抽卡范围）")
    return {"id": "actors", "enabled": True, "scope": "public"}
