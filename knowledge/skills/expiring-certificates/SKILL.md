---
name: expiring-certificates
description: Playbook for certificates, keys and secrets that expire or are never rotated (ACM DaysToExpiry, failed renewals, old IAM access keys, Secrets Manager rotation off or failing). List what runs out and when, without reading secret values.
title: Catch expiring certificates and keys
summary: Lists certificates, access keys and secrets that run out or were never changed, and how to renew them in time.
group: Security
acts: suggests
---

# Expiring certificates, keys and secrets

1. **Certificates (ACM).** `DaysToExpiry` per certificate, status, type and
   where it is in use. DNS validated certificates in use renew on their own;
   imported and email validated ones do not. A renewal stuck in
   `PENDING_VALIDATION` usually means the validation CNAME record was removed:
   name the record.
2. **IAM access keys.** From the credential report: keys older than 90 days,
   keys never used or unused for 90 days, and users with two active keys. Name
   the user and the key id, never the secret.
3. **Secrets Manager.** Secrets with rotation off, `LastRotatedDate` older than
   their rotation rule, and rotation function errors in its logs.
4. **Read metadata only.** Never read, print or copy a secret value, private
   key or password, not even to check it.
5. **Do not renew, rotate, deactivate or delete anything yourself.** Recommend,
   per item: the action, by when, and how to make it lasting (DNS validation,
   rotation on, roles instead of access keys), as a change in code when the
   resource is managed there (file, current value, new value).
6. **Report** to the owner of each item, ordered by days left: what expires,
   when, what breaks then, and the action.
