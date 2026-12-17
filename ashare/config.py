
from pathlib import Path
import yaml


# 项目根目录
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 配置文件位置
# 配置文件位置：优先根目录，其次 config 目录
ROOT_CONFIG_FILE = PROJECT_ROOT / "config.yaml"
CONFIG_FILE = (
    ROOT_CONFIG_FILE
    if ROOT_CONFIG_FILE.exists()
    else PROJECT_ROOT / "config" / "config.yaml"
)


def load_config():
    """读取系统配置文件。"""

    if not CONFIG_FILE.exists():
        raise FileNotFoundError(
            f"找不到配置文件：{CONFIG_FILE}"
        )

    with open(CONFIG_FILE, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    if not isinstance(config, dict):
        raise ValueError("配置文件格式不正确")

    return config


def get_config_value(*keys, default=None):
    """按层级读取配置项。"""

    config = load_config()

    for key in keys:
        if not isinstance(config, dict) or key not in config:
            return default
        config = config[key]

    return config
