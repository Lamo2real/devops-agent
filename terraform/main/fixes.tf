# Code fixes: after the crew agent on a repository investigated one of its alarms,
# the fixer asks it for the change that fixes the cause and opens a pull request
# with it on that repository (src/devops_agent_lambdas/fixer.py). It never writes
# to the default branch; the repository's own checks, reviewers and pipeline decide.
#
# The fixer handles the end of every investigation, so it is there whenever the crew room
# is on. Without code fixes it has no GitHub key and hands what was found to a person.

locals {
  fixes_count = var.code_fixes_enabled ? 1 : 0
  fixer_name  = "${local.name_prefix}-fixer"
}

# The customer's GitHub App key (or a fine-grained token); the crew room reads it too,
# to list private repositories (terraform/main/crew.tf). Terraform makes the empty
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
  count                = local.crew_count
  name                 = "${local.name_prefix}-fn-fixer"
  description          = "Fixer: turns a finished investigation into a fix pull request on the project's repository"
  assume_role_policy   = data.aws_iam_policy_document.lambda_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

data "aws_iam_policy_document" "fixer" {
  count = local.crew_count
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
  # Alarms without a project are investigated in the main Agent Space: read what it found.
  statement {
    sid       = "ReadMainInvestigations"
    actions   = ["aidevops:GetBacklogTask", "aidevops:ListJournalRecords", "aidevops:ListExecutions"]
    resources = [local.agentspace_arn]
  }
  statement {
    sid       = "Cases"
    actions   = local.case_table_actions
    resources = [aws_dynamodb_table.crew[0].arn]
  }
  statement {
    sid       = "WakeTheDesk"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.desk_arn]
  }
  # The model a person chose for the agent (models.tf) writes the change.
  dynamic "statement" {
    for_each = local.models_count == 1 ? [1] : []
    content {
      sid       = "AskTheChosenModel"
      actions   = ["lambda:InvokeFunction"]
      resources = [local.model_arn]
    }
  }
  # Says "Fixed" for a fix merged after its alarm was already back to normal.
  statement {
    sid       = "AlarmState"
    actions   = ["cloudwatch:DescribeAlarms"]
    resources = ["*"]
  }
  dynamic "statement" {
    for_each = local.fixes_count == 1 ? [1] : []
    content {
      sid       = "GitHubKey"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = [aws_secretsmanager_secret.github_fixer[0].arn]
    }
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.fixer[0].arn}:*"]
  }
}

resource "aws_iam_role_policy" "fixer" {
  count  = local.crew_count
  name   = "fixer"
  role   = aws_iam_role.fixer[0].id
  policy = data.aws_iam_policy_document.fixer[0].json
}

resource "aws_cloudwatch_log_group" "fixer" {
  count             = local.crew_count
  name              = "/aws/lambda/${local.fixer_name}"
  retention_in_days = 90
}

resource "aws_lambda_function" "fixer" {
  count            = local.crew_count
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
    variables = merge({
      CREW_TABLE_NAME    = aws_dynamodb_table.crew[0].name
      GITHUB_OWNER       = var.github_owner
      GITHUB_SECRET_ARN  = local.fixes_count == 1 ? aws_secretsmanager_secret.github_fixer[0].arn : ""
      CODE_FIXES_ENABLED = tostring(var.code_fixes_enabled)
      AUTO_MERGE         = tostring(var.code_fix_auto_merge)
      NAME_PREFIX        = local.name_prefix
      ACCOUNT_ID         = local.account_id
      LOG_LEVEL          = "INFO"
    }, local.case_env, local.models_count == 1 ? { MODEL_FUNCTION_NAME = local.model_name } : {})
  }

  depends_on = [aws_iam_role_policy.fixer, aws_cloudwatch_log_group.fixer]
}

# One try per event and no dead-letter queue: the sweep picks up any failed or cut-off
# run, and a failure shows on the fixer's own errors alarm, not on the automation one.
resource "aws_lambda_function_event_invoke_config" "fixer" {
  count                        = local.crew_count
  function_name                = aws_lambda_function.fixer[0].function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 3600
}

