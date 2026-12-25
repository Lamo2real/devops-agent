# Plan-level tests with mocked providers: no AWS credentials needed.
# Run: make test   (builds build/lambda first)

mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  # Realistic ARNs so `command = apply` runs pass the provider's ARN validation.
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/mock" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:eu-north-1:123456789012:mock" }
  }
  mock_resource "aws_sqs_queue" {
    defaults = { arn = "arn:aws:sqs:eu-north-1:123456789012:mock", url = "https://sqs.eu-north-1.amazonaws.com/123456789012/mock" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:eu-north-1:123456789012:function:mock" }
  }
  mock_resource "aws_cloudwatch_event_rule" {
    defaults = { arn = "arn:aws:events:eu-north-1:123456789012:rule/mock" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:eu-north-1:123456789012:log-group:mock" }
  }
  mock_resource "aws_dynamodb_table" {
    defaults = { arn = "arn:aws:dynamodb:eu-north-1:123456789012:table/mock" }
  }
  mock_resource "aws_cognito_user_pool" {
    defaults = { id = "eu-north-1_mock", arn = "arn:aws:cognito-idp:eu-north-1:123456789012:userpool/eu-north-1_mock" }
  }
  mock_resource "aws_lambda_function_url" {
    defaults = { function_url = "https://mock.lambda-url.eu-north-1.on.aws/" }
  }
}

mock_provider "awscc" {
  mock_resource "awscc_devopsagent_agent_space" {
    defaults = {
      agent_space_id = "space-123"
      arn            = "arn:aws:aidevops:eu-north-1:123456789012:agentspace/space-123"
    }
  }
  mock_resource "awscc_devopsagent_association" {
    defaults = { association_id = "assoc-123" }
  }
  mock_resource "awscc_devopsagent_service" {
    defaults = { service_id = "svc-github-123" }
  }
  mock_resource "awscc_devopsagent_asset" {
    defaults = { asset_id = "asset-123" }
  }
}

mock_provider "time" {}
mock_provider "archive" {}

variables {
  project_name            = "acme-orders"
  environment             = "pilot"
  aws_account_id          = "123456789012"
  aws_region              = "eu-north-1"
  agent_space_description = "Acme AB acme-orders (pilot)"
  alarm_name_prefixes     = ["symptom-"]
  tags                    = { Project = "acme-orders" }
}

run "defaults_pilot" {
  command = plan
  override_resource {
    target          = aws_sns_topic.alerts
    override_during = plan
    values          = { arn = "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-alerts" }
  }

  assert {
    condition     = awscc_devopsagent_agent_space.this.name == "acme-orders-pilot"
    error_message = "Agent Space name must be <project>-<environment>."
  }
  assert {
    condition     = awscc_devopsagent_agent_space.this.preferences.elevated_actions_enabled == false
    error_message = "Directed actions must be off by default (pilot is read only)."
  }
  assert {
    condition     = awscc_devopsagent_agent_space.this.operator_app.iam != null
    error_message = "Default operator auth is IAM."
  }
  assert {
    condition     = awscc_devopsagent_association.monitor.configuration.aws.account_type == "monitor"
    error_message = "Monitoring account must be associated as monitor."
  }
  assert {
    condition     = length(awscc_devopsagent_association.github) == 0 && length(awscc_devopsagent_service.github_token) == 0
    error_message = "No GitHub resources when github_mode = off."
  }
  assert {
    condition     = aws_iam_role.agentspace.name == "DevOpsAgentRole-AgentSpace-acme-orders-pilot"
    error_message = "Unexpected Agent Space role name."
  }
  assert {
    condition     = aws_iam_role_policy_attachment.agentspace_access.policy_arn == "arn:aws:iam::aws:policy/AIDevOpsAgentAccessPolicy"
    error_message = "Agent Space role needs AIDevOpsAgentAccessPolicy."
  }
  assert {
    condition     = aws_iam_role.alarm_trigger.name == "acme-orders-pilot-fn-alarm-trigger" && aws_iam_role.alarm_trigger.permissions_boundary == "arn:aws:iam::123456789012:policy/acme-orders-pilot-lambda-boundary"
    error_message = "Lambda roles must use the fn- prefix and the Lambda boundary (required by the deploy role)."
  }
  assert {
    condition     = aws_iam_role.agentspace.permissions_boundary == "arn:aws:iam::123456789012:policy/acme-orders-pilot-agent-boundary" && aws_iam_role.operator.permissions_boundary == aws_iam_role.agentspace.permissions_boundary
    error_message = "Agent roles must use the agent boundary."
  }
  assert {
    condition     = aws_lambda_function.alarm_trigger.reserved_concurrent_executions == -1
    error_message = "No reserved concurrency by default (works on accounts with a quota of 10)."
  }
  assert {
    condition     = aws_lambda_function.alarm_trigger.runtime == "python3.13"
    error_message = "Unexpected Lambda runtime."
  }
  assert {
    condition     = jsondecode(aws_cloudwatch_event_rule.alarm_state.event_pattern).detail.alarmName[0].prefix == "symptom-"
    error_message = "EventBridge rule must match alarm name prefixes."
  }
  assert {
    condition     = jsondecode(aws_cloudwatch_event_rule.alarm_state.event_pattern).detail.state.value == ["ALARM"]
    error_message = "Only ALARM transitions may start investigations."
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.smoke_test[0].alarm_name == "symptom-acme-orders-pilot-smoke-test"
    error_message = "Smoke alarm must match the first prefix so it reaches the Lambda."
  }
  assert {
    condition     = length(awscc_devopsagent_asset.skill) == length(fileset(var.knowledge_dir, "skills/*/SKILL.md")) && length(awscc_devopsagent_asset.agents_md) == 1
    error_message = "Every skill in knowledge/skills and AGENTS.md must be uploaded."
  }
  assert {
    condition     = jsondecode(awscc_devopsagent_asset.skill["incident-investigation"].metadata).agent_types == ["GENERIC"]
    error_message = "Skills must carry agent_types."
  }
  assert {
    condition     = alltrue([for s in awscc_devopsagent_asset.skill : jsondecode(s.metadata).status == "ACTIVE" && jsondecode(s.metadata).skill_type == "USER"]) && jsondecode(awscc_devopsagent_asset.agents_md[0].metadata).status == "ACTIVE"
    error_message = "Metadata must match what the service returns, or every deploy updates every asset."
  }
  assert {
    condition     = startswith(jsondecode(awscc_devopsagent_asset.skill["incident-investigation"].metadata).description, "Step-by-step")
    error_message = "Skill description must come from SKILL.md frontmatter."
  }
  assert {
    condition     = length(awscc_devopsagent_trigger.weekly_report) == 0
    error_message = "Weekly report is off by default."
  }
  assert {
    condition = (
      aws_cloudwatch_metric_alarm.agent_hours.threshold == 40
      && aws_cloudwatch_metric_alarm.agent_hours.alarm_actions == toset([aws_sns_topic.alerts.arn])
      && toset([for q in aws_cloudwatch_metric_alarm.agent_hours.metric_query : one(q.metric).metric_name if length(q.metric) > 0]) == toset(["InvestigationHours", "EvaluationHours", "OnDemandHours"])
      && one([for q in aws_cloudwatch_metric_alarm.agent_hours.metric_query : q.expression if q.return_data == true]) == "SUM([FILL(chats, 0), FILL(evaluations, 0), FILL(investigations, 0)])"
    )
    error_message = "One alarm watches all billed agent hours together (investigations, evaluations and chats)."
  }
  assert {
    condition = (
      aws_cloudwatch_metric_alarm.usage_limit.threshold == 80
      && aws_cloudwatch_metric_alarm.usage_limit.alarm_actions == toset([aws_sns_topic.alerts.arn])
      && length([for q in aws_cloudwatch_metric_alarm.usage_limit.metric_query : q if length(q.metric) > 0 && endswith(one(q.metric).metric_name, "PercentOfLimit")]) == 4
    )
    error_message = "One alarm fires before any usage type reaches the account's monthly limit."
  }
}

run "github_app_mode" {
  command = plan
  variables {
    github_mode       = "app"
    github_owner      = "acme-ab"
    github_service_id = "svc-existing"
    github_repositories = [
      { name = "orders-service", id = "101" },
      { name = "platform-infra", id = "102" },
    ]
  }
  assert {
    condition     = length(awscc_devopsagent_association.github) == 2
    error_message = "One association per repository."
  }
  assert {
    condition     = awscc_devopsagent_association.github["orders-service"].service_id == "svc-existing"
    error_message = "App mode must reuse the existing registration."
  }
  assert {
    condition     = awscc_devopsagent_association.github["orders-service"].configuration.git_hub.repo_id == "101"
    error_message = "Repository id must be passed through."
  }
  assert {
    condition     = length(awscc_devopsagent_service.github_token) == 0
    error_message = "App mode must not register a token."
  }
  assert {
    condition     = awscc_devopsagent_association.github["orders-service"].capabilities.code_change_risk_analysis.enabled == true
    error_message = "App mode reviews pull requests by default."
  }
}

run "github_app_mode_without_review" {
  command = plan
  variables {
    github_mode         = "app"
    github_owner        = "acme-ab"
    github_service_id   = "svc-existing"
    github_code_review  = false
    github_repositories = [{ name = "orders-service", id = "101" }]
  }
  assert {
    condition     = awscc_devopsagent_association.github["orders-service"].capabilities.code_change_risk_analysis.enabled == false
    error_message = "Turning code review off must disable it on the service, not leave it as it was."
  }
  assert {
    condition     = awscc_devopsagent_association.github["orders-service"].configuration.git_hub.repo_name == "orders-service"
    error_message = "The repository must still be connected when code review is off."
  }
}

run "github_token_mode" {
  command = apply
  variables {
    github_mode         = "token"
    github_owner        = "acme-ab"
    github_token        = "test_token_not_real"
    github_repositories = [{ name = "orders-service", id = "101" }]
  }
  assert {
    condition     = awscc_devopsagent_service.github_token[0].service_type == "github"
    error_message = "Token mode registers GitHub."
  }
  assert {
    condition     = awscc_devopsagent_association.github["orders-service"].service_id == "svc-github-123"
    error_message = "Repositories must use the registration created in token mode."
  }
}

run "github_token_mode_requires_token" {
  command = plan
  variables {
    github_mode  = "token"
    github_owner = "acme-ab"
  }
  expect_failures = [var.github_token]
}

run "idc_and_options" {
  command = plan
  variables {
    operator_auth            = "idc"
    idc_instance_arn         = "arn:aws:sso:::instance/ssoins-1234567890abcdef"
    directed_actions_enabled = true
    agent_locale             = "sv-SE"
    eks_cluster_names        = ["eks-prod"]
    source_account_role_arns = ["arn:aws:iam::210987654321:role/DevOpsAgentRole-SecondaryAccount-x"]
    alert_emails             = ["ops@example.com"]
    weekly_report_enabled    = true
    create_smoke_test_alarm  = false
  }
  assert {
    condition     = awscc_devopsagent_agent_space.this.operator_app.idc.idc_instance_arn == "arn:aws:sso:::instance/ssoins-1234567890abcdef"
    error_message = "IDC config must be set."
  }
  assert {
    condition     = awscc_devopsagent_agent_space.this.locale == "sv-SE"
    error_message = "Locale must be passed."
  }
  assert {
    condition     = aws_eks_access_policy_association.agent_view["eks-prod"].policy_arn == "arn:aws:eks::aws:cluster-access-policy/AmazonEKSViewPolicy"
    error_message = "EKS access must be view only."
  }
  assert {
    condition     = awscc_devopsagent_association.source_accounts["arn:aws:iam::210987654321:role/DevOpsAgentRole-SecondaryAccount-x"].configuration.source_aws.account_id == "210987654321"
    error_message = "Source account id must come from the role ARN."
  }
  assert {
    condition     = length(aws_sns_topic_subscription.alerts_email) == 1
    error_message = "One subscription per e-mail."
  }
  assert {
    condition     = length(awscc_devopsagent_trigger.weekly_report) == 1
    error_message = "Weekly report trigger expected."
  }
  assert {
    condition     = length(aws_cloudwatch_metric_alarm.smoke_test) == 0
    error_message = "Smoke alarm must be optional."
  }
}

run "name_too_long" {
  command = plan
  variables {
    project_name = "a-very-long-project-name-tests"
    environment  = "nonprod"
  }
  expect_failures = [var.environment]
}

run "idc_requires_instance" {
  command = plan
  variables {
    operator_auth = "idc"
  }
  expect_failures = [var.idc_instance_arn]
}

run "crew_room" {
  command = plan
  variables {
    crew_enabled        = true
    crew_admin_emails   = ["ops@acme.se", "lead@acme.se"]
    crew_app_repository = "acme-ab/mirror"
    github_code_review  = false
    github_mode         = "app"
    github_owner        = "acme-ab"
    github_service_id   = "svc-existing"
    github_repositories = []
  }
  # Which roles the crew room may pass is only known with their addresses.
  override_resource {
    target          = aws_iam_role.agentspace
    override_during = plan
    values          = { arn = "arn:aws:iam::123456789012:role/acme-orders-pilot-agentspace" }
  }
  override_resource {
    target          = aws_iam_role.operator
    override_during = plan
    values          = { arn = "arn:aws:iam::123456789012:role/acme-orders-pilot-operator" }
  }
  override_resource {
    target          = aws_iam_role.slack
    override_during = plan
    values          = { arn = "arn:aws:iam::123456789012:role/acme-orders-pilot-fn-slack" }
  }
  assert {
    condition     = length(aws_lambda_function.crew) == 1 && aws_lambda_function.crew[0].handler == "devops_agent_lambdas.crew.app.handler"
    error_message = "The crew room runs in its own Lambda."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.GITHUB_SERVICE_ID == "svc-existing"
    error_message = "The app needs the GitHub registration to connect repositories."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.GITHUB_MODE == "app"
    error_message = "The app has to know whether GitHub is connected with the app or with a token."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.APP_REPOSITORY == "acme-ab/mirror"
    error_message = "Get the app looks for the desktop app where the settings say."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.CODE_REVIEW == "false"
    error_message = "New agents of the crew room follow github_code_review."
  }
  assert {
    condition     = aws_cognito_user_pool.crew[0].mfa_configuration == "ON" && aws_cognito_user_pool.crew[0].admin_create_user_config[0].allow_admin_create_user_only
    error_message = "Sign-in: invited operators only, with MFA."
  }
  assert {
    condition     = length(aws_cognito_user.crew) == 2
    error_message = "One invitation per operator."
  }
  assert {
    condition     = aws_lambda_permission.crew_url_invoke[0].invoked_via_function_url == true
    error_message = "The public permission must only allow calls through the function URL."
  }
  assert {
    condition     = aws_dynamodb_table.crew[0].point_in_time_recovery[0].enabled
    error_message = "The board must be recoverable."
  }
  assert {
    condition     = !can(jsondecode(aws_cloudwatch_event_rule.alarm_state.event_pattern).detail.alarmName) && jsondecode(aws_cloudwatch_event_rule.alarm_state.event_pattern).detail.state.value == ["ALARM"]
    error_message = "With the crew room on, every alarm reaches the Lambda that makes its case."
  }
  assert {
    condition     = toset(jsondecode(aws_cloudwatch_event_rule.alarm_state.event_pattern)["detail-type"]) == toset(["CloudWatch Alarm State Change", "CloudWatch Alarm Contributor State Change"])
    error_message = "An alarm that watches many resources reports each one that fails after the first in an event of its own."
  }
  assert {
    # AWS answers tag:GetResources with nothing for Auto Scaling groups.
    condition     = contains(one([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "CheckAlarms"]).actions, "autoscaling:DescribeTags")
    error_message = "'Check my alarms' finds the project of an Auto Scaling group like the desk does."
  }
  assert {
    condition     = aws_lambda_function.alarm_trigger.environment[0].variables.CREW_TABLE_NAME == aws_dynamodb_table.crew[0].name && aws_lambda_function.alarm_trigger.environment[0].variables.PROJECT_TAG_KEY == "devops-agent-repo" && aws_lambda_function.alarm_trigger.environment[0].variables.OWN_ALARM_PREFIX == "symptom-acme-orders-pilot-"
    error_message = "The alarm Lambda stores cases in the crew table; the smoke test keeps today's path."
  }
  assert {
    condition     = length([for st in data.aws_iam_policy_document.desk[0].statement : st if st.sid == "StartInvestigationsForCrewAgents" && one(st.condition).variable == "aws:ResourceTag/devops-agent-crew" && one(one(st.condition).values) == "acme-orders-pilot"]) == 1
    error_message = "The desk may only start tasks in this crew's Agent Spaces."
  }
  assert {
    condition     = alltrue([for st in data.aws_iam_policy_document.alarm_trigger.statement : contains(st.actions, "aidevops:GetBacklogTask") if startswith(st.sid, "StartInvestigations")])
    error_message = "The router must read the investigation another one was joined to."
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.routing_failures[0].metric_name == "RoutingFailures" && aws_cloudwatch_metric_alarm.routing_failures[0].dimensions.Deployment == aws_lambda_function.desk[0].environment[0].variables.NAME_PREFIX
    error_message = "Operators hear when an alarm could not reach its project's agent."
  }
  assert {
    condition = alltrue([for env in [
      aws_lambda_function.alarm_trigger.environment[0].variables, aws_lambda_function.desk[0].environment[0].variables,
      aws_lambda_function.fixer[0].environment[0].variables, aws_lambda_function.crew[0].environment[0].variables,
      ] : env.DESK_FUNCTION_NAME == "acme-orders-pilot-desk" && env.SERVICENOW_MODE == "off" && env.ALERT_EMAILS_SET == "false"
    && env.CREW_TABLE_NAME == "acme-orders-pilot-crew"])
    error_message = "Every Lambda that changes a case decides the same way where its message goes."
  }
  assert {
    condition     = toset(one([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "HandOnAlarms"]).resources) == toset(["arn:aws:lambda:eu-north-1:123456789012:function:acme-orders-pilot-alarm-trigger", "arn:aws:lambda:eu-north-1:123456789012:function:acme-orders-pilot-fixer"])
    error_message = "The crew room hands alarms of other accounts to the alarm Lambda and the fixer, and to nothing else."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.TRIGGER_FUNCTION_NAME == aws_lambda_function.alarm_trigger.function_name && aws_lambda_function.crew[0].environment[0].variables.FIXER_FUNCTION_NAME == aws_lambda_function.fixer[0].function_name
    error_message = "The crew room has to know the Lambdas that handle alarms."
  }
  assert {
    condition     = length([for st in data.aws_iam_policy_document.crew[0].statement : st if contains(st.actions, "iam:PassRole") && anytrue([for r in st.resources : endswith(r, "role/*")])]) == 0 && length([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "ProtectMainAgentSpace" && st.effect == "Deny"]) == 1
    error_message = "Linking another account needs the right to pass every role: an admin does it, never the crew room."
  }
}

run "desk" {
  command = plan
  override_resource {
    target          = aws_dynamodb_table.crew
    override_during = plan
    values          = { arn = "arn:aws:dynamodb:eu-north-1:123456789012:table/acme-orders-pilot-crew" }
  }
  override_resource {
    target          = awscc_devopsagent_agent_space.this
    override_during = plan
    values          = { agent_space_id = "space-123", arn = "arn:aws:aidevops:eu-north-1:123456789012:agentspace/space-123" }
  }
  variables {
    crew_enabled               = true
    crew_admin_emails          = ["ops@acme.se"]
    alert_emails               = ["ops@acme.se"]
    slack_team_id              = "T0123ABCD9"
    servicenow_mode            = "notes"
    max_investigations_per_day = 7
  }
  assert {
    condition     = aws_lambda_function.desk[0].handler == "devops_agent_lambdas.desk.handler" && aws_iam_role.desk[0].name == "acme-orders-pilot-fn-desk" && aws_iam_role.desk[0].permissions_boundary == "arn:aws:iam::123456789012:policy/acme-orders-pilot-lambda-boundary"
    error_message = "The desk runs in its own Lambda, inside the Lambda boundary."
  }
  assert {
    # A dead letter of a missed minute would hold the automation-failures alarm in ALARM.
    condition     = aws_cloudwatch_event_rule.desk[0].schedule_expression == "rate(1 minute)" && aws_lambda_function_event_invoke_config.desk[0].maximum_retry_attempts == 0 && length(aws_cloudwatch_event_target.desk[0].dead_letter_config) == 0
    error_message = "The desk looks for due jobs every minute, and a missed minute is not kept."
  }
  assert {
    condition     = aws_lambda_function.desk[0].environment[0].variables.SERVICENOW_MODE == "notes" && aws_lambda_function.desk[0].environment[0].variables.MAX_INVESTIGATIONS_PER_DAY == "7" && aws_lambda_function.desk[0].environment[0].variables.ALERT_EMAILS_SET == "true"
    error_message = "The settings of project.env reach the desk."
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.desk[0].statement : st.sid => st.actions if st.sid != "Logs" }) == jsonencode({
      StartInvestigations              = toset(["aidevops:CreateBacklogTask", "aidevops:ListBacklogTasks"])
      StartInvestigationsForCrewAgents = toset(["aidevops:CreateBacklogTask", "aidevops:ListBacklogTasks"])
      FindTheProject                   = toset(["autoscaling:DescribeTags", "cloudwatch:DescribeAlarms", "cloudwatch:ListTagsForResource", "tag:GetResources"])
      Cases                            = toset(["dynamodb:DeleteItem", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:UpdateItem"])
      WakeTheDesk                      = toset(["lambda:InvokeFunction"])
      SendMessages                     = toset(["sns:Publish"])
      ReadTeamsAndServiceNowSecrets    = toset(["secretsmanager:GetSecretValue"])
    })
    error_message = "The desk may do these things and nothing else."
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.desk[0].statement : st.sid => st.resources if st.sid != "Logs" }) == jsonencode({
      StartInvestigations              = toset(["arn:aws:aidevops:eu-north-1:123456789012:agentspace/space-123"])
      StartInvestigationsForCrewAgents = toset(["arn:aws:aidevops:eu-north-1:123456789012:agentspace/*"]) # with the crew tag, see crew_room
      FindTheProject                   = toset(["*"])
      Cases                            = toset(["arn:aws:dynamodb:eu-north-1:123456789012:table/acme-orders-pilot-crew"])
      WakeTheDesk                      = toset(["arn:aws:lambda:eu-north-1:123456789012:function:acme-orders-pilot-desk"])
      SendMessages                     = toset([aws_sns_topic.alerts.arn, "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-slack-*"])
      ReadTeamsAndServiceNowSecrets = toset(["arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-crew-jira-*",
        "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-crew-servicenow-*",
      "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-crew-teams-*"])
    })
    error_message = "The desk's rights are limited to this project's own resources; only reading tags and alarm states is account-wide."
  }
  assert {
    condition = alltrue([for doc in [data.aws_iam_policy_document.alarm_trigger, data.aws_iam_policy_document.fixer[0]] :
    length([for st in doc.statement : st if contains(st.actions, "sns:Publish")]) == 0])
    error_message = "Only the desk sends messages about cases."
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.desk_silent[0].treat_missing_data == "breaching" && aws_cloudwatch_metric_alarm.desk_silent[0].evaluation_periods * aws_cloudwatch_metric_alarm.desk_silent[0].period == 1800 && aws_cloudwatch_metric_alarm.desk_silent[0].dimensions.FunctionName == aws_lambda_function.desk[0].function_name
    error_message = "Operators hear when the desk does not run at all."
  }
  assert {
    condition = alltrue([for a in [aws_cloudwatch_metric_alarm.desk_errors[0], aws_cloudwatch_metric_alarm.desk_silent[0], aws_cloudwatch_metric_alarm.alerts_not_sent[0]] :
    a.alarm_actions == toset([aws_sns_topic.alerts.arn]) && startswith(a.alarm_name, "acme-orders-pilot-")])
    error_message = "The desk's alarms go to the operators, under a name that never starts an investigation."
  }
}

