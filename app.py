"""潜忆 Dive into Memory — 极简语义检索原型后端."""

import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

import db
from engine import PHOTO_DIR, PHOTO_EXTS, ROOT, ClipEngine, PhotoIndex, ocr_image

STATIC_DIR = ROOT / "static"
index: PhotoIndex | None = None

# 建表（幂等）：首次启动自动创建 data/qianyi.db
db.init_db()

# 登录态 Cookie 名
COOKIE_NAME = "qianyi_token"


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


class AuthRequest(BaseModel):
    username: str
    password: str


def _set_login_cookie(response: Response, request: Request, token: str) -> None:
    """下发 Cookie：httponly + lax；https 下自动加 secure."""
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=db.SESSION_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def _current_user(request: Request) -> dict:
    """鉴权依赖：Cookie 里的 token 有效才放行，否则 401."""
    user = db.get_session_user(request.cookies.get(COOKIE_NAME, ""))
    if user is None:
        raise HTTPException(401, "先报上代号")
    return user


@app.post("/api/auth/register")
def register(req: AuthRequest, request: Request, response: Response) -> dict:
    """注册：代号 2–24 位中英文/数字/下划线，密钥至少 4 位."""
    username = (req.username or "").strip()
    if not db.valid_username(username):
        raise HTTPException(400, "代号需为 2–24 位中英文、数字或下划线")
    if len(req.password or "") < 4:
        raise HTTPException(400, "密钥至少 4 位")
    if db.get_user(username) is not None:
        raise HTTPException(409, "这个代号已经有人下潜过了")
    try:
        user_id = db.create_user(username, req.password)
    except sqlite3.IntegrityError:
        # 并发注册同名时兜底
        raise HTTPException(409, "这个代号已经有人下潜过了")
    # 新账号自带一个「生活」档案，跨设备登录时列表不会是空的
    db.ensure_profile(user_id, db.DEFAULT_PROFILE)
    token = db.create_session(user_id)
    _set_login_cookie(response, request, token)
    return {"username": username, "token": token}


@app.post("/api/auth/login")
def login(req: AuthRequest, request: Request, response: Response) -> dict:
    """登录：成功返回 username + token，并写入 Cookie."""
    username = (req.username or "").strip()
    row = db.get_user(username)
    if row is None or not db.verify_password(req.password or "", row["salt"], row["pass_hash"]):
        raise HTTPException(401, "代号或密钥不对")
    token = db.create_session(int(row["id"]))
    _set_login_cookie(response, request, token)
    return {"username": row["username"], "token": token}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response) -> dict:
    """退出：删掉当前 token 并清 Cookie."""
    token = request.cookies.get(COOKIE_NAME, "")
    if token:
        db.delete_session(token)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: dict = Depends(_current_user)) -> dict:
    """当前登录用户."""
    return {"username": user["username"]}


@app.get("/")
def homepage() -> FileResponse:
    """深海场景即主界面：检索输入框直接嵌在深海画面里."""
    return FileResponse(ROOT / "deep-sea.html")


@app.get("/classic")
def classic() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


def _visible_photos(items: list, owners: dict, user_id: int) -> list:
    """按归属过滤：只留自己的 + 无归属的历史照片，并给每条带上 profile."""
    out = []
    for item in items:
        rec = owners.get(item.get("file", ""))
        if rec is None:
            # 没登记的属于历史老照片：谁都能看，归「生活」
            item["profile"] = db.DEFAULT_PROFILE
            out.append(item)
        elif rec["user_id"] == user_id:
            item["profile"] = rec["profile"]
            out.append(item)
    return out


@app.get("/api/library")
def library(user: dict = Depends(_current_user)) -> dict:
    """只返回「当前用户自己的」+「无归属的历史照片」；别人的不返回，每条带 profile."""
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    owners = db.get_all_owners()
    photos = _visible_photos(index.library(), owners, int(user["id"]))
    return {"total": len(photos), "photos": photos}


@app.post("/api/search")
def search(req: SearchRequest, user: dict = Depends(_current_user)) -> dict:
    """检索同样要认人：只返回自己的 + 无归属的，别人的一律不露面."""
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    query = req.query.strip()
    if not query:
        raise HTTPException(400, "请输入想找的画面")
    data = index.search(query, top_k=max(1, min(req.top_k, 50)))
    owners = db.get_all_owners()
    results = _visible_photos(data.get("results", []), owners, int(user["id"]))
    data["results"] = results
    data["total"] = len(results)
    # 前端未使用这两个计数，且会泄露他人照片的命中数量，直接不返回
    data.pop("pool_size", None)
    data.pop("ocr_hits", None)
    return data


# —— 档案（分类）：跟着账号走，换设备登录也在 ——

