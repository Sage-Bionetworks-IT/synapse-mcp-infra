import aws_cdk as cdk

from src.alarm_topic_stack import AlarmTopicStack
from src.ecs_stack import EcsStack
from src.lambda_error_alarms import LambdaErrorAlarms
from src.load_balancer_stack import LoadBalancerStack
from src.monitoring_stack import MonitoringStack
from src.network_stack import NetworkStack
from src.redis_stack import RedisStack
from src.service_props import ServiceProps, ServiceSecret
from src.service_stack import LoadBalancedServiceStack
from src.utils import load_context_config

cdk_app = cdk.App()
env_name = cdk_app.node.try_get_context("env") or "dev"
config = load_context_config(env_name=env_name)
STACK_NAME_PREFIX = f"synapse-mcp-{env_name}"
FQDN = config["FQDN"]
TAGS = config["TAGS"]
APP_VERSION = "latest"
MONITORING_CONFIG = config.get("MONITORING", {})

# recursively apply tags to all stack resources
if TAGS:
    for key, value in TAGS.items():
        cdk.Tags.of(cdk_app).add(key, value)

alarm_topic = None
if MONITORING_CONFIG.get("enabled", False):
    alarm_topic = AlarmTopicStack(
        scope=cdk_app,
        construct_id=f"{STACK_NAME_PREFIX}-alarms",
        notification_email=MONITORING_CONFIG["notification_email"],
        slack_webhook_url=MONITORING_CONFIG.get("slack_webhook_url", ""),
    ).alarm_topic

network_stack = NetworkStack(
    scope=cdk_app,
    construct_id=f"{STACK_NAME_PREFIX}-network",
    vpc_cidr=config["VPC_CIDR"],
)

ecs_stack = EcsStack(
    scope=cdk_app,
    construct_id=f"{STACK_NAME_PREFIX}-ecs",
    vpc=network_stack.vpc,
    namespace=FQDN,
    container_insights=bool(MONITORING_CONFIG.get("enabled", False)),
)

# From AWS docs https://docs.aws.amazon.com/AmazonECS/latest/developerguide/service-connect-concepts-deploy.html
# The public discovery and reachability should be created last by AWS CloudFormation, including the frontend
# client service. The services need to be created in this order to prevent an time period when the frontend
# client service is running and available the public, but a backend isn't.
load_balancer_stack = LoadBalancerStack(
    scope=cdk_app,
    construct_id=f"{STACK_NAME_PREFIX}-load-balancer",
    vpc=network_stack.vpc,
)
load_balancer_stack.add_dependency(ecs_stack)

app_props = ServiceProps(
    ecs_task_cpu=512,
    ecs_task_memory=1024,
    auto_scale_max_capacity=3,
    container_name="synapse-mcp",
    container_location="ghcr.io/sage-bionetworks/synapse-mcp:v0.12.0-pr60.1-prerelease",
    container_port=9000,
    container_env_vars={
        "MCP_SERVER_URL": f"https://{FQDN}/mcp",
        "MCP_TRANSPORT": "streamable-http",
        "SYNAPSE_OAUTH_REDIRECT_URI": f"https://{FQDN}/oauth/callback",
        "SYNAPSE_MCP_CLIENT_REGISTRY_BACKEND": "redis",
        "SYNAPSE_ENV": config.get("MCP_SERVER_ENV"),
        "SYNAPSE_OAUTH_CLIENT_ID": config.get("SYNAPSE_OAUTH_CLIENT_ID"),
        "LOG_LEVEL": config.get("LOG_LEVEL", "INFO"),
        "FASTMCP_ENABLE_RICH_LOGGING": "false",
    },
    container_secrets=[
        ServiceSecret(
            secret_name=f"{STACK_NAME_PREFIX}/oauth-client-secretval",
            environment_key="SYNAPSE_OAUTH_CLIENT_SECRET",
        ),
    ],
)
app_stack = LoadBalancedServiceStack(
    scope=cdk_app,
    construct_id=f"{STACK_NAME_PREFIX}-app",
    vpc=network_stack.vpc,
    cluster=ecs_stack.cluster,
    props=app_props,
    load_balancer=load_balancer_stack.alb,
    health_check_path="/health",
    enable_https=True,
    certificate_arn=config.get("CERTIFICATE_ARN"),
)

# Create Valkey stack (Serverless - Redis-compatible)
redis_stack = RedisStack(
    scope=cdk_app,
    construct_id=f"{STACK_NAME_PREFIX}-redis",
    vpc=network_stack.vpc,
    engine_version=config.get("VALKEY_ENGINE_VERSION", "8.2"),
    max_ecpu_per_second=config.get("VALKEY_MAX_ECPU_PER_SECOND", 1000),
    max_storage_gb=config.get("VALKEY_MAX_STORAGE_GB", 1),
)

# Add Valkey URL to app service environment variables (using REDIS_URL for compatibility)
app_stack.container.add_environment("REDIS_URL", redis_stack.redis_url)

# Ensure Redis stack is created before app stack
app_stack.add_dependency(redis_stack)

if MONITORING_CONFIG.get("enabled", False):
    monitoring_stack = MonitoringStack(
        scope=cdk_app,
        construct_id=f"{STACK_NAME_PREFIX}-monitoring",
        service=app_stack.service,
        cluster=ecs_stack.cluster,
        load_balancer=load_balancer_stack.alb,
        target_group=app_stack.target_group,
        monitoring_config=MONITORING_CONFIG,
        alarm_topic=alarm_topic,
    )
    monitoring_stack.add_dependency(app_stack)

ALARMS_CONFIG = MONITORING_CONFIG.get("alarms", {})
cdk.Aspects.of(cdk_app).add(
    LambdaErrorAlarms(
        alarm_topic,
        threshold=ALARMS_CONFIG.get("lambda_errors_threshold", 1),
        evaluation_periods=ALARMS_CONFIG.get("lambda_errors_evaluation_periods", 1),
    )
)

cdk_app.synth()