# The fixer hands over what every investigation found, so it does not depend on code fixes.
run "fixer_without_code_fixes" {
  command = plan
  variables {
    crew_enabled      = true
    crew_admin_emails = ["ops@acme.se"]
  }
  assert {
    # The addresses (fixer[0]) are those of a deployment with code fixes on, so turning them
    # on or off, or upgrading, updates the fixer in place.
    condition     = length(aws_lambda_function.fixer) == 1 && aws_iam_role.fixer[0].name == "acme-orders-pilot-fn-fixer" && toset(keys(aws_cloudwatch_event_target.fixer)) == toset(["investigations", "alarm_ok", "sweep", "switches"]) && length(aws_cloudwatch_metric_alarm.fixer_errors) == 1
    error_message = "With the crew room on the fixer is there, with all its events."
  }
  assert {
    condition     = length(aws_secretsmanager_secret.github_fixer) == 0 && aws_lambda_function.fixer[0].environment[0].variables.GITHUB_SECRET_ARN == "" && aws_lambda_function.fixer[0].environment[0].variables.CODE_FIXES_ENABLED == "false" && length([for st in data.aws_iam_policy_document.fixer[0].statement : st if contains(st.actions, "secretsmanager:GetSecretValue")]) == 0
    error_message = "Without code fixes there is no GitHub key and no right to read one."
  }
  assert {
    condition     = one([for st in data.aws_iam_policy_document.fixer[0].statement : st if st.sid == "ReadMainInvestigations"]).actions == toset(["aidevops:GetBacklogTask", "aidevops:ListJournalRecords", "aidevops:ListExecutions"])
    error_message = "In the main Agent Space the fixer may only read."
  }
  assert {
    condition     = length(setsubtract(["Investigation Completed", "Investigation Linked", "Investigation Skipped"], jsondecode(aws_cloudwatch_event_rule.fixer_investigations[0].event_pattern)["detail-type"])) == 0
    error_message = "Investigations that AWS joined or skipped end a case too."
  }
  assert {
    condition     = aws_cloudwatch_event_rule.fixer_sweep[0].schedule_expression == "rate(15 minutes)"
    error_message = "The time limits of cases are checked every 15 minutes."
  }
  assert {
    condition     = aws_cloudwatch_event_rule.fixer_switches[0].schedule_expression == "rate(1 minute)" && jsondecode(aws_cloudwatch_event_target.fixer["switches"].input).check == "switches"
    error_message = "A pause stops fixes that go live by themselves within a minute."
  }
  assert {
    condition     = one([for st in data.aws_iam_policy_document.desk[0].statement : st if st.sid == "ReadTeamsAndServiceNowSecrets"]).resources == toset(["arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-crew-jira-*", "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-crew-teams-*"])
    error_message = "With ServiceNow off the desk cannot read its sign-in."
  }
}

