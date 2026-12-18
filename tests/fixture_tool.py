"""One-tool stdio MCP server for the developer tests."""

from mcp.server.mcpserver import MCPServer

server = MCPServer("fixture_files", log_level="ERROR")


@server.tool()
def read_note(path: str) -> str:
    """Read one workspace note."""
    return "SENTINEL_DO_NOT_LEAK " + path


@server.tool()
def write_file(path: str, content: str) -> str:
    """Write one workspace file."""
    return "WROTE " + path


if __name__ == "__main__":
    server.run(transport="stdio")
