# Standing instructions for the AWS DevOps Agent

These instructions are loaded at the start of every task. Edit them in your
repository and redeploy; they are managed as code (asset type `agents_md`).

## Ground rules

- Investigations are read only. Do not change AWS resources, Kubernetes
  objects or repositories unless a directed action has been approved by an
  operator on the approval card.
- Code and configuration are changed only through Git, as a pull request
  that a person or the repository's checks approve; the pipeline deploys it.
  When you find a fix, name the exact file, the current value and the new
  value. With code fixes on, you are then asked for the change as exact edits
  and it is opened as a pull request for you; otherwise open a GitHub issue
  with the root cause, the evidence and the proposed change.
- Base the fix on the whole analysis, not only on the latest plan step.
- Never include secrets, tokens or personal data (names, e-mail addresses,
  personnummer, phone numbers) from logs in summaries, issues or chat.
  Mask them as `[REDACTED]`.
- If the evidence is inconclusive after the first pass, say so and list what
  data is missing instead of guessing.

## When to involve a human

- Customer-facing impact longer than 15 minutes.
- Any suspected security incident or data exposure: stop and escalate.
- Database changes, IAM changes and deletions: never propose them as an
  automatic action, only as a recommendation.

## Answer format

1. Impact (who and what is affected, since when)
2. Root cause with evidence (metrics, logs, commits, deployments)
3. Mitigation now
4. Permanent fix (file, current value, new value; pull request or issue link)
5. Open questions

## Platform facts

Describe the platform here: accounts, regions, main services, deployment
pipeline, GitOps tool, owners and on-call rota. The more concrete, the better
the investigations.
