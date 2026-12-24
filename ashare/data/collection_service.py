
from datetime import date, timedelta
import os
import time
import uuid
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ashare.database import (
    CollectTask,
    CollectTaskItem,
    CollectLog,
    DataSource,
    SessionLocal,
    now_shanghai_naive,
)
from ashare.data.baostock_provider import BaostockProvider
from ashare.data.storage import upsert_daily_bars
from ashare.source_manager import (
    is_source_available,
    now_shanghai,
)   
from ashare.data.task_lease import (
    TaskLeaseLostError,
    TaskLeaseHeartbeat,
    validate_task_lease,
)


SOURCE = "baostock"


def _save_stock_result(
    task_id,
    code,
    df,
    worker_id,
    lease_version,
):
    """在租约保护下，原子保存单只股票行情和任务明细。"""

    session = SessionLocal()

    try:
        with session.begin():
            # 必须与行情写入处于同一事务
            validate_task_lease(
                session,
                task_id,
                worker_id,
                lease_version,
            )

            task = session.get(CollectTask, task_id)

            if task is None:
                raise ValueError(f"采集任务不存在：{task_id}")

            item = session.scalar(
                select(CollectTaskItem).where(
                    CollectTaskItem.task_id == task_id,
                    CollectTaskItem.code == code,
                )
            )

            if item is None:
                raise ValueError(
                    f"任务明细不存在：{task_id}, {code}"
                )

            if not df.empty:
                if "adjust_type" not in df.columns:
                    raise ValueError("行情结果缺少 adjust_type，拒绝写入")
                actual_adjust_types = set(df["adjust_type"].dropna().unique())
                if actual_adjust_types != {task.adjust_type}:
                    raise ValueError(
                        f"行情复权口径与采集任务不一致："
                        f"task={task.adjust_type}, data={sorted(actual_adjust_types)}"
                    )

            task.last_code = code

            if df.empty:
                item.status = "no_data"
                item.fetched_count = 0
                item.inserted_count = 0
                item.updated_count = 0
                item.error_message = (
                    "查询成功，但指定日期范围内没有行情记录"
                )
                item.finished_at = now_shanghai_naive()

                return {
                    "processed": 0,
                    "inserted": 0,
                    "updated": 0,
                    "status": "no_data",
                }

            result = upsert_daily_bars(
                df,
                session=session,
            )

            item.status = "completed"
            item.fetched_count = result["processed"]
            item.inserted_count = result["inserted"]
            item.updated_count = result["updated"]
            item.error_message = None
            item.finished_at = now_shanghai_naive()

        return result

    finally:
        session.close()

def _update_task_item(
    task_id,
    code,
    worker_id,
    lease_version,
    **kwargs,
):
    """在租约保护下更新单只股票的采集明细。"""

    session = SessionLocal()

    try:
        with session.begin():
            validate_task_lease(
                session,
                task_id,
                worker_id,
                lease_version,
            )

            item = session.scalar(
                select(CollectTaskItem).where(
                    CollectTaskItem.task_id == task_id,
                    CollectTaskItem.code == code,
                )
            )

            if item is None:
                raise ValueError(
                    f"任务明细不存在：task_id={task_id}, code={code}"
                )

            for key, value in kwargs.items():
                setattr(item, key, value)

    finally:
        session.close()

def _write_log(task_id, level, code, message):
    """写入采集日志。"""

    session = SessionLocal()

    try:
        log = CollectLog(
            task_id=task_id,
            level=level,
            source=SOURCE,
            code=code,
            message=str(message)[:5000],
            created_at=now_shanghai(),
        )

        session.add(log)
        session.commit()

    except Exception:
        session.rollback()
        raise

    finally:
        session.close()

def _safe_write_log(task_id, level, code, message):
    """
    安全写入日志。
    日志写入失败只输出警告，不中断采集主流程。
    """
    try:
        _write_log(task_id, level, code, message)
    except Exception as exc:
        print(f"日志写入失败：{type(exc).__name__}")



