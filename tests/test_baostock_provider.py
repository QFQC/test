import pytest
import threading

from ashare.data.baostock_provider import BaostockProvider



class FakeResult:
    """模拟 Baostock ResultData 的多页行为。"""

    def __init__(
        self,
        pages,
        page_size=2000,
        next_mode="normal",
    ):
        self.pages = pages
        self.per_page_count = page_size
        self.cur_page_num = "1"
        self.error_code = "0"
        self.error_msg = ""
        self.data = pages[0]
        self.page_index = 0
        self.index = 0
        self.next_mode = next_mode
        self.next_calls = 0

    def next(self):
        if self.index < len(self.data):
            return True

        if len(self.data) < self.per_page_count:
            return False

        self.next_calls += 1

        # 只在第一次翻页时模拟异常。
        if self.next_calls == 1:
            if self.next_mode == "no_response":
                return False

            if self.next_mode == "error":
                self.error_code = "10001001"
                self.error_msg = "模拟分页网络错误"
                return False

            if self.next_mode == "empty":
                self.cur_page_num = str(
                    int(self.cur_page_num) + 1
                )
                self.data = []
                self.index = 0
                return False

        # 正常进入下一页。
        self.page_index += 1
        self.cur_page_num = str(
            int(self.cur_page_num) + 1
        )

        if self.page_index < len(self.pages):
            self.data = self.pages[self.page_index]
        else:
            self.data = []

        self.index = 0
        return bool(self.data)

    def get_row_data(self):
        row = self.data[self.index]
        self.index += 1
        return row



def make_rows(count):
    return [[str(i)] for i in range(count)]


def test_single_partial_page():
    """不足一页时应正常结束。"""

    result = FakeResult([make_rows(10)])

    rows = BaostockProvider()._fetch_all_rows(result)

    assert len(rows) == 10


def test_multiple_pages():
    """满页后成功取得下一页，应完整返回。"""

    result = FakeResult([
        make_rows(2000),
        make_rows(15),
    ])

    rows = BaostockProvider()._fetch_all_rows(result)

    assert len(rows) == 2015
    assert result.cur_page_num == "2"


def test_full_page_followed_by_empty_page():
    """满页后成功取得空白结束页，应正常结束。"""

    result = FakeResult(
        [make_rows(2000)],
        next_mode="empty",
    )

    rows = BaostockProvider()._fetch_all_rows(result)

    assert len(rows) == 2000
    assert result.cur_page_num == "2"


def test_full_page_next_page_no_response():
    """满页后没有收到下一页响应，必须报错。"""

    result = FakeResult(
        [make_rows(2000)],
        next_mode="no_response",
    )

    with pytest.raises(
        RuntimeError,
        match="分页完整性无法确认",
    ):
        BaostockProvider()._fetch_all_rows(result)


def test_full_page_next_page_server_error():
    """服务器返回分页错误码，必须报错。"""

    result = FakeResult(
        [make_rows(2000)],
        next_mode="error",
    )

    with pytest.raises(
        RuntimeError,
        match="分页请求失败",
    ):
        BaostockProvider()._fetch_all_rows(result)


def test_history_query_rejects_incomplete_pagination(monkeypatch):
    """分页失败时，完整行情接口不得返回部分 DataFrame。"""

    result = FakeResult(
        [make_rows(2000)],
        next_mode="no_response",
    )

    provider = BaostockProvider()
    provider.logged_in = True

    monkeypatch.setattr(
        "ashare.data.baostock_provider.bs.query_history_k_data_plus",
        lambda *args, **kwargs: result,
    )

    with pytest.raises(
        RuntimeError,
        match="分页完整性无法确认",
    ):
        provider.get_daily_history(
            "sh.600000",
            "2025-01-01",
            "2025-12-31",
        )
from types import SimpleNamespace

import importlib


