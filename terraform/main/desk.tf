# -----------------------------------------------------------------------------
# The desk (with the crew room, CREW_ENABLED in project.env): the one Lambda that
# starts investigations and sends messages (src/devops_agent_lambdas/desk.py).
#
#   alarm-trigger, fixer, disk, crew ── a case and its jobs ──► DynamoDB "crew"
#            └── invoke ──► desk ◄── every minute (finds jobs a lost call left, reads tickets)
#                            └──► AWS DevOps Agent, Slack, Teams, e-mail, ServiceNow, Jira
#
# Only the desk may send messages about cases and read the Teams, ServiceNow and Jira secrets.
# -----------------------------------------------------------------------------

locals {
  desk_name = "${local.name_prefix}-desk"
  desk_arn  = "arn:${local.partition}:lambda:${var.aws_region}:${local.account_id}:function:${local.desk_name}"
  # What cases.py needs in every Lambda that changes a case. A transaction is made of these;
  # the permissions boundary has no ConditionCheckItem and no BatchGetItem.
  case_table_actions = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query"]
  # The Lambda that changes a case also decides where its message goes, so these are the same
  # everywhere. Empty without the crew room: nothing changes there.
  case_env = { for k, v in {
    DESK_FUNCTION_NAME = local.desk_name
    SERVICENOW_MODE    = var.servicenow_mode
    ALERT_EMAILS_SET   = tostring(length(var.alert_emails) > 0)
  } : k => v if var.crew_enabled }
  secret_arn = "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:${local.name_prefix}"
}

resource "aws_iam_role" "desk" {
  count                = local.crew_count
  name                 = "${local.name_prefix}-fn-desk"
  description          = "Desk: starts the investigation of every case and sends its messages"
  assume_role_policy   = data.aws_iam_policy_document.lambda_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

data "aws_iam_policy_document" "desk" {
  count = local.crew_count
  statement {
    sid       = "StartInvestigations"
    actions   = ["aidevops:CreateBacklogTask", "aidevops:ListBacklogTasks"]
    resources = [local.agentspace_arn]
  }
  # A project's alarm or ticket goes to its agent's own Agent Space (only spaces this
  # project's crew room made).
  statement {
    sid       = "StartInvestigationsForCrewAgents"
    actions   = ["aidevops:CreateBacklogTask", "aidevops:ListBacklogTasks"]
    resources = ["arn:${local.partition}:aidevops:${var.aws_region}:${local.account_id}:agentspace/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/devops-agent-crew"
      values   = [local.name_prefix]
    }
  }
  # tag:GetResources knows no Auto Scaling groups, so their tags are read on their own.
  statement {
    sid       = "FindTheProject"
    actions   = ["cloudwatch:DescribeAlarms", "cloudwatch:ListTagsForResource", "tag:GetResources", "autoscaling:DescribeTags"]
    resources = ["*"]
  }
  statement {
    sid       = "Cases"
    actions   = local.case_table_actions
    resources = [aws_dynamodb_table.crew[0].arn]
  }
  # A finished start job wakes the next run, for its message.
  statement {
    sid       = "WakeTheDesk"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.desk_arn]
  }
  statement {
    sid       = "SendMessages"
    actions   = ["sns:Publish"]
    resources = concat([aws_sns_topic.alerts.arn], local.slack_count == 1 ? [local.slack_topic_glob] : [])
  }
  # A Teams link is a password: the crew room stores one per project and one default. Jira is
  # connected in the crew room alone, without a setting, so the desk may always look for its sign-in.
  statement {
    sid     = "ReadTeamsAndServiceNowSecrets"
    actions = ["secretsmanager:GetSecretValue"]
    resources = concat(["${local.secret_arn}-crew-teams-*", "${local.secret_arn}-crew-jira-*"],
    var.servicenow_mode != "off" ? ["${local.secret_arn}-crew-servicenow-*"] : [])
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.desk[0].arn}:*"]
  }
}

resource "aws_iam_role_policy" "desk" {
  count  = local.crew_count
  name   = "desk"
  role   = aws_iam_role.desk[0].id
  policy = data.aws_iam_policy_document.desk[0].json
}

resource "aws_cloudwatch_log_group" "desk" {
  count             = local.crew_count
  name              = "/aws/lambda/${local.desk_name}"
  retention_in_days = 90
}

