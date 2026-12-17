import sys
import tempfile
from pathlib import Path

import pytest
import yaml


# 确保项目根目录进入 Python 模块搜索路径。
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import ashare.config as app_config


# 所有使用全局 SessionLocal 的测试统一使用临时数据库。
TEST_ROOT = Path(tempfile.mkdtemp(prefix="ashare_pytest_"))
TEST_DB = TEST_ROOT / "ashare_test.db"
TEST_CONFIG = TEST_ROOT / "config.yaml"

TEST_CONFIG.write_text(
    yaml.safe_dump(
        {
            "database": {
                "type": "sqlite",
                "path": str(TEST_DB),
            }
        },
        allow_unicode=True,
    ),
    encoding="utf-8",
)

# 在测试模块导入 ashare.database 之前替换配置路径。
app_config.CONFIG_FILE = TEST_CONFIG


@pytest.fixture(autouse=True)
def reset_global_test_database():
    """每个测试开始前重建隔离数据库。"""
    from ashare.database import Base, engine

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    yield
