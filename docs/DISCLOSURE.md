# Disclosure policy

This policy covers results from auditing third-party MCP servers with
mcp-groundtruth, including the MCP tool-annotation study. It applies to every
server we audit, whether the result is a violation, a clean result or
something in between.

## What counts as a finding

A finding is a `VIOLATION` verdict on an explicit, falsifiable declaration
(`readOnlyHint: true`, `destructiveHint: false` or `idempotentHint: true`)
that:

1. was reproduced in at least 3 independent runs (the harness rule; for the
   concurrent test, a single diverging attempt);
2. was reproduced again from a clean checkout of the pinned commit; and
3. was reviewed by a person for false positives, as was done for the memory
   and filesystem servers (`results/*/REVIEW.md`).

An unreviewed `VIOLATION` in an audit report is a measurement, not a finding.
We do not report it to anyone until it has passed review.

Severity:

- **Under-declaration** (a hint that promises more safety than the tool
  gives, such as a write from a tool declared read-only): normal severity.
- **Over-declaration** (a hint that undersells, such as `idempotentHint:
  false` on a tool that behaves idempotently): low severity.
- **Absent hints** (`NO_DECLARATION`) are not findings. They are counted
  separately and never included in violation rates.

## Private first

Every finding goes to the maintainers privately before anything is
published:

1. a private GitHub security advisory on the server's repository, if the
   repository accepts them;
2. otherwise, email to the maintainer address in the repository (security
   policy, package metadata or commit history).

The report includes the pinned commit, the target definition, the audit
report, the exact commands to reproduce it, and what was and was not tested.
We log the date each report is sent. The disclosure window starts on that
date.

## Disclosure window

The standard window is **90 days from the date the report is sent, or until
the maintainer ships a fix, whichever comes first.** Maintainers may ask for
more time; we will agree to reasonable requests while a fix is in progress.

## What we publish

| Result | Published how |
|---|---|
| Finding, fix shipped | Server named, with the fixed version or commit. |
| Finding, no fix when the window closes | Anonymized aggregate counts only. The server is not named. |
| Over-declaration (low severity) | May be named once the maintainer has been notified. |
| Clean result (every tested claim held) | Server may be named. |
| Not audited, or excluded from the study | Listed with the exclusion reason, to show selection bias. |

We do not describe any server as "insecure". A result says only which
explicit annotation claims held or failed for the tested tools, arguments
and seeded state, at one pinned commit, under the conditions stated.

## What every published result states

- the repository and the full 40-character commit SHA that was audited;
- the runtime and platform it ran on (for example Node 24, macOS, or a Linux
  container) and how it was isolated;
- which tools and argument sets were tested, and which listed tools were not;
- which state was observed (SQLite, files, JSON) and which was not, with the
  target's modelling choices (masks, classification) as recorded in the
  report;
- that `openWorldHint` is reported but not tested, and that results say
  nothing about other versions, other arguments or other states.

## Reproducibility

Every published row must be reproducible from the repository with pinned
commands:

```bash
uv run mcpgt prepare <target>        # fetch and build the pinned commit
uv run mcpgt verify-reset <target>   # prove the seeded state resets exactly
uv run mcpgt run <target> --audit    # sandboxed audit, full evidence report
```

The target definition (`targets/<name>/target.toml`) pins the commit, the
build commands, the seed and the arguments. The saved report records the
harness commit and the content digests of both.

## Contact

Maintainers who want to discuss a result, correct it, or ask for it to be
withheld while a fix ships can reply to the advisory or email that delivered
it, or open a private security advisory on this repository.
