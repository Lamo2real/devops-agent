# -----------------------------------------------------------------------------
# Crew room (optional, CREW_ENABLED in project.env): a hosted web app where a
# signed-in operator recruits agents, equips them with skills, drags them onto
# GitHub repositories and talks to them.
#
#   browser ── HTTPS ──► Lambda function URL "crew" ──► AWS DevOps Agent API
#                │                  │                    (one Agent Space per agent)
#                │                  └──► DynamoDB table "crew" (board, chats)
#                └── sign-in ──► Cognito user pool (admin-created users, TOTP MFA)
#
# Agents are created live by the app through the AWS API, not by Terraform.
# Every Agent Space it creates carries the tag devops-agent-crew=<prefix> and
# scripts/destroy.sh removes them before the stack is destroyed, together with
# the secrets the app makes (<prefix>-crew-*, same tag): webhooks, Teams links and
# the ServiceNow and Jira sign-ins.
# -----------------------------------------------------------------------------

locals {
  crew_count = var.crew_enabled ? 1 : 0
  # People choose their Slack workspace in the crew room, so what Slack needs is always there.
  slack_count = local.crew_count
  # One SNS topic per owner channel, made by the crew app; Amazon Q posts what lands on it.
  slack_topic_glob   = "arn:${local.partition}:sns:${var.aws_region}:${local.account_id}:${local.name_prefix}-slack-*"
  crew_function_name = "${local.name_prefix}-crew"
  crew_function_arn  = "arn:${local.partition}:lambda:${var.aws_region}:${local.account_id}:function:${local.crew_function_name}"
  # Secrets the crew app makes itself: webhooks (one per agent and one for GitHub), Teams
  # links and the ServiceNow and Jira sign-ins.
  crew_secret_glob = "arn:${local.partition}:secretsmanager:${var.aws_region}:${local.account_id}:secret:${local.name_prefix}-crew-*"
  # Help. The bootstrap stack makes the bucket, with this name.
  help_bucket = "${local.name_prefix}-help-${local.account_id}"
  help_models = var.assistant_enabled ? distinct([var.assistant_model_id, var.assistant_clean_model_id]) : []
  # A bare model id runs in this Region. Any other is an inference profile, which passes the call on to a
  # Region of its own choice, so it needs the model there as well.
  help_in_region    = [for id in local.help_models : id if startswith(id, "anthropic.")]
  help_profiles     = [for id in local.help_models : id if !startswith(id, "anthropic.")]
  help_profile_arns = [for id in local.help_profiles : "arn:${local.partition}:bedrock:${var.aws_region}:${local.account_id}:inference-profile/${id}"]
}

# --- Board storage ------------------------------------------------------------------

resource "aws_dynamodb_table" "crew" {
  count        = local.crew_count
  name         = "${local.name_prefix}-crew"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"
  range_key    = "sk"

  attribute {
    name = "pk"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }

  # Chat lines expire on their own (attribute set by the app).
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled = true
  }
}

# --- Sign-in -----------------------------------------------------------------------

resource "aws_cognito_user_pool" "crew" {
  count               = local.crew_count
  name                = "${local.name_prefix}-crew"
  username_attributes = ["email"]
  # Required by Cognito for attributes_require_verification_before_update below.
  auto_verified_attributes = ["email"]
  mfa_configuration        = "ON"
  deletion_protection      = "INACTIVE"
  # The deploy role may only manage pools carrying this tag (bootstrap stack).
  tags = { "devops-agent-crew" = local.name_prefix }

  # E-mail addresses are not case sensitive; changing this later replaces the pool.
  username_configuration {
    case_sensitive = false
  }

  # A changed e-mail stays unverified until confirmed; the app only trusts verified ones.
  user_attribute_update_settings {
    attributes_require_verification_before_update = ["email"]
  }

  software_token_mfa_configuration {
    enabled = true
  }

  # Only the operators listed in CREW_ADMIN_EMAILS can sign in.
  admin_create_user_config {
    allow_admin_create_user_only = true
    invite_message_template {
      email_subject = "Your crew room account (${local.name_prefix})"
      email_message = "You have been added to the ${local.name_prefix} crew room. User name: {username}  Temporary password: {####}  Ask whoever set up the crew room for its address (it is at the top of every green deploy run in GitHub Actions). Sign in there with this e-mail address and the temporary password, then choose your own password and scan the picture with an authenticator app."
      sms_message   = "Crew room user {username}, temporary password {####}"
    }
  }

  password_policy {
    minimum_length                   = 12
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = false
    temporary_password_validity_days = 7
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
}

resource "aws_cognito_user_pool_client" "crew" {
  count        = local.crew_count
  name         = "${local.name_prefix}-crew-web"
  user_pool_id = aws_cognito_user_pool.crew[0].id
  # A browser app cannot keep a secret.
  generate_secret                      = false
  explicit_auth_flows                  = ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  prevent_user_existence_errors        = "ENABLED"
  enable_token_revocation              = true
  allowed_oauth_flows_user_pool_client = false
  access_token_validity                = 60
  id_token_validity                    = 60
  refresh_token_validity               = 7
  # Minutes for each sign-in step. A first sign-in includes installing an
  # authenticator app and scanning its QR code; 15 is Cognito's maximum.
  auth_session_validity = 15
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }
}