def test_login_sets_socket_timeout_and_restores_default(monkeypatch):
    """登录期间设置超时，登录后恢复 Python 默认值。"""

    module = importlib.import_module(
        "ashare.data.baostock_provider"
    )

    provider = module.BaostockProvider()
    context = provider._get_socket_context()

    class FakeSocket:
        timeout = None

        def settimeout(self, value):
            self.timeout = value

        def close(self):
            pass

    fake_socket = FakeSocket()
    timeout_calls = []

    monkeypatch.setattr(
        module.socket,
        "getdefaulttimeout",
        lambda: 7.5,
    )

    monkeypatch.setattr(
        module.socket,
        "setdefaulttimeout",
        lambda value: timeout_calls.append(value),
    )

    monkeypatch.setattr(
        module.bs,
        "login",
        lambda: SimpleNamespace(
            error_code="0",
            error_msg="success",
        ),
    )

    monkeypatch.setattr(
        context,
        "default_socket",
        fake_socket,
        raising=False,
    )

    provider.login()

    assert provider.logged_in is True
    assert fake_socket.timeout == 30
    assert timeout_calls == [30, 7.5]


def test_login_failure_closes_socket_and_restores_state(monkeypatch):
    """登录失败时必须关闭 Socket 并清理状态。"""

    module = importlib.import_module(
        "ashare.data.baostock_provider"
    )

    provider = module.BaostockProvider()
    context = provider._get_socket_context()

    class FakeSocket:
        closed = False

        def close(self):
            self.closed = True

    fake_socket = FakeSocket()
    timeout_calls = []

    monkeypatch.setattr(
        module.socket,
        "getdefaulttimeout",
        lambda: None,
    )

    monkeypatch.setattr(
        module.socket,
        "setdefaulttimeout",
        lambda value: timeout_calls.append(value),
    )

    monkeypatch.setattr(
        module.bs,
        "login",
        lambda: SimpleNamespace(
            error_code="10001001",
            error_msg="模拟登录失败",
        ),
    )

    monkeypatch.setattr(
        context,
        "default_socket",
        fake_socket,
        raising=False,
    )

    with pytest.raises(RuntimeError, match="登录失败"):
        provider.login()

    assert fake_socket.closed is True
    assert context.default_socket is None
    assert provider.logged_in is False
    assert timeout_calls == [30, None]


def test_logout_closes_socket_even_when_logout_fails(monkeypatch):
    """退出请求失败时仍必须关闭 Socket。"""

    module = importlib.import_module(
        "ashare.data.baostock_provider"
    )

    provider = module.BaostockProvider()
    context = provider._get_socket_context()

    class FakeSocket:
        closed = False

        def close(self):
            self.closed = True

    fake_socket = FakeSocket()

    provider.logged_in = True

    monkeypatch.setattr(
        context,
        "default_socket",
        fake_socket,
        raising=False,
    )

    def fake_logout():
        raise OSError("模拟退出网络异常")

    monkeypatch.setattr(
        module.bs,
        "logout",
        fake_logout,
    )

    with pytest.raises(RuntimeError, match="退出过程异常"):
        provider.logout()

    assert fake_socket.closed is True
    assert context.default_socket is None
    assert provider.logged_in is False


def test_context_manager_preserves_original_exception(monkeypatch):
    """原始业务异常不能被退出异常覆盖。"""

    provider = BaostockProvider()

    def fake_login():
        provider.logged_in = True

    def fake_logout():
        raise RuntimeError("模拟退出异常")

    monkeypatch.setattr(provider, "login", fake_login)
    monkeypatch.setattr(provider, "logout", fake_logout)

    with pytest.raises(ValueError, match="原始业务异常"):
        with provider:
            raise ValueError("原始业务异常")

def test_three_pages_are_fetched_completely():
    """连续读取两次满页，再读取第三页，不得提前结束。"""

    result = FakeResult([
        make_rows(2000),
        make_rows(2000),
        make_rows(15),
    ])

    rows = BaostockProvider()._fetch_all_rows(result)

    assert len(rows) == 4015
    assert result.cur_page_num == "3"
    assert result.next_calls == 2


