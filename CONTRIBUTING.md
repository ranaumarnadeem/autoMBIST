# Contributing to autoMBIST

The developer documentation is on the docs site:

- [Development](https://ranaumarnadeem.github.io/autoMBIST/development.html):
  repository layout, the Nix dev shell, running the tests as CI does, golden
  records, CI workflows and releases.
- [Extending autoMBIST](https://ranaumarnadeem.github.io/autoMBIST/extending.html):
  adding a march algorithm, a fault primitive, a template change or a CLI
  command, and what each must update.
- [Architecture](https://ranaumarnadeem.github.io/autoMBIST/architecture.html)
  and [Known issues](https://ranaumarnadeem.github.io/autoMBIST/known-issues.html).

The source of those pages is `docs/source/`.

## Setup

On Linux, WSL or Apple Silicon macOS, from a clone:

```bash
nix develop
```

The dev shell pins the toolchain CI uses and runs `autombist` from `src/`.
On Windows, work inside WSL; the simulators and cocotb do not run under a
Windows Python.

To match CI before opening a pull request:

```bash
AUTOMBIST_GOLDEN_STRICT=1 pytest tests/software tests/integration \
    --cov=autombist --cov-report=term-missing --cov-fail-under=90
```

## Pull requests

- Open an issue, or comment on an existing one, before substantial work.
- Keep one logical change per pull request; keep unrelated formatting and
  refactoring out of functional changes.
- Add tests in the right tier: `tests/software` for pure Python,
  `tests/integration` (with a cocotb module in `tests/hardware` if needed)
  for anything that simulates.
- A new CLI command or option needs its section or row in
  `docs/source/cli-reference.md` (`test` and `algo` in `algo-shell-guide.md`),
  and the Tcl shell's counterpart takes the same option as a `-flag`;
  `tests/software/test_cli_reference.py` fails until both are there.
- A change to the generated RTL must keep existing golden files byte-identical
  unless the change is intended; regenerate and restore
  `tests/golden/tool_versions.yml` as the Development page describes.
- Record user-visible changes under `[Unreleased]` in `CHANGELOG.md`.
- `grade-controller` drives the separate
  [FaultFlow](https://github.com/ranaumarnadeem/faultflow) project. Changes
  FaultFlow needs go to that repository as their own pull request.
