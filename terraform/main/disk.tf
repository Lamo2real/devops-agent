# -----------------------------------------------------------------------------
# Disk remediation (optional, DISK_REMEDIATION_ENABLED in project.env).
#
#   disk alarm (disk_used_percent) ──► EventBridge ──► Lambda "disk-remediation"
#        │                                               │ 1 SSM "disk-report": which EBS volume, what is big
#        │                                               │ 2 tagged devops-agent-disk-auto-grow=true?
#        │                                               │ 3 snapshot ─► resize in place ─► SSM "disk-grow"
#        │                                               └ 4 SNS "owners": done, or why not and what to do
#        └──► alarm-trigger ──► AWS DevOps Agent investigation (root cause)
#
# Only volumes the customer tagged are ever changed (checked in code and in IAM).
# Nothing is deleted or shrunk; a snapshot is taken before every resize.
# -----------------------------------------------------------------------------

locals {
  disk_count = var.disk_remediation_enabled ? 1 : 0
  owner_contacts = {
    for entry in var.owner_contacts : entry => {
      owner = split("=", entry)[0]
      email = split("=", entry)[1]
    }
  }
}

# --- SSM documents: the only commands the function can run on servers ----------------

resource "aws_ssm_document" "disk_report" {
  count           = local.disk_count
  name            = "${local.name_prefix}-disk-report"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Read only: which disk is behind a mount path, how full it is, what uses the space."
    parameters = {
      MountPath = { type = "String", allowedPattern = "^/[A-Za-z0-9_./-]{0,200}$" }
    }
    mainSteps = [{
      action       = "aws:runShellScript"
      name         = "report"
      precondition = { StringEquals = ["platformType", "Linux"] }
      inputs = {
        timeoutSeconds = "90"
        runCommand = [
          "set -eu",
          "M='{{ MountPath }}'",
          "SRC=$(findmnt -n -o SOURCE --target \"$M\")",
          "TYPE=$(lsblk -no TYPE \"$SRC\" | head -1)",
          "PK=$(lsblk -no PKNAME \"$SRC\" | head -1)",
          "DISK=$${PK:-$(basename \"$SRC\")}",
          "echo \"source=$SRC\"",
          # Another path than M: nothing is mounted at M, and all of this is about the disk below it.
          "echo \"target=$(findmnt -n -o TARGET --target \"$M\")\"",
          "echo \"fstype=$(findmnt -n -o FSTYPE --target \"$M\")\"",
          "echo \"layout=$TYPE\"",
          "echo \"disk=$DISK\"",
          "echo \"serial=$(lsblk -dno SERIAL \"/dev/$DISK\" 2>/dev/null | tr -d ' -' || true)\"",
          # Can the grow document finish on this disk, and is the disk already bigger than its partition?
          "if [ \"$TYPE\" = part ]; then",
          "  P=/sys/class/block/$(basename \"$SRC\")",
          "  echo \"part_bytes=$(( $(cat \"$P/size\") * 512 ))\"",
          "  echo \"part_end_bytes=$(( ($(cat \"$P/start\") + $(cat \"$P/size\")) * 512 ))\"",
          "  LAST=$(cat /sys/class/block/\"$DISK\"/*/start | sort -n | tail -1)",
          "  if [ \"$(cat \"$P/start\")\" = \"$LAST\" ]; then echo last_partition=yes; else echo last_partition=no; fi",
          "  if command -v growpart >/dev/null; then echo growpart=yes; else echo growpart=no; fi",
          "  echo \"table=$(blkid -p -s PTTYPE -o value \"/dev/$DISK\" 2>/dev/null || true)\"",
          "fi",
          # ext4's own size: df leaves out its tables, which are large when it was made for many small files.
          "dumpe2fs -h \"$SRC\" 2>/dev/null | awk -F: '/^Block count/{c=$2} /^Block size/{s=$2} END{if (c && s) printf \"fs_bytes=%.0f\\n\", c*s}' || true",
          "df -P -k \"$M\" | tail -1 | awk '{print \"size_kb=\"$2; print \"used_kb=\"$3; print \"used_pct=\"$5}'",
          "echo \"top=$(timeout 45 du -xk --max-depth=1 \"$M\" 2>/dev/null | sort -rn | sed -n '2,6p' | awk '{printf \"%s %.1fG;\", $2, $1/1048576}' || true)\"",
        ]
      }
    }]
  })
}

