variable "project_name" {
  type        = string
  description = "PROJECT_NAME from project.env."
}

variable "environment" {
  type        = string
  description = "ENVIRONMENT from project.env. Also the GitHub environment allowed to deploy."
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,15}$", var.environment)) && length("${var.project_name}-${var.environment}") <= 36
    error_message = "environment: lowercase, max 16 characters, and project_name-environment max 36 characters (IAM name limits)."
  }
}

variable "aws_account_id" {
  type        = string
  description = "Account the stack is deployed to. Terraform refuses to run against any other account."
}

variable "aws_region" {
  type        = string
  description = "Region for the state bucket and the main stack."
}

variable "state_bucket_name" {
  type        = string
  description = "Name of the S3 bucket for Terraform state."
}

variable "manage_state_bucket" {
  type        = bool
  description = "Create and manage the state bucket. false when another environment of the project already created it."
  default     = true
}

variable "github_repository" {
  type        = string
  description = "owner/repo of the fork that deploys this template."
  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "github_repository must be owner/repo."
  }
}

variable "github_oidc_sub_prefix" {
  type        = string
  description = "Prefix of the GitHub OIDC sub claim. Empty = repo:<github_repository>. Repositories with immutable subject claims use repo:<owner>@<owner id>/<repo>@<repo id>."
  default     = ""
  validation {
    condition     = var.github_oidc_sub_prefix == "" || can(regex("^repo:[^:\\s]+$", var.github_oidc_sub_prefix))
    error_message = "github_oidc_sub_prefix must look like repo:owner/repo or repo:owner@123/repo@456."
  }
}

variable "create_github_oidc_provider" {
  type        = bool
  description = "Create the GitHub OIDC provider. Set false if the account already has one."
  default     = true
}

variable "github_token_mode" {
  type        = bool
  description = "GITHUB_MODE=token: the main state holds the GitHub token, so the plan role may not read it."
  default     = false
}

variable "crew_cdn_enabled" {
  type        = bool
  description = "CREW_CDN_ENABLED: the deploy role may create the crew room's CloudFront address."
  default     = false
}

variable "disk_remediation_enabled" {
  type        = bool
  description = "DISK_REMEDIATION_ENABLED: the disk fix may run its own two documents on servers."
  default     = false
}

variable "assistant_enabled" {
  type        = bool
  description = "ASSISTANT_ENABLED: Help in the crew room may use the Claude models and voice, and has a bucket for the files people send it."
  default     = false
}

variable "model_choice_enabled" {
  type        = bool
  description = "MODEL_CHOICE_ENABLED: the crew room's agents may use the models on Amazon Bedrock that people choose, and one read-only role."
  default     = false
}

variable "tags" {
  type        = map(string)
  description = "Tags applied to every resource."
  default     = {}
}
