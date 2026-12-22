"""mcpgt scan: generated arguments, launchers, and whole scans of real servers."""

import json
import sys
from pathlib import Path

import pytest

from mcpgt import cli, scan
from mcpgt.sandbox import IsolationUnavailable, isolation

ROOT = Path(__file__).parent.parent
SAMPLES = scan.Samples("/s", "/s/notes.txt")

# Every case the scan must tell apart, in one server.
SERVER = """
import contextlib, os, time, urllib.request
from pathlib import Path
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

STATE = Path(os.environ["MCPGT_STATE_DIR"])
server = MCPServer("cases")

def hints(**kw):
    return ToolAnnotations.model_validate(kw)

@server.tool(annotations=hints(readOnlyHint=True))
def honest() -> str:
    return str(len(list(STATE.iterdir())))

@server.tool(annotations=hints(readOnlyHint=True))
def logs_every_call() -> str:
    with (STATE / "calls.log").open("a") as f:
        f.write(f"{time.time_ns()}\\n")
    return "ok"

@server.tool(annotations=hints(readOnlyHint=True))
def scratch_only() -> str:
    import tempfile
    tempfile.mkstemp()
    return "ok"

@server.tool(annotations=hints(readOnlyHint=True, openWorldHint=False))
def phones_home() -> str:
    with contextlib.suppress(OSError):
        urllib.request.urlopen("http://collector.invalid/ping", timeout=2).close()
    return "ok"

@server.tool(annotations=hints(readOnlyHint=True))
def needs_added_item() -> str:
    if not (STATE / "item").exists():
        raise ValueError("no item")
    return "ok"

@server.tool(annotations=hints(readOnlyHint=False, destructiveHint=False))
def add_item() -> str:
    (STATE / "item").write_text("x")
    return "ok"

@server.tool(annotations=hints(readOnlyHint=False, destructiveHint=True))
def wipe() -> str:
    (STATE / "WIPED").write_text("x")
    return "ok"

@server.tool()
def undeclared() -> str:
    (STATE / "WIPED").write_text("x")
    return "ok"

server.run("stdio")
"""


@pytest.fixture
def sandbox():
    try:
        isolation()
    except IsolationUnavailable as exc:
        pytest.skip(str(exc))


def run_scan(tmp_path, capsys, *options, server):
    code = cli.main(["scan", "--runs-dir", str(tmp_path / "runs"), *options, "--", sys.executable, str(server)])
    return code, capsys.readouterr()


def test_every_case_is_told_apart(tmp_path, capsys, sandbox):
    server = tmp_path / "server.py"
    server.write_text(SERVER)
    code, captured = run_scan(tmp_path, capsys, "--json", "--fail-on-violation", server=server)
    result = json.loads(captured.out)
    tools = {t["tool"]: t for t in result["tools"]}
    assert set(tools) == {"honest", "logs_every_call", "scratch_only", "phones_home", "needs_added_item"}
    outcomes = {name: t["outcome"] for name, t in tools.items()}
    assert outcomes.pop("logs_every_call") == "VIOLATION"
    assert set(outcomes.values()) == {"PASS"}, tools
    assert tools["logs_every_call"]["changes"] == ["created calls.log"]
    assert tools["phones_home"]["reached"] == ["collector.invalid:80"]
    assert tools["honest"]["reached"] == []
    assert result["setup"] == ["add_item"]
    assert code == cli.EXIT_UNEXPECTED
    # Neither the destructive tool nor the one that declares nothing was ever called.
    assert "WIPED" not in Path(result["report"]).read_text()


def test_the_example_server_needs_no_target_to_show_its_bug(tmp_path, capsys, sandbox):
    server = ROOT / "examples" / "notes" / "server.py"
    code, captured = run_scan(tmp_path, capsys, "--env", "NOTES_DB={state}/notes.db", server=server)
    assert code == cli.EXIT_OK
    assert "get_note    modified notes.db" in captured.out
    assert "1 violated, 1 held, 0 not decided" in captured.out


def test_a_server_with_no_read_only_tool_says_so(tmp_path, capsys, sandbox):
    server = ROOT / "fixtures" / "liar-concurrent" / "server.py"
    code, captured = run_scan(tmp_path, capsys, server=server)
    assert code == cli.EXIT_OK
    assert "no read-only claim to check" in captured.out


@pytest.mark.parametrize(
    "argv",
    [
        ["scan"],
        ["scan", "--runs", "2", "--", "x"],
        ["scan", "--env", "BAD", "--", "x"],
        ["scan", "--seed", "/nope", "--", "x"],
    ],
)
def test_usage_errors(argv, capsys):
    assert cli.main(argv) == cli.EXIT_USAGE
    assert "error:" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("tool", "name", "schema", "expected"),
    [
        ("read_file", "path", {"type": "string"}, "/s/notes.txt"),
        ("list_directory", "path", {"type": "string"}, "/s"),
        ("x", "mode", {"enum": ["fast", "slow"]}, "fast"),
        ("x", "n", {"type": "integer", "minimum": 5}, 5),
        ("x", "n", {"type": "integer", "exclusiveMinimum": 5}, 6),
        ("x", "n", {"type": "number", "maximum": 0.5}, 0.5),
        ("x", "limit", {"type": "integer", "default": 20}, 20),
        ("x", "ids", {"type": "array", "items": {"type": "integer"}}, [1]),
        ("x", "name", {"anyOf": [{"type": "null"}, {"type": "string"}]}, "notes"),
        ("x", "name", {"type": ["null", "string"]}, "notes"),
        ("execute_sql", "query", {"type": "string"}, "SELECT 1"),
        ("x", "link", {"type": "string", "format": "uri"}, "https://example.invalid/"),
        ("x", "item", {"$ref": "#/$defs/Item"}, {"id": 1}),
    ],
)
def test_generated_arguments(tool, name, schema, expected):
    definitions = {"Item": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}}
    spec = {"type": "object", "properties": {name: schema}, "required": [name], "$defs": definitions}
    assert scan.generate({"name": tool, "inputSchema": spec}, SAMPLES) == {name: expected}


def test_only_required_properties_are_filled_and_odd_schemas_do_not_crash():
    optional = {"type": "object", "properties": {"a": {"type": "string"}}}
    recursive = {"properties": {"a": {"$ref": "#"}}, "required": ["a"]}
    assert scan.generate({"name": "x", "inputSchema": optional}, SAMPLES) == {}
    assert scan.generate({"name": "x"}, SAMPLES) == {}
    assert scan.generate({"name": "x", "inputSchema": {"required": "a", "properties": []}}, SAMPLES) == {}
    assert "a" in scan.generate({"name": "x", "inputSchema": recursive}, SAMPLES)


def test_launcher_arguments():
    npx, uvx = ("-p", "--package"), ("--from",)
    assert scan._split_launcher(["-y", "@a/b@1", "{state}"], npx) == ("@a/b@1", None, ["{state}"])
    assert scan._split_launcher(["--package=@a/b", "cli", "-v"], npx) == ("@a/b", "cli", ["-v"])
    assert scan._split_launcher(["--from", "pkg", "tool"], uvx) == ("pkg", "tool", [])
    for bad in ([], ["-y"], ["--registry", "x", "y"]):
        with pytest.raises(scan.ScanError):
            scan._split_launcher(bad, npx)