resource "aws_ssm_document" "disk_grow" {
  count           = local.disk_count
  name            = "${local.name_prefix}-disk-grow"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Grow the partition and file system on a mount path to the size of its (already resized) disk. Never shrinks or deletes."
    parameters = {
      MountPath = { type = "String", allowedPattern = "^/[A-Za-z0-9_./-]{0,200}$" }
    }
    mainSteps = [{
      action       = "aws:runShellScript"
      name         = "grow"
      precondition = { StringEquals = ["platformType", "Linux"] }
      inputs = {
        timeoutSeconds = "180"
        runCommand = [
          "set -eu",
          "M='{{ MountPath }}'",
          "SRC=$(findmnt -n -o SOURCE --target \"$M\")",
          "FST=$(findmnt -n -o FSTYPE --target \"$M\")",
          "TYPE=$(lsblk -no TYPE \"$SRC\" | head -1)",
          "BEFORE=$(df -P -k \"$M\" | tail -1 | awk '{print $2}')",
          "if [ \"$TYPE\" = part ]; then",
          "  PK=$(lsblk -no PKNAME \"$SRC\" | head -1)",
          "  N=$(cat \"/sys/class/block/$(basename \"$SRC\")/partition\")",
          "  echo 1 > \"/sys/class/block/$PK/device/rescan\" 2>/dev/null || true",
          "  command -v growpart >/dev/null || { echo 'growpart is not installed (cloud-utils-growpart)'; exit 4; }",
          # growpart keeps its own files in memory: a full root disk has no room for them in /tmp.
          "  TMPDIR=$([ -d /dev/shm ] && echo /dev/shm || echo /run) growpart \"/dev/$PK\" \"$N\" || [ $? -eq 1 ]",
          "elif [ \"$TYPE\" = disk ]; then echo 1 > \"/sys/class/block/$(basename \"$SRC\")/device/rescan\" 2>/dev/null || true",
          "else echo \"unsupported disk layout: $TYPE\"; exit 3; fi",
          "case \"$FST\" in ext2|ext3|ext4) resize2fs \"$SRC\" ;; xfs) xfs_growfs -d \"$M\" ;; *) echo \"unsupported file system: $FST\"; exit 3 ;; esac",
          "df -P -k \"$M\" | tail -1 | awk '{print \"size_kb=\"$2; print \"used_kb=\"$3; print \"used_pct=\"$5}'",
          "AFTER=$(df -P -k \"$M\" | tail -1 | awk '{print $2}')",
          "[ \"$AFTER\" -gt \"$BEFORE\" ] || { echo \"file system did not grow ($BEFORE kB); is $SRC the last partition on the disk?\"; exit 5; }",
        ]
      }
    }]
  })
}

# --- Who hears about it -------------------------------------------------------------

resource "aws_sns_topic" "owners" {
  count = local.disk_count
  name  = "${local.name_prefix}-owners"
}

# First contacts get every message.
resource "aws_sns_topic_subscription" "first_contacts" {
  for_each  = var.disk_remediation_enabled ? toset(var.first_contact_emails) : toset([])
  topic_arn = aws_sns_topic.owners[0].arn
  protocol  = "email"
  endpoint  = each.value
}

# Owners get messages about servers tagged devops-agent-owner=<owner>.
resource "aws_sns_topic_subscription" "owners" {
  for_each      = var.disk_remediation_enabled ? local.owner_contacts : {}
  topic_arn     = aws_sns_topic.owners[0].arn
  protocol      = "email"
  endpoint      = each.value.email
  filter_policy = jsonencode({ owner = [each.value.owner] })
}