# AWS DevOps Agent reports finished investigations on the default bus.
resource "aws_cloudwatch_event_rule" "fixer_investigations" {
  count       = local.crew_count
  name        = "${local.name_prefix}-investigation-to-fix"
  state       = "ENABLED"
  description = "Ended, joined and skipped AWS DevOps Agent investigations; the fixer keeps those of a case"
  event_pattern = jsonencode({
    source = ["aws.aidevops"]
    "detail-type" = ["Investigation Completed", "Investigation Failed", "Investigation Timed Out", "Investigation Cancelled",
    "Investigation Linked", "Investigation Skipped"]
  })
}

# An alarm back to OK, also by way of INSUFFICIENT_DATA: its case may be fixed or settled.
resource "aws_cloudwatch_event_rule" "fixer_alarm_ok" {
  count       = local.crew_count
  name        = "${local.name_prefix}-alarm-ok-to-fix"
  state       = "ENABLED"
  description = "Alarms back to OK; the fixer updates their cases"
  event_pattern = jsonencode({
    source        = ["aws.cloudwatch"]
    "detail-type" = ["CloudWatch Alarm State Change"]
    detail        = { state = { value = ["OK"] }, previousState = { value = ["ALARM", "INSUFFICIENT_DATA"] } }
  })
}

# Backstop for missed events and runs cut off midway, and the time limits of every case.
resource "aws_cloudwatch_event_rule" "fixer_sweep" {
  count               = local.crew_count
  name                = "${local.name_prefix}-fix-sweep"
  state               = "ENABLED"
  description         = "Every 15 minutes: time limits of cases, and investigations whose event never arrived"
  schedule_expression = "rate(15 minutes)"
}

# "Pause the agent" and a project's own choice are only stored. This takes auto-merge back from
# open fixes within a minute, and does nothing when there is none to stop.
resource "aws_cloudwatch_event_rule" "fixer_switches" {
  count               = local.crew_count
  name                = "${local.name_prefix}-fix-switches"
  state               = "ENABLED"
  description         = "Every minute: no fix goes live by itself after a pause, or when its project no longer allows it"
  schedule_expression = "rate(1 minute)"
}

locals {
  fixer_rules = {
    for key, rule in {
      investigations = aws_cloudwatch_event_rule.fixer_investigations
      alarm_ok       = aws_cloudwatch_event_rule.fixer_alarm_ok
      sweep          = aws_cloudwatch_event_rule.fixer_sweep
      switches       = aws_cloudwatch_event_rule.fixer_switches
    } : key => { name = one(rule[*].name), arn = one(rule[*].arn) }
  }
}

resource "aws_cloudwatch_event_target" "fixer" {
  for_each = var.crew_enabled ? toset(["investigations", "alarm_ok", "sweep", "switches"]) : toset([])
  rule     = local.fixer_rules[each.key].name
  arn      = aws_lambda_function.fixer[0].arn
  input    = each.key == "switches" ? jsonencode({ check = "switches" }) : null
  retry_policy {
    maximum_retry_attempts       = 8
    maximum_event_age_in_seconds = 3600
  }
  dead_letter_config {
    arn = aws_sqs_queue.dlq.arn
  }
}

resource "aws_lambda_permission" "fixer" {
  for_each      = var.crew_enabled ? toset(["investigations", "alarm_ok", "sweep", "switches"]) : toset([])
  statement_id  = "AllowEventBridge-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.fixer[0].function_name
  principal     = "events.amazonaws.com"
  source_arn    = local.fixer_rules[each.key].arn
}

# Covers both a crashed run and a sweep that could not handle every open case.
resource "aws_cloudwatch_metric_alarm" "fixer_errors" {
  count               = local.crew_count
  alarm_name          = "${local.fixer_name}-errors"
  alarm_description   = "The fixer failed: what an investigation found, its fix or a merged fix may not be reported."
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