run "servicenow_needs_the_crew_room" {
  command = plan
  variables {
    servicenow_mode = "read"
  }
  expect_failures = [var.servicenow_mode]
}

run "servicenow_never_resolves" {
  command = plan
  variables {
    crew_enabled    = true
    servicenow_mode = "resolve"
  }
  expect_failures = [var.servicenow_mode]
}

run "investigations_per_day_have_a_limit" {
  command = plan
  variables {
    max_investigations_per_day = 501
  }
  expect_failures = [var.max_investigations_per_day]
}

run "crew_room_off_by_default" {
  command = plan
  assert {
    condition     = length(aws_lambda_function.crew) == 0 && length(aws_cognito_user_pool.crew) == 0 && length(aws_dynamodb_table.crew) == 0 && length(aws_iam_role.slack) == 0
    error_message = "Nothing of the crew room is created unless CREW_ENABLED=true."
  }
  assert {
    condition = alltrue([for made in [
      aws_lambda_function.desk, aws_iam_role.desk, aws_iam_role_policy.desk, aws_cloudwatch_log_group.desk, aws_lambda_function_event_invoke_config.desk,
      aws_cloudwatch_event_rule.desk, aws_cloudwatch_event_target.desk, aws_lambda_permission.desk, time_sleep.desk_first_runs,
      aws_cloudwatch_metric_alarm.desk_errors, aws_cloudwatch_metric_alarm.desk_silent, aws_cloudwatch_metric_alarm.alerts_not_sent,
      aws_lambda_function.fixer, aws_iam_role.fixer, aws_iam_role_policy.fixer, aws_cloudwatch_log_group.fixer, aws_cloudwatch_event_rule.fixer_investigations,
      aws_cloudwatch_event_rule.fixer_alarm_ok, aws_cloudwatch_event_rule.fixer_sweep, aws_cloudwatch_event_rule.fixer_switches, aws_cloudwatch_event_target.fixer, aws_lambda_permission.fixer,
      aws_lambda_function_event_invoke_config.fixer, aws_cloudwatch_metric_alarm.fixer_errors, aws_secretsmanager_secret.github_fixer,
    ] : length(made) == 0])
    error_message = "No desk and no fixer without the crew room."
  }
  assert {
    condition     = toset(data.aws_iam_policy_document.alarm_trigger.statement[*].sid) == toset(["StartInvestigations", "Logs", "DeadLetters"]) && !can(aws_lambda_function.alarm_trigger.environment[0].variables.DESK_FUNCTION_NAME)
    error_message = "Without the crew room the alarm Lambda keeps exactly the rights and settings it had."
  }
  assert {
    condition     = aws_lambda_function.alarm_trigger.environment[0].variables.CREW_TABLE_NAME == "" && jsondecode(aws_cloudwatch_event_rule.alarm_state.event_pattern).detail.alarmName[0].prefix == "symptom-" && jsondecode(aws_cloudwatch_event_rule.alarm_state.event_pattern)["detail-type"] == ["CloudWatch Alarm State Change"]
    error_message = "Without the crew room, alarms keep going by name prefix to the main Agent Space."
  }
}