def _refresh_task_summary(
    task_id,
    worker_id,
    lease_version,
    interrupted=False,
    error_message=None,
    source_result=None,
):
    """在同一事务中更新任务汇总、数据源状态和日志。"""

    session = SessionLocal()

    try:
        with session.begin():
            # 第一件事必须验证租约。
            # 租约失效时，整个事务回滚，禁止旧 Worker 修改任何状态。
            validate_task_lease(
                session,
                task_id,
                worker_id,
                lease_version,
            )

            task = session.get(CollectTask, task_id)

            if task is None:
                raise ValueError(f"采集任务不存在：{task_id}")

            statuses = session.scalars(
                select(CollectTaskItem.status).where(
                    CollectTaskItem.task_id == task_id
                )
            ).all()

            counts = {
                "completed": statuses.count("completed"),
                "failed": statuses.count("failed"),
                "no_data": statuses.count("no_data"),
                "pending": statuses.count("pending"),
                "running": statuses.count("running"),
            }

            task.total_count = len(statuses)
            task.success_count = counts["completed"]
            task.failed_count = counts["failed"]

            unfinished = counts["pending"] + counts["running"]

            if interrupted:
                task.status = "interrupted"
            elif unfinished > 0:
                task.status = "running"
            elif counts["failed"] == 0:
                task.status = "completed"
            elif counts["completed"] + counts["no_data"] > 0:
                task.status = "partial"
            else:
                task.status = "failed"

            # 任务结束时释放租约。
            if task.status != "running":
                task.finished_at = now_shanghai()
                task.worker_id = None
                task.heartbeat_at = None

            if error_message:
                task.error_message = str(error_message)[:5000]

            # 数据源状态与任务汇总处于同一个事务。
            if source_result is not None:
                source_failed = source_result.get(
                    "source_failed", False
                )
                database_failed = source_result.get(
                    "database_failed", False
                )
                fetched_count = source_result.get(
                    "fetched_count", 0
                )

                source = session.get(DataSource, SOURCE)
                now = now_shanghai()

                source_message = None
                log_level = None

                if source_failed:
                    source_error = (
                        source_result.get("source_error")
                        or "; ".join(
                            source_result.get("error_messages", [])
                        )
                        or "数据源请求失败"
                    )

                    source_message = str(source_error)[:5000]
                    log_level = "ERROR"

                    if source is not None:
                        source.status = "cooldown"
                        source.cooldown_until = (
                            now + timedelta(seconds=1800)
                        )
                        source.updated_at = now

                elif not database_failed and fetched_count > 0:
                    source_message = (
                        f"采集任务 {task_id} 行情请求成功，"
                        f"成功请求数量：{fetched_count}"
                    )
                    log_level = "INFO"

                    if source is not None:
                        source.status = "healthy"
                        source.last_success_at = now
                        source.cooldown_until = None
                        source.updated_at = now

                # 数据库故障不应被误判为数据源故障。
                if source_message is not None:
                    session.add(
                        CollectLog(
                            task_id=task_id,
                            level=log_level,
                            source=SOURCE,
                            code=None,
                            message=source_message,
                            created_at=now,
                        )
                    )

            result = {
                **counts,
                "total": len(statuses),
                "task_status": task.status,
            }

        return result

    finally:
        session.close()



def _claim_resume_task(task_id, worker_id=None):
    """
    原子认领可恢复任务。

    允许认领：
    1. interrupted / failed / partial 状态的任务；
    2. running / resuming 状态且心跳超时的任务。

    认领成功后递增 lease_version，使旧 Worker 的租约失效。
    """
    from sqlalchemy import update, or_, and_

    if worker_id is None:
        worker_id = str(uuid.uuid4())

    # 超过 120 秒没有心跳，视为租约过期
    now = now_shanghai_naive()
    stale_before = now - timedelta(seconds=120)

    session = SessionLocal()

    try:
        with session.begin():
            result = session.execute(
                update(CollectTask)
                .where(
                    CollectTask.id == task_id,
                    or_(
                        CollectTask.status.in_(
                            ("interrupted", "failed", "partial")
                        ),
                        and_(
                            CollectTask.status.in_(
                                ("running", "resuming")
                            ),
                            or_(
                                CollectTask.heartbeat_at.is_(None),
                                CollectTask.heartbeat_at <= stale_before,
                            ),
                        ),
                    ),
                )
                .values(
                    status="resuming",
                    worker_id=worker_id,
                    heartbeat_at=now,
                    lease_version=CollectTask.lease_version + 1,
                    finished_at=None,
                )
            )

            return result.rowcount == 1

    finally:
        session.close()


