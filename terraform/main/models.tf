# -----------------------------------------------------------------------------
# A model of the customer's choice for an agent (MODEL_CHOICE_ENABLED in project.env, off by
# default; needs the crew room). It chats and drafts code fixes. AWS's agent keeps investigating.
#
#   crew (chat) ───┐
#   fixer (draft) ─┼─► model ──► Amazon Bedrock
#   once a day ────┘     ├─ as DevOpsAgentRole-Reader ──► alarms, metrics, logs, settings (read only)
#                        └─► code-reader ──► GitHub (list and read files, nothing else)
#
# Only "model" may call Amazon Bedrock with a model an agent uses, and it can read no secret. The
# GitHub key is in "code-reader", where no model runs. The bootstrap stack must allow both rights
# (docs/ONBOARDING.md); until then AWS refuses the calls and the crew room says so.
# -----------------------------------------------------------------------------

locals {
  models_count      = var.crew_enabled && var.model_choice_enabled ? 1 : 0
  code_reader_count = local.models_count == 1 && local.fixes_count == 1 ? 1 : 0 # needs the GitHub key

  model_name       = "${local.name_prefix}-model"
  model_arn        = "arn:${local.partition}:lambda:${var.aws_region}:${local.account_id}:function:${local.model_name}"
  code_reader_name = "${local.name_prefix}-code-reader"
  code_reader_arn  = "arn:${local.partition}:lambda:${var.aws_region}:${local.account_id}:function:${local.code_reader_name}"
  model_metrics    = "DevOpsAgent/Models"

  # All a model can look at in this account (src/devops_agent_lambdas/model_tools.py).
  reader_actions = [
    "autoscaling:DescribeAutoScalingGroups",
    "cloudtrail:LookupEvents",
    "cloudwatch:DescribeAlarmHistory",
    "cloudwatch:DescribeAlarms",
    "cloudwatch:GetMetricData",
    "cloudwatch:ListMetrics",
    "dynamodb:DescribeTable",
    "ec2:DescribeInstances",
    "ec2:DescribeVolumes",
    "ecs:DescribeServices",
    "ecs:DescribeTaskDefinition",
    "elasticache:DescribeCacheClusters",
    "elasticloadbalancing:DescribeLoadBalancers",
    "elasticloadbalancing:DescribeTargetGroups",
    "elasticloadbalancing:DescribeTargetHealth",
    "lambda:GetFunctionConfiguration",
    "logs:DescribeLogGroups",
    "logs:GetQueryResults",
    "logs:StartQuery",
    "logs:StopQuery",
    "rds:DescribeDBClusters",
    "rds:DescribeDBInstances",
    "sqs:GetQueueAttributes",
    "sqs:GetQueueUrl",
    "tag:GetResources",
  ]
}

# --- Lambda: model ---------------------------------------------------------------------

resource "aws_iam_role" "model" {
  count                = local.models_count
  name                 = "${local.name_prefix}-fn-model"
  description          = "Model: chats and drafts fixes with the Amazon Bedrock model chosen for an agent"
  assume_role_policy   = data.aws_iam_policy_document.lambda_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

data "aws_iam_policy_document" "model" {
  count = local.models_count
  statement {
    sid = "ListModels"
    actions = [
      "bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles", "bedrock:GetInferenceProfile",
      "bedrock:GetFoundationModelAvailability",
    ]
    resources = ["*"]
  }
  # People choose from the live list, so no model can be named here. Converse needs this right too.
  statement {
    sid       = "CallModels"
    actions   = ["bedrock:InvokeModel"]
    resources = ["*"]
  }
  # A global profile sends the call to any Region in the world. AWS checks such a call against the
  # profile, and against the model with "unspecified" as its Region: both are refused.
  dynamic "statement" {
    for_each = var.models_allow_global ? [] : [1]
    content {
      sid       = "NoGlobalProfile"
      effect    = "Deny"
      actions   = ["bedrock:InvokeModel"]
      resources = ["arn:${local.partition}:bedrock:*:*:inference-profile/global.*"]
    }
  }
  dynamic "statement" {
    for_each = var.models_allow_global ? [] : [1]
    content {
      sid       = "NoGlobalModel"
      effect    = "Deny"
      actions   = ["bedrock:InvokeModel"]
      resources = ["*"]
      condition {
        test     = "StringEquals"
        variable = "aws:RequestedRegion"
        values   = ["unspecified"]
      }
    }
  }
  statement {
    sid       = "ReadAsReader"
    actions   = ["sts:AssumeRole"]
    resources = [aws_iam_role.reader[0].arn]
  }
  statement {
    sid       = "Cases"
    actions   = local.case_table_actions
    resources = [aws_dynamodb_table.crew[0].arn]
  }
  # The desk sends its messages; the code reader gives it files of the agent's own project.
  statement {
    sid       = "Invoke"
    actions   = ["lambda:InvokeFunction"]
    resources = concat([local.desk_arn], local.code_reader_count == 1 ? [local.code_reader_arn] : [])
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.model[0].arn}:*"]
  }
}

