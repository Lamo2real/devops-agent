# Every variable is rendered from project.env by scripts/config.py; edit
# project.env, not this file. Validation here is a second line of defence for
# people who call Terraform directly.

variable "project_name" {
  type        = string
  description = "Short lowercase project name, used as a resource prefix."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}[a-z0-9]$", var.project_name))
    error_message = "project_name: lowercase letters, digits and -, 3 to 32 characters."
  }
}

variable "environment" {
  type        = string
  description = "Environment label (pilot, prod, nonprod)."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,15}$", var.environment)) && length("${var.project_name}-${var.environment}") <= 36
    error_message = "environment: lowercase, max 16 characters, and project_name-environment max 36 characters (IAM role names are limited to 64)."
  }
}

variable "aws_account_id" {
  type        = string
  description = "Monitoring account id. Terraform refuses to run against any other account."
}

variable "aws_region" {
  type        = string
  description = "Region of the Agent Space."
}

variable "agent_space_description" {
  type        = string
  description = "Agent Space description."
}

variable "agent_locale" {
  type        = string
  description = "BCP 47 language of agent answers (e.g. sv-SE). Empty for the service default."
  default     = ""
}

variable "operator_auth" {
  type        = string
  description = "Operator web app sign-in: iam or idc."
  default     = "iam"
  validation {
    condition     = contains(["iam", "idc"], var.operator_auth)
    error_message = "operator_auth must be iam or idc."
  }
}

variable "idc_instance_arn" {
  type        = string
  description = "IAM Identity Center instance ARN, required when operator_auth = idc."
  default     = ""
  validation {
    condition     = var.operator_auth != "idc" || var.idc_instance_arn != ""
    error_message = "idc_instance_arn is required when operator_auth = idc."
  }
}

variable "directed_actions_enabled" {
  type        = bool
  description = "Let the agent change AWS resources after operator approval. Keep false in the pilot."
  default     = false
}

variable "github_mode" {
  type        = string
  description = "off, app (reuse a console GitHub registration) or token (register with a PAT)."
  default     = "off"
  validation {
    condition     = contains(["off", "app", "token"], var.github_mode)
    error_message = "github_mode must be off, app or token."
  }
}

variable "github_owner" {
  type        = string
  description = "GitHub organization or user owning the repositories."
  default     = ""
}

variable "github_owner_type" {
  type        = string
  description = "organization or user."
  default     = "organization"
  validation {
    condition     = contains(["organization", "user"], var.github_owner_type)
    error_message = "github_owner_type must be organization or user."
  }
}

variable "github_repositories" {
  type = list(object({
    name = string
    id   = string
  }))
  description = "Repositories to connect: name and numeric GitHub id (resolved by scripts/config.py)."
  default     = []
}

variable "github_code_review" {
  type        = bool
  description = "Agent reviews every pull request of the connected repositories (code change risk analysis). New agents of the crew room start with the same. App mode only."
  default     = true
}

variable "github_service_id" {
  type        = string
  description = "Existing GitHub registration (github_mode = app)."
  default     = ""
  validation {
    condition     = var.github_mode != "app" || var.github_service_id != ""
    error_message = "github_service_id is required when github_mode = app."
  }
}

variable "github_token" {
  type        = string
  description = "GitHub PAT for github_mode = token. Passed as TF_VAR_github_token, never in a file."
  default     = ""
  sensitive   = true
  validation {
    condition     = var.github_mode != "token" || var.github_token != ""
    error_message = "github_token (env DEVOPS_AGENT_GITHUB_TOKEN) is required when github_mode = token."
  }
}

variable "alarm_name_prefixes" {
  type        = list(string)
  description = "CloudWatch alarms whose name starts with one of these start an investigation."
  validation {
    condition     = length(var.alarm_name_prefixes) > 0
    error_message = "List at least one alarm name prefix."
  }
}

variable "dedup_window_minutes" {
  type        = number
  description = "Skip a new investigation while one for the same alarm, started within this window, is open. With the crew room on, also after it ended, unless it was fixed."
  default     = 60
}

variable "investigation_priority" {
  type        = string
  description = "Priority of alarm investigations."
  default     = "HIGH"
  validation {
    condition     = contains(["CRITICAL", "HIGH", "MEDIUM", "LOW", "MINIMAL"], var.investigation_priority)
    error_message = "investigation_priority must be CRITICAL, HIGH, MEDIUM, LOW or MINIMAL."
  }
}

