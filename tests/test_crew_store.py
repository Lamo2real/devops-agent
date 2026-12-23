"""crew.store.Store against a stubbed DynamoDB client: the exact conditional
writes behind "one agent per repository" and "one deploy at a time"."""

import re

import boto3
import pytest
from boto3.dynamodb.conditions import ConditionExpressionBuilder, Key
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from devops_agent_lambdas.crew.store import Store

KEY = {"pk": "REPO", "sk": "orders-service"}


class Condition:
    """Matches a boto3 condition by the DynamoDB expression it builds, written
    with names and values in place, e.g. "attribute_exists(pk)"."""

    def __init__(self, expected: str):
        self.expected = expected

    def __eq__(self, condition) -> bool:
        built = ConditionExpressionBuilder().build_expression(condition)
        names, values = built.attribute_name_placeholders, built.attribute_value_placeholders
        text = re.sub(r"#n\d+", lambda m: names[m.group()], built.condition_expression)
        return re.sub(r":v\d+", lambda m: repr(values[m.group()]), text) == self.expected

    def __repr__(self) -> str:
        return f"Condition({self.expected!r})"


@pytest.fixture()
def stub():
    table = boto3.resource("dynamodb", region_name="eu-north-1",
                           aws_access_key_id="test", aws_secret_access_key="test").Table("crew")
    with Stubber(table.meta.client) as stubber:
        yield Store(table), stubber
        stubber.assert_no_pending_responses()


def refuse(stubber, operation, code="ConditionalCheckFailedException"):
    stubber.add_client_error(operation, service_error_code=code, http_status_code=400)


def test_claim_sets_the_flag_unless_a_fresh_claim_holds_it(stub):
    store, stubber = stub
    stubber.add_response("update_item", {}, {
        "TableName": "crew",
        "Key": {"pk": "AGENT", "sk": "a1"},
        "UpdateExpression": "SET #f = :now",
        "ConditionExpression": Condition(
            "(attribute_exists(pk) AND ((attribute_not_exists(applying) OR applying = 0) OR applying < 4000))"),
        "ExpressionAttributeNames": {"#f": "applying"},
        "ExpressionAttributeValues": {":now": 5000},
    })
    assert store.claim("AGENT", "a1", "applying", now_ms=5000, stale_ms=1000) is True
    refuse(stubber, "update_item")
    assert store.claim("AGENT", "a1", "applying", now_ms=5000, stale_ms=1000) is False


def test_take_sets_the_holder_only_if_free_or_already_theirs(stub):
    store, stubber = stub
    stubber.add_response("update_item", {}, {
        "TableName": "crew",
        "Key": KEY,
        "UpdateExpression": "SET #f = :me",
        "ConditionExpression": Condition(
            "(attribute_exists(pk) AND ((attribute_not_exists(agent) OR agent = '') OR agent = 'a1'))"),
        "ExpressionAttributeNames": {"#f": "agent"},
        "ExpressionAttributeValues": {":me": "a1"},
    })
    assert store.take("REPO", "orders-service", "agent", "a1") is True
    refuse(stubber, "update_item")
    assert store.take("REPO", "orders-service", "agent", "a2") is False


def test_give_back_clears_the_holder_only_for_that_holder(stub):
    store, stubber = stub
    stubber.add_response("update_item", {}, {
        "TableName": "crew",
        "Key": KEY,
        "UpdateExpression": "SET #f = :none",
        "ConditionExpression": Condition("(attribute_exists(pk) AND agent = 'a1')"),
        "ExpressionAttributeNames": {"#f": "agent"},
        "ExpressionAttributeValues": {":none": ""},
    })
    store.give_back("REPO", "orders-service", "agent", "a1")
    refuse(stubber, "update_item")
    store.give_back("REPO", "orders-service", "agent", "a2")  # someone else holds it: nothing to do


def test_release_zeroes_the_flag_of_an_existing_item(stub):
    store, stubber = stub
    stubber.add_response("update_item", {}, {
        "TableName": "crew",
        "Key": {"pk": "AGENT", "sk": "a1"},
        "UpdateExpression": "SET #f = :zero",
        "ConditionExpression": Condition("attribute_exists(pk)"),
        "ExpressionAttributeNames": {"#f": "chatting"},
        "ExpressionAttributeValues": {":zero": 0},
    })
    store.release("AGENT", "a1", "chatting")
    refuse(stubber, "update_item")
    store.release("AGENT", "a1", "chatting")  # the agent was dismissed meanwhile