def test_context_manager_releases_lock_after_login_failure(monkeypatch):
    """登录失败后必须释放全局会话锁。"""

    provider1 = BaostockProvider()
    provider2 = BaostockProvider()

    def failed_login():
        raise RuntimeError("模拟登录失败")

    def successful_login():
        provider2.logged_in = True

    monkeypatch.setattr(provider1, "login", failed_login)
    monkeypatch.setattr(provider2, "login", successful_login)
    monkeypatch.setattr(provider2, "logout", lambda: None)

    with pytest.raises(RuntimeError, match="模拟登录失败"):
        provider1.__enter__()

    # 如果锁没有释放，这里会一直阻塞。
    with provider2:
        assert provider2.logged_in is True


def test_context_manager_releases_lock_after_normal_exit(monkeypatch):
    """正常退出后必须释放全局会话锁。"""

    provider1 = BaostockProvider()
    provider2 = BaostockProvider()

    monkeypatch.setattr(
        provider1,
        "login",
        lambda: setattr(provider1, "logged_in", True),
    )
    monkeypatch.setattr(
        provider1,
        "logout",
        lambda: setattr(provider1, "logged_in", False),
    )

    monkeypatch.setattr(
        provider2,
        "login",
        lambda: setattr(provider2, "logged_in", True),
    )
    monkeypatch.setattr(
        provider2,
        "logout",
        lambda: setattr(provider2, "logged_in", False),
    )

    with provider1:
        assert provider1.logged_in is True

    # 第一个会话退出后，第二个会话应能正常进入。
    with provider2:
        assert provider2.logged_in is True


def test_baostock_sessions_are_serialized(monkeypatch):
    """两个 Provider 不能同时使用 Baostock 全局会话。"""

    provider1 = BaostockProvider()
    provider2 = BaostockProvider()

    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()

    errors = []

    def first_login():
        provider1.logged_in = True
        first_entered.set()

        if not release_first.wait(timeout=5):
            raise TimeoutError("等待释放第一个会话超时")

    def second_login():
        provider2.logged_in = True
        second_entered.set()

    monkeypatch.setattr(provider1, "login", first_login)
    monkeypatch.setattr(provider1, "logout", lambda: None)

    monkeypatch.setattr(provider2, "login", second_login)
    monkeypatch.setattr(provider2, "logout", lambda: None)

    def run_provider(provider):
        try:
            with provider:
                pass
        except BaseException as exc:
            errors.append(exc)

    thread1 = threading.Thread(
        target=run_provider,
        args=(provider1,),
    )
    thread2 = threading.Thread(
        target=run_provider,
        args=(provider2,),
    )

    try:
        thread1.start()

        assert first_entered.wait(timeout=2)

        thread2.start()

        # 第一个会话仍未退出，第二个不得进入。
        assert not second_entered.wait(timeout=0.3)

    finally:
        release_first.set()

        thread1.join(timeout=5)
        thread2.join(timeout=5)

    assert not thread1.is_alive()
    assert not thread2.is_alive()
    assert second_entered.is_set()
    assert errors == []