run "disk_remediation" {
  command = plan
  override_resource {
    target          = aws_sns_topic.owners
    override_during = plan
    values          = { arn = "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-owners" }
  }
  override_resource {
    target          = aws_sns_topic.alerts
    override_during = plan
    values          = { arn = "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-alerts" }
  }
  variables {
    disk_remediation_enabled = true
    first_contact_emails     = ["oncall@acme.se"]
    owner_contacts           = ["payments=pay-lead@acme.se", "web=web@acme.se"]
  }
  assert {
    condition     = aws_lambda_function.disk[0].handler == "devops_agent_lambdas.disk_remediation.handler" && aws_lambda_function_event_invoke_config.disk[0].maximum_retry_attempts == 0
    error_message = "The disk remediation runs in its own Lambda and is never retried (a retry could resize twice)."
  }
  assert {
    condition     = length(aws_sns_topic_subscription.first_contacts) == 1 && length(aws_sns_topic_subscription.owners) == 2
    error_message = "First contacts get every message, owners their own."
  }
  assert {
    condition     = jsondecode(aws_sns_topic_subscription.owners["payments=pay-lead@acme.se"].filter_policy).owner[0] == "payments"
    error_message = "Owners only get messages about their own servers."
  }
  assert {
    condition     = alltrue([for st in data.aws_iam_policy_document.disk[0].statement : anytrue([for c in st.condition : c.variable == "aws:ResourceTag/devops-agent-disk-auto-grow" && contains(c.values, "true")]) if contains(st.actions, "ec2:ModifyVolume")])
    error_message = "Only volumes tagged devops-agent-disk-auto-grow=true can be resized."
  }
  assert {
    condition     = strcontains(aws_cloudwatch_event_rule.disk[0].event_pattern, "disk_used_percent")
    error_message = "Only disk usage alarms start the remediation."
  }
  assert {
    condition = alltrue([for line in ["part_bytes=", "part_end_bytes=", "last_partition=yes", "growpart=yes", "table=", "fs_bytes="] :
    strcontains(aws_ssm_document.disk_report[0].content, line)])
    error_message = "The report must say, before anything is resized, whether the server can use a bigger disk."
  }
  assert {
    condition     = anytrue([for line in jsondecode(aws_ssm_document.disk_grow[0].content).mainSteps[0].inputs.runCommand : strcontains(line, "TMPDIR=") && strcontains(line, "growpart \"/dev/$PK\"")])
    error_message = "growpart must keep its files in memory: a full root disk has no room for them."
  }
  assert {
    condition     = aws_lambda_function.disk[0].environment[0].variables.CREW_TABLE_NAME == "" && !can(aws_lambda_function.disk[0].environment[0].variables.CREW_URL) && length([for st in data.aws_iam_policy_document.disk[0].statement : st if contains(["Cases", "WakeTheDesk", "FindTheProject", "FindWhatItWatches"], st.sid)]) == 0 && !can(aws_lambda_function.disk[0].environment[0].variables.DESK_FUNCTION_NAME)
    error_message = "Without the crew room the disk fix has no table to use."
  }
  assert {
    condition     = one(one(aws_lambda_function_event_invoke_config.disk[0].destination_config).on_failure).destination == aws_sns_topic.alerts.arn
    error_message = "A failed run's raw record goes to the operators, not as a second e-mail to the owners."
  }
}

