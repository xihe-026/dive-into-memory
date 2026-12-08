"""首次运行时自动下载中文语义模型（约 718MB）。

用法：
    python download_model.py          已存在则跳过
    python download_model.py --force  强制重新校验并补齐

国内网络默认走 hf-mirror.com 镜像，镜像不通时自动改用官方源重试。
两者都不需要代理。
"""

import os
import subprocess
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


MIRROR = "https://hf-mirror.com"
OFFICIAL = "https://huggingface.co"


def main() -> int:
    force = "--force" in sys.argv

    if not force and model_ready():
        print(f"[模型] 已就绪：{MODEL_DIR}")
        return 0

    # 用户自己设了 HF_ENDPOINT 就只用它，否则先试国内镜像
    user_endpoint = os.environ.get("HF_ENDPOINT")
    endpoint = user_endpoint or MIRROR
    failed_over = os.environ.get("DIVE_MODEL_FALLBACK") == "1"
    os.environ["HF_ENDPOINT"] = endpoint

    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        print("[模型] 缺少 huggingface_hub，请先执行：")
        print("       python -m pip install huggingface_hub")
        return 1

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[模型] 正在下载中文语义模型（约 718MB），请保持网络畅通…")
    print(f"[模型] 来源：{endpoint}")
    print(f"[模型] 目标：{MODEL_DIR}")

    try:
        snapshot_download(
            repo_id=REPO_ID,
            local_dir=str(MODEL_DIR),
            allow_patterns=FILES,
        )
    except Exception as exc:
        print(f"[模型] 下载失败：{exc}")
        # 镜像不通时自动换官方源重试一次（子进程，避免模块缓存）
        if not user_endpoint and not failed_over:
            print(f"[模型] 改用官方源 {OFFICIAL} 重试一次…")
            env = os.environ.copy()
            env["DIVE_MODEL_FALLBACK"] = "1"
            env["HF_ENDPOINT"] = OFFICIAL
            code = subprocess.call([sys.executable, str(Path(__file__).resolve()), "--force"], env=env)
            if code == 0 and model_ready():
                print("[模型] 下载完成。")
                return 0
        print("[模型] 可手动下载后放入上述目录：")
        print(f"       {endpoint}/{REPO_ID}/tree/main")
        print("       至少需要 config.json、preprocessor_config.json、vocab.txt、pytorch_model.bin")
        return 1

    if not model_ready():
        print("[模型] 下载不完整，缺少可用的 pytorch_model.bin。")
        return 1

    print("[模型] 下载完成。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