resource "aws_iam_role_policy" "model" {
  count  = local.models_count
  name   = "model"
  role   = aws_iam_role.model[0].id
  policy = data.aws_iam_policy_document.model[0].json
}

resource "aws_cloudwatch_log_group" "model" {
  count             = local.models_count
  name              = "/aws/lambda/${local.model_name}"
  retention_in_days = 90
}

resource "aws_lambda_function" "model" {
  count            = local.models_count
  function_name    = local.model_name
  description      = "Chats and drafts fixes with the Amazon Bedrock model chosen for an agent"
  role             = aws_iam_role.model[0].arn
  runtime          = local.lambda_runtime
  architectures    = ["arm64"]
  handler          = "devops_agent_lambdas.model_lambda.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 900
  memory_size      = 512

  environment {
    variables = merge({
      CREW_TABLE_NAME           = aws_dynamodb_table.crew[0].name
      NAME_PREFIX               = local.name_prefix
      ACCOUNT_ID                = local.account_id
      PROJECT_TAG_KEY           = var.project_tag_key
      MODELS_ALLOW_GLOBAL       = tostring(var.models_allow_global)
      MODEL_TOKENS_PER_DAY      = tostring(var.model_tokens_per_day)
      MODEL_REVIEW_PROJECT_ID   = var.model_review_project_id
      READER_ROLE_ARN           = aws_iam_role.reader[0].arn
      CODE_READER_FUNCTION_NAME = local.code_reader_count == 1 ? local.code_reader_name : ""
      LOG_LEVEL                 = "INFO"
    }, local.case_env)
  }

  depends_on = [aws_iam_role_policy.model, aws_cloudwatch_log_group.model]
}

# A call that is paid for is never made twice by itself.
resource "aws_lambda_function_event_invoke_config" "model" {
  count                        = local.models_count
  function_name                = aws_lambda_function.model[0].function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 300
}

# --- What a model may look at -------------------------------------------------------------

data "aws_iam_policy_document" "reader_trust" {
  count = local.models_count
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.model[0].arn]
    }
  }
}

resource "aws_iam_role" "reader" {
  count                = local.models_count
  name                 = "DevOpsAgentRole-Reader-${local.name_prefix}"
  description          = "What a chosen model may look at in this account, read only (${local.name_prefix})"
  assume_role_policy   = data.aws_iam_policy_document.reader_trust[0].json
  permissions_boundary = local.agent_boundary_arn
}

data "aws_iam_policy_document" "reader" {
  count = local.models_count
  statement {
    sid       = "LookOnly"
    actions   = local.reader_actions
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "reader" {
  count  = local.models_count
  name   = "reader"
  role   = aws_iam_role.reader[0].id
  policy = data.aws_iam_policy_document.reader[0].json
}

# --- Lambda: code reader (only with code fixes, which bring the GitHub key) ------------------

resource "aws_iam_role" "code_reader" {
  count                = local.code_reader_count
  name                 = "${local.name_prefix}-fn-code-reader"
  description          = "Code reader: lists and reads files of an agent's project on GitHub"
  assume_role_policy   = data.aws_iam_policy_document.lambda_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

data "aws_iam_policy_document" "code_reader" {
  count = local.code_reader_count
  statement {
    sid       = "GitHubKey"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.github_fixer[0].arn]
  }
  statement {
    sid       = "FindTheProject"
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.crew[0].arn]
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.code_reader[0].arn}:*"]
  }
}

