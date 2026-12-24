"""MCP server 的响应格式化与宿主转发层。

`_result` / `_tool_error` 是纯函数；`_run_locked` / `_artifact_access` 的真实
实现在 server.py（与串行锁、COM 懒加载同址），headless 工具模块与测试都依赖
``server.<name>`` 这一模块命名空间作为 monkeypatch 边界，因此这里只保留
**调用时按名解析宿主** 的转发代理，禁止绑定导入宿主函数。
"""
from __future__ import annotations

import json
from typing import Any, Dict

from scripts.core.execution import normalize_tool_payload  # noqa: E402
from mcp_models import ResponseFormat  # noqa: E402

# 宿主（server.py 以脚本运行时是 __main__）在导入时注册自己的命名空间；
# headless 工具与测试 patch 的都是这个命名空间里的名字。
_HOST_NAMESPACES: list[dict] = []


def register_host_namespace(namespace: dict) -> None:
    """server.py 在模块级调用：注册供 _run_locked/_artifact_access 解析的宿主。"""
    if not any(namespace is ns for ns in _HOST_NAMESPACES):
        _HOST_NAMESPACES.append(namespace)


def _resolve_host(name: str):
    """按名在宿主命名空间解析函数；每次调用时解析，保证 monkeypatch 生效。"""
    for ns in _HOST_NAMESPACES:
        if name in ns:
            return ns[name]
    raise RuntimeError(
        f"宿主命名空间未注册或缺少 {name}；server.py 需在导入时调用 "
        "register_host_namespace(globals())。"
    )


def _result(payload: Dict[str, Any], response_format: ResponseFormat) -> str:
    """Format a tool response as JSON or Markdown."""
    payload = normalize_tool_payload(payload)
    if response_format == ResponseFormat.JSON:
        return json.dumps(payload, ensure_ascii=False, indent=2)
    lines = [f"# {payload.get('status', 'result')}"]
    for key, value in payload.items():
        if key == "status":
            continue
        if isinstance(value, (dict, list)):
            rendered = json.dumps(value, ensure_ascii=False, indent=2)
            lines.append(f"- **{key}**:\n```json\n{rendered}\n```")
        else:
            lines.append(f"- **{key}**: {value}")
    return "\n".join(lines)


def _tool_error(exc: Exception, response_format: ResponseFormat = ResponseFormat.JSON) -> str:
    """Return actionable tool error content."""
    payload = {
        "status": "error",
        "error_type": type(exc).__name__,
        "message": str(exc),
        "suggestion": (
            "Confirm SolidWorks is installed/running, the active document is correct, "
            "components are resolved, and file paths are absolute Windows paths."
        ),
    }
    code = getattr(exc, "code", None)
    if code:
        payload["error_code"] = str(code)
        payload["retryable"] = False
        if str(code) == "SW_HOLE_NOT_CREATED":
            payload["diagnostics"] = exc.diagnostics
            payload["suggestion"] = (
                "Retain the failed sketch and inspect its selection, plane, cut direction and body intersection. "
                "If the material lies on the opposite side of the sketch plane, retry explicitly with "
                "reverse_direction=true after confirming the geometry. Record the SolidWorks revision and a copy "
                "of the reproduction part; do not automatically retry."
            )
        if hasattr(exc, "warnings") and hasattr(exc, "error_code"):
            payload["file_load_errors"] = exc.error_code
            payload["file_load_warnings"] = exc.warnings
        if str(code) in {"SW_DOCUMENT_BUDGET", "SW_DOCUMENT_STATE_UNAVAILABLE", "SW_INSTANCE_NOT_READY", "SW_PROCESS_STATE_UNAVAILABLE", "SW_VERSION_MISMATCH", "SW_INSTANCE_MISMATCH", "SW_PACK_AND_GO_TIMEOUT", "SW_PACK_AND_GO_WORKER_PROTOCOL"}:
            payload["status"] = "blocked"
    return _result(payload, response_format)


def _run_locked(operation, response_format: ResponseFormat, load_automation: bool = True,
                timeout_seconds: float | None = None):
    """转发到宿主的串行锁实现（见 server.py::_run_locked）。"""
    host = _resolve_host("_run_locked")
    if timeout_seconds is None:
        return host(operation, response_format, load_automation=load_automation)
    return host(operation, response_format, load_automation=load_automation,
                timeout_seconds=timeout_seconds)


def _artifact_access():
    """转发到宿主的产物账本实现（见 server.py::_artifact_access）。"""
    return _resolve_host("_artifact_access")()
