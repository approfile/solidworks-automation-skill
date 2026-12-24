"""MCP 工具的 pydantic 输入模型与枚举。

纯数据叶子模块：只依赖 pydantic 与 artifact_access.MAX_INLINE，不导入 server
运行时。server.py 通过 ``from mcp_models import *``（curated __all__）保持
历史 ``server.<Model>`` 属性访问面。
"""
from __future__ import annotations

import os
from enum import Enum
from pathlib import Path
from typing import Dict, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from artifact_access import MAX_INLINE  # noqa: E402

class ResponseFormat(str, Enum):
    """Tool response format."""

    JSON = "json"
    MARKDOWN = "markdown"


class DocType(str, Enum):
    """Supported SolidWorks document types."""

    PART = "part"
    ASSEMBLY = "assembly"
    DRAWING = "drawing"


class ExportFormat(str, Enum):
    """Supported export formats."""

    STEP = "step"
    STL = "stl"
    IGES = "iges"
    PARASOLID = "parasolid"
    PDF = "pdf"
    DXF = "dxf"


HEADLESS_OPEN_FORMATS = {"cadstudio", "step", "iges", "brep", "stl", "obj", "glb", "dxf", "svg", "pdf", "png"}
DFM_PROCESSES = {"auto", "machining", "sheet_metal", "laser_cutting", "3d_printing", "injection_molding", "injection", "注塑", "CNC", "FDM", "SLA"}
FEA_SOLVERS = {"auto", "calculix", "elmer"}


class BasicPartShape(str, Enum):
    """Low-risk basic part primitives exposed over MCP."""

    CYLINDER = "cylinder"
    BOX = "box"


class AppearanceTarget(str, Enum):
    """Supported appearance targets."""

    DOCUMENT = "document"
    COMPONENT = "component"


class HoleFeatureKind(str, Enum):
    """Supported hole and slot feature kinds."""

    BLIND = "blind"
    THROUGH = "through"
    COUNTERBORE = "counterbore"
    COUNTERSINK = "countersink"
    SEMICIRCULAR_SLOT = "semicircular_slot"


