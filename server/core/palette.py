"""Dynamic Ambient Glass 服务端电影级 4 色色卡预提取（OKLCH 感知色彩空间）。

核心设计：
  - 联合采样「封面 + 前 4 张无字剧照」（剧照权重 1.2x），规避封面大面积白底 / 荧光广告字污染；
  - 使用 Pillow `FASTOCTREE` 快速聚类（96×96 下采样，单张 < 3ms），转到 OKLCH 空间挑选高区分度主色与真实第二辅色；
  - 输出紧凑 5 字段色卡（~40 字节）：
      dominant    核心主色（L ∈ [0.54, 0.68]）
      secondary   真实第二辅色（ΔH ≥ 24° 时取真实色，否则柔和偏移 +22°）
      muted_bg    极暗底晕色（L = 0.15，守住深黑底色绝不发灰）
      glow        高通透边缘光色（L = 0.78，喂给客户端 EdgeLight）
      on_dominant 按 WCAG 相对亮度计算的高对比前景字色（#FFFFFF 或 #141210）
  - 缓存落 `user.db` 的 `media_palettes` 表；未预热条目不阻塞 `/api/user/item/{id}`，
    后台 2 线程静默预热，下次秒出。容器未装 Pillow 时优雅降级返回 None。
"""
from __future__ import annotations

import io
import os
import math
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request

from core.config import AMANE_BASE, AMANE_TOKEN
from core.db import amane_db, user_db
from core.image import host_allowed
from core.log import log
from core.upstream import _opener
from core.util import now_iso

try:
    from PIL import Image  # type: ignore[import-not-found]
    HAS_PIL = True
except ImportError:
    Image = None  # type: ignore[assignment]
    HAS_PIL = False

