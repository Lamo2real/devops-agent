mock_provider "aws" {
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_iam_policy" {
    defaults = { arn = "arn:aws:iam::123456789012:policy/mock" }
  }
  mock_data "aws_iam_openid_connect_provider" {
    defaults = { arn = "arn:aws:iam::123456789012:oidc-provider/token.actions.githubusercontent.com" }
  }
}

variables {
  project_name      = "acme-orders"
  environment       = "pilot"
  aws_account_id    = "123456789012"
  aws_region        = "eu-north-1"
  state_bucket_name = "acme-orders-tfstate-123456789012"
  github_repository = "acme-ab/devops-agent"
}

run "creates_provider_and_roles" {
  command = plan
  assert {
    condition     = length(aws_iam_openid_connect_provider.github) == 1
    error_message = "OIDC provider expected by default."
  }
  assert {
    condition     = aws_iam_role.deploy.name == "acme-orders-pilot-github-deploy"
    error_message = "Unexpected deploy role name."
  }
  assert {
    condition     = aws_s3_bucket_versioning.state[0].versioning_configuration[0].status == "Enabled"
    error_message = "State bucket must be versioned."
  }
  assert {
    condition     = aws_iam_policy.lambda_boundary.name == "acme-orders-pilot-lambda-boundary" && aws_iam_policy.agent_boundary.name == "acme-orders-pilot-agent-boundary"
    error_message = "Boundary names must match what the main stack computes."
  }
  assert {
    condition = anytrue([
      for st in data.aws_iam_policy_document.lambda_boundary.statement :
      st.sid == "CrewSecrets" && contains(st.actions, "secretsmanager:PutSecretValue")
      && one(st.resources) == "arn:aws:secretsmanager:eu-north-1:123456789012:secret:acme-orders-pilot-crew-*"
    ])
    error_message = "The Lambda boundary lets the crew app keep its own webhook secrets, and no others."
  }
}

run "roles_get_only_what_the_stack_needs" {
  command = plan
  assert {
    condition = alltrue([
      for st in data.aws_iam_policy_document.deploy.statement : anytrue([for c in st.condition : c.variable == "eks:principalArn"])
      if anytrue([for a in st.actions : strcontains(a, "AccessEntry") || strcontains(a, "AccessPolicy")])
    ])
    error_message = "The deploy role gives Kubernetes access to the agent role only."
  }
  assert {
    condition = alltrue([
      for action in ["secretsmanager:GetSecretValue", "s3:GetObject*", "ssm:SendCommand", "lambda:Update*", "ec2:RunInstances", "cloudformation:Create*"] :
      contains(flatten([for st in data.aws_iam_policy_document.agent_boundary.statement : st.actions if st.effect == "Deny"]), action)
    ])
    error_message = "The agent boundary refuses secrets, stored data, commands and changes."
  }
  assert {
    condition     = !contains(flatten([for st in data.aws_iam_policy_document.lambda_boundary.statement : st.actions]), "ssm:SendCommand")
    error_message = "Without the disk fix, nothing may run commands on servers."
  }
  assert {
    condition     = !contains(flatten([for st in data.aws_iam_policy_document.deploy.statement : st.actions]), "cloudfront:CreateDistribution")
    error_message = "Without CREW_CDN_ENABLED the deploy role cannot create CloudFront distributions."
  }
  assert {
    condition = alltrue([
      for st in data.aws_iam_policy_document.plan.statement : !contains(st.resources, "*")
      if contains(st.actions, "lambda:GetFunction") || contains(st.actions, "cognito-idp:AdminGetUser")
    ])
    error_message = "The plan role reads only this project's functions and sign-in pool."
  }
}

run "switches_add_what_they_need" {
  command = plan
  variables {
    crew_cdn_enabled         = true
    disk_remediation_enabled = true
  }
  assert {
    condition     = contains(flatten([for st in data.aws_iam_policy_document.lambda_boundary.statement : st.actions]), "ssm:SendCommand") && contains(flatten([for st in data.aws_iam_policy_document.deploy.statement : st.actions]), "cloudfront:CreateDistribution")
    error_message = "The switches must allow what the main stack creates."
  }
}

# AWS refuses a managed policy of more than 6,144 characters (spaces not counted).
run "the_lambda_boundary_fits_with_the_longest_names" {
  command = plan
  variables {
    project_name             = "a23456789012345678901234567890"
    environment              = "pilot"
    aws_region               = "ap-southeast-2"
    disk_remediation_enabled = true
    assistant_enabled        = true
    model_choice_enabled     = true
  }
  assert {
    condition = length(jsonencode({ Version = "2012-10-17", Statement = [
      for st in data.aws_iam_policy_document.lambda_boundary.statement : merge(
        { Sid = st.sid, Effect = "Allow", Action = st.actions, Resource = length(st.resources) == 1 ? one(st.resources) : jsonencode(st.resources) },
      length(st.condition) == 0 ? {} : { Condition = { for c in st.condition : c.test => { (c.variable) = one(c.values) } } })
    ] })) < 6144
    error_message = "The permissions boundary is too long for AWS: put rights with the same resources into one statement."
  }
  assert {
    condition     = contains(flatten([for st in data.aws_iam_policy_document.lambda_boundary.statement : st.actions]), "autoscaling:DescribeTags")
    error_message = "The project of an Auto Scaling group is read from its tags."
  }
}

run "help_adds_nothing_when_it_is_off" {
  command = plan
  assert {
    condition     = length(aws_s3_bucket.help) == 0 && !anytrue([for st in data.aws_iam_policy_document.lambda_boundary.statement : startswith(st.sid, "CrewHelp")])
    error_message = "Without ASSISTANT_ENABLED there is no bucket for Help and no right to use a model."
  }
}

