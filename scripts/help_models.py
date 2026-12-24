#!/usr/bin/env python3
"""Turn on the Claude models of Help (ASSISTANT_ENABLED), with the administrator's own sign-in.

    make bootstrap                      runs this last
    make bootstrap ONLY=help-models     runs only this: after "no", or for another ASSISTANT_MODEL

AWS sells these models through AWS Marketplace: the first call to a model in an account accepts Anthropic's
terms and starts a subscription. So this asks first. ASSISTANT_ACCEPT_TERMS=yes in the shell answers yes;
AUTO_APPROVE, which is about Terraform, does not. It then waits until AWS says that the subscription is there,
because AWS lets calls through for some minutes before it is.
https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html

Exit code 0: every model works, or the answer was no. 1: something is left to do, and it says what.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

import config

WAIT_SECONDS = 15 * 60      # as long as AWS says it can take
REFUSED_SECONDS = 3 * 60    # AWS refused the call and set nothing up: it will not come by itself
ASK_EVERY = 15

TERMS = """
Help uses Claude models from Anthropic through AWS Marketplace. Using them accepts Anthropic's terms
and adds cost to your AWS bill. ASSISTANT_ENABLED=true means you want this.
Terms: https://aws.amazon.com/legal/bedrock/third-party-models/
"""
NOT_NOW = """
Not now, then. This does not refuse the terms: with ASSISTANT_ENABLED=true, the first question somebody
asks Help could accept them. To refuse, set ASSISTANT_ENABLED=false.
To turn the models on later: make bootstrap ONLY=help-models
"""
RIGHTS = ("Your AWS sign-in needs aws-marketplace:Subscribe, aws-marketplace:Unsubscribe, aws-marketplace:ViewSubscriptions, "
          "bedrock:InvokeModel and bedrock:GetFoundationModelAvailability, and the account a valid payment method.")
SALES = ("AWS gives some accounts access to a model separately. If your organization does not block Amazon Bedrock or any of "
         "its Regions, ask AWS Sales for access: https://aws.amazon.com/contact-us/sales-support/")


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def base_id(model: str) -> str:
    """The model behind an inference profile: eu.anthropic.claude-... is anthropic.claude-..."""
    return model[model.index("anthropic."):]


def agreement(bedrock: Any, model: str) -> tuple[str, str]:
    """What AWS says about the subscription: AVAILABLE, PENDING, NOT_AVAILABLE or ERROR, and why."""
    answer = bedrock.get_foundation_model_availability(modelId=base_id(model))["agreementAvailability"]
    return answer["status"], answer.get("errorMessage", "")


def call(runtime: Any, model: str) -> str:
    """One tiny question. The error code of AWS, or nothing when it answered."""
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        runtime.converse(modelId=model, messages=[{"role": "user", "content": [{"text": "Say OK."}]}],
                         inferenceConfig={"maxTokens": 16})
    except ClientError as exc:
        return exc.response["Error"]["Code"]
    except BotoCoreError as exc:
        return type(exc).__name__
    return ""


def accepted(answer: Callable[[str], str]) -> bool:
    if os.environ.get("ASSISTANT_ACCEPT_TERMS", "").strip().lower() == "yes":
        return True
    try:
        return answer("Turn the models on now? (y/N) ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def turn_on(models: list[str], bedrock: Any, runtime: Any, answer: Callable[[str], str] = input,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> int:
    waiting = [m for m in models if agreement(bedrock, m)[0] != "AVAILABLE"]
    if waiting:
        say(TERMS)
        if not accepted(answer):
            say(NOT_NOW)
            return 0
    refused = {m: call(runtime, m) for m in models}
    start, trouble = clock(), {}
    if waiting:
        say("AWS is turning the models on. This can take 15 minutes.")
    while waiting:
        for model in list(waiting):
            status, why = agreement(bedrock, model)
            if status == "AVAILABLE":
                waiting.remove(model)
                refused[model] = refused[model] and call(runtime, model)
            elif status == "ERROR":
                waiting.remove(model)
                trouble[model] = f"AWS could not finish the subscription: {why or 'it does not say why'}\n  {RIGHTS}"
            elif refused[model] and status == "NOT_AVAILABLE" and clock() - start >= REFUSED_SECONDS:
                waiting.remove(model)
                trouble[model] = f"AWS did not start the subscription ({refused[model]}).\n  {RIGHTS}"
            elif clock() - start >= WAIT_SECONDS:
                waiting.remove(model)
                trouble[model] = ("AWS is still turning it on after 15 minutes. Look again later with: "
                                  f"make bootstrap ONLY=help-models\n  {RIGHTS}")
        if waiting:
            sleep(ASK_EVERY)
    for model in models:
        if model not in trouble and refused[model]:
            trouble[model] = (f"the subscription is there, but AWS still refuses the call ({refused[model]}).\n  {SALES}"
                              if refused[model] == "AccessDeniedException" else
                              f"the subscription is there, but a test call failed ({refused[model]}). Try again in a few "
                              "minutes with: make bootstrap ONLY=help-models")
        say(f"{model}: {trouble.get(model, 'on')}")
    return 1 if trouble else 0


def main() -> int:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    cfg = config.load_file(Path(os.environ.get("PROJECT_ENV_FILE", str(config.DEFAULT_ENV_FILE))))
    models = list(dict.fromkeys(m for m in cfg.assistant_model_ids if m))
    if not models:
        say("Help is off: set ASSISTANT_ENABLED=true in project.env first")
        return 1
    region = cfg["AWS_REGION"]
    try:
        return turn_on(models, boto3.client("bedrock", region_name=region), boto3.client("bedrock-runtime", region_name=region))
    except (ClientError, BotoCoreError) as exc:
        say(f"AWS refused or did not answer: {exc}\n{RIGHTS}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
