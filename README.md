# 潜忆 Dive into Memory

> 不用翻相册，用一句话把照片捞回来。

记得那张照片里有什么，却记不住它存在哪、叫什么名字。潜忆让你用一句中文描述去找它——「去年冬天哈尔滨的冰雕」「猫趴在门边」「那天吃的饺子」。

照片全部留在你自己的电脑里，这里没有云端账号，也没有上传。

![主界面](docs/preview.jpg)

---

## 它凭什么能找到

两条通道同时工作：

- **画面语义**：用中文 CLIP（`OFA-Sys/chinese-clip-vit-base-patch16`）把每张照片和你的描述都编码成语义向量，比较的是「意思像不像」，而不是文件名里有没有这个词。搜「海边日落」，阴天拍的海滩也能被捞上来。
- **图中文字**：照片里的文字（招牌、包装、截图上的字）用 OCR 抽出来一起参与检索。所以搜「雪碧」能找到那瓶饮料的实拍，搜「薯片」能找到当时截的购物页面。

两个分数加权后排序，且对中文虚词、近义词做了扩展，避免「找猫」只匹配到写着「猫」的图。

![记忆舱](docs/cabin.jpg)

## 主要特性

- 中文自然语言检索，不需要打标签、不需要整理文件夹
- 拖一张图进页面就存入深海，现场算向量，立刻能被搜到
- 多账号 + 多档案，照片按账号隔离，一台电脑上几个人各用各的
- 深海界面：检索框、记忆舱、灯塔浏览都在一个页面里
- 完全本地运行，除了首次下载模型，不联网

## 快速开始

### Windows

1. 安装 Python 3.10 或更高版本（[python.org](https://www.python.org/downloads/)，安装时勾选 **Add Python to PATH**）
2. 把仓库下载到本地（路径尽量不含中文和空格）
3. 双击 **`启动潜忆.bat`**

脚本会依次完成：创建虚拟环境 → 安装依赖 → 下载中文语义模型（约 718MB，来自 hf-mirror 国内镜像）→ 打开浏览器。首次大约 5-15 分钟，取决于网速，全程不需要手动操作。

服务运行在 `http://127.0.0.1:8010`，那个最小化的命令行窗口就是服务本体，关掉即停止。

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python download_model.py
python -m uvicorn app:app --host 127.0.0.1 --port 8010
```

然后打开 `http://127.0.0.1:8010`。

## 换成你自己的照片

仓库里带了 18 张内置示例照片，打开就能直接试。换成自己的有三种方式：

- **页面存入**：在深海界面里点「存入」，选图、写一句文案（不写也行，会自动根据画面和图中文字生成），存完立刻能搜到。
- **批量导入**：把图片直接放进 `photos/` 文件夹，重启一次程序即可。建议同时在 `photos/metadata.json` 里补上日期、地点、文案——它们都会参与检索。
- **整库搬家**：想让照片存在别的位置，设置环境变量 `DIVE_PHOTO_DIR` 指向你的相册目录。

## 目录结构

```
app.py                 FastAPI 后端：上传、检索、静态页面
engine.py              语义编码 + OCR + 向量索引（含增量更新与缓存）
download_model.py      首次运行时下载中文 CLIP 模型
deep-sea.html          主界面（深海场景 + 检索 + 记忆舱 + 档案）
static/                经典列表版界面
photos/                照片与 metadata.json
models/                语义模型（首次启动自动下载，不进版本库）
.cache/                向量索引与 OCR 结果（自动生成，可随时删除重建）
启动潜忆.bat           Windows 一键启动
_start.ps1             启动细节：等端口就绪后打开浏览器
```

## 常见问题

**第一次启动卡在「正在加载中文语义模型」**
那是真的在加载 718MB 的模型，冷启动 30-90 秒是正常的。之后每次启动只需几秒。

**模型下载失败**
在项目根目录执行 `.venv\Scripts\python.exe download_model.py` 重试。它会走 hf-mirror.com 镜像；如果仍然不行，可以手动从 https://hf-mirror.com/OFA-Sys/chinese-clip-vit-base-patch16 下载 `pytorch_model.bin`、`config.json`、`preprocessor_config.json`、`vocab.txt` 放进 `models/chinese-clip-vit-base-patch16/`。

**搜出来的东西不太对**
语义检索吃的是「描述得具体」。比起「照片」这种词，试试「雨夜的十字路口」「桌上的台灯」。另外刚存入的照片如果文案是自动生成的，可以在记忆舱里补一句自己的描述，检索会准得多。

**端口 8010 被占用**
改 `启动潜忆.bat` 和 `_start.ps1` 里的端口号，两处要一致。

**想清空索引**
直接删掉 `.cache/` 文件夹，下次启动会重新编码所有照片。

## 隐私

- 照片、文案、向量索引全部存放在本机磁盘，不上传任何服务器。
- 除首次下载模型外，程序不发起任何网络请求。
- 没有账号体系、没有埋点、没有统计上报。
- 卸载就是把文件夹删掉，不会在系统里留下东西。

## 技术栈

FastAPI · Uvicorn · PyTorch · Transformers · Chinese-CLIP · RapidOCR · 原生 HTML/CSS/JS

## License

MIT