class ProfileRequest(BaseModel):
    name: str = ""        # 新建时必填；改名时路径里已经带了旧名，可以只传 new_name
    new_name: str = ""


@app.get("/api/profiles")
def profiles(user: dict = Depends(_current_user)) -> dict:
    """取当前用户全部档案名."""
    return {"profiles": db.list_profiles(int(user["id"]))}


@app.post("/api/profiles")
def create_profile(req: ProfileRequest, user: dict = Depends(_current_user)) -> dict:
    """新建档案（重名不报错，直接返回现有列表）."""
    name = (req.name or "").strip()
    if not name or len(name) > 24:
        raise HTTPException(400, "档案名要 1–24 个字")
    db.ensure_profile(int(user["id"]), name)
    return {"profiles": db.list_profiles(int(user["id"]))}


@app.patch("/api/profiles/{name}")
def rename_profile(name: str, req: ProfileRequest, user: dict = Depends(_current_user)) -> dict:
    """档案改名；照片会跟着走."""
    new_name = (req.new_name or "").strip()
    if not new_name or len(new_name) > 24:
        raise HTTPException(400, "档案名要 1–24 个字")
    if not db.rename_profile(int(user["id"]), name, new_name):
        raise HTTPException(400, "改不了：「生活」不能改名，或新名字已经存在")
    return {"profiles": db.list_profiles(int(user["id"]))}


@app.delete("/api/profiles/{name}")
def remove_profile(name: str, user: dict = Depends(_current_user)) -> dict:
    """删档案：照片不删，退回「生活」."""
    if name == db.DEFAULT_PROFILE:
        raise HTTPException(400, "「生活」是兜底档案，不能删")
    moved = db.delete_profile(int(user["id"]), name)
    return {"profiles": db.list_profiles(int(user["id"])), "moved": moved}


class ProfileSyncItem(BaseModel):
    file: str
    profile: str


class ProfileSyncRequest(BaseModel):
    items: list[ProfileSyncItem] = []


@app.post("/api/profiles/sync")
def sync_profiles(req: ProfileSyncRequest, user: dict = Depends(_current_user)) -> dict:
    """老设备把本地分类推上服务器：只动属于自己的照片，逐条记."""
    moved = 0
    for item in req.items[:500]:
        name = (item.profile or "").strip()
        if not name:
            continue
        if db.set_photo_profile(int(user["id"]), item.file, name):
            moved += 1
    return {"moved": moved, "profiles": db.list_profiles(int(user["id"]))}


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
async def save_photo(file: UploadFile = File(...), caption: str = Form(""),
                     profile: str = Form(""), user: dict = Depends(_current_user)) -> dict:
    """存入深海：保存照片 → 现场算向量 → 立刻可被检索 → 登记归属与档案."""
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    profile_name = (profile or "").strip()[:24] or db.DEFAULT_PROFILE
    ext = Path(file.filename or "").suffix.lower()
    if ext not in PHOTO_EXTS:
        ext = ".jpg"
    name = f"dive_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}{ext}"
    dest = PHOTO_DIR / name
    try:
        dest.write_bytes(await file.read())
        text = ocr_image(dest)
        caption_text = (caption or "").strip()[:80] or _auto_caption(dest, text)
        result = index.add_photo(dest, place="深海拾忆", caption=caption_text, ocr_text=text)
        db.set_photo_owner(result.get("filename", name), user["id"], caption_text, text, profile_name)
        db.ensure_profile(int(user["id"]), profile_name)
        result["profile"] = profile_name
        return result
    except Exception:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(500, "这张照片没法沉入深海（解析失败）")


@app.delete("/api/photos/{name}")
async def delete_photo(name: str, user: dict = Depends(_current_user)) -> dict:
    """彻底删除一张照片：鉴权 → 删文件 → 删索引 → 删归属记录."""
    if index is None:
        raise HTTPException(503, "索引尚未就绪")
    safe = Path(name).name
    if safe in ("", ".", "..") or Path(name) != Path(safe):
        raise HTTPException(400, "文件名不合法")
    src = PHOTO_DIR / safe
    if not src.is_file():
        raise HTTPException(404, "这张照片不在相册里")
    owner = db.get_owner(safe)
    # 无归属的是历史老照片，允许任何登录用户删除
    if owner is not None and int(owner["user_id"]) != int(user["id"]):
        raise HTTPException(403, "这不是你的照片")
    try:
        src.unlink()
    except OSError as exc:
        raise HTTPException(500, f"这张照片没能删掉：{exc}")
    index.remove_photo(safe)
    db.delete_photo_owner(safe)
    print(f"[删除] 用户={user['username']} 文件={safe}", flush=True)
    return {"ok": True, "deleted": safe}


STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/photos", StaticFiles(directory=PHOTO_DIR), name="photos")
