"""
SolidWorks MCP Server.

This MCP server wraps the existing solidworks-automation skill scripts so MCP
clients can operate a local Windows SolidWorks desktop session through Python
COM. It intentionally serializes all tool calls because SolidWorks COM is a
single-user desktop automation surface.

It speaks MCP over ``stdio`` by default. Pass ``--transport streamable-http`` to
serve the same tools over HTTP instead, so a client running on another machine
can connect without spawning a local child process.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.util
import json
import math
import os
import platform
import sys
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any, Dict

from mcp.server.fastmcp import Context
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, TextContent


_MCP_STDOUT = sys.stdout
for _stream in (_MCP_STDOUT, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")
if __name__ == "__main__":
    sys.stdout = sys.stderr


SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
REPO_DIR = SERVER_DIR.parent
SCRIPTS_DIR = REPO_DIR / "scripts"
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from scripts.sw_preflight import missing_com_dependencies, solidworks_installed  # noqa: E402
from scripts.core.execution import normalize_tool_payload  # noqa: E402
from artifact_access import ArtifactAccess  # noqa: E402
from document_identity import has_bound_document, verify_bound_document  # noqa: E402



# ---------------------------------------------------------------------------
# 模块拆分兼容层：实现按域维护在 mcp_models / mcp_app / mcp_runtime /
# mcp_headless_tools；这里显式 re-export 保持历史 `server.<name>` 属性访问面
# （测试与打包脚本按属性访问这些名字）。
# ---------------------------------------------------------------------------
from mcp_app import mcp  # noqa: E402,F401
from mcp_models import *  # noqa: E402,F403
from mcp_runtime import _result, _tool_error  # noqa: E402,F401
from mcp_headless_tools import (  # noqa: E402,F401
    PREVIEW_MAX_DIMENSION,
    _preview_png_bytes,
    cadstudio_resolve_backend,
    cadstudio_write_open_format,
    cadstudio_build_dxf_preview_scene,
    cadstudio_check_drc,
    cadstudio_list_drc_rules,
    cadstudio_check_dfm,
    cadstudio_check_routing,
    cadstudio_routing_preflight,
    solidworks_addin_host_status,
    cadstudio_fea_preflight,
    cadstudio_prepare_fea,
    cadstudio_run_fea,
    cadstudio_run_fea_convergence,
    cadstudio_review_advanced_geometry,
    cadstudio_create_ocp_loft,
    cadstudio_create_ocp_surface,
    cadstudio_read_artifact,
)

import mcp_runtime  # noqa: E402

# headless 工具经 mcp_runtime 转发的 _run_locked/_artifact_access 在此命名空间
# 解析；无论作为脚本运行（__main__）还是被 import（tests），注册一次即可。
mcp_runtime.register_host_namespace(globals())


pythoncom = None
_automation_loaded = False


def _load_automation_modules() -> None:
    """Lazy-load COM modules so the health tool can start without pywin32/comtypes."""
    global pythoncom, _automation_loaded
    if _automation_loaded:
        return
    from scripts.sw_preflight import import_com_dependencies
    import_com_dependencies(allow_install=False)

    connect = importlib.import_module("scripts.sw_connect")
    part = importlib.import_module("scripts.sw_part")
    appearance = importlib.import_module("scripts.sw_appearance")
    export = importlib.import_module("scripts.sw_export")
    review = importlib.import_module("scripts.sw_review")
    assembly = importlib.import_module("scripts.sw_assembly")
    motion = importlib.import_module("scripts.sw_motion")
    holes = importlib.import_module("scripts.sw_hole_features")
    document_data = importlib.import_module("scripts.sw_document_data")
    edit = importlib.import_module("scripts.sw_edit")
    delivery = importlib.import_module("scripts.sw_delivery")
    drawing = importlib.import_module("scripts.sw_drawing")
    drawing_review = importlib.import_module("scripts.sw_drawing_review")
    drawing_spec = importlib.import_module("scripts.drawing_spec")
    edge_select = importlib.import_module("scripts.sw_edge_select")
    measure = importlib.import_module("scripts.sw_measure")
    design_spec = importlib.import_module("scripts.design_spec")
    build_spec = importlib.import_module("scripts.build_from_spec")

    exports = {
        "connect_solidworks": connect.connect_solidworks,
        "create_empty_dispatch_variant": connect.create_empty_dispatch_variant,
        "get_com_member": connect.get_com_member,
        "mm": connect.mm,
        "new_document": connect.new_document,
        "open_document": connect.open_document,
        "save_document": connect.save_document,
        "extrude_boss": part.extrude_boss,
        "extrude_cut": part.extrude_cut,
        "extrude_cut_midplane": part.extrude_cut_midplane,
        "extrude_midplane": part.extrude_midplane,
        "revolve_boss": part.revolve_boss,
        "fillet": part.fillet,
        "chamfer": part.chamfer,
        "shell": part.shell,
        "linear_pattern": part.linear_pattern,
        "circular_pattern": part.circular_pattern,
        "mirror_feature": part.mirror_feature,
        "rib": part.rib,
        "sketch": part.sketch,
        "sketch_circle": part.sketch_circle,
        "sketch_rectangle": part.sketch_rectangle,
        "sketch_corner_rectangle": part.sketch_corner_rectangle,
        "sketch_line": part.sketch_line,
        "sketch_slot": part.sketch_slot,
        "sketch_polygon": part.sketch_polygon,
        "sketch_spline": part.sketch_spline,
        "auto_dimension_sketch": part.auto_dimension_sketch,
        "clear_sketch_selection_cache": part.clear_sketch_selection_cache,
        "SketchSelectionRef": part.SketchSelectionRef,
        "iter_model_edges": edge_select.iter_model_edges,
        "filter_edges": edge_select.filter_edges,
        "select_edges": edge_select.select_edges,
        "describe_convexity": edge_select.describe_convexity,
        "collect_mass_properties": measure.collect_mass_properties,
        "collect_bounding_box": measure.collect_bounding_box,
        "inspect_interference": measure.inspect_interference,
        "load_design_spec": design_spec.load_design_spec,
        "validate_design_spec": design_spec.validate_design_spec,
        "build_from_spec": build_spec.build_from_spec,
        "expand_hole_patterns": build_spec.expand_hole_patterns,
        "set_component_appearance": appearance.set_component_appearance,
        "set_document_appearance": appearance.set_document_appearance,
        "export_to_dxf": export.export_to_dxf,
        "export_to_iges": export.export_to_iges,
        "export_to_parasolid": export.export_to_parasolid,
        "export_to_pdf": export.export_to_pdf,
        "export_to_step": export.export_to_step,
        "export_to_stl": export.export_to_stl,
        "batch_export_formats": export.batch_export_formats,
        "inspect_configurations": document_data.inspect_configurations,
        "activate_configuration": document_data.activate_configuration,
        "create_configuration": document_data.create_configuration,
        "update_dimension_mm": document_data.update_dimension_mm,
        "list_dimensions": edit.list_dimensions,
        "list_feature_dimensions": edit.list_feature_dimensions,
        "delete_feature": edit.delete_feature,
        "count_top_level_documents": connect.count_top_level_documents,
        "top_level_documents": connect.top_level_documents,
        "document_budget": connect.document_budget,
        "fully_define_sketch": importlib.import_module("scripts.sw_sketch_quality").fully_define_sketch,
        "set_custom_properties": document_data.set_custom_properties,
        "export_assembly_bom_csv": delivery.export_assembly_bom_csv,
        "pack_and_go": delivery.pack_and_go,
        "run_review": review.run_review,
        "collect_geometry_measurements": review.collect_geometry_measurements,
        "validate_hole_positions": review.validate_hole_positions,
        "drawing_generate_from_spec": drawing.generate_drawing_from_spec,
        "drawing_generate_package": drawing.generate_drawing_package,
        "drawing_export_sheet_to_pdf": drawing.export_sheet_to_pdf,
        "drawing_save_review_previews": review.save_review_previews,
        "drawing_inspect_bmp_preview": review.inspect_bmp_preview,
        "drawing_inspect_structure": drawing.inspect_drawing_structure,
        "drawing_review_artifacts": drawing_review.review_drawing_artifacts,
        "drawing_load_spec": drawing_spec.load_drawing_spec,
        "drawing_validate_spec": drawing_spec.validate_drawing_spec,
        "SW_MATE_COINCIDENT": assembly.SW_MATE_COINCIDENT,
        "SW_MATE_DISTANCE": assembly.SW_MATE_DISTANCE,
        "assembly_add_component": assembly.add_component,
        "add_concentric_mate_by_cylinders": assembly.add_concentric_mate_by_cylinders,
        "add_mate5_checked": assembly.add_mate5_checked,
        "collect_mate_feature_summary": assembly.collect_mate_feature_summary,
        "find_component_by_name": assembly.find_component_by_name,
        "resolve_component_reference": assembly.resolve_component_reference,
        "get_component_model": assembly.get_component_model,
        "get_component_feature_entity": assembly.get_component_feature_entity,
        "get_components": assembly.get_components,
        "resolve_component": assembly.resolve_component,
        "select_entities_for_mate": assembly.select_entities_for_mate,
        "add_constant_speed_rotary_motor_by_cylinders": motion.add_constant_speed_rotary_motor_by_cylinders,
        "calculate_and_play": motion.calculate_and_play,
        "create_motion_study": motion.create_motion_study,
        "collect_motion_study_summary": motion.collect_motion_study_summary,
        "ensure_motion_type_library": motion.ensure_motion_type_library,
        "validate_motion_studies": motion.validate_motion_studies,
        "create_blind_hole": holes.create_blind_hole,
        "create_through_hole": holes.create_through_hole,
        "create_counterbore_hole": holes.create_counterbore_hole,
        "create_countersink_hole": holes.create_countersink_hole,
        "create_semicircular_slot": holes.create_semicircular_slot,
    }
    globals().update(exports)
    pythoncom = importlib.import_module("pythoncom")
    _automation_loaded = True



_sw_lock = threading.RLock()

# 单个 SolidWorks 操作的持锁上限。超时意味着上一个操作被模态对话框阻塞，
# 必须让出控制权给调用方，而不是让整个 server 永久挂起。
DEFAULT_LOCK_TIMEOUT_SECONDS = 300.0

# swUserPreferenceIntegerValue_e：文档单位相关偏好项。
SW_UNITS_LINEAR_PREF = 46
SW_UNITS_ANGULAR_PREF = 47
SW_UNITS_DECIMALS_PREF = 48

# swLengthUnit_e / swAngleUnit_e 枚举值。
_LINEAR_UNIT_ENUM = {
    "mm": 0, "cm": 1, "m": 2, "in": 3, "ft": 4, "in_micro": 5, "mil": 6,
}
_LINEAR_UNIT_BY_ENUM = {value: key for key, value in _LINEAR_UNIT_ENUM.items()}
_ANGULAR_UNIT_ENUM = {"deg": 0, "rad": 1}
_ANGULAR_UNIT_BY_ENUM = {value: key for key, value in _ANGULAR_UNIT_ENUM.items()}

# 供超时诊断使用的锁持有者信息。诊断工具把它原样返回给用户，让工程师能判断
# 到底是哪个操作卡住了，而不是只看到一句"超时"。
_lock_state: Dict[str, Any] = {
    "acquired_at": None,
    "thread": None,
    "operation": None,
}



def _coinitialize() -> None:
    """Initialize COM for the current MCP worker thread."""
    if pythoncom is not None:
        pythoncom.CoInitialize()


def _active_model_required():
    """Return the active SolidWorks document or raise a helpful error."""
    sw, model = connect_solidworks(wait_seconds=1)
    active = sw.ActiveDoc
    # 已绑定目标时绝不能回退到 connect 返回的旧对象：活动文档可能已关闭。
    model = active if has_bound_document() else (active or model)
    if model is None:
        raise RuntimeError("No active SolidWorks document. Use solidworks_open_document or solidworks_new_document first.")
    if has_bound_document():
        # 操作在 _run_locked 持锁期间进行，核验后将同一个 model 对象交给调用方。
        verify_bound_document(get_com_member(sw, "GetProcessID"), get_com_member(model, "GetPathName"))
    return sw, model


def _active_assembly_required():
    """Return the active SolidWorks assembly document or raise a helpful error."""
    sw, model = _active_model_required()
    if int(get_com_member(model, "GetType")) != 2:
        raise RuntimeError("Active document must be an assembly (.SLDASM).")
    return sw, model


def _active_part_required():
    """Return the active SolidWorks part document or raise a helpful error."""
    sw, model = _active_model_required()
    if int(get_com_member(model, "GetType")) != 1:
        raise RuntimeError("Active document must be a part (.SLDPRT).")
    return sw, model


def _active_edit_model(component_ref=""):
    """Return the model to edit: the active document or an in-context assembly component."""
    sw, model = _active_model_required()
    reference = str(component_ref or "").strip()
    if not reference:
        return sw, model, "active"
    if int(get_com_member(model, "GetType")) != 2:
        raise RuntimeError("component 参数只能在活动装配体中使用；请先打开或激活 .SLDASM。")
    component = resolve_component_reference(model, reference)
    component_model = get_component_model(component)
    if component_model is None:
        raise RuntimeError(f"无法读取组件文档: {reference}")
    return sw, component_model, "component"


def _model_summary(model) -> Dict[str, Any]:
    """Return a compact active document summary."""
    return {
        "title": get_com_member(model, "GetTitle"),
        "path": get_com_member(model, "GetPathName"),
        "type": get_com_member(model, "GetType"),
    }


def _component_summary(component) -> Dict[str, Any]:
    """Return a compact component summary."""
    return {
        "name": get_com_member(component, "Name2"),
        "path": get_com_member(component, "GetPathName"),
        "suppressed": bool(get_com_member(component, "IsSuppressed")),
        "visible": get_com_member(component, "Visible"),
    }


def _set_component_fixed(asm_model, component, fixed: bool = True) -> bool:
    """Fix or float an assembly component through the active selection."""
    asm_model.ClearSelection2(True)
    selected = False
    try:
        selected = bool(component.Select4(False, create_empty_dispatch_variant(), False))
    except Exception:
        selected = False
    if not selected:
        selected = bool(
            asm_model.Extension.SelectByID2(
                get_com_member(component, "Name2"),
                "COMPONENT",
                0,
                0,
                0,
                False,
                0,
                create_empty_dispatch_variant(),
                0,
            )
        )
    if not selected:
        raise RuntimeError(f"Failed to select component: {get_com_member(component, 'Name2')}")
    member_name = "FixComponent" if fixed else "UnfixComponent"
    result = get_com_member(asm_model, member_name)
    asm_model.ClearSelection2(True)
    return bool(result) if result is not None else True



def _artifact_access():
    """@brief 使用既有 CAD Studio 工作目录存账本；输出根由操作员配置。"""
    import tempfile
    from apps.desktop.cad_workbench.queue_worker import default_tauri_queue_dir
    root = os.environ.get("SW_MCP_OUTPUT_ROOT") or str(Path(tempfile.gettempdir()) / "solidworks-automation-artifacts")
    queue = os.environ.get("SW_MCP_QUEUE_DIR") or str(default_tauri_queue_dir())
    return ArtifactAccess(root, queue)



def _verified_host_years(capability_id: str) -> list[int]:
    """返回能力（或清单默认）声明的已验证 SolidWorks 年份。"""
    from scripts.capabilities import capability_index, load_capabilities, verified_years

    manifest = load_capabilities()
    item = capability_index(manifest).get(capability_id, {})
    years = verified_years(item.get("verified_versions"))
    if not years:
        years = verified_years(manifest.get("verified_versions", {}).get("solidworks", []))
    return sorted(years)


def _host_version_blocked(sw, capability_id: str) -> dict[str, Any] | None:
    """连接版本不在能力已验证年份内时返回 blocked；读取失败不阻断既有流程。"""
    try:
        from scripts.sw_connect import get_sw_version

        info = get_sw_version(sw)
    except Exception:
        return None
    year = info.get("year")
    years = _verified_host_years(capability_id)
    if year is None or not years or int(year) in years:
        return None
    return {
        "status": "blocked",
        "error_code": "SW_HOST_VERSION_UNVERIFIED",
        "capability_id": capability_id,
        "host_version": int(year),
        "host_revision": info.get("revision"),
        "verified_versions": years,
        "retryable": False,
        "manual_review_required": True,
        "message": (
            f"SolidWorks {int(year)}（RevisionNumber={info.get('revision')}）不在已验证版本 {years} 内；"
            "该能力在未验证主机上可能失败或改变语义，已阻止执行。"
            "请在已验证版本上复测，或人工审查后改用交互模式并核对几何回读。"
        ),
    }



def _run_locked(operation, response_format: ResponseFormat, load_automation: bool = True,
                timeout_seconds: float = DEFAULT_LOCK_TIMEOUT_SECONDS):
    """
    Run one SolidWorks COM operation under the global lock.

    锁带超时：SolidWorks 弹出模态对话框（模板选择、许可证提示、文件覆盖确认）
    时 COM 调用会永久阻塞，若无超时的锁会让整个 MCP server 变成砖头——所有后
    续调用都排队等一个永远不会释放的锁。超时后返回结构化错误并提示调用
    solidworks_recover。
    """
    if not _sw_lock.acquire(timeout=timeout_seconds):
        payload = {
            "status": "error",
            "error_type": "SolidWorksBusyTimeout",
            "message": (
                f"等待 SolidWorks 操作锁超过 {timeout_seconds:.0f} 秒仍未获得。"
                f"上一个操作可能被模态对话框阻塞。"
            ),
            "holder": dict(_lock_state),
            "suggestion": (
                "检查 SolidWorks 主窗口是否有等待确认的对话框（模板选择/许可证/文件覆盖），"
                "手动关闭后调用 solidworks_recover 复检；必要时重启 SolidWorks。"
            ),
        }
        return _result(payload, response_format)

    _lock_state["acquired_at"] = time.time()
    _lock_state["thread"] = threading.current_thread().name
    _lock_state["operation"] = None
    try:
        if load_automation:
            _load_automation_modules()
        _coinitialize()
        with redirect_stdout(sys.stderr):
            payload = operation()
        payload = normalize_tool_payload(payload)
        if payload.get("status") not in {"error", "failed", "fail", "blocked"}:
            refs = _artifact_access().publish(payload)
            if refs:
                payload["artifact_refs"] = refs
        return _result(payload, response_format)
    except Exception as exc:
        return _tool_error(exc, response_format)
    finally:
        _lock_state["acquired_at"] = None
        _lock_state["thread"] = None
        _lock_state["operation"] = None
        _sw_lock.release()



@mcp.tool(
    name="solidworks_connect",
    title="Connect to SolidWorks",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_connect(params: SolidWorksConnectInput = SolidWorksConnectInput()) -> str:
    """Connect to a running SolidWorks instance or start one; return the SolidWorks version (revision) and active document status."""

    def op():
        kwargs = {"wait_seconds": params.wait_seconds, "visible": params.visible}
        if params.version is not None:
            kwargs["version"] = params.version
        sw, model = connect_solidworks(**kwargs)
        try:
            process_id = int(get_com_member(sw, "GetProcessID"))
            if process_id <= 0:
                process_id = None
        except Exception:
            process_id = None
        revision = str(get_com_member(sw, "RevisionNumber"))
        try:
            year = int(revision.split(".", 1)[0]) + 1992
        except (ValueError, IndexError):
            year = None
        return {
            "status": "ok",
            "revision": revision,
            "year": year,
            "process_id": process_id,
            "active_document": _model_summary(model) if model else None,
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_lookup_api",
    title="查证 SolidWorks API 接口",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
)
async def solidworks_lookup_api(params: SolidWorksApiLookupInput) -> str:
    """按接口或自然语言任务查证目标版本 API；默认按需配置依赖，可关闭自动安装和联网。"""
    from scripts.sw_api_lookup import lookup_api, lookup_task

    cancelled = threading.Event()
    try:
        kwargs = {"process_id": params.process_id, "online": not params.offline,
                  "parallel_fallback": params.parallel_fallback, "auto_install": params.auto_install,
                  "cancelled": cancelled.is_set}
        if params.task:
            result = await asyncio.to_thread(lookup_task, params.task, params.version, **kwargs)
        else:
            result = await asyncio.to_thread(lookup_api, params.interface, params.member, params.version, **kwargs)
        return _result(result, params.response_format)
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except Exception as exc:
        return _tool_error(exc, params.response_format)


def _process_private_mb(pid):
    """@brief 读取 SolidWorks 进程私有内存（Windows）；失败时返回 None。"""
    try:
        import ctypes
        from ctypes import wintypes

        class ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return None
        counters = ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(ProcessMemoryCounters)
        try:
            ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        finally:
            kernel32.CloseHandle(handle)
        return round(counters.PrivateUsage / (1024 * 1024), 1) if ok else None
    except Exception:
        return None


@mcp.tool(
    name="solidworks_health_check",
    title="Check SolidWorks Automation Health",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_health_check(params: SolidWorksHealthCheckInput = SolidWorksHealthCheckInput()) -> str:
    """Check Python dependencies, SolidWorks COM registration, optional live connection, and Motion typelib."""

    def op():
        missing = missing_com_dependencies()
        checks: Dict[str, Any] = {
            "python_executable": sys.executable,
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "missing_com_dependencies": missing,
            "solidworks_detected": solidworks_installed(),
            "server_path": str(SERVER_DIR / "server.py"),
        }
        if params.check_motion_type_library and not missing:
            _load_automation_modules()
            motion_tlb = ensure_motion_type_library(raise_on_error=False)
            checks["motion_type_library"] = motion_tlb
            checks["motion_type_library_ready"] = bool(motion_tlb)
        elif params.check_motion_type_library:
            checks["motion_type_library"] = None
            checks["motion_type_library_ready"] = False
        if params.start_solidworks and not missing:
            _load_automation_modules()
            sw, model = connect_solidworks(wait_seconds=1)
            checks["solidworks_revision"] = get_com_member(sw, "RevisionNumber")
            checks["active_document"] = _model_summary(model) if model else None
            try:
                process_id = get_com_member(sw, "GetProcessID")
                checks["documents"] = {
                    "open_total": len(get_com_member(sw, "GetDocuments") or ()),
                    "top_level": count_top_level_documents(sw),
                    "budget": document_budget(),
                }
                checks["process_memory_mb"] = _process_private_mb(process_id)
            except Exception as error:
                checks["resource_status_error"] = str(error)
        issues = []
        if checks["missing_com_dependencies"]:
            issues.append("Missing Python COM dependencies.")
        if not checks["solidworks_detected"]:
            issues.append("SolidWorks COM registration or installation was not detected.")
        if params.check_motion_type_library and not checks.get("motion_type_library_ready"):
            issues.append("Motion Study type library was not found; rotary motor tools may fail.")
        return {
            "status": "ok" if not issues else "warning",
            "checks": checks,
            "issues": issues,
        }

    return _run_locked(op, params.response_format, load_automation=False)


def _enumerate_solidworks_windows():
    """
    枚举 SolidWorks 顶层窗口，找出疑似模态对话框。

    返回 (main_window, dialogs)。模态对话框是 COM 调用永久阻塞的根因：SolidWorks
    在等待用户点击时不会响应 Automation 调用，而且不会超时。这里只枚举和报告，
    默认不代为点击——自动关闭对话框可能丢弃用户尚未保存的更改或接受错误的模板。
    """
    try:
        import win32gui  # type: ignore
    except Exception:
        return None, [], "win32gui 不可用，无法枚举窗口（pywin32 未安装或不完整）"

    dialogs = []
    main_window = None

    def visit(handle, _param):
        """@brief EnumWindows 回调，按窗口标题归类。"""
        nonlocal main_window
        if not win32gui.IsWindowVisible(handle):
            return True
        title = win32gui.GetWindowText(handle)
        if not title:
            return True
        class_name = win32gui.GetClassName(handle)
        if "SolidWorks" in class_name and "SldWorks" in class_name:
            main_window = {"handle": handle, "title": title, "class": class_name}
            return True
        # SolidWorks 的模态提示多为 #32770 标准对话框，标题常含版本号或功能名。
        if class_name == "#32770" and (
            "SolidWorks" in title or "SOLIDWORKS" in title
        ):
            dialogs.append({"handle": handle, "title": title, "class": class_name})
        return True

    try:
        win32gui.EnumWindows(visit, None)
    except Exception as exc:
        return main_window, dialogs, f"枚举窗口失败: {exc}"

    return main_window, dialogs, None


@mcp.tool(
    name="solidworks_recover",
    title="Diagnose and Recover a Blocked SolidWorks Session",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_recover(params: SolidWorksRecoverInput = SolidWorksRecoverInput()) -> str:
    """Diagnose a blocked SolidWorks session and optionally dismiss blocking modal dialogs."""

    def op():
        probe: Dict[str, Any] = {
            "lock": {
                "acquired_at": _lock_state["acquired_at"],
                "held_seconds": (
                    round(time.time() - _lock_state["acquired_at"], 1)
                    if _lock_state["acquired_at"]
                    else None
                ),
                "thread": _lock_state["thread"],
            },
            "server_alive": True,
        }

        main_window, dialogs, window_error = _enumerate_solidworks_windows()
        probe["main_window"] = main_window
        probe["blocking_dialogs"] = dialogs
        if window_error:
            probe["window_probe_error"] = window_error

        dismissed = []
        if params.dismiss_dialogs and dialogs:
            try:
                import win32con  # type: ignore
                import win32gui  # type: ignore
            except Exception as exc:
                probe["dismiss_error"] = f"无法发送关闭消息: {exc}"
            else:
                for dialog in dialogs:
                    try:
                        # WM_CLOSE 等价于点击标题栏关闭；不自动按"确定"，
                        # 以免在模板/覆盖确认框上做出用户未授权的选择。
                        win32gui.PostMessage(dialog["handle"], win32con.WM_CLOSE, 0, 0)
                        dismissed.append(dialog["title"])
                    except Exception as exc:
                        probe["dismiss_error"] = f"{dialog['title']}: {exc}"
        probe["dismissed_dialogs"] = dismissed

        # 探测 COM 是否恢复响应。
        com_status = "not_checked"
        com_detail = None
        try:
            if not missing_com_dependencies():
                if _sw_lock.acquire(timeout=params.probe_timeout_seconds):
                    try:
                        _load_automation_modules()
                        _coinitialize()
                        sw, model = connect_solidworks(wait_seconds=1)
                        com_detail = {
                            "revision": get_com_member(sw, "RevisionNumber"),
                            "active_document": _model_summary(model) if model else None,
                        }
                        com_status = "responsive"
                    finally:
                        _sw_lock.release()
                else:
                    com_status = "locked"
                    com_detail = "操作锁仍被占用，说明上一个操作尚未返回。"
        except Exception as exc:
            com_status = "error"
            com_detail = f"{type(exc).__name__}: {exc}"
        probe["com_status"] = com_status
        probe["com_detail"] = com_detail

        if com_status == "responsive":
            next_step = "会话正常，可以继续调用建模工具。"
        elif com_status == "locked":
            next_step = (
                "会话仍被占用。请切到 SolidWorks 窗口手动关闭对话框；若窗口无响应，"
                "在任务管理器中结束 SolidWorks 进程后重新调用 solidworks_connect。"
            )
        else:
            next_step = "COM 未恢复，建议重启 SolidWorks 后重新连接。"

        return {
            "status": com_status,
            "probe": probe,
            "next_step": next_step,
        }

    return _run_locked(op, params.response_format, load_automation=False,
                       timeout_seconds=params.probe_timeout_seconds)


@mcp.tool(
    name="solidworks_new_document",
    title="Create SolidWorks Document",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_new_document(params: SolidWorksNewDocumentInput) -> str:
    """Create a new part, assembly, or drawing document from a SolidWorks template."""

    def op():
        sw, _ = connect_solidworks(wait_seconds=1)
        model = new_document(sw, params.doc_type.value, template_path=params.template_path)
        return {"status": "ok", "document": _model_summary(model)}

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_create_basic_part",
    title="Create Basic SolidWorks Part",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_create_basic_part(params: SolidWorksCreateBasicPartInput) -> str:
    """Create a simple cylinder or box part with optional color and save path."""

    def op():
        sw, _ = connect_solidworks(wait_seconds=1)
        model = new_document(sw, "part")
        with sketch(model, params.plane_name) as sketch_name:
            if params.shape == BasicPartShape.CYLINDER:
                sketch_circle(model, 0.0, 0.0, mm(params.radius_mm))
            elif params.shape == BasicPartShape.BOX:
                sketch_rectangle(model, 0.0, 0.0, mm(params.width_mm), mm(params.height_mm))
            else:
                raise ValueError(f"Unsupported shape: {params.shape}")
            from scripts.sw_sketch_quality import fully_define_sketch
            sketch_quality = fully_define_sketch(model)
        feature = extrude_boss(model, sketch_name, mm(params.depth_mm))
        appearance_ok = None
        if params.color:
            appearance_ok = set_document_appearance(model, params.color)
        save_ok = None
        if params.output_path:
            save_ok = save_document(model, params.output_path)
        rebuild_ok = bool(model.ForceRebuild3(False))
        return {
            "status": "ok",
            "shape": params.shape.value,
            "sketch_quality": sketch_quality,
            "rebuild_ok": rebuild_ok,
            "feature_created": feature is not None,
            "feature_name": get_com_member(feature, "Name") if feature else None,
            "appearance_ok": appearance_ok,
            "saved": save_ok,
            "output_path": str(Path(os.path.expandvars(params.output_path)).expanduser().resolve()) if params.output_path else None,
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


def _edge_spec_from(params) -> Dict[str, Any]:
    """Build a semantic edge filter spec from a fillet/chamfer input model."""
    spec: Dict[str, Any] = {"axis": params.axis}
    if getattr(params, "convex_only", False):
        spec["convex_only"] = True
    if getattr(params, "concave_only", False):
        spec["concave_only"] = True
    for field in ("min_length_mm", "max_length_mm"):
        value = getattr(params, field, None)
        if value is not None:
            spec[field] = value
    return spec


def _run_feature_with_edges(params, edge_spec, create_feature):
    """
    Select edges by geometry, then create an edge-based feature.

    A feature tool must never fall through to "operate on whatever is currently
    selected": that silently fillets the wrong edges. So this helper refuses to
    create the feature when nothing matched, and always clears the selection
    afterwards so the next tool starts from a known state.
    """
    sw, model = _active_part_required()
    selection = select_edges(model, edge_spec)

    payload: Dict[str, Any] = {
        "status": selection["status"],
        "edge_spec": edge_spec,
        "selected_count": selection.get("selected_count", 0),
        "selected_edges": selection.get("selected", [])[:50],
    }
    if selection.get("rejected_count"):
        payload["rejected_count"] = selection["rejected_count"]
        payload["rejected_sample"] = selection.get("rejected_sample", [])[:10]
    if selection.get("errors"):
        payload["errors"] = selection["errors"][:10]

    if selection["status"] != "ok":
        payload["suggestion"] = (
            "No edges matched. Call solidworks_list_edges to see the available edges, "
            "then widen axis/length/convexity filters."
        )
        return payload

    if params.dry_run:
        payload["dry_run"] = True
        payload["note"] = "Edges match; no feature was created because dry_run=True."
        try:
            model.ClearSelection2(True)
        except Exception:
            pass
        return payload

    try:
        feature = create_feature(model, selection)
    finally:
        try:
            model.ClearSelection2(True)
        except Exception:
            pass

    payload["feature_created"] = feature is not None
    payload["feature_name"] = get_com_member(feature, "Name") if feature else None
    if feature is None:
        payload["status"] = "error"
        payload["suggestion"] = (
            "Edges were selected but the feature did not build. The most common cause is an "
            "oversized radius/distance causing self-intersection — reduce the value and retry."
        )
    elif payload["status"] != "ok":
        payload["status"] = "warn"
    return payload


@mcp.tool(
    name="solidworks_list_edges",
    title="List SolidWorks Model Edges",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_list_edges(params: SolidWorksEdgeInspectionInput = SolidWorksEdgeInspectionInput()) -> str:
    """List model edges with geometry (length, midpoint, direction, diameter, convexity).

    Use this before fillet/chamfer to find out what edge filters will match. Do not guess
    edge names: SelectByID2 edge names depend on coordinates that change whenever the model
    is edited.
    """

    def op():
        sw, model = _active_part_required()
        descriptors, errors = iter_model_edges(model)
        if not descriptors:
            return {
                "status": "error",
                "edge_count": 0,
                "edges": [],
                "errors": errors + ["No edges found. Confirm the active document is a part with solid geometry."],
            }

        edge_spec = {"axis": params.axis}
        if params.circular is not None:
            edge_spec["circular"] = params.circular
        if params.diameter_mm is not None:
            edge_spec["diameter_mm"] = params.diameter_mm
            edge_spec["diameter_tolerance_mm"] = params.diameter_tolerance_mm
        if params.min_length_mm is not None:
            edge_spec["min_length_mm"] = params.min_length_mm
        if params.max_length_mm is not None:
            edge_spec["max_length_mm"] = params.max_length_mm

        selected, rejected = filter_edges(descriptors, **edge_spec)
        if params.include_convexity:
            for descriptor in selected[: params.limit]:
                if descriptor.get("convexity") is None:
                    descriptor["convexity"] = describe_convexity(descriptor.get("edge"))

        edges = [
            {
                "index": item["index"],
                "body_index": item.get("body_index"),
                "length_mm": item.get("length_mm"),
                "mid_point_mm": item.get("mid_point_mm"),
                "direction": [round(value, 6) for value in item["direction"]] if item.get("direction") else None,
                "is_circle": item.get("is_circle"),
                "diameter_mm": item.get("diameter_mm"),
                "convexity": item.get("convexity"),
            }
            for item in selected[: params.limit]
        ]

        return {
            "status": "ok",
            "total_edge_count": len(descriptors),
            "matched_count": len(selected),
            "returned_count": len(edges),
            "truncated": len(selected) > params.limit,
            "filter": edge_spec,
            "edges": edges,
            "rejected_sample": rejected[:10],
            "errors": (errors + [item for descriptor in descriptors for item in descriptor.get("errors", [])])[:10],
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_sketch_and_extrude",
    title="Sketch a Profile and Extrude It",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_sketch_and_extrude(params: SolidWorksSketchOnPlaneInput) -> str:
    """Draw a circle, rectangle, slot, or polygon on a plane and extrude it as a boss or cut.

    This is the main modeling entry point: one call creates a sketch and the feature built
    from it, so the sketch object reference is never lost between calls. Pass
    fully_define=true and keep the returned dimension names so later edits can stay in place.
    When modifying an existing part, prefer in-place edits first (solidworks_update_dimension,
    or solidworks_delete_feature plus recreating from the retained sketch); rebuilding the
    whole model is the last resort and is far slower.
    """

    def op():
        sw, model = _active_part_required()

        if params.shape == "circle" and params.radius_mm is None:
            raise ValueError("shape='circle' requires radius_mm.")
        if params.shape == "rectangle" and (params.width_mm is None or params.height_mm is None):
            raise ValueError("shape='rectangle' requires width_mm and height_mm.")
        if params.shape == "corner_rectangle" and (params.corner_x2_mm is None or params.corner_y2_mm is None):
            raise ValueError("shape='corner_rectangle' requires corner_x2_mm and corner_y2_mm.")
        if params.shape == "slot" and (params.slot_end_x_mm is None or params.slot_end_y_mm is None):
            raise ValueError("shape='slot' requires slot_end_x_mm, slot_end_y_mm and radius_mm.")
        if params.shape == "slot" and params.radius_mm is None:
            raise ValueError("shape='slot' requires radius_mm (slot half-width).")

        with sketch(model, params.plane_name) as sketch_ref:
            if params.shape == "circle":
                sketch_circle(model, mm(params.center_x_mm), mm(params.center_y_mm), mm(params.radius_mm))
            elif params.shape == "rectangle":
                sketch_rectangle(model, mm(params.center_x_mm), mm(params.center_y_mm),
                                 mm(params.width_mm), mm(params.height_mm))
            elif params.shape == "corner_rectangle":
                sketch_corner_rectangle(model, mm(params.center_x_mm), mm(params.center_y_mm),
                                        mm(params.corner_x2_mm), mm(params.corner_y2_mm))
            elif params.shape == "slot":
                sketch_slot(model, mm(params.center_x_mm), mm(params.center_y_mm),
                            mm(params.slot_end_x_mm), mm(params.slot_end_y_mm), mm(params.radius_mm))
            elif params.shape == "polygon":
                sketch_polygon(model, mm(params.center_x_mm), mm(params.center_y_mm),
                               mm(params.radius_mm or 10.0), params.sides)
            sketch_quality = None
            if params.fully_define:
                from scripts.sw_sketch_quality import fully_define_sketch
                try:
                    sketch_quality = fully_define_sketch(model)
                except Exception as error:
                    sketch_quality = {"status": "error", "error": str(error)}

        if params.midplane and params.cut:
            feature = extrude_cut_midplane(model, sketch_ref, mm(params.depth_mm))
        elif params.midplane:
            feature = extrude_midplane(model, sketch_ref, mm(params.depth_mm))
        elif params.cut:
            feature = extrude_cut(model, sketch_ref, mm(params.depth_mm), direction=params.direction, flip=params.flip)
        else:
            feature = extrude_boss(model, sketch_ref, mm(params.depth_mm), direction=params.direction)

        if feature is None:
            return {
                "status": "error",
                "shape": params.shape,
                "feature_created": False,
                "sketch_name": str(sketch_ref),
                "suggestion": (
                    "The sketch was created but the feature did not build. Check that the profile is "
                    "closed and does not self-intersect, and that the depth is non-zero in the "
                    "extrude direction."
                ),
            }

        return {
            "status": "ok",
            "shape": params.shape,
            "feature_created": True,
            "feature_name": get_com_member(feature, "Name"),
            "sketch_name": str(sketch_ref),
            "depth_mm": params.depth_mm,
            "operation": "cut" if params.cut else ("midplane" if params.midplane else "boss"),
            "fully_defined": bool(sketch_quality and sketch_quality.get("status") == "pass"),
            "sketch_quality": sketch_quality,
            "dimensions": list_feature_dimensions(model, str(sketch_ref)),
            "feature_dimensions": list_feature_dimensions(model, str(get_com_member(feature, "Name"))),
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_extrude_sketch",
    title="Extrude An Existing Sketch",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_extrude_sketch(params: SolidWorksExtrudeSketchInput) -> str:
    """Extrude an existing sketch, so a deleted feature can be recreated without redrawing or rebuilding."""

    def op():
        _sw, model, scope = _active_edit_model(params.component)
        depth = mm(params.depth_mm)
        if params.cut and params.midplane:
            feature = extrude_cut_midplane(model, params.sketch_name, depth, direction=params.direction, flip=params.flip)
        elif params.cut:
            feature = extrude_cut(model, params.sketch_name, depth, direction=params.direction, flip=params.flip)
        elif params.midplane:
            feature = extrude_midplane(model, params.sketch_name, depth)
        else:
            feature = extrude_boss(model, params.sketch_name, depth, direction=params.direction)
        if feature is None:
            return {
                "status": "error",
                "sketch_name": params.sketch_name,
                "feature_created": False,
                "suggestion": "Check that the sketch is closed and the depth/direction reaches existing material.",
                "scope": scope,
                "document": _model_summary(model),
            }
        feature_name = str(get_com_member(feature, "Name") or "")
        return {
            "status": "ok",
            "feature_created": True,
            "feature_name": feature_name,
            "sketch_name": params.sketch_name,
            "operation": "cut" if params.cut else ("midplane" if params.midplane else "boss"),
            "dimensions": list_feature_dimensions(model, feature_name),
            "scope": scope,
            "component": params.component or None,
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_revolve",
    title="Revolve a Sketch Profile",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_revolve(params: SolidWorksRevolveInput) -> str:
    """Revolve a sketch profile about an axis to create a solid of revolution."""

    def op():
        sw, model = _active_part_required()
        feature = revolve_boss(model, params.sketch_name, math.radians(params.angle_deg),
                               params.axis_sketch_name)
        if feature is None:
            return {
                "status": "error",
                "feature_created": False,
                "suggestion": (
                    "Revolve failed. The profile must be closed and must not cross the revolve axis; "
                    "provide axis_sketch_name or pre-select a centerline/edge."
                ),
            }
        return {
            "status": "ok",
            "feature_created": True,
            "feature_name": get_com_member(feature, "Name"),
            "angle_deg": params.angle_deg,
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_fillet",
    title="Fillet Edges Selected by Geometry",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_fillet(params: SolidWorksFilletInput) -> str:
    """Round the edges that match geometric filters (axis, length, convexity).

    Use dry_run=True first to confirm which edges match. Edge names produced by
    SelectByID2 are coordinate-based and break as soon as the model is edited, so
    this tool selects by B-Rep geometry instead.
    """

    def op():
        edge_spec = _edge_spec_from(params)
        return _run_feature_with_edges(
            params, edge_spec,
            lambda model, selection: fillet(model, mm(params.radius_mm)),
        )

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_chamfer",
    title="Chamfer Edges Selected by Geometry",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_chamfer(params: SolidWorksChamferInput) -> str:
    """Chamfer the edges that match geometric filters (axis, convexity)."""

    def op():
        edge_spec = _edge_spec_from(params)
        return _run_feature_with_edges(
            params, edge_spec,
            lambda model, selection: chamfer(model, mm(params.distance_mm), params.angle_deg),
        )

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_shell",
    title="Shell the Active Part",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_shell(params: SolidWorksShellInput) -> str:
    """Hollow out the active part with a uniform wall thickness."""

    def op():
        sw, model = _active_part_required()
        faces = None
        if params.face_to_remove:
            try:
                model.ClearSelection2(True)
                model.Extension.SelectByID2(params.face_to_remove, "FACE", 0, 0, 0, False, 0,
                                            create_empty_dispatch_variant(), 0)
                faces = None
            except Exception as exc:
                return {
                    "status": "error",
                    "suggestion": f"Could not select face {params.face_to_remove!r}: {exc}. "
                                  "Use solidworks_list_edges / the SolidWorks UI to confirm the face name.",
                }
        feature = shell(model, mm(params.thickness_mm), faces)
        try:
            model.ClearSelection2(True)
        except Exception:
            pass
        if feature is None:
            return {
                "status": "error",
                "feature_created": False,
                "suggestion": (
                    "Shell failed. Thickness is usually too large relative to the smallest local "
                    "radius or wall; reduce thickness_mm."
                ),
            }
        return {
            "status": "ok",
            "feature_created": True,
            "feature_name": get_com_member(feature, "Name"),
            "thickness_mm": params.thickness_mm,
            "open_face": params.face_to_remove,
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_pattern",
    title="Pattern a Feature",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_pattern(params: SolidWorksPatternInput) -> str:
    """Create a linear or circular pattern of an existing feature (e.g. a hole or boss)."""

    def op():
        sw, model = _active_part_required()
        if params.pattern_type == "linear":
            direction = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}[params.direction]
            feature = linear_pattern(
                model, params.feature_name,
                direction[0], direction[1], direction[2],
                mm(params.spacing_mm), params.count,
            )
        else:
            if not params.axis_name:
                return {
                    "status": "error",
                    "suggestion": "Circular pattern requires axis_name (a reference axis or a circular edge).",
                }
            feature = circular_pattern(
                model, params.feature_name, params.axis_name,
                math.radians(params.angle_deg), params.count, params.equal_spacing,
            )
        try:
            model.ClearSelection2(True)
        except Exception:
            pass
        if feature is None:
            return {
                "status": "error",
                "feature_created": False,
                "suggestion": (
                    f"Pattern failed for feature {params.feature_name!r}. Confirm the feature name exists "
                    "(solidworks_inspect_configurations or the FeatureManager tree) and that the seed "
                    "feature has a valid direction/axis."
                ),
            }
        return {
            "status": "ok",
            "feature_created": True,
            "feature_name": get_com_member(feature, "Name"),
            "pattern_type": params.pattern_type,
            "count": params.count,
            "seed_feature": params.feature_name,
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_mirror_feature",
    title="Mirror a Feature About a Plane",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_mirror_feature(params: SolidWorksMirrorInput) -> str:
    """Mirror an existing feature about a reference plane."""

    def op():
        sw, model = _active_part_required()
        feature = mirror_feature(model, params.feature_name, params.mirror_plane_name)
        try:
            model.ClearSelection2(True)
        except Exception:
            pass
        if feature is None:
            return {
                "status": "error",
                "feature_created": False,
                "suggestion": (
                    f"Mirror failed. Confirm {params.feature_name!r} exists and "
                    f"{params.mirror_plane_name!r} is a valid plane."
                ),
            }
        return {
            "status": "ok",
            "feature_created": True,
            "feature_name": get_com_member(feature, "Name"),
            "mirror_plane": params.mirror_plane_name,
            "source_feature": params.feature_name,
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_mass_properties",
    title="Read Mass Properties",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_mass_properties(params: SolidWorksMassPropertiesInput = SolidWorksMassPropertiesInput()) -> str:
    """Read mass, volume, surface area, centre of mass, and inertia of the active document.

    If the document has no material assigned, SolidWorks falls back to its default density,
    so the reported mass is flagged as unreliable rather than silently returned as fact.
    """

    def op():
        sw, model = _active_model_required()
        result = collect_mass_properties(model, density_kg_m3=params.density_kg_m3)
        result["status"] = "warn" if result.get("errors") else "ok"
        result["document"] = _model_summary(model)
        if not result.get("material_assigned"):
            result["suggestion"] = (
                "Assign a material in the document (or pass density_kg_m3) before using mass for "
                "engineering decisions such as motor sizing or shipping weight."
            )
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_bounding_box",
    title="Read Bounding Box",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_bounding_box(params: SolidWorksBoundingBoxInput = SolidWorksBoundingBoxInput()) -> str:
    """Read the active document's approximate bounding box in millimetres.

    Use for rough sizing only. For dimensional tolerance checks, use exact part extents.
    """

    def op():
        sw, model = _active_model_required()
        result = collect_bounding_box(model)
        result["status"] = "warn" if result.get("errors") else "ok"
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_interference_check",
    title="Check Assembly Interference",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_interference_check(params: SolidWorksInterferenceInput = SolidWorksInterferenceInput()) -> str:
    """Run interference detection on the active assembly and report each interference volume.

    Always requires human review: zero interferences does not prove the assembly is correct
    (suppressed components are skipped), and non-zero interferences are not always defects
    (press fits and weldments interfere by design).
    """

    def op():
        sw, asm_model = _active_assembly_required()
        result = inspect_interference(
            asm_model,
            treat_subassemblies_as_components=params.treat_subassemblies_as_components,
            treat_coincidence_as_interference=params.treat_coincidence_as_interference,
        )
        result["document"] = _model_summary(asm_model)
        result["review_note"] = (
            "Interference results require engineering review: suppression state, press fits, and "
            "weldments all affect interpretation."
        )
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_document_units",
    title="Read or Set Document Units",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_document_units(params: SolidWorksUnitsInput = SolidWorksUnitsInput()) -> str:
    """Read the active document's linear and angular units, and optionally change them.

    Mixed metric/imperial documents are a common source of 25.4x errors. Read the units
    before trusting any dimension value another tool reports.
    """

    def op():
        sw, model = _active_model_required()
        changes = []

        def read_pref(preference):
            try:
                return sw.GetUserPreferenceIntegerValue(preference)
            except Exception as exc:
                return f"<unreadable: {exc}>"

        before = {
            "linear_unit_enum": read_pref(SW_UNITS_LINEAR_PREF),
            "angular_unit_enum": read_pref(SW_UNITS_ANGULAR_PREF),
            "decimals": read_pref(SW_UNITS_DECIMALS_PREF),
        }
        before["linear_unit"] = _LINEAR_UNIT_BY_ENUM.get(before["linear_unit_enum"])
        before["angular_unit"] = _ANGULAR_UNIT_BY_ENUM.get(before["angular_unit_enum"])

        if params.linear_unit is not None:
            enum_value = _LINEAR_UNIT_ENUM.get(params.linear_unit)
            if enum_value is None:
                return {"status": "error", "suggestion": f"Unsupported linear_unit {params.linear_unit!r}."}
            sw.SetUserPreferenceIntegerValue(SW_UNITS_LINEAR_PREF, enum_value)
            changes.append(f"linear_unit -> {params.linear_unit}")

        if params.angular_unit is not None:
            enum_value = _ANGULAR_UNIT_ENUM.get(params.angular_unit)
            if enum_value is None:
                return {"status": "error", "suggestion": f"Unsupported angular_unit {params.angular_unit!r}."}
            sw.SetUserPreferenceIntegerValue(SW_UNITS_ANGULAR_PREF, enum_value)
            changes.append(f"angular_unit -> {params.angular_unit}")

        if params.decimals is not None:
            sw.SetUserPreferenceIntegerValue(SW_UNITS_DECIMALS_PREF, int(params.decimals))
            changes.append(f"decimals -> {params.decimals}")

        after = {}
        if changes:
            after = {
                "linear_unit_enum": read_pref(SW_UNITS_LINEAR_PREF),
                "angular_unit_enum": read_pref(SW_UNITS_ANGULAR_PREF),
                "decimals": read_pref(SW_UNITS_DECIMALS_PREF),
            }
            after["linear_unit"] = _LINEAR_UNIT_BY_ENUM.get(after["linear_unit_enum"])
            after["angular_unit"] = _ANGULAR_UNIT_BY_ENUM.get(after["angular_unit_enum"])

        return {
            "status": "ok",
            "units_before": before,
            "changes_applied": changes,
            "units_after": after or None,
            "document": _model_summary(model),
            "note": "SolidWorks API calls always use metres and radians; these units affect display and drawings only.",
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="design_spec_validate",
    title="Validate a Design Spec",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def design_spec_validate(params: DesignSpecValidateInput) -> str:
    """Validate a design spec JSON file without touching SolidWorks.

    Returns every problem at once (not just the first) plus manufacturing warnings such as
    a fillet radius exceeding half the plate thickness.
    """
    result = load_design_spec(params.spec_path)
    return _result(result, params.response_format)


@mcp.tool(
    name="design_spec_build",
    title="Build a Part From a Design Spec",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def design_spec_build(params: DesignSpecBuildInput) -> str:
    """Build a SolidWorks part from a validated design spec file.

    This is the reproducible-design entry point: the spec file is the version-controlled
    source of truth, and each run produces the same feature structure and reports back the
    measured geometry so the result can be checked against the spec's verify section.
    """

    def op():
        validation = load_design_spec(params.spec_path)
        if validation["status"] != "ok":
            validation["suggestion"] = (
                "Fix the spec errors and retry. Call design_spec_validate to iterate without "
                "creating a document."
            )
            return validation

        normalized = validation["normalized"]
        sw, _ = connect_solidworks(wait_seconds=1)
        model = new_document(sw, "part", params.template_path)

        try:
            model.ClearSelection2(True)
        except Exception:
            pass

        audit = build_from_spec(
            model, normalized,
            apply_fillets=params.apply_fillets,
            verify_geometry=params.verify_geometry,
        )

        saved = None
        resolved_output = None
        if params.output_path:
            resolved_output = str(Path(os.path.expandvars(params.output_path)).expanduser().resolve())
            saved = save_document(model, resolved_output)

        audit["spec_path"] = validation.get("source_path")
        audit["part_name"] = normalized["part_name"]
        audit["spec_warnings"] = validation.get("warnings", [])
        audit["saved"] = saved
        audit["output_path"] = resolved_output
        audit["document"] = _model_summary(model)
        if params.output_path and not saved:
            audit["errors"].append(f"模型已构建但保存失败: {resolved_output}")
            audit["status"] = "error"
        return audit

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_open_document",
    title="Open SolidWorks Document",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_open_document(params: SolidWorksOpenDocumentInput) -> str:
    """Open a SolidWorks document by absolute path and make it available for later MCP tools."""

    def op():
        sw, _ = connect_solidworks(wait_seconds=1)
        model = open_document(
            sw,
            params.path,
            read_only=params.read_only,
            silent=params.silent,
            raise_on_error=True,
        )
        return {"status": "ok", "document": _model_summary(model)}

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_add_component",
    title="Add Component To Active Assembly",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_add_component(params: SolidWorksAddComponentInput) -> str:
    """Add an existing part/subassembly to the active assembly, optionally fixing it."""

    def op():
        sw, asm = _active_assembly_required()
        component = assembly_add_component(
            asm,
            params.path,
            mm(params.x_mm),
            mm(params.y_mm),
            mm(params.z_mm),
            config_name=params.config_name,
            sw=sw,
        )
        if component is None:
            raise RuntimeError(f"AddComponent4 failed: {params.path}")
        resolve_component(component)
        fixed = None
        if params.fix_component:
            fixed = _set_component_fixed(asm, component, fixed=True)
        return {
            "status": "ok",
            "component": _component_summary(component),
            "fixed": fixed,
            "component_count": len(get_components(asm)),
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_set_component_fixed",
    title="Fix Or Float Assembly Component",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_set_component_fixed(params: SolidWorksSetComponentFixedInput) -> str:
    """Fix or float a component in the active assembly by component name keyword."""

    def op():
        _sw, asm = _active_assembly_required()
        component = find_component_by_name(asm, params.component_keyword)
        ok = _set_component_fixed(asm, component, fixed=params.fixed)
        return {
            "status": "ok" if ok else "failed",
            "fixed": params.fixed,
            "component": _component_summary(component),
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_save_document",
    title="Save Active SolidWorks Document",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_save_document(params: SolidWorksSaveDocumentInput = SolidWorksSaveDocumentInput()) -> str:
    """Save the active SolidWorks document, optionally using Save As."""

    def op():
        _sw, model = _active_model_required()
        success = save_document(model, params.path)
        return {
            "status": "ok" if success else "failed",
            "success": bool(success),
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_close_documents",
    title="Close SolidWorks Documents",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_close_documents(params: SolidWorksCloseDocumentsInput = SolidWorksCloseDocumentsInput()) -> str:
    """Close the active document or all documents in the current SolidWorks session."""

    def op():
        sw, model = _active_model_required()
        if params.close_all:
            sw.CloseAllDocuments(bool(params.save_changes))
            # 文档已关闭，其 ISketch 引用必须立即释放；否则常驻进程会一直持有
            # 已关闭文档的 COM 对象，导致 SolidWorks 侧无法释放文档。
            clear_sketch_selection_cache()
            return {"status": "ok", "closed": "all", "save_changes": params.save_changes}
        title = get_com_member(model, "GetTitle")
        sw.CloseDoc(title)
        clear_sketch_selection_cache(model)
        return {"status": "ok", "closed": title}

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_add_coincident_mate",
    title="Add Plane Coincident Mate",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_add_coincident_mate(params: SolidWorksPlaneCoincidentMateInput) -> str:
    """Add a coincident mate between named planes/features inside two assembly components."""

    def op():
        _sw, asm = _active_assembly_required()
        component_a = find_component_by_name(asm, params.component_a_keyword)
        component_b = find_component_by_name(asm, params.component_b_keyword)
        entity_a = get_component_feature_entity(component_a, params.feature_a_name)
        entity_b = get_component_feature_entity(component_b, params.feature_b_name)
        select_entities_for_mate(asm, entity_a, entity_b, mark=1)
        mate = add_mate5_checked(
            asm,
            SW_MATE_COINCIDENT,
            name=params.mate_name,
        )
        return {
            "status": "ok",
            "mate_created": mate is not None,
            "mate_name": params.mate_name or (get_com_member(mate, "Name") if mate else None),
            "component_a": get_com_member(component_a, "Name2"),
            "component_b": get_com_member(component_b, "Name2"),
            "mate_features": collect_mate_feature_summary(asm),
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_add_distance_mate",
    title="Add Plane Distance Mate",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_add_distance_mate(params: SolidWorksPlaneDistanceMateInput) -> str:
    """Add a distance mate between named planes/features inside two assembly components."""

    def op():
        _sw, asm = _active_assembly_required()
        component_a = find_component_by_name(asm, params.component_a_keyword)
        component_b = find_component_by_name(asm, params.component_b_keyword)
        entity_a = get_component_feature_entity(component_a, params.feature_a_name)
        entity_b = get_component_feature_entity(component_b, params.feature_b_name)
        select_entities_for_mate(asm, entity_a, entity_b, mark=1)
        mate = add_mate5_checked(
            asm,
            SW_MATE_DISTANCE,
            distance=mm(params.distance_mm),
            name=params.mate_name,
        )
        return {
            "status": "ok",
            "mate_created": mate is not None,
            "mate_name": params.mate_name or (get_com_member(mate, "Name") if mate else None),
            "distance_mm": params.distance_mm,
            "component_a": get_com_member(component_a, "Name2"),
            "component_b": get_com_member(component_b, "Name2"),
            "mate_features": collect_mate_feature_summary(asm),
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_add_concentric_mate",
    title="Add Concentric Mate By Cylinders",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_add_concentric_mate(params: SolidWorksConcentricMateInput) -> str:
    """Add a concentric mate between two components by locating matching cylinder faces."""

    def op():
        _sw, asm = _active_assembly_required()
        component_a = find_component_by_name(asm, params.component_a_keyword)
        component_b = find_component_by_name(asm, params.component_b_keyword)
        mate = add_concentric_mate_by_cylinders(
            asm,
            component_a,
            component_b,
            radius_a=(mm(params.radius_a_min_mm), mm(params.radius_a_max_mm) if params.radius_a_max_mm is not None else None),
            radius_b=(mm(params.radius_b_min_mm), mm(params.radius_b_max_mm) if params.radius_b_max_mm is not None else None),
            name=params.mate_name,
            lock_rotation=params.lock_rotation,
        )
        return {
            "status": "ok",
            "mate_created": mate is not None,
            "mate_name": params.mate_name or (get_com_member(mate, "Name") if mate else None),
            "lock_rotation": params.lock_rotation,
            "component_a": get_com_member(component_a, "Name2"),
            "component_b": get_com_member(component_b, "Name2"),
            "mate_features": collect_mate_feature_summary(asm),
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_set_appearance",
    title="Set SolidWorks Appearance",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_set_appearance(params: SolidWorksSetAppearanceInput) -> str:
    """Set appearance color on the active document or an assembly component."""

    def op():
        _sw, model = _active_model_required()
        if params.target == AppearanceTarget.DOCUMENT:
            ok = set_document_appearance(model, params.color)
            component = None
        elif params.target == AppearanceTarget.COMPONENT:
            if not params.component_keyword:
                raise ValueError("component_keyword is required when target=component.")
            if int(get_com_member(model, "GetType")) != 2:
                raise RuntimeError("Component appearance requires an active assembly.")
            component = find_component_by_name(model, params.component_keyword)
            ok = set_component_appearance(component, params.color)
        else:
            raise ValueError(f"Unsupported target: {params.target}")
        model.ForceRebuild3(False)
        return {
            "status": "ok" if ok else "failed",
            "target": params.target.value,
            "color": params.color,
            "component": _component_summary(component) if component else None,
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_export_active",
    title="Export Active SolidWorks Document",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_export_active(params: SolidWorksExportInput) -> str:
    """Export the active SolidWorks document to STEP, STL, IGES, Parasolid, PDF, or DXF."""

    def op():
        _sw, model = _active_model_required()
        exporters = {
            ExportFormat.STEP: lambda: export_to_step(model, params.output_path),
            ExportFormat.STL: lambda: export_to_stl(model, params.output_path, quality=params.stl_quality),
            ExportFormat.IGES: lambda: export_to_iges(model, params.output_path),
            ExportFormat.PARASOLID: lambda: export_to_parasolid(model, params.output_path),
            ExportFormat.DXF: lambda: export_to_dxf(model, params.output_path),
        }
        if params.export_format == ExportFormat.PDF:
            blocked = _host_version_blocked(_sw, "export_delivery")
            if blocked:
                return blocked
            success = bool(export_to_pdf(model, params.output_path, sw=_sw))
        else:
            success = bool(exporters[params.export_format]())
        return {
            "status": "ok" if success else "failed",
            "success": success,
            "output_path": str(Path(os.path.expandvars(params.output_path)).expanduser().resolve()),
            "format": params.export_format.value,
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_inspect_configurations",
    title="Inspect SolidWorks Configurations",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_inspect_configurations(
    params: SolidWorksConfigurationInspectInput = SolidWorksConfigurationInspectInput(),
) -> str:
    """Inspect configuration names and the active configuration without modifying the document."""

    def op():
        _sw, model = _active_model_required()
        result = inspect_configurations(model)
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_create_configuration",
    title="Create SolidWorks Configuration",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_create_configuration(params: SolidWorksConfigurationCreateInput) -> str:
    """Create, optionally activate, rebuild, save, and read back a configuration."""

    def op():
        _sw, model = _active_model_required()
        result = create_configuration(
            model,
            params.configuration_name,
            comment=params.comment,
            alternate_name=params.alternate_name,
            options=params.options,
            if_exists=params.if_exists,
            activate=params.activate,
            rebuild=params.rebuild,
            save=params.save,
        )
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_activate_configuration",
    title="Activate SolidWorks Configuration",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_activate_configuration(params: SolidWorksConfigurationActivateInput) -> str:
    """Activate an existing configuration and verify the active configuration by readback."""

    def op():
        _sw, model = _active_model_required()
        result = activate_configuration(
            model,
            params.configuration_name,
            rebuild=params.rebuild,
            save=params.save,
        )
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_update_dimension",
    title="Update Named SolidWorks Dimension",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_update_dimension(params: SolidWorksDimensionUpdateInput) -> str:
    """Update an exact named dimension, rebuild, optionally save, and return before/after evidence."""

    def op():
        _sw, model, scope = _active_edit_model(params.component)
        result = update_dimension_mm(
            model,
            params.dimension_name,
            params.value_mm,
            configuration_mode=params.configuration_mode,
            configuration_names=params.configuration_names,
            rebuild=params.rebuild,
            save=params.save,
        )
        result["scope"] = scope
        result["component"] = params.component or None
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_list_dimensions",
    title="List Editable Dimensions",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_list_dimensions(params: SolidWorksDimensionListInput) -> str:
    """List named dimensions so the agent can edit geometry in place instead of rebuilding it."""

    def op():
        _sw, model, scope = _active_edit_model(params.component)
        result = list_dimensions(model, limit=params.limit)
        result["scope"] = scope
        result["component"] = params.component or None
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_delete_feature",
    title="Delete One Feature For Local Repair",
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_delete_feature(params: SolidWorksDeleteFeatureInput) -> str:
    """Delete a single feature and rebuild; use this to repair a wrong feature instead of rebuilding the model.

    After deletion, recreate the feature with solidworks_extrude_sketch from the retained
    sketch in the same open document; do not close the assembly or part to rebuild it from
    scratch — in-place repair is much faster and preserves other features and mates.
    """

    def op():
        _sw, model, scope = _active_edit_model(params.component)
        result = delete_feature(model, params.feature_name, allow_sketch=params.allow_sketch)
        result["scope"] = scope
        result["component"] = params.component or None
        result["document"] = _model_summary(model)
        result["next_step"] = (
            "Recreate the feature from the retained sketch with solidworks_extrude_sketch, "
            "or draw a corrected sketch; other features and mates are preserved."
        )
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_set_custom_properties",
    title="Set SolidWorks Custom Properties",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def solidworks_set_custom_properties(params: SolidWorksCustomPropertiesInput) -> str:
    """Set and read back file-level or configuration-level custom properties."""

    def op():
        _sw, model = _active_model_required()
        result = set_custom_properties(
            model,
            params.properties,
            configuration_name=params.configuration_name,
            property_type=params.property_type,
            save=params.save,
        )
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_batch_export_files",
    title="Batch Export SolidWorks Files",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_batch_export_files(params: SolidWorksBatchExportInput) -> str:
    """Export multiple local SolidWorks files and verify every output was produced this run."""

    def op():
        sw, _model = connect_solidworks(wait_seconds=1)
        return batch_export_formats(
            sw,
            params.file_paths,
            params.output_dir,
            params.formats,
            overwrite=params.overwrite,
            close_documents=params.close_documents,
            stl_quality=params.stl_quality,
        )

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_export_assembly_bom",
    title="Export Reviewed Assembly BOM CSV",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_export_assembly_bom(params: SolidWorksBomExportInput) -> str:
    """Export a component/property BOM CSV; the result always requires native BOM review."""

    def op():
        _sw, model = _active_assembly_required()
        result = export_assembly_bom_csv(
            model,
            params.output_path,
            include_excluded=params.include_excluded,
            overwrite=params.overwrite,
        )
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_pack_and_go",
    title="Native SolidWorks Pack and Go",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def solidworks_pack_and_go_tool(params: SolidWorksPackAndGoInput) -> str:
    """Run the native Pack and Go API into a protected output directory."""

    def op():
        _sw, model = _active_model_required()
        result = pack_and_go(
            model,
            params.output_dir,
            include_drawings=params.include_drawings,
            include_simulation_results=params.include_simulation_results,
            include_toolbox_components=params.include_toolbox_components,
            include_suppressed=params.include_suppressed,
            flatten=params.flatten,
            overwrite=params.overwrite,
            fallback_policy=params.fallback_policy,
        )
        result["document"] = _model_summary(model)
        return result

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_review_active",
    title="Review Active SolidWorks Document",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_review_active(params: SolidWorksReviewInput) -> str:
    """Export preview BMPs and a JSON review report for the active SolidWorks document."""

    def op():
        _sw, model = _active_model_required()
        report, report_path = run_review(model, params.output_dir, basename=params.basename)
        evaluation = report.get("evaluation") or {}
        return {
            "status": "failed" if evaluation.get("status") == "fail" else "review_required" if evaluation.get("manual_review_required") else "ok",
            "report_path": report_path,
            "evaluation": report.get("evaluation"),
            "checks": report.get("checks"),
            "previews": report.get("previews", []),
            "sketch_quality": report.get("sketch_quality"),
            "manual_review_required": bool(evaluation.get("manual_review_required")),
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


def _drawing_report_path(output_dir: Path, basename: str) -> Path:
    """@brief 返回工程图子技能报告路径。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir / f"{basename}.json"


