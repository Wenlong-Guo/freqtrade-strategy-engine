import importlib.util
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from test_research import task

from fse.project import Project
from fse.spec import Spec, digest, encode_json
from fse.store import Store


@unittest.skipUnless(importlib.util.find_spec("mcp"), "requires the mcp extra")
class McpTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_identity_events_and_exact_spec(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project_root = root / "strategy"
            project_root.mkdir()
            (project_root / "candidate.py").write_text("class Candidate: pass\n", encoding="utf-8")
            env = {"PYTHONDONTWRITEBYTECODE": "1"}
            if os.environ.get("PYTHONPATH"):
                env["PYTHONPATH"] = os.environ["PYTHONPATH"]
            store = Store(Project.create(project_root, None, "sqlite"))
            store.initialize()
            raw = encode_json(task()).replace("0.123", "0.123456789012345678901")
            prepared = store.prepare(Spec.freeze(raw.encode("ascii"), project_root))

            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "fse.cli", "--project", str(project_root), "mcp"],
                env=env,
            )
            async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                tools = (await client.list_tools()).tools
                self.assertEqual({item.name for item in tools},
                                 {"health", "task_list", "task_get", "job_get", "events", "job_result", "archive_list",
                                  "loop_get", "discovery_status"})
                result = await client.call_tool("discovery_status", {"task": "experiment"})
                self.assertFalse(result.isError)
                self.assertTrue(all(item.annotations.readOnlyHint for item in tools))
                self.assertTrue((await client.call_tool("health")).structuredContent["ready"])
                self.assertEqual((await client.call_tool("task_list")).structuredContent["tasks"][0]["iterations"], 1)
                contract = (await client.call_tool("task_get", {"task": "experiment"})).structuredContent
                self.assertEqual(digest(contract["contract_json"]), contract["contract_sha256"])
                job = await client.call_tool("job_get", {"job_id": prepared["job_id"], "include_spec": True})
                frozen = job.structuredContent["spec_json"]
                self.assertEqual(digest(frozen), prepared["input_sha256"])
                self.assertIn("0.123456789012345678901", frozen)
                events = (await client.call_tool("events")).structuredContent
                self.assertEqual(events["events"][0]["job_id"], prepared["job_id"])
                read_again = await client.call_tool("events", {"after": events["next_cursor"]})
                self.assertEqual(read_again.structuredContent["events"], [])
                result = await client.call_tool("job_result", {"job_id": prepared["job_id"]})
                self.assertEqual(result.structuredContent["state"], "prepared")
                archive = await client.call_tool("archive_list", {"job_id": prepared["job_id"]})
                self.assertEqual(archive.structuredContent["artifacts"], [])
                missing_loop = await client.call_tool("loop_get", {"task": "experiment"})
                self.assertTrue(missing_loop.isError)