# --- Function ----------------------------------------------------------------------

resource "aws_iam_role" "disk" {
  count                = local.disk_count
  name                 = "${local.name_prefix}-fn-disk-remediation"
  description          = "Grows tagged EBS volumes when their disk alarm fires, after a snapshot"
  assume_role_policy   = data.aws_iam_policy_document.lambda_trust.json
  permissions_boundary = local.lambda_boundary_arn
}

data "aws_iam_policy_document" "disk" {
  count = local.disk_count
  statement {
    sid       = "Look"
    actions   = ["ec2:DescribeInstances", "ec2:DescribeVolumes", "ec2:DescribeVolumesModifications", "ec2:DescribeSnapshots"]
    resources = ["*"]
  }
  statement {
    sid       = "SnapshotTaggedVolumes"
    actions   = ["ec2:CreateSnapshot"]
    resources = ["arn:${local.partition}:ec2:${var.aws_region}:${local.account_id}:volume/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/devops-agent-disk-auto-grow"
      values   = ["true"]
    }
  }
  statement {
    sid       = "NewSnapshots"
    actions   = ["ec2:CreateSnapshot"]
    resources = ["arn:${local.partition}:ec2:${var.aws_region}::snapshot/*"]
  }
  # Tags only while creating a snapshot, never on existing ones.
  statement {
    sid       = "TagNewSnapshots"
    actions   = ["ec2:CreateTags"]
    resources = ["arn:${local.partition}:ec2:${var.aws_region}::snapshot/*"]
    condition {
      test     = "StringEquals"
      variable = "ec2:CreateAction"
      values   = ["CreateSnapshot"]
    }
  }
  statement {
    sid       = "GrowTaggedVolumes"
    actions   = ["ec2:ModifyVolume"]
    resources = ["arn:${local.partition}:ec2:${var.aws_region}:${local.account_id}:volume/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/devops-agent-disk-auto-grow"
      values   = ["true"]
    }
  }
  statement {
    sid     = "RunOnlyTheDiskDocuments"
    actions = ["ssm:SendCommand"]
    resources = [
      aws_ssm_document.disk_report[0].arn,
      aws_ssm_document.disk_grow[0].arn,
      "arn:${local.partition}:ec2:${var.aws_region}:${local.account_id}:instance/*",
    ]
  }
  statement {
    sid       = "ReadCommandResults"
    actions   = ["ssm:GetCommandInvocation"]
    resources = ["*"]
  }
  statement {
    sid       = "TellOwners"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.owners[0].arn]
  }
  # Failure destination: a run that dies is reported to the operators.
  statement {
    sid       = "ReportFailures"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }
  # Crew room on: the result goes into the alarm's case, and the desk tells people.
  dynamic "statement" {
    for_each = var.crew_enabled ? [1] : []
    content {
      sid       = "Cases"
      actions   = local.case_table_actions
      resources = [aws_dynamodb_table.crew[0].arn]
    }
  }
  dynamic "statement" {
    for_each = var.crew_enabled ? [1] : []
    content {
      sid       = "WakeTheDesk"
      actions   = ["lambda:InvokeFunction"]
      resources = [local.desk_arn]
    }
  }
  dynamic "statement" {
    for_each = var.crew_enabled ? [1] : []
    content {
      sid       = "FindTheProject"
      actions   = ["cloudwatch:ListTagsForResource"]
      resources = ["arn:${local.partition}:cloudwatch:${var.aws_region}:${local.account_id}:alarm:*"]
    }
  }
  # A project set to "Look and tell only" can be named by the tag of the server's Auto Scaling group.
  dynamic "statement" {
    for_each = var.crew_enabled ? [1] : []
    content {
      sid       = "FindWhatItWatches"
      actions   = ["tag:GetResources", "autoscaling:DescribeTags"]
      resources = ["*"]
    }
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.disk[0].arn}:*"]
  }
}

