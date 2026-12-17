
import threading

from sqlalchemy import update

from ashare.database import (
    CollectTask,
    now_shanghai_naive,
)


# 租约参数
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

    result = session.execute(
        update(CollectTask)
        .where(
            CollectTask.id == task_id,
            CollectTask.worker_id == worker_id,
            CollectTask.lease_version == lease_version,
            CollectTask.status.in_(allowed_statuses),
        )
        .values(heartbeat_at=now_shanghai_naive())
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
        with session.begin():
            validate_task_lease(
                session=session,
                task_id=task_id,
                worker_id=worker_id,
                lease_version=lease_version,
            )

        return True

    except TaskLeaseLostError:
        return False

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
        self.task_id = task_id
        self.worker_id = worker_id
        self.lease_version = lease_version
        self.interval = interval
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
                self._error_message = (
                    f"心跳数据库异常 "
                    f"({consecutive_failures}/{self.max_failures}): {exc}"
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

        # 如果原本没有异常，但心跳线程未能退出，
        # 则将其作为租约安全异常抛出。
        if not stopped and exc_type is None:
            raise TaskLeaseLostError(self._error_message)

        # 如果原本已有异常，保留原始异常，不用停止异常覆盖它。
        return False
