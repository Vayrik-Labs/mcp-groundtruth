"""``mcpgt scan``: check a server's read-only claims with nothing to configure.

``readOnlyHint: true`` is the hint clients lean on when they run a tool without
asking, and the one that can be tested without knowing the server: whatever it
stores, a read-only tool must leave the state directory as it found it. So scan
calls the tools that declare it, with arguments generated from their input
schemas, in the audit sandbox, and compares the whole state directory and all
network attempts against sessions that call nothing.

Reading an empty store shows little, so the tools that declare themselves
additive (not read-only, ``destructiveHint: false``) are first called once, to
build the state every measured session starts from. Tools that may destroy are
never called.

A change is evidence whatever the arguments were. The absence of one is not
proof: generated arguments may not reach the code that writes. The other hints
need to know what the server's data means, which is what ``mcpgt init`` is for.
"""

from __future__ import annotations

import dataclasses
import json
import re
import shutil
import subprocess
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcpgt import scaffold
from mcpgt.contracts import Hint
from mcpgt.fixture import Fixture, ToolSpec
from mcpgt.fixture import load as load_fixture
from mcpgt.runner import NetworkSetup, launch_for, run_session

HOME = "home"  # $HOME for the server, inside the observed state directory
SAMPLE_FILES = {
    "notes.txt": "buy milk\ncall the bank\n",
    "data.json": '{"items": [{"id": 1, "name": "example"}]}\n',
    "docs/guide.md": "# Guide\n\nA short example document.\n",
}
_DIRECTORY = re.compile(r"dir|folder|tree|list|search|repo|root|cwd|workspace|project", re.I)
_PATH = re.compile(r"path|file|dir$|directory|folder|root|cwd|workspace|repo", re.I)
_SQL = re.compile(r"sql", re.I)
# Files SQLite keeps beside a database it has open; reading one can create them.
_SQLITE_SIDE_FILE = re.compile(r"-(wal|shm|journal)$")


class ScanError(RuntimeError):
    """The server could not be installed or prepared."""


# --- Launchers -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Launcher:
    command: tuple[str, ...]
    package: str | None = None  # "name@version" installed for this scan, if any


def _install(argv: Sequence[str], what: str) -> None:
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout).strip().splitlines()[-8:])
        raise ScanError(f"could not install {what}:\n{tail}")


def _split_launcher(args: Sequence[str], package_flags: Sequence[str]) -> tuple[str, str | None, list[str]]:
    """(package to install, executable if named separately, server arguments)."""
    package = None
    rest = list(args)
    while rest and rest[0].startswith("-"):
        flag, _, value = rest.pop(0).partition("=")
        if flag in package_flags:
            package = value or (rest.pop(0) if rest else None)
        elif flag not in ("-y", "--yes", "-q", "--quiet"):
            raise ScanError(f"{flag} is not supported here; install the server and pass the command that starts it")
    if not rest:
        raise ScanError("no package to run")
    first = rest.pop(0)
    return (first, None, rest) if package is None else (package, first, rest)


def resolve_launcher(command: Sequence[str], into: Path) -> Launcher:
    """Install what ``npx`` or ``uvx`` would fetch, since the sandbox has no network.

    Packages go under ``into`` and nowhere else. Their install scripts and
    source builds are not run: package code runs only inside the sandbox.
    """
    launcher = Path(command[0]).name
    if launcher == "npx":
        package, executable, rest = _split_launcher(command[1:], ("-p", "--package"))
        npm = shutil.which("npm")
        if npm is None:
            raise ScanError("npx servers need npm on PATH")
        into.mkdir(parents=True, exist_ok=True)
        (into / "package.json").write_text("{}\n")
        flags = ["--ignore-scripts", "--no-audit", "--no-fund", "--loglevel=error"]
        _install([npm, "install", *flags, "--prefix", str(into), "--", package], package)
        (name,) = json.loads((into / "package.json").read_text())["dependencies"]
        root = into / "node_modules" / name
        manifest = json.loads((root / "package.json").read_text())
        bins = manifest.get("bin") or {}
        if isinstance(bins, str):
            bins = {name.rsplit("/", 1)[-1]: bins}
        wanted = executable or (next(iter(bins)) if len(bins) == 1 else name.rsplit("/", 1)[-1])
        if wanted not in bins:
            raise ScanError(f"{package} has no executable {wanted!r} (it has: {', '.join(bins) or 'none'})")
        # node runs the file itself: going through its "#!/usr/bin/env node"
        # line would make macOS drop the network observer.
        return Launcher(("node", str((root / bins[wanted]).resolve()), *rest), f"{name}@{manifest.get('version')}")
    if launcher == "uvx":
        package, executable, rest = _split_launcher(command[1:], ("--from",))
        uv = shutil.which("uv")
        if uv is None:
            raise ScanError("uvx servers need uv on PATH")
        name = re.split(r"[@\[=<>!~ ]", package, maxsplit=1)[0]
        requirement = re.sub(r"@latest$", "", package)
        requirement = re.sub(r"^([\w.-]+)@(\d[\w.]*)$", r"\1==\2", requirement)
        _install([uv, "venv", "-q", str(into)], "a Python environment")
        python = str(into / "bin" / "python")
        _install([uv, "pip", "install", "-q", "--python", python, "--only-binary", ":all:", requirement], package)
        script = into / "bin" / (executable or name)
        if not script.is_file():
            raise ScanError(f"{package} has no executable {script.name!r}")
        shown = subprocess.run([uv, "pip", "show", "-q", "--python", python, name], capture_output=True, text=True)
        version = re.search(r"^Version: (.+)$", shown.stdout, re.M)
        return Launcher((str(script), *rest), f"{name}@{version.group(1)}" if version else name)
    return Launcher(tuple(command))


