---
name: security-findings
description: Playbook for triaging security findings (GuardDuty, Security Hub controls, IAM Access Analyzer external and unused access). Rank them, separate threats from misconfiguration, and escalate signs of compromise. Investigates only.
title: Sort security findings
summary: Ranks security findings, tells real threats from settings to fix, and raises the alarm on signs of an attack.
group: Security
acts: looks
---

# Security findings triage

1. **Signs of an attack come first.** GuardDuty findings of severity 7 or more,
   and any type that suggests a compromised resource or credential
   (`CryptoCurrency`, `Backdoor`, `Trojan`, `UnauthorizedAccess` from an unusual
   place, `Exfiltration`, root credential use). For these, stop and escalate to a
   person at once, as the standing instructions say. Give the resource, the
   finding type, first and last seen, and the count.
2. **Then group the rest.**
   - Security Hub: failed controls grouped by control, not by finding, with the
     number of resources each.
   - IAM Access Analyzer: resources shared outside the account or organization
     (public buckets, cross-account role trust), and unused roles, keys and
     permissions.
   - GuardDuty findings of lower severity, grouped by type.
3. **Threat, misconfiguration or expected?** Expected means a known scanner, a
   test account, or a documented exception: say what evidence shows it.
4. **Investigate only.** Never archive, suppress or resolve findings, never
   isolate instances, revoke sessions or deactivate keys, and never change
   policies. Never include secrets or personal data from logs.
5. **Report** to the security owner: escalations first, then the grouped
   findings ranked by risk, each with the recommended fix and who should make it.
