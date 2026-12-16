import pytest

from devops_agent_lambdas.chat import Answer, ChatFailed

GREETING = "Hey there. I can help with your AWS operations.\n\nWhat's on your mind?"


def start(index, kind="text", parent=None):
    return {"contentBlockStart": {"index": index, "type": kind, **({"parentId": parent} if parent else {})}}


def delta(index, text):
    return {"contentBlockDelta": {"index": index, "delta": {"textDelta": {"text": text}}}}


def stop(index, text=None, kind="text"):
    return {"contentBlockStop": {"index": index, "type": kind, **({"text": text} if text else {})}}


def read(events, title=""):
    answer = Answer()
    for event in events:
        answer.add(event)
    return answer.text(title)


def test_the_repeated_answer_and_the_chat_title_are_shown_once_and_not_at_all():
    events = [start(0), delta(0, GREETING[:20]), delta(0, GREETING[20:]), stop(0),
              start(1), stop(1, GREETING), start(2), stop(2, "Greeting and Initial Conversation Opening")]
    assert read(events, "Greeting and Initial Conversation Opening") == GREETING


def test_an_index_used_again_starts_a_new_block_instead_of_growing_the_old_one():
    events = [start(0), delta(0, GREETING), stop(0), start(0), delta(0, GREETING), stop(0)]
    assert read(events) == GREETING


def test_a_repeat_still_arriving_is_not_shown_while_it_streams():
    answer = Answer()
    for event in [start(0), delta(0, GREETING), stop(0), start(1), delta(1, GREETING[:10])]:
        answer.add(event)
    assert answer.text() == GREETING


def test_reasoning_tool_calls_and_subagent_work_stay_hidden():
    events = [start(0, "thinking"), delta(0, "let me think"), start(1, "tool_use"), delta(1, "{}"),
              start(2, parent="b1"), delta(2, "subagent notes"), start(3), delta(3, "Two alarms are firing.")]
    assert read(events) == "Two alarms are firing."


def test_separate_parts_of_one_answer_are_kept_apart():
    events = [start(0), delta(0, "Checking the logs."), start(1, "tool_use"), start(2), stop(2, "Found it: the disk is full.")]
    assert read(events) == "Checking the logs.\n\nFound it: the disk is full."


def test_a_failed_answer_raises_its_reason():
    with pytest.raises(ChatFailed, match="throttled"):
        read([start(0), delta(0, "Hi"), {"responseFailed": {"errorCode": "throttled"}}])


def test_the_shape_for_logs_has_no_text():
    answer = Answer()
    for event in [start(0), delta(0, "secret value"), start(1, "thinking")]:
        answer.add(event)
    assert answer.shape() == [("text", False, 12), ("thinking", False, 0)]