run "help_has_its_models_and_a_private_bucket" {
  command = plan
  variables {
    environment         = "prod"
    manage_state_bucket = false
    assistant_enabled   = true
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.lambda_boundary.statement : st.sid => [sort(st.actions), sort(st.resources)] if startswith(st.sid, "CrewHelp") }) == jsonencode({
      CrewHelpModel = [["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"], [
        "arn:aws:bedrock:*::foundation-model/anthropic.claude-*",
        "arn:aws:bedrock:eu-north-1:123456789012:inference-profile/*anthropic.claude-*",
      ]]
      CrewHelpVoice = [["polly:SynthesizeSpeech", "transcribe:StartStreamTranscriptionWebSocket"], ["*"]]
      CrewHelpFiles = [["s3:DeleteObject", "s3:GetObject", "s3:PutObject"], ["arn:aws:s3:::acme-orders-prod-help-123456789012/*"]]
    })
    error_message = "The boundary lets Help use Claude, voice and its own bucket, and nothing more."
  }
  assert {
    condition     = aws_s3_bucket.help[0].bucket == "acme-orders-prod-help-123456789012" && aws_s3_bucket.help[0].force_destroy && length(aws_s3_bucket.state) == 0
    error_message = "Every environment has its own bucket for Help, also one that does not own the state bucket."
  }
  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.help[0].block_public_acls, aws_s3_bucket_public_access_block.help[0].block_public_policy,
      aws_s3_bucket_public_access_block.help[0].ignore_public_acls, aws_s3_bucket_public_access_block.help[0].restrict_public_buckets,
      aws_s3_bucket_ownership_controls.help[0].rule[0].object_ownership == "BucketOwnerEnforced",
      one(aws_s3_bucket_lifecycle_configuration.help[0].rule[0].expiration).days == 1,
      one(data.aws_iam_policy_document.help_bucket.statement).effect == "Deny",
    ])
    error_message = "The bucket is private, takes only encrypted connections and forgets after a day."
  }
  assert {
    condition = !anytrue([
      for a in flatten([for st in concat(data.aws_iam_policy_document.deploy.statement, data.aws_iam_policy_document.plan.statement) : st.actions if st.effect == "Allow"]) :
      startswith(a, "bedrock:") || startswith(a, "polly:") || startswith(a, "transcribe:") || startswith(a, "aws-marketplace:")
    ])
    error_message = "GitHub Actions gets no right to use the models."
  }
}

run "models_add_nothing_when_they_are_off" {
  command = plan
  variables {
    assistant_enabled = true
  }
  assert {
    condition = !anytrue([
      for st in data.aws_iam_policy_document.lambda_boundary.statement :
      startswith(st.sid, "CrewModels") || contains(st.actions, "sts:AssumeRole") || contains(st.actions, "bedrock:ListFoundationModels")
    ])
    error_message = "Without MODEL_CHOICE_ENABLED no Lambda may look for models or take another role."
  }
}

run "models_can_be_called_and_one_role_can_be_taken" {
  command = plan
  variables {
    model_choice_enabled = true
  }
  assert {
    condition = jsonencode({ for st in data.aws_iam_policy_document.lambda_boundary.statement : st.sid => [sort(st.actions), sort(st.resources)] if anytrue([for a in st.actions : startswith(a, "bedrock:") || startswith(a, "sts:")]) }) == jsonencode({
      CrewModelsUse = [[
        "bedrock:GetFoundationModelAvailability", "bedrock:GetInferenceProfile", "bedrock:InvokeModel",
        "bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles",
      ], ["*"]]
      CrewModelsReader = [["sts:AssumeRole"], ["arn:aws:iam::123456789012:role/DevOpsAgentRole-Reader-acme-orders-pilot"]]
    })
    error_message = "The boundary lets the models be listed and called, and only the read-only role be taken."
  }
  assert {
    condition = !anytrue([
      for a in flatten([for st in concat(data.aws_iam_policy_document.deploy.statement, data.aws_iam_policy_document.plan.statement) : st.actions if st.effect == "Allow"]) :
      startswith(a, "bedrock:")
    ])
    error_message = "GitHub Actions gets no right to use the models."
  }
}

run "second_environment_shares_bucket" {
  command = plan
  variables {
    environment         = "prod"
    manage_state_bucket = false
  }
  assert {
    condition     = length(aws_s3_bucket.state) == 0
    error_message = "Second environment must not recreate the shared bucket."
  }
}

run "default_subject_prefix" {
  command = plan
  assert {
    condition     = output.github_oidc_sub_prefix == "repo:acme-ab/devops-agent"
    error_message = "Default prefix is repo:<owner>/<repo>."
  }
}

run "reuses_existing_provider" {
  command = plan
  variables {
    create_github_oidc_provider = false
  }
  assert {
    condition     = length(aws_iam_openid_connect_provider.github) == 0
    error_message = "Existing provider must be reused."
  }
}

run "immutable_subject_prefix" {
  command = plan
  variables {
    github_oidc_sub_prefix = "repo:acme-ab@143636021/devops-agent@1471741576"
  }
  assert {
    condition     = output.github_oidc_sub_prefix == "repo:acme-ab@143636021/devops-agent@1471741576"
    error_message = "Trust must use the immutable subject prefix."
  }
}

run "rejects_bad_repository" {
  command = plan
  variables {
    github_repository = "not-a-repo"
  }
  expect_failures = [var.github_repository]
}
