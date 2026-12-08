"""潜忆 Dive into Memory — 极简语义检索原型后端."""

from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

from engine import PHOTO_DIR, PHOTO_EXTS, ROOT, ClipEngine, PhotoIndex, ocr_image

STATIC_DIR = ROOT / "static"
index: PhotoIndex | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global index
    print("[潜忆] 正在加载中文语义模型…", flush=True)
    index = PhotoIndex(ClipEngine())
    print("[潜忆] 正在建立照片索引…", flush=True)
    index.build(progress=lambda msg: print(f"[潜忆] {msg}", flush=True))
    print(f"[潜忆] 就绪，共索引 {len(index.photos)} 张照片", flush=True)
    yield


app = FastAPI(title="潜忆 Dive into Memory", lifespan=lifespan)


class SearchRequest(BaseModel):
    query: str
    top_k: int = 12


@app.get("/")
def homepage() -> FileResponse:
    """深海场景即主界面：检索输入框直接嵌在深海画面里."""
    return FileResponse(ROOT / "deep-sea.html")


@app.get("/classic")
def classic() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/library")
def library() -> dict:
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    return {"total": len(index.photos), "photos": index.library()}


@app.post("/api/search")
def search(req: SearchRequest) -> dict:
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    query = req.query.strip()
    if not query:
        raise HTTPException(400, "请输入想找的画面")
    return index.search(query, top_k=max(1, min(req.top_k, 50)))


def _caption_from_ocr(text: str) -> str:
    """从识别到的文字里挑一句最像文案的关键词."""
    lines = [line.strip() for line in (text or "").split("\n") if line.strip()]
    if not lines:
        return ""
    lines.sort(key=len, reverse=True)
    return lines[0][:24]


def _auto_caption(path: Path, ocr_text: str = "") -> str:
    """用户没写文案时：优先取图片里的文字，否则按画面的明暗 / 色调 / 当前时段生成."""
    text = ocr_text if ocr_text else ocr_image(path)
    from_text = _caption_from_ocr(text)
    if from_text:
        return from_text
    try:
        with Image.open(path) as img:
            rgb = ImageOps.exif_transpose(img).convert("RGB").resize((48, 48))
        pixels = list(rgb.getdata())
    except Exception:
        return "深海拾忆的一帧"
    if not pixels:
        return "深海拾忆的一帧"
    n = len(pixels)
    r = sum(p[0] for p in pixels) / n
    g = sum(p[1] for p in pixels) / n
    b = sum(p[2] for p in pixels) / n
    luma = r * 0.299 + g * 0.587 + b * 0.114
    bright = "幽暗" if luma < 55 else "微光" if luma < 110 else "柔和" if luma < 185 else "明亮"
    hi, lo = max(r, g, b), min(r, g, b)
    if hi - lo < 16:
        tone = "素净"
    elif b >= r and b >= g:
        tone = "蓝调"
    elif g >= r and g >= b:
        tone = "绿意"
    elif r > g > b:
        tone = "暖橙"
    else:
        tone = "暖调"
    hour = datetime.now().hour
    if 5 <= hour < 8:
        moment = "清晨"
    elif 8 <= hour < 11:
        moment = "上午"
    elif 11 <= hour < 14:
        moment = "正午"
    elif 14 <= hour < 17:
        moment = "午后"
    elif 17 <= hour < 19:
        moment = "黄昏"
    elif 19 <= hour < 23:
        moment = "夜晚"
    else:
        moment = "深夜"
    return f"{moment} · {bright}{tone}"


@app.post("/api/photos")
async def save_photo(file: UploadFile = File(...), caption: str = Form("")) -> dict:
    """存入深海：保存照片 → 现场算向量 → 立刻可被检索."""
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in PHOTO_EXTS:
        ext = ".jpg"
    name = f"dive_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}{ext}"
    dest = PHOTO_DIR / name
    try:
        dest.write_bytes(await file.read())
        text = ocr_image(dest)
        caption_text = (caption or "").strip()[:80] or _auto_caption(dest, text)
        return index.add_photo(dest, place="深海拾忆", caption=caption_text, ocr_text=text)
    except Exception:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(500, "这张照片没法沉入深海（解析失败）")


@app.delete("/api/photos/{name}")
async def delete_photo(name: str) -> dict:
    """把照片移出相册：先出索引，再移动到 photos/_deleted/，可手动恢复."""
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    safe = Path(name).name
    if safe in ("", ".", "..") or Path(name) != Path(safe):
        raise HTTPException(400, "文件名不合法")
    src = PHOTO_DIR / safe
    if not src.is_file():
        raise HTTPException(404, "这张照片不在相册里")
    trash = PHOTO_DIR / "_deleted"
    trash.mkdir(exist_ok=True)
    dest = trash / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe}"
    try:
        src.replace(dest)
    except OSError as exc:
        raise HTTPException(500, f"这张照片没能移出相册：{exc}")
    index.remove_photo(safe)
    return {"ok": True, "moved_to": f"photos/_deleted/{dest.name}"}


STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/photos", StaticFiles(directory=PHOTO_DIR), name="photos")