@mcp.tool(
    name="solidworks_generate_drawing",
    title="Generate SolidWorks Engineering Drawing",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_generate_drawing(params: SolidWorksGenerateDrawingInput) -> str:
    """按 DrawingSpec 创建并重开核验工程图，导出 PDF、预览和审视报告。零件省略 modelSizeMm 时从源模型回读。SW2026 单零件可设置 views.front.orientation=auto，并用 views.sections / views.details 指定直线全剖、圆形局部放大的父视图和坐标。支持原生尺寸/基本尺寸、基准及单框/复合 GD&T（公共基准、投影公差带、轮廓偏置、CZ/SZ），原生标注限 SW2026，设计公差须明确。孔向导盲孔、贯穿柱形沉孔和直盲槽可生成原生标注及单个圆孔基准边定位。"""

    def op():
        return drawing_generate_package(params.spec_path, params.output_dir, params.drawing_filename, overwrite=params.overwrite)

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_review_drawing",
    title="Review SolidWorks Engineering Drawing",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_review_drawing(params: SolidWorksReviewDrawingInput) -> str:
    """打开工程图并执行 DrawingSpec、布局、尺寸、孔槽和 PDF 证据审视。"""

    def op():
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        report_path = _drawing_report_path(output_dir, params.basename)
        sw, _active = connect_solidworks(wait_seconds=1, visible=True)
        drawing_model = open_document(sw, params.drawing_path, read_only=True, silent=True, raise_on_error=True)
        structure = drawing_inspect_structure(drawing_model)
        previews = drawing_save_review_previews(
            drawing_model,
            output_dir / "previews",
            basename=params.basename,
            views=("front", "top", "right"),
        )
        preview_evidence = [drawing_inspect_bmp_preview(path) for path in previews]
        review = drawing_review_artifacts(
            params.spec_path,
            structure=structure,
            pdf_path=params.pdf_path,
            preview_evidence=preview_evidence,
        )
        payload = {"status": review.get("status"), "drawingPath": str(Path(params.drawing_path).resolve()), "structure": structure, "previews": preview_evidence, "review": review, "manual_review_required": bool(review.get("manual_review_required", True))}
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        payload["reportPath"] = str(report_path)
        return payload

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_inspect_drawing",
    title="Inspect SolidWorks Drawing Structure",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_inspect_drawing(params: SolidWorksInspectDrawingInput) -> str:
    """只读读取工程图页、视图、尺寸、注释和表格结构，并生成预览证据。"""

    def op():
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        report_path = _drawing_report_path(output_dir, params.basename)
        sw, _active = connect_solidworks(wait_seconds=1, visible=True)
        drawing_model = open_document(sw, params.drawing_path, read_only=True, silent=True, raise_on_error=True)
        structure = drawing_inspect_structure(drawing_model, paper_size_hint=params.paper_size_hint)
        previews = drawing_save_review_previews(
            drawing_model,
            output_dir / "previews",
            basename=params.basename,
            views=("front", "top", "right"),
        )
        payload = {"status": structure.get("status"), "drawingPath": str(Path(params.drawing_path).resolve()), "structure": structure, "previews": [drawing_inspect_bmp_preview(path) for path in previews], "manual_review_required": True}
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        payload["reportPath"] = str(report_path)
        return payload

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_create_hole_feature",
    title="Create SolidWorks Hole or Semicircular Slot",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_create_hole_feature(params: SolidWorksHoleFeatureInput) -> str:
    """Create a constrained blind/through/compound hole or semicircular slot on the active part.

    Set reverse_direction=true when the material lies on the opposite side of the sketch plane
    so the one-sided cut extends into the body; omitting it keeps the existing direction.
    """

    def op():
        _sw, model = _active_part_required()
        blocked = _host_version_blocked(_sw, "holes_and_finishing")
        if blocked:
            return blocked
        center = (mm(params.center_x_mm), mm(params.center_y_mm))
        common = {
            "plane_name": params.plane_name,
            "name": params.feature_name,
            "reverse_direction": params.reverse_direction,
        }
        if params.feature_kind == HoleFeatureKind.BLIND:
            if params.depth_mm is None:
                raise ValueError("depth_mm is required for a blind hole")
            evidence = create_blind_hole(model, center, mm(params.diameter_mm), mm(params.depth_mm), **common)
        elif params.feature_kind == HoleFeatureKind.THROUGH:
            evidence = create_through_hole(model, center, mm(params.diameter_mm), **common)
        elif params.feature_kind == HoleFeatureKind.COUNTERBORE:
            if params.secondary_diameter_mm is None or params.secondary_depth_mm is None:
                raise ValueError("secondary_diameter_mm and secondary_depth_mm are required for a counterbore")
            evidence = create_counterbore_hole(
                model,
                center,
                mm(params.diameter_mm),
                mm(params.secondary_diameter_mm),
                mm(params.secondary_depth_mm),
                **common,
            )
        elif params.feature_kind == HoleFeatureKind.COUNTERSINK:
            if params.secondary_diameter_mm is None:
                raise ValueError("secondary_diameter_mm is required for a countersink")
            evidence = create_countersink_hole(
                model,
                center,
                mm(params.diameter_mm),
                mm(params.secondary_diameter_mm),
                included_angle_deg=params.included_angle_deg,
                **common,
            )
        else:
            if params.slot_end_x_mm is None or params.slot_end_y_mm is None:
                raise ValueError("slot_end_x_mm and slot_end_y_mm are required for a semicircular slot")
            evidence = create_semicircular_slot(
                model,
                center,
                (mm(params.slot_end_x_mm), mm(params.slot_end_y_mm)),
                width=mm(params.diameter_mm),
                depth=mm(params.depth_mm) if params.depth_mm is not None else 0.0,
                **common,
            )
        get_com_member(model, "ForceRebuild3", False)
        return {"status": "ok", "feature_evidence": evidence, "document": _model_summary(model)}

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_inspect_hole_features",
    title="Inspect SolidWorks Hole Geometry",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_inspect_hole_features(params: SolidWorksHoleInspectionInput = SolidWorksHoleInspectionInput()) -> str:
    """Read B-Rep holes, compound segments, slot arcs, and optional hole-position acceptance."""

    def op():
        _sw, model = _active_part_required()
        measurements = collect_geometry_measurements(model)
        expected = [item.model_dump() for item in params.expected_holes]
        position_checks = None
        if expected:
            position_checks = validate_hole_positions(
                measurements,
                expected,
                position_tolerance_mm=params.position_tolerance_mm,
                diameter_tolerance_mm=params.diameter_tolerance_mm,
            )
        return {
            "status": "ok" if position_checks is None or position_checks["status"] == "pass" else "failed",
            "measurements": measurements,
            "position_checks": position_checks,
            "document": _model_summary(model),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_add_rotary_motor",
    title="Add Motion Study Rotary Motor",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def solidworks_add_rotary_motor(params: SolidWorksRotaryMotorInput) -> str:
    """Create a Motion Study on the active assembly and add a constant-speed rotary motor by cylinder faces."""

    def op():
        _sw, asm = _active_model_required()
        if int(get_com_member(asm, "GetType")) != 2:
            raise RuntimeError("Active document must be an assembly (.SLDASM) to add a Motion Study motor.")
        shaft_comp = find_component_by_name(asm, params.shaft_component_keyword)
        rotor_comp = find_component_by_name(asm, params.rotor_component_keyword)
        study = create_motion_study(
            asm,
            name=params.study_name,
            duration=params.duration_seconds,
        )
        feature = add_constant_speed_rotary_motor_by_cylinders(
            study,
            shaft_component=shaft_comp,
            rotor_component=rotor_comp,
            shaft_radius=(mm(params.shaft_radius_min_mm), mm(params.shaft_radius_max_mm) if params.shaft_radius_max_mm is not None else None),
            rotor_radius=(mm(params.rotor_radius_min_mm), mm(params.rotor_radius_max_mm) if params.rotor_radius_max_mm is not None else None),
            rpm=params.rpm,
            name=params.motor_name,
        )
        calculated = None
        if params.calculate:
            calculated = calculate_and_play(study, play=params.play)
        return {
            "status": "ok",
            "study_name": params.study_name,
            "motor_name": params.motor_name,
            "motor_feature_created": feature is not None,
            "calculated": calculated,
            "rpm": params.rpm,
            "shaft_component": get_com_member(shaft_comp, "Name2"),
            "rotor_component": get_com_member(rotor_comp, "Name2"),
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_inspect_motion_studies",
    title="Inspect Motion Studies",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_inspect_motion_studies(params: SolidWorksMotionAuditInput = SolidWorksMotionAuditInput()) -> str:
    """Inspect Motion Study definitions, motor/force counts, and whether results are stale."""

    def op():
        _sw, asm = _active_assembly_required()
        return {
            "status": "ok",
            "motion": collect_motion_study_summary(asm),
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


@mcp.tool(
    name="solidworks_validate_motion_study",
    title="Validate Motion Study Delivery Evidence",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_validate_motion_study(params: SolidWorksMotionValidationInput = SolidWorksMotionValidationInput()) -> str:
    """Enforce Motion Study type, duration, motor count, result presence, and freshness requirements."""

    def op():
        _sw, asm = _active_assembly_required()
        audit = validate_motion_studies(
            asm,
            study_name=params.study_name,
            expected_study_type=params.expected_study_type,
            minimum_duration_seconds=params.minimum_duration_seconds,
            minimum_motor_count=params.minimum_motor_count,
            require_results=params.require_results,
        )
        return {
            "status": audit["validation"]["status"],
            "motion": audit,
            "document": _model_summary(asm),
        }

    return _run_locked(op, params.response_format)


from scripts.sw_native_wire import register_tools as _register_native_wire_tools
# @brief 连接函数由持锁入口延迟加载，注册时不能提前解析尚未存在的全局名称。
_register_native_wire_tools(
    mcp, lambda **kwargs: connect_solidworks(**kwargs), _run_locked, ResponseFormat,
)


# ---------------------------------------------------------------------------
# 工具发现（默认）与原生完整模式
# ---------------------------------------------------------------------------
# 新版默认只暴露三个入口，把原生工具的 Schema 从上下文里拿掉；老客户端可以
# 设置 SW_MCP_DISCOVERY=full 继续用原来的逐工具界面。
_DISCOVERY_MODE = os.environ.get("SW_MCP_DISCOVERY", "search").strip().lower()
_APPROVAL_MODE = os.environ.get("SW_MCP_APPROVAL", "auto").strip().lower()

from gate import DISCOVERY_TOOLS, ToolGate  # noqa: E402

# @brief 注册表换成网关代理：此时工具已全部注册，之后所有 list/call 都经过它。
_gate = ToolGate(mcp._tool_manager, mode=_DISCOVERY_MODE, approval_mode=_APPROVAL_MODE)
mcp._tool_manager = _gate


@mcp.tool(
    name="sw_search_tools",
    title="Search Tool Catalog",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def sw_search_tools(query: str, limit: int = 5) -> str:
    """按中英文 CAD 术语、命令名或别名检索工具，返回少量候选及其副作用等级；不执行任何操作。"""
    try:
        results = _gate.search(query, limit)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return json.dumps(
        {"query": query, "count": len(results), "results": results},
        ensure_ascii=False,
    )


@mcp.tool(
    name="sw_describe_tool",
    title="Describe Tool",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def sw_describe_tool(name: str) -> str:
    """返回一个工具的完整输入 Schema、副作用等级，以及执行前是否需要人工批准。"""
    tool = _gate.describe(name)
    if tool is None:
        raise ToolError(f"未知工具: {name}。先用 sw_search_tools 检索。")
    return json.dumps(tool, ensure_ascii=False)


@mcp.tool(
    name="sw_call_tool",
    title="Call Tool by Name",
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
)
async def sw_call_tool(name: str, arguments: Dict[str, Any] | None = None,
                       document_target: Dict[str, Any] | None = None, ctx: Context = None) -> Any:
    """按名称执行工具；可选提供已保存文档路径和 SolidWorks 进程 ID 以核验目标。"""
    if name in DISCOVERY_TOOLS:
        raise ToolError("sw_call_tool 不能调用发现入口自身。")
    if _gate.get_tool(name) is None:
        raise ToolError(f"未知工具: {name}。先用 sw_search_tools 检索。")
    result = await _gate.call_tool(name, arguments or {}, context=ctx, convert_result=True,
                                   document_target=document_target)
    # FastMCP 的嵌套调用可能同时返回 content 和 structuredContent；直接返回
    # tuple 会被外层工具再次转换成纯文本，导致调用方丢失结构化结果。
    if isinstance(result, CallToolResult):
        return result
    if isinstance(result, tuple) and len(result) == 2:
        content, structured = result
        return CallToolResult(content=list(content), structuredContent=structured, isError=False)
    if isinstance(result, dict):
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result, indent=2))],
            structuredContent=result,
            isError=False,
        )
    return CallToolResult(content=list(result), isError=False)


def main() -> None:
    """Run the SolidWorks MCP server.

    ``stdio`` stays the default so existing MCP host configurations keep working
    unchanged. ``--transport streamable-http`` serves the same tool surface over
    HTTP for remote clients.
    """
    parser = argparse.ArgumentParser(description="SolidWorks MCP server")
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport to serve (default: stdio)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("SW_MCP_HOST", "127.0.0.1"),
        help="Bind address for streamable-http (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port for streamable-http (default: 8000)",
    )
    parser.add_argument("--allow-host", action="append", default=[], help="允许的远端 Host，例如 cad.example:*，可重复")
    parser.add_argument("--allow-origin", action="append", default=[], help="允许的浏览器 Origin，可重复")
    parser.add_argument("--output-root", default=os.environ.get("SW_MCP_OUTPUT_ROOT"), help="允许客户端取回的产物目录")
    args = parser.parse_args()

    if sys.stdout is not _MCP_STDOUT:
        sys.stdout = _MCP_STDOUT
    if args.output_root:
        os.environ["SW_MCP_OUTPUT_ROOT"] = args.output_root

    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return
    try:
        args.port = args.port if args.port is not None else int(os.environ.get("SW_MCP_PORT", "8000"))
    except ValueError:
        parser.error("SW_MCP_PORT 必须是整数")
    if not 1 <= args.port <= 65535:
        parser.error("port 必须在 1..65535")
    token = os.environ.get("SW_MCP_TOKEN")
    if args.host not in {"127.0.0.1", "localhost", "::1"} and (not token or not args.allow_host):
        parser.error("远端监听需设置 SW_MCP_TOKEN 并显式指定 --allow-host")

    # streamable-http is served by uvicorn, which FastMCP imports lazily.
    if importlib.util.find_spec("uvicorn") is None:
        raise SystemExit(
            "streamable-http transport requires uvicorn: "
            "python -m pip install uvicorn"
        )
    # FastMCP reads the bind address from its settings, so set them before run().
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    from mcp.server.transport_security import TransportSecuritySettings
    from http_transport import TokenAuthMiddleware
    import uvicorn
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *args.allow_host],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", *args.allow_origin],
    )
    uvicorn.run(TokenAuthMiddleware(mcp.streamable_http_app(), token), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