run "disk_remediation_off_by_default" {
  command = plan
  assert {
    condition     = length(aws_lambda_function.disk) == 0 && length(aws_ssm_document.disk_grow) == 0 && length(aws_sns_topic.owners) == 0
    error_message = "Nothing of the disk remediation is created unless DISK_REMEDIATION_ENABLED=true."
  }
}

run "crew_room_with_slack" {
  command = plan
  variables {
    crew_enabled      = true
    crew_admin_emails = ["ops@acme.se"]
    slack_team_id     = "T0123ABCD9"
  }
  assert {
    condition     = aws_iam_role.slack[0].name == "acme-orders-pilot-fn-slack" && aws_iam_role.slack[0].permissions_boundary == "arn:aws:iam::123456789012:policy/acme-orders-pilot-lambda-boundary"
    error_message = "Amazon Q posts owner messages with its own role, inside the Lambda boundary."
  }
  assert {
    condition     = length(aws_iam_role_policy.crew) == 1 && aws_lambda_function.crew[0].environment[0].variables.SLACK_TEAM_ID == "T0123ABCD9"
    error_message = "The crew room sets up owner channels in the configured workspace."
  }
  assert {
    condition     = length([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "SlackTopics" && one(st.resources) == "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-slack-*"]) == 1
    error_message = "The crew room may only make and use this project's Slack topics."
  }
  assert {
    condition     = length([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "SlackServiceLinkedRole" && one(one(st.condition).values) == "management.chatbot.amazonaws.com"]) == 1
    error_message = "The first owner channel creates Amazon Q's service-linked role, and only that one."
  }
  assert {
    condition     = contains(one([for st in data.aws_iam_policy_document.desk[0].statement : st if st.sid == "SendMessages"]).resources, "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-slack-*")
    error_message = "The desk tells the owner the agent is on it."
  }
}