variable "create_smoke_test_alarm" {
  type        = bool
  description = "Create a test alarm used by `make smoke-test`."
  default     = true
}

variable "alarm_trigger_reserved_concurrency" {
  type        = number
  description = "Reserved concurrency for the alarm-trigger Lambda. -1 = no reservation."
  default     = -1
  validation {
    condition     = var.alarm_trigger_reserved_concurrency == -1 || (var.alarm_trigger_reserved_concurrency >= 1 && var.alarm_trigger_reserved_concurrency <= 1000)
    error_message = "alarm_trigger_reserved_concurrency must be -1 or between 1 and 1000."
  }
}

variable "crew_reserved_concurrency" {
  type        = number
  description = "Reserved concurrency for the crew room Lambda, whose address is public. -1 = no reservation."
  default     = -1
  validation {
    condition     = var.crew_reserved_concurrency == -1 || (var.crew_reserved_concurrency >= 1 && var.crew_reserved_concurrency <= 1000)
    error_message = "crew_reserved_concurrency must be -1 or between 1 and 1000."
  }
}

variable "alert_emails" {
  type        = list(string)
  description = "E-mail addresses subscribed to the alert topic."
  default     = []
}

variable "monthly_investigation_hours_alert" {
  type        = number
  description = "Alert when monthly investigation hours reach this value."
  default     = 20
}

variable "monthly_agent_hours_alert" {
  type        = number
  description = "Alert when billed agent hours this month (investigations, evaluations and chats together) reach this value."
  default     = 40
  validation {
    condition     = var.monthly_agent_hours_alert >= 1
    error_message = "monthly_agent_hours_alert must be at least 1."
  }
}

variable "usage_limit_alert_percent" {
  type        = number
  description = "Alert when any usage type reaches this percent of the account's monthly limit."
  default     = 80
  validation {
    condition     = var.usage_limit_alert_percent >= 1 && var.usage_limit_alert_percent <= 100
    error_message = "usage_limit_alert_percent must be between 1 and 100."
  }
}

variable "eks_cluster_names" {
  type        = list(string)
  description = "EKS clusters the agent may read."
  default     = []
}

variable "source_account_role_arns" {
  type        = list(string)
  description = "Roles in other accounts that trust this Agent Space."
  default     = []
}

variable "skills_enabled" {
  type        = bool
  description = "Upload knowledge/skills/*/SKILL.md as skills."
  default     = true
}

variable "weekly_report_enabled" {
  type        = bool
  description = "Create the weekly report custom agent and its trigger."
  default     = false
}

variable "lambda_source_dir" {
  type        = string
  description = "Directory with the Lambda code and its dependencies (made by scripts/build_lambda.sh)."
  default     = "../../build/lambda"
}

variable "knowledge_dir" {
  type        = string
  description = "Directory with AGENTS.md, skills/ and agents/."
  default     = "../../knowledge"
}

variable "tags" {
  type        = map(string)
  description = "Tags applied to every resource."
  default     = {}
}

variable "crew_enabled" {
  type        = bool
  description = "Deploy the crew room web app (recruit agents, assign them to repositories, chat)."
  default     = false
}

variable "crew_cdn_enabled" {
  type        = bool
  description = "Serve the crew room through CloudFront (a https://<id>.cloudfront.net address). Needs crew_enabled and a bootstrap that allows CloudFront."
  default     = false

  validation {
    condition     = !var.crew_cdn_enabled || var.crew_enabled
    error_message = "crew_cdn_enabled needs crew_enabled = true."
  }
}

variable "crew_cdn_price_class" {
  type        = string
  description = "CloudFront price class for the crew room address."
  default     = "PriceClass_100"

  validation {
    condition     = contains(["PriceClass_100", "PriceClass_200", "PriceClass_All"], var.crew_cdn_price_class)
    error_message = "crew_cdn_price_class must be PriceClass_100, PriceClass_200 or PriceClass_All."
  }
}