resource "aws_cognito_user" "crew" {
  for_each     = var.crew_enabled ? toset(var.crew_admin_emails) : toset([])
  user_pool_id = aws_cognito_user_pool.crew[0].id
  username     = each.value
  attributes = {
    email          = each.value
    email_verified = true
  }
  desired_delivery_mediums = ["EMAIL"]

  lifecycle {
    # Cognito owns the password and status after the invitation.
    ignore_changes = [password, temporary_password]
  }
}

# --- App -----------------------------------------------------------------------

resource "aws_iam_role" "crew" {
  count                = local.crew_count
  name                 = "${local.name_prefix}-fn-crew"
  description          = "Crew room app: manages the agents (Agent Spaces) an operator recruits"
  assume_role_policy   = data.aws_iam_policy_document.lambda_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

data "aws_iam_policy_document" "crew" {
  count = local.crew_count
  # New agents must carry the crew tag...
  statement {
    sid       = "RecruitCrewAgents"
    actions   = ["aidevops:CreateAgentSpace", "aidevops:TagResource"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/devops-agent-crew"
      values   = [local.name_prefix]
    }
  }
  # ...and only agents with that tag can be changed, deleted or talked to,
  # which keeps the app to its own. It can set the tag itself (creating an agent needs
  # that), so this does not protect other Agent Spaces from a compromised app.
  statement {
    sid = "ManageCrewAgents"
    actions = [
      "aidevops:DeleteAgentSpace", "aidevops:EnableOperatorApp",
      "aidevops:AssociateService", "aidevops:DisassociateService", "aidevops:UpdateAssociation",
      "aidevops:CreateAsset", "aidevops:UpdateAsset", "aidevops:DeleteAsset",
      "aidevops:CreateChat", "aidevops:SendMessage",
    ]
    resources = ["arn:${local.partition}:aidevops:${var.aws_region}:${local.account_id}:agentspace/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/devops-agent-crew"
      values   = [local.name_prefix]
    }
  }
  # Changing or removing a repository connection also names the association,
  # a child of the Agent Space that has no tags of its own. The statement
  # above still requires the crew tag on the parent Agent Space.
  statement {
    sid       = "ManageCrewAssociations"
    actions   = ["aidevops:DisassociateService", "aidevops:UpdateAssociation"]
    resources = ["arn:${local.partition}:aidevops:${var.aws_region}:${local.account_id}:agentspace/*/association/*"]
  }
  statement {
    sid = "ReadAgents"
    actions = [
      "aidevops:GetAgentSpace", "aidevops:ListAgentSpaces", "aidevops:GetOperatorApp",
      "aidevops:GetAssociation", "aidevops:ListAssociations", "aidevops:ListServices", "aidevops:GetService",
      "aidevops:ListAssets", "aidevops:GetAsset", "aidevops:GetChat", "aidevops:ListChats",
      "aidevops:ListJournalRecords", "aidevops:ListPendingMessages",
      "aidevops:ListTagsForResource", "aidevops:GetAccountUsage",
    ]
    resources = ["*"]
  }
  # Other tools (MCP servers) an operator connects in Setup. AWS keeps their keys. A new one must carry
  # the crew tag, and only one with that tag can be removed: GitHub, Slack and what somebody added in
  # the console stay. The app itself adds nothing but MCP servers (crew/tools.py).
  statement {
    sid       = "RegisterTools"
    actions   = ["aidevops:RegisterService"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/devops-agent-crew"
      values   = [local.name_prefix]
    }
  }
  statement {
    sid       = "RemoveTools"
    actions   = ["aidevops:DeregisterService"]
    resources = ["arn:${local.partition}:aidevops:${var.aws_region}:${local.account_id}:service/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/devops-agent-crew"
      values   = [local.name_prefix]
    }
  }
  # The Terraform-managed Agent Space is never changed by the app.
  statement {
    sid    = "ProtectMainAgentSpace"
    effect = "Deny"
    actions = [
      "aidevops:DeleteAgentSpace", "aidevops:UpdateAgentSpace", "aidevops:DisassociateService",
      "aidevops:UpdateAssociation", "aidevops:AssociateService",
      "aidevops:CreateAsset", "aidevops:UpdateAsset", "aidevops:DeleteAsset",
      "aidevops:TagResource", "aidevops:UntagResource", "aidevops:CreateChat", "aidevops:SendMessage",
    ]
    resources = [local.agentspace_arn, "${local.agentspace_arn}/*"]
  }
  statement {
    sid       = "PassAgentRoles"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.agentspace.arn, aws_iam_role.operator.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["aidevops.amazonaws.com"]
    }
  }
  statement {
    sid = "Board"
    actions = [
      "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem",
      "dynamodb:Query", "dynamodb:BatchWriteItem",
    ]
    resources = [aws_dynamodb_table.crew[0].arn]
  }
  # Owner channels in Slack: a topic per channel, an Amazon Q channel configuration
  # subscribed to it, and test messages.
  dynamic "statement" {
    for_each = local.slack_count == 1 ? [1] : []
    content {
      sid       = "SlackTopics"
      actions   = ["sns:CreateTopic", "sns:TagResource", "sns:GetTopicAttributes", "sns:Subscribe", "sns:ListSubscriptionsByTopic", "sns:Publish"]
      resources = [local.slack_topic_glob]
    }
  }
  dynamic "statement" {
    for_each = local.slack_count == 1 ? [1] : []
    content {
      sid = "SlackChannels"
      actions = [
        "chatbot:CreateSlackChannelConfiguration", "chatbot:UpdateSlackChannelConfiguration",
        "chatbot:DescribeSlackChannelConfigurations", "chatbot:TagResource",
      ]
      resources = ["*"]
    }
  }
  # The first channel configuration in an account creates Amazon Q's service-linked role.
  dynamic "statement" {
    for_each = local.slack_count == 1 ? [1] : []
    content {
      sid       = "SlackServiceLinkedRole"
      actions   = ["iam:CreateServiceLinkedRole"]
      resources = ["arn:${local.partition}:iam::${local.account_id}:role/aws-service-role/management.chatbot.amazonaws.com/*"]
      condition {
        test     = "StringEquals"
        variable = "iam:AWSServiceName"
        values   = ["management.chatbot.amazonaws.com"]
      }
    }
  }
  dynamic "statement" {
    for_each = local.slack_count == 1 ? [1] : []
    content {
      sid       = "PassSlackRole"
      actions   = ["iam:PassRole"]
      resources = [aws_iam_role.slack[0].arn]
      condition {
        test     = "StringEquals"
        variable = "iam:PassedToService"
        values   = ["chatbot.amazonaws.com"]
      }
    }
  }
  # Failed GitHub Actions runs: GitHub signs its deliveries with one secret, and the
  # app signs what it passes on with each agent's webhook secret.
  statement {
    sid       = "CreateCrewSecrets"
    actions   = ["secretsmanager:CreateSecret", "secretsmanager:TagResource"]
    resources = [local.crew_secret_glob]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/devops-agent-crew"
      values   = [local.name_prefix]
    }
  }
  statement {
    sid       = "UseCrewSecrets"
    actions   = ["secretsmanager:PutSecretValue", "secretsmanager:GetSecretValue", "secretsmanager:DeleteSecret"]
    resources = [local.crew_secret_glob]
  }
  # With code fixes on, the app reads GitHub with their key too (asking only for a
  # read-only token), so operators can pick private repositories by name.
  dynamic "statement" {
    for_each = local.fixes_count == 1 ? [1] : []
    content {
      sid       = "ReadGitHubKey"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = [aws_secretsmanager_secret.github_fixer[0].arn]
    }
  }
  statement {
    sid       = "RunChatsInTheBackground"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.crew_function_arn]
  }
  statement {
    sid       = "WakeTheDesk"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.desk_arn]
  }
  # The model a person chose for an agent (models.tf) answers in the chat.
  dynamic "statement" {
    for_each = local.models_count == 1 ? [1] : []
    content {
      sid       = "AskTheChosenModel"
      actions   = ["lambda:InvokeFunction"]
      resources = [local.model_arn]
    }
  }
  # Alarms of other accounts come in at POST /hooks/alarms; the Lambdas for the alarms of this account handle them.
  statement {
    sid       = "HandOnAlarms"
    actions   = ["lambda:InvokeFunction"]
    resources = [for name in [local.alarm_trigger_name, local.fixer_name] : "arn:${local.partition}:lambda:${var.aws_region}:${local.account_id}:function:${name}"]
  }
  # "Check my alarms": every alarm, its state, and the project it belongs to.
  statement {
    sid       = "CheckAlarms"
    actions   = ["cloudwatch:DescribeAlarms", "cloudwatch:ListTagsForResource", "tag:GetResources", "autoscaling:DescribeTags"]
    resources = ["*"]
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.crew[0].arn}:*"]
  }
  # Help: the two Claude models in use, the files people send, and voice in one Region.
  dynamic "statement" {
    for_each = var.assistant_enabled ? [1] : []
    content {
      sid     = "HelpModel"
      actions = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
      resources = concat(local.help_profile_arns,
      [for id in local.help_in_region : "arn:${local.partition}:bedrock:${var.aws_region}::foundation-model/${id}"])
    }
  }
  dynamic "statement" {
    for_each = length(local.help_profiles) > 0 ? [1] : []
    content {
      sid       = "HelpModelRegions"
      actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
      resources = [for id in local.help_profiles : "arn:${local.partition}:bedrock:*::foundation-model/${regex("anthropic\\..*$", id)}"]
      condition {
        test     = "StringLike"
        variable = "bedrock:InferenceProfileArn"
        values   = local.help_profile_arns
      }
    }
  }
  dynamic "statement" {
    for_each = var.assistant_enabled ? [1] : []
    content {
      sid       = "HelpFiles"
      actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
      resources = ["arn:${local.partition}:s3:::${local.help_bucket}/*"]
    }
  }
  dynamic "statement" {
    for_each = var.assistant_enabled && var.assistant_voice_region != "" ? [1] : []
    content {
      sid       = "HelpVoice"
      actions   = ["transcribe:StartStreamTranscriptionWebSocket", "polly:SynthesizeSpeech"]
      resources = ["*"]
      condition {
        test     = "StringEquals"
        variable = "aws:RequestedRegion"
        values   = [var.assistant_voice_region]
      }
    }
  }
}

