"""FastMCP 实例唯一归属地。

工具模块通过 ``from mcp_app import mcp`` 注册工具；server.py 负责导入各工具
模块完成注册，再安装 ToolGate 网关并运行 ``main()``。
"""
from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "solidworks_mcp",
    instructions=(
        "Local SolidWorks automation over Windows COM. Tools operate on the "
        "currently running SolidWorks desktop session and should be called "
        "serially."
    ),
)