def test_stock_basic_query_retries_transient_transport_failure(monkeypatch):
    import ashare.data.baostock_provider as module

    provider = BaostockProvider()
    provider.logged_in = True
    calls = []

    result = FakeResult([[ "sh.600000" ]], page_size=2000)
    result.fields = ["code"]

    def query_stock_basic(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise OSError("temporary socket failure")
        return result

    monkeypatch.setattr(module.bs, "query_stock_basic", query_stock_basic)
    monkeypatch.setattr(provider, "_close_connection", lambda: None)
    monkeypatch.setattr(provider, "login", lambda: setattr(provider, "logged_in", True))
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    monkeypatch.setenv("STOCK1_PROVIDER_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("STOCK1_PROVIDER_RETRY_BASE_SECONDS", "0.1")

    frame = provider.query_stock_basic()

    assert calls == [{"code": "", "code_name": ""}] * 2
    assert frame.to_dict("records") == [{"code": "sh.600000"}]


def test_query_retry_reconnects_after_provider_error_code(monkeypatch):
    import ashare.data.baostock_provider as module
    from types import SimpleNamespace

    provider = BaostockProvider()
    provider.logged_in = True
    calls = []

    good = FakeResult([[["sh.600000"]]], page_size=2000)
    good.fields = ["code"]

    def query_stock_basic(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            return SimpleNamespace(
                error_code="10001001",
                error_msg="temporary provider error",
            )
        return good

    monkeypatch.setattr(module.bs, "query_stock_basic", query_stock_basic)
    monkeypatch.setattr(provider, "_close_connection", lambda: None)
    monkeypatch.setattr(provider, "login", lambda: setattr(provider, "logged_in", True))
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    monkeypatch.setenv("STOCK1_PROVIDER_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("STOCK1_PROVIDER_RETRY_BASE_SECONDS", "0.1")

    frame = provider.query_stock_basic()

    assert len(calls) == 2
    assert frame.iloc[0]["code"] == "sh.600000"



def test_all_market_snapshot_uses_supported_sdk_api_and_normalizes_fields(
    monkeypatch,
):
    import ashare.data.baostock_provider as module

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus",
        "pctChg", "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM", "isST",
    ]
    values = [[
        "2026-12-16", "sh.600000", "10", "11", "9", "10.5", "10",
        "1000", "10500", "3", "1.2", "1", "5", "10", "1.5",
        "2", "0.5", "0",
    ]]
    result = FakeResult([values], page_size=2000)
    result.fields = fields
    calls = []

    monkeypatch.setattr(
        module.bs,
        "query_daily_history_k_AStock",
        lambda **kwargs: calls.append(kwargs) or result,
        raising=False,
    )
    provider = BaostockProvider()
    provider.logged_in = True

    frame = provider.get_daily_market_snapshot("2026-12-16")

    assert calls == [{"date": "2026-12-16"}]
    assert frame.loc[0, "code"] == "sh600000"
    assert frame.loc[0, "trade_date"].isoformat() == "2026-12-16"
    assert frame.loc[0, "pe_ttm"] == 10
    assert frame.loc[0, "pb_mrq"] == 1.5
    assert frame.loc[0, "is_st"] == 0
    assert frame.loc[0, "adjust_type"] == "none"


def test_all_market_snapshot_normalizes_blank_turnover_for_suspended_rows(
    monkeypatch,
):
    import ashare.data.baostock_provider as module

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus",
        "pctChg", "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM", "isST",
    ]
    row = [
        "2026-12-16", "sh.600000", "10", "10", "10", "10", "10",
        "", "", "3", "", "0", "0", "10", "1.5", "2", "0.5", "0",
    ]
    result = FakeResult([[row]], page_size=2000)
    result.fields = fields
    monkeypatch.setattr(
        module.bs,
        "query_daily_history_k_AStock",
        lambda **kwargs: result,
        raising=False,
    )
    provider = BaostockProvider()
    provider.logged_in = True

    frame = provider.get_daily_market_snapshot("2026-12-16")

    assert frame.loc[0, "volume"] == 0
    assert frame.loc[0, "amount"] == 0
    assert frame.loc[0, "tradestatus"] == 0


@pytest.mark.parametrize(
    "tradestatus,volume,amount",
    [
        ("1", "", ""),
        ("1", "", "0"),
        ("1", "100", ""),
        ("0", "", "10"),
        ("0", "10", ""),
        ("1", "-1", "10"),
        ("1", "10", "-1"),
    ],
)
def test_all_market_snapshot_rejects_invalid_turnover(
    monkeypatch, tradestatus, volume, amount
):
    import ashare.data.baostock_provider as module

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus",
        "pctChg", "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM", "isST",
    ]
    row = [
        "2026-12-16", "sh.600000", "10", "10", "10", "10", "10",
        volume, amount, "3", "", tradestatus, "0", "10", "1.5",
        "2", "0.5", "0",
    ]
    result = FakeResult([[row]], page_size=2000)
    result.fields = fields
    monkeypatch.setattr(
        module.bs,
        "query_daily_history_k_AStock",
        lambda **kwargs: result,
        raising=False,
    )
    provider = BaostockProvider()
    provider.logged_in = True

    with pytest.raises(ValueError, match="成交量|成交额"):
        provider.get_daily_market_snapshot("2026-12-16")


def test_all_market_snapshot_rejects_response_for_another_date(monkeypatch):
    import ashare.data.baostock_provider as module

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus",
        "pctChg", "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM", "isST",
    ]
    values = [
        "2026-12-15", "sh.600000", "10", "11", "9", "10.5", "10",
        "1000", "10500", "3", "1.2", "1", "5", "10", "1.5",
        "2", "0.5", "0",
    ]
    result = FakeResult([[values]], page_size=2000)
    result.fields = fields
    monkeypatch.setattr(
        module.bs,
        "query_daily_history_k_AStock",
        lambda **kwargs: result,
        raising=False,
    )
    provider = BaostockProvider()
    provider.logged_in = True

    with pytest.raises(ValueError, match="日期与请求日期不一致"):
        provider.get_daily_market_snapshot("2026-12-16")

