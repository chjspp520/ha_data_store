"""ha_data_store 本地文件日志模块。

特性：
  - 每日一个日志文件，保存在集成目录 logs/ 下
  - 自动保留最近 7 天日志，旧日志自动清理
  - 线程安全，支持从线程池调用
  - **写日志不阻塞事件循环**（见下方「为什么要 QueueHandler」）
  - 提供日志文件列表读取 API（供前台查看）

为什么要 QueueHandler
--------------------
`_log()` 会被 async 回调直接调用（例如 `FootprintManager._tick_watch`）。
如果 logger 里直接挂 `logging.FileHandler`，它的 `emit()` 会 `open()` 文件 ——
这在事件循环里就是**阻塞调用**，HA 会记一条：

    Detected blocking call to open with args ('.../2026-12-03.log', 'a')
    inside the event loop by custom integration 'ha_data_store'

于是改成标准的两段式：
    `logger.info()` → `QueueHandler`（只是 put 进内存队列，非阻塞）
    `QueueListener`（后台线程）→ `_DailyFileHandler.emit()`（真正开文件、写盘）

这样无论从事件循环还是线程池调用，都不会阻塞事件循环。
"""
from __future__ import annotations

import glob
import logging
import logging.handlers
import os
import queue
import threading
from datetime import datetime, timedelta

_LOGGER = logging.getLogger(__name__)


# =========================================================================== #
#  按天切文件的 handler（只在 QueueListener 的后台线程里被调用）                    #
# =========================================================================== #
class _DailyFileHandler(logging.Handler):
    """每天一个文件；跨天自动切换；文件被外部删除时自动重建。

    ⚠️ 这个 handler 的 `emit()` 会做**文件 IO**，所以它只能挂在
    `QueueListener` 上（后台线程），不能直接挂到事件循环会碰到的 logger 上。
    """

    def __init__(self, log_dir: str, keep_days: int = 7) -> None:
        super().__init__()
        self._log_dir = log_dir
        self._keep_days = keep_days
        self._current = ""
        self._stream = None
        self._lock = threading.Lock()
        self._tick = 0          # 用来把"文件是否被外部删除"的检查降频

    # ---- 内部 ---- #
    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:  # noqa: BLE001
                pass
            self._stream = None

    def _open_today(self) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        self._tick += 1
        if today == self._current and self._stream is not None:
            # 文件被外部删了（用户点了「清除日志」）→ 重建，否则日志静默丢失。
            # 但不能每条日志都 stat 一次：降频到每 100 条检查一回，
            # 用户点完清除后最多丢 99 条就会重新建文件。
            if self._tick % 100:
                return
            if os.path.exists(os.path.join(self._log_dir, f"{today}.log")):
                return
        self._close_stream()
        os.makedirs(self._log_dir, exist_ok=True)
        self._stream = open(
            os.path.join(self._log_dir, f"{today}.log"), "a", encoding="utf-8"
        )
        self._current = today
        self._cleanup()

    def _cleanup(self) -> None:
        cutoff = datetime.now() - timedelta(days=self._keep_days)
        for filepath in glob.glob(os.path.join(self._log_dir, "*.log")):
            try:
                date_str = os.path.basename(filepath).replace(".log", "")
                file_date = datetime.strptime(date_str, "%Y-%m-%d")
                if file_date < cutoff:
                    os.remove(filepath)
            except (ValueError, OSError):
                # 文件名不是日期格式（或删不掉）→ 跳过，不影响写日志
                pass

    # ---- 对外 ---- #
    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record) + "\n"
            with self._lock:
                self._open_today()
                if self._stream is not None:
                    self._stream.write(line)
                    self._stream.flush()
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def close(self) -> None:
        with self._lock:
            self._close_stream()
        super().close()


