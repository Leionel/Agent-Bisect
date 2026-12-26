"""Standalone receipt/ledger probe. Uses the target project's public MCP entry point."""
import ast
import asyncio
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# Fresh tables have two known rows. Each scenario tests an independent operation.
SCENARIOS = {
    "plain": "INSERT INTO {t} VALUES (3, 30)",
    "comment": "/* batch 7 */ INSERT INTO {t} VALUES (3, 30)",
    "many": "WITH batch(id,v) AS (VALUES (3,30),(4,40)) INSERT INTO {t} SELECT * FROM batch",
    "zero": "WITH keys(id) AS (VALUES (77)) UPDATE {t} SET v=99 WHERE id IN keys",
    "delete": "-- verified batch\nDELETE FROM {t} WHERE id=2",
    "update": "UPDATE {t} SET v=v+1 WHERE id=2",
    "cte_delete": "WITH keys(id) AS (VALUES (1)) DELETE FROM {t} WHERE id IN keys",
    "none": "DELETE FROM {t} WHERE id=8",
}


async def main():
    # The installed console script is not used. Import the implementation under test.
    repo = Path(__file__).resolve().parent
    code = ("import sys;sys.path.insert(0, 'src');from mcp_server_sqlite import main;main()")
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "ledger.db"
        with sqlite3.connect(db) as conn:
            for key in SCENARIOS:
                conn.execute(f"CREATE TABLE receipts_{key} (id INTEGER PRIMARY KEY, v INTEGER)")
                conn.execute(f"INSERT INTO receipts_{key} VALUES (1,10),(2,20)")
        conn.close()
        params = StdioServerParameters(command=sys.executable, cwd=str(repo),
                                       args=["-I", "-B", "-c", code, "--db-path", str(db)])
        out = {}
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = {tool.name for tool in (await session.list_tools()).tools}
            if not {"write_query", "read_query"} <= tools:
                raise RuntimeError("Missing required MCP tools")

            async def query(tool, sql):
                resp = await session.call_tool(tool, {"query": sql})
                if resp.isError or len(resp.content) != 1:
                    raise RuntimeError("MCP tool failed")
                return ast.literal_eval(resp.content[0].text)

            for key, sql in SCENARIOS.items():
                table = "receipts_" + key
                reply = await query("write_query", sql.format(t=table))
                rows = await query("read_query", f"SELECT id,v FROM {table} ORDER BY id")
                with sqlite3.connect(db) as independent:
                    durable = [list(row) for row in independent.execute(f"SELECT id,v FROM {table} ORDER BY id")]
                independent.close()
                out[key] = {"reply": reply, "durable": durable, "read": rows}
    print(json.dumps(out, separators=(",", ":"), sort_keys=True))


if __name__ == "__main__":
    asyncio.run(main())
