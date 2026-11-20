"""risk_tools MCP server (FastMCP over stdio): exposes every function in ``formulas.TOOLS``.

Run standalone with ``python -m src.tools.risk_server``; ``risk_client`` starts it automatically.
"""

from mcp.server.fastmcp import FastMCP

from src.tools.formulas import TOOLS

server = FastMCP("risk_tools", log_level="WARNING")
for _name, _fn in TOOLS.items():
    server.tool(name=_name, description=_fn.__doc__)(_fn)


if __name__ == "__main__":
    server.run("stdio")