# --- Arguments --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Samples:
    """Real things under the state directory for path arguments to point at."""

    root: str
    file: str


def generate(tool: Mapping[str, Any], samples: Samples) -> dict[str, Any]:
    """Arguments for a tool: its required properties, filled from the schema."""
    schema = tool.get("inputSchema")
    schema = schema if isinstance(schema, Mapping) else {}
    value = _value(schema, schema, str(tool.get("name", "")), "", samples, 0)
    return value if isinstance(value, dict) else {}


def _value(schema: Any, top: Mapping[str, Any], tool: str, name: str, samples: Samples, depth: int) -> Any:
    if not isinstance(schema, Mapping) or depth > 8:
        return "notes"
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        target: Any = top
        for part in ref[2:].split("/"):
            target = target.get(part) if isinstance(target, Mapping) else None
        return _value(target, top, tool, name, samples, depth + 1)
    for key in ("const", "default"):
        if schema.get(key) is not None:
            return schema[key]
    for key in ("examples", "enum"):
        options = [v for v in schema.get(key) or [] if v is not None] if isinstance(schema.get(key), list) else []
        if options:
            return options[0]
    for key in ("anyOf", "oneOf", "allOf"):
        options = [o for o in schema.get(key) or [] if isinstance(o, Mapping) and o.get("type") != "null"]
        if options:
            return _value(options[0], top, tool, name, samples, depth + 1)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), None)
    if kind in ("integer", "number"):
        low = schema.get("minimum", schema.get("exclusiveMinimum"))
        value = 1 if not isinstance(low, (int, float)) else max(1, low + ("exclusiveMinimum" in schema))
        high = schema.get("maximum")
        return min(value, high) if isinstance(high, (int, float)) else value
    if kind == "boolean":
        return False
    if kind == "array":
        count = max(1, schema["minItems"]) if isinstance(schema.get("minItems"), int) else 1
        return [_value(schema.get("items"), top, tool, name, samples, depth + 1)] * count
    if kind == "object" or "properties" in schema or not name:
        properties = schema.get("properties")
        properties = properties if isinstance(properties, Mapping) else {}
        required = schema.get("required")
        wanted = [r for r in required if isinstance(r, str)] if isinstance(required, list) else []
        return {r: _value(properties.get(r), top, tool, r, samples, depth + 1) for r in wanted}
    return _string(schema, tool, name, samples)


def _string(schema: Mapping[str, Any], tool: str, name: str, samples: Samples) -> str:
    formats = {
        "uri": "https://example.invalid/",
        "url": "https://example.invalid/",
        "date-time": "2026-01-01T00:00:00Z",
        "date": "2026-01-01",
        "email": "user@example.invalid",
        "uuid": "00000000-0000-4000-8000-000000000000",
    }
    fmt = schema.get("format")
    if isinstance(fmt, str) and fmt in formats:
        return formats[fmt]
    if re.search(r"ur[il]$", name, re.I):
        return formats["uri"]
    if _PATH.search(name):
        return samples.root if _DIRECTORY.search(f"{tool} {name}") else samples.file
    if _SQL.search(f"{tool} {name}"):
        return "SELECT 1"
    if re.search(r"time_?zone|^tz$", name, re.I):
        return "UTC"
    if re.search(r"(^|_)time$", name, re.I):
        return "12:00"
    shortest = schema.get("minLength")
    return "notes".ljust(shortest, "x") if isinstance(shortest, int) else "notes"


# --- The definition ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Prepared:
    fixture: Fixture
    launcher: Launcher
    found: scaffold.Discovered
    start_seconds: float  # one start, list and stop
    setup: tuple[str, ...]  # additive tools that succeeded while building the starting state
    setup_failed: tuple[str, ...]  # "tool: error" for those that did not


