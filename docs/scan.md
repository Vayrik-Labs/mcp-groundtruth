# Scan: check any server in one line

*Since 0.7.0.* `mcpgt scan` starts an MCP server in a sandbox and checks the
claim that matters most to a client: tools that declare `readOnlyHint: true`
must not change anything. There is nothing to configure.

```bash
uvx --from mcp-groundtruth mcpgt scan -- npx -y @modelcontextprotocol/server-filesystem {state}
uvx --from mcp-groundtruth mcpgt scan -- uvx mcp-server-time
uvx --from mcp-groundtruth mcpgt scan -- node dist/index.js
uvx --from mcp-groundtruth mcpgt scan -- python server.py
```

On this repository's [example server](../examples/notes), which counts views
in a tool that claims to be read-only:

```bash
uv run mcpgt scan --env 'NOTES_DB={state}/notes.db' -- .venv/bin/python examples/notes/server.py
```

```text
VIOLATION: declares readOnlyHint: true, but changed state in 3 of 3 runs
  get_note    modified notes.db

Held: no state change in 3 runs
  list_notes

1 violated, 1 held, 0 not decided. 3 of 5 tools do not claim to be read-only and were not tested.
Starting data came from calling add_note once.
Arguments were generated, so "held" means no counterexample was found, not proof.
```

## What it does

1. **Installs the server, if you used `npx` or `uvx`.** The sandbox has no
   network, so the package is fetched first, into a temporary directory.
   Install scripts and source builds are not run: the package's code runs
   only inside the sandbox. A package that needs them fails to start;
   install it yourself and pass the command that starts it.
2. **Starts it once and lists its tools.** Whatever startup writes becomes
   part of the starting state, so first-run setup isn't blamed on a tool.
3. **Adds some data.** Reading an empty store shows little. Tools that
   declare themselves additive (`readOnlyHint` not true, `destructiveHint:
   false`) are called once. Tools that may destroy, or that declare nothing,
   are never called.
4. **Calls each read-only tool** from a fresh copy of that state, in a fresh
   process, at least 3 times, with arguments generated from its input schema.
   It compares the whole state directory with sessions that called nothing.
5. **Records every network attempt**, at startup and per tool. Nothing leaves
   the machine: attempts are blocked, or answered by a local endpoint that
   forwards nothing. See [network.md](network.md).

The server's home directory is inside the observed state, so a config file or
log written to `~` is seen. Its temporary directory is not: scratch files
aren't state.

## Reading the result

| Result | Means |
|---|---|
| VIOLATION | The tool declares `readOnlyHint: true`, and state changed in every run. The changed files are named. |
| Held | No change in any run, with these arguments. Not proof: other arguments may reach code that writes. |
| Not decided | The call failed (often because a generated argument made no sense to the tool), runs disagreed, or only SQLite's own side files changed. |

A VIOLATION is a measurement to look at, not a judgment of the server. A tool
that only appends to its own call log is reported too, because its hint says
it changes nothing; whether that matters is for you to decide. If the server
is someone else's, tell its maintainers before you publish anything.

Network attempts are listed, not judged. A tool that declares `openWorldHint:
false` and still tried to reach something is marked.

## Options

| Option | Use |
|---|---|
| `--seed DIR` | Start from a copy of this directory instead of a few sample files. The best way to get more tools past "call failed". |
| `--env KEY=VALUE` | Environment for the server; `{state}` is the observed directory. Use it to point storage there: `--env MEMORY_FILE_PATH={state}/memory.jsonl`. The server gets a minimal environment otherwise, without your API keys. |
| `--tool NAME` | Only this tool. Repeatable. |
| `--runs N` | Runs per tool; at least 3. |
| `--json` | The result as JSON. |
| `--fail-on-violation` | Exit 1 on a VIOLATION, for CI. |

`{state}` also works in the server command, for servers that take a directory:

```bash
mcpgt scan -- npx -y @modelcontextprotocol/server-filesystem {state}
```

In CI, one step is enough (on Linux, see [the note on user
namespaces](your-server.md#7-gate-releases-in-ci)):

```yaml
- run: uvx --from mcp-groundtruth mcpgt scan --fail-on-violation -- node dist/index.js
```

## Limits

- **Only `readOnlyHint: true` is tested.** Whether a change is destructive, or
  a repeat harmless, depends on what the data means. For those, and for
  arguments that do real work, write a target: [your-server.md](your-server.md).
- **State in memory or in a remote service is not seen.** See
  [probes.md](probes.md).
- **Writes outside the observed directory** are blocked on macOS, so a tool
  that ignores the failure looks clean. On Linux they are neither blocked nor
  seen; use a container for code you don't trust.
- **The server can read your files** as any program you run can. It cannot
  send them anywhere.
- stdio servers only.