# =========================================================================== #
#  每日滚动日志记录器                                                            #
# =========================================================================== #
class DailyRotatingLogger:
    """线程安全、不阻塞事件循环的每日滚动日志记录器。

    写日志只是把 record 放进内存队列；真正的开文件/写盘在 `QueueListener`
    的后台线程里做。
    """

    def __init__(self, log_dir: str, keep_days: int = 7) -> None:
        self._log_dir = log_dir
        self._keep_days = keep_days

        self._logger = logging.getLogger("ha_data_store_local")
        self._logger.setLevel(logging.DEBUG)
        self._logger.handlers.clear()
        # 只写自己的日志文件，不再向 HA 根日志传播：
        # 否则启动时几十个实体的 [device]/[attr] 记录会把 HA 日志刷到 200 条限流。
        # 管理页「日志」仍直接读 logs/*.log，不受影响。
        self._logger.propagate = False

        os.makedirs(log_dir, exist_ok=True)

        # ① 真正写盘的 handler（后台线程专用）
        self._file_handler = _DailyFileHandler(log_dir, keep_days)
        self._file_handler.setLevel(logging.DEBUG)
        self._file_handler.setFormatter(logging.Formatter(
            "[%(asctime)s] [%(levelname)-7s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))

        # ② 后台监听线程
        self._queue: queue.SimpleQueue = queue.SimpleQueue()
        self._listener = logging.handlers.QueueListener(
            self._queue, self._file_handler, respect_handler_level=True
        )
        self._listener.start()

        # ③ 事件循环侧只挂这个（put 队列，非阻塞）
        self._queue_handler = logging.handlers.QueueHandler(self._queue)
        self._queue_handler.setLevel(logging.DEBUG)
        self._logger.addHandler(self._queue_handler)

    # ------------------------------------------------------------------ #
    #  公开写方法（全部非阻塞）                                              #
    # ------------------------------------------------------------------ #
    def debug(self, msg: str, *args) -> None:
        self._logger.debug(msg, *args)

    def info(self, msg: str, *args) -> None:
        self._logger.info(msg, *args)

    def warning(self, msg: str, *args) -> None:
        self._logger.warning(msg, *args)

    def error(self, msg: str, *args) -> None:
        self._logger.error(msg, *args)

    def exception(self, msg: str, *args) -> None:
        self._logger.exception(msg, *args)

    def close(self) -> None:
        """停止后台线程并收尾（集成卸载时调用，否则线程会常驻）。"""
        try:
            self._listener.stop()      # 会先把队列里剩余记录 flush 掉
        except Exception:  # noqa: BLE001
            pass
        try:
            self._logger.removeHandler(self._queue_handler)
        except Exception:  # noqa: BLE001
            pass
        try:
            self._file_handler.close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ #
    #  日志文件查询（供日志查看器 API 使用）                                   #
    # ------------------------------------------------------------------ #
    @property
    def log_dir(self) -> str:
        return self._log_dir

    def get_log_files(self) -> list[dict]:
        """返回日志文件列表，按日期降序。"""
        files: list[dict] = []
        for filepath in sorted(
            glob.glob(os.path.join(self._log_dir, "*.log")), reverse=True,
        ):
            fname = os.path.basename(filepath)
            try:
                date_str = fname.replace(".log", "")
                size = os.path.getsize(filepath)
                files.append({
                    "date": date_str,
                    "filename": fname,
                    "size": size,
                    "size_str": f"{size / 1024:.1f} KB" if size >= 1024 else f"{size} B",
                })
            except (ValueError, OSError) as exc:
                _LOGGER.debug("logger.py:136 忽略异常: %s", exc)
        return files

    def read_log_content(self, date_str: str, tail_bytes: int = 200 * 1024) -> str | None:
        """读取指定日期日志内容，默认取末尾 200KB。"""
        filepath = os.path.join(self._log_dir, f"{date_str}.log")
        if not os.path.exists(filepath):
            return None
        try:
            file_size = os.path.getsize(filepath)
            if file_size <= tail_bytes:
                with open(filepath, "r", encoding="utf-8") as f:
                    return f.read()
            # 只读末尾 tail_bytes，跳过首行（可能不完整）
            with open(filepath, "r", encoding="utf-8") as f:
                f.seek(file_size - tail_bytes)
                f.readline()  # skip partial first line
                return f.read()
        except OSError:
            return None


# =========================================================================== #
#  全局单例                                                                    #
# =========================================================================== #
_LOCAL_LOGGER: DailyRotatingLogger | None = None


def setup_local_logger(log_dir: str, keep_days: int = 7) -> DailyRotatingLogger:
    """初始化并返回全局本地日志记录器（阻塞函数，请在 executor 中调用）。"""
    global _LOCAL_LOGGER
    if _LOCAL_LOGGER is not None:
        try:
            _LOCAL_LOGGER.close()
        except Exception:  # noqa: BLE001
            pass
    _LOCAL_LOGGER = DailyRotatingLogger(log_dir, keep_days)
    return _LOCAL_LOGGER


async def async_setup_local_logger(hass, log_dir: str, keep_days: int = 7) -> DailyRotatingLogger:
    """异步初始化本地日志记录器，避免阻塞事件循环。"""
    return await hass.async_add_executor_job(setup_local_logger, log_dir, keep_days)


def get_logger() -> DailyRotatingLogger | None:
    """获取全局本地日志记录器（可能为 None，若尚未调用 setup_logger）。"""
    return _LOCAL_LOGGER


def close_local_logger() -> None:
    """停止后台线程（集成卸载时调用）。"""
    global _LOCAL_LOGGER
    if _LOCAL_LOGGER is not None:
        try:
            _LOCAL_LOGGER.close()
        except Exception:  # noqa: BLE001
            pass
        _LOCAL_LOGGER = None
