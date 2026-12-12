"""开发者在这里选择模型。留空表示这次不调用模型。"""

import os
from pathlib import Path

# 模型名，例如 deepseek-flash。由开发者修改，不写死。
MODEL_NAME = ""
# 接口地址，例如 https://api.deepseek.com 。由开发者修改。
MODEL_BASE_URL = ""
# 密钥优先放环境变量 CODEINTEL_MODEL_API_KEY，或放在同目录 .env，不要提交到仓库。
MODEL_API_KEY = ""


def _env_file() -> dict[str, str]:
    """读取同目录 .env。已有环境变量不覆盖。"""
    path = Path(__file__).with_name(".env")
    if not path.is_file():
        return {}
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        found[key.strip()] = value.strip().strip('"').strip("'")
    return found


def chosen_model() -> dict:
    """环境变量优先，其次同目录 .env，最后是上面的空值。"""
    file_values = _env_file()
    return {
        "name": os.environ.get("CODEINTEL_MODEL_NAME") or file_values.get("MODEL_NAME") or MODEL_NAME,
        "base_url": (
            os.environ.get("CODEINTEL_MODEL_BASE_URL") or file_values.get("MODEL_BASE_URL") or MODEL_BASE_URL
        ).rstrip("/"),
        "api_key": os.environ.get("CODEINTEL_MODEL_API_KEY") or file_values.get("MODEL_API_KEY") or MODEL_API_KEY,
    }


def model_is_set() -> bool:
    """三项都有值时才允许调用模型。"""
    settings = chosen_model()
    return bool(settings["name"] and settings["base_url"] and settings["api_key"])
