
from sqlalchemy import inspect, text
from ashare.database import engine


def inspect_database():
    """检查现有SQLite数据库结构和数据量。"""

    inspector = inspect(engine)

    print("=" * 60)
    print("A股量化数据库检查报告")
    print("=" * 60)

    print("\n数据库位置：")
    print(engine.url.database)

    tables = inspector.get_table_names()

    print("\n当前数据表：")
    if not tables:
        print("暂时没有数据表")
        return

    with engine.connect() as conn:
        for table in tables:
            print("\n" + "-" * 50)
            print(f"数据表：{table}")

            # 查看字段
            columns = inspector.get_columns(table)

            print("字段结构：")

            for col in columns:
                print(
                    f"  {col['name']:<22}"
                    f"类型：{col['type']}"
                    f"  可空：{col['nullable']}"
                )

            # 查看数据量
            count = conn.execute(
                text(f'SELECT COUNT(*) FROM "{table}"')
            ).scalar_one()

            print(f"记录数量：{count}")

            # 查看主键
            pk = inspector.get_pk_constraint(table)

            print("主键：", pk.get("constrained_columns"))

            # 查看索引
            indexes = inspector.get_indexes(table)

            print("索引：")

            for index in indexes:
                print(
                    " ",
                    index["name"],
                    index["column_names"]
                )

    print("\n数据库检查完成！")


if __name__ == "__main__":
    inspect_database()
