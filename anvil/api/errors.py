"""错误类型 —— 与 HTTP 解耦的错误分类。

Web 层负责把 :class:`ErrorKind` 映射成状态码, 这里只管语义。
"""

from __future__ import annotations

from enum import StrEnum


class ErrorKind(StrEnum):
    """错误类别。取值同时用作 ``/api`` 响应里的 ``error.kind``。"""

    NOT_FOUND = "not_found"
    """会话或资源不存在。"""

    BAD_REQUEST = "bad_request"
    """参数不合法 (未知 mode、空消息等)。"""

    BUSY = "busy"
    """该会话已有任务在跑。"""

    LLM_ERROR = "llm_error"
    """上游模型调用失败。"""

    INTERNAL = "internal"
    """其它未预期错误。"""


class ApiError(Exception):
    """API 层抛出的唯一异常类型。

    Attributes:
        kind: 错误类别。
        message: 给人看的说明。
    """

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message

    def to_dict(self) -> dict:
        """转成响应体片段。"""
        return {"error": {"kind": str(self.kind), "message": self.message}}


#: HTTP 状态码映射。Web 层直接用, 避免各处理器各写一份。
HTTP_STATUS: dict[ErrorKind, int] = {
    ErrorKind.NOT_FOUND: 404,
    ErrorKind.BAD_REQUEST: 400,
    ErrorKind.BUSY: 409,
    ErrorKind.LLM_ERROR: 502,
    ErrorKind.INTERNAL: 500,
}


def not_found(message: str) -> ApiError:
    return ApiError(ErrorKind.NOT_FOUND, message)


def bad_request(message: str) -> ApiError:
    return ApiError(ErrorKind.BAD_REQUEST, message)


def busy(message: str) -> ApiError:
    return ApiError(ErrorKind.BUSY, message)


def llm_error(message: str) -> ApiError:
    return ApiError(ErrorKind.LLM_ERROR, message)