run "crew_sign_in_pool_is_valid" {
  command = plan
  variables {
    crew_enabled      = true
    crew_admin_emails = ["ops@acme.se"]
  }
  assert {
    condition = alltrue([
      for attr in aws_cognito_user_pool.crew[0].user_attribute_update_settings[0].attributes_require_verification_before_update :
      contains(aws_cognito_user_pool.crew[0].auto_verified_attributes, attr)
    ])
    error_message = "Cognito refuses verification-before-update for attributes it does not auto-verify."
  }
  assert {
    condition     = aws_cognito_user_pool_client.crew[0].auth_session_validity == 15
    error_message = "A first sign-in (new password, authenticator app, QR code) needs more than Cognito's 3-minute default."
  }
  assert {
    # Changing or removing a repository connection is checked on the
    # association too, which has no tags: it needs its own allow.
    condition = anytrue([
      for st in data.aws_iam_policy_document.crew[0].statement :
      st.sid == "ManageCrewAssociations" && coalesce(st.effect, "Allow") == "Allow"
      && contains(st.actions, "aidevops:UpdateAssociation")
      && contains(st.actions, "aidevops:DisassociateService")
      && length(st.condition) == 0
    ])
    error_message = "The crew role must be allowed to update and remove associations without a tag condition."
  }
  assert {
    # Changed instructions update the agent's one AGENTS.md in place.
    condition = alltrue([
      for sid in ["ManageCrewAgents", "ProtectMainAgentSpace"] : anytrue([
        for st in data.aws_iam_policy_document.crew[0].statement : st.sid == sid && contains(st.actions, "aidevops:UpdateAsset")
      ])
    ])
    error_message = "The crew role may update the assets of its own agents, never those of the main Agent Space."
  }
  assert {
    condition = length([
      for st in data.aws_iam_policy_document.crew[0].statement : st
      if contains(["CreateCrewSecrets", "UseCrewSecrets"], st.sid)
      && one(st.resources) == "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-crew-*"
    ]) == 2
    error_message = "The crew role may only make and use its own webhook secrets."
  }
  assert {
    condition = anytrue([
      for st in data.aws_iam_policy_document.crew[0].statement :
      st.sid == "CreateCrewSecrets" && contains(st.actions, "secretsmanager:CreateSecret")
      && one(st.condition).variable == "aws:RequestTag/devops-agent-crew" && one(one(st.condition).values) == "acme-orders-pilot"
    ])
    error_message = "Every secret the crew app makes carries the crew tag."
  }
  assert {
    condition = anytrue([
      for st in data.aws_iam_policy_document.crew[0].statement :
      st.sid == "RegisterTools" && toset(st.actions) == toset(["aidevops:RegisterService"])
      && one(st.condition).variable == "aws:RequestTag/devops-agent-crew" && one(one(st.condition).values) == "acme-orders-pilot"
    ])
    error_message = "The crew role may only add tool servers that carry the crew tag."
  }
  assert {
    condition = anytrue([
      for st in data.aws_iam_policy_document.crew[0].statement :
      st.sid == "RemoveTools" && toset(st.actions) == toset(["aidevops:DeregisterService"])
      && one(st.resources) == "arn:aws:aidevops:eu-north-1:123456789012:service/*"
      && one(st.condition).variable == "aws:ResourceTag/devops-agent-crew" && one(one(st.condition).values) == "acme-orders-pilot"
      ]) && length([
      for st in data.aws_iam_policy_document.crew[0].statement : st
      if anytrue([for a in st.actions : contains(["aidevops:*", "aidevops:RegisterService", "aidevops:DeregisterService"], a)])
    ]) == 2
    error_message = "The crew role may only remove tool servers with the crew tag, never GitHub, Slack or one from the console."
  }
}

