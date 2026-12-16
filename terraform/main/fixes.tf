# Code fixes: after the crew agent on a repository investigated one of its alarms,
# the fixer asks it for the change that fixes the cause and opens a pull request
# with it on that repository (src/devops_agent_lambdas/fixer.py). It never writes
# to the default branch; the repository's own checks, reviewers and pipeline decide.

locals {
  fixes_count = var.code_fixes_enabled ? 1 : 0
  fixer_name  = "${local.name_prefix}-fixer"
}

# The customer's GitHub App key (or a fine-grained token). Terraform makes the empty
# secret; the admin puts the value in (docs/ONBOARDING.md, "Code fixes"), so the
# key is never in Terraform state or CI.
resource "aws_secretsmanager_secret" "github_fixer" {
  count       = local.fixes_count
  name        = "${local.name_prefix}-github-fixer"
  description = "GitHub App key that opens fix pull requests: {\"app_id\": \"...\", \"private_key\": \"...\"}"
  # Deleted at once when code fixes are turned off, so turning them on again works;
  # the admin puts the key back.
  recovery_window_in_days = 0
}

resource "aws_iam_role" "fixer" {
  count                = local.fixes_count
  name                 = "${local.name_prefix}-fn-fixer"
  description          = "Fixer: turns a finished investigation into a fix pull request on the project's repository"
  assume_role_policy   = data.aws_iam_policy_document.lambda_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

data "aws_iam_policy_document" "fixer" {
  count = local.fixes_count
  # Only the crew's agents: read what they found and ask them for the change.
  statement {
    sid = "AskCrewAgents"
    actions = [
      "aidevops:GetBacklogTask", "aidevops:ListJournalRecords", "aidevops:ListExecutions",
      "aidevops:CreateChat", "aidevops:SendMessage",
    ]
    resources = ["arn:${local.partition}:aidevops:${var.aws_region}:${local.account_id}:agentspace/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/devops-agent-crew"
      values   = [local.name_prefix]
    }
  }
  statement {
    sid       = "Incidents"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query"]
    resources = [aws_dynamodb_table.crew[0].arn]
  }
  # Says "Fixed" for a fix merged after its alarm was already back to normal.
  statement {
    sid       = "AlarmState"
    actions   = ["cloudwatch:DescribeAlarms"]
    resources = ["*"]
  }
  statement {
    sid       = "GitHubKey"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.github_fixer[0].arn]
  }
  dynamic "statement" {
    for_each = local.slack_count == 1 ? [1] : []
    content {
      sid       = "TellTheOwnerInSlack"
      actions   = ["sns:Publish"]
      resources = [local.slack_topic_glob]
    }
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.fixer[0].arn}:*"]
  }
  statement {
    sid       = "DeadLetters"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.dlq.arn]
  }
}

resource "aws_iam_role_policy" "fixer" {
  count  = local.fixes_count
  name   = "fixer"
  role   = aws_iam_role.fixer[0].id
  policy = data.aws_iam_policy_document.fixer[0].json
}

resource "aws_cloudwatch_log_group" "fixer" {
  count             = local.fixes_count
  name              = "/aws/lambda/${local.fixer_name}"
  retention_in_days = 90
}

resource "aws_lambda_function" "fixer" {
  count            = local.fixes_count
  function_name    = local.fixer_name
  description      = "Opens a pull request with the fix the crew agent proposes after an investigation"
  role             = aws_iam_role.fixer[0].arn
  runtime          = local.lambda_runtime
  architectures    = ["arm64"]
  handler          = "devops_agent_lambdas.fixer.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  # Asking the agent for the change streams its whole answer.
  timeout     = 900
  memory_size = 512

  environment {
    variables = {
      CREW_TABLE_NAME   = aws_dynamodb_table.crew[0].name
      GITHUB_OWNER      = var.github_owner
      GITHUB_SECRET_ARN = aws_secretsmanager_secret.github_fixer[0].arn
      AUTO_MERGE        = tostring(var.code_fix_auto_merge)
      NAME_PREFIX       = local.name_prefix
      ACCOUNT_ID        = local.account_id
      LOG_LEVEL         = "INFO"
    }
  }

  dead_letter_config {
    target_arn = aws_sqs_queue.dlq.arn
  }

  depends_on = [aws_iam_role_policy.fixer, aws_cloudwatch_log_group.fixer]
}

