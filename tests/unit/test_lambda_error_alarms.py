import json
import runpy
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from src.lambda_error_alarms import LambdaErrorAlarms

REPO_ROOT = Path(__file__).resolve().parents[2]


def _synth_app(env, tmp_path, monkeypatch):
    """Synthesize the real app.py for `env` and return its templates by stack."""
    context = json.loads((REPO_ROOT / "cdk.json").read_text())["context"]
    app = cdk.App(context={**context, "env": env}, outdir=str(tmp_path))
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr(cdk, "App", lambda: app)
    runpy.run_path(str(REPO_ROOT / "app.py"))
    return {
        path.name: json.loads(path.read_text())
        for path in tmp_path.glob("*.template.json")
    }


@pytest.mark.parametrize("env", ["dev", "stage", "prod"])
def test_every_lambda_in_the_app_has_an_errors_alarm_that_notifies(
    env, tmp_path, monkeypatch
):
    templates = _synth_app(env, tmp_path, monkeypatch)
    assert any(name.endswith("-alarms.template.json") for name in templates)

    function_count = 0
    for name, template in templates.items():
        resources = template.get("Resources", {})
        functions = {
            logical_id
            for logical_id, resource in resources.items()
            if resource["Type"] == "AWS::Lambda::Function"
        }
        alarms = [
            resource["Properties"]
            for resource in resources.values()
            if resource["Type"] == "AWS::CloudWatch::Alarm"
            and resource["Properties"].get("Namespace") == "AWS/Lambda"
        ]
        alarmed = {
            dim["Value"]["Ref"]
            for alarm in alarms
            for dim in alarm["Dimensions"]
            if dim["Name"] == "FunctionName"
        }
        assert alarmed == functions, name
        for alarm in alarms:
            assert alarm["MetricName"] == "Errors", name
            assert alarm["AlarmActions"] and alarm["OKActions"], name
        function_count += len(functions)

    assert function_count >= 2


def test_alarms_use_configured_thresholds_and_unique_ids():
    stack = cdk.Stack(cdk.App(), "TestStack")
    for construct_id in ["Handler-1", "Handler_1"]:
        lambda_.Function(
            stack,
            construct_id,
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="index.handler",
            code=lambda_.Code.from_inline("def handler(event, context): pass"),
        )
    cdk.Aspects.of(stack).add(LambdaErrorAlarms(threshold=3, evaluation_periods=2))

    template = Template.from_stack(stack)
    template.resource_count_is("AWS::CloudWatch::Alarm", 2)
    template.all_resources_properties(
        "AWS::CloudWatch::Alarm", {"Threshold": 3, "EvaluationPeriods": 2}
    )
