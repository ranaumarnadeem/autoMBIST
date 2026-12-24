# Security Policy

autoMBIST is a command-line tool. It reads your YAML and Verilog files, writes
SystemVerilog, and runs Yosys, simulators and physical-design tools on them. It is
not a network service and handles no credentials. The main risks are its pinned
dependencies (the Nix flake) and running it on files you don't trust.

## Supported versions

The latest release and the `main` branch get security fixes. Older releases do not.

## Reporting a vulnerability

Please report suspected vulnerabilities **privately**, not via a public issue:

- Preferred: open a [GitHub private security advisory](https://github.com/ranaumarnadeem/autoMBIST/security/advisories/new).
- Or email **ranaumarnadeem.work@gmail.com** with a description, affected version,
  and reproduction steps.

You can expect an acknowledgement within a few days. Once a fix is available, a
patched release will be published.