# One try per event: a cut-off run is picked up by the hourly sweep, not run twice at once.
resource "aws_lambda_function_event_invoke_config" "fixer" {
  count                        = local.fixes_count
  function_name                = aws_lambda_function.fixer[0].function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 3600
}

# AWS DevOps Agent reports finished investigations on the default bus.
resource "aws_cloudwatch_event_rule" "fixer_investigations" {
  count       = local.fixes_count
  name        = "${local.name_prefix}-investigation-to-fix"
  state       = "ENABLED"
  description = "Finished AWS DevOps Agent investigations; the fixer keeps those of a project's alarm"
  event_pattern = jsonencode({
    source        = ["aws.aidevops"]
    "detail-type" = ["Investigation Completed", "Investigation Failed", "Investigation Timed Out", "Investigation Cancelled"]
  })
}

# An alarm back to OK: if its fix was merged, the owner hears "Fixed".
resource "aws_cloudwatch_event_rule" "fixer_alarm_ok" {
  count       = local.fixes_count
  name        = "${local.name_prefix}-alarm-ok-to-fix"
  state       = "ENABLED"
  description = "Alarms back to OK; the fixer tells the owner when its fix was merged"
  event_pattern = jsonencode({
    source        = ["aws.cloudwatch"]
    "detail-type" = ["CloudWatch Alarm State Change"]
    detail        = { state = { value = ["OK"] }, previousState = { value = ["ALARM"] } }
  })
}

# Backstop for missed events and runs cut off midway.
resource "aws_cloudwatch_event_rule" "fixer_sweep" {
  count               = local.fixes_count
  name                = "${local.name_prefix}-fix-sweep"
  state               = "ENABLED"
  description         = "Hourly: finished investigations whose event never arrived"
  schedule_expression = "rate(1 hour)"
}

locals {
  fixer_rules = {
    investigations = { name = one(aws_cloudwatch_event_rule.fixer_investigations[*].name), arn = one(aws_cloudwatch_event_rule.fixer_investigations[*].arn) }
    alarm_ok       = { name = one(aws_cloudwatch_event_rule.fixer_alarm_ok[*].name), arn = one(aws_cloudwatch_event_rule.fixer_alarm_ok[*].arn) }
    sweep          = { name = one(aws_cloudwatch_event_rule.fixer_sweep[*].name), arn = one(aws_cloudwatch_event_rule.fixer_sweep[*].arn) }
  }
}

resource "aws_cloudwatch_event_target" "fixer" {
  for_each = var.code_fixes_enabled ? toset(["investigations", "alarm_ok", "sweep"]) : toset([])
  rule     = local.fixer_rules[each.key].name
  arn      = aws_lambda_function.fixer[0].arn
  retry_policy {
    maximum_retry_attempts       = 8
    maximum_event_age_in_seconds = 3600
  }
  dead_letter_config {
    arn = aws_sqs_queue.dlq.arn
  }
}

resource "aws_lambda_permission" "fixer" {
  for_each      = var.code_fixes_enabled ? toset(["investigations", "alarm_ok", "sweep"]) : toset([])
  statement_id  = "AllowEventBridge-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.fixer[0].function_name
  principal     = "events.amazonaws.com"
  source_arn    = local.fixer_rules[each.key].arn
}

# Covers both a crashed run and an hourly sweep that could not handle every open fix.
resource "aws_cloudwatch_metric_alarm" "fixer_errors" {
  count               = local.fixes_count
  alarm_name          = "${local.fixer_name}-errors"
  alarm_description   = "The fixer failed: an investigation may not get its fix pull request, or a merged fix may not be reported."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.fixer[0].function_name }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}