def test_history_normalizes_blank_turnover_only_for_suspended_rows(monkeypatch):
    """仅停牌且成交量/成交额同时缺失时，才标准化为零。"""
    import ashare.data.baostock_provider as module

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg",
    ]
    rows = [
        ["2022-05-25", "sh.600006", "6.0", "6.0", "6.0", "6.0",
         "6.0", "", "", "2", "", "0", ""],
        ["2022-05-26", "sh.600006", "6.0", "6.0", "6.0", "6.0",
         "6.0", "100", "600", "2", "0.1", "1", "0"],
    ]
    result = FakeResult([rows], page_size=2000)
    result.fields = fields

    monkeypatch.setattr(
        module.bs,
        "query_history_k_data_plus",
        lambda *args, **kwargs: result,
    )
    provider = BaostockProvider()
    provider.logged_in = True

    frame = provider.get_daily_history(
        "sh.600006", "2022-05-25", "2022-05-26"
    )

    suspended = frame.loc[frame["tradestatus"] == 0].iloc[0]
    traded = frame.loc[frame["tradestatus"] == 1].iloc[0]
    assert suspended["volume"] == 0
    assert suspended["amount"] == 0
    assert traded["volume"] == 100
    assert traded["amount"] == 600


@pytest.mark.parametrize(
    "tradestatus,volume,amount",
    [
        ("1", "", "0"),
        ("1", "100", ""),
        ("0", "", "10"),
        ("0", "10", ""),
        ("1", "-1", "10"),
    ],
)
def test_history_rejects_invalid_turnover_outside_suspended_blank_pair(
    monkeypatch, tradestatus, volume, amount
):
    """正常交易日缺失、停牌日单字段缺失和负成交量必须拒绝。"""
    import ashare.data.baostock_provider as module

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg",
    ]
    row = [
        "2022-05-25", "sh.600006", "6.0", "6.0", "6.0", "6.0",
        "6.0", volume, amount, "2", "0.1", tradestatus, "0",
    ]
    result = FakeResult([[row]], page_size=2000)
    result.fields = fields
    monkeypatch.setattr(
        module.bs,
        "query_history_k_data_plus",
        lambda *args, **kwargs: result,
    )
    provider = BaostockProvider()
    provider.logged_in = True

    with pytest.raises(ValueError, match="成交量数据异常|成交额数据异常"):
        provider.get_daily_history(
            "sh.600006", "2022-05-25", "2022-05-25"
        )


@pytest.mark.parametrize("tradestatus", ["", "2", "-1"])
def test_history_rejects_invalid_trading_status(monkeypatch, tradestatus):
    import ashare.data.baostock_provider as module

    fields = [
        "date", "code", "open", "high", "low", "close", "preclose",
        "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg",
    ]
    row = [
        "2022-05-25", "sh.600006", "6.0", "6.0", "6.0", "6.0",
        "6.0", "100", "600", "2", "0.1", tradestatus, "0",
    ]
    result = FakeResult([[row]], page_size=2000)
    result.fields = fields
    monkeypatch.setattr(
        module.bs,
        "query_history_k_data_plus",
        lambda *args, **kwargs: result,
    )
    provider = BaostockProvider()
    provider.logged_in = True

    with pytest.raises(ValueError, match="交易状态数据异常"):
        provider.get_daily_history(
            "sh.600006", "2022-05-25", "2022-05-25"
        )

