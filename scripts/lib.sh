#!/usr/bin/env bash
# Shared helpers for the scripts in this folder. Source it, do not run it.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD="$ROOT/build"
PY="${PYTHON:-python3}"
CONFIG=("$PY" "$ROOT/scripts/config.py")

log()  { printf '\033[1;34m==>\033[0m %s\n' "$*" >&2; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

need() { command -v "$1" >/dev/null 2>&1 || die "$1 is required but not installed"; }

cfg() { "${CONFIG[@]}" get "$1"; }

# Stop because AWS did not let us in: our words, then what the AWS CLI said (the file it wrote to).
sign_in_failed() {
  local said
  # The log on GitHub can be public, and AWS names the account in some errors.
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    said="$(sed -E '/^[[:space:]]*$/d; s/[0-9]{12}/<account>/g' "$2")"
  else
    said="$(sed '/^[[:space:]]*$/d' "$2")"
  fi
  rm -f "$2"
  [[ -z "$said" ]] || die "$1"$'\n'"AWS says: $said"
  die "$1"
}

# Make sure the AWS credentials in use belong to the configured account.
# With AWS_PROFILE (SSO, MFA or assume-role profiles), the CLI resolves the
# session once and Terraform gets plain temporary credentials, because the
# Terraform AWS provider cannot prompt for MFA or reuse the CLI cache.
check_aws_account() {
  need aws
  local errors
  errors="$(mktemp)"
  if [[ -n "${AWS_PROFILE:-}" ]]; then
    # An explicit profile wins: drop credentials left in the shell environment
    # (they would otherwise take precedence over AWS_PROFILE).
    unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_CREDENTIAL_EXPIRATION
    local creds
    creds="$(aws configure export-credentials --profile "$AWS_PROFILE" --format env 2>"$errors")" \
      || sign_in_failed "cannot get credentials for profile $AWS_PROFILE (run: aws sts get-caller-identity --profile $AWS_PROFILE)" "$errors"
    eval "$creds"
    unset AWS_PROFILE
  fi
  local expected actual
  expected="$(cfg AWS_ACCOUNT_ID)"
  actual="$(aws sts get-caller-identity --query Account --output text 2>"$errors")" \
    || sign_in_failed "no valid AWS credentials (set AWS_PROFILE or run aws sso login)" "$errors"
  rm -f "$errors"
  if [[ "$actual" != "$expected" ]]; then
    # The log on GitHub can be public. On an administrator's own computer the numbers help.
    [[ "${GITHUB_ACTIONS:-}" != true ]] || die "the credentials are for another account than the AWS_ACCOUNT_ID in project.env"
    die "credentials are for account $actual but project.env says AWS_ACCOUNT_ID=$expected"
  fi
  export AWS_REGION="$(cfg AWS_REGION)"
  export AWS_DEFAULT_REGION="$AWS_REGION"
  log "AWS account $actual, region $AWS_REGION"
}
