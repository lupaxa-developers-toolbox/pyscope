"""Command-line interface. ``run`` returns the child process status."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from lupaxa.pyscope.analyse import analyse_declarations
from lupaxa.pyscope.discover import scan_source, scan_tree
from lupaxa.pyscope.errors import ConfigurationError, PyScopeError, ReplayError
from lupaxa.pyscope.policies import quota
from lupaxa.pyscope.simulate import Simulator, replay
from lupaxa.pyscope.version import get_version


def main(argv: list[str] | None = None) -> int:
    """Run the CLI. Exit ``5`` is not used: ``run`` returns the program's status."""
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else 2
    if args.version and not args.command:
        _emit(get_version())
        return 0
    if not args.command:
        parser.print_help()
        return 2
    try:
        return int(args.handler(args))
    except ConfigurationError as exc:
        _emit(str(exc))
        return 3
    except ReplayError as exc:
        _emit(str(exc))
        return 6
    except PyScopeError as exc:
        _emit(str(exc))
        return 4
    except OSError as exc:
        _emit(str(exc))
        return 6


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pyscope")
    parser.add_argument("--version", action="store_true")
    sub = parser.add_subparsers(dest="command")
    scan = sub.add_parser("scan")
    scan.add_argument("path")
    scan.set_defaults(handler=_scan)
    validate = sub.add_parser("validate")
    validate.add_argument("path")
    validate.set_defaults(handler=_validate)
    analyse = sub.add_parser("analyse")
    analyse.add_argument("path")
    analyse.set_defaults(handler=_analyse)
    simulate = sub.add_parser("simulate")
    simulate.add_argument("path", nargs="?")
    simulate.add_argument("--calls", type=int, default=10)
    simulate.add_argument("--seed", type=int, default=1)
    simulate.add_argument("--distribution", default="fixed")
    simulate.add_argument("--rate", type=float, default=1.0)
    simulate.set_defaults(handler=_simulate)
    replay_parser = sub.add_parser("replay")
    replay_parser.add_argument("path")
    replay_parser.set_defaults(handler=_replay)
    manifest = sub.add_parser("manifest")
    manifest.add_argument("path")
    manifest.add_argument("--output")
    manifest.set_defaults(handler=_manifest)
    docs = sub.add_parser("docs")
    docs.add_argument("path")
    docs.add_argument("--format", default="markdown")
    docs.set_defaults(handler=_docs)
    run = sub.add_parser("run")
    run.add_argument("command", nargs=argparse.REMAINDER)
    run.add_argument("--profile", default="")
    run.set_defaults(handler=_run)
    version = sub.add_parser("version")
    version.set_defaults(handler=_version)
    return parser


def _version(_args: argparse.Namespace) -> int:
    _emit(get_version())
    return 0


def _scan(args: argparse.Namespace) -> int:
    declarations = _declarations(args.path)
    _emit(json.dumps([declaration.__dict__ for declaration in declarations], indent=2))
    return 0


def _validate(args: argparse.Namespace) -> int:
    path = Path(args.path)
    from lupaxa.pyscope.config import load_file, validate_config

    warnings = validate_config(load_file(path))
    for warning in warnings:
        _emit(warning)
    return 0


def _analyse(args: argparse.Namespace) -> int:
    findings = analyse_declarations(_declarations(args.path))
    _emit(json.dumps([finding.__dict__ for finding in findings], indent=2))
    errors = [finding for finding in findings if finding.severity == "error"]
    return 4 if errors else 0


def _simulate(args: argparse.Namespace) -> int:
    if args.path:
        from lupaxa.pyscope.config import load_file, policy_from_config

        policy = policy_from_config(load_file(Path(args.path)))
    else:
        policy = quota(max_calls=args.calls)
    report = Simulator(policy, seed=args.seed).run(invocations=args.calls, distribution=args.distribution, rate=args.rate)
    _emit(json.dumps(report.as_dict(), indent=2))
    return 0


def _replay(args: argparse.Namespace) -> int:
    events = [json.loads(line) for line in Path(args.path).read_text(encoding="utf-8").splitlines() if line.strip()]
    report = replay(events, quota(max_calls=max(len(events), 1)))
    _emit(json.dumps(report.as_dict(), indent=2))
    return 0


def _manifest(args: argparse.Namespace) -> int:
    payload = {"format": 1, "version": get_version(), "declarations": [item.__dict__ for item in _declarations(args.path)]}
    text = json.dumps(payload, indent=2)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        _emit(text)
    return 0


def _docs(args: argparse.Namespace) -> int:
    if args.format not in {"markdown", "text", "json"}:
        raise ConfigurationError(f"Unsupported documentation format {args.format!r}.")
    declarations = _declarations(args.path)
    if args.format == "json":
        _emit(json.dumps([item.__dict__ for item in declarations], indent=2))
        return 0
    lines = ["# Execution Policies", ""]
    for declaration in declarations:
        lines.append(f"- `{declaration.qualname}` {declaration.decorator} at line {declaration.line}")
    _emit("\n".join(lines))
    return 0


def _run(args: argparse.Namespace) -> int:
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise ConfigurationError("run needs a command after --.")
    env = dict(**_environ())
    if args.profile:
        env["PYSCOPE_PROFILE"] = args.profile
    completed = subprocess.run(command, check=False, env=env)
    return int(completed.returncode)


def _declarations(path: str) -> tuple[Any, ...]:
    target = Path(path)
    if target.is_dir():
        return scan_tree(target)
    return scan_source(target.read_text(encoding="utf-8"), str(target))


def _environ() -> dict[str, str]:
    import os

    return dict(os.environ)


def _emit(message: str) -> None:
    sys.stdout.write(message + "\n")
