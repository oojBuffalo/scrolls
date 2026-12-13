"""Exercise read-only custody and maintenance across the real MCP stdio boundary."""

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from scrolls.cli import main


def test_read_only_health_and_recorded_maintenance_match_the_cli(tmp_path, monkeypatch, capsys):
    root = tmp_path / "library"
    monkeypatch.setenv("SCROLLS_HOME", str(root))

    def cli(*args):
        assert main(list(args)) == 0
        return json.loads(capsys.readouterr().out)

    cli("init")
    cli("add", "https://example.com/local-fixture")
    database = root / "db.sqlite"
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "scrolls.cli", "mcp"],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "SCROLLS_HOME": str(root),
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
    )

    async def exercise(log):
        async with (
            stdio_client(params, errlog=log) as (reader, writer),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()

            async def call(tool):
                response = await session.call_tool(tool, arguments={})
                assert not response.isError, response.content
                return response.structuredContent

            database.chmod(0o444)
            try:
                audit = cli("doctor")
                assert audit["fts"]["status"] == "unavailable"
                health = await call("get_library_health")
                for key, value in audit["custody"].items():
                    assert health[key] == value
            finally:
                database.chmod(0o600)

            report = await call("run_maintenance")
            assert report["recheck"]["skipped"] and report["issues"] == 0
            [first] = cli("maintain", "--history")
            assert first["recorded_at"] == report["recorded_at"]
            cli("maintain", "--no-recheck")
            history = await call("get_maintenance_history")
            assert history["result"] == cli("maintain", "--history")
            assert len(history["result"]) == 2

    with (tmp_path / "mcp.log").open("w") as log:
        asyncio.run(asyncio.wait_for(exercise(log), timeout=30))
