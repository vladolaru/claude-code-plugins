"""Scenario-driven regression suites for yoloing-safe."""

import json

from .conftest import assert_hook_allowed, assert_hook_asked, load_scenarios, run_hook, run_hook_input


class TestBlockedScenarios:
    def test_all_blocked(self):
        for scenario in load_scenarios("blocked.json"):
            result = run_hook(scenario["tool_name"], scenario["tool_input"])
            assert result.returncode == 2, (
                f"Expected block ({scenario['category']}): {scenario['tool_input']}"
            )


class TestAllowedScenarios:
    def test_all_allowed(self):
        for scenario in load_scenarios("allowed.json"):
            result = run_hook(scenario["tool_name"], scenario["tool_input"])
            assert_hook_allowed(result, f"Allowed scenario ({scenario['category']}): {scenario['tool_input']}")


class TestAskedScenarios:
    def test_all_asked(self):
        for index, scenario in enumerate(load_scenarios("asked.json")):
            result = run_hook_input(json.dumps(scenario))
            assert_hook_asked(result, f"Asked scenario {index} ({scenario['category']})")


class TestEvasionSuite:
    def test_all_evasions_caught(self):
        blocked_bash_inputs = [
            scenario["tool_input"] for scenario in load_scenarios("blocked.json")
            if scenario["tool_name"] == "Bash"
        ]
        for scenario in load_scenarios("evasion.json"):
            should = scenario.get("should", "block")
            assert should in {"block", "ask_or_block"}, f"Unknown 'should' value: {should}"
            tool_input = {"command": scenario["command"]}
            # The blocked corpus already checks the same envelope and exact status.
            if should == "block" and tool_input in blocked_bash_inputs:
                continue

            result = run_hook("Bash", tool_input)
            description = f"Evasion ({scenario['technique']}): {scenario['command']}"
            if should == "block":
                assert result.returncode == 2, f"{description}: expected block, got {result.returncode}"
            elif result.returncode != 2:
                assert_hook_asked(result, description)