resource "aws_iam_role_policy" "disk" {
  count  = local.disk_count
  name   = "disk-remediation"
  role   = aws_iam_role.disk[0].id
  policy = data.aws_iam_policy_document.disk[0].json
}

resource "aws_cloudwatch_log_group" "disk" {
  count             = local.disk_count
  name              = "/aws/lambda/${local.name_prefix}-disk-remediation"
  retention_in_days = 90
}

resource "aws_lambda_function" "disk" {
  count            = local.disk_count
  function_name    = "${local.name_prefix}-disk-remediation"
  description      = "Grows tagged EBS volumes when their disk alarm fires, or tells the owner"
  role             = aws_iam_role.disk[0].arn
  runtime          = local.lambda_runtime
  architectures    = ["arm64"]
  handler          = "devops_agent_lambdas.disk_remediation.handler"
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 900
  memory_size      = 256

  environment {
    variables = merge({
      OWNERS_TOPIC_ARN     = aws_sns_topic.owners[0].arn
      DISK_REPORT_DOCUMENT = aws_ssm_document.disk_report[0].name
      DISK_GROW_DOCUMENT   = aws_ssm_document.disk_grow[0].name
      DISK_GROW_PERCENT    = tostring(var.disk_grow_percent)
      DISK_MAX_GIB         = tostring(var.disk_max_gib)
      ALARM_NAME_PREFIXES  = join(",", var.alarm_name_prefixes)
      NAME_PREFIX          = local.name_prefix
      ACCOUNT_ID           = local.account_id
      PROJECT_TAG_KEY      = var.project_tag_key
      CREW_TABLE_NAME      = var.crew_enabled ? aws_dynamodb_table.crew[0].name : ""
      CODE_FIXES_ENABLED   = tostring(var.code_fixes_enabled)
      LOG_LEVEL            = "INFO"
    }, local.case_env, var.crew_enabled ? { DEDUP_WINDOW_MINUTES = tostring(var.dedup_window_minutes), CREW_URL = local.crew_url } : {})
  }

  depends_on = [aws_iam_role_policy.disk, aws_cloudwatch_log_group.disk]
}

# Never retried: a second run could resize twice. The owners hear about every
# failure from the function itself, in plain words; the raw failure record goes
# to the operators' alerts topic, next to the errors alarm below.
resource "aws_lambda_function_event_invoke_config" "disk" {
  count                        = local.disk_count
  function_name                = aws_lambda_function.disk[0].function_name
  maximum_retry_attempts       = 0
  maximum_event_age_in_seconds = 3600
  destination_config {
    on_failure {
      destination = aws_sns_topic.alerts.arn
    }
  }
}

resource "aws_cloudwatch_event_rule" "disk" {
  count       = local.disk_count
  name        = "${local.name_prefix}-disk-alarm-to-remediation"
  state       = "ENABLED"
  description = "Disk usage alarms entering ALARM start the disk remediation"
  event_pattern = jsonencode({
    source        = ["aws.cloudwatch"]
    "detail-type" = ["CloudWatch Alarm State Change"]
    detail = {
      alarmName     = [for p in var.alarm_name_prefixes : { prefix = p }]
      state         = { value = ["ALARM"] }
      configuration = { metrics = { metricStat = { metric = { name = ["disk_used_percent"] } } } }
    }
  })
}

resource "aws_cloudwatch_event_target" "disk" {
  count = local.disk_count
  rule  = aws_cloudwatch_event_rule.disk[0].name
  arn   = aws_lambda_function.disk[0].arn
  dead_letter_config {
    arn = aws_sqs_queue.dlq.arn
  }
}

resource "aws_lambda_permission" "disk" {
  count         = local.disk_count
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.disk[0].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.disk[0].arn
}

resource "aws_cloudwatch_metric_alarm" "disk_errors" {
  count               = local.disk_count
  alarm_name          = "${local.name_prefix}-disk-remediation-errors"
  alarm_description   = "The disk remediation failed; the owners were told, check its logs."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.disk[0].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}