resource "aws_iam_role_policy" "code_reader" {
  count  = local.code_reader_count
  name   = "code-reader"
  role   = aws_iam_role.code_reader[0].id
  policy = data.aws_iam_policy_document.code_reader[0].json
}

resource "aws_cloudwatch_log_group" "code_reader" {
  count             = local.code_reader_count
  name              = "/aws/lambda/${local.code_reader_name}"
  retention_in_days = 90
}

resource "aws_lambda_function" "code_reader" {
  count            = local.code_reader_count
  function_name    = local.code_reader_name
  description      = "Lists and reads files of an agent's project on GitHub, nothing else"
  role             = aws_iam_role.code_reader[0].arn
  runtime          = local.lambda_runtime
  architectures    = ["arm64"]
  handler          = "devops_agent_lambdas.code_reader.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 60
  memory_size      = 256

  environment {
    variables = {
      CREW_TABLE_NAME   = aws_dynamodb_table.crew[0].name
      GITHUB_OWNER      = var.github_owner
      GITHUB_SECRET_ARN = aws_secretsmanager_secret.github_fixer[0].arn
      LOG_LEVEL         = "INFO"
    }
  }

  depends_on = [aws_iam_role_policy.code_reader, aws_cloudwatch_log_group.code_reader]
}

resource "aws_lambda_function_event_invoke_config" "code_reader" {
  count                        = local.code_reader_count
  function_name                = aws_lambda_function.code_reader[0].function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 300
}

# --- Once a day: the list of models, and whether the chosen ones still work -------------------

resource "aws_cloudwatch_event_rule" "models_daily" {
  count               = local.models_count
  name                = "${local.name_prefix}-models-daily"
  state               = "ENABLED"
  description         = "Every day: refreshes the list of models and checks those that agents use"
  schedule_expression = "rate(1 day)"
}

resource "aws_cloudwatch_event_target" "models_daily" {
  count = local.models_count
  rule  = aws_cloudwatch_event_rule.models_daily[0].name
  arn   = aws_lambda_function.model[0].arn
  input = jsonencode({ daily = true })
  retry_policy {
    maximum_retry_attempts       = 8
    maximum_event_age_in_seconds = 3600
  }
  dead_letter_config {
    arn = aws_sqs_queue.dlq.arn
  }
}

resource "aws_lambda_permission" "models_daily" {
  count         = local.models_count
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.model[0].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.models_daily[0].arn
}

# --- Alarms ------------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "model_errors" {
  count               = local.models_count
  alarm_name          = "${local.model_name}-errors"
  alarm_description   = "The Lambda that runs the chosen models failed, so a chat answer or the daily check of the models may be missing."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.model[0].function_name }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "code_reader_errors" {
  count               = local.code_reader_count
  alarm_name          = "${local.code_reader_name}-errors"
  alarm_description   = "The Lambda that reads code for the chosen models failed, so they answer without the code."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.code_reader[0].function_name }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# An answer that ends without a result is no Lambda error, so the Lambda counts those itself.
resource "aws_cloudwatch_metric_alarm" "model_failures" {
  count               = local.models_count
  alarm_name          = "${local.model_name}-failures"
  alarm_description   = "A chosen model could not answer three times or more within an hour. The crew room shows which model, and what to do."
  namespace           = local.model_metrics
  metric_name         = "Failures"
  dimensions          = { Deployment = local.name_prefix }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 3
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "model_tokens" {
  count               = local.models_count
  alarm_name          = "${local.model_name}-tokens"
  alarm_description   = "The chosen models used 80% or more of MODEL_TOKENS_PER_DAY (${var.model_tokens_per_day} counted tokens) within a day. At the limit they stop until the next day (UTC), and AWS's agent writes the fixes."
  namespace           = local.model_metrics
  metric_name         = "CountedTokens"
  dimensions          = { Deployment = local.name_prefix }
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = var.model_tokens_per_day * 0.8
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}
