"""COM-free 的 CAD Studio / 无头工具与产物读取。

包含全部 ``cadstudio_*`` 离线能力（后端路由、开放格式写入、DRC/DFM/Routing/
FEA/OCP）以及按交付 ID 回读产物的工具与资源。SolidWorks COM 工具仍在
server.py；这些工具不触发 COM 懒加载（``load_automation=False``）。
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

from artifact_access import MAX_INLINE  # noqa: E402
from mcp_app import mcp
from mcp_models import (
    ArtifactReadInput,
    CadStudioAdvancedGeometryInput,
    CadStudioBackendRouteInput,
    CadStudioDfmReviewInput,
    CadStudioDrcReviewInput,
    CadStudioDxfPreviewInput,
    CadStudioFeaConvergenceInput,
    CadStudioFeaPreflightInput,
    CadStudioFeaPrepareInput,
    CadStudioFeaRunInput,
    CadStudioOcpLoftInput,
    CadStudioOcpSurfaceInput,
    CadStudioOpenFormatInput,
    CadStudioRoutingPreflightInput,
    CadStudioRoutingReviewInput,
    SolidWorksAddinHostStatusInput,
    ResponseFormat,
)
from mcp_runtime import _artifact_access, _result, _run_locked, _tool_error

@mcp.tool(
    name="cadstudio_resolve_backend",
    title="Resolve CAD Language Backend",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def cadstudio_resolve_backend(params: CadStudioBackendRouteInput) -> str:
    """Select Python, C#, C++, SWBasic, OCCT, AutoCAD .NET, or an external solver."""

    def op():
        from scripts.capabilities import resolve_operation_backend

        return resolve_operation_backend(
            params.operation_id,
            available_backends=params.available_backends or None,
            available_requirements=params.available_requirements,
            solidworks_revision=params.solidworks_revision,
            exact_api=params.exact_api,
        )

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_write_open_format",
    title="Write No-CAD Open Format Artifacts",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def cadstudio_write_open_format(params: CadStudioOpenFormatInput) -> str:
    """Write STEP/IGES/BREP/STL/OBJ/GLB/DXF/SVG/PDF/PNG without SolidWorks or AutoCAD."""

    def op():
        from scripts.headless_cad_writer import export_headless

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        return export_headless(input_path, output_dir, params.formats)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_build_dxf_preview_scene",
    title="Build Safe DXF Preview Scene",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_build_dxf_preview_scene(params: CadStudioDxfPreviewInput) -> str:
    """Convert an existing DXF into a whitelisted PreviewScene JSON without running scripts."""

    def op():
        from scripts.dxf_preview_scene import dxf_to_preview_scene

        source = Path(os.path.expandvars(params.source_path)).expanduser().resolve()
        output = Path(os.path.expandvars(params.output_path)).expanduser().resolve()
        scene = dxf_to_preview_scene(source, output)
        return {
            "status": "pass",
            "backend": "ezdxf-preview-scene",
            "source": source.name,
            "output": str(output),
            "entityCount": len(scene["entities"]),
            "layerCount": len(scene["layers"]),
            "limitations": scene["limitations"],
        }

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_check_drc",
    title="Review Neutral CAD Design Rules",
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
)
def cadstudio_check_drc(params: CadStudioDrcReviewInput) -> str:
    """Check supplied design evidence; missing evidence requires review. Writes a versioned JSON report."""
    def op():
        from scripts.design_rule_check import write_drc_report

        def path(value: str) -> Path:
            return Path(os.path.expandvars(value)).expanduser().resolve()

        return write_drc_report(path(params.input_path), path(params.output_path),
                                profiles=[path(value) for value in params.profile_paths],
                                rule_packs=params.rule_packs,
                                baseline=path(params.baseline_path) if params.baseline_path else None,
                                regression_gate=params.regression_gate)
    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_list_drc_rules",
    title="List Design Audit Rules",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
)
def cadstudio_list_drc_rules() -> str:
    """List design audit rules and available declarative rule packs."""
    def op():
        from scripts.design_rule_check import list_rules
        from scripts.design_rule_profiles import list_rule_packs
        return {**list_rules(), "rulePacks": list_rule_packs()}
    return _run_locked(op, ResponseFormat.JSON, load_automation=False)