class BaseInput(BaseModel):
    """Common Pydantic config."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class SolidWorksConnectInput(BaseInput):
    """Input for connecting to SolidWorks."""

    visible: bool = Field(default=True, description="Whether a newly started SolidWorks instance should be visible.")
    wait_seconds: int = Field(default=5, ge=0, le=60, description="Seconds to wait after starting SolidWorks.")
    version: Optional[int] = Field(default=None, ge=2010, le=2035, description="Optional target SolidWorks year; reject a different connected version.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksApiLookupInput(BaseInput):
    """Input for version-specific API evidence lookup and optional setup."""

    interface: Optional[str] = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    member: Optional[str] = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    task: Optional[str] = Field(default=None, min_length=1, max_length=10000, description="Natural-language task, processed locally to identify API candidates.")
    version: Optional[int] = Field(default=None, ge=2010, le=2035, description="Target SolidWorks year; otherwise identify the current instance or unique installation.")
    process_id: Optional[int] = Field(default=None, gt=0, description="Optional target running SolidWorks process ID.")
    offline: bool = Field(default=False, strict=True, description="Do not access the network; local help and previously retrieved document cache may still be used.")
    parallel_fallback: bool = Field(default=True, strict=True, description="Use anonymous Parallel MCP when direct retrieval fails and no cached document is available.")
    auto_install: bool = Field(default=True, strict=True, description="Automatically install missing lookup dependencies and recover verified local API Help when online.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @model_validator(mode="after")
    def validate_lookup_request(self):
        if bool(self.task) == bool(self.interface or self.member) or (not self.task and not (self.interface and self.member)):
            raise ValueError("Provide either task, or both interface and member.")
        return self


class CadStudioBackendRouteInput(BaseInput):
    """Input for resolving a language/runtime backend from the capability matrix."""

    operation_id: str = Field(..., min_length=1, max_length=160)
    available_backends: list[str] = Field(default_factory=list, max_length=50)
    available_requirements: list[str] = Field(default_factory=list, max_length=50)
    solidworks_revision: Optional[str] = Field(default=None, max_length=40)
    exact_api: bool = Field(default=False)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class CadStudioOpenFormatInput(BaseInput):
    """Input for no-CAD open-format export from a NeutralCadDocument."""

    input_path: str = Field(..., min_length=1, description="Absolute .cadstudio.json NeutralCadDocument path.")
    output_dir: str = Field(..., min_length=1, description="Absolute output directory for open-format artifacts.")
    formats: list[str] = Field(default_factory=lambda: ["cadstudio", "step", "iges", "brep", "stl", "obj", "glb", "dxf", "svg", "pdf", "png"], min_length=1, max_length=12)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"Input must be an existing .cadstudio.json file: {value}")
        return value

    @field_validator("formats")
    @classmethod
    def formats_must_be_whitelisted(cls, values: list[str]) -> list[str]:
        normalized = [value.lower().lstrip(".") for value in values]
        unsupported = [value for value in normalized if value not in HEADLESS_OPEN_FORMATS]
        if unsupported:
            raise ValueError("Unsupported open formats: " + ", ".join(unsupported))
        return normalized


class CadStudioDxfPreviewInput(BaseInput):
    """Input for read-only DXF to PreviewScene conversion."""

    source_path: str = Field(..., min_length=1, description="Absolute existing DXF path.")
    output_path: str = Field(..., min_length=1, description="Absolute non-existing .scene.json output path.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("source_path")
    @classmethod
    def source_must_be_existing_dxf(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".dxf" or not path.is_file():
            raise ValueError(f"Source must be an existing DXF file: {value}")
        return value

    @field_validator("output_path")
    @classmethod
    def output_must_be_new_scene_json(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if not path.name.lower().endswith(".scene.json"):
            raise ValueError("Output must use the .scene.json suffix")
        if path.exists():
            raise ValueError(f"Refusing to overwrite existing PreviewScene: {path.name}")
        return value


class CadStudioDrcReviewInput(BaseInput):
    """中性文档设计规则检查；报告会写入新文件。"""

    input_path: str = Field(..., min_length=1, description="Existing NeutralCadDocument JSON file.")
    output_path: str = Field(..., min_length=1, description="JSON report path; existing files are never overwritten.")
    profile_paths: list[str] = Field(default_factory=list, max_length=8)
    rule_packs: list[str] = Field(default_factory=list, max_length=8)
    baseline_path: Optional[str] = Field(default=None, description="Optional prior DRC report JSON.")
    regression_gate: bool = Field(default=False, description="Compare findings to the supplied baseline.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON)

    @field_validator("input_path", "output_path")
    @classmethod
    def json_path(cls, value: str) -> str:
        if Path(os.path.expandvars(value)).expanduser().suffix.lower() != ".json":
            raise ValueError("Path must refer to a JSON file")
        return value


class CadStudioDfmReviewInput(BaseInput):
    """Input for NeutralCadDocument DFM review."""

    input_path: str = Field(..., min_length=1, description="Absolute .cadstudio.json NeutralCadDocument path.")
    output_path: str = Field(..., min_length=1, description="Absolute JSON report path; existing files are versioned instead of overwritten.")
    process: str = Field(default="auto", description="auto, machining, sheet_metal, laser_cutting, 3d_printing, CNC, FDM, or SLA.")
    profile_paths: list[str] = Field(default_factory=list, max_length=8, description="Optional DFM profile JSON paths; merged as supplier capability intersection.")
    brep_evidence_path: Optional[str] = Field(default=None, description="Optional SolidWorks/OCCT B-Rep evidence JSON path.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"Input must be an existing .cadstudio.json file: {value}")
        return value

    @field_validator("output_path")
    @classmethod
    def output_path_must_be_json(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json":
            raise ValueError(f"Output must be a JSON report path: {value}")
        return value

    @field_validator("process")
    @classmethod
    def process_must_be_whitelisted(cls, value: str) -> str:
        if value not in DFM_PROCESSES:
            raise ValueError("Unsupported DFM process: " + value)
        return value

    @field_validator("profile_paths")
    @classmethod
    def profile_paths_must_exist(cls, values: list[str]) -> list[str]:
        missing = [value for value in values if not Path(os.path.expandvars(value)).expanduser().is_file()]
        if missing:
            raise ValueError("DFM profile files do not exist: " + ", ".join(missing[:5]))
        return values

    @field_validator("brep_evidence_path")
    @classmethod
    def brep_evidence_must_exist(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"B-Rep evidence must be an existing JSON file: {value}")
        return value


class CadStudioRoutingReviewInput(BaseInput):
    """Input for neutral Routing review."""

    input_path: str = Field(..., min_length=1, description="Absolute Routing JSON path.")
    output_path: str = Field(..., min_length=1, description="Absolute JSON report path; existing files are versioned instead of overwritten.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"Routing input must be an existing JSON file: {value}")
        return value

    @field_validator("output_path")
    @classmethod
    def output_path_must_be_json(cls, value: str) -> str:
        if Path(os.path.expandvars(value)).expanduser().suffix.lower() != ".json":
            raise ValueError(f"Output must be a JSON report path: {value}")
        return value


class CadStudioRoutingPreflightInput(BaseInput):
    """Input for SolidWorks Routing preflight."""

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class CadStudioFeaPreflightInput(BaseInput):
    """Input for open solver FEA preflight."""

    solver: str = Field(default="auto", description="auto, calculix, or elmer.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("solver")
    @classmethod
    def solver_must_be_whitelisted(cls, value: str) -> str:
        if value not in FEA_SOLVERS:
            raise ValueError("Unsupported FEA solver: " + value)
        return value


class CadStudioFeaPrepareInput(BaseInput):
    """Input for preparing a whitelisted CalculiX FEA deck."""

    input_path: str = Field(..., min_length=1, description="Absolute FEA 1.0 request JSON path.")
    output_dir: str = Field(..., min_length=1, description="Output directory for versioned CalculiX .inp artifacts.")
    solver: str = Field(default="auto", description="auto, calculix, or elmer.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"FEA input must be an existing JSON file: {value}")
        return value

    @field_validator("solver")
    @classmethod
    def solver_must_be_whitelisted(cls, value: str) -> str:
        if value not in FEA_SOLVERS:
            raise ValueError("Unsupported FEA solver: " + value)
        return value


class CadStudioFeaRunInput(BaseInput):
    """Input for running an approved local FEA solver."""

    input_path: str = Field(..., min_length=1, description="Absolute FEA 1.0 request JSON path.")
    output_dir: str = Field(..., min_length=1, description="Output directory for versioned solver artifacts.")
    timeout_seconds: int = Field(default=600, ge=1, le=86400, description="Solver timeout in seconds.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"FEA input must be an existing JSON file: {value}")
        return value


class CadStudioFeaConvergenceInput(BaseInput):
    """Input for running a whitelisted CalculiX mesh convergence sequence."""

    input_path: str = Field(..., min_length=1, description="Absolute FEA convergence 1.0 request JSON path.")
    output_dir: str = Field(..., min_length=1, description="Output directory for versioned convergence artifacts.")
    timeout_seconds_per_case: int = Field(default=600, ge=1, le=86400, description="Timeout for each mesh case.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"FEA convergence input must be an existing JSON file: {value}")
        return value


class CadStudioAdvancedGeometryInput(BaseInput):
    """Input for advanced surface/mold plan preflight."""

    input_path: str = Field(..., min_length=1, description="Absolute advanced geometry plan JSON path.")
    output_path: str = Field(..., min_length=1, description="Absolute JSON report path; existing files are versioned instead of overwritten.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"Advanced geometry input must be an existing JSON file: {value}")
        return value

    @field_validator("output_path")
    @classmethod
    def output_path_must_be_json(cls, value: str) -> str:
        if Path(os.path.expandvars(value)).expanduser().suffix.lower() != ".json":
            raise ValueError(f"Output must be a JSON report path: {value}")
        return value


class CadStudioOcpLoftInput(BaseInput):
    """Input for creating a restricted OCP parametric loft."""

    input_path: str = Field(..., min_length=1, description="Absolute OCP Loft 1.0 JSON request path.")
    output_dir: str = Field(..., min_length=1, description="Output directory for versioned STEP/BREP/STL artifacts.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"OCP Loft input must be an existing JSON file: {value}")
        return value


class CadStudioOcpSurfaceInput(BaseInput):
    """Input for restricted OCP smooth loft, sweep, knit, or thicken."""

    input_path: str = Field(..., min_length=1, description="Absolute OCP advanced surface 1.0 JSON request path.")
    output_dir: str = Field(..., min_length=1, description="Output directory for versioned STEP/BREP/STL artifacts.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("input_path")
    @classmethod
    def input_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"OCP surface input must be an existing JSON file: {value}")
        return value


class SolidWorksHealthCheckInput(BaseInput):
    """Input for checking the local SolidWorks automation environment."""

    start_solidworks: bool = Field(default=False, description="Start/connect SolidWorks for a live COM check.")
    check_motion_type_library: bool = Field(default=True, description="Check for swmotionstudy.tlb availability.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksSketchOnPlaneInput(BaseInput):
    """Input for sketching on a plane and creating a boss extrude."""

    plane_name: str = Field(default="Front Plane", description="Sketch plane, English or Chinese name.")
    shape: Literal["circle", "rectangle", "corner_rectangle", "slot", "polygon"] = Field(
        default="circle", description="Profile shape to draw."
    )
    center_x_mm: float = Field(default=0.0, description="Profile center X or first slot arc center X, mm.")
    center_y_mm: float = Field(default=0.0, description="Profile center Y or first slot arc center Y, mm.")
    radius_mm: Optional[float] = Field(default=None, gt=0.0, le=2500.0, description="Circle or polygon radius, or slot half-width, mm.")
    width_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Rectangle width, mm.")
    height_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Rectangle height, mm.")
    corner_x2_mm: Optional[float] = Field(default=None, description="Corner rectangle second corner X, mm.")
    corner_y2_mm: Optional[float] = Field(default=None, description="Corner rectangle second corner Y, mm.")
    slot_end_x_mm: Optional[float] = Field(default=None, description="Slot end X in sketch coordinates, mm.")
    slot_end_y_mm: Optional[float] = Field(default=None, description="Slot end Y in sketch coordinates, mm.")
    sides: int = Field(default=6, ge=3, le=64, description="Polygon side count.")
    depth_mm: float = Field(..., gt=0.0, le=5000.0, description="Extrude depth, mm.")
    midplane: bool = Field(default=False, description="Extrude symmetrically about the sketch plane.")
    cut: bool = Field(default=False, description="Create a cut instead of a boss.")
    direction: bool = Field(default=True, description="Extrude direction flag. Set false when cutting a boss built toward -Z.")
    flip: bool = Field(default=False, description="Flip the cut direction.")
    fully_define: bool = Field(
        default=False,
        description="Fully define the sketch and return its driving dimension names for later in-place edits.",
    )
    feature_name: Optional[str] = Field(default=None, max_length=120)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksExtrudeSketchInput(BaseInput):
    """Input for extruding an existing sketch, used by local feature repair."""

    sketch_name: str = Field(..., min_length=1, max_length=240, description="Existing sketch feature name, e.g. 草图2.")
    depth_mm: float = Field(default=0.0, ge=0.0, le=5000.0, description="Depth in mm; 0 means through-all for a cut.")
    cut: bool = Field(default=False, description="Create a cut instead of a boss.")
    midplane: bool = Field(default=False, description="Extrude symmetrically about the sketch plane.")
    direction: bool = Field(default=True, description="Extrude direction flag passed to the native helper.")
    flip: bool = Field(default=False, description="Flip the cut direction.")
    component: str = Field(
        default="",
        max_length=512,
        description="Optional component name or path inside the active assembly.",
    )
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksRevolveInput(BaseInput):
    """Input for a revolve boss from a sketch profile."""

    sketch_name: str = Field(..., min_length=1, description="Profile sketch name.")
    angle_deg: float = Field(default=360.0, gt=0.0, le=360.0, description="Revolve angle, degrees.")
    axis_sketch_name: Optional[str] = Field(default=None, max_length=240, description="Optional axis sketch name.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksFilletInput(BaseInput):
    """Input for a constant-radius fillet on semantically selected edges."""

    radius_mm: float = Field(..., gt=0.0, le=2500.0, description="Fillet radius, mm.")
    axis: Literal["x", "y", "z", "vertical", "all"] = Field(
        default="z", description="Only fillet edges parallel to this axis. 'all' skips direction filtering."
    )
    min_length_mm: Optional[float] = Field(default=None, gt=0.0, description="Only edges at least this long, mm.")
    max_length_mm: Optional[float] = Field(default=None, gt=0.0, description="Only edges at most this long, mm.")
    convex_only: bool = Field(default=False, description="Only convex edges (outer corners).")
    concave_only: bool = Field(default=False, description="Only concave edges (inner corners).")
    dry_run: bool = Field(
        default=False,
        description="Only report which edges match; do not create the fillet. Use this to verify edge selection first.",
    )
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksChamferInput(BaseInput):
    """Input for a chamfer on semantically selected edges."""

    distance_mm: float = Field(..., gt=0.0, le=2500.0, description="Chamfer distance, mm.")
    angle_deg: float = Field(default=45.0, gt=0.0, lt=90.0, description="Chamfer angle, degrees.")
    axis: Literal["x", "y", "z", "vertical", "all"] = Field(default="all", description="Edge direction filter.")
    convex_only: bool = Field(default=False)
    concave_only: bool = Field(default=False)
    dry_run: bool = Field(default=False, description="Only report matching edges; do not create the chamfer.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksShellInput(BaseInput):
    """Input for a shell feature."""

    thickness_mm: float = Field(..., gt=0.0, le=2500.0, description="Wall thickness, mm.")
    face_to_remove: Optional[str] = Field(
        default=None, max_length=240, description="Name of the face to remove (open face). Omit for a closed shell."
    )
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksPatternInput(BaseInput):
    """Input for a linear or circular pattern of an existing feature."""

    feature_name: str = Field(..., min_length=1, max_length=240, description="Name of the feature to pattern.")
    pattern_type: Literal["linear", "circular"] = Field(default="linear")
    count: int = Field(default=2, ge=2, le=1000, description="Total instance count including the seed.")
    spacing_mm: float = Field(default=10.0, gt=0.0, description="Linear spacing between instances, mm.")
    direction: Literal["x", "y", "z"] = Field(default="x", description="Linear pattern direction.")
    axis_name: Optional[str] = Field(
        default=None, max_length=240, description="Circular pattern axis: a reference axis name or edge."
    )
    angle_deg: float = Field(default=360.0, gt=0.0, le=360.0, description="Circular pattern total angle, degrees.")
    equal_spacing: bool = Field(default=True, description="Circular pattern equal spacing.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksMirrorInput(BaseInput):
    """Input for mirroring a feature about a plane."""

    feature_name: str = Field(..., min_length=1, max_length=240, description="Feature to mirror.")
    mirror_plane_name: str = Field(default="Right Plane", max_length=240, description="Mirror plane name.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksEdgeInspectionInput(BaseInput):
    """Input for listing model edges with optional geometric filters."""

    axis: Literal["x", "y", "z", "vertical", "all"] = Field(default="all")
    circular: Optional[bool] = Field(default=None, description="True = only circular edges, False = only straight.")
    diameter_mm: Optional[float] = Field(default=None, gt=0.0, description="Filter circular edges by diameter, mm.")
    diameter_tolerance_mm: float = Field(default=0.05, ge=0.0, le=10.0)
    min_length_mm: Optional[float] = Field(default=None, gt=0.0)
    max_length_mm: Optional[float] = Field(default=None, gt=0.0)
    limit: int = Field(default=100, ge=1, le=2000, description="Maximum edges to return.")
    include_convexity: bool = Field(
        default=True, description="Compute convex/concave for each edge. Costs extra B-Rep reads."
    )
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksMassPropertiesInput(BaseInput):
    """Input for reading mass properties of the active document."""

    density_kg_m3: Optional[float] = Field(
        default=None, gt=0.0, le=30000.0,
        description="Override material density. Omit to use the material assigned in the document.",
    )
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksBoundingBoxInput(BaseInput):
    """Input for reading the active document bounding box."""

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksInterferenceInput(BaseInput):
    """Input for running interference detection on the active assembly."""

    treat_subassemblies_as_components: bool = Field(default=False)
    treat_coincidence_as_interference: bool = Field(
        default=False,
        description="Off by default: mating faces of bolted joints are coincident and would flood the report.",
    )
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksUnitsInput(BaseInput):
    """Input for reading or setting document units."""

    linear_unit: Optional[str] = Field(
        default=None, pattern="^(mm|cm|m|in|ft|in_micro|mil)$",
        description="Set the linear unit. Omit to only read current units.",
    )
    angular_unit: Optional[str] = Field(
        default=None, pattern="^(deg|rad)$", description="Set the angular unit."
    )
    decimals: Optional[int] = Field(default=None, ge=0, le=8, description="Decimal places for display.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class DesignSpecValidateInput(BaseInput):
    """Input for validating a design spec file without building anything."""

    spec_path: str = Field(..., min_length=1, description="Absolute path to a design spec .json file.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class DesignSpecBuildInput(BaseInput):
    """Input for building a part from a design spec."""

    spec_path: str = Field(..., min_length=1, description="Absolute path to a design spec .json file.")
    output_path: Optional[str] = Field(
        default=None, description="Absolute .SLDPRT save path. Omit to leave the document unsaved."
    )
    template_path: Optional[str] = Field(default=None, description="Optional part template path.")
    apply_fillets: bool = Field(default=True, description="Apply the fillets section.")
    verify_geometry: bool = Field(default=True, description="Read back geometry and compare against the verify section.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksRecoverInput(BaseInput):
    """Input for diagnosing and recovering a blocked SolidWorks session."""

    dismiss_dialogs: bool = Field(
        default=False,
        description=(
            "Send WM_CLOSE to detected SolidWorks modal dialogs. Off by default because "
            "dismissing a template/overwrite prompt can discard unsaved user changes."
        ),
    )
    probe_timeout_seconds: float = Field(
        default=15.0, gt=0.0, le=120.0,
        description="Seconds to wait for the operation lock while probing COM responsiveness.",
    )


class SolidWorksNewDocumentInput(BaseInput):
    """Input for creating a new document."""

    doc_type: DocType = Field(default=DocType.PART, description="Document type to create.")
    template_path: Optional[str] = Field(default=None, description="Optional explicit SolidWorks template path.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksCreateBasicPartInput(BaseInput):
    """Input for creating a simple box or cylinder part."""

    shape: BasicPartShape = Field(default=BasicPartShape.CYLINDER, description="Part primitive to create.")
    output_path: Optional[str] = Field(default=None, description="Optional absolute .SLDPRT Save As path.")
    plane_name: str = Field(default="Front Plane", min_length=1, description="Sketch plane name, English or Chinese.")
    width_mm: float = Field(default=80.0, gt=0.0, le=5000.0, description="Box width in mm.")
    height_mm: float = Field(default=60.0, gt=0.0, le=5000.0, description="Box height in mm.")
    radius_mm: float = Field(default=25.0, gt=0.0, le=2500.0, description="Cylinder radius in mm.")
    depth_mm: float = Field(default=50.0, gt=0.0, le=5000.0, description="Extrusion depth in mm.")
    color: Optional[str] = Field(default=None, description="Optional document appearance color, e.g. #BFC4C8.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksOpenDocumentInput(BaseInput):
    """Input for opening an existing document."""

    path: str = Field(..., min_length=1, description="Absolute path to .SLDPRT/.SLDASM/.SLDDRW or importable file.")
    read_only: bool = Field(default=False, description="Open document read-only.")
    silent: bool = Field(default=True, description="Use SolidWorks silent open option.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("path")
    @classmethod
    def path_must_exist(cls, value: str) -> str:
        if not Path(os.path.expandvars(value)).expanduser().exists():
            raise ValueError(f"File does not exist: {value}")
        return value


class SolidWorksSaveDocumentInput(BaseInput):
    """Input for saving the active document."""

    path: Optional[str] = Field(default=None, description="Optional Save As path. Omit to save current document.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksCloseDocumentsInput(BaseInput):
    """Input for closing SolidWorks documents."""

    close_all: bool = Field(default=False, description="Close all documents when true; otherwise close active document.")
    save_changes: bool = Field(default=False, description="Whether SolidWorks should save changed documents when closing all.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksAddComponentInput(BaseInput):
    """Input for adding a component to the active assembly."""

    path: str = Field(..., min_length=1, description="Absolute path to .SLDPRT or .SLDASM component.")
    x_mm: float = Field(default=0.0, description="Insertion X coordinate in mm.")
    y_mm: float = Field(default=0.0, description="Insertion Y coordinate in mm.")
    z_mm: float = Field(default=0.0, description="Insertion Z coordinate in mm.")
    config_name: str = Field(default="", description="Optional component configuration name.")
    fix_component: bool = Field(default=False, description="Fix the inserted component in the assembly.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("path")
    @classmethod
    def component_path_must_exist(cls, value: str) -> str:
        if not Path(os.path.expandvars(value)).expanduser().exists():
            raise ValueError(f"File does not exist: {value}")
        return value


class SolidWorksSetComponentFixedInput(BaseInput):
    """Input for fixing or floating a component in the active assembly."""

    component_keyword: str = Field(..., min_length=1, description="Keyword in the component name.")
    fixed: bool = Field(default=True, description="True=fix component, False=float component.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksExportInput(BaseInput):
    """Input for exporting the active document."""

    output_path: str = Field(..., min_length=1, description="Absolute output file path.")
    export_format: ExportFormat = Field(..., description="Export format.")
    stl_quality: str = Field(default="fine", description="STL quality: coarse or fine.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksDimensionUpdateInput(BaseInput):
    """Input for updating a named model dimension in millimeters."""

    dimension_name: str = Field(..., min_length=1, max_length=240, description="Exact dimension name, e.g. D1@Boss-Extrude1.")
    value_mm: float = Field(..., gt=0.0, le=100000.0, description="New dimension value in millimeters.")
    component: str = Field(
        default="",
        max_length=512,
        description="Optional component name or path inside the active assembly. When set, edit that component in place and save the part file instead of the assembly.",
    )
    configuration_mode: str = Field(default="current", pattern="^(current|all|specific)$")
    configuration_names: list[str] = Field(default_factory=list, max_length=200)
    rebuild: bool = Field(default=True)
    save: bool = Field(default=False, description="Save the edited document after a verified rebuild (the component part when component is set).")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksDimensionListInput(BaseInput):
    """Input for listing editable dimensions as localized parameter names."""

    component: str = Field(
        default="",
        max_length=512,
        description="Optional component name or path inside the active assembly.",
    )
    limit: int = Field(default=200, ge=1, le=2000)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksDeleteFeatureInput(BaseInput):
    """Input for deleting one feature locally instead of rebuilding the model."""

    feature_name: str = Field(..., min_length=1, max_length=240, description="Exact feature name from the feature tree.")
    component: str = Field(
        default="",
        max_length=512,
        description="Optional component name or path inside the active assembly.",
    )
    allow_sketch: bool = Field(default=True, description="Allow deleting a sketch feature (default true).")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksAddinHostStatusInput(BaseInput):
    """Input for read-only C# Add-in host deployment and runtime diagnostics."""

    assembly_path: Optional[str] = Field(default=None, description="Optional absolute Add-in assembly path.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksConfigurationCreateInput(BaseInput):
    """Input for creating and optionally activating a SolidWorks configuration."""

    configuration_name: str = Field(..., min_length=1, max_length=240)
    comment: str = Field(default="", max_length=1024)
    alternate_name: str = Field(default="", max_length=240)
    options: int = Field(default=0, ge=0, description="swConfigurationOptions2_e bitmask; default 0.")
    if_exists: str = Field(default="reuse", pattern="^(reuse|error)$")
    activate: bool = Field(default=True)
    rebuild: bool = Field(default=True)
    save: bool = Field(default=False)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksConfigurationInspectInput(BaseInput):
    """Input for inspecting the active document configuration family."""

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksConfigurationActivateInput(BaseInput):
    """Input for activating and verifying an existing SolidWorks configuration."""

    configuration_name: str = Field(..., min_length=1, max_length=240)
    rebuild: bool = Field(default=True)
    save: bool = Field(default=False)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksCustomPropertiesInput(BaseInput):
    """Input for setting file-level or configuration-level custom properties."""

    properties: Dict[str, str] = Field(..., min_length=1, max_length=100)
    configuration_name: str = Field(default="", max_length=240)
    property_type: str = Field(default="text", pattern="^(text|number|double|yes_no|date)$")
    save: bool = Field(default=False)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksBatchExportInput(BaseInput):
    """Input for exporting multiple SolidWorks files to multiple formats."""

    file_paths: list[str] = Field(..., min_length=1, max_length=200)
    output_dir: str = Field(..., min_length=1)
    formats: list[str] = Field(default_factory=lambda: ["step"], min_length=1, max_length=10)
    overwrite: bool = Field(default=False)
    close_documents: bool = Field(default=True)
    stl_quality: str = Field(default="fine", pattern="^(coarse|fine)$")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("file_paths")
    @classmethod
    def source_files_must_exist(cls, values: list[str]) -> list[str]:
        missing = [value for value in values if not Path(os.path.expandvars(value)).expanduser().is_file()]
        if missing:
            raise ValueError("Source files do not exist: " + ", ".join(missing[:5]))
        return values


class SolidWorksBomExportInput(BaseInput):
    """Input for exporting a reviewed assembly component BOM CSV."""

    output_path: str = Field(..., min_length=1)
    include_excluded: bool = Field(default=False)
    overwrite: bool = Field(default=False)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksPackAndGoInput(BaseInput):
    """Input for native Pack and Go plus the explicit dependency staging fallback."""

    output_dir: str = Field(..., min_length=1)
    include_drawings: bool = Field(default=True)
    include_simulation_results: bool = Field(default=False)
    include_toolbox_components: bool = Field(default=True)
    include_suppressed: bool = Field(default=False)
    flatten: bool = Field(default=False)
    overwrite: bool = Field(default=False)
    fallback_policy: Literal["stage_dependencies", "blocked"] = Field(
        default="stage_dependencies",
        description="原生依赖枚举缺失时生成可审计暂存包，或严格阻断",
    )
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksReviewInput(BaseInput):
    """Input for exporting previews and a review report."""

    output_dir: str = Field(..., min_length=1, description="Directory for BMP previews and JSON report.")
    basename: str = Field(default="mcp_review", min_length=1, max_length=80, description="Output filename prefix.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksGenerateDrawingInput(BaseInput):
    """Input for the structured SolidWorks engineering drawing workflow."""

    spec_path: str = Field(..., min_length=1, description="Existing DrawingSpec v1 JSON path.")
    output_dir: str = Field(..., min_length=1, description="Directory for SLDDRW, PDF, previews, and reports.")
    drawing_filename: str = Field(default="drawing.slddrw", min_length=1, max_length=120)
    overwrite: bool = Field(default=False, description="Allow replacing this run's requested drawing output.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("spec_path")
    @classmethod
    def drawing_spec_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"DrawingSpec must be an existing JSON file: {value}")
        return value

    @field_validator("drawing_filename")
    @classmethod
    def drawing_filename_must_be_slddrw(cls, value: str) -> str:
        if Path(value).name != value or Path(value).suffix.lower() != ".slddrw":
            raise ValueError("drawing_filename must be a filename ending in .slddrw")
        return value


class SolidWorksReviewDrawingInput(BaseInput):
    """Input for the full engineering drawing review gate."""

    drawing_path: str = Field(..., min_length=1, description="Existing .SLDDRW drawing path.")
    spec_path: str = Field(..., min_length=1, description="Existing DrawingSpec v1 JSON path.")
    output_dir: str = Field(..., min_length=1, description="Directory for review reports and previews.")
    pdf_path: Optional[str] = Field(default=None, description="Optional exported PDF for vector text evidence.")
    basename: str = Field(default="drawing_review", min_length=1, max_length=80)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("drawing_path")
    @classmethod
    def drawing_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".slddrw" or not path.is_file():
            raise ValueError(f"Drawing must be an existing .SLDDRW file: {value}")
        return value

    @field_validator("spec_path")
    @classmethod
    def review_spec_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".json" or not path.is_file():
            raise ValueError(f"DrawingSpec must be an existing JSON file: {value}")
        return value

    @field_validator("pdf_path")
    @classmethod
    def review_pdf_must_exist(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".pdf" or not path.is_file():
            raise ValueError(f"PDF must be an existing file: {value}")
        return value


class SolidWorksInspectDrawingInput(BaseInput):
    """Input for read-only structural drawing inspection."""

    drawing_path: str = Field(..., min_length=1, description="Existing .SLDDRW drawing path.")
    output_dir: str = Field(..., min_length=1, description="Directory for structural report and previews.")
    basename: str = Field(default="drawing_inspect", min_length=1, max_length=80)
    paper_size_hint: Optional[str] = Field(default=None, pattern="^(A4|A3|A2|A1|A0)$")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("drawing_path")
    @classmethod
    def inspect_drawing_path_must_exist(cls, value: str) -> str:
        path = Path(os.path.expandvars(value)).expanduser()
        if path.suffix.lower() != ".slddrw" or not path.is_file():
            raise ValueError(f"Drawing must be an existing .SLDDRW file: {value}")
        return value


class SolidWorksHoleFeatureInput(BaseInput):
    """Input for creating a constrained hole or semicircular slot on the active part."""

    feature_kind: HoleFeatureKind = Field(..., description="Hole or slot kind.")
    center_x_mm: float = Field(default=0.0, description="Hole center X on the sketch plane, mm.")
    center_y_mm: float = Field(default=0.0, description="Hole center Y on the sketch plane, mm.")
    diameter_mm: float = Field(default=5.0, gt=0.0, le=1000.0, description="Main hole diameter, mm.")
    depth_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Blind depth, mm.")
    secondary_diameter_mm: Optional[float] = Field(default=None, gt=0.0, le=2000.0, description="Counterbore/countersink diameter, mm.")
    secondary_depth_mm: Optional[float] = Field(default=None, gt=0.0, le=5000.0, description="Counterbore depth, mm.")
    included_angle_deg: float = Field(default=90.0, ge=10.0, lt=170.0, description="Countersink included angle, degrees.")
    slot_end_x_mm: Optional[float] = Field(default=None, description="Slot end X on the sketch plane, mm.")
    slot_end_y_mm: Optional[float] = Field(default=None, description="Slot end Y on the sketch plane, mm.")
    plane_name: str = Field(default="Front Plane", min_length=1, max_length=120, description="Standard sketch plane.")
    reverse_direction: bool = Field(default=False, description="Reverse the one-sided cut direction so the hole extends to the opposite side of the sketch plane; omit to keep the existing direction.")
    feature_name: str = Field(default="MCP_孔槽", min_length=1, max_length=120, description="Feature tree name.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class HoleExpectationInput(BaseInput):
    """Expected B-Rep hole diameter and axis position in millimeters."""

    id: str = Field(..., min_length=1, max_length=80)
    diameter_mm: float = Field(..., gt=0.0, le=2000.0)
    position_mm: tuple[float, float, float]


class SolidWorksHoleInspectionInput(BaseInput):
    """Input for inspecting B-Rep holes and optional expected positions."""

    expected_holes: list[HoleExpectationInput] = Field(default_factory=list)
    position_tolerance_mm: float = Field(default=0.1, gt=0.0, le=10.0)
    diameter_tolerance_mm: float = Field(default=0.05, gt=0.0, le=10.0)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksPlaneCoincidentMateInput(BaseInput):
    """Input for adding a coincident mate between two component planes/features."""

    component_a_keyword: str = Field(..., min_length=1, description="Keyword in the first component name.")
    component_b_keyword: str = Field(..., min_length=1, description="Keyword in the second component name.")
    feature_a_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component A.")
    feature_b_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component B.")
    mate_name: Optional[str] = Field(default=None, max_length=120, description="Optional mate feature name.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksPlaneDistanceMateInput(BaseInput):
    """Input for adding a distance mate between two component planes/features."""

    component_a_keyword: str = Field(..., min_length=1, description="Keyword in the first component name.")
    component_b_keyword: str = Field(..., min_length=1, description="Keyword in the second component name.")
    feature_a_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component A.")
    feature_b_name: str = Field(default="Front Plane", min_length=1, description="Feature/plane name inside component B.")
    distance_mm: float = Field(default=0.0, ge=0.0, le=5000.0, description="Mate distance in mm.")
    mate_name: Optional[str] = Field(default=None, max_length=120, description="Optional mate feature name.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksConcentricMateInput(BaseInput):
    """Input for adding a concentric mate by largest matching cylinder faces."""

    component_a_keyword: str = Field(..., min_length=1, description="Keyword in the first component name.")
    component_b_keyword: str = Field(..., min_length=1, description="Keyword in the second component name.")
    radius_a_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum cylinder radius in component A, mm.")
    radius_a_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum cylinder radius in component A, mm.")
    radius_b_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum cylinder radius in component B, mm.")
    radius_b_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum cylinder radius in component B, mm.")
    lock_rotation: bool = Field(default=False, description="Whether to lock concentric rotation. Keep false for motors.")
    mate_name: Optional[str] = Field(default=None, max_length=120, description="Optional mate feature name.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("radius_a_max_mm")
    @classmethod
    def radius_a_range_valid(cls, value: Optional[float], info):
        if value is not None and value < info.data.get("radius_a_min_mm", 0.0):
            raise ValueError("radius_a_max_mm must be >= radius_a_min_mm")
        return value

    @field_validator("radius_b_max_mm")
    @classmethod
    def radius_b_range_valid(cls, value: Optional[float], info):
        if value is not None and value < info.data.get("radius_b_min_mm", 0.0):
            raise ValueError("radius_b_max_mm must be >= radius_b_min_mm")
        return value


class SolidWorksSetAppearanceInput(BaseInput):
    """Input for setting document or component appearance color."""

    target: AppearanceTarget = Field(default=AppearanceTarget.DOCUMENT, description="Appearance target.")
    color: str = Field(..., min_length=1, description="Preset name or #RRGGBB color.")
    component_keyword: Optional[str] = Field(default=None, description="Required when target=component.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksRotaryMotorInput(BaseInput):
    """Input for adding a constant-speed rotary motor to the active assembly."""

    shaft_component_keyword: str = Field(..., min_length=1, description="Keyword in the stationary shaft/support component name.")
    rotor_component_keyword: str = Field(..., min_length=1, description="Keyword in the rotating component name.")
    shaft_radius_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum shaft cylinder radius in mm.")
    shaft_radius_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum shaft cylinder radius in mm.")
    rotor_radius_min_mm: float = Field(default=0.0, ge=0.0, description="Minimum rotor cylinder radius in mm.")
    rotor_radius_max_mm: Optional[float] = Field(default=None, ge=0.0, description="Maximum rotor cylinder radius in mm.")
    rpm: float = Field(default=60.0, description="Constant motor speed in RPM.")
    study_name: str = Field(default="MCP_旋转马达算例", min_length=1, max_length=120, description="Motion Study name.")
    motor_name: str = Field(default="MCP_匀速旋转马达", min_length=1, max_length=120, description="Motor feature name.")
    duration_seconds: float = Field(default=4.0, gt=0.0, le=120.0, description="Motion Study duration in seconds.")
    calculate: bool = Field(default=True, description="Calculate the Motion Study after creating the motor.")
    play: bool = Field(default=False, description="Play the animation after calculation.")
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")

    @field_validator("shaft_radius_max_mm")
    @classmethod
    def shaft_radius_range_valid(cls, value: Optional[float], info):
        if value is not None and value < info.data.get("shaft_radius_min_mm", 0.0):
            raise ValueError("shaft_radius_max_mm must be >= shaft_radius_min_mm")
        return value

    @field_validator("rotor_radius_max_mm")
    @classmethod
    def rotor_radius_range_valid(cls, value: Optional[float], info):
        if value is not None and value < info.data.get("rotor_radius_min_mm", 0.0):
            raise ValueError("rotor_radius_max_mm must be >= rotor_radius_min_mm")
        return value


class SolidWorksMotionAuditInput(BaseInput):
    """Input for auditing Motion Study definitions and result freshness."""

    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class SolidWorksMotionValidationInput(BaseInput):
    """Input for enforcing Motion Study delivery requirements."""

    study_name: Optional[str] = Field(default=None, max_length=120)
    expected_study_type: Optional[int] = Field(default=None, ge=0, le=10)
    minimum_duration_seconds: float = Field(default=0.001, gt=0.0, le=3600.0)
    minimum_motor_count: int = Field(default=1, ge=0, le=1000)
    require_results: bool = Field(default=True)
    response_format: ResponseFormat = Field(default=ResponseFormat.JSON, description="Return format.")


class ArtifactReadInput(BaseInput):
    """@brief 使用交付 ID 取回图片或有界文件块，禁止传任意本地路径。"""
    artifact_id: str = Field(..., pattern=r"^mcp-[0-9a-f]{32}-[0-9]{1,5}$")
    offset: int = Field(default=0, ge=0)
    max_bytes: int = Field(default=1024 * 1024, ge=1, le=MAX_INLINE)
    as_preview: bool = Field(default=True)
    full_size: bool = Field(
        default=False,
        description="Keep the original preview resolution. Default downscales to a 1024px long edge to limit context tokens.",
    )


__all__ = ["ResponseFormat", "DocType", "ExportFormat", "BasicPartShape", "AppearanceTarget", "HoleFeatureKind", "BaseInput", "SolidWorksConnectInput", "SolidWorksApiLookupInput", "CadStudioBackendRouteInput", "CadStudioOpenFormatInput", "CadStudioDxfPreviewInput", "CadStudioDrcReviewInput", "CadStudioDfmReviewInput", "CadStudioRoutingReviewInput", "CadStudioRoutingPreflightInput", "CadStudioFeaPreflightInput", "CadStudioFeaPrepareInput", "CadStudioFeaRunInput", "CadStudioFeaConvergenceInput", "CadStudioAdvancedGeometryInput", "CadStudioOcpLoftInput", "CadStudioOcpSurfaceInput", "SolidWorksHealthCheckInput", "SolidWorksSketchOnPlaneInput", "SolidWorksExtrudeSketchInput", "SolidWorksRevolveInput", "SolidWorksFilletInput", "SolidWorksChamferInput", "SolidWorksShellInput", "SolidWorksPatternInput", "SolidWorksMirrorInput", "SolidWorksEdgeInspectionInput", "SolidWorksMassPropertiesInput", "SolidWorksBoundingBoxInput", "SolidWorksInterferenceInput", "SolidWorksUnitsInput", "DesignSpecValidateInput", "DesignSpecBuildInput", "SolidWorksRecoverInput", "SolidWorksNewDocumentInput", "SolidWorksCreateBasicPartInput", "SolidWorksOpenDocumentInput", "SolidWorksSaveDocumentInput", "SolidWorksCloseDocumentsInput", "SolidWorksAddComponentInput", "SolidWorksSetComponentFixedInput", "SolidWorksExportInput", "SolidWorksDimensionUpdateInput", "SolidWorksDimensionListInput", "SolidWorksDeleteFeatureInput", "SolidWorksAddinHostStatusInput", "SolidWorksConfigurationCreateInput", "SolidWorksConfigurationInspectInput", "SolidWorksConfigurationActivateInput", "SolidWorksCustomPropertiesInput", "SolidWorksBatchExportInput", "SolidWorksBomExportInput", "SolidWorksPackAndGoInput", "SolidWorksReviewInput", "SolidWorksGenerateDrawingInput", "SolidWorksReviewDrawingInput", "SolidWorksInspectDrawingInput", "SolidWorksHoleFeatureInput", "HoleExpectationInput", "SolidWorksHoleInspectionInput", "SolidWorksPlaneCoincidentMateInput", "SolidWorksPlaneDistanceMateInput", "SolidWorksConcentricMateInput", "SolidWorksSetAppearanceInput", "SolidWorksRotaryMotorInput", "SolidWorksMotionAuditInput", "SolidWorksMotionValidationInput", "ArtifactReadInput", "HEADLESS_OPEN_FORMATS", "DFM_PROCESSES", "FEA_SOLVERS"]