def _prepare_resume_items(task_id, worker_id, lease_version):
    """
    将 interrupted 任务中需要重新处理的明细统一重置为 pending。
    completed 和 no_data 明细保持不变。
    """
    session = SessionLocal()

    try:
        with session.begin():
            validate_task_lease(
                session, task_id, worker_id, lease_version
            )
            task = session.get(CollectTask, task_id)

            if task is None:
                raise ValueError(f"采集任务不存在：{task_id}")

            items = session.scalars(
                select(CollectTaskItem)
                .where(CollectTaskItem.task_id == task_id)
                .order_by(CollectTaskItem.id)
            ).all()

            retry_codes = []

            for item in items:
                if item.status in ("pending", "failed", "running"):
                    item.status = "pending"
                    item.error_message = None
                    item.finished_at = None
                    retry_codes.append(item.code)

            return {
                "codes": retry_codes,
                "start_date": task.start_date,
                "end_date": task.end_date,
            }

    finally:
        session.close()



def resume_collect_task(task_id):
    """
    恢复 interrupted 状态的日线采集任务。

    保留原任务 ID、日期范围和股票明细。
    只重新处理未完成的股票。
    """
    session = SessionLocal()

    try:
        task = session.get(CollectTask, task_id)

        if task is None:
            raise ValueError(f"采集任务不存在：{task_id}")

        if task.task_type != "daily_bars":
            raise ValueError("当前只支持恢复日线采集任务")

        if task.source != SOURCE:
            raise ValueError(
                f"任务数据源不是 {SOURCE}，拒绝恢复"
            )

        if task.start_date is None or task.end_date is None:
            raise ValueError("任务缺少原始采集日期")

        start_date = task.start_date.isoformat()
        end_date = task.end_date.isoformat()
        adjust_type = task.adjust_type or "qfq"
        if adjust_type not in ("qfq", "hfq", "none"):
            raise ValueError(f"任务复权口径无效：{adjust_type}")

    finally:
        session.close()

    # 数据源不可用时，不认领任务
    if not is_source_available(SOURCE):
        raise RuntimeError(
            "Baostock 当前不可用或处于冷却期，暂不恢复任务"
        )

    # 生成本次执行器 ID，并原子认领任务
    worker_id = str(uuid.uuid4())

    if not _claim_resume_task(task_id, worker_id):
        raise ValueError(
            f"任务 {task_id} 已被其他执行器认领，无法恢复"
        )

    try:
        # 读取本次认领成功后的租约版本
        with SessionLocal() as session:
            task = session.get(CollectTask, task_id)

            if (
                task is None
                or task.worker_id != worker_id
                or task.status != "resuming"
            ):
                raise TaskLeaseLostError("恢复任务租约已丢失")

            lease_version = task.lease_version

        # 重置未完成的任务明细
        prepared = _prepare_resume_items(
            task_id,
            worker_id,
            lease_version,
        )

        codes = prepared["codes"]

        # 没有待处理股票时，直接汇总任务
        if not codes:
            summary = _refresh_task_summary(
                task_id,
                worker_id,
                lease_version,
            )

            return {
                "task_id": task_id,
                "status": summary["task_status"],
                "total_count": summary["total"],
                "success_count": summary["completed"],
                "failed_count": summary["failed"],
                "no_data_count": summary["no_data"],
                "pending_count": summary["pending"],
                "fetched_count": 0,
                "error_messages": [],
            }

        _safe_write_log(
            task_id,
            "INFO",
            None,
            f"恢复采集任务启动，本次待处理 {len(codes)} 只股票",
        )

        # 执行采集，传递本次租约信息
        process_result = _process_task_items(
            task_id=task_id,
            codes=codes,
            start_date=start_date,
            end_date=end_date,
            worker_id=worker_id,
            lease_version=lease_version,
            adjust_type=adjust_type,
        )

        # 汇总任务，验证租约后再更新任务状态
        summary = _refresh_task_summary(
            task_id,
            worker_id,
            lease_version,
            interrupted=(
                process_result["source_failed"]
                or process_result["database_failed"]
            ),
            error_message=(
                "\n".join(process_result["error_messages"]) or None
            ),
            source_result=process_result,
        )

        _safe_write_log(
            task_id,
            "INFO",
            None,
            f"恢复任务结束，最终状态：{summary['task_status']}",
        )

        return {
            "task_id": task_id,
            "status": summary["task_status"],
            "total_count": summary["total"],
            "success_count": summary["completed"],
            "failed_count": summary["failed"],
            "no_data_count": summary["no_data"],
            "pending_count": summary["pending"],
            "fetched_count": process_result["fetched_count"],
            "error_messages": process_result["error_messages"],
        }

    except TaskLeaseLostError:
        # 租约丢失后立即停止，不修改其他执行器的任务状态
        raise

    except Exception:
        # 其他异常保留现场，不自动释放任务认领状态
        raise