run "code_fixes" {
  command = plan
  override_resource {
    target          = aws_sns_topic.alerts
    override_during = plan
    values          = { arn = "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-alerts" }
  }
  override_resource {
    target          = aws_secretsmanager_secret.github_fixer
    override_during = plan
    values          = { arn = "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-github-fixer-AbCdEf" }
  }
  variables {
    crew_enabled       = true
    crew_admin_emails  = ["ops@acme.se"]
    github_mode        = "app"
    github_owner       = "acme-ab"
    github_service_id  = "svc-github"
    code_fixes_enabled = true

    disk_remediation_enabled = true
    first_contact_emails     = ["oncall@acme.se"]
  }
  assert {
    condition     = aws_lambda_function.disk[0].environment[0].variables.CODE_FIXES_ENABLED == "true" && aws_lambda_function.disk[0].environment[0].variables.CREW_TABLE_NAME == aws_dynamodb_table.crew[0].name && contains(one([for st in data.aws_iam_policy_document.disk[0].statement : st if st.sid == "Cases"]).actions, "dynamodb:UpdateItem")
    error_message = "The disk fix notes the disk's real size, also without Slack, so a code fix cannot propose a smaller one."
  }
  assert {
    condition     = one([for st in data.aws_iam_policy_document.disk[0].statement : st if st.sid == "FindWhatItWatches"]).actions == toset(["autoscaling:DescribeTags", "tag:GetResources"])
    error_message = "The disk fix finds the project of an Auto Scaling group, so that 'Look and tell only' holds there too."
  }
  assert {
    condition     = one([for st in data.aws_iam_policy_document.alarm_trigger.statement : st if st.sid == "Cases"]).actions == toset(["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query"])
    error_message = "The alarm Lambda stores the case of every alarm."
  }
  assert {
    condition     = aws_iam_role.fixer[0].name == "acme-orders-pilot-fn-fixer" && aws_iam_role.fixer[0].permissions_boundary == "arn:aws:iam::123456789012:policy/acme-orders-pilot-lambda-boundary"
    error_message = "The fixer runs inside the Lambda boundary."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.CODE_FIXES == "true"
    error_message = "The crew room must know code fixes are on, so it can promise pull requests."
  }
  assert {
    condition     = aws_secretsmanager_secret.github_fixer[0].name == "acme-orders-pilot-github-fixer"
    error_message = "Terraform makes the secret but never holds the GitHub key."
  }
  assert {
    condition     = one([for st in data.aws_iam_policy_document.fixer[0].statement : st if st.sid == "AskCrewAgents"]).condition != null
    error_message = "The fixer may only talk to the crew's own agents."
  }
  assert {
    condition     = length(aws_cloudwatch_event_target.fixer) == 4 && aws_lambda_function_event_invoke_config.fixer[0].maximum_retry_attempts == 0
    error_message = "Finished investigations, alarms back to OK, the sweep and the check every minute reach the fixer, once each."
  }
  assert {
    condition     = aws_lambda_function.alarm_trigger.environment[0].variables.CODE_FIXES_ENABLED == "true" && aws_lambda_function.desk[0].environment[0].variables.CODE_FIXES_ENABLED == "true" && aws_lambda_function.fixer[0].environment[0].variables.GITHUB_SECRET_ARN == aws_secretsmanager_secret.github_fixer[0].arn
    error_message = "The Lambdas that start an investigation and act on it know that code fixes are on."
  }
  assert {
    condition     = aws_lambda_function.fixer[0].environment[0].variables.AUTO_MERGE == "false"
    error_message = "Fix pull requests wait for a person unless auto-merge is chosen."
  }
  assert {
    condition     = aws_cloudwatch_metric_alarm.fixer_errors[0].alarm_name == "acme-orders-pilot-fixer-errors" && aws_cloudwatch_metric_alarm.fixer_errors[0].dimensions.FunctionName == aws_lambda_function.fixer[0].function_name && aws_cloudwatch_metric_alarm.fixer_errors[0].alarm_actions == toset([aws_sns_topic.alerts.arn])
    error_message = "A failed fixer run, or a sweep that could not handle every open fix, alerts the operators."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.GITHUB_SECRET_ARN == aws_secretsmanager_secret.github_fixer[0].arn
    error_message = "The crew room reads GitHub with the code-fix key, so private repositories can be picked by name."
  }
  assert {
    condition     = one([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "ReadGitHubKey"]).resources == toset([aws_secretsmanager_secret.github_fixer[0].arn]) && one([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "ReadGitHubKey"]).actions == toset(["secretsmanager:GetSecretValue"])
    error_message = "The crew room may only read the code-fix key, nothing else in Secrets Manager."
  }
  assert {
    condition     = length(aws_lambda_function.fixer[0].dead_letter_config) == 0
    error_message = "A failed sweep must not park in the dead-letter queue, which would hold the automation-failures alarm in ALARM."
  }
}

run "code_fixes_need_the_crew_room" {
  command = plan
  variables {
    code_fixes_enabled = true
  }
  expect_failures = [var.code_fixes_enabled]
}

run "crew_room_without_a_slack_workspace" {
  command = plan
  variables {
    crew_enabled      = true
    crew_admin_emails = ["ops@acme.se"]
  }
  assert {
    condition     = length(aws_iam_role.slack) == 1 && toset([for st in data.aws_iam_policy_document.crew[0].statement : st.sid if startswith(st.sid, "Slack") || st.sid == "PassSlackRole"]) == toset(["SlackTopics", "SlackChannels", "SlackServiceLinkedRole", "PassSlackRole"])
    error_message = "The workspace is chosen in the crew room, so what Slack needs is there without SLACK_TEAM_ID."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.SLACK_TEAM_ID == "" && contains(one([for st in data.aws_iam_policy_document.desk[0].statement : st if st.sid == "SendMessages"]).resources, "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-slack-*")
    error_message = "The desk may send to a channel that is chosen later."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.GITHUB_SECRET_ARN == "" && length([for st in data.aws_iam_policy_document.crew[0].statement : st if st.sid == "ReadGitHubKey"]) == 0
    error_message = "Without code fixes the crew room reads public GitHub and no secret."
  }
}

run "crew_room_without_cloudfront" {
  command = plan
  variables {
    crew_enabled      = true
    crew_admin_emails = ["ops@acme.se"]
  }
  assert {
    condition     = length(aws_cloudfront_distribution.crew) == 0
    error_message = "CloudFront is off unless CREW_CDN_ENABLED."
  }
}

run "crew_room_on_cloudfront" {
  command = apply # the function URL is known only after apply (mocked)
  variables {
    crew_enabled      = true
    crew_cdn_enabled  = true
    crew_admin_emails = ["ops@acme.se"]
    # The disk fix sends its own e-mail to the owner of a server.
    disk_remediation_enabled = true
    first_contact_emails     = ["oncall@acme.se"]
  }
  assert {
    condition     = output.crew_url == "https://${aws_cloudfront_distribution.crew[0].domain_name}/" && aws_lambda_function.desk[0].environment[0].variables.CREW_URL == output.crew_url && aws_lambda_function.disk[0].environment[0].variables.CREW_URL == output.crew_url
    error_message = "Messages link to the crew room at the address people use: the CloudFront one."
  }
  assert {
    condition     = length(aws_cloudfront_distribution.crew) == 1 && one([for o in aws_cloudfront_distribution.crew[0].origin : o.domain_name]) == "mock.lambda-url.eu-north-1.on.aws"
    error_message = "CloudFront points at the crew function URL host."
  }
  assert {
    condition     = aws_cloudfront_distribution.crew[0].default_cache_behavior[0].cache_policy_id == "4135ea2d-6df8-44a3-9df3-4b5a84be39ad" && aws_cloudfront_distribution.crew[0].default_cache_behavior[0].viewer_protocol_policy == "redirect-to-https"
    error_message = "Nothing is cached, and plain http is redirected."
  }
  assert {
    condition     = contains(aws_cloudfront_distribution.crew[0].default_cache_behavior[0].allowed_methods, "POST") && contains(aws_cloudfront_distribution.crew[0].default_cache_behavior[0].allowed_methods, "DELETE")
    error_message = "The API needs every method."
  }
  assert {
    condition     = aws_cloudfront_distribution.crew[0].tags["devops-agent-crew"] == "acme-orders-pilot"
    error_message = "The deploy role may only manage a distribution with the crew tag."
  }
  assert {
    condition     = startswith(output.crew_url, "https://") && output.crew_function_url == "https://mock.lambda-url.eu-north-1.on.aws/"
    error_message = "crew_url is the CloudFront address; the function URL stays available."
  }
}

