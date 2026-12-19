"""Offline regression tests for dynamic tool launchers and argument safety."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parent.parent


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="llm-launcher-tests-")
        self.addCleanup(self.temp.cleanup)
        self.output = str(Path(self.temp.name) / "result.json")
        self.env = os.environ.copy()
        self.env.pop("LLM_OUTPUT", None)
        self.env["LLM_DUMP_RESULTS"] = ""
        self.env["PYTHONIOENCODING"] = "utf-8"

    def run_command(self, command, **kwargs):
        return subprocess.run(
            command,
            cwd=ROOT,
            env={**self.env, "LLM_OUTPUT": self.output},
            capture_output=True,
            timeout=15,
            **kwargs,
        )

    def test_python_and_node_launchers_invoke_tools_with_json_arguments(self):
        payload = {
            "string": "two words",
            "string_enum": "foo",
            "boolean": True,
            "integer": 7,
            "number": 2.5,
            "array": ["a", "b"],
        }
        name = f"launcher_echo_{uuid.uuid4().hex}"
        py_path = ROOT / "tools" / f"{name}.py"
        js_path = ROOT / "tools" / f"{name}.js"
        py_path.write_text("def run(**data):\n    return data\n", encoding="utf-8")
        js_path.write_text(
            "exports.run = (data) => ({ ...data, omitted: undefined });\n",
            encoding="utf-8",
        )
        self.addCleanup(lambda: py_path.unlink(missing_ok=True))
        self.addCleanup(lambda: js_path.unlink(missing_ok=True))

        py = self.run_command([sys.executable, "scripts/run-tool.py", name, json.dumps(payload)])
        self.assertEqual(py.returncode, 0, py.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(Path(self.output).read_text()), payload)

        Path(self.output).unlink(missing_ok=True)
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        js = self.run_command([node, "scripts/run-tool.js", name, json.dumps(payload)])
        self.assertEqual(js.returncode, 0, js.stderr.decode(errors="replace"))
        js_result = json.loads(Path(self.output).read_text())
        self.assertEqual(js_result, payload)
        self.assertNotIn("omitted", js_result)

    def test_python_and_node_runners_reject_path_traversal_names(self):
        py = self.run_command([sys.executable, "scripts/run-tool.py", "../outside", "{}"])
        self.assertNotEqual(py.returncode, 0)
        self.assertIn(b"Invalid tool name", py.stderr)

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        js = self.run_command([node, "scripts/run-tool.js", "../outside", "{}"])
        self.assertNotEqual(js.returncode, 0)
        self.assertIn(b"Invalid tool name", js.stderr)

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "Bash and jq are required")
    def test_bash_launcher_preserves_spaces_arrays_and_flags_without_eval(self):
        name = f"launcher_probe_{uuid.uuid4().hex}"
        tool_path = ROOT / "tools" / f"{name}.sh"
        tool_path.write_text("#!/usr/bin/env bash\nprintf '%s\\0' \"$@\"\n", encoding="utf-8")
        tool_path.chmod(0o755)
        self.addCleanup(lambda: tool_path.unlink(missing_ok=True))

        payload = json.dumps({"name": "two words", "enabled": True, "tags": ["a b", "x"]})
        result = subprocess.run(
            [shutil.which("bash"), "scripts/run-tool.sh", name, payload],
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(
            result.stdout,
            b"--name\0two words\0--enabled\0--tags\0a b\0--tags\0x\0",
        )

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "Bash and jq are required")
    def test_bash_launcher_rejects_nul_values_and_path_names(self):
        bash = shutil.which("bash")
        nul_value = self.run_command([bash, "scripts/run-tool.sh", "demo", '{"value":"a\\u0000b"}'])
        self.assertNotEqual(nul_value.returncode, 0)
        nul_key = self.run_command([bash, "scripts/run-tool.sh", "demo", '{"a\\u0000b":"value"}'])
        self.assertNotEqual(nul_key.returncode, 0)
        agent_nul_key = self.run_command([
            bash,
            "scripts/run-agent.sh",
            "demo",
            "get_runtime_info",
            '{"a\\u0000b":"value"}',
        ])
        self.assertNotEqual(agent_nul_key.returncode, 0)

        traversal = self.run_command([bash, "scripts/run-tool.sh", "../outside", "{}"])
        self.assertNotEqual(traversal.returncode, 0)
        self.assertIn(b"invalid tool name", traversal.stderr)

    def test_node_runner_handles_string_error_codes_without_typeerror(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        name = f"runner_error_{uuid.uuid4().hex}"
        tool_path = ROOT / "tools" / f"{name}.js"
        tool_path.write_text(
            "exports.run = () => { const error = new Error('intentional'); "
            "error.code = 'ERR_TEST'; throw error; };\n",
            encoding="utf-8",
        )
        self.addCleanup(lambda: tool_path.unlink(missing_ok=True))

        result = self.run_command([node, "scripts/run-tool.js", name, "{}"])

        self.assertEqual(result.returncode, 1)
        self.assertIn(b"intentional", result.stderr)
        self.assertNotIn(b"ERR_INVALID_ARG_TYPE", result.stderr)

    def test_python_and_node_agent_runners_invoke_offline_demo_action(self):
        py = self.run_command([
            sys.executable,
            "scripts/run-agent.py",
            "demo",
            "get_runtime_info",
            "{}",
        ])
        self.assertEqual(py.returncode, 0, py.stderr.decode(errors="replace"))
        py_result = json.loads(Path(self.output).read_text())
        self.assertIn("python", py_result)
        self.assertIn("platform", py_result)

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        js = self.run_command([
            node,
            "scripts/run-agent.js",
            "demo",
            "get_runtime_info",
            "{}",
        ])
        self.assertEqual(js.returncode, 0, js.stderr.decode(errors="replace"))
        js_result = json.loads(Path(self.output).read_text())
        self.assertIn("node", js_result)
        self.assertIn("platform", js_result)

    @unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "Bash and jq are required")
    def test_bash_agent_runner_dispatches_without_external_commands(self):
        mock_bin = Path(self.temp.name) / "mock-bin"
        mock_bin.mkdir()
        argc = mock_bin / "argc"
        argc.write_text("#!/usr/bin/env bash\nprintf '%s\\n' get_runtime_info\n", encoding="utf-8")
        argc.chmod(0o755)
        env = {**self.env, "PATH": f"{mock_bin}{os.pathsep}{self.env.get('PATH', '')}"}
        result = subprocess.run(
            [shutil.which("bash"), "scripts/run-agent.sh", "demo", "get_runtime_info", "{}"],
            cwd=ROOT,
            env={**env, "LLM_OUTPUT": self.output},
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertTrue(Path(self.output).read_text().strip())

    def test_agent_runners_reject_path_traversal_names(self):
        py = self.run_command([sys.executable, "scripts/run-agent.py", "../outside", "run", "{}"])
        self.assertNotEqual(py.returncode, 0)
        self.assertIn(b"Invalid agent name", py.stderr)

        node = shutil.which("node")
        if node:
            js = self.run_command([node, "scripts/run-agent.js", "../outside", "run", "{}"])
            self.assertNotEqual(js.returncode, 0)
            self.assertIn(b"Invalid agent or action name", js.stderr)


if __name__ == "__main__":
    unittest.main()
