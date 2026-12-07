"""首次运行时自动下载中文语义模型（约 718MB）。

用法：
    python download_model.py          已存在则跳过
    python download_model.py --force  强制重新校验并补齐

国内网络默认走 hf-mirror.com 镜像，无需配置代理。
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL_DIR = ROOT / "models" / "chinese-clip-vit-base-patch16"
REPO_ID = "OFA-Sys/chinese-clip-vit-base-patch16"

FILES = [
    "config.json",
    "preprocessor_config.json",
    "vocab.txt",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "pytorch_model.bin",
]

MIN_BIN_SIZE = 100 * 1024 * 1024


def model_ready() -> bool:
    core = MODEL_DIR / "pytorch_model.bin"
    return core.exists() and core.stat().st_size > MIN_BIN_SIZE


def main() -> int:
    force = "--force" in sys.argv

    if not force and model_ready():
        print(f"[模型] 已就绪：{MODEL_DIR}")
        return 0

    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        print("[模型] 缺少 huggingface_hub，请先执行：")
        print("       python -m pip install huggingface_hub")
        return 1

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    print("[模型] 首次运行，正在下载中文语义模型（约 718MB），请保持网络畅通…")
    print(f"[模型] 镜像：{os.environ['HF_ENDPOINT']}")
    print(f"[模型] 目标：{MODEL_DIR}")

    try:
        snapshot_download(
            repo_id=REPO_ID,
            local_dir=str(MODEL_DIR),
            allow_patterns=FILES,
        )
    except Exception as exc:
        print(f"[模型] 下载失败：{exc}")
        print("[模型] 可手动下载后放入上述目录：")
        print(f"       https://hf-mirror.com/{REPO_ID}/tree/main")
        print("       至少需要 config.json、preprocessor_config.json、vocab.txt、pytorch_model.bin")
        return 1

    if not model_ready():
        print("[模型] 下载不完整，缺少可用的 pytorch_model.bin。")
        return 1

    print("[模型] 下载完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
