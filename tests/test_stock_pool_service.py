import pytest

from ashare.data.stock_pool_service import (
    add_stocks_to_pool,
    create_stock_pool,
    get_stock_pool,
    remove_stocks_from_pool,
)
from ashare.database import Stock, get_session


def _seed_stocks():
    session = get_session()
    try:
        with session.begin():
            session.add_all([
                Stock(code="sh600000", name="浦发银行", market="sh", listing_status="listed"),
                Stock(code="sz000001", name="平安银行", market="sz", listing_status="listed"),
            ])
    finally:
        session.close()


def test_stock_pool_add_single_code_and_skip_duplicate_membership():
    _seed_stocks()
    pool_id = create_stock_pool("  测试股票池  ")
    first = add_stocks_to_pool(pool_id, "sh.600000")
    second = add_stocks_to_pool(pool_id, ["sh600000", "sz000001"])

    assert first["added"] == 1
    assert second["added"] == 1
    assert second["skipped"] == 1
    pool = get_stock_pool(pool_id)
    assert pool["name"] == "测试股票池"
    assert pool["total_count"] == 2


def test_stock_pool_add_is_atomic_when_a_code_is_missing():
    _seed_stocks()
    pool_id = create_stock_pool("原子性测试")
    with pytest.raises(ValueError, match="不在股票主表"):
        add_stocks_to_pool(pool_id, ["sh600000", "sz999999"])
    assert get_stock_pool(pool_id)["total_count"] == 0


def test_stock_pool_remove_accepts_single_code():
    _seed_stocks()
    pool_id = create_stock_pool("删除测试")
    add_stocks_to_pool(pool_id, ["sh600000", "sz000001"])
    result = remove_stocks_from_pool(pool_id, "sh600000")
    assert result["removed"] == 1
    assert get_stock_pool(pool_id)["total_count"] == 1


@pytest.mark.parametrize("name,pool_type", [
    (None, "manual"),
    ("", "manual"),
    ("有效名称", "unknown"),
])
def test_stock_pool_rejects_invalid_creation_parameters(name, pool_type):
    with pytest.raises(ValueError):
        create_stock_pool(name, pool_type=pool_type)


def test_stock_pool_rejects_empty_addition():
    _seed_stocks()
    pool_id = create_stock_pool("空代码测试")
    with pytest.raises(ValueError, match="代码列表不能为空"):
        add_stocks_to_pool(pool_id, [])
