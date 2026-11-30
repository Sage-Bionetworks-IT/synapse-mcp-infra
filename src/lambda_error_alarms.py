from typing import Optional

import aws_cdk as cdk
import jsii
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_sns as sns
from constructs import IConstruct


@jsii.implements(cdk.IAspect)
class LambdaErrorAlarms:
    """
    Aspect that adds an `AWS/Lambda` `Errors` alarm, keyed on `FunctionName`,
    for every `AWS::Lambda::Function` it visits, including the ones CDK
    generates for custom resources. Each alarm lives in its function's stack.
    Each alarm sits next to its function, so its construct id cannot collide.
    Alarm and OK transitions notify `alarm_topic` when given.

    The alarm fires when the function reports at least `threshold` errors in
    each of `evaluation_periods` consecutive 5-minute periods. Raise these for
    frequently invoked functions where only a pattern of failures matters.

    Apply it to the app so it runs at synth, after every stack is built.

    Vanta's "Serverless function error rate monitored (AWS)" test only counts
    alarms with a plain `MetricName` and a `FunctionName` dimension, so the
    metric has no label (a label makes CDK emit metric math instead).
    """

    def __init__(
        self,
        alarm_topic: Optional[sns.ITopic] = None,
        threshold: int = 1,
        evaluation_periods: int = 1,
    ) -> None:
        self.alarm_topic = alarm_topic
        self.threshold = threshold
        self.evaluation_periods = evaluation_periods

    def visit(self, node: IConstruct) -> None:
        if not (
            cdk.CfnResource.is_cfn_resource(node)
            and node.cfn_resource_type == "AWS::Lambda::Function"
        ):
            return
        stack = cdk.Stack.of(node)
        path = node.node.path.removeprefix(f"{stack.node.path}/")
        alarm = cw.Alarm(
            node.node.scope,
            f"{node.node.id}ErrorsAlarm",
            metric=cw.Metric(
                namespace="AWS/Lambda",
                metric_name="Errors",
                dimensions_map={"FunctionName": node.ref},
                statistic="Sum",
                period=cdk.Duration.minutes(5),
            ),
            threshold=self.threshold,
            evaluation_periods=self.evaluation_periods,
            comparison_operator=cw.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cw.TreatMissingData.NOT_BREACHING,
            alarm_description=f"Lambda {stack.stack_name}/{path} reported errors",
        )
        if self.alarm_topic:
            alarm.add_alarm_action(cw_actions.SnsAction(self.alarm_topic))
            alarm.add_ok_action(cw_actions.SnsAction(self.alarm_topic))
