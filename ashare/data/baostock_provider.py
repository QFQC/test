
import importlib
import os
import socket
import threading
import time

from datetime import datetime

import baostock as bs
import pandas as pd


# Baostock 使用进程级全局 Socket。
# 登录期间保护默认超时设置，避免多个 Provider 同时修改它。
_LOGIN_LOCK = threading.Lock()
_SESSION_LOCK = threading.Lock()


class BaostockProvider:
    """Baostock 沪深股票历史日线数据适配器。"""

    SOURCE = "baostock"
    ADJUST_TYPE = "qfq"

    SOCKET_TIMEOUT_SECONDS = 30
    DEFAULT_PAGE_SIZE = 2000

    FIELDS = (
        "date,code,open,high,low,close,preclose,"
        "volume,amount,adjustflag,turn,tradestatus,pctChg"
    )

    NUMERIC_COLUMNS = [
        "open", "high", "low", "close", "preclose",
        "volume", "amount", "turn", "pctChg"
    ]

    def __init__(self):
        self.logged_in = False

    @staticmethod
    def _get_socket_context():
        """获取 Baostock 实际使用的全局 Socket 上下文。"""

        socket_module = importlib.import_module(
            "baostock.util.socketutil"
        )

        return socket_module.context

    @classmethod
    def _close_connection(cls):
        """尽可能关闭连接并清理 Baostock 全局状态。"""

        context = cls._get_socket_context()
        current_socket = getattr(
            context, "default_socket", None
        )

        if current_socket is not None:
            try:
                current_socket.close()
            except Exception:
                pass

        context.default_socket = None

        if hasattr(context, "user_id"):
            context.user_id = None

    def login(self):
        """登录 Baostock，并设置实际连接的超时时间。"""

        if self.logged_in:
            return

        with _LOGIN_LOCK:
            old_timeout = socket.getdefaulttimeout()

            try:
                # 新建的 Baostock Socket 将继承此超时时间。
                socket.setdefaulttimeout(
                    self.SOCKET_TIMEOUT_SECONDS
                )

                result = bs.login()

            except Exception as exc:
                self._close_connection()

                raise RuntimeError(
                    f"Baostock 登录过程异常：{exc}"
                ) from exc

            finally:
                # 恢复 Python 进程原来的默认超时设置。
                socket.setdefaulttimeout(old_timeout)

            if result.error_code != "0":
                self._close_connection()

                raise RuntimeError(
                    f"Baostock 登录失败："
                    f"{result.error_code} {result.error_msg}"
                )

            context = self._get_socket_context()
            current_socket = getattr(
                context, "default_socket", None
            )

            if current_socket is None:
                self._close_connection()

                raise RuntimeError(
                    "Baostock 登录成功，但没有取得有效 Socket"
                )

            try:
                current_socket.settimeout(
                    self.SOCKET_TIMEOUT_SECONDS
                )
            except Exception as exc:
                self._close_connection()

                raise RuntimeError(
                    f"Baostock Socket 超时设置失败：{exc}"
                ) from exc

            self.logged_in = True

    def logout(self):
        """退出 Baostock，并确保清理实际连接。"""

        logout_error = None

        try:
            if self.logged_in:
                result = bs.logout()

                if (
                    result is not None
                    and result.error_code != "0"
                ):
                    logout_error = RuntimeError(
                        f"Baostock 退出失败："
                        f"{result.error_code} "
                        f"{result.error_msg}"
                    )

        except Exception as exc:
            logout_error = exc

        finally:
            self._close_connection()
            self.logged_in = False

        if logout_error is not None:
            raise RuntimeError(
                f"Baostock 退出过程异常：{logout_error}"
            ) from logout_error

    @staticmethod
    def _get_page_number(result):
        """统一获取当前页码。"""

        try:
            return int(result.cur_page_num)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f"Baostock 返回无效分页页码："
                f"{result.cur_page_num!r}"
            ) from exc

    def _fetch_all_rows(self, result):
        """
        读取全部分页数据。

        特别处理：
        当前页恰好达到分页上限时，如果 next() 返回 False，
        但页码没有推进且错误码仍为 0，说明无法确认分页完整性。
        此时禁止返回部分数据。
        """

        rows = []

        try:
            page_size = int(
                result.per_page_count
                or self.DEFAULT_PAGE_SIZE
            )
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                "Baostock 返回无效分页大小"
            ) from exc

        if page_size <= 0:
            raise RuntimeError(
                f"Baostock 返回无效分页大小：{page_size}"
            )

        while True:
            old_page = self._get_page_number(result)
            old_page_size = len(result.data)

            has_row = result.next()

            if has_row:
                new_page = self._get_page_number(result)

                # 如果确实切换了页面，必须恰好递增一页。
                if new_page != old_page:
                    if new_page != old_page + 1:
                        raise RuntimeError(
                            "Baostock 分页页码异常："
                            f"{old_page} -> {new_page}"
                        )

                rows.append(result.get_row_data())
                continue

            # next() 返回 False 后，检查错误码。
            if result.error_code != "0":
                raise RuntimeError(
                    f"Baostock 分页请求失败："
                    f"{result.error_code} "
                    f"{result.error_msg}"
                )

            new_page = self._get_page_number(result)

            # 不足一页时，ResultData.next() 正常结束，
            # 不会继续请求下一页。
            if old_page_size < page_size:
                break

            # 满页后应请求下一页。
            # 如果页码没有变化，说明没有收到可确认的
            # 下一页响应，不能将当前部分数据视为完整结果。
            if new_page == old_page:
                raise RuntimeError(
                    "Baostock 分页完整性无法确认："
                    f"第 {old_page} 页有 {old_page_size} 条记录，"
                    "但下一页请求没有成功推进页码"
                )

            # 页码推进但没有数据，属于正常的空白结束页。
            if new_page == old_page + 1:
                break

            raise RuntimeError(
                "Baostock 分页结束时页码异常："
                f"{old_page} -> {new_page}"
            )

        return rows

    @staticmethod
    def _retry_settings():
        try:
            max_attempts = int(os.getenv("STOCK1_PROVIDER_MAX_ATTEMPTS", "3"))
            base_delay = float(os.getenv("STOCK1_PROVIDER_RETRY_BASE_SECONDS", "1"))
        except ValueError as exc:
            raise ValueError("Baostock retry settings must be numeric") from exc
        if not 1 <= max_attempts <= 5:
            raise ValueError("STOCK1_PROVIDER_MAX_ATTEMPTS must be between 1 and 5")
        if not 0.1 <= base_delay <= 10:
            raise ValueError("STOCK1_PROVIDER_RETRY_BASE_SECONDS must be between 0.1 and 10")
        return max_attempts, base_delay

    def _execute_query(self, query_callable, query_name):
        """Retry bounded request-level failures; pagination/data validation remains fail-closed."""
        if not self.logged_in:
            raise RuntimeError("请先登录 Baostock")
        max_attempts, base_delay = self._retry_settings()
        last_error = None
        for attempt in range(1, max_attempts + 1):
            try:
                if not self.logged_in:
                    self.login()
                result = query_callable()
                if result is None:
                    raise RuntimeError(
                        f"Baostock {query_name} 没有返回结果对象"
                    )
                if result.error_code != "0":
                    raise RuntimeError(
                        f"Baostock {query_name} 查询失败："
                        f"{result.error_code} {result.error_msg}"
                    )
                return result
            except (OSError, TimeoutError, ConnectionError, RuntimeError) as exc:
                last_error = exc
                if attempt >= max_attempts:
                    raise
                self._close_connection()
                self.logged_in = False
                time.sleep(min(base_delay * (2 ** (attempt - 1)), 30.0))
                try:
                    self.login()
                except Exception as reconnect_error:
                    last_error = reconnect_error
        raise RuntimeError(f"Baostock {query_name} 请求失败") from last_error

    def _query_dataframe(self, result, query_name):
        """将 Baostock 查询结果完整读取为 DataFrame。"""

        if not self.logged_in:
            raise RuntimeError("请先登录 Baostock")

        if result is None:
            raise RuntimeError(
                f"Baostock {query_name} 没有返回结果对象"
            )

        if result.error_code != "0":
            raise RuntimeError(
                f"Baostock {query_name} 查询失败："
                f"{result.error_code} {result.error_msg}"
            )

        fields = list(result.fields or [])
        if not fields:
            raise RuntimeError(
                f"Baostock {query_name} 未返回字段定义"
            )

        rows = self._fetch_all_rows(result)

        return pd.DataFrame(rows, columns=fields)

    def query_stock_basic(
        self,
        code: str = "",
        code_name: str = "",
    ) -> pd.DataFrame:
        """
        查询证券基础信息。

        不传参数时查询全部证券。
        Baostock 原始代码格式：sh.600000 / sz.000001。
        """

        if not self.logged_in:
            raise RuntimeError("请先登录 Baostock")

        result = self._execute_query(
            lambda: bs.query_stock_basic(code=code, code_name=code_name),
            "证券基础信息",
        )
        return self._query_dataframe(result, "证券基础信息")

    def query_stock_industry(self) -> pd.DataFrame:
        """查询 Baostock 股票行业分类。"""

        if not self.logged_in:
            raise RuntimeError("请先登录 Baostock")

        result = self._execute_query(
            bs.query_stock_industry,
            "股票行业分类",
        )
        return self._query_dataframe(result, "股票行业分类")

    def query_trade_dates(self, start_date="", end_date=""):
        """查询指定日期范围内的交易日历。"""
        if not self.logged_in:
            raise RuntimeError("Baostock 尚未登录")

        result = self._execute_query(
            lambda: bs.query_trade_dates(
                start_date=start_date,
                end_date=end_date,
            ),
            "交易日历",
        )
        return self._query_dataframe(result, "交易日历")

    def get_daily_history(
        self,
        code: str,
        start_date: str,
        end_date: str,
        adjust_type: str = ADJUST_TYPE,
    ) -> pd.DataFrame:
        """
        获取单只股票历史日线。

        code 示例：
            sh.600000
            sz.000001

        adjust_type:
            qfq：前复权；hfq：后复权；none：不复权。
        """

        if not self.logged_in:
            raise RuntimeError("请先登录 Baostock")

        if not code.startswith(("sh.", "sz.")):
            raise ValueError(
                f"暂不支持的股票代码格式：{code}"
            )

        try:
            datetime.strptime(start_date, "%Y-%m-%d")
            datetime.strptime(end_date, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                "日期格式必须为 YYYY-MM-DD"
            ) from exc

        if start_date > end_date:
            raise ValueError("开始日期不能晚于结束日期")

        adjust_flags = {
            "hfq": "1",
            "qfq": "2",
            "none": "3",
        }
        if adjust_type not in adjust_flags:
            raise ValueError(
                "adjust_type 仅支持 qfq、hfq、none"
            )

        result = self._execute_query(
            lambda: bs.query_history_k_data_plus(
                code,
                self.FIELDS,
                start_date=start_date,
                end_date=end_date,
                frequency="d",
                adjustflag=adjust_flags[adjust_type],
            ),
            "历史日线",
        )

        if result is None:
            raise RuntimeError(
                "Baostock 行情查询没有返回结果对象"
            )

        if result.error_code != "0":
            raise RuntimeError(
                f"行情查询失败："
                f"{result.error_code} {result.error_msg}"
            )

        rows = self._fetch_all_rows(result)

        if not rows:
            return pd.DataFrame(
                columns=[
                    "code",
                    "trade_date",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "amount",
                    "preclose",
                    "turn",
                    "source",
                    "adjust_type",
                    "tradestatus",
                    "pct_chg",
                ]
            )

        df = pd.DataFrame(
            rows,
            columns=result.fields
        )

        # 标准化日期
        df["trade_date"] = pd.to_datetime(
            df["date"],
            errors="coerce"
        ).dt.date

        # Baostock 对停牌日（tradestatus=0）可能将 volume/amount
        # 返回为空字符串。仅当两个字段同时缺失时，按停牌语义标准化为 0；
        # 正常交易日缺失、停牌日仅单字段缺失等情况仍由下方校验拒绝。
        suspended = (
            df["tradestatus"].astype(str).str.strip().eq("0")
        )
        volume_missing = (
            df["volume"].isna()
            | df["volume"].astype(str).str.strip().eq("")
        )
        amount_missing = (
            df["amount"].isna()
            | df["amount"].astype(str).str.strip().eq("")
        )
        suspended_missing_turnover = (
            suspended & volume_missing & amount_missing
        )
        df.loc[suspended_missing_turnover, ["volume", "amount"]] = "0"

        # 数值转换
        for col in self.NUMERIC_COLUMNS:
            df[col] = pd.to_numeric(
                df[col],
                errors="coerce"
            )

        # Keep the trading-status field numeric for downstream quality checks
        # and callers; Baostock's tabular API returns string values.
        df["tradestatus"] = pd.to_numeric(
            df["tradestatus"], errors="coerce"
        )
        if (
            df["tradestatus"].isna().any()
            or not df["tradestatus"].isin([0, 1]).all()
        ):
            raise ValueError("交易状态数据异常")

        # 检查日期
        if df["trade_date"].isna().any():
            raise ValueError("存在无效交易日期")

        if df["trade_date"].duplicated().any():
            raise ValueError("存在重复交易日期")

        # 检查价格
        price_columns = [
            "open", "high", "low", "close"
        ]

        if df[price_columns].isna().any().any():
            raise ValueError("存在空价格")

        if (df[price_columns] <= 0).any().any():
            raise ValueError("存在非正价格")

        if (df["high"] < df["low"]).any():
            raise ValueError("最高价低于最低价")

        if (
            (df["high"] < df["open"])
            | (df["high"] < df["close"])
            | (df["low"] > df["open"])
            | (df["low"] > df["close"])
        ).any():
            raise ValueError("K线价格关系异常")

        if (
            df["volume"].isna().any()
            or (df["volume"] < 0).any()
        ):
            raise ValueError("成交量数据异常")

        if (
            df["amount"].isna().any()
            or (df["amount"] < 0).any()
        ):
            raise ValueError("成交额数据异常")

        # 统一输出字段
        df["code"] = code.replace(".", "")
        df["pct_chg"] = df["pctChg"]
        df["source"] = self.SOURCE
        df["adjust_type"] = adjust_type

        df = df[
            [
                "code",
                "trade_date",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
                "preclose",
                "turn",
                "source",
                "adjust_type",
                "tradestatus",
                "pct_chg",
            ]
        ].copy()

        df = df.sort_values(
            "trade_date"
        ).reset_index(drop=True)

        return df

    def get_daily_market_snapshot(self, trade_date):
        """Fetch a point-in-time all-market daily snapshot from Baostock."""
        from datetime import date, datetime

        query = getattr(bs, "query_daily_history_k_AStock", None)
        if not callable(query):
            raise RuntimeError(
                "当前 Baostock SDK 不支持 query_daily_history_k_AStock；请升级 SDK。"
            )
        if isinstance(trade_date, datetime):
            trade_date = trade_date.date()
        elif isinstance(trade_date, str):
            trade_date = datetime.strptime(trade_date.strip(), "%Y-%m-%d").date()
        if not isinstance(trade_date, date):
            raise ValueError("trade_date 必须是 date 或 YYYY-MM-DD")
        if not self.logged_in:
            raise RuntimeError("请先登录 Baostock")

        result = self._execute_query(
            lambda: query(date=trade_date.strftime("%Y-%m-%d")),
            f"全市场估值快照 {trade_date}",
        )
        frame = self._query_dataframe(
            result, f"全市场估值快照 {trade_date}"
        )
        output_columns = [
            "code", "trade_date", "open", "high", "low", "close",
            "volume", "amount", "preclose", "turn", "tradestatus", "pct_chg",
            "pe_ttm", "pb_mrq", "ps_ttm", "pcf_ncf_ttm", "is_st",
            "source", "adjust_type",
        ]
        if frame.empty:
            return pd.DataFrame(columns=output_columns)

        required = {
            "date", "code", "open", "high", "low", "close", "volume", "amount",
            "preclose", "turn", "tradestatus", "pctChg",
            "peTTM", "pbMRQ", "psTTM", "pcfNcfTTM", "isST",
        }
        missing = sorted(required - set(frame.columns))
        if missing:
            raise ValueError(f"Baostock 全市场快照缺少字段：{missing}")

        # BaoStock may return blank volume and amount together for suspended
        # securities. Normalize only that documented pair; all other missing
        # turnover values remain invalid and fail closed.
        suspended = frame["tradestatus"].astype(str).str.strip().eq("0")
        volume_missing = (
            frame["volume"].isna()
            | frame["volume"].astype(str).str.strip().eq("")
        )
        amount_missing = (
            frame["amount"].isna()
            | frame["amount"].astype(str).str.strip().eq("")
        )
        suspended_missing_turnover = (
            suspended & volume_missing & amount_missing
        )
        frame.loc[
            suspended_missing_turnover, ["volume", "amount"]
        ] = "0"

        frame = frame.rename(columns={
            "pctChg": "pct_chg",
            "peTTM": "pe_ttm",
            "pbMRQ": "pb_mrq",
            "psTTM": "ps_ttm",
            "pcfNcfTTM": "pcf_ncf_ttm",
            "isST": "is_st",
        })
        from ashare.data.stock_service import normalize_stock_code

        frame["code"] = frame["code"].map(normalize_stock_code)
        frame["trade_date"] = pd.to_datetime(
            frame["date"], errors="raise"
        ).dt.date
        if (frame["trade_date"] != trade_date).any():
            raise ValueError(
                f"Baostock 全市场快照日期与请求日期不一致：{trade_date}"
            )
        if frame["code"].duplicated().any():
            raise ValueError("Baostock 全市场快照存在重复股票代码")

        numeric_columns = [
            "open", "high", "low", "close", "volume", "amount", "preclose",
            "turn", "tradestatus", "pct_chg", "pe_ttm", "pb_mrq",
            "ps_ttm", "pcf_ncf_ttm", "is_st",
        ]
        for column in numeric_columns:
            raw = frame[column]
            parsed = pd.to_numeric(raw, errors="coerce")
            invalid = (
                raw.notna()
                & raw.astype(str).str.strip().ne("")
                & parsed.isna()
            )
            if invalid.any():
                raise ValueError(
                    f"Baostock 全市场快照字段 {column} 包含非数字内容"
                )
            frame[column] = parsed

        for column, label in (("volume", "成交量"), ("amount", "成交额")):
            if frame[column].isna().any() or (frame[column] < 0).any():
                raise ValueError(
                    f"Baostock 全市场快照{label}数据异常"
                )

        for column in ("tradestatus", "is_st"):
            if not frame[column].dropna().isin([0, 1]).all():
                raise ValueError(
                    f"Baostock 全市场快照字段 {column} 仅允许 0 或 1"
                )
        frame["source"] = self.SOURCE
        frame["adjust_type"] = "none"
        return frame[output_columns].copy()

    def __enter__(self):
        """
        获取进程级 Baostock 会话锁。

        整个登录、行情查询和退出过程独占共享 Socket。
        """
        _SESSION_LOCK.acquire()

        try:
            try:
                max_attempts = int(os.getenv("STOCK1_PROVIDER_MAX_ATTEMPTS", "3"))
                base_delay = float(os.getenv("STOCK1_PROVIDER_RETRY_BASE_SECONDS", "1"))
            except ValueError as exc:
                raise ValueError("Baostock retry settings must be numeric") from exc
            if not 1 <= max_attempts <= 5:
                raise ValueError("STOCK1_PROVIDER_MAX_ATTEMPTS must be between 1 and 5")
            if not 0.1 <= base_delay <= 10:
                raise ValueError("STOCK1_PROVIDER_RETRY_BASE_SECONDS must be between 0.1 and 10")

            for attempt in range(1, max_attempts + 1):
                try:
                    self.login()
                    return self
                except Exception:
                    if attempt >= max_attempts:
                        raise
                    time.sleep(min(base_delay * (2 ** (attempt - 1)), 30.0))
        except BaseException:
            # 登录失败或被中断时，必须释放锁。
            _SESSION_LOCK.release()
            raise

    def __exit__(self, exc_type, exc_val, exc_tb):
        """
        退出 Baostock 会话，并释放进程级锁。
        """
        try:
            self.logout()

        except Exception:
            # 已有原始异常时，不让退出异常覆盖它。
            if exc_type is None:
                raise

        finally:
            # 无论正常退出还是异常退出，都释放锁。
            _SESSION_LOCK.release()

        return False