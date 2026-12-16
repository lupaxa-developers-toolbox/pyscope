"""Discovery, simulation, and the command line."""

from __future__ import annotations

from pathlib import Path

import pytest

from lupaxa.pyscope.analyse import analyse_declarations
from lupaxa.pyscope.cli import main
from lupaxa.pyscope.discover import scan_source
from lupaxa.pyscope.errors import ReplayError
from lupaxa.pyscope.policies import quota
from lupaxa.pyscope.simulate import Simulator, compare, replay


def test_scan_does_not_need_the_function_to_exist() -> None:
    source = "@rate_limit(calls=10, period=60)\ndef process(records):\n    return records\n"
    found = scan_source(source, "sample.py")
    assert found[0].decorator == "rate_limit"
    assert found[0].parameters == (("calls", "10"), ("period", "60"))
    findings = analyse_declarations(found)
    assert findings == ()


def test_simulation_repeats_for_the_same_seed() -> None:
    policy = quota(max_calls=2, period=10)
    first = Simulator(policy, seed=7).run(invocations=20, distribution="poisson", rate=1)
    second = Simulator(policy, seed=7).run(invocations=20, distribution="poisson", rate=1)
    assert first.as_dict() == second.as_dict()
    compared = compare({"tight": policy, "open": quota(max_calls=100, period=10)}, invocations=20, seed=7)
    assert "winner" not in compared
    reports = compared["reports"]
    assert isinstance(reports, dict)
    tight = reports["tight"]
    opened = reports["open"]
    assert isinstance(tight, dict) and isinstance(opened, dict)
    assert isinstance(tight["rejected"], int) and isinstance(opened["rejected"], int)
    assert tight["rejected"] >= opened["rejected"]


def test_replay_refuses_a_missing_outcome() -> None:
    with pytest.raises(ReplayError):
        replay([{"at": 1}], quota(max_calls=1))


def test_cli_version_and_scan(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text("@quota(max_calls=1)\ndef once():\n    return 1\n", encoding="utf-8")
    assert main(["version"]) == 0
    assert main(["scan", str(sample)]) == 0
    assert main(["analyse", str(sample)]) == 0
