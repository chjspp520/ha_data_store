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
import re
import threading
import time
from datetime import datetime, timedelta

_LOGGER = logging.getLogger(__name__)

# 日志查看页按行倒序渲染：任何一条记录（含异常堆栈、用户数据里的换行）都必须压成单行，
# 否则一条记录会被拆散倒置、甚至可被伪造为多条日志。这里在落盘前统一净化。
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_log_line(text: str) -> str:
    """把日志文本压成单行：换行替换为 ' | '，剔除除制表符外的控制字符。"""
    s = str(text if text is not None else "")
    s = s.replace("\r\n", " | ").replace("\n", " | ").replace("\r", " | ")
    return _CTRL_CHARS_RE.sub("", s)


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
        self._flush_n = 0       # 批量 flush：累计写入条数
        self._last_flush = 0.0  # 上次 flush 时间（单调时钟）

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
            line = sanitize_log_line(self.format(record)) + "\n"
            with self._lock:
                self._open_today()
                if self._stream is not None:
                    self._stream.write(line)
                    self._flush_n += 1
                    now = time.monotonic()
                    # 批量 flush：每 50 条或每 1 秒一次，避免逐条日志都触发磁盘写
                    if self._flush_n >= 50 or (now - self._last_flush) >= 1.0:
                        self._stream.flush()
                        self._flush_n = 0
                        self._last_flush = now
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def close(self) -> None:
        with self._lock:
            self._close_stream()
        super().close()


# =========================================================================== #
#  每日滚动日志记录器                                                            #
# =========================================================================== #
LOG_QUEUE_MAX = 10000   # 本地日志内存队列上限（满了丢最旧，保证内存有界）


class _BoundedQueueHandler(logging.handlers.QueueHandler):
    """有界队列版的 QueueHandler：队列满时丢弃最旧一条再入队（不阻塞、不抛错）。"""

    def __init__(self, queue_obj: "queue.Queue") -> None:
        super().__init__(queue_obj)
        self.dropped = 0

    def enqueue(self, record: logging.LogRecord) -> None:
        q = self.queue
        while True:
            try:
                q.put_nowait(record)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                    self.dropped += 1
                except queue.Empty:
                    pass


class DailyRotatingLogger:
    """线程安全、不阻塞事件循环的每日滚动日志记录器。

    写日志只是把 record 放进内存队列；真正的开文件/写盘在 `QueueListener`
    的后台线程里做。
    """

    def __init__(self, log_dir: str, keep_days: int = 7,
                 level: int = logging.INFO, queue_size: int = LOG_QUEUE_MAX) -> None:
        self._log_dir = log_dir
        self._keep_days = keep_days
        self._level = int(level or logging.INFO)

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
        self._file_handler.setLevel(self._level)
        self._file_handler.setFormatter(logging.Formatter(
            "[%(asctime)s] [%(levelname)-7s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))

        # ② 后台监听线程（有界队列，磁盘慢时丢最旧，避免内存无界增长）
        self._queue: "queue.Queue" = queue.Queue(maxsize=max(100, int(queue_size)))
        self._listener = logging.handlers.QueueListener(
            self._queue, self._file_handler, respect_handler_level=True
        )
        self._listener.start()

        # ③ 事件循环侧只挂这个（put 队列，非阻塞）；默认 INFO，DEBUG 事件在入队前过滤
        self._queue_handler = _BoundedQueueHandler(self._queue)
        self._queue_handler.setLevel(self._level)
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
        """读取指定日期日志内容，默认取末尾 200KB；严格限制在日志目录内。"""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(date_str or "")):
            return None
        from ..security import paths as _sec_paths
        try:
            filepath = _sec_paths.resolve_under_root(
                os.path.abspath(self._log_dir), f"{date_str}.log",
                expect="file", must_exist=True,
            )
        except _sec_paths.PathDenied:
            return None
        try:
            file_size = os.path.getsize(filepath)
            # 二进制读取末尾，避免中文 UTF-8 多字节字符被截断导致 UnicodeDecodeError
            with open(filepath, "rb") as f:
                if file_size > tail_bytes:
                    f.seek(file_size - tail_bytes)
                    f.readline()  # 丢弃可能不完整的首行
                return f.read().decode("utf-8", errors="replace")
        except (OSError, UnicodeError):
            return None


# =========================================================================== #
#  全局单例                                                                    #
# =========================================================================== #
_LOCAL_LOGGER: DailyRotatingLogger | None = None


def setup_local_logger(log_dir: str, keep_days: int = 7) -> DailyRotatingLogger:
    """初始化并返回全局本地日志记录器（阻塞函数，请在 executor 中调用）。

    默认只落 INFO 及以上；排查问题时可设环境变量 `HDS_LOCAL_LOG_LEVEL=DEBUG` 打开 DEBUG。
    """
    global _LOCAL_LOGGER
    if _LOCAL_LOGGER is not None:
        try:
            _LOCAL_LOGGER.close()
        except Exception:  # noqa: BLE001
            pass
    raw_level = str(os.environ.get("HDS_LOCAL_LOG_LEVEL") or "INFO").strip().upper()
    level = getattr(logging, raw_level, logging.INFO)
    if not isinstance(level, int):
        level = logging.INFO
    _LOCAL_LOGGER = DailyRotatingLogger(log_dir, keep_days, level=level)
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