def _fetch_daily_history_with_retry(
    provider,
    code,
    start_date,
    end_date,
    task_id,
    heartbeat,
    adjust_type,
):
    """Retry transient Baostock failures with bounded reconnect and backoff."""
    try:
        max_attempts = int(os.getenv("STOCK1_PROVIDER_MAX_ATTEMPTS", "3"))
        base_delay = float(os.getenv("STOCK1_PROVIDER_RETRY_BASE_SECONDS", "1"))
    except ValueError as exc:
        raise ValueError("Baostock retry settings must be numeric") from exc

    if not 1 <= max_attempts <= 5:
        raise ValueError("STOCK1_PROVIDER_MAX_ATTEMPTS must be between 1 and 5")
    if not 0.1 <= base_delay <= 10:
        raise ValueError("STOCK1_PROVIDER_RETRY_BASE_SECONDS must be between 0.1 and 10")

    last_error = None
    for attempt in range(1, max_attempts + 1):
        heartbeat.raise_if_lost()
        try:
            if not provider.logged_in:
                provider.login()
            return provider.get_daily_history(
                code=code,
                start_date=start_date,
                end_date=end_date,
                adjust_type=adjust_type,
            )
        except ValueError:
            # Invalid response data is not a transient transport failure.
            raise
        except Exception as exc:
            last_error = exc
            if attempt >= max_attempts:
                break

            _safe_write_log(
                task_id,
                "WARNING",
                code,
                f"Baostock 请求失败，将重连重试（{attempt}/{max_attempts - 1}）：{exc}",
            )
            try:
                provider.logout()
            except Exception as logout_error:
                _safe_write_log(
                    task_id,
                    "WARNING",
                    code,
                    f"Baostock 断开旧连接时出现异常，将继续重试：{logout_error}",
                )

            delay = min(base_delay * (2 ** (attempt - 1)), 30.0)
            time.sleep(delay)
            heartbeat.raise_if_lost()

    raise RuntimeError(
        f"Baostock 行情请求在 {max_attempts} 次尝试后仍失败：{last_error}"
    ) from last_error