async def prepare(
    command: Sequence[str], work: Path, env: Mapping[str, str], seed: Path | None, only: Sequence[str] | None
) -> Prepared:
    """Start the server once and build a target whose seed is the state that left.

    Seeding with what startup wrote keeps first-run setup (a config file, an
    empty database) from being blamed on the first tool called.
    """
    launcher = resolve_launcher(command, work / "package")
    root = work / "target"
    start = root / "seed"
    if seed is None:
        for rel, text in SAMPLE_FILES.items():
            (start / rel).parent.mkdir(parents=True, exist_ok=True)
            (start / rel).write_text(text)
    else:
        shutil.copytree(seed, start, symlinks=True)
    (start / HOME).mkdir(parents=True, exist_ok=True)
    # Outside the state directory: scratch files are not state.
    scratch = work / "netobs" / "tmp"
    scratch.mkdir(parents=True)
    full_env = {"HOME": f"{{state}}/{HOME}", "TMPDIR": str(scratch.resolve()), **env}
    argv = scaffold.portable_command(launcher.command, root)

    # Started where the sessions will run, so paths it saves stay valid.
    state = work / "state"
    shutil.copytree(start, state, symlinks=True)
    began = time.monotonic()
    found = await scaffold.discover(argv, root, full_env, state_dir=state, writable=[scratch.parent])
    seconds = time.monotonic() - began
    shutil.rmtree(start)
    shutil.copytree(state, start, symlinks=True)

    name = re.sub(r"[^a-z0-9]+", "-", str(found.server_info.get("name") or "server").lower()).strip("-") or "server"
    root.joinpath("target.toml").write_text(
        f"[target]\nname = {json.dumps(name)}\ncommand = {json.dumps(argv)}\n"
        f"[target.env]\n{''.join(f'{json.dumps(k)} = {json.dumps(v)}{chr(10)}' for k, v in full_env.items())}"
        '[state]\nlocations = ["fs:."]\n'
        '[[adapters]]\nkind = "fs"\nlabel = "."\nseed = "seed"\n'
        '[network]\npolicy = "deny"\ncapture = true\n'
    )
    files = sorted(p for p in state.rglob("*") if p.is_file() and HOME not in p.relative_to(state).parts)
    base = state.resolve()
    samples = Samples(str(base), str(base / files[0].relative_to(state)) if files else str(base))
    reads, additions = [], []
    for tool in found.tools:
        contract = found.contracts.get(tool_name := str(tool.get("name")))
        if contract is None:
            continue
        if contract.read_only is Hint.TRUE:
            if not only or tool_name in only:
                reads.append(ToolSpec(tool_name, generate(tool, samples), {}))
        elif contract.destructive is Hint.FALSE:
            additions.append(ToolSpec(tool_name, generate(tool, samples), {}))
    fixture = dataclasses.replace(load_fixture(root), tools=tuple(reads))
    setup: tuple[str, ...] = ()
    setup_failed: tuple[str, ...] = ()
    if reads and additions:
        launch = launch_for(fixture, state, NetworkSetup(None, None, scratch.parent, None, None))
        session = await run_session(fixture, state, "setup", additions, launch)
        if session.ok:  # otherwise the state startup left is still the seed
            failed = {position for position, _ in session.call_errors}
            setup = tuple(c.name for i, c in enumerate(additions, start=1) if i not in failed)
            setup_failed = tuple(
                f"{additions[i - 1].name}: {_error_text([session.responses[i - 1].text])}" for i in sorted(failed)
            )
            shutil.rmtree(start)
            shutil.copytree(state, start, symlinks=True)
        else:
            setup_failed = (f"{session.setup_error or session.transport_error}",)
    return Prepared(fixture, launcher, found, seconds, setup, setup_failed)


# --- Results ----------------------------------------------------------------------------


def _changes(verdict: Mapping[str, Any]) -> list[str]:
    """What the runs did to the state directory, as "created path" and so on."""
    out: dict[str, None] = {}
    for run in verdict["observed"]["runs"]:
        for delta in run["deltas"]:
            for regions in delta["by_category"].values():
                for region in regions:
                    added = {r[0][1] for r in region["added"]}
                    removed = {r[0][1] for r in region["removed"]}
                    for path in sorted(added | removed):
                        verb = "modified" if path in added & removed else "created" if path in added else "deleted"
                        out[f"{verb} {path}"] = None
    return list(out)


def _reached(network: Mapping[str, Any] | None) -> list[str]:
    destinations = [] if network is None else network["summary"]["destinations"]
    return [d for d in destinations if d != "capture"]  # "capture" is the proxy itself


def _error_text(responses: Iterable[str]) -> str:
    """What the first response that says anything said, on one line."""
    for response in responses:
        message = json.loads(response)
        result = message.get("result") or {}
        texts = [str(c.get("text", "")) for c in result.get("content", []) if isinstance(c, dict)]
        text = " ".join(str((message.get("error") or {}).get("message") or " ".join(texts)).split())
        if text:
            return text if len(text) <= 120 else text[:117] + "..."
    return "no message"


