
import threading
from datetime import timedelta
from math import isfinite

from sqlalchemy import update

from ashare.database import (
    CollectTask,
    now_shanghai_naive,
)


# 租约参数
TASK_LEASE_STALE_SECONDS = 120
HEARTBEAT_INTERVAL_SECONDS = 30
MAX_HEARTBEAT_FAILURES = 2


class TaskLeaseLostError(RuntimeError):
    """任务执行权已失效，当前执行者必须停止写入。"""


def validate_task_lease(
    session,
    task_id,
    worker_id,
    lease_version,
    allowed_statuses=("running", "resuming"),
):
    """
    在当前数据库事务中验证执行权并更新心跳。

    条件 UPDATE 与后续业务写入处于同一个事务，
    避免验证成功后被其他执行器抢先接管。
    """
    if not worker_id:
        raise TaskLeaseLostError("缺少任务执行者标识")

    heartbeat_now = now_shanghai_naive()
    result = session.execute(
        update(CollectTask)
        .where(
            CollectTask.id == task_id,
            CollectTask.worker_id == worker_id,
            CollectTask.lease_version == lease_version,
            CollectTask.status.in_(allowed_statuses),
            CollectTask.heartbeat_at
            >= heartbeat_now - timedelta(seconds=TASK_LEASE_STALE_SECONDS),
        )
        .values(heartbeat_at=heartbeat_now)
    )

    if result.rowcount != 1:
        raise TaskLeaseLostError(
            f"任务执行权已失效：task_id={task_id}, "
            f"worker_id={worker_id}, "
            f"lease_version={lease_version}"
        )

    return True


def heartbeat_task(task_id, worker_id, lease_version):
    """使用独立数据库 Session 续期心跳。"""
    from ashare.database import SessionLocal

    session = SessionLocal()

    try:
        # Heartbeats may renew an overdue lease only while the same worker and
        # lease version still own an active task. The CAS prevents an old
        # worker from reviving a task after another worker has claimed it.
        heartbeat_now = now_shanghai_naive()
        with session.begin():
            result = session.execute(
                update(CollectTask)
                .where(
                    CollectTask.id == task_id,
                    CollectTask.worker_id == worker_id,
                    CollectTask.lease_version == lease_version,
                    CollectTask.status.in_(("running", "resuming")),
                )
                .values(heartbeat_at=heartbeat_now)
            )
            if result.rowcount != 1:
                return False
        return True

    finally:
        session.close()


class TaskLeaseHeartbeat:
    """
    后台租约心跳管理器。

    连续心跳数据库异常达到阈值时，停止当前执行器后续写入。
    """

    def __init__(
        self,
        task_id,
        worker_id,
        lease_version,
        interval=HEARTBEAT_INTERVAL_SECONDS,
        max_failures=MAX_HEARTBEAT_FAILURES,
    ):
        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not isfinite(interval)
            or interval <= 0
        ):
            raise ValueError("心跳间隔必须是有限正数")
        if (
            isinstance(max_failures, bool)
            or not isinstance(max_failures, int)
            or max_failures <= 0
        ):
            raise ValueError("连续心跳失败次数必须是正整数")

        self.task_id = task_id
        self.worker_id = worker_id
        self.lease_version = lease_version
        self.interval = float(interval)
        self.max_failures = max_failures

        self._stop_event = threading.Event()
        self._lost_event = threading.Event()
        self._thread = None
        self._error_message = None

    def start(self):
        """启动后台心跳线程。"""
        if self._thread is not None:
            raise RuntimeError("心跳线程已经启动")

        self._thread = threading.Thread(
            target=self._run,
            name=f"task-heartbeat-{self.task_id}",
            daemon=True,
        )
        self._thread.start()
        return self

    def _run(self):
        consecutive_failures = 0

        while not self._stop_event.wait(self.interval):
            try:
                success = heartbeat_task(
                    self.task_id,
                    self.worker_id,
                    self.lease_version,
                )

                if not success:
                    self._error_message = "任务租约已被其他执行器接管"
                    self._lost_event.set()
                    return

                consecutive_failures = 0

            except Exception as exc:
                consecutive_failures += 1
                # Driver exceptions may contain SQL, paths or credentials.
                # Keep only the exception type in state exposed to callers.
                self._error_message = (
                    f"心跳数据库异常 "
                    f"({consecutive_failures}/{self.max_failures}): "
                    f"{type(exc).__name__}"
                )

                if consecutive_failures >= self.max_failures:
                    self._lost_event.set()
                    return

    def raise_if_lost(self):
        """主线程在关键操作前检查租约状态。"""
        if self._lost_event.is_set():
            raise TaskLeaseLostError(
                self._error_message or "任务租约已失效"
            )

    def stop(self):
        """停止心跳并检查后台线程是否真正退出。"""
        self._stop_event.set()

        if self._thread is None:
            return True

        self._thread.join(
            timeout=max(self.interval + 5, 10)
        )

        if self._thread.is_alive():
            self._error_message = "心跳线程停止超时，后台线程仍在运行"
            self._lost_event.set()
            return False

        return True


    def __enter__(self):
        return self.start()


    def __exit__(self, exc_type, exc_value, traceback):
        stopped = self.stop()

        # 如果原本已有异常，保留原始异常，不用租约异常覆盖根因。
        if exc_type is not None:
            return False

        if not stopped:
            raise TaskLeaseLostError(self._error_message)

        # 关闭线程后再检查一次，捕获最后一次业务操作期间发生的租约丢失。
        self.raise_if_lost()
        return False