def _process_task_items(
    task_id,
    codes,
    start_date,
    end_date,
    worker_id,
    lease_version,
    adjust_type,
):
    """
    带后台心跳保护的股票行情采集处理。

    本函数只负责采集、保存行情和更新任务明细。
    数据源状态由 _refresh_task_summary 在租约保护事务中统一更新。
    """
    error_messages = []
    source_failed = False
    source_error = None
    database_failed = False
    fetched_count = 0

    with TaskLeaseHeartbeat(
        task_id=task_id,
        worker_id=worker_id,
        lease_version=lease_version,
    ) as heartbeat:

        try:
            heartbeat.raise_if_lost()

            with BaostockProvider() as provider:

                for code in codes:
                    heartbeat.raise_if_lost()

                    print(f"\n开始采集：{code}")

                    _update_task_item(
                        task_id,
                        code,
                        worker_id,
                        lease_version,
                        status="running",
                        started_at=now_shanghai_naive(),
                        finished_at=None,
                        error_message=None,
                    )

                    # 获取行情。
                    try:
                        df = _fetch_daily_history_with_retry(
                            provider=provider,
                            code=code,
                            start_date=start_date,
                            end_date=end_date,
                            task_id=task_id,
                            heartbeat=heartbeat,
                            adjust_type=adjust_type,
                        )

                    except ValueError as exc:
                        # 股票数据本身异常，不直接判定数据源故障。
                        heartbeat.raise_if_lost()

                        error_messages.append(f"{code}: {exc}")

                        _update_task_item(
                            task_id,
                            code,
                            worker_id,
                            lease_version,
                            status="failed",
                            error_message=str(exc)[:5000],
                            finished_at=now_shanghai_naive(),
                        )

                        heartbeat.raise_if_lost()

                        _safe_write_log(
                            task_id,
                            "WARNING",
                            code,
                            f"股票行情数据异常：{exc}",
                        )
                        continue

                    except Exception as exc:
                        # 行情请求异常，记录数据源故障，但不在这里写数据源表。
                        heartbeat.raise_if_lost()

                        source_failed = True
                        if source_error is None:
                            source_error = str(exc)

                        error_messages.append(f"{code}: {exc}")

                        _update_task_item(
                            task_id,
                            code,
                            worker_id,
                            lease_version,
                            status="failed",
                            error_message=str(exc)[:5000],
                            finished_at=now_shanghai_naive(),
                        )

                        heartbeat.raise_if_lost()

                        _safe_write_log(
                            task_id,
                            "ERROR",
                            code,
                            f"数据源请求失败，停止后续采集：{exc}",
                        )
                        break

                    # 请求成功后，先确认租约仍然有效。
                    heartbeat.raise_if_lost()
                    fetched_count += 1

                    # 原子保存行情和任务明细。
                    try:
                        result = _save_stock_result(
                            task_id,
                            code,
                            df,
                            worker_id,
                            lease_version,
                        )

                        heartbeat.raise_if_lost()

                        message = (
                            f"股票处理完成：{code}，结果：{result}"
                        )
                        print(message)

                        _safe_write_log(
                            task_id,
                            "INFO",
                            code,
                            message,
                        )

                    except TaskLeaseLostError:
                        raise

                    except SQLAlchemyError as exc:
                        heartbeat.raise_if_lost()

                        database_failed = True
                        error_messages.append(
                            f"{code} 数据库写入失败：{exc}"
                        )

                        _safe_write_log(
                            task_id,
                            "ERROR",
                            code,
                            f"数据库写入失败，停止后续采集：{exc}",
                        )
                        break

                    except Exception as exc:
                        # 非数据库异常的单只股票处理失败。
                        heartbeat.raise_if_lost()

                        error_messages.append(
                            f"{code} 入库处理失败：{exc}"
                        )

                        _update_task_item(
                            task_id,
                            code,
                            worker_id,
                            lease_version,
                            status="failed",
                            error_message=str(exc)[:5000],
                            finished_at=now_shanghai_naive(),
                        )

                        heartbeat.raise_if_lost()

                        _safe_write_log(
                            task_id,
                            "ERROR",
                            code,
                            f"行情入库处理失败：{exc}",
                        )

            heartbeat.raise_if_lost()

        except TaskLeaseLostError:
            # 租约丢失必须原样抛出。
            raise

        except SQLAlchemyError as exc:
            heartbeat.raise_if_lost()

            database_failed = True
            error_messages.append(f"数据库异常：{exc}")

            _safe_write_log(
                task_id,
                "ERROR",
                None,
                f"数据库异常，采集停止：{exc}",
            )

        except Exception as exc:
            # 登录失败、Provider 初始化失败或其他采集级异常。
            heartbeat.raise_if_lost()

            source_failed = True
            if source_error is None:
                source_error = str(exc)

            error_messages.append(str(exc))

            _safe_write_log(
                task_id,
                "ERROR",
                None,
                f"采集任务异常终止：{exc}",
            )

    return {
        "error_messages": error_messages,
        "source_failed": source_failed,
        "source_error": source_error,
        "database_failed": database_failed,
        "fetched_count": fetched_count,
    }


