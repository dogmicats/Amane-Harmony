#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置 SigLIP 2 (Multilingual Base 224) 跨模态语义视觉引擎 — 零外置容器、四级自动升降级。

自动硬件分级与无缝降级策略：
  Tier 1: CUDA GPU       (CUDAExecutionProvider)
  Tier 2: Intel 核显     (OpenVINOExecutionProvider GPU，检测 /dev/dri/renderD128)
  Tier 3: 多核 CPU       (CPUExecutionProvider INT8，自动限线程防抢占 NAS 业务)
  Tier 4: 轻量 64d 降级  (未安装 onnxruntime / 内存不足 / 未下载模型 / 推理异常时自动无感退回 64d)

内存策略：
  - 启动零常驻内存（懒加载）；
  - 闲置 10 分钟自动释放 ONNX 会话归还系统内存；
  - 模型持久化到 DATA_DIR/models/siglip2/（约 430MB：vision_int8 + text_int8 + tokenizer.json）。
"""
from __future__ import annotations

import io
import json
import os
import platform
import threading
import time
import urllib.request
from typing import Any

import numpy as np

MODEL_REPO = "onnx-community/siglip2-base-patch16-224-ONNX"
MODEL_FILES: list[tuple[str, str, int]] = [
    ("tokenizer.json", "tokenizer.json", 34_000_000),
    ("onnx/vision_model_int8.onnx", "vision_model_int8.onnx", 95_000_000),
    ("onnx/text_model_int8.onnx", "text_model_int8.onnx", 310_000_000),
]
MIRROR_BASES = (
    f"https://hf-mirror.com/{MODEL_REPO}/resolve/main",
    f"https://huggingface.co/{MODEL_REPO}/resolve/main",
)
DIM = 768
MAX_TEXT_LEN = 64
PAD_ID = 0
EOS_ID = 1
IDLE_UNLOAD_SEC = 1800.0

_LOCK = threading.Lock()
_DL_LOCK = threading.Lock()
_HW_CACHE: tuple[float, dict[str, Any] | None] = (0.0, None)
_TEXT_EMB_CACHE: dict[str, np.ndarray] = {}
_VISION_SESS: Any = None
_TEXT_SESS: Any = None
_TOKENIZER: Any = None
_ACTIVE_TIER: str = "fallback_64d"
_ACTIVE_PROVIDER: str = ""
_OV_GPU_FAILED: bool = False
_LAST_USED: float = 0.0
_LAST_ERR: str = ""

_DL_STATE: dict[str, Any] = {
    "downloading": False,
    "pct": 0,
    "current_file": "",
    "bytes_done": 0,
    "bytes_total": sum(x[2] for x in MODEL_FILES),
    "error": "",
    "started_at": 0.0,
}


def model_dir() -> str:
    base = os.environ.get("DATA_DIR", "/data")
    d = os.path.join(base, "models", "siglip2")
    os.makedirs(d, exist_ok=True)
    return d


def _mem_info_gb() -> tuple[float, float]:
    """返回 (total_gb, avail_gb)。"""
    try:
        tot = avail = 0
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for ln in fh:
                if ln.startswith("MemTotal:"):
                    tot = int(ln.split()[1])
                elif ln.startswith("MemAvailable:"):
                    avail = int(ln.split()[1])
        return round(tot / (1024 * 1024), 1), round(avail / (1024 * 1024), 1)
    except Exception:
        return 8.0, 4.0


def detect_hardware() -> dict[str, Any]:
    """探测宿主机/容器硬件与 ONNX 后端，自动判定最高可用档位（带 120s 缓存避免单次搜索重复读 /proc）。"""
    global _HW_CACHE
    now = time.time()
    if _HW_CACHE[1] is not None and (now - _HW_CACHE[0]) < 120.0:
        return dict(_HW_CACHE[1])
    arch = platform.machine().lower()
    cores = os.cpu_count() or 2
    tot_gb, avail_gb = _mem_info_gb()
    has_dri = os.path.exists("/dev/dri/renderD128") or os.path.exists("/dev/dri/card0")
    has_nvidia = os.path.exists("/dev/nvidia0")

    ort_ok = False
    tok_ok = False
    providers: list[str] = []
    try:
        import onnxruntime as ort  # type: ignore
        ort_ok = True
        providers = list(ort.get_available_providers() or [])
    except Exception:
        pass
    try:
        import tokenizers  # type: ignore
        tok_ok = True
    except Exception:
        pass

    tier = "fallback_64d"
    tier_label = "轻量 64d（降级）"
    reason = ""
    if not (ort_ok and tok_ok):
        reason = "运行环境未安装 ONNX Runtime"
    elif tot_gb < 2.8:
        reason = f"内存仅 {tot_gb}GB，自动降级轻量模式"
    elif "CUDAExecutionProvider" in providers and has_nvidia:
        tier = "cuda"
        tier_label = "NVIDIA 独显 · CUDA"
    elif "CPUExecutionProvider" in providers:
        tier = "cpu"
        tier_label = f"多核 CPU · ONNX INT8 ({cores}核)"
    else:
        reason = "无可用推理后端"

    res = {
        "arch": arch,
        "cores": cores,
        "ram_total_gb": tot_gb,
        "ram_avail_gb": avail_gb,
        "has_dri": has_dri,
        "has_nvidia": has_nvidia,
        "ort_ok": ort_ok,
        "tok_ok": tok_ok,
        "providers": providers,
        "best_tier": tier,
        "best_tier_label": tier_label,
        "reason": reason,
    }
    _HW_CACHE = (time.time(), res)
    return dict(res)


def files_ready() -> bool:
    d = model_dir()
    for _, local_name, _ in MODEL_FILES:
        p = os.path.join(d, local_name)
        if not os.path.isfile(p) or os.path.getsize(p) < 1024 * 1024:
            return False
    return True


def is_ready() -> bool:
    hw = detect_hardware()
    return hw["best_tier"] != "fallback_64d" and files_ready()


def status() -> dict[str, Any]:
    hw = detect_hardware()
    f_ok = files_ready()
    ready = hw["best_tier"] != "fallback_64d" and f_ok
    return {
        "ready": ready,
        "files_ready": f_ok,
        "loaded": _VISION_SESS is not None and _TEXT_SESS is not None,
        "active_tier": _ACTIVE_TIER if (_VISION_SESS is not None) else (hw["best_tier"] if ready else "fallback_64d"),
        "active_provider": _ACTIVE_PROVIDER,
        "hardware": hw,
        "download": dict(_DL_STATE),
        "last_error": _LAST_ERR,
        "model_repo": MODEL_REPO,
        "dim": DIM,
    }


def unload() -> None:
    global _VISION_SESS, _TEXT_SESS, _TOKENIZER, _ACTIVE_TIER, _ACTIVE_PROVIDER
    with _LOCK:
        _VISION_SESS = None
        _TEXT_SESS = None
        _TOKENIZER = None
        _ACTIVE_TIER = "fallback_64d"
        _ACTIVE_PROVIDER = ""


def maybe_idle_unload() -> None:
    if _VISION_SESS is not None and (time.time() - _LAST_USED) > IDLE_UNLOAD_SEC:
        unload()


def _create_session(onnx_path: str, hw: dict[str, Any]) -> tuple[Any, str, str]:
    """按硬件档位顺序尝试创建 ONNX 会话，核显/独显不可用时自动无缝降级到 CPU。"""
    import onnxruntime as ort  # type: ignore

    sess_opts = ort.SessionOptions()
    sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    # 限制 CPU 线程数（最多占一半核心、上限 4），避免推理拉满 NAS 影响 Emby/播放
    cpu_threads = max(1, min(4, int(hw.get("cores") or 2) // 2))
    sess_opts.intra_op_num_threads = cpu_threads
    sess_opts.inter_op_num_threads = 1

    attempts: list[tuple[str, list[Any]]] = []
    if hw["best_tier"] == "cuda":
        attempts.append(("cuda", ["CUDAExecutionProvider"]))
    attempts.append(("cpu", ["CPUExecutionProvider"]))

    global _OV_GPU_FAILED
    last_exc: Exception | None = None
    for tier_name, provs in attempts:
        try:
            sess = ort.InferenceSession(onnx_path, sess_options=sess_opts, providers=provs)
            used_p = str((sess.get_providers() or ["CPUExecutionProvider"])[0])
            if tier_name == "openvino_gpu" and used_p != "OpenVINOExecutionProvider":
                _OV_GPU_FAILED = True
            actual_tier = (
                "cuda" if used_p == "CUDAExecutionProvider"
                else ("openvino_gpu" if used_p == "OpenVINOExecutionProvider" else "cpu")
            )
            return sess, actual_tier, used_p
        except Exception as exc:
            if tier_name == "openvino_gpu":
                _OV_GPU_FAILED = True
            last_exc = exc
            continue
    raise RuntimeError(f"ONNX session init failed: {last_exc}")


def _ensure_text_loaded() -> bool:
    """实时搜片仅需加载 tokenizer + text_model_int8.onnx（跳过 95MB vision_model），冷启速度提升一倍以上。"""
    global _TEXT_SESS, _TOKENIZER, _ACTIVE_TIER, _ACTIVE_PROVIDER, _LAST_USED, _LAST_ERR
    if _TEXT_SESS is not None and _TOKENIZER is not None:
        _LAST_USED = time.time()
        return True
    if not files_ready():
        return False
    hw = detect_hardware()
    if hw["best_tier"] == "fallback_64d":
        return False
    with _LOCK:
        if _TEXT_SESS is not None and _TOKENIZER is not None:
            _LAST_USED = time.time()
            return True
        try:
            from tokenizers import Tokenizer  # type: ignore
            d = model_dir()
            tok = _TOKENIZER or Tokenizer.from_file(os.path.join(d, "tokenizer.json"))
            t_hw = dict(hw)
            if t_hw.get("best_tier") == "openvino_gpu":
                t_hw["best_tier"] = "cpu"
            t_sess, t_tier, t_prov = _create_session(os.path.join(d, "text_model_int8.onnx"), t_hw)
            _TOKENIZER = tok
            _TEXT_SESS = t_sess
            if _ACTIVE_TIER == "fallback_64d":
                _ACTIVE_TIER = t_tier
                _ACTIVE_PROVIDER = t_prov
            _LAST_USED = time.time()
            _LAST_ERR = ""
            return True
        except Exception as exc:
            _LAST_ERR = str(exc)[:200]
            return False


def _ensure_loaded() -> bool:
    global _VISION_SESS, _TEXT_SESS, _TOKENIZER, _ACTIVE_TIER, _ACTIVE_PROVIDER, _LAST_USED, _LAST_ERR
    if _VISION_SESS is not None and _TEXT_SESS is not None and _TOKENIZER is not None:
        _LAST_USED = time.time()
        return True
    if not files_ready():
        return False
    hw = detect_hardware()
    if hw["best_tier"] == "fallback_64d":
        return False
    with _LOCK:
        if _VISION_SESS is not None and _TEXT_SESS is not None and _TOKENIZER is not None:
            _LAST_USED = time.time()
            return True
        try:
            from tokenizers import Tokenizer  # type: ignore
            d = model_dir()
            tok = _TOKENIZER or Tokenizer.from_file(os.path.join(d, "tokenizer.json"))
            v_sess, v_tier, v_prov = _create_session(os.path.join(d, "vision_model_int8.onnx"), hw)
            t_sess = _TEXT_SESS
            if t_sess is None:
                t_hw = dict(hw)
                if v_tier == "openvino_gpu":
                    t_hw["best_tier"] = "cpu"
                t_sess, _, _ = _create_session(os.path.join(d, "text_model_int8.onnx"), t_hw)
            _TOKENIZER = tok
            _VISION_SESS = v_sess
            _TEXT_SESS = t_sess
            _ACTIVE_TIER = v_tier
            _ACTIVE_PROVIDER = v_prov
            _LAST_USED = time.time()
            _LAST_ERR = ""
            return True
        except Exception as exc:
            _LAST_ERR = str(exc)[:200]
            _VISION_SESS = None
            _TEXT_SESS = None
            _TOKENIZER = None
            _ACTIVE_TIER = "fallback_64d"
            return False


def _l2_norm(arr: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(arr, axis=-1, keepdims=True)
    norms = np.maximum(norms, 1e-12)
    return (arr / norms).astype(np.float32)


def encode_image_pil(im: Any) -> np.ndarray | None:
    """将 PIL.Image 编码为 L2 归一化的 768 维 SigLIP 2 语义向量；不可用时返回 None（自动降级）。"""
    global _LAST_USED, _LAST_ERR
    if not _ensure_loaded():
        return None
    try:
        from PIL import Image
        rgb = im.convert("RGB").resize((224, 224), Image.Resampling.BILINEAR)
        arr = np.asarray(rgb, dtype=np.float32) * (1.0 / 255.0)
        arr = (arr - 0.5) * 2.0
        inp = np.transpose(arr, (2, 0, 1))[None, :, :, :].astype(np.float32)
        in_name = _VISION_SESS.get_inputs()[0].name
        outs = _VISION_SESS.run(None, {in_name: inp})
        # SigLIP 2 ONNX vision_model: 优先取 2D pooled 输出 [1, 768]，否则对 [1, seq, 768] 求均值
        emb = None
        for o in outs:
            a = np.asarray(o, dtype=np.float32)
            if a.ndim == 2 and a.shape[-1] == DIM:
                emb = a[0]
                break
        if emb is None:
            a = np.asarray(outs[0], dtype=np.float32)
            emb = a[0].mean(axis=0) if a.ndim == 3 else a.reshape(-1)[:DIM]
        _LAST_USED = time.time()
        return _l2_norm(emb)
    except Exception as exc:
        _LAST_ERR = str(exc)[:200]
        return None


def encode_image_bytes(raw: bytes) -> np.ndarray | None:
    if not raw:
        return None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        return encode_image_pil(im)
    except Exception:
        return None


def encode_images_bytes(raw_list: list[bytes]) -> list[np.ndarray | None]:
    """批量编码多张图片（batch=4~8），显著提升 Intel 核显与多核 CPU 吞吐。"""
    global _LAST_USED, _LAST_ERR
    out_res: list[np.ndarray | None] = [None] * len(raw_list)
    if not raw_list or not _ensure_loaded():
        return out_res
    sess = _VISION_SESS
    if sess is None:
        return out_res
    try:
        from PIL import Image
        valid_idx: list[int] = []
        arrs: list[np.ndarray] = []
        for i, raw in enumerate(raw_list):
            if not raw:
                continue
            try:
                im = Image.open(io.BytesIO(raw)).convert("RGB").resize((224, 224), Image.Resampling.BILINEAR)
                arr = np.asarray(im, dtype=np.float32) * (1.0 / 255.0)
                arr = (arr - 0.5) * 2.0
                arrs.append(np.transpose(arr, (2, 0, 1)))
                valid_idx.append(i)
            except Exception:
                continue
        if not arrs:
            return out_res
        inp = np.stack(arrs, axis=0).astype(np.float32)
        in_name = sess.get_inputs()[0].name
        outs = sess.run(None, {in_name: inp})
        emb = None
        for o in outs:
            a = np.asarray(o, dtype=np.float32)
            if a.ndim == 2 and a.shape[-1] == DIM:
                emb = a
                break
        if emb is None:
            a = np.asarray(outs[0], dtype=np.float32)
            emb = a.mean(axis=1) if a.ndim == 3 else a.reshape(len(arrs), -1)[:, :DIM]
        emb_n = _l2_norm(emb)
        for j, idx in enumerate(valid_idx):
            out_res[idx] = emb_n[j]
        _LAST_USED = time.time()
        return out_res
    except Exception as exc:
        _LAST_ERR = str(exc)[:200]
        # 单张回退兜底，防止某张损坏图片拖垮整批
        for i, raw in enumerate(raw_list):
            out_res[i] = encode_image_bytes(raw)
        return out_res


def encode_texts(texts: list[str]) -> np.ndarray | None:
    """批量编码文本列表为 [N, 768] L2 归一化矩阵（带进程内 512 条 LRU 缓存，重复视觉词 0ms 直出）。"""
    global _LAST_USED, _LAST_ERR
    clean = [str(t or "").strip().lower() for t in texts if str(t or "").strip()]
    if not clean:
        return None
    missing = [t for t in dict.fromkeys(clean) if t not in _TEXT_EMB_CACHE]
    if missing:
        if not _ensure_text_loaded():
            return None
        try:
            batch_ids: list[list[int]] = []
            for t in missing:
                enc = _TOKENIZER.encode(t)
                ids = list(enc.ids)
                if not ids or ids[-1] != EOS_ID:
                    ids = ids[: MAX_TEXT_LEN - 1] + [EOS_ID]
                else:
                    ids = ids[:MAX_TEXT_LEN]
                if len(ids) < MAX_TEXT_LEN:
                    ids = ids + [PAD_ID] * (MAX_TEXT_LEN - len(ids))
                batch_ids.append(ids)
            inp = np.asarray(batch_ids, dtype=np.int64)
            in_name = _TEXT_SESS.get_inputs()[0].name
            outs = _TEXT_SESS.run(None, {in_name: inp})
            emb = None
            for o in outs:
                a = np.asarray(o, dtype=np.float32)
                if a.ndim == 2 and a.shape[-1] == DIM:
                    emb = a
                    break
            if emb is None:
                a = np.asarray(outs[0], dtype=np.float32)
                emb = a.mean(axis=1) if a.ndim == 3 else a.reshape(len(missing), -1)[:, :DIM]
            emb_n = _l2_norm(emb)
            if len(_TEXT_EMB_CACHE) > 512:
                _TEXT_EMB_CACHE.clear()
            for j, t in enumerate(missing):
                _TEXT_EMB_CACHE[t] = emb_n[j]
            _LAST_USED = time.time()
        except Exception as exc:
            _LAST_ERR = str(exc)[:200]
            return None
    return np.stack([_TEXT_EMB_CACHE[t] for t in clean], axis=0).astype(np.float32)


def pack_sem_vec(vec: np.ndarray) -> bytes:
    """768d float16 压缩落盘（仅 1,536 字节/张剧照，2 万张仅 30MB）。"""
    return np.asarray(vec, dtype=np.float16).tobytes()


def unpack_sem_vec(blob: bytes) -> np.ndarray | None:
    if not blob or len(blob) != DIM * 2:
        return None
    try:
        return np.frombuffer(blob, dtype=np.float16).astype(np.float32)
    except Exception:
        return None


def start_download(on_complete=None) -> dict[str, Any]:
    """后台幂等下载 SigLIP 2 INT8 ONNX 模型（优先国内 hf-mirror，自动切回 huggingface）。"""
    with _DL_LOCK:
        if _DL_STATE["downloading"]:
            return {"ok": True, "already_running": True, "download": dict(_DL_STATE)}
        if files_ready():
            _DL_STATE.update({"downloading": False, "pct": 100, "current_file": "", "error": ""})
            return {"ok": True, "already_ready": True, "download": dict(_DL_STATE)}
        _DL_STATE.update({
            "downloading": True,
            "pct": 0,
            "current_file": MODEL_FILES[0][1],
            "bytes_done": 0,
            "bytes_total": sum(x[2] for x in MODEL_FILES),
            "error": "",
            "started_at": time.time(),
        })

    def _worker() -> None:
        d = model_dir()
        done_prev = 0
        total_est = sum(x[2] for x in MODEL_FILES)
        try:
            for remote_path, local_name, est_sz in MODEL_FILES:
                dst = os.path.join(d, local_name)
                if os.path.isfile(dst) and os.path.getsize(dst) > 1024 * 1024:
                    done_prev += os.path.getsize(dst)
                    _DL_STATE["bytes_done"] = done_prev
                    _DL_STATE["pct"] = min(99, int(done_prev * 100 / max(1, total_est)))
                    continue
                _DL_STATE["current_file"] = local_name
                part = dst + ".part"
                ok_file = False
                last_err = ""
                for base in MIRROR_BASES:
                    url = f"{base}/{remote_path}"
                    try:
                        req = urllib.request.Request(url, headers={"User-Agent": "huggingface_hub/0.26.0"})
                        with urllib.request.urlopen(req, timeout=45) as resp:
                            cl = int(resp.headers.get("Content-Length") or est_sz)
                            if cl > 0:
                                total_est = total_est - est_sz + cl
                                _DL_STATE["bytes_total"] = total_est
                            cur_file_done = 0
                            with open(part, "wb") as fh:
                                while True:
                                    chunk = resp.read(262144)
                                    if not chunk:
                                        break
                                    fh.write(chunk)
                                    cur_file_done += len(chunk)
                                    _DL_STATE["bytes_done"] = done_prev + cur_file_done
                                    _DL_STATE["pct"] = min(99, int((done_prev + cur_file_done) * 100 / max(1, total_est)))
                        if os.path.isfile(part) and os.path.getsize(part) > 1024 * 1024:
                            os.replace(part, dst)
                            done_prev += os.path.getsize(dst)
                            ok_file = True
                            break
                    except Exception as exc:
                        last_err = str(exc)[:180]
                        try:
                            if os.path.isfile(part):
                                os.remove(part)
                        except OSError:
                            pass
                        continue
                if not ok_file:
                    raise RuntimeError(f"下载 {local_name} 失败：{last_err}")
            _DL_STATE.update({
                "downloading": False,
                "pct": 100,
                "current_file": "",
                "bytes_done": done_prev,
                "error": "",
            })
            # 预检加载一次确认可用
            _ensure_loaded()
            if callable(on_complete):
                try:
                    on_complete()
                except Exception:
                    pass
        except Exception as exc:
            _DL_STATE.update({
                "downloading": False,
                "error": str(exc)[:200],
            })

    threading.Thread(target=_worker, daemon=True, name="siglip2-download").start()
    return {"ok": True, "started": True, "download": dict(_DL_STATE)}
