"""The request log: one line per request and one per step in it (tool, call to the API, call to Groq).

A line says who asked (agency, user, caller), the full address, the input, the output, how long it took and, after a
failure, the error with the file and line. Lines go to the monitoring database in the background (sql/monitoring_db.sql),
so a slow or missing database never delays or breaks an answer. Tokens and keys are never in a line.
"""

import json
import logging
import queue
import re
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pymssql
from starlette.datastructures import URL, Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("wp360_mcp")

MAX_TEXT = 8000  # characters of the input and of the output
MAX_ERROR = 2000
QUIET = {"/", "/health"}  # the log page and the health check of Render: only their failures are logged
_CODE = Path(__file__).parent


@dataclass
class Line:
    """The names are the columns of dbo.McpLogs."""

    RequestId: str
    Step: str
    Target: str
    EventTime: str = ""
    AgencyId: int | None = None
    UserId: int | None = None
    CallerIp: str | None = None
    CallerAgent: str | None = None
    StatusCode: int | None = None
    Success: bool = True
    DurationMs: int = 0
    Input: Any = None
    Output: Any = None
    Error: str | None = None
    ErrorLocation: str | None = None

    def fail(self, error: BaseException | str, location: str | None = None) -> None:
        """Keeps the first error: that is where it went wrong."""
        self.Success = False
        if self.Error is None:
            self.Error = _describe(error)[:MAX_ERROR]
            self.ErrorLocation = location or (_raised_at(error) if isinstance(error, BaseException) else None)