resource "aws_iam_role_policy" "crew" {
  count  = local.crew_count
  name   = "crew"
  role   = aws_iam_role.crew[0].id
  policy = data.aws_iam_policy_document.crew[0].json
}

# Amazon Q Developer in chat applications uses this role for the owner channels. It
# only posts notifications, so it has no permissions at all.
data "aws_iam_policy_document" "slack_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["chatbot.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "slack" {
  count                = local.slack_count
  name                 = "${local.name_prefix}-fn-slack"
  description          = "Amazon Q Developer in chat: posts owner messages to Slack (no permissions)"
  assume_role_policy   = data.aws_iam_policy_document.slack_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

resource "aws_cloudwatch_log_group" "crew" {
  count             = local.crew_count
  name              = "/aws/lambda/${local.crew_function_name}"
  retention_in_days = 90
}

resource "aws_lambda_function" "crew" {
  count            = local.crew_count
  function_name    = local.crew_function_name
  description      = "Crew room: web app and API to recruit, equip and talk to AWS DevOps Agents"
  role             = aws_iam_role.crew[0].arn
  runtime          = local.lambda_runtime
  architectures    = ["arm64"]
  handler          = "devops_agent_lambdas.crew.app.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  # Recruiting an agent creates several resources in a row, and background
  # chat turns stream the agent's whole answer.
  timeout                        = 900
  memory_size                    = 512
  reserved_concurrent_executions = var.crew_reserved_concurrency

  environment {
    variables = merge({
      TABLE_NAME          = aws_dynamodb_table.crew[0].name
      CREW_TABLE_NAME     = aws_dynamodb_table.crew[0].name # the name every other Lambda uses
      USER_POOL_ID        = aws_cognito_user_pool.crew[0].id
      USER_POOL_CLIENT_ID = aws_cognito_user_pool_client.crew[0].id
      NAME_PREFIX         = local.name_prefix
      ACCOUNT_ID          = local.account_id
      MAIN_AGENT_SPACE_ID = local.agentspace_id
      AGENTSPACE_ROLE_ARN = aws_iam_role.agentspace.arn
      OPERATOR_ROLE_ARN   = aws_iam_role.operator.arn
      # Repositories in the app need the GitHub App (reviews do not run in token mode).
      # Without an ID the app looks for the connection itself, unless a token is used.
      GITHUB_SERVICE_ID = var.github_mode == "app" ? local.github_service_id : ""
      GITHUB_MODE       = var.github_mode
      GITHUB_OWNER      = var.github_owner
      GITHUB_OWNER_TYPE = var.github_owner_type
      GITHUB_SECRET_ARN = local.fixes_count == 1 ? aws_secretsmanager_secret.github_fixer[0].arn : ""
      CODE_REVIEW       = tostring(var.github_code_review) # what a new agent starts with
      AGENT_LOCALE      = var.agent_locale
      APP_REPOSITORY    = var.crew_app_repository # "Get the app" looks there for the desktop app
      SLACK_TEAM_ID     = var.slack_team_id
      SLACK_ROLE_ARN    = aws_iam_role.slack[0].arn
      # An alarm of another account goes to the first of these, its OK to the second.
      TRIGGER_FUNCTION_NAME = local.alarm_trigger_name
      FIXER_FUNCTION_NAME   = local.fixer_name
      # What the Setup tab may promise: suggested changes become pull requests, disks grow.
      CODE_FIXES          = tostring(var.code_fixes_enabled)
      CODE_FIX_AUTO_MERGE = tostring(var.code_fix_auto_merge)
      DISK_REMEDIATION    = tostring(var.disk_remediation_enabled)
      # "Check my alarms" decides like the desk does.
      PROJECT_TAG_KEY            = var.project_tag_key
      ALARM_NAME_PREFIXES        = join(",", var.alarm_name_prefixes)
      MAX_INVESTIGATIONS_PER_DAY = tostring(var.max_investigations_per_day)
      LOG_LEVEL                  = "INFO"
      }, local.case_env, var.assistant_enabled ? {
      ASSISTANT_MODEL_ID       = var.assistant_model_id
      ASSISTANT_CLEAN_MODEL_ID = var.assistant_clean_model_id
      ASSISTANT_DAILY_USD      = tostring(var.assistant_daily_usd)
      ASSISTANT_VOICE_REGION   = var.assistant_voice_region
      ASSISTANT_BUCKET         = local.help_bucket
      } : {}, local.models_count == 1 ? {
      MODEL_FUNCTION_NAME  = local.model_name
      MODELS_ALLOW_GLOBAL  = tostring(var.models_allow_global)
      MODEL_TOKENS_PER_DAY = tostring(var.model_tokens_per_day)
    } : {})
  }

  depends_on = [aws_iam_role_policy.crew, aws_cloudwatch_log_group.crew]
}

resource "aws_lambda_function_url" "crew" {
  count              = local.crew_count
  function_name      = aws_lambda_function.crew[0].function_name
  authorization_type = "NONE" # the app checks the Cognito token on every API call
  invoke_mode        = "BUFFERED"
}

# Function URLs need both permissions; the second only for calls that come
# through the URL, so the function cannot be invoked directly by others.
resource "aws_lambda_permission" "crew_url" {
  count                  = local.crew_count
  statement_id           = "PublicFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.crew[0].function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "crew_url_invoke" {
  count                    = local.crew_count
  statement_id             = "PublicFunctionUrlInvoke"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.crew[0].function_name
  principal                = "*"
  invoked_via_function_url = true
}

resource "aws_lambda_function_event_invoke_config" "crew" {
  count                        = local.crew_count
  function_name                = aws_lambda_function.crew[0].function_name
  maximum_retry_attempts       = 0 # a chat turn is never sent twice
  maximum_event_age_in_seconds = 600
}

resource "aws_cloudwatch_metric_alarm" "crew_errors" {
  count               = local.crew_count
  alarm_name          = "${local.name_prefix}-crew-errors"
  alarm_description   = "The crew room app is failing."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.crew[0].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}
