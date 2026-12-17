from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError

from ashare.database import (
    Stock,
    StockPool,
    StockPoolItem,
    get_session,
    now_shanghai_naive,
)
from ashare.data.stock_service import normalize_stock_code


def create_stock_pool(
    name,
    description=None,
    pool_type="manual",
):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("股票池名称不能为空")
    name = name.strip()

    if not isinstance(pool_type, str) or pool_type not in {"manual", "system", "strategy"}:
        raise ValueError(f"不支持的股票池类型：{pool_type}")

    session = get_session()
    try:
        with session.begin():
            pool = StockPool(
                name=name,
                description=description,
                pool_type=pool_type,
                created_at=now_shanghai_naive(),
                updated_at=now_shanghai_naive(),
            )
            session.add(pool)
            session.flush()
            pool_id = pool.id

        return pool_id

    except IntegrityError as exc:
        raise ValueError(f"股票池名称已存在：{name}") from exc
    finally:
        session.close()


def add_stocks_to_pool(pool_id, codes, notes=None):
    if isinstance(codes, str):
        codes = [codes]
    normalized = list(dict.fromkeys(
        normalize_stock_code(code) for code in (codes or [])
    ))
    if not normalized:
        raise ValueError("股票代码列表不能为空")

    session = get_session()
    try:
        with session.begin():
            pool = session.get(StockPool, pool_id)
            if pool is None:
                raise ValueError(f"股票池不存在：{pool_id}")

            existing_stocks = set(
                session.scalars(
                    select(Stock.code).where(
                        Stock.code.in_(normalized)
                    )
                ).all()
            )

            missing = sorted(set(normalized) - existing_stocks)
            if missing:
                raise ValueError(
                    f"以下股票不在股票主表中：{missing}"
                )

            existing_members = set(
                session.scalars(
                    select(StockPoolItem.code).where(
                        StockPoolItem.pool_id == pool_id,
                        StockPoolItem.code.in_(normalized),
                    )
                ).all()
            )

            added = []
            for code in normalized:
                if code in existing_members:
                    continue

                session.add(StockPoolItem(
                    pool_id=pool_id,
                    code=code,
                    notes=notes,
                    added_at=now_shanghai_naive(),
                ))
                added.append(code)

            pool.updated_at = now_shanghai_naive()

        return {
            "requested": len(normalized),
            "added": len(added),
            "skipped": len(normalized) - len(added),
            "codes": added,
        }
    finally:
        session.close()


def remove_stocks_from_pool(pool_id, codes):
    if isinstance(codes, str):
        codes = [codes]
    normalized = list(dict.fromkeys(
        normalize_stock_code(code) for code in (codes or [])
    ))
    if not normalized:
        return {"removed": 0}

    session = get_session()
    try:
        with session.begin():
            pool = session.get(StockPool, pool_id)
            if pool is None:
                raise ValueError(f"股票池不存在：{pool_id}")

            result = session.execute(
                delete(StockPoolItem).where(
                    StockPoolItem.pool_id == pool_id,
                    StockPoolItem.code.in_(normalized),
                )
            )
            pool.updated_at = now_shanghai_naive()

        return {"removed": result.rowcount or 0}
    finally:
        session.close()


def get_stock_pool(pool_id):
    session = get_session()
    try:
        pool = session.get(StockPool, pool_id)
        if pool is None:
            return None

        members = session.scalars(
            select(StockPoolItem)
            .where(StockPoolItem.pool_id == pool_id)
            .order_by(StockPoolItem.code)
        ).all()

        stocks = {
            stock.code: stock
            for stock in session.scalars(
                select(Stock).where(
                    Stock.code.in_(
                        [item.code for item in members]
                    )
                )
            ).all()
        }

        return {
            "id": pool.id,
            "name": pool.name,
            "description": pool.description,
            "pool_type": pool.pool_type,
            "created_at": pool.created_at,
            "updated_at": pool.updated_at,
            "total_count": len(members),
            "stocks": [
                {
                    "code": item.code,
                    "name": stocks[item.code].name,
                    "market": stocks[item.code].market,
                    "industry": stocks[item.code].industry,
                    "added_at": item.added_at,
                    "notes": item.notes,
                }
                for item in members
                if item.code in stocks
            ],
        }
    finally:
        session.close()


def list_stock_pools():
    session = get_session()
    try:
        pools = session.scalars(
            select(StockPool).order_by(StockPool.id)
        ).all()

        return [
            {
                "id": pool.id,
                "name": pool.name,
                "description": pool.description,
                "pool_type": pool.pool_type,
                "total_count": len(pool.items),
                "created_at": pool.created_at,
                "updated_at": pool.updated_at,
            }
            for pool in pools
        ]
    finally:
        session.close()