resource "aws_lambda_function" "desk" {
  count            = local.crew_count
  function_name    = local.desk_name
  description      = "Starts the investigation of every case and sends its messages"
  role             = aws_iam_role.desk[0].arn
  runtime          = local.lambda_runtime
  architectures    = ["arm64"]
  handler          = "devops_agent_lambdas.desk.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 300
  memory_size      = 512

  environment {
    variables = merge({
      CREW_TABLE_NAME            = aws_dynamodb_table.crew[0].name
      NAME_PREFIX                = local.name_prefix
      ACCOUNT_ID                 = local.account_id
      PROJECT_TAG_KEY            = var.project_tag_key
      ALARM_NAME_PREFIXES        = join(",", var.alarm_name_prefixes)
      CODE_FIXES_ENABLED         = tostring(var.code_fixes_enabled)
      AGENT_SPACE_ID             = local.agentspace_id
      ASSOCIATION_ID             = awscc_devopsagent_association.monitor.association_id
      INVESTIGATION_PRIORITY     = var.investigation_priority
      ALERTS_TOPIC_ARN           = aws_sns_topic.alerts.arn
      MAX_INVESTIGATIONS_PER_DAY = tostring(var.max_investigations_per_day)
      GITHUB_OWNER               = var.github_owner
      CREW_URL                   = local.crew_url # messages link to the case
      LOG_LEVEL                  = "INFO"
    }, local.case_env)
  }

  depends_on = [aws_iam_role_policy.desk, aws_cloudwatch_log_group.desk]
}

# Never retried: the jobs are in the table and the next minute's run finds them.
resource "aws_lambda_function_event_invoke_config" "desk" {
  count                        = local.crew_count
  function_name                = aws_lambda_function.desk[0].function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 300
}

resource "aws_cloudwatch_event_rule" "desk" {
  count               = local.crew_count
  name                = "${local.name_prefix}-desk-every-minute"
  state               = "ENABLED"
  description         = "Every minute: jobs that are due, and new ServiceNow tickets"
  schedule_expression = "rate(1 minute)"
}

# No dead-letter queue: the next minute does the same work, and a missed minute left in the
# queue would hold the automation-failures alarm in ALARM. desk_silent notices when it stops.
resource "aws_cloudwatch_event_target" "desk" {
  count = local.crew_count
  rule  = aws_cloudwatch_event_rule.desk[0].name
  arn   = aws_lambda_function.desk[0].arn
  retry_policy {
    maximum_retry_attempts       = 0
    maximum_event_age_in_seconds = 60
  }
}

resource "aws_lambda_permission" "desk" {
  count         = local.crew_count
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.desk[0].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.desk[0].arn
}

# --- Alarms on the desk itself ---------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "desk_errors" {
  count               = local.crew_count
  alarm_name          = "${local.desk_name}-errors"
  alarm_description   = "A message about an alarm or ticket could not be sent, or ServiceNow could not be read for 15 minutes. The crew room shows which case in red."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.desk[0].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# Time for the first runs to show up in the metric: without them the alarm below would
# start in ALARM and send an e-mail after every first deploy.
resource "time_sleep" "desk_first_runs" {
  count           = local.crew_count
  create_duration = "180s"
  depends_on      = [aws_cloudwatch_event_target.desk, aws_lambda_permission.desk]
}

resource "aws_cloudwatch_metric_alarm" "desk_silent" {
  count               = local.crew_count
  alarm_name          = "${local.desk_name}-silent"
  alarm_description   = "The desk has not run for 30 minutes, so no alarm or ticket is investigated and nobody is told. Check the rule ${local.name_prefix}-desk-every-minute and the Lambda limit of this account."
  namespace           = "AWS/Lambda"
  metric_name         = "Invocations"
  dimensions          = { FunctionName = aws_lambda_function.desk[0].function_name }
  statistic           = "Sum"
  period              = 600
  evaluation_periods  = 3
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  depends_on          = [time_sleep.desk_first_runs]
}

# The alert e-mail is the last way to reach a person. The Slack topics are made by the crew
# room, so Terraform cannot watch those.
resource "aws_cloudwatch_metric_alarm" "alerts_not_sent" {
  count               = local.crew_count
  alarm_name          = "${local.name_prefix}-alerts-not-sent"
  alarm_description   = "Amazon SNS could not send an alert e-mail to at least one address in ALERT_EMAILS."
  namespace           = "AWS/SNS"
  metric_name         = "NumberOfNotificationsFailed"
  dimensions          = { TopicName = aws_sns_topic.alerts.name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}
