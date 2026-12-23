# Crew room address on CloudFront (optional, CREW_CDN_ENABLED).
#
# CloudFront sits in front of the crew Lambda function URL and gives the app a
# stable https://<id>.cloudfront.net address. Nothing is cached: every request,
# pages and API calls alike, goes to the function, so a deploy shows at once
# and no signed-in answer is ever served to someone else. The function URL keeps
# working; the app checks the Cognito token on every API call either way.
#
# Needs the bootstrap from a release that allows CloudFront for the deploy role.

locals {
  crew_cdn_count = var.crew_enabled && var.crew_cdn_enabled ? 1 : 0
  # AWS managed policies (fixed ids, the same in every account).
  cdn_caching_disabled      = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad" # Managed-CachingDisabled
  cdn_all_viewer_minus_host = "b689b0a8-53d0-40ab-baf2-68738e2966ac" # Managed-AllViewerExceptHostHeader
  crew_url_host             = var.crew_enabled ? trimsuffix(trimprefix(aws_lambda_function_url.crew[0].function_url, "https://"), "/") : ""

  # The address people use, ending in /. The Lambdas that send messages get it as CREW_URL.
  # The crew Lambda itself cannot: its address exists only after it does.
  crew_url = !var.crew_enabled ? "" : (local.crew_cdn_count == 1
    ? "https://${aws_cloudfront_distribution.crew[0].domain_name}/"
  : aws_lambda_function_url.crew[0].function_url)
}

resource "aws_cloudfront_distribution" "crew" {
  count           = local.crew_cdn_count
  enabled         = true
  comment         = "${local.name_prefix} crew room"
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = var.crew_cdn_price_class

  origin {
    origin_id   = "crew"
    domain_name = local.crew_url_host

    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
      # Recruiting an agent can take a while; CloudFront's longest wait without a quota raise.
      origin_read_timeout = 60
    }
  }

  default_cache_behavior {
    target_origin_id         = "crew"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    compress                 = true
    cache_policy_id          = local.cdn_caching_disabled
    origin_request_policy_id = local.cdn_all_viewer_minus_host
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }

  # The deploy role may only create and manage distributions with this tag.
  tags = { "devops-agent-crew" = local.name_prefix }
}
