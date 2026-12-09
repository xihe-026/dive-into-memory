"""潜忆 Dive into Memory — 照片语义检索引擎.

中文自然语言 -> Chinese-CLIP 图文向量匹配，并解析「去年 / 前年 / 2024年 / 夏天」等
时间约束，对本地照片库做召回。
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

# 国内网络默认走镜像，需在导入 huggingface_hub / transformers 之前设置
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

import numpy as np
import torch
from PIL import Image, ImageOps
from transformers import ChineseCLIPModel, ChineseCLIPProcessor

ROOT = Path(__file__).resolve().parent
PHOTO_DIR = Path(os.environ.get("DIVE_PHOTO_DIR", ROOT / "photos")).resolve()
CACHE_DIR = ROOT / ".cache"
OCR_CACHE_FILE = CACHE_DIR / "ocr.json"
LOCAL_MODEL_DIR = ROOT / "models" / "chinese-clip-vit-base-patch16"
MODEL_NAME = os.environ.get("DIVE_CLIP_MODEL") or (
    str(LOCAL_MODEL_DIR) if (LOCAL_MODEL_DIR / "pytorch_model.bin").exists()
    else "OFA-Sys/chinese-clip-vit-base-patch16"
)

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# 相关性截断：Chinese-CLIP 的图文余弦相似度整体偏低（实测相关照片多在 0.34–0.45），
# 绝对阈值取 0.28，再用「最高分 - 0.06」做相对截断，保留同档次的结果。
# 若最终不足 MIN_RESULTS 张，按分数顺序补足，避免「明明有却搜不到」。
MIN_SCORE = float(os.environ.get("DIVE_MIN_SCORE", "0.28"))
SCORE_MARGIN = 0.06
MIN_RESULTS = 5


# --------------------------------------------------------------------------- #
# 照片元数据
# --------------------------------------------------------------------------- #

@dataclass
class Photo:
    file: str
    path: Path
    taken_on: date
    place: str = ""
    caption: str = ""
    ocr_text: str = ""

    def to_dict(self) -> dict:
        data = {
            "file": self.file,
            "url": f"/photos/{self.file}",
            "date": self.taken_on.isoformat(),
            "place": self.place,
            "caption": self.caption,
        }
        if self.ocr_text:
            data["text"] = self.ocr_text.replace("\n", " ")[:300]
        return data


# --------------------------------------------------------------------------- #
# 图片文字识别（OCR）：让「搜得到照片里的字」成为可能
# --------------------------------------------------------------------------- #

_ocr_engine = None


def _get_ocr_engine():
    """懒加载 OCR 引擎；未安装时就降级为不做文字识别."""
    global _ocr_engine
    if _ocr_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR

            _ocr_engine = RapidOCR()
        except Exception:
            _ocr_engine = False
    return _ocr_engine or None


def ocr_image(path: Path) -> str:
    """识别图片里的文字，按行用 \\n 连接；失败或未安装时返回空串."""
    engine = _get_ocr_engine()
    if engine is None:
        return ""
    try:
        result, _ = engine(str(path))
    except Exception:
        return ""
    if not result:
        return ""
    lines = []
    for item in result:
        if item and len(item) >= 2:
            text = str(item[1]).strip()
            if text:
                lines.append(text)
    return "\n".join(lines)


def _load_ocr_cache() -> dict[str, str]:
    if not OCR_CACHE_FILE.exists():
        return {}
    try:
        data = json.loads(OCR_CACHE_FILE.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_ocr_cache(cache: dict[str, str]) -> None:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        OCR_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), "utf-8")
    except OSError:
        pass


def _read_metadata() -> dict[str, dict]:
    meta_file = PHOTO_DIR / "metadata.json"
    if not meta_file.exists():
        return {}
    try:
        raw = json.loads(meta_file.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    items = raw.get("photos", raw) if isinstance(raw, dict) else raw
    result = {}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("file"):
                result[item["file"]] = item
    return result


def _exif_date(path: Path) -> date | None:
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            raw = exif.get(36867) or exif.get(306)  # DateTimeOriginal / DateTime
        if raw:
            return datetime.strptime(str(raw), "%Y:%m:%d %H:%M:%S").date()
    except Exception:
        pass
    return None


def _parse_date(value: str) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


def scan_photos() -> list[Photo]:
    if not PHOTO_DIR.exists():
        return []
    metadata = _read_metadata()
    photos = []
    for path in sorted(PHOTO_DIR.iterdir()):
        if not path.is_file() or path.suffix.lower() not in PHOTO_EXTS:
            continue
        meta = metadata.get(path.name, {})
        taken = _parse_date(meta.get("date", "")) or _exif_date(path)
        if taken is None:
            taken = date.fromtimestamp(path.stat().st_mtime)
        photos.append(
            Photo(
                file=path.name,
                path=path,
                taken_on=taken,
                place=meta.get("place", ""),
                caption=meta.get("caption", ""),
            )
        )
    photos.sort(key=lambda p: p.taken_on, reverse=True)
    return photos


# --------------------------------------------------------------------------- #
# 时间表达解析
# --------------------------------------------------------------------------- #

_CN_DIGITS = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

TIME_RE = re.compile(
    r"大前年|前年|去年|今年"
    r"|(?:\d{4})\s*年"
    r"|(?:\d+|[一两二三四五六七八九十]+)\s*年(?:前|以前)"
    r"|春天|春季|夏天|夏季|秋天|秋季|冬天|冬季"
    r"|最[近后](?:(?:的)?(?:\d+|[一两二三四五六七八九十]+)?(?:个)?(?:月|年|天|周))?"
    r"|近期"
)

RECENT_UNITS = {"月": 30, "年": 365, "天": 1, "周": 7}

# 具体某一天的表达：今天 / 昨天 / 前天，或「12月1日」这类月日
DAY_WORD_RE = re.compile(r"今天|今日|昨天|昨日|前天")
MONTH_DAY_RE = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")

# 数字型日期：2025年9月9日 / 2025-09-09 / 2025.9.9 / 2025/9/9 / 20250909 / 2025.9 / 2025
# 规则按「长写法优先」排序，长串先吃掉，避免 20250909 被拆成 4 位年份
NUM_FULL_DATE_RE = re.compile(
    r"(?<!\d)(\d{4})\s*(?:年\s*|[.\-/])\s*(\d{1,2})\s*(?:月\s*|[.\-/])\s*(\d{1,2})\s*[日号]?(?!\d)"
)
NUM_COMPACT_DATE_RE = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)")
NUM_YEAR_MONTH_RE = re.compile(
    r"(?<!\d)(\d{4})\s*(?:年\s*|[.\-/])\s*(\d{1,2})\s*月?(?!\d|[.\-/])"
)
NUM_YEAR_RE = re.compile(r"(?<!\d)(\d{4})\s*年?(?!\d)")

SEASON_MONTHS = {
    "春": (3, 4, 5),
    "夏": (6, 7, 8),
    "秋": (9, 10, 11),
    "冬": (12, 1, 2),
}

# 语义查询里去掉的口语/无信息词（时间词单独处理）
GENERIC_RE = re.compile(
    r"我们|咱们|帮我|帮忙|给我|我想看|我想找|想找|找一下|找一些|找找|搜索|搜一下"
    r"|查找|看看|看一下|有没有|有哪些|关于|相关的|那种|这种|一组|几张|一些|那些"
    r"|照片|相片|图片|图像|画面|拍的|拍摄|拍|时候|当时|之前|我|的|了|吧|呢|啊|呀|吗"
)


def _cn_number(text: str) -> int | None:
    """解析「三 / 十五 / 三十 / 三十六」这类中文数字."""
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(text)


def _parse_recent(token: str) -> tuple[int, str]:
    """把「最近三个月 / 近期」解析成 (天数, 展示文案)."""
    m = re.search(r"(\d+|[一两二三四五六七八九十]+)?(?:个)?(月|年|天|周)", token)
    if not m:
        return 365, "1年"
    count = _cn_number(m.group(1) or "一") or 1
    unit = m.group(2)
    unit_label = {"月": "个月"}.get(unit, unit)
    return max(1, count) * RECENT_UNITS[unit], f"{count}{unit_label}"


@dataclass
class TimeFilter:
    year: int | None = None
    months: tuple[int, ...] | None = None
    recent_days: int | None = None
    day: date | None = None
    label: str = ""

    def matches(self, day: date, today: date) -> bool:
        if self.day is not None:
            return day == self.day
        if self.recent_days is not None:
            return (today - day).days <= self.recent_days
        if self.year is not None and day.year != self.year:
            return False
        if self.months is not None and day.month not in self.months:
            return False
        return True


def parse_time_filter(query: str, today: date) -> tuple[TimeFilter | None, list[tuple[int, int]], str]:
    """返回 (时间过滤器, 命中片段区间, 展示标签)."""
    year: int | None = None
    months: tuple[int, ...] | None = None
    recent_days: int | None = None
    day: date | None = None
    labels: list[str] = []
    spans: list[tuple[int, int]] = []

    used: list[tuple[int, int]] = []

    def _taken(start: int, end: int) -> bool:
        """这段文字是否已被更长的日期写法占用."""
        return any(start < b and end > a for a, b in used)

    # 数字型日期：完整日期 -> 紧凑 8 位 -> 年月 -> 年份
    for m in NUM_FULL_DATE_RE.finditer(query):
        if _taken(*m.span()):
            continue
        y, mo, dom = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            exact = date(y, mo, dom)
        except ValueError:
            continue
        year, day = y, exact
        used.append(m.span())
        spans.append(m.span())
        labels.append(f"{y}年{mo}月{dom}日")

    for m in NUM_COMPACT_DATE_RE.finditer(query):
        if _taken(*m.span()):
            continue
        y, mo, dom = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            exact = date(y, mo, dom)
        except ValueError:
            continue
        year, day = y, exact
        used.append(m.span())
        spans.append(m.span())
        labels.append(f"{y}年{mo}月{dom}日")

    for m in NUM_YEAR_MONTH_RE.finditer(query):
        if _taken(*m.span()):
            continue
        y, mo = int(m.group(1)), int(m.group(2))
        if not 1 <= mo <= 12:
            continue
        year, months = y, (mo,)
        used.append(m.span())
        spans.append(m.span())
        labels.append(f"{y}年{mo}月")

    for m in NUM_YEAR_RE.finditer(query):
        if _taken(*m.span()):
            continue
        y = int(m.group(1))
        if not 1970 <= y <= today.year + 1:
            continue
        year = y
        used.append(m.span())
        spans.append(m.span())
        labels.append(f"{y}年")

    for m in TIME_RE.finditer(query):
        token = m.group(0)
        if _taken(*m.span()):
            continue
        used.append(m.span())
        spans.append(m.span())
        if token in ("去年", "今年", "前年", "大前年"):
            offset = {"去年": 1, "今年": 0, "前年": 2, "大前年": 3}[token]
            year = today.year - offset
            labels.append(f"{year} 年")
        elif token.endswith("年") and token[:4].isdigit():
            year = int(token[:4])
            labels.append(f"{year} 年")
        elif token.endswith(("年前", "年以前")):
            count = _cn_number(token.rstrip("年前以"))
            if count:
                year = today.year - count
                labels.append(f"{year} 年")
        elif token[0] in SEASON_MONTHS:
            months = SEASON_MONTHS[token[0]]
            labels.append(f"{token[0]}天")
        elif token.startswith(("最近", "最后", "近期")):
            recent_days, recent_label = _parse_recent(token)
            labels.append(f"最近{recent_label}")

    # 「12月1日 / 12月1号」：定位到具体某一天（可带上前面解析出的年份）
    for m in MONTH_DAY_RE.finditer(query):
        if _taken(*m.span()):
            continue
        month, dom = int(m.group(1)), int(m.group(2))
        try:
            day = date(year or today.year, month, dom)
        except ValueError:
            continue
        used.append(m.span())
        spans.append(m.span())
        labels.append(f"{month}月{dom}日")

    # 「今天 / 昨天 / 前天」：相对今天的某一天
    for m in DAY_WORD_RE.finditer(query):
        offset = {"今天": 0, "今日": 0, "昨天": 1, "昨日": 1, "前天": 2}[m.group(0)]
        day = today - timedelta(days=offset)
        spans.append(m.span())
        labels.append(m.group(0))

    if year is None and months is None and recent_days is None and day is None:
        return None, spans, ""

    label = " ".join(dict.fromkeys(labels))
    return TimeFilter(year=year, months=months, recent_days=recent_days, day=day, label=label), spans, label


def clean_semantic_query(query: str, time_spans: list[tuple[int, int]]) -> str:
    """去掉时间词与口语词，只留下用于向量匹配的语义片段."""
    chars = list(query)
    for start, end in time_spans:
        for i in range(start, end):
            chars[i] = " "
    text = GENERIC_RE.sub(" ", "".join(chars))
    text = re.sub(r"[\s，。,.!！?？、：:；;“”\"'‘’()（）【】]+", " ", text).strip()
    return text


# --------------------------------------------------------------------------- #
# 向量模型
# --------------------------------------------------------------------------- #

class ClipEngine:
    def __init__(self) -> None:
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model = ChineseCLIPModel.from_pretrained(MODEL_NAME).to(self.device).eval()
        self.processor = ChineseCLIPProcessor.from_pretrained(MODEL_NAME)
        self.model_name = MODEL_NAME

    @staticmethod
    def _normalize(tensor: torch.Tensor) -> torch.Tensor:
        return torch.nn.functional.normalize(tensor.float(), dim=-1)

    @torch.no_grad()
    def image_vectors(self, paths: list[Path]) -> np.ndarray:
        vectors = []
        with torch.no_grad():
            for start in range(0, len(paths), 8):
                batch = paths[start:start + 8]
                images = []
                for path in batch:
                    with Image.open(path) as img:
                        img = ImageOps.exif_transpose(img).convert("RGB")
                        images.append(img.copy())
                inputs = self.processor(images=images, return_tensors="pt")
                inputs = {k: v.to(self.device) for k, v in inputs.items()}
                features = self.model.get_image_features(**inputs)
                if not torch.is_tensor(features):
                    features = features.pooler_output if features.pooler_output is not None else features.image_embeds
                vectors.append(self._normalize(features).cpu().numpy())
        return np.concatenate(vectors, axis=0) if vectors else np.zeros((0, 1), dtype=np.float32)

    @torch.no_grad()
    def text_vector(self, text: str) -> np.ndarray:
        inputs = self.processor(text=[text], return_tensors="pt", padding=True, truncation=True)
        inputs = {k: v.to(self.device) for k, v in inputs.items()}
        features = self.model.get_text_features(**inputs)
        if not torch.is_tensor(features):
            features = features.pooler_output if features.pooler_output is not None else features.text_embeds
        return self._normalize(features).cpu().numpy()[0]


# --------------------------------------------------------------------------- #
# 索引与检索
# --------------------------------------------------------------------------- #

class PhotoIndex:
    def __init__(self, engine: ClipEngine) -> None:
        self.engine = engine
        self.photos: list[Photo] = []
        self.vectors: np.ndarray = np.zeros((0, 1), dtype=np.float32)
        self._lock = threading.Lock()

    # 缓存：同一张照片（文件名 + 修改时间 + 大小）只算一次向量
    def _cache_key(self) -> str:
        return f"{self.engine.model_name}"

    def _load_cache(self) -> tuple[dict[str, np.ndarray], list[dict]]:
        npy = CACHE_DIR / "index.npz"
        meta = CACHE_DIR / "index.json"
        if not (npy.exists() and meta.exists()):
            return {}, []
        try:
            info = json.loads(meta.read_text("utf-8"))
            if info.get("model") != self._cache_key():
                return {}, []
            with np.load(npy) as data:
                stored = {str(name): data[name] for name in data.files}
            return stored, info.get("entries", [])
        except Exception:
            return {}, []

    @staticmethod
    def _signature(photo: Photo) -> str:
        stat = photo.path.stat()
        return f"{photo.file}|{stat.st_mtime_ns}|{stat.st_size}"

    def build(self, progress=None) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        photos = scan_photos()
        stored, entries = self._load_cache()
        cached_by_sig = {entry["sig"]: stored.get(entry["key"]) for entry in entries}

        signatures = [self._signature(p) for p in photos]
        missing = [
            p for p, sig in zip(photos, signatures)
            if cached_by_sig.get(sig) is None
        ]
        if missing and progress:
            progress(f"正在为 {len(missing)} 张新照片生成向量…")

        new_vectors = {}
        if missing:
            computed = self.engine.image_vectors([p.path for p in missing])
            for photo, vector in zip(missing, computed):
                new_vectors[self._signature(photo)] = vector

        vectors = []
        new_entries = []
        for photo, sig in zip(photos, signatures):
            vector = cached_by_sig.get(sig)
            if vector is None:
                vector = new_vectors[sig]
            key = sig.split("|")[0]
            vectors.append(vector)
            new_entries.append({"key": key, "sig": sig})

        self.photos = photos
        self.vectors = (
            np.stack(vectors).astype(np.float32)
            if vectors else np.zeros((0, self.vectors.shape[1] if self.vectors.size else 1), dtype=np.float32)
        )
        if len(self.vectors):
            np.savez(npy := CACHE_DIR / "index.npz", **{e["key"]: v for e, v in zip(new_entries, self.vectors)})
            (CACHE_DIR / "index.json").write_text(
                json.dumps({"model": self._cache_key(), "entries": new_entries}, ensure_ascii=False),
                "utf-8",
            )

        # 图片里的文字：只识别新增/变化的照片，结果按签名缓存
        ocr_cache = _load_ocr_cache()
        fresh_ocr = [(p, sig) for p, sig in zip(photos, signatures) if sig not in ocr_cache]
        if fresh_ocr and progress:
            progress(f"正在识别 {len(fresh_ocr)} 张照片里的文字…")
        for photo, sig in zip(photos, signatures):
            if sig in ocr_cache:
                photo.ocr_text = ocr_cache[sig]
            else:
                photo.ocr_text = ocr_image(photo.path)
                ocr_cache[sig] = photo.ocr_text
        if fresh_ocr:
            _save_ocr_cache(ocr_cache)
        # 顺带清掉已删除照片的缓存条目，避免无限增长
        alive = set(signatures)
        if any(sig not in alive for sig in ocr_cache):
            _save_ocr_cache({k: v for k, v in ocr_cache.items() if k in alive})

    def search(self, query: str, top_k: int = 12, today: date | None = None) -> dict:
        today = today or date.today()
        time_filter, spans, label = parse_time_filter(query, today)
        semantic = clean_semantic_query(query, spans)
        # 用于「搜文字」的词：中文单字太泛（「人」「的」几乎每段文字都有），
        # 只把两字以上的词当作文字命中，单字交给向量检索去判断语义。
        text_tokens = [t for t in re.split(r"\s+", semantic) if len(t) >= 2]

        with self._lock:
            pool_idx = [
                i for i, p in enumerate(self.photos)
                if time_filter is None or time_filter.matches(p.taken_on, today)
            ]

            # 先找「文字命中」：搜索词出现在照片的文字（OCR）或文案、地点里
            ocr_hits: list[tuple[Photo, str]] = []
            hit_files: set[str] = set()
            if text_tokens:
                for i in pool_idx:
                    photo = self.photos[i]
                    if photo.file in hit_files:
                        continue
                    haystack = " ".join([
                        photo.ocr_text or "", photo.caption or "", photo.place or "",
                    ]).replace("\n", " ").lower()
                    if not haystack.strip():
                        continue
                    for token in text_tokens:
                        if token.lower() in haystack:
                            ocr_hits.append((photo, token))
                            hit_files.add(photo.file)
                            break

            ranked: list[tuple[Photo, float | None]] = []
            if not pool_idx:
                pass
            elif semantic:
                query_vec = self.engine.text_vector(semantic)
                scores = self.vectors[pool_idx] @ query_vec
                order = np.argsort(-scores)
                best = float(scores[order[0]])
                cutoff = max(MIN_SCORE, best - SCORE_MARGIN)
                picked = [i for i in order if scores[i] >= cutoff][:top_k]
                # 命中太少时按分数顺序补足，宁可多给几张，也别让该出现的照片缺席
                need = min(MIN_RESULTS, top_k, len(order))
                if len(picked) < need:
                    picked = list(order[:max(need, len(picked))])
                if not picked:  # pool 为空以外的极端情况：至少给出最接近的几张
                    picked = list(order[:min(3, len(order))])
                ranked = [
                    (self.photos[pool_idx[i]], float(scores[i]))
                    for i in picked
                ]
            else:
                ranked = [(self.photos[i], None) for i in pool_idx[:top_k]]

            results = []
            used: set[str] = set()
            # 文字命中排在最前，保证「照片里的字」一定被打捞出来
            for photo, token in ocr_hits:
                item = photo.to_dict()
                item["match"] = "ocr"
                item["hit_text"] = token
                results.append(item)
                used.add(photo.file)
                if len(results) >= top_k:
                    break
            for photo, score in ranked:
                if photo.file in used:
                    continue
                item = photo.to_dict()
                if score is not None:
                    item["score"] = round(score, 4)
                results.append(item)
                used.add(photo.file)
                if len(results) >= top_k:
                    break

            return {
                "query": query,
                "semantic_query": semantic,
                "time_filter": {"label": label} if label else None,
                "pool_size": len(pool_idx),
                "ocr_hits": len(ocr_hits),
                "total": len(results),
                "results": results,
            }

    def add_photo(self, path: Path, taken_on: date | None = None,
                  place: str = "", caption: str = "", ocr_text: str | None = None) -> dict:
        """把一张新照片即时加入检索索引（现场算向量、原地插入、同步缓存）."""
        taken_on = taken_on or date.today()
        photo = Photo(file=path.name, path=path, taken_on=taken_on,
                      place=place, caption=caption,
                      ocr_text=ocr_image(path) if ocr_text is None else ocr_text)
        vector = self.engine.image_vectors([photo.path])[0]
        with self._lock:
            # 保持按日期倒序的插入位置
            idx = len(self.photos)
            for i, p in enumerate(self.photos):
                if p.taken_on <= photo.taken_on:
                    idx = i
                    break
            self.photos.insert(idx, photo)
            self.vectors = np.insert(self.vectors, idx, vector.astype(np.float32), axis=0)
        try:
            self._append_cache(photo, vector)
            ocr_cache = _load_ocr_cache()
            ocr_cache[self._signature(photo)] = photo.ocr_text
            _save_ocr_cache(ocr_cache)
        except Exception:
            pass  # 缓存更新失败不影响可用性：下次全量 build 会补上
        data = photo.to_dict()
        data["filename"] = photo.file  # 供 app.py 写入 photo_owners
        return data

    def remove_photo(self, file: str) -> bool:
        """把一张照片移出检索索引，并同步清理磁盘缓存."""
        with self._lock:
            for i, p in enumerate(self.photos):
                if p.file != file:
                    continue
                del self.photos[i]
                if len(self.vectors):
                    self.vectors = np.delete(self.vectors, i, axis=0)
                try:
                    self._drop_cache(file)
                except Exception:
                    pass  # 缓存清理失败不影响使用：下次全量 build 会按磁盘重建
                return True
        return False

    @staticmethod
    def _drop_cache(key: str) -> None:
        npy = CACHE_DIR / "index.npz"
        meta = CACHE_DIR / "index.json"
        if not (npy.exists() and meta.exists()):
            return
        with np.load(npy) as data:
            stored = {str(name): data[name] for name in data.files if str(name) != key}
        info = json.loads(meta.read_text("utf-8"))
        entries = [e for e in info.get("entries", []) if e.get("key") != key]
        np.savez(npy, **stored)
        meta.write_text(
            json.dumps({"model": info.get("model"), "entries": entries}, ensure_ascii=False),
            "utf-8",
        )

    def _append_cache(self, photo: Photo, vector: np.ndarray) -> None:
        """把新照片的向量追加进磁盘缓存，保证重启后不重算."""
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        npy = CACHE_DIR / "index.npz"
        meta = CACHE_DIR / "index.json"
        sig = self._signature(photo)
        key = photo.file
        stored: dict[str, np.ndarray] = {}
        entries: list[dict] = []
        if npy.exists() and meta.exists():
            try:
                with np.load(npy) as data:
                    stored = {str(name): data[name] for name in data.files}
                info = json.loads(meta.read_text("utf-8"))
                entries = [e for e in info.get("entries", []) if e.get("key") != key]
            except Exception:
                stored, entries = {}, []
        stored[key] = vector.astype(np.float32)
        entries.append({"key": key, "sig": sig})
        np.savez(npy, **stored)
        meta.write_text(
            json.dumps({"model": self._cache_key(), "entries": entries}, ensure_ascii=False),
            "utf-8",
        )

    def library(self) -> list[dict]:
        return [photo.to_dict() for photo in self.photos]
