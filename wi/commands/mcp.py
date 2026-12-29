"""wi mcp: serve wi's capabilities as tools to an MCP host such as OpenCode, over standard input and output."""
import argparse
import json
import sys

from wi import mcp
from wi.result import OK, WiError, fail


def run(argv, prog="mcp"):
    p = argparse.ArgumentParser(prog="wi mcp", description=__doc__ + " Tools: " + ", ".join(mcp.TOOLS) + ".")
    p.add_argument("--tools", metavar="NAME,NAME", help="offer only these tools (default: all)")
    p.add_argument("--read-only", action="store_true", help="offer only tools that change nothing: " + ", ".join(mcp.READ_ONLY))
    p.add_argument("--config", action="store_true", help="print the opencode configuration fragment that starts this server, and exit")
    args = p.parse_args(argv)
    names = args.tools.split(",") if args.tools is not None else None
    try:
        offered = mcp.choose(names, args.read_only)
        if args.config:
            sys.stdout.write(json.dumps(mcp.host_config(names, args.read_only), indent=2) + "\n")
            return OK
    except WiError as e:
        return fail("mcp", e, False)
    return mcp.serve_stdio(mcp.Server(offered))