class LogStore:
    """Saves lines in the monitoring database from its own thread, and remembers the last ones itself."""

    RETRY_SECONDS = 30
    MAX_TRIES = 20

    def __init__(self, database: dict[str, Any] | None, enabled: bool):
        self.enabled = enabled
        self._database = database if enabled else None
        self._waiting: queue.Queue[Line | None] = queue.Queue(maxsize=1000)
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self.recent: deque[Line] = deque(maxlen=300)
        self.problem = "MONITORING_DB is not set, so nothing is saved." if enabled and not database else ""

    def add(self, line: Line) -> None:
        self.recent.append(line)
        # What Render shows: no input, output, query or error text, because those can hold private data.
        logger.log(
            logging.INFO if line.Success else logging.WARNING,
            "request=%s step=%s target=%s agency=%s user=%s status=%s ok=%s ms=%s at=%s",
            line.RequestId[:8], line.Step, line.Target.split("?")[0], line.AgencyId, line.UserId, line.StatusCode,
            line.Success, line.DurationMs, line.ErrorLocation,
        )  # fmt: skip
        if self._database:
            try:
                self._waiting.put_nowait(line)
            except queue.Full:
                logger.error("The log queue is full; a line is not saved.")

    def start(self) -> None:
        if self._database:
            self._thread = threading.Thread(target=self._save_all, name="request-log", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Saves what is still waiting, for a few seconds at most."""
        self._stopping.set()
        if self._thread:
            try:
                self._waiting.put_nowait(None)
            except queue.Full:
                pass
            self._thread.join(timeout=8)

    def read(self, agency: int | None, user: int | None, only_failed: bool, before: int | None) -> list[dict[str, Any]]:
        """The newest requests in the database, each followed by its steps."""
        if not self._database:
            raise LookupError("No lines are saved.")
        with self._connect() as db, db.cursor(as_dict=True) as cursor:
            cursor.execute(
                "EXEC dbo.usp_McpLog_Get @AgencyId=%s, @UserId=%s, @OnlyFailed=%s, @BeforeId=%s",
                (agency, user, int(only_failed), before),
            )
            return cursor.fetchall()

    def read_recent(self, agency: int | None, user: int | None, only_failed: bool) -> list[dict[str, Any]]:
        """The same from memory, for when the database cannot be used."""
        lines = list(self.recent)
        found = []
        for request in reversed([line for line in lines if line.Step == "Request"]):
            steps = [line for line in lines if line.RequestId == request.RequestId and line is not request]
            if (
                (agency is None or request.AgencyId == agency)
                and (user is None or request.UserId == user)
                and (not only_failed or not all(line.Success for line in [request, *steps]))
            ):
                found += [asdict(line) for line in [request, *sorted(steps, key=lambda s: s.EventTime)]]
        return found

    @staticmethod
    def explain(error: Exception) -> str:
        """The message of SQL Server without the notes that the driver adds."""
        text = error.args[-1] if error.args else error
        text = text[-1] if isinstance(text, tuple) else text
        text = text.decode(errors="replace") if isinstance(text, bytes) else str(text)
        text = re.sub(r"DB-Lib error message \d+, severity \d+:|General SQL Server error: Check messages.*", " ", text)
        return " ".join(text.split())[:300]

    def _connect(self) -> Any:
        # The lines hold private data and cross the internet, so never without encryption.
        return pymssql.connect(**(self._database or {}), login_timeout=10, timeout=20, autocommit=True, encryption="require")

    def _save_all(self) -> None:
        ended = False
        while not ended:
            batch = [self._waiting.get()]
            while len(batch) < 100 and not self._waiting.empty():
                batch.append(self._waiting.get_nowait())
            ended = None in batch
            lines = [asdict(line) for line in batch if line]
            if lines:
                self._save(json.dumps(lines, ensure_ascii=False))

    def _save(self, lines: str) -> None:
        for _ in range(self.MAX_TRIES):
            try:
                with self._connect() as db, db.cursor() as cursor:
                    cursor.execute("EXEC dbo.usp_McpLog_Add @Lines=%s", (lines,))
                self.problem = ""
                return
            except Exception as e:  # whatever it is, the server must go on and say so on the page
                self.problem = f"Saving in the monitoring database fails: {self.explain(e)}"
                logger.error("%s", self.problem)
            if self._stopping.wait(self.RETRY_SECONDS):
                break
        logger.error("Log lines are lost because the monitoring database did not accept them.")


@dataclass
class _Request:
    store: LogStore
    line: Line


_current: ContextVar[_Request | None] = ContextVar("wp360_request", default=None)


@contextmanager
def step(kind: str, target: str, given: Any = None) -> Iterator[Line]:
    """Logs one step of the current request. An exception is logged and goes on."""
    request = _current.get()
    line = Line(request.line.RequestId if request else "", kind, target, Input=given)
    if request is None:  # not inside a request, for example in a test
        yield line
        return
    line.AgencyId, line.UserId = request.line.AgencyId, request.line.UserId
    with _timed(request.store, line):
        yield line


def note_failure(error: BaseException | str, location: str | None = None) -> None:
    """Remembers why the current request will be refused."""
    if request := _current.get():
        request.line.fail(error, location)


def here(up: int = 0) -> str:
    """The place in the code that calls this, or `up` calls above it."""
    frame = traceback.extract_stack(limit=up + 2)[0]
    return _place(frame.filename, frame.lineno, frame.name)


class RequestLog:
    """ASGI middleware: the line of the request itself."""

    def __init__(self, app: ASGIApp, store: LogStore, read_user: Callable[[str], Any], public_url: str):
        self._app = app
        self._store = store
        self._read_user = read_user
        self._public_url = public_url

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self._app(scope, receive, send)
        headers = Headers(scope=scope)
        url = URL(scope=scope)
        address = f"{self._public_url}{url.path}" + (f"?{url.query}" if url.query else "")
        line = Line(uuid4().hex, "Request", f"{scope['method']} {address}")
        client = scope.get("client")
        line.CallerIp = (headers.get("x-forwarded-for", "").split(",")[0].strip() or (client[0] if client else ""))[:45]
        line.CallerAgent = headers.get("user-agent", "")[:200]
        given, answer = bytearray(), bytearray()

        async def logged_receive() -> Message:
            message = await receive()
            _keep(given, message)
            return message

        async def logged_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                line.StatusCode = message["status"]
            _keep(answer, message)
            await send(message)

        reset = _current.set(_Request(self._store, line))
        try:
            with _timed(self._store, line, quiet=url.path in QUIET):
                scheme, _, token = headers.get("authorization", "").partition(" ")
                if scheme.lower() == "bearer" and (user := self._read_user(token)):
                    line.AgencyId, line.UserId = user.agency_id, user.user_id
                try:
                    await self._app(scope, logged_receive, logged_send)
                except Exception:
                    line.StatusCode = line.StatusCode or 500
                    raise
                finally:
                    line.Input, line.Output = bytes(given), bytes(answer)
                if line.StatusCode and line.StatusCode < 400:
                    line.Success, line.Error, line.ErrorLocation = True, None, None
                else:
                    line.fail(f"HTTP {line.StatusCode}: there is no such page, or the request itself is wrong.")
        finally:
            _current.reset(reset)


@contextmanager
def _timed(store: LogStore, line: Line, quiet: bool = False) -> Iterator[None]:
    line.EventTime = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="microseconds")
    started = time.perf_counter()
    try:
        yield
    except BaseException as e:
        line.fail(e)
        raise
    finally:
        line.DurationMs = round((time.perf_counter() - started) * 1000)
        if not (quiet and line.Success):
            line.Input, line.Output, line.Error = _text(line.Input), _text(line.Output), _text(line.Error)
            line.Target = line.Target[:1000]
            store.add(line)


def _keep(kept: bytearray, message: Message) -> None:
    if len(kept) < MAX_TEXT * 4:  # a character takes at most 4 bytes
        kept += message.get("body", b"")[: MAX_TEXT * 4]


def _text(value: Any) -> str | None:
    if value is None or value == b"" or value == "":
        return None
    if isinstance(value, bytes):
        value = value.decode(errors="replace")
    elif not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, default=str)
    value = value.encode(errors="replace").decode()  # half characters cannot be saved
    return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "… (shortened)"


def _causes(error: BaseException) -> list[BaseException]:
    """The error and what led to it, the first cause last."""
    chain = [error]
    while (cause := chain[-1].__cause__ or chain[-1].__context__) and cause not in chain:
        chain.append(cause)
    return chain


def _describe(error: BaseException | str) -> str:
    if isinstance(error, str):
        return error
    return " <- ".join(dict.fromkeys(f"{type(e).__name__}: {e}" for e in _causes(error)))


def _raised_at(error: BaseException) -> str | None:
    """The last line of our own code before the first cause."""
    for cause in reversed(_causes(error)):
        own = [f for f in traceback.extract_tb(cause.__traceback__) if _is_own(f.filename)]
        if own:
            return _place(own[-1].filename, own[-1].lineno, own[-1].name)
    return None


def _is_own(filename: str) -> bool:
    path = Path(filename)
    return path.parent == _CODE and path.name != "log.py"


def _place(filename: str, number: int | None, function: str) -> str:
    return f"wp360_mcp/{Path(filename).name}:{number} in {function}"
