"""MCP transport for COO business tools; dsh owns every model turn.

Only stdio and one trusted development identity are supported. This executable
never imports coo.app, starts its scheduler, or calls coo's model loop.
"""

import argparse
import asyncio
import json
import sys

import anyio
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp import types

from business import BusinessTools


def create_server(business):
    """Build the standard MCP server with serialized business calls."""
    server = Server('soai-business', version='0.1.0')
    lock = asyncio.Lock()

    @server.list_tools()
    async def list_tools():
        return [types.Tool(**tool) for tool in business.catalog()]

    @server.call_tool()
    async def call_tool(name, arguments):
        async with lock:
            value = await anyio.to_thread.run_sync(business.execute, name, arguments)
        failed = (isinstance(value, dict)
                  and (bool(value.get('error')) or value.get('success') is False))
        return types.CallToolResult(
            content=[types.TextContent(type='text', text=json.dumps(value, ensure_ascii=False))],
            isError=failed,
        )

    return server


async def serve(binding):
    """Run stdio while routing legacy business diagnostics to stderr."""
    business = BusinessTools.from_file(binding)
    server = create_server(business)
    protocol_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        async with stdio_server(stdout=anyio.wrap_file(protocol_stdout)) as (reader, writer):
            await server.run(reader, writer, server.create_initialization_options())
    finally:
        sys.stdout = protocol_stdout


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', required=True, help='Trusted single-user binding JSON file')
    args = parser.parse_args()
    asyncio.run(serve(args.binding))