variable "crew_admin_emails" {
  type        = list(string)
  description = "Operators who may sign in to the crew room; each gets an invitation e-mail."
  default     = []
  validation {
    condition     = alltrue([for e in var.crew_admin_emails : can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", e))])
    error_message = "crew_admin_emails: every entry must be an e-mail address."
  }
}

variable "crew_app_repository" {
  type        = string
  default     = ""
  description = "Public GitHub repository (owner/repo) whose newest release holds the desktop app that the crew room offers. Empty = the crew room offers installing from the browser only."
  validation {
    condition     = can(regex("^([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)?$", var.crew_app_repository))
    error_message = "crew_app_repository: owner/repo, or empty."
  }
}

variable "slack_team_id" {
  type        = string
  default     = ""
  description = "Slack workspace ID (T…) authorized in Amazon Q Developer in chat applications. Optional: the crew room asks for it when the first Slack channel is chosen, and then remembers it. A value here is used until then."
  validation {
    condition     = can(regex("^(T[A-Z0-9]{8,12})?$", var.slack_team_id))
    error_message = "slack_team_id: the Slack workspace ID, like T0123ABCD, or empty."
  }
}

variable "max_investigations_per_day" {
  type        = number
  default     = 20
  description = "With the crew room on: at most this many investigations a day (UTC), tickets at most half of them. Above it a person gets the alarm or ticket."
  validation {
    condition     = var.max_investigations_per_day >= 1 && var.max_investigations_per_day <= 500 && floor(var.max_investigations_per_day) == var.max_investigations_per_day
    error_message = "max_investigations_per_day: a whole number between 1 and 500."
  }
}

variable "servicenow_mode" {
  type        = string
  default     = "off"
  description = "ServiceNow tickets: off, read (investigate them, never write to ServiceNow) or notes (also add work notes). Needs the crew room."
  validation {
    condition     = contains(["off", "read", "notes"], var.servicenow_mode)
    error_message = "servicenow_mode must be off, read or notes."
  }
  validation {
    condition     = var.servicenow_mode == "off" || var.crew_enabled
    error_message = "servicenow_mode needs crew_enabled = true."
  }
}

# --- Code fixes -------------------------------------------------------------------------

variable "code_fixes_enabled" {
  type        = bool
  default     = false
  description = "After the crew agent on a repository investigated one of its alarms, open a pull request with the fix it proposes (never pushed to the default branch). Needs the crew room and a GitHub App key in Secrets Manager."
  validation {
    condition     = !var.code_fixes_enabled || (var.crew_enabled && var.github_owner != "")
    error_message = "code_fixes_enabled needs crew_enabled = true and github_owner."
  }
}

variable "code_fix_auto_merge" {
  type        = bool
  default     = false
  description = "Turn on GitHub auto-merge for fix pull requests: they merge once the repository's required checks pass. Off: a person merges."
}

# --- Disk remediation -----------------------------------------------------------------

variable "disk_remediation_enabled" {
  type        = bool
  description = "Grow EBS volumes tagged devops-agent-disk-auto-grow=true when their disk_used_percent alarm fires, else tell the owner."
  default     = false
}

variable "disk_grow_percent" {
  type        = number
  description = "How much a volume grows per remediation, in percent of its size."
  default     = 50
  validation {
    condition     = var.disk_grow_percent >= 10 && var.disk_grow_percent <= 200
    error_message = "disk_grow_percent: between 10 and 200."
  }
}

variable "disk_max_gib" {
  type        = number
  description = "Never grow a volume beyond this size (GiB); a volume tag devops-agent-disk-max-gib can lower it."
  default     = 2048
  validation {
    condition     = var.disk_max_gib >= 1 && var.disk_max_gib <= 65536
    error_message = "disk_max_gib: between 1 and 65536."
  }
}

variable "first_contact_emails" {
  type        = list(string)
  description = "Get every disk remediation message (what was done, or what needs doing)."
  default     = []
  validation {
    condition     = alltrue([for e in var.first_contact_emails : can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", e))])
    error_message = "first_contact_emails: every entry must be an e-mail address."
  }
}

variable "owner_contacts" {
  type        = list(string)
  description = "owner=email entries: messages about servers tagged devops-agent-owner=<owner> go to that address."
  default     = []
  validation {
    condition     = alltrue([for e in var.owner_contacts : can(regex("^[A-Za-z0-9_.-]{1,64}=[^@\\s=]+@[^@\\s]+\\.[^@\\s]+$", e))])
    error_message = "owner_contacts: every entry must look like team-a=lead@example.com."
  }
  validation {
    condition     = length(distinct(concat([for e in var.first_contact_emails : lower(e)], [for e in var.owner_contacts : lower(split("=", e)[1])]))) == length(var.first_contact_emails) + length(var.owner_contacts)
    error_message = "owner_contacts: each e-mail may appear once across first_contact_emails and owner_contacts (one SNS subscription per address)."
  }
}

variable "assistant_enabled" {
  type        = bool
  default     = false
  description = "Help in the crew room: Claude, through Amazon Bedrock, answers questions about the app. Needs the bootstrap run with ASSISTANT_ENABLED=true."
  validation {
    condition     = !var.assistant_enabled || (var.crew_enabled && var.assistant_model_id != "" && var.assistant_clean_model_id != "")
    error_message = "assistant_enabled needs crew_enabled and both model ids."
  }
}

variable "assistant_model_id" {
  type        = string
  default     = ""
  description = "The model that answers: a model id (it runs in this Region) or the id of an inference profile."
  validation {
    condition     = var.assistant_model_id == "" || can(regex("^([a-z]+\\.)?anthropic\\.claude-[a-z0-9.:-]+$", var.assistant_model_id))
    error_message = "assistant_model_id: like eu.anthropic.claude-sonnet-5-5."
  }
}

variable "assistant_clean_model_id" {
  type        = string
  default     = ""
  description = "The small model that takes filler words out of dictated text."
  validation {
    condition     = var.assistant_clean_model_id == "" || can(regex("^([a-z]+\\.)?anthropic\\.claude-[a-z0-9.:-]+$", var.assistant_clean_model_id))
    error_message = "assistant_clean_model_id: like eu.anthropic.claude-haiku-5-5."
  }
}

variable "assistant_daily_usd" {
  type        = number
  default     = 5
  description = "About the most USD that Help may cost in a day (UTC), for the whole team."
  validation {
    condition     = var.assistant_daily_usd >= 1 && var.assistant_daily_usd <= 1000 && floor(var.assistant_daily_usd) == var.assistant_daily_usd
    error_message = "assistant_daily_usd: a whole number between 1 and 1000."
  }
}

variable "assistant_voice_region" {
  type        = string
  default     = ""
  description = "Region of Amazon Transcribe and Amazon Polly for dictating and talking to Help. Empty: no voice."
}

variable "model_choice_enabled" {
  type        = bool
  default     = false
  description = "People choose a model on Amazon Bedrock for each agent in the crew room, for its chat and fixes. Needs the bootstrap run with MODEL_CHOICE_ENABLED=true."
  validation {
    condition     = !var.model_choice_enabled || var.crew_enabled
    error_message = "model_choice_enabled needs crew_enabled."
  }
}

variable "models_allow_global" {
  type        = bool
  default     = false
  description = "Models may run through AWS's global routing, which can process data in any Region."
}

variable "model_tokens_per_day" {
  type        = number
  default     = 5000000
  description = "The most counted tokens in a day (UTC) for all chosen models together."
  validation {
    condition     = var.model_tokens_per_day >= 1000000 && var.model_tokens_per_day <= 1000000000 && floor(var.model_tokens_per_day) == var.model_tokens_per_day
    error_message = "model_tokens_per_day: a whole number between 1000000 and 1000000000."
  }
}

variable "model_review_project_id" {
  type        = string
  default     = ""
  description = "Bedrock project for the models that AWS offers only with a review. Empty: those models cannot be used."
  validation {
    condition     = can(regex("^(proj_[A-Za-z0-9_-]{1,100})?$", var.model_review_project_id))
    error_message = "model_review_project_id: like proj_abc123, or empty."
  }
}

variable "project_tag_key" {
  type        = string
  default     = "devops-agent-repo"
  description = "Tag that says which repository (project) an AWS resource or alarm belongs to. With the crew room on, an alarm goes to the agent on that repository, and a person is told about one without it."
  validation {
    condition     = can(regex("^[A-Za-z0-9_.:/=+@-]{1,128}$", var.project_tag_key))
    error_message = "project_tag_key: a valid AWS tag key."
  }
}
