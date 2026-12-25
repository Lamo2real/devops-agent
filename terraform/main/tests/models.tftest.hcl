# A model per agent (models.tf): plan-level tests with mocked providers, no AWS credentials.

mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}
mock_provider "awscc" {
  mock_resource "awscc_devopsagent_agent_space" {
    defaults = {
      agent_space_id = "space-123"
      arn            = "arn:aws:aidevops:eu-north-1:123456789012:agentspace/space-123"
    }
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
  crew_enabled            = true
  crew_admin_emails       = ["ops@example.com"]
  github_owner            = "acme-ab"
}

run "nothing_new_while_the_switch_is_off" {
  command = plan
  variables {
    code_fixes_enabled  = true
    models_allow_global = true
  }
  assert {
    condition = length(concat(
      aws_iam_role.model, aws_iam_role_policy.model, aws_cloudwatch_log_group.model, aws_lambda_function.model,
      aws_lambda_function_event_invoke_config.model, aws_iam_role.reader, aws_iam_role_policy.reader,
      aws_iam_role.code_reader, aws_iam_role_policy.code_reader, aws_cloudwatch_log_group.code_reader,
      aws_lambda_function.code_reader, aws_lambda_function_event_invoke_config.code_reader,
      aws_cloudwatch_event_rule.models_daily, aws_cloudwatch_event_target.models_daily, aws_lambda_permission.models_daily,
      aws_cloudwatch_metric_alarm.model_errors, aws_cloudwatch_metric_alarm.code_reader_errors,
      aws_cloudwatch_metric_alarm.model_failures, aws_cloudwatch_metric_alarm.model_tokens,
    )) == 0
    error_message = "Without model_choice_enabled nothing is made for it."
  }
  assert {
    condition = !anytrue([
      for k in concat(keys(aws_lambda_function.crew[0].environment[0].variables), keys(aws_lambda_function.fixer[0].environment[0].variables),
      keys(aws_lambda_function.desk[0].environment[0].variables)) : startswith(k, "MODEL")
    ])
    error_message = "No Lambda gets a new setting while the switch is off."
  }
  assert {
    condition = !contains(concat(
      data.aws_iam_policy_document.crew[0].statement[*].sid, data.aws_iam_policy_document.fixer[0].statement[*].sid,
    ), "AskTheChosenModel")
    error_message = "No role gets a new right while the switch is off."
  }
}

run "model_choice" {
  command = plan
  override_resource {
    target          = aws_sns_topic.alerts
    override_during = plan
    values          = { arn = "arn:aws:sns:eu-north-1:123456789012:acme-orders-pilot-alerts" }
  }
  override_resource {
    target          = aws_dynamodb_table.crew
    override_during = plan
    values          = { arn = "arn:aws:dynamodb:eu-north-1:123456789012:table/acme-orders-pilot-crew" }
  }
  override_resource {
    target          = aws_secretsmanager_secret.github_fixer
    override_during = plan
    values          = { arn = "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-github-fixer-AbCdEf" }
  }
  override_resource {
    target          = aws_iam_role.model
    override_during = plan
    values          = { arn = "arn:aws:iam::123456789012:role/acme-orders-pilot-fn-model" }
  }
  override_resource {
    target          = aws_iam_role.reader
    override_during = plan
    values          = { arn = "arn:aws:iam::123456789012:role/DevOpsAgentRole-Reader-acme-orders-pilot" }
  }
  override_resource {
    target          = aws_cloudwatch_log_group.model
    override_during = plan
    values          = { arn = "arn:aws:logs:eu-north-1:123456789012:log-group:/aws/lambda/acme-orders-pilot-model" }
  }
  override_resource {
    target          = aws_cloudwatch_log_group.code_reader
    override_during = plan
    values          = { arn = "arn:aws:logs:eu-north-1:123456789012:log-group:/aws/lambda/acme-orders-pilot-code-reader" }
  }
  variables {
    model_choice_enabled = true
    code_fixes_enabled   = true
  }

  # The whole policy, so a new right cannot slip in. It has none to a secret, and none to call itself or the fixer.
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.model[0].statement : st.sid => [coalesce(st.effect, "Allow"), sort(st.actions), sort(st.resources)] }) == jsonencode({
      ListModels      = ["Allow", ["bedrock:GetFoundationModelAvailability", "bedrock:GetInferenceProfile", "bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles"], ["*"]]
      CallModels      = ["Allow", ["bedrock:InvokeModel"], ["*"]]
      NoGlobalProfile = ["Deny", ["bedrock:InvokeModel"], ["arn:aws:bedrock:*:*:inference-profile/global.*"]]
      NoGlobalModel   = ["Deny", ["bedrock:InvokeModel"], ["*"]]
      ReadAsReader    = ["Allow", ["sts:AssumeRole"], ["arn:aws:iam::123456789012:role/DevOpsAgentRole-Reader-acme-orders-pilot"]]
      Cases           = ["Allow", ["dynamodb:DeleteItem", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:Query", "dynamodb:UpdateItem"], ["arn:aws:dynamodb:eu-north-1:123456789012:table/acme-orders-pilot-crew"]]
      Invoke = ["Allow", ["lambda:InvokeFunction"], [
        "arn:aws:lambda:eu-north-1:123456789012:function:acme-orders-pilot-code-reader",
        "arn:aws:lambda:eu-north-1:123456789012:function:acme-orders-pilot-desk",
      ]]
      Logs = ["Allow", ["logs:CreateLogStream", "logs:PutLogEvents"], ["arn:aws:logs:eu-north-1:123456789012:log-group:/aws/lambda/acme-orders-pilot-model:*"]]
    })
    error_message = "The model Lambda has exactly these rights."
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.model[0].statement : st.sid => [for c in st.condition : [c.test, c.variable, c.values]] if length(st.condition) > 0 }) == jsonencode({
      NoGlobalModel = [["StringEquals", "aws:RequestedRegion", ["unspecified"]]]
    })
    error_message = "Only calls without a Region are refused, which is how AWS marks global routing."
  }
  assert {
    condition = !anytrue([
      for st in concat(data.aws_iam_policy_document.crew[0].statement, data.aws_iam_policy_document.desk[0].statement,
        data.aws_iam_policy_document.fixer[0].statement, data.aws_iam_policy_document.alarm_trigger.statement,
      data.aws_iam_policy_document.code_reader[0].statement, data.aws_iam_policy_document.reader[0].statement) :
      anytrue([for a in st.actions : startswith(a, "bedrock:") || startswith(a, "sts:")])
    ])
    error_message = "Only the model Lambda may call a model or become the reader."
  }
  assert {
    condition = alltrue([
      for doc in [data.aws_iam_policy_document.crew[0], data.aws_iam_policy_document.fixer[0]] :
      jsonencode([for st in doc.statement : [st.actions, st.resources] if st.sid == "AskTheChosenModel"]) == jsonencode([[["lambda:InvokeFunction"], ["arn:aws:lambda:eu-north-1:123456789012:function:acme-orders-pilot-model"]]])
    ])
    error_message = "The crew room and the fixer may call the model Lambda."
  }

  assert {
    condition = aws_iam_role.model[0].name == "acme-orders-pilot-fn-model" && aws_iam_role.code_reader[0].name == "acme-orders-pilot-fn-code-reader" && alltrue([
      for role in [aws_iam_role.model[0], aws_iam_role.code_reader[0]] : role.permissions_boundary == "arn:aws:iam::123456789012:policy/acme-orders-pilot-lambda-boundary"
    ])
    error_message = "Both Lambda roles run inside the Lambda boundary, with names the deploy role may make."
  }
  assert {
    condition     = aws_iam_role.reader[0].name == "DevOpsAgentRole-Reader-acme-orders-pilot" && aws_iam_role.reader[0].permissions_boundary == "arn:aws:iam::123456789012:policy/acme-orders-pilot-agent-boundary"
    error_message = "The reader carries the agent boundary, which refuses secrets, stored data and changes."
  }
  assert {
    condition = jsonencode([for st in data.aws_iam_policy_document.reader_trust[0].statement : [st.actions, [for p in st.principals : [p.type, p.identifiers]]]]) == jsonencode([
      [["sts:AssumeRole"], [["AWS", ["arn:aws:iam::123456789012:role/acme-orders-pilot-fn-model"]]]]
    ])
    error_message = "Only the model Lambda may become the reader."
  }
  assert {
    condition = length(data.aws_iam_policy_document.reader[0].statement) == 1 && data.aws_iam_policy_document.reader[0].statement[0].actions == toset(concat(
      [for a in jsondecode(file("../../tests/fixtures/model_contract.json")).terraform.readerRole.actions : a if !startswith(a, "and ")],
      flatten(values(jsondecode(file("../../tests/fixtures/model_contract.json")).tools.resourceKinds)),
    ))
    error_message = "The reader may do what the tools of a model need, and nothing more."
  }
  assert {
    condition     = alltrue([for a in data.aws_iam_policy_document.reader[0].statement[0].actions : can(regex(":(Describe|Get|List|Lookup)|^logs:(StartQuery|StopQuery)$", a))])
    error_message = "The reader only looks."
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.code_reader[0].statement : st.sid => [st.actions, st.resources] }) == jsonencode({
      GitHubKey      = [["secretsmanager:GetSecretValue"], ["arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-github-fixer-AbCdEf"]]
      FindTheProject = [["dynamodb:GetItem"], ["arn:aws:dynamodb:eu-north-1:123456789012:table/acme-orders-pilot-crew"]]
      Logs           = [["logs:CreateLogStream", "logs:PutLogEvents"], ["arn:aws:logs:eu-north-1:123456789012:log-group:/aws/lambda/acme-orders-pilot-code-reader:*"]]
    })
    error_message = "The code reader has exactly these rights."
  }

  assert {
    condition = jsonencode(aws_lambda_function.model[0].environment[0].variables) == jsonencode({
      CREW_TABLE_NAME           = "acme-orders-pilot-crew"
      NAME_PREFIX               = "acme-orders-pilot"
      ACCOUNT_ID                = "123456789012"
      PROJECT_TAG_KEY           = "devops-agent-repo"
      MODELS_ALLOW_GLOBAL       = "false"
      MODEL_TOKENS_PER_DAY      = "5000000"
      MODEL_REVIEW_PROJECT_ID   = ""
      READER_ROLE_ARN           = "arn:aws:iam::123456789012:role/DevOpsAgentRole-Reader-acme-orders-pilot"
      CODE_READER_FUNCTION_NAME = "acme-orders-pilot-code-reader"
      LOG_LEVEL                 = "INFO"
      DESK_FUNCTION_NAME        = "acme-orders-pilot-desk"
      SERVICENOW_MODE           = "off"
      ALERT_EMAILS_SET          = "false"
    })
    error_message = "The model Lambda gets its settings, and no GitHub key."
  }
  assert {
    condition = jsonencode(aws_lambda_function.code_reader[0].environment[0].variables) == jsonencode({
      CREW_TABLE_NAME   = "acme-orders-pilot-crew"
      GITHUB_OWNER      = "acme-ab"
      GITHUB_SECRET_ARN = "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-github-fixer-AbCdEf"
      LOG_LEVEL         = "INFO"
    })
    error_message = "The code reader gets what it needs to find and read a project."
  }
  assert {
    condition = jsonencode({ for k, v in aws_lambda_function.crew[0].environment[0].variables : k => v if startswith(k, "MODEL") }) == jsonencode({
      MODEL_FUNCTION_NAME  = "acme-orders-pilot-model"
      MODELS_ALLOW_GLOBAL  = "false"
      MODEL_TOKENS_PER_DAY = "5000000"
      }) && jsonencode({ for k, v in aws_lambda_function.fixer[0].environment[0].variables : k => v if startswith(k, "MODEL") }) == jsonencode({
      MODEL_FUNCTION_NAME = "acme-orders-pilot-model"
    }) && !anytrue([for k in keys(aws_lambda_function.desk[0].environment[0].variables) : startswith(k, "MODEL")])
    error_message = "The crew room and the fixer know that models can be chosen; the desk stays as it is."
  }

  assert {
    condition = (
      [aws_lambda_function.model[0].function_name, aws_lambda_function.model[0].handler, aws_lambda_function.model[0].timeout, aws_lambda_function.model[0].memory_size] == ["acme-orders-pilot-model", "devops_agent_lambdas.model_lambda.handler", 900, 512] &&
      [aws_lambda_function.code_reader[0].function_name, aws_lambda_function.code_reader[0].handler, aws_lambda_function.code_reader[0].timeout, aws_lambda_function.code_reader[0].memory_size] == ["acme-orders-pilot-code-reader", "devops_agent_lambdas.code_reader.handler", 60, 256] &&
      aws_lambda_function_event_invoke_config.model[0].maximum_retry_attempts == 0 && aws_lambda_function_event_invoke_config.model[0].maximum_event_age_in_seconds == 300 &&
      aws_lambda_function_event_invoke_config.code_reader[0].maximum_retry_attempts == 0
    )
    error_message = "Both Lambdas are as in the contract, and no paid call is made twice by itself."
  }
  assert {
    condition     = aws_cloudwatch_event_rule.models_daily[0].name == "acme-orders-pilot-models-daily" && aws_cloudwatch_event_rule.models_daily[0].schedule_expression == "rate(1 day)" && jsondecode(aws_cloudwatch_event_target.models_daily[0].input) == { daily = true } && aws_lambda_permission.models_daily[0].principal == "events.amazonaws.com"
    error_message = "The models are checked once a day."
  }

  assert {
    condition = jsonencode({
      for a in [aws_cloudwatch_metric_alarm.model_errors[0], aws_cloudwatch_metric_alarm.code_reader_errors[0], aws_cloudwatch_metric_alarm.model_failures[0], aws_cloudwatch_metric_alarm.model_tokens[0]] :
      a.alarm_name => [a.namespace, a.metric_name, a.dimensions, a.statistic, a.period, a.comparison_operator, a.threshold]
      }) == jsonencode({
      acme-orders-pilot-model-errors       = ["AWS/Lambda", "Errors", { FunctionName = "acme-orders-pilot-model" }, "Sum", 3600, "GreaterThanThreshold", 0]
      acme-orders-pilot-code-reader-errors = ["AWS/Lambda", "Errors", { FunctionName = "acme-orders-pilot-code-reader" }, "Sum", 3600, "GreaterThanThreshold", 0]
      acme-orders-pilot-model-failures     = ["DevOpsAgent/Models", "Failures", { Deployment = "acme-orders-pilot" }, "Sum", 3600, "GreaterThanOrEqualToThreshold", 3]
      acme-orders-pilot-model-tokens       = ["DevOpsAgent/Models", "CountedTokens", { Deployment = "acme-orders-pilot" }, "Sum", 86400, "GreaterThanOrEqualToThreshold", 4000000]
    })
    error_message = "People hear about failing models, and at 80% of the tokens of a day."
  }
  assert {
    condition = alltrue([
      for a in [aws_cloudwatch_metric_alarm.model_errors[0], aws_cloudwatch_metric_alarm.code_reader_errors[0], aws_cloudwatch_metric_alarm.model_failures[0], aws_cloudwatch_metric_alarm.model_tokens[0]] :
      a.alarm_actions == toset([aws_sns_topic.alerts.arn]) && a.treat_missing_data == "notBreaching"
    ])
    error_message = "The alarms reach the operators, and a quiet day is no alarm."
  }
}

