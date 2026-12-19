from ashare.database import create_database_engine


def test_sqlite_path_remains_supported(tmp_path):
    engine = create_database_engine(tmp_path / "app.db")
    try:
        assert engine.dialect.name == "sqlite"
    finally:
        engine.dispose()


def test_mysql_url_creates_mysql_engine_without_connecting():
    engine = create_database_engine(
        "mysql+pymysql://stock:secret@127.0.0.1:3306/stock1"
    )
    try:
        assert engine.dialect.name == "mysql"
        assert engine.url.drivername == "mysql+pymysql"
    finally:
        engine.dispose()