def collect_daily_bars(
    codes, start_date, end_date, task_created_callback=None, adjust_type="qfq"
):
    """
    批量采集股票日线行情。

    任务、股票明细和租约信息在同一事务中创建。
    每个执行器使用独立 worker_id 和 lease_version。
    """
    codes = list(dict.fromkeys(codes))

    if not codes:
        raise ValueError("股票代码列表不能为空")

    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)

    if start > end:
        raise ValueError("开始日期不能晚于结束日期")
    if adjust_type not in ("qfq", "hfq", "none"):
        raise ValueError("adjust_type 仅支持 qfq、hfq、none")

    if not is_source_available(SOURCE):
        raise RuntimeError(
            "Baostock 当前不可用，可能已禁用或处于冷却期"
        )

    # 为本次采集创建独立执行器身份
    worker_id = str(uuid.uuid4())

    # 创建任务和全部明细
    session = SessionLocal()

    try:
        with session.begin():
            task = CollectTask(
                task_type="daily_bars",
                source=SOURCE,
                adjust_type=adjust_type,
                status="running",
                total_count=len(codes),
                success_count=0,
                failed_count=0,
                start_date=start,
                end_date=end,
                started_at=now_shanghai(),
                worker_id=worker_id,
                heartbeat_at=now_shanghai_naive(),
                lease_version=1,
            )

            session.add(task)
            session.flush()

            task_id = task.id
            lease_version = task.lease_version

            items = [
                CollectTaskItem(
                    task_id=task_id,
                    code=code,
                    status="pending",
                    fetched_count=0,
                    inserted_count=0,
                    updated_count=0,
                )
                for code in codes
            ]

            session.add_all(items)
            session.flush()

            # 父任务可在同一事务中记录子任务关联；回调失败则子任务整体回滚。
            if task_created_callback is not None:
                task_created_callback(task, session)

    finally:
        session.close()

    _safe_write_log(
        task_id,
        "INFO",
        None,
        f"采集任务启动，共 {len(codes)} 只股票",
    )

    # 执行采集，传递租约身份
    process_result = _process_task_items(
        task_id=task_id,
        codes=codes,
        start_date=start_date,
        end_date=end_date,
        worker_id=worker_id,
        lease_version=lease_version,
        adjust_type=adjust_type,
    )

    error_messages = process_result["error_messages"]
    source_failed = process_result["source_failed"]
    database_failed = process_result["database_failed"]
    fetched_count = process_result["fetched_count"]

    # 验证租约后汇总任务
    # 租约丢失时会抛出 TaskLeaseLostError，不修改其他执行器的状态
    summary = _refresh_task_summary(
        task_id,
        worker_id,
        lease_version,
        interrupted=(source_failed or database_failed),
        error_message="\n".join(error_messages) or None,
        source_result=process_result,
    )

    _safe_write_log(
        task_id,
        "INFO",
        None,
        (
            f"采集任务结束，状态：{summary['task_status']}，"
            f"成功：{summary['completed']}，"
            f"无数据：{summary['no_data']}，"
            f"失败：{summary['failed']}，"
            f"待处理：{summary['pending']}"
        ),
    )

    return {
        "task_id": task_id,
        "status": summary["task_status"],
        "total_count": summary["total"],
        "success_count": summary["completed"],
        "failed_count": summary["failed"],
        "no_data_count": summary["no_data"],
        "pending_count": summary["pending"],
        "fetched_count": fetched_count,
        "error_messages": error_messages,
    }



def get_task_detail(task_id, *, log_limit=None):
    """查询采集任务及其日志。"""

    session = SessionLocal()

    try:
        task = session.get(CollectTask, task_id)

        if task is None:
            return None

        log_query = select(CollectLog).where(CollectLog.task_id == task_id)
        if log_limit is not None:
            if isinstance(log_limit, bool) or not isinstance(log_limit, int) or log_limit < 1:
                raise ValueError("log_limit must be a positive integer")
            logs_total = session.query(CollectLog).filter(
                CollectLog.task_id == task_id
            ).count()
            logs = session.execute(
                log_query.order_by(CollectLog.id.desc()).limit(log_limit)
            ).scalars().all()
            logs.reverse()
        else:
            logs = session.execute(
                log_query.order_by(CollectLog.id.asc())
            ).scalars().all()
            logs_total = len(logs)

        return {
            "logs_total": logs_total,
            "logs_returned": len(logs),
            "logs_truncated": len(logs) < logs_total,
            "task": {
                "id": task.id,
                "task_type": task.task_type,
                "source": task.source,
                "status": task.status,
                "total_count": task.total_count,
                "success_count": task.success_count,
                "failed_count": task.failed_count,
                "last_code": task.last_code,
                "start_date": task.start_date,
                "end_date": task.end_date,
                "started_at": task.started_at,
                "finished_at": task.finished_at,
                "has_error": bool(task.error_message),
                "error_message": (
                    "error details redacted" if task.error_message else None
                ),
            },
            "logs": [
                {
                    "level": log.level,
                    "code": log.code,
                    "message": (
                        "log details redacted"
                        if str(log.level or "").upper() in {
                            "WARNING", "WARN", "ERROR", "CRITICAL"
                        }
                        else log.message
                    ),
                    "has_error_details": str(log.level or "").upper() in {
                        "WARNING", "WARN", "ERROR", "CRITICAL"
                    },
                    "created_at": log.created_at,
                }
                for log in logs
            ],
        }

    finally:
        session.close()