run "global_models_only_when_allowed" {
  command = plan
  variables {
    model_choice_enabled    = true
    models_allow_global     = true
    model_tokens_per_day    = 20000000
    model_review_project_id = "proj_abc123"
  }
  assert {
    condition     = !anytrue([for st in data.aws_iam_policy_document.model[0].statement : coalesce(st.effect, "Allow") == "Deny"])
    error_message = "With models_allow_global the global routes are open."
  }
  assert {
    condition     = aws_lambda_function.crew[0].environment[0].variables.MODELS_ALLOW_GLOBAL == "true" && aws_lambda_function.crew[0].environment[0].variables.MODEL_TOKENS_PER_DAY == "20000000" && aws_cloudwatch_metric_alarm.model_tokens[0].threshold == 16000000
    error_message = "The settings reach the crew room and the alarm."
  }
  # Without code fixes there is no GitHub key, so nothing can read code.
  assert {
    condition = length(aws_lambda_function.code_reader) + length(aws_iam_role.code_reader) + length(aws_cloudwatch_metric_alarm.code_reader_errors) == 0 && one([
      for st in data.aws_iam_policy_document.model[0].statement : st if st.sid == "Invoke"
    ]).resources == toset(["arn:aws:lambda:eu-north-1:123456789012:function:acme-orders-pilot-desk"])
    error_message = "No code reader without code fixes."
  }
}

run "model_choice_needs_the_crew_room" {
  command = plan
  variables {
    crew_enabled         = false
    crew_admin_emails    = []
    model_choice_enabled = true
  }
  expect_failures = [var.model_choice_enabled]
}