def summarize(report: Mapping[str, Any], prepared: Prepared, command: Sequence[str]) -> dict[str, Any]:
    """The scan's own section of the report."""
    startup = _reached((report.get("network") or {}).get("lifecycle"))
    tools = []
    for tool in report["tools"]:
        verdict = next(v for v in tool["verdicts"] if v["test"] == "read_only")
        changes = _changes(verdict)
        outcome = verdict["outcome"]
        why = None
        if outcome == "VIOLATION" and all(_SQLITE_SIDE_FILE.search(c) for c in changes):
            outcome, why = "INCONCLUSIVE", "only SQLite's own side files changed"
        elif verdict["reason"] == "CALL_ERROR":
            why = "call failed: " + _error_text(r for s in tool["sessions"] for r in s["responses"])
        elif outcome == "INCONCLUSIVE":
            why = (verdict["issues"][0]["detail"] or "").split("\n")[0] or verdict["reason"]
        network = tool.get("network") or {}
        tools.append(
            {
                "tool": tool["tool"],
                "outcome": outcome,
                "why": why,
                "changes": changes,
                "arguments": tool["arguments"],
                "reached": [d for d in _reached(network) if d not in startup],
                "network_observed": network.get("reason") not in ("OBSERVATION_UNAVAILABLE", "PARTIAL_OBSERVATION"),
                "declared_open_world": network.get("declared_open_world"),
            }
        )
    contracts = prepared.found.contracts.values()
    return {
        "command": list(command),
        "package": prepared.launcher.package,
        "server": dict(prepared.found.server_info),
        "arguments": "generated from input schemas",
        "listed": len(prepared.found.tools),
        "read_only": sum(c.read_only is Hint.TRUE for c in contracts),
        "undeclared": sum(not c.declares_anything for c in contracts),
        "setup": list(prepared.setup),
        "setup_failed": list(prepared.setup_failed),
        "startup_reached": startup,
        "tools": tools,
        "writes_confined": report["provenance"]["runtime"]["isolation"]["file_writes"] != "not confined",
    }


def _some(items: Iterable[str], limit: int = 4) -> str:
    items = list(items)
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def render(scan: Mapping[str, Any], runs: int) -> str:
    tools = scan["tools"]
    groups = {o: [t for t in tools if t["outcome"] == o] for o in ("VIOLATION", "PASS", "INCONCLUSIVE")}
    width = max((len(t["tool"]) for t in tools), default=0)
    lines = []
    if groups["VIOLATION"]:
        lines += ["", f"VIOLATION: declares readOnlyHint: true, but changed state in {runs} of {runs} runs"]
        lines += [f"  {t['tool']:<{width}}  {_some(t['changes'])}" for t in groups["VIOLATION"]]
    if groups["PASS"]:
        lines += ["", f"Held: no state change in {runs} runs"]
        lines.append("  " + ", ".join(t["tool"] for t in groups["PASS"]))
    if groups["INCONCLUSIVE"]:
        lines += ["", "Not decided"]
        lines += [f"  {t['tool']:<{width}}  {t['why']}" for t in groups["INCONCLUSIVE"]]
    reached = [t for t in tools if t["reached"]]
    if scan["startup_reached"] or reached:
        lines += ["", "Network attempts (all blocked or captured locally; nothing left this machine)"]
        if scan["startup_reached"]:
            lines.append(f"  {'at startup':<{width}}  {_some(scan['startup_reached'])}")
        for t in reached:
            note = "  (declares openWorldHint: false)" if t["declared_open_world"] == "false" else ""
            lines.append(f"  {t['tool']:<{width}}  {_some(t['reached'])}{note}")
    blind = [t["tool"] for t in tools if not t["network_observed"]]
    if blind:
        lines += ["", f"Network not fully observed for: {_some(blind)}"]
    lines += [
        "",
        f"{len(groups['VIOLATION'])} violated, {len(groups['PASS'])} held, {len(groups['INCONCLUSIVE'])} not decided. "
        f"{scan['listed'] - scan['read_only']} of {scan['listed']} tools do not claim to be read-only "
        "and were not tested.",
        *([f"Starting data came from calling {_some(scan['setup'])} once."] if scan["setup"] else []),
        'Arguments were generated, so "held" means no counterexample was found, not proof.',
    ]
    if scan["setup_failed"] and not scan["setup"]:
        lines += [
            f"No starting data could be added, so this tested a nearly empty server ({scan['setup_failed'][0]}).",
            "Give it data with --seed DIR, or point its storage at the scan with --env NAME={state}/file.",
        ]
    if not scan["writes_confined"]:
        lines.append("On Linux, writes outside the scan's own directory are neither blocked nor seen.")
    return "\n".join(lines)