PALETTE_DDL = """
CREATE TABLE IF NOT EXISTS media_palettes (
    metadata_id INTEGER PRIMARY KEY,
    dominant    TEXT NOT NULL,
    secondary   TEXT NOT NULL,
    muted_bg    TEXT NOT NULL,
    glow        TEXT NOT NULL,
    on_dominant TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""

_table_ready = False
_inflight: set[int] = set()
_inflight_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="palette")


def ensure_palette_table() -> None:
    global _table_ready
    if _table_ready:
        return
    try:
        with user_db() as conn:
            conn.executescript(PALETTE_DDL)
        _table_ready = True
    except sqlite3.Error as exc:
        log(f"WARN media_palettes DDL: {exc}")


# ------------------------------------------------------------------ OKLCH 色彩数学

def _srgb_to_lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _lin_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def rgb_to_oklch(r: int, g: int, b: int) -> tuple[float, float, float]:
    lr, lg, lb = _srgb_to_lin(r / 255.0), _srgb_to_lin(g / 255.0), _srgb_to_lin(b / 255.0)
    l_ = 0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb
    m_ = 0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb
    s_ = 0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb
    l3 = math.copysign(abs(l_) ** (1.0 / 3.0), l_)
    m3 = math.copysign(abs(m_) ** (1.0 / 3.0), m_)
    s3 = math.copysign(abs(s_) ** (1.0 / 3.0), s_)
    L = 0.2104542553 * l3 + 0.7936177850 * m3 - 0.0040720468 * s3
    a = 1.9779984951 * l3 - 2.4285922050 * m3 + 0.4505937099 * s3
    b_ = 0.0259040371 * l3 + 0.7827717662 * m3 - 0.8086757660 * s3
    C = math.hypot(a, b_)
    H = (math.degrees(math.atan2(b_, a)) + 360.0) % 360.0
    return L, C, H


def oklch_to_hex(L: float, C: float, H: float) -> str:
    rad = math.radians(H % 360.0)
    a = C * math.cos(rad)
    b_ = C * math.sin(rad)
    l3 = L + 0.3963377774 * a + 0.2158037573 * b_
    m3 = L - 0.1055613458 * a - 0.0638541728 * b_
    s3 = L - 0.0894841775 * a - 1.2914855480 * b_
    l_, m_, s_ = l3 ** 3, m3 ** 3, s3 ** 3
    lr = +4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
    lg = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
    lb = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_
    r = int(round(_lin_to_srgb(lr) * 255))
    g = int(round(_lin_to_srgb(lg) * 255))
    b = int(round(_lin_to_srgb(lb) * 255))
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def contrast_on(hex_color: str) -> str:
    """按 WCAG 相对亮度判定前景字色（保证暖黄等亮主色上可读性）。"""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return "#FFFFFF"
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    lum = 0.2126 * _srgb_to_lin(r / 255.0) + 0.7152 * _srgb_to_lin(g / 255.0) + 0.0722 * _srgb_to_lin(b / 255.0)
    return "#141210" if lum > 0.42 else "#FFFFFF"


def _hue_dist(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 360.0
    return 360.0 - d if d > 180.0 else d


def _fetch_image_bytes(url: str, timeout: float = 8.0) -> bytes | None:
    if not url:
        return None
    try:
        if url.startswith("/api/resources/"):
            req = Request(AMANE_BASE + url, headers={"Authorization": f"Bearer {AMANE_TOKEN}"})
        elif url.startswith("http://") or url.startswith("https://"):
            if not host_allowed(url):
                return None
            req = Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
                "Referer": os.environ.get("IMG_REFERER", ""),
            })
        else:
            return None
        with _opener.open(req, timeout=timeout) as resp:
            return resp.read(2 * 1024 * 1024)
    except Exception:  # noqa: BLE001
        return None


def _sample_clusters(raw: bytes, weight: float) -> list[tuple[float, float, float, float]]:
    """返回 [(L, C, H, score)]，过滤纯白/纯黑/灰脏色。"""
    if not HAS_PIL or not raw:
        return []
    try:
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        img.thumbnail((96, 96))
        q = img.quantize(colors=12, method=Image.Quantize.FASTOCTREE)
        pal = q.getpalette() or []
        hist = q.histogram()
        total = float(sum(hist[:12]) or 1)
    except Exception:  # noqa: BLE001
        return []

    out: list[tuple[float, float, float, float]] = []
    for idx in range(min(12, len(pal) // 3)):
        cnt = hist[idx]
        if cnt <= 0:
            continue
        frac = cnt / total
        r, g, b = pal[idx * 3], pal[idx * 3 + 1], pal[idx * 3 + 2]
        L, C, H = rgb_to_oklch(r, g, b)
        if L > 0.90 or L < 0.14 or C < 0.045:
            continue
        # 面积的平方根 × 彩度二次加权：既要代表画面基调，也要避开大面积灰底
        score = weight * (frac ** 0.55) * (C ** 1.35) * (1.0 - abs(L - 0.55) * 0.6)
        out.append((L, C, H, score))
    return out


def extract_palette_from_urls(urls: list[tuple[str, float]]) -> dict | None:
    """联合提取 4 色电影色卡（urls 为 [(url, weight)]）。"""
    if not HAS_PIL or not urls:
        return None
    buckets: dict[int, list[float]] = {}  # 18° 色相桶 -> [score_sum, wL, wC, wSin, wCos]
    for u, w in urls:
        raw = _fetch_image_bytes(u)
        if not raw:
            continue
        for L, C, H, sc in _sample_clusters(raw, w):
            b = int(H // 18) % 20
            acc = buckets.get(b)
            rad = math.radians(H)
            if acc is None:
                buckets[b] = [sc, L * sc, C * sc, math.sin(rad) * sc, math.cos(rad) * sc]
            else:
                acc[0] += sc
                acc[1] += L * sc
                acc[2] += C * sc
                acc[3] += math.sin(rad) * sc
                acc[4] += math.cos(rad) * sc
    if not buckets:
        return None

    ranked: list[tuple[float, float, float, float]] = []
    for acc in buckets.values():
        sc = acc[0]
        if sc <= 0:
            continue
        L = acc[1] / sc
        C = acc[2] / sc
        H = (math.degrees(math.atan2(acc[3], acc[4])) + 360.0) % 360.0
        ranked.append((sc, L, C, H))
    ranked.sort(key=lambda x: x[0], reverse=True)
    _, L1, C1, H1 = ranked[0]

    dom_L = max(0.54, min(0.68, L1))
    dom_C = max(0.11, min(0.22, C1 * 1.15))
    dominant = oklch_to_hex(dom_L, dom_C, H1)

    # 找画面里真实存在的第二色相（距离 >= 24° 且分数不低于主色 18%）
    sec = None
    for sc2, L2, C2, H2 in ranked[1:]:
        if sc2 >= ranked[0][0] * 0.18 and _hue_dist(H1, H2) >= 24.0:
            sec = (max(0.58, min(0.72, L2)), max(0.10, min(0.21, C2 * 1.12)), H2)
            break
    if sec is None:
        sec = (min(0.72, dom_L + 0.06), max(0.10, dom_C * 0.92), (H1 + 22.0) % 360.0)
    secondary = oklch_to_hex(sec[0], sec[1], sec[2])
    muted_bg = oklch_to_hex(0.15, min(0.06, dom_C * 0.45), H1)
    glow = oklch_to_hex(0.78, min(0.16, dom_C * 0.85), H1)
    return {
        "dominant": dominant,
        "secondary": secondary,
        "muted_bg": muted_bg,
        "glow": glow,
        "on_dominant": contrast_on(dominant),
    }


def _collect_item_urls(mid: int) -> list[tuple[str, float]]:
    import json
    with amane_db() as conn:
        row = conn.execute(
            "SELECT poster_urls, thumb_urls, extrafanart_urls FROM metadata WHERE id = ?",
            (mid,),
        ).fetchone()
    if not row:
        return []
    out: list[tuple[str, float]] = []

    def _loads(v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except ValueError:
                return None
        return v

    # 优先前 4 张剧照（无文字广告污染，权重 1.2），封面作为补充（权重 0.9）
    ef = _loads(row["extrafanart_urls"])
    stills_added = 0
    if isinstance(ef, dict):
        for arr in ef.values():
            if isinstance(arr, list):
                for u in arr:
                    if isinstance(u, str) and (u.startswith("http") or u.startswith("/api/resources/")):
                        out.append((u, 1.2))
                        stills_added += 1
                        if stills_added >= 4:
                            break
            if stills_added >= 4:
                break
    for col, weight in (("thumb_urls", 1.0), ("poster_urls", 0.9)):
        arr = _loads(row[col])
        if isinstance(arr, list) and arr:
            u = arr[0]
            if isinstance(u, str) and (u.startswith("http") or u.startswith("/api/resources/")):
                out.append((u, weight))
    return out


def get_cached_palette(mid: int) -> dict | None:
    ensure_palette_table()
    try:
        with user_db() as conn:
            row = conn.execute(
                "SELECT dominant, secondary, muted_bg, glow, on_dominant "
                "FROM media_palettes WHERE metadata_id = ?",
                (int(mid),),
            ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error:
        return None


def palettes_for_ids(ids: list[int]) -> dict[int, dict]:
    ensure_palette_table()
    uniq = sorted({int(x) for x in ids if int(x) > 0})
    if not uniq:
        return {}
    out: dict[int, dict] = {}
    try:
        with user_db() as conn:
            for i in range(0, len(uniq), 400):
                chunk = uniq[i:i + 400]
                ph = ",".join("?" * len(chunk))
                for r in conn.execute(
                    f"SELECT metadata_id, dominant, secondary, muted_bg, glow, on_dominant "
                    f"FROM media_palettes WHERE metadata_id IN ({ph})", chunk,
                ):
                    out[int(r["metadata_id"])] = {
                        "dominant": r["dominant"],
                        "secondary": r["secondary"],
                        "muted_bg": r["muted_bg"],
                        "glow": r["glow"],
                        "on_dominant": r["on_dominant"],
                    }
    except sqlite3.Error:
        pass
    return out


def compute_and_store_palette(mid: int, force: bool = False) -> dict | None:
    ensure_palette_table()
    if not force:
        hit = get_cached_palette(mid)
        if hit:
            return hit
    if not HAS_PIL:
        return None
    urls = _collect_item_urls(mid)
    pal = extract_palette_from_urls(urls)
    if not pal:
        return None
    try:
        with user_db() as conn:
            conn.execute(
                "INSERT INTO media_palettes(metadata_id, dominant, secondary, muted_bg, glow, on_dominant, updated_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(metadata_id) DO UPDATE SET "
                "dominant=excluded.dominant, secondary=excluded.secondary, muted_bg=excluded.muted_bg, "
                "glow=excluded.glow, on_dominant=excluded.on_dominant, updated_at=excluded.updated_at",
                (int(mid), pal["dominant"], pal["secondary"], pal["muted_bg"],
                 pal["glow"], pal["on_dominant"], now_iso()),
            )
    except sqlite3.Error as exc:
        log(f"WARN save palette id={mid}: {exc}")
    return pal


def schedule_palette_warm(mid: int) -> None:
    """后台异步预热单部影片色卡，不阻塞详情页首帧。"""
    if not HAS_PIL or mid <= 0:
        return
    with _inflight_lock:
        if mid in _inflight or len(_inflight) > 200:
            return
        _inflight.add(mid)

    def _run() -> None:
        try:
            compute_and_store_palette(mid, force=False)
        except Exception as exc:  # noqa: BLE001
            log(f"WARN palette warm id={mid}: {exc}")
        finally:
            with _inflight_lock:
                _inflight.discard(mid)

    _pool.submit(_run)


def warm_recent_palettes(limit: int = 60) -> dict:
    """批量预热最近更新且尚未取色的影片（供设置页或后台按需触发）。"""
    ensure_palette_table()
    if not HAS_PIL:
        return {"ok": False, "reason": "容器未安装 Pillow，无法服务端预提取色卡", "queued": 0}
    with user_db() as conn:
        done = {int(r[0]) for r in conn.execute("SELECT metadata_id FROM media_palettes")}
    with amane_db() as conn:
        rows = conn.execute(
            "SELECT m.id FROM metadata m "
            "JOIN (SELECT DISTINCT metadata_id FROM media_files) f ON f.metadata_id = m.id "
            "ORDER BY m.updated_at DESC LIMIT ?",
            (max(1, min(int(limit), 300)) * 2,),
        ).fetchall()
    todo = [int(r[0]) for r in rows if int(r[0]) not in done][:max(1, min(int(limit), 300))]
    for mid in todo:
        schedule_palette_warm(mid)
    return {"ok": True, "queued": len(todo), "already": len(done)}
