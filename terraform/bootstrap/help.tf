# Help in the crew room (ASSISTANT_ENABLED): a private bucket for the pictures and files people send
# with a question. It is made here, so the deploy and plan roles need no right to manage buckets.
# scripts/bootstrap.sh must never take it for the state bucket: that one is called "state".

resource "aws_s3_bucket" "help" {
  count  = var.assistant_enabled ? 1 : 0
  bucket = local.help_bucket_name
  # Nothing in it lives longer than a day or two: turning Help off deletes it with what is left.
  force_destroy = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "help" {
  count  = var.assistant_enabled ? 1 : 0
  bucket = aws_s3_bucket.help[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "help" {
  count                   = var.assistant_enabled ? 1 : 0
  bucket                  = aws_s3_bucket.help[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "help" {
  count  = var.assistant_enabled ? 1 : 0
  bucket = aws_s3_bucket.help[0].id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "help" {
  count  = var.assistant_enabled ? 1 : 0
  bucket = aws_s3_bucket.help[0].id
  rule {
    id     = "delete-after-a-day"
    status = "Enabled"
    filter {}
    expiration {
      days = 1
    }
  }
}

data "aws_iam_policy_document" "help_bucket" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [local.help_bucket_arn, "${local.help_bucket_arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "help" {
  count      = var.assistant_enabled ? 1 : 0
  bucket     = aws_s3_bucket.help[0].id
  policy     = data.aws_iam_policy_document.help_bucket.json
  depends_on = [aws_s3_bucket_public_access_block.help]
}