@mcp.tool(
    name="cadstudio_check_dfm",
    title="Review Neutral CAD DFM Risks",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_check_dfm(params: CadStudioDfmReviewInput) -> str:
    """Run whitelisted DFM checks for machining, sheet metal, laser cutting, or 3D printing."""

    def op():
        from scripts.dfm_review import write_dfm_report

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_path = Path(os.path.expandvars(params.output_path)).expanduser().resolve()
        profile_paths = [Path(os.path.expandvars(value)).expanduser().resolve() for value in params.profile_paths]
        brep_evidence = Path(os.path.expandvars(params.brep_evidence_path)).expanduser().resolve() if params.brep_evidence_path else None
        return write_dfm_report(input_path, output_path, process=params.process, profiles=profile_paths, brep_evidence=brep_evidence)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_check_routing",
    title="Review Neutral Routing",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_check_routing(params: CadStudioRoutingReviewInput) -> str:
    """Review neutral routing topology, bend radius, clearance, supports, and BOM evidence."""

    def op():
        from scripts.routing_review import review_routing_file

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_path = Path(os.path.expandvars(params.output_path)).expanduser().resolve()
        return review_routing_file(input_path, output_path)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_routing_preflight",
    title="Probe SolidWorks Routing Backend",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def cadstudio_routing_preflight(params: CadStudioRoutingPreflightInput = CadStudioRoutingPreflightInput()) -> str:
    """Probe SolidWorks Routing type library, add-in registration, and license evidence."""

    def op():
        from scripts.routing_review import probe_solidworks_routing

        return probe_solidworks_routing()

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="solidworks_addin_host_status",
    title="Probe SolidWorks C# Add-in Host",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def solidworks_addin_host_status(
    params: SolidWorksAddinHostStatusInput = SolidWorksAddinHostStatusInput(),
) -> str:
    """Inspect the Add-in assembly, exact registration scopes, diagnostics, and blockers."""

    def op():
        from scripts.sw_addin_host import probe_addin_host

        return probe_addin_host(params.assembly_path)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_fea_preflight",
    title="Probe Open FEA Solver",
    annotations={
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
def cadstudio_fea_preflight(params: CadStudioFeaPreflightInput = CadStudioFeaPreflightInput()) -> str:
    """Discover approved CalculiX or Elmer solver executables without running arbitrary commands."""

    def op():
        from scripts.fea_analysis import discover_solver

        return discover_solver(params.solver)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_prepare_fea",
    title="Prepare Whitelisted FEA Input",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_prepare_fea(params: CadStudioFeaPrepareInput) -> str:
    """Generate a versioned CalculiX .inp file from a structured FEA 1.0 request."""

    def op():
        from scripts.fea_analysis import build_calculix_input, validate_analysis

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        request = validate_analysis(input_path)
        if params.solver != "auto":
            request["solver"] = params.solver
        if request["solver"] == "elmer":
            return {
                "schemaVersion": "1.0",
                "status": "blocked",
                "stage": "generate_input",
                "checks": [],
                "artifacts": [],
                "manual_review_required": True,
                "retryable": False,
                "error_code": "fea_elmer_adapter_not_implemented",
                "message": "Elmer 安全输入适配器尚未实现；当前 prepare_fea 只生成 CalculiX .inp。",
            }
        output_dir.mkdir(parents=True, exist_ok=True)
        return build_calculix_input(request, output_dir / f"{request['analysisId']}.inp")

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_run_fea",
    title="Run Approved Local FEA Solver",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_run_fea(params: CadStudioFeaRunInput) -> str:
    """Run a structured FEA 1.0 request through an approved local solver without arbitrary command execution."""

    def op():
        from scripts.fea_analysis import run_analysis

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        return run_analysis(input_path, output_dir, timeout_seconds=params.timeout_seconds)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_run_fea_convergence",
    title="Run FEA Mesh Convergence Sequence",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_run_fea_convergence(params: CadStudioFeaConvergenceInput) -> str:
    """Run 3-8 approved CalculiX meshes and compare displacement/stress convergence."""

    def op():
        from scripts.fea_convergence import run_convergence_study

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        return run_convergence_study(
            input_path,
            output_dir,
            timeout_seconds_per_case=params.timeout_seconds_per_case,
        )

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_review_advanced_geometry",
    title="Review Advanced Geometry Plan",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_review_advanced_geometry(params: CadStudioAdvancedGeometryInput) -> str:
    """Validate advanced surface/mold plans and return pilot/blocked preflight evidence."""

    def op():
        from scripts.advanced_geometry import write_preflight_report

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_path = Path(os.path.expandvars(params.output_path)).expanduser().resolve()
        return write_preflight_report(input_path, output_path)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_create_ocp_loft",
    title="Create Restricted OCP Loft",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_create_ocp_loft(params: CadStudioOcpLoftInput) -> str:
    """Create and reopen a real parameterized OCP loft without arbitrary geometry code execution."""

    def op():
        from scripts.advanced_geometry_ocp import execute_ocp_loft

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        return execute_ocp_loft(input_path, output_dir)

    return _run_locked(op, params.response_format, load_automation=False)


@mcp.tool(
    name="cadstudio_create_ocp_surface",
    title="Create Restricted OCP Advanced Surface",
    annotations={
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
def cadstudio_create_ocp_surface(params: CadStudioOcpSurfaceInput) -> str:
    """Create smooth loft, sweep, knit, or thicken geometry through a strict structured whitelist."""

    def op():
        from scripts.advanced_surface_ocp import execute_advanced_surface

        input_path = Path(os.path.expandvars(params.input_path)).expanduser().resolve()
        output_dir = Path(os.path.expandvars(params.output_dir)).expanduser().resolve()
        return execute_advanced_surface(input_path, output_dir)

    return _run_locked(op, params.response_format, load_automation=False)


PREVIEW_MAX_DIMENSION = 1024


def _preview_png_bytes(data: bytes, full_size: bool = False) -> bytes:
    """@brief 将预览图转成内联 PNG；默认限制长边以控制上下文消耗。"""
    import io

    from PIL import Image as PillowImage

    with PillowImage.open(io.BytesIO(data)) as source:
        if source.width * source.height > 20_000_000:
            raise ValueError("预览像素数超过上限")
        if not full_size:
            longest = max(source.width, source.height)
            if longest > PREVIEW_MAX_DIMENSION:
                scale = PREVIEW_MAX_DIMENSION / longest
                resampling = getattr(PillowImage, "Resampling", PillowImage)
                source = source.resize(
                    (max(1, round(source.width * scale)), max(1, round(source.height * scale))),
                    resampling.LANCZOS,
                )
        converted = io.BytesIO()
        source.convert("RGB").save(converted, format="PNG")
    return converted.getvalue()


@mcp.tool(name="cadstudio_read_artifact", title="Read Verified CAD Artifact",
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def cadstudio_read_artifact(params: ArtifactReadInput):
    """Return an in-protocol PNG preview or a hashed file chunk for an issued artifact ID."""
    try:
        path, data, metadata = _artifact_access().read(params.artifact_id, params.offset, params.max_bytes)
        if params.as_preview and params.offset == 0 and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}:
            path, data, metadata = _artifact_access().read(params.artifact_id, 0, MAX_INLINE)
            if metadata["next_offset"] is not None:
                raise ValueError("预览图片超过内联大小上限")
            from mcp.server.fastmcp import Image
            encoded = _preview_png_bytes(data, params.full_size)
            if len(encoded) > MAX_INLINE:
                raise ValueError("转换后的 PNG 超过内联大小上限，请取回原始文件块")
            return Image(data=encoded, format="png")
        return _result({"status": "ok", **metadata, "encoding": "base64",
            "data": base64.b64encode(data).decode("ascii")}, params.response_format)
    except Exception as error:
        return _tool_error(error, params.response_format)


@mcp.resource("cad-artifact://delivery/{artifact_id}", mime_type="application/octet-stream")
def read_artifact_resource(artifact_id: str) -> bytes:
    """@brief 原始交付文件资源；超大文件通过有界块工具读取。"""
    _, data, metadata = _artifact_access().read(artifact_id)
    if metadata["next_offset"] is not None:
        raise ValueError("文件超过内联资源大小，请使用 cadstudio_read_artifact 分块读取")
    return data