def test_create_puts_only_a_new_item(stub):
    store, stubber = stub
    stubber.add_response("put_item", {}, {
        "TableName": "crew",
        "Item": {"name": "orders-service", "agent": "", "pk": "REPO", "sk": "orders-service"},
        "ConditionExpression": Condition("attribute_not_exists(pk)"),
    })
    assert store.create("REPO", "orders-service", {"name": "orders-service", "agent": ""}) is True
    refuse(stubber, "put_item")
    assert store.create("REPO", "orders-service", {"name": "orders-service", "agent": ""}) is False


def test_delete_unless_held_never_deletes_from_under_a_holder(stub):
    store, stubber = stub
    stubber.add_response("delete_item", {}, {
        "TableName": "crew",
        "Key": KEY,
        "ConditionExpression": Condition("(attribute_not_exists(agent) OR agent = '')"),
    })
    assert store.delete_unless_held("REPO", "orders-service", "agent") is True
    refuse(stubber, "delete_item")
    assert store.delete_unless_held("REPO", "orders-service", "agent") is False


def test_set_fields_updates_only_an_existing_item(stub):
    store, stubber = stub
    stubber.add_response("update_item", {}, {
        "TableName": "crew",
        "Key": {"pk": "AGENT", "sk": "a1"},
        "UpdateExpression": "SET #a0 = :v0, #a1 = :v1",
        "ConditionExpression": Condition("attribute_exists(pk)"),
        "ExpressionAttributeNames": {"#a0": "status", "#a1": "error"},
        "ExpressionAttributeValues": {":v0": "ready", ":v1": ""},
    })
    store.set_fields("AGENT", "a1", {"status": "ready", "error": ""})
    store.set_fields("AGENT", "a1", {})  # nothing to write: no call


def test_upsert_writes_the_fields_whether_or_not_the_item_exists(stub):
    store, stubber = stub
    stubber.add_response("update_item", {}, {
        "TableName": "crew",
        "Key": {"pk": "HOOK", "sk": "github"},
        "UpdateExpression": "SET #a0 = :v0",
        "ExpressionAttributeNames": {"#a0": "seenAt"},
        "ExpressionAttributeValues": {":v0": 1700000000000},
    })
    store.upsert("HOOK", "github", {"seenAt": 1700000000000})


@pytest.mark.parametrize("call, operation", [
    (lambda s: s.claim("AGENT", "a1", "applying", 5000, 1000), "update_item"),
    (lambda s: s.release("AGENT", "a1", "applying"), "update_item"),
    (lambda s: s.take("REPO", "orders-service", "agent", "a1"), "update_item"),
    (lambda s: s.give_back("REPO", "orders-service", "agent", "a1"), "update_item"),
    (lambda s: s.create("REPO", "orders-service", {}), "put_item"),
    (lambda s: s.delete_unless_held("REPO", "orders-service", "agent"), "delete_item"),
])
def test_other_errors_are_raised_not_read_as_a_refusal(stub, call, operation):
    store, stubber = stub
    refuse(stubber, operation, code="ProvisionedThroughputExceededException")
    with pytest.raises(ClientError, match="ProvisionedThroughputExceeded"):
        call(store)


def test_list_reads_consistently_like_get(stub):
    store, stubber = stub
    stubber.add_response("query", {"Items": [{"pk": {"S": "REPO"}, "sk": {"S": "orders-service"}}]}, {
        "TableName": "crew",
        "KeyConditionExpression": Key("pk").eq("REPO"),
        "ScanIndexForward": True,
        "ConsistentRead": True,
    })
    assert store.list("REPO") == [KEY]


def test_numbers_come_back_as_json_numbers(stub):
    store, stubber = stub
    stubber.add_response("get_item", {"Item": {
        "pk": {"S": "AGENT"}, "sk": {"S": "a1"}, "applying": {"N": "0"}, "share": {"N": "0.5"},
        "applied": {"M": {"repos": {"L": [{"N": "7"}]}}},
    }}, {"TableName": "crew", "Key": {"pk": "AGENT", "sk": "a1"}, "ConsistentRead": True})
    item = store.get("AGENT", "a1")
    assert item["applying"] == 0 and type(item["applying"]) is int
    assert item["share"] == 0.5 and item["applied"]["repos"] == [7]