run "crew_cdn_needs_crew" {
  command = plan
  variables {
    crew_cdn_enabled = true
  }
  expect_failures = [var.crew_cdn_enabled]
}

# The runs of this file share one state, so the second of these two is an upgrade of the first.
run "deployed_with_code_fixes" {
  command = apply
  variables {
    crew_enabled       = true
    crew_admin_emails  = ["ops@acme.se"]
    github_owner       = "acme-ab"
    code_fixes_enabled = true
  }
  assert {
    condition     = aws_lambda_function.desk[0].environment[0].variables.CREW_URL == "https://mock.lambda-url.eu-north-1.on.aws/" && output.crew_url == "https://mock.lambda-url.eu-north-1.on.aws/"
    error_message = "Without CloudFront, messages link to the function URL."
  }
  assert {
    condition     = aws_iam_role.fixer[0].unique_id != ""
    error_message = "The fixer is deployed."
  }
}

run "code_fixes_turned_off_again" {
  command = plan
  variables {
    crew_enabled      = true
    crew_admin_emails = ["ops@acme.se"]
    github_owner      = "acme-ab"
  }
  assert {
    # Known in the plan only for what stays; a new one gets its id at apply.
    condition     = aws_iam_role.fixer[0].unique_id != "" && aws_lambda_function.fixer[0].invoke_arn != "" && aws_cloudwatch_event_rule.fixer_sweep[0].id != ""
    error_message = "The fixer is updated in place, not made again."
  }
}

run "help_off_by_default" {
  command = plan
  variables {
    crew_enabled      = true
    crew_admin_emails = ["ops@example.com"]
  }
  assert {
    condition = !anytrue([for st in data.aws_iam_policy_document.crew[0].statement : startswith(st.sid, "Help")]) && !anytrue([
    for k in keys(aws_lambda_function.crew[0].environment[0].variables) : startswith(k, "ASSISTANT_")])
    error_message = "Without assistant_enabled the crew room has no right and no setting for Help."
  }
}

run "help_needs_the_crew_room" {
  command = plan
  variables {
    assistant_enabled        = true
    assistant_model_id       = "eu.anthropic.claude-sonnet-5-5"
    assistant_clean_model_id = "eu.anthropic.claude-haiku-5-5"
  }
  expect_failures = [var.assistant_enabled]
}

run "help_uses_only_its_two_models" {
  command = plan
  variables {
    crew_enabled             = true
    crew_admin_emails        = ["ops@example.com"]
    assistant_enabled        = true
    assistant_model_id       = "eu.anthropic.claude-sonnet-5-5"
    assistant_clean_model_id = "eu.anthropic.claude-haiku-5-5"
    assistant_voice_region   = "eu-central-1"
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.crew[0].statement : st.sid => [sort(st.actions), sort(st.resources)] if startswith(st.sid, "Help") }) == jsonencode({
      HelpModel = [["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"], [
        "arn:aws:bedrock:eu-north-1:123456789012:inference-profile/eu.anthropic.claude-haiku-5-5",
        "arn:aws:bedrock:eu-north-1:123456789012:inference-profile/eu.anthropic.claude-sonnet-5-5",
      ]]
      HelpModelRegions = [["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"], [
        "arn:aws:bedrock:*::foundation-model/anthropic.claude-haiku-5-5",
        "arn:aws:bedrock:*::foundation-model/anthropic.claude-sonnet-5-5",
      ]]
      HelpFiles = [["s3:DeleteObject", "s3:GetObject", "s3:PutObject"], ["arn:aws:s3:::acme-orders-pilot-help-123456789012/*"]]
      HelpVoice = [["polly:SynthesizeSpeech", "transcribe:StartStreamTranscriptionWebSocket"], ["*"]]
    })
    error_message = "Help may call its two models, use its bucket and talk, and nothing more."
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.crew[0].statement : st.sid => [for c in st.condition : [c.test, c.variable, sort(c.values)]] if contains(["HelpModelRegions", "HelpVoice"], st.sid) }) == jsonencode({
      HelpModelRegions = [["StringLike", "bedrock:InferenceProfileArn", [
        "arn:aws:bedrock:eu-north-1:123456789012:inference-profile/eu.anthropic.claude-haiku-5-5",
        "arn:aws:bedrock:eu-north-1:123456789012:inference-profile/eu.anthropic.claude-sonnet-5-5",
      ]]]
      HelpVoice = [["StringEquals", "aws:RequestedRegion", ["eu-central-1"]]]
    })
    error_message = "Other Regions only through the two profiles, and voice only in its Region."
  }
  assert {
    condition = jsonencode({ for k, v in aws_lambda_function.crew[0].environment[0].variables : k => v if startswith(k, "ASSISTANT_") }) == jsonencode({
      ASSISTANT_MODEL_ID       = "eu.anthropic.claude-sonnet-5-5"
      ASSISTANT_CLEAN_MODEL_ID = "eu.anthropic.claude-haiku-5-5"
      ASSISTANT_DAILY_USD      = "5"
      ASSISTANT_VOICE_REGION   = "eu-central-1"
      ASSISTANT_BUCKET         = "acme-orders-pilot-help-123456789012"
    })
    error_message = "The crew room gets the settings of Help."
  }
}

# London runs the models itself: no profile, no other Region.
run "help_in_the_region_itself" {
  command = plan
  variables {
    aws_region               = "eu-west-2"
    crew_enabled             = true
    crew_admin_emails        = ["ops@example.com"]
    assistant_enabled        = true
    assistant_model_id       = "anthropic.claude-sonnet-5-5"
    assistant_clean_model_id = "anthropic.claude-haiku-5-5"
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.crew[0].statement : st.sid => sort(st.resources) if startswith(st.sid, "Help") }) == jsonencode({
      HelpModel = ["arn:aws:bedrock:eu-west-2::foundation-model/anthropic.claude-haiku-5-5", "arn:aws:bedrock:eu-west-2::foundation-model/anthropic.claude-sonnet-5-5"]
      HelpFiles = ["arn:aws:s3:::acme-orders-pilot-help-123456789012/*"]
    })
    error_message = "Only the two models in this Region, and no voice without a voice Region."
  }
}
