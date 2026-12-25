"""cases: every alarm and ticket becomes one case, whatever happens at the same time, halfway, twice
or in the wrong order. The table is MemoryDb; the real adapter's requests are checked at the end."""

import io
import json
import os
import random
import re
import threading
import traceback
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import ANY, Stubber

from devops_agent_lambdas import alarms, cases, notify, outbound, table
from memory_db import Crash, MemoryDb, db  # noqa: F401 - the db fixture

NOW = 1_796_985_600  # 2026-12-11T10:40:00Z
ARN = "arn:aws:cloudwatch:eu-north-1:123456789012:alarm:symptom-orders-disk"
HOUR, DAY = 3600, 24 * 3600


@pytest.fixture(autouse=True)
def quick(monkeypatch, db):  # noqa: F811
    monkeypatch.setattr(cases, "_pause_between", lambda turn: None)
    db.items[("SETTING", "notify")] = {"pk": "SETTING", "sk": "notify", "slackChannel": "C0123ABCD"}


def stamp(at):
    return cases._iso(at).replace("Z", "+0000")


def alarm(at=NOW, arn=ARN, **more):
    return {"name": arn.split(":", 6)[6], "arn": arn, "region": "eu-north-1", "account": "123456789012", "timestamp": stamp(at),
            "previous": "OK", "reason": "over the limit", "reason_data": "", "description": "", "metrics": [], **more}


def ticket(updated="2026-12-11 10:40:00", active=True, **more):
    return {"sysId": "a" * 32, "number": "INC0010001", "url": "https://example.service-now.com/x", "instance": "example",
            "short": "Orders are slow", "createdOn": "2026-12-11 10:30:00", "updatedOn": updated, "active": active, **more}


def opened(state="NEW", arn=ARN, at=NOW, **fields):
    """A case of this alarm in this state."""
    case, how = cases.open_alarm(alarm(at, arn), 60, now=at)
    assert how == "new"
    cid = case["sk"]
    if state != "NEW":
        assert cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": f"task-{cid[-4:]}"}, now=at) == "moved"
    if state in ("PR_OPEN", "MERGED"):
        cases.move(cid, ("INVESTIGATING",), "PR_OPEN", {"links": {"pr": "https://github.com/acme-ab/orders/pull/7"}}, now=at)
    if state == "MERGED":
        cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": at}, now=at)
    if state == "HANDED_OVER":
        cases.hand_over(cid, fields.pop("code", "no-code-fix"), now=at, **fields)
    return cid


def note(key="working", kind=notify.WORKING, text="An agent is looking."):
    return notify.note(key, kind, text)


def says(db, key=""):  # noqa: F811
    return [j for j in db.jobs("say") if not key or j["key"] == key]


def state(cid):
    return cases.get(cid)["state"]


# --- one alarm, one case ----------------------------------------------------------------------

def test_a_new_alarm_is_a_case_a_route_and_a_start_job_in_one_write(db):  # noqa: F811
    case, how = cases.open_alarm(alarm(), 60, now=NOW)
    assert how == "new" and db.writes == 1
    assert re.fullmatch(r"20261211T104000Z-a-[0-9a-f]{12}", case["sk"])
    stored = cases.get(case["sk"])
    assert stored["state"] == "NEW" and stored["alarm"]["arn"] == ARN and stored["expires_at"] == NOW + 90 * DAY
    assert cases.route_of(ARN)["caseId"] == case["sk"]
    assert notify.links_of(stored) == [("Alarm", "https://eu-north-1.console.aws.amazon.com/cloudwatch/home?region=eu-north-1"
                                                 "#alarmsV2:alarm/symptom-orders-disk")]
    job, = db.jobs()
    assert job["sk"] == f"{case['sk']}#1#start#desk" and job["kind"] == "start" and job["dueAt"] == NOW and "expires_at" not in job


def test_the_same_event_again_or_in_the_other_lambda_finds_the_same_case(db):  # noqa: F811
    first, _ = cases.open_alarm(alarm(), 60, now=NOW)
    again, how = cases.open_alarm(alarm(), 60, now=NOW + 5)
    assert how == "resumed" and again["sk"] == first["sk"] and again["firedCount"] == 1 and len(db.jobs()) == 1


def test_two_lambdas_with_one_event_at_the_same_moment_make_one_case(db):  # noqa: F811
    other = []
    db.before_write.append(lambda: other.append(cases.open_alarm(alarm(), 60, now=NOW)))
    case, how = cases.open_alarm(alarm(), 60, now=NOW)
    assert (how, other[0][1]) == ("resumed", "new") and case["sk"] == other[0][0]["sk"]
    assert len(db.all("CASE")) == 1 and len(db.jobs()) == 1


def test_two_firings_at_the_same_moment_make_one_case_that_counts_both(db):  # noqa: F811
    db.before_write.append(lambda: cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60))
    case, how = cases.open_alarm(alarm(NOW), 60, now=NOW + 60)
    assert how == "repeat" and len(db.all("CASE")) == 1
    assert cases.get(case["sk"])["firedCount"] == 1  # the older one was overtaken: nothing to add


def test_a_crash_at_any_write_of_an_alarm_leaves_nothing_or_all_of_it(db):  # noqa: F811
    for n in (0, 1):
        db.items = {k: v for k, v in db.items.items() if k[0] == "SETTING"}
        db.crash_after = n
        with pytest.raises(Crash):
            cases.open_alarm(alarm(), 60, now=NOW)
        assert (len(db.all("CASE")), len(db.all("ROUTE")), len(db.jobs())) == (n, n, n)
        case, how = cases.open_alarm(alarm(), 60, now=NOW + 60)  # Lambda tries the event again
        assert how == ("resumed" if n else "new") and len(db.jobs()) == 1


def test_a_firing_counts_once_and_an_old_event_that_comes_late_does_not_count(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    for _ in range(3):
        case, how = cases.open_alarm(alarm(NOW + 300), 60, now=NOW + 300)
        assert how == "repeat" and case["sk"] == cid
    assert cases.open_alarm(alarm(NOW + 120), 60, now=NOW + 310)[1] == "repeat"  # overtaken
    assert cases.get(cid)["firedCount"] == 2 and cases.route_of(ARN)["firedCount"] == 2
    assert len(db.all("CASE")) == 1


def test_a_muted_alarm_starts_after_its_mute_window(db):  # noqa: F811
    case, _ = cases.open_alarm(alarm(holdUntil=NOW + 5 * HOUR), 60, now=NOW)
    assert db.jobs()[0]["dueAt"] == NOW + 5 * HOUR and cases.claim_job(db.jobs()[0]["sk"], 300, now=NOW) is None
    assert cases.overdue(case, NOW + 5 * HOUR) == "" and cases.overdue(case, NOW + 6 * HOUR) == "could-not-start"


def test_a_time_nobody_can_read_still_makes_one_case(db):  # noqa: F811
    odd = {**alarm(), "timestamp": "soon"}
    assert [cases.open_alarm(odd, 60, now=NOW)[1] for _ in range(2)] == ["new", "resumed"]


def test_a_huge_alarm_is_stored_small_and_keeps_what_the_project_lookup_needs(db):  # noqa: F811
    metric = {"metricStat": {"metric": {"name": "cpu", "namespace": "x" * 200, "dimensions": {"InstanceId": "i-1"}}, "period": 0.5}}
    case, _ = cases.open_alarm(alarm(metrics=[metric] * 400, reason_data="d" * 50_000, tags={"t": "v" * 19_000}), 60, now=NOW)
    kept = cases.get(case["sk"])["alarm"]
    assert len(json.dumps(kept)) <= cases.ALARM_BYTES and kept["metrics"][0] == metric and kept["arn"] == ARN


# --- firings while there is a case (D2) ---------------------------------------------------------

def test_a_firing_while_a_fix_waits_reminds_once_per_window(db):  # noqa: F811
    cid = opened("PR_OPEN")
    for minutes in (10, 20, 30):
        assert cases.open_alarm(alarm(NOW + minutes * 60), 60, now=NOW + minutes * 60)[1] == "repeat"
    message, = says(db)
    assert message["note"]["headline"] == "It went off again. The fix is still waiting: https://github.com/acme-ab/orders/pull/7"
    cases.open_alarm(alarm(NOW + 80 * 60), 60, now=NOW + 80 * 60)
    assert len(says(db)) == 2 and state(cid) == "PR_OPEN" and cases.get(cid)["firedCount"] == 5


def test_a_firing_after_the_merge_hands_over_and_the_next_one_starts_anew(db):  # noqa: F811
    cid = opened("MERGED")
    case, how = cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60)
    assert how == "again" and case["sk"] == cid and cases.get(cid)["reason"] == "fix-did-not-help"
    assert [j["note"]["kind"] for j in says(db)] == [notify.NEEDS_YOU]
    assert cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 61)[1] == "repeat"  # the same event again
    assert cases.open_alarm(alarm(NOW + 120), 60, now=NOW + 120)[1] == "new"


def test_after_an_end_there_is_one_investigation_per_window_except_after_a_fix(db):  # noqa: F811
    opened("HANDED_OVER")
    assert cases.open_alarm(alarm(NOW + 30 * 60), 60, now=NOW + 30 * 60)[1] == "repeat"
    assert cases.open_alarm(alarm(NOW + 61 * 60), 60, now=NOW + 61 * 60)[1] == "new"
    other = ARN + "-2"
    cid = opened("MERGED", other)
    assert cases.alarm_ok(other, stamp(NOW + 60), now=NOW + 60) == "fixed" and state(cid) == "FIXED"
    assert cases.open_alarm(alarm(NOW + 120, other), 60, now=NOW + 120)[1] == "new"


def test_a_case_a_person_took_hears_of_new_firings_and_is_not_replaced_for_a_day(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    cases.take(cid, "operator", now=NOW + 60)
    assert cases.open_alarm(alarm(NOW + 5 * HOUR), 60, now=NOW + 5 * HOUR)[1] == "repeat"
    assert says(db, "again-2")[0]["note"]["headline"] == "The alarm symptom-orders-disk went off again."
    assert cases.open_alarm(alarm(NOW + 2 * DAY), 60, now=NOW + 2 * DAY)[1] == "new"


def test_an_alarm_that_comes_back_after_it_was_settled_goes_to_a_person_once(db):  # noqa: F811
    cid = opened("HANDED_OVER", code="no-findings")
    assert cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60) == "settled"
    assert cases.open_alarm(alarm(NOW + 120), 60, now=NOW + 120)[1] == "again" and state(cid) == "HANDED_OVER"
    assert [j["key"] for j in sorted(says(db), key=lambda j: j["order"])] == ["hand-over", "settled", "again"]


def test_an_expired_case_does_not_swallow_the_alarm(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    del db.items[("CASE", cid)]
    assert cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60)[1] == "new"


# --- move, say, hand over -------------------------------------------------------------------------

def test_move_depends_on_the_state_only_and_a_used_key_drops_the_note(db):  # noqa: F811
    cid = opened()
    assert cases.say(cid, note(), now=NOW) and not cases.say(cid, note(), now=NOW)
    assert cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "t"}, note(), now=NOW) == "moved"  # D1
    assert state(cid) == "INVESTIGATING" and len(says(db)) == 1
    assert cases.move(cid, ("NEW",), "INVESTIGATING", now=NOW) == "already"
    assert cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW}, now=NOW) == "wrong-state"
    assert cases.move("nothing", ("NEW",), "INVESTIGATING", now=NOW) == "missing"
    assert cases.get(cid)["said"] == {"1:working"} and says(db)[0]["sk"] == f"{cid}#1#working#slack-default"


def test_a_move_and_its_message_are_never_apart(db):  # noqa: F811
    for n in (0, 1):
        cid = opened("INVESTIGATING", ARN + str(n))
        before = len(says(db))
        db.crash_after = n
        with pytest.raises(Crash):
            cases.hand_over(cid, "no-code-fix", now=NOW)
        assert (state(cid) == "HANDED_OVER") == bool(n) and len(says(db)) - before == n
        assert cases.hand_over(cid, "no-code-fix", now=NOW) == ("already" if n else "moved")
        assert len(says(db)) - before == 1


def test_two_ends_at_once_give_one_hand_over(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    db.before_write.append(lambda: cases.hand_over(cid, "no-code-fix", found="It is full.", now=NOW))
    assert cases.hand_over(cid, "investigation-timed-out", now=NOW) == "already"
    assert cases.get(cid)["reason"] == "no-code-fix" and len(says(db, "hand-over")) == 1


def test_a_busy_case_still_moves_and_keeps_what_the_others_wrote(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    db.before_write += [lambda i=i: cases.say(cid, note(f"n{i}"), now=NOW) for i in range(5)]
    assert cases.hand_over(cid, "needs-human", now=NOW) == "moved"
    assert len(says(db)) == 6 and len({j["order"] for j in says(db)}) == 6
    assert says(db, "hand-over")[0]["order"] == max(j["order"] for j in says(db))


def test_an_event_of_an_earlier_attempt_changes_nothing(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    assert cases.restart(cid, "operator", now=NOW + 60) == "restarted"
    cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "second"}, attempt=2, now=NOW + 70)
    assert cases.hand_over(cid, "no-code-fix", attempt=1, late=True, now=NOW + 80) == "wrong-state"
    assert not cases.say(cid, note("x"), attempt=1) and not cases.update(cid, {"found": "old"}, attempt=1)
    assert state(cid) == "INVESTIGATING" and cases.get(cid)["found"] == ""
    assert cases.hand_over(cid, "no-code-fix", attempt=2, now=NOW + 90) == "moved"
    assert {j["sk"].split("#")[1] for j in says(db, "hand-over")} == {"1", "2"}  # a new attempt speaks again


def test_late_findings_come_once_as_an_update(db):  # noqa: F811
    cid = opened("HANDED_OVER", code="investigation-timed-out")
    for _ in range(2):
        assert cases.hand_over(cid, "no-code-fix", found="The disk is too small.", todo=["Make it bigger."], late=True,
                               key="exec-1", now=NOW + 60) == "already"
    update, = says(db, "findings-exec-1")
    assert update["note"]["kind"] == notify.UPDATE and update["note"]["found"] == "The disk is too small."
    assert cases.get(cid)["reason"] == "no-code-fix" and cases.get(cid)["found"] == "The disk is too small."
    cases.hand_over(cid, "no-code-fix", found="More was found.", late=True, key="exec-2", now=NOW + 90)  # D10
    assert len(says(db, "findings-exec-2")) == 1


def test_findings_that_were_the_hand_over_are_not_told_again(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    for _ in range(3):
        cases.hand_over(cid, "no-code-fix", found="Full.", late=True, key="exec-1", now=NOW)
        cases.hand_over(cid, "no-code-fix", found="Full.", late=True, now=NOW)
    assert len(says(db)) == 1


def test_findings_of_a_case_aws_skipped_go_to_a_person_and_of_a_closed_one_are_kept_quietly(db):  # noqa: F811
    skipped = opened("INVESTIGATING")
    cases.move(skipped, ("INVESTIGATING",), "IGNORED", reason="triage-skipped", now=NOW)
    assert cases.hand_over(skipped, "no-code-fix", found="Something.", late=True, now=NOW) == "moved"
    done = opened("HANDED_OVER", ARN + "-2")
    cases.done(done, "operator", now=NOW)
    count = len(says(db))
    assert cases.hand_over(done, "no-code-fix", found="Later.", late=True, key="e", now=NOW) == "wrong-state"
    assert state(done) == "SETTLED" and cases.get(done)["found"] == "Later." and len(says(db)) == count


def test_the_incident_record_is_written_with_the_move_or_not_at_all(db):  # noqa: F811
    cid = opened()
    record = cases.incident_op({**cases.get(cid), "repo": "orders", "agentId": "a1"}, {"taskId": "t1", "executionId": "e1"}, now=NOW)
    assert cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "t1"}, also=[record], now=NOW) == "moved"
    stored = db.get("INCIDENT", "t1")
    assert (stored["caseId"], stored["repo"], stored["fixKey"], stored["subject"]) == (cid, "orders", ARN, "symptom-orders-disk")
    assert stored["executionId"] == "e1"
    other = opened(arn=ARN + "-2")
    with pytest.raises(cases.Busy):
        cases.move(other, ("NEW",), "INVESTIGATING", also=[record], now=NOW)
    assert state(other) == "NEW"


def test_fields_that_belong_to_the_store_cannot_be_set_by_hand(db):  # noqa: F811
    cid = opened()
    for field in ("state", "rev", "said", "attempt", "followers"):
        with pytest.raises(ValueError):
            cases.update(cid, {field: 1})
    with pytest.raises(ValueError):
        cases.move(cid, ("NEW",), "MERGED")
    cases.update(cid, {"links": {"repo": "https://github.com/acme-ab/orders"}})
    cases.update(cid, {"links": {"pr": "https://github.com/acme-ab/orders/pull/1"}}, line="A line.")
    assert set(cases.get(cid)["links"]) == {"alarm", "repo", "pr"} and cases.get(cid)["timeline"][-1]["text"] == "A line."


def test_the_timeline_stays_short_and_secrets_stay_out(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    for i in range(60):
        cases.update(cid, {}, line=f"line {i}")
    cases.hand_over(cid, "needs-human", found="password=hunter2 and AKIAIOSFODNN7EXAMPLE", todo=["use token: abcdef"], now=NOW)
    text = json.dumps([cases.get(cid), says(db)], default=str)
    assert len(cases.get(cid)["timeline"]) == 40
    assert "hunter2" not in text and "AKIA" not in text and "abcdef" not in text


# --- the alarm is OK again (D5) --------------------------------------------------------------------

@pytest.mark.parametrize("code", sorted(cases.REASONS))
def test_ok_settles_only_a_hand_over_without_findings(db, code):  # noqa: F811
    cid = opened("HANDED_OVER", code=code)
    for _ in range(2):
        cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60)
    settles = code in {"no-project", "could-not-start", "no-findings", "daily-limit", "lookup-failed", "no-agent", "paused"}
    assert state(cid) == ("SETTLED" if settles else "HANDED_OVER")
    assert len(says(db)) == 2  # the hand-over, and one about the OK
    if not settles:
        assert says(db, "alarm-ok")[0]["note"]["headline"] == "The alarm is back to normal for now." + (
            "" if code == "fix-did-not-help" else " The cause is still there.")


def test_fixed_needs_an_ok_that_began_after_the_merge(db):  # noqa: F811
    cid = opened("PR_OPEN")
    assert cases.alarm_ok(ARN, stamp(NOW + 100), now=NOW + 100) == "noted"
    cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW + 200}, now=NOW + 210)
    assert cases.alarm_ok(ARN, now=NOW + 220) == "noted" and state(cid) == "MERGED"
    assert cases.overdue(cases.get(cid), NOW + 220) == ""
    assert cases.overdue(cases.get(cid), NOW + 200 + 900) == "check-alarm"
    assert cases.alarm_ok(ARN, now=NOW + 200 + 900) == "fixed"
    assert [j["note"]["kind"] for j in says(db)] == [notify.FIXED]


def test_an_ok_that_overtook_the_news_of_the_merge_counts(db):  # noqa: F811
    cid = opened("PR_OPEN")
    cases.alarm_ok(ARN, stamp(NOW + 300), now=NOW + 300)
    cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW + 200}, now=NOW + 400)  # merged earlier, seen later
    assert cases.alarm_ok(ARN, now=NOW + 410) == "fixed"


def test_a_check_right_after_the_merge_proves_nothing(db):  # noqa: F811
    cid = opened("MERGED")
    assert cases.alarm_ok(ARN, now=NOW + 60) == "noted" and state(cid) == "MERGED"


def test_an_old_ok_that_comes_after_a_new_firing_is_ignored(db):  # noqa: F811
    cid = opened("HANDED_OVER", code="no-findings")
    cases.open_alarm(alarm(NOW + 300), 60, now=NOW + 300)
    assert cases.alarm_ok(ARN, stamp(NOW + 200), now=NOW + 310) == "none" and state(cid) == "HANDED_OVER"
    assert cases.alarm_ok(ARN + "-unknown", stamp(NOW), now=NOW) == "none"


def test_a_firing_between_the_read_and_the_write_of_an_ok_wins(db):  # noqa: F811
    cid = opened("MERGED")
    db.before_write.append(lambda: cases.open_alarm(alarm(NOW + 120), 60, now=NOW + 120))
    assert cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 120) == "none"
    assert cases.get(cid)["reason"] == "fix-did-not-help" and not says(db, "fixed")


def test_the_sweep_can_settle_an_older_case_of_an_alarm(db):  # noqa: F811
    old = opened("HANDED_OVER", code="fix-waiting")
    new, how = cases.open_alarm(alarm(NOW + 2 * HOUR), 60, now=NOW + 2 * HOUR)
    cases.move(old, ("HANDED_OVER",), "MERGED", {"mergedAt": NOW + 2 * HOUR}, now=NOW + 2 * HOUR)
    assert how == "new" and cases.alarm_ok(ARN, stamp(NOW + 3 * HOUR), old, now=NOW + 3 * HOUR) == "fixed"
    assert state(old) == "FIXED" and state(new["sk"]) == "NEW"


# --- no project (D8) ------------------------------------------------------------------------------

def test_an_alarm_without_a_project_is_told_once_a_day_and_stays_visible(db):  # noqa: F811
    answers = []
    for hour in (0, 2, 4, 25):
        at = NOW + hour * HOUR
        case, how = cases.open_alarm(alarm(at), 60, now=at)
        assert how == "new"
        answers.append(cases.unplaced(case["sk"], "no-project", todo=["Add the tag."], now=at))
        assert state(case["sk"]) == "HANDED_OVER" and cases.unplaced(case["sk"], "no-project", now=at) == "already"
    assert answers == ["told", "quiet", "quiet", "told"] and len(says(db)) == 2
    first, second, third, last = sorted(db.all("CASE"), key=lambda c: c["sk"])
    assert "Told on 2026-12-11." in third["timeline"][-2]["text"] and "Told on" not in last["reasonText"]
    assert [c["reason"] for c in (first, second, third)] == ["replaced"] * 3 and cases.count_waiting() == 1  # one alarm waits once


def test_a_flapping_alarm_without_a_project_makes_no_more_noise(db):  # noqa: F811
    at = NOW
    for turn in range(20):  # off and on every 10 minutes
        case, how = cases.open_alarm(alarm(at), 60, now=at)
        if how == "new":
            cases.unplaced(case["sk"], "no-project", now=at)
        assert state(case["sk"]) == "HANDED_OVER"
        assert cases.alarm_ok(ARN, stamp(at + 300), now=at + 300) == "settled"
        at += 600
    assert [j["key"] for j in says(db)] == ["hand-over", "settled"]


def test_ten_a_day_one_by_one_then_one_summary_and_other_reasons_are_never_held_back(db):  # noqa: F811
    answers = []
    for i in range(14):
        cid = opened(arn=f"{ARN}-{i}")
        answers.append(cases.unplaced(cid, "no-project", now=NOW))
    assert answers == ["told"] * 10 + ["summary"] + ["quiet"] * 3
    assert len(says(db)) == 11 and len(cases.in_states(["HANDED_OVER"])) == 14
    for i, code in enumerate(("no-agent", "lookup-failed", "conflict")):
        assert cases.unplaced(opened(arn=f"{ARN}-x{i}"), code, now=NOW) == "told"
    assert cases.unplaced(opened(arn=f"{ARN}-0", at=NOW + DAY + 60), "no-project", now=NOW + DAY + 60) == "told"


def test_unplaced_alarms_at_the_same_moment_keep_to_the_limit(db):  # noqa: F811
    ids = [opened(arn=f"{ARN}-{i}") for i in range(12)]
    for other in ids[1:]:
        db.before_write.append(lambda other=other: cases.unplaced(other, "no-project", now=NOW))
    cases.unplaced(ids[0], "no-project", now=NOW)
    assert len(says(db)) == 11 and db.get("COUNT", "2026-12-11#no-project")["n"] == 10


def test_two_alarms_over_the_limit_at_the_same_moment_give_one_summary(db):  # noqa: F811
    db.items[("COUNT", "2026-12-11#no-project")] = {"pk": "COUNT", "sk": "2026-12-11#no-project", "n": 10}
    a, b = opened(arn=ARN + "-a"), opened(arn=ARN + "-b")
    db.before_write.append(lambda: cases.unplaced(b, "no-project", now=NOW))
    assert cases.unplaced(a, "no-project", now=NOW) == "quiet" and len(says(db)) == 1


# --- decisions, ignoring --------------------------------------------------------------------------

def test_a_decision_is_kept_forever_logged_and_can_be_taken_back(db):  # noqa: F811
    cid = opened()
    cases.unplaced(cid, "no-project", now=NOW)
    cases.decide(ARN, "operator", ignore=True, now=NOW)
    assert cases.route_of(ARN)["decision"]["ignore"] is True and "expires_at" not in cases.route_of(ARN)
    assert cases.get(cid)["reason"] == "operator-ignore" and state(cid) == "IGNORED"
    cases.open_alarm(alarm(NOW + 2 * HOUR), 60, now=NOW + 2 * HOUR)
    assert "expires_at" not in cases.route_of(ARN)
    cases.decide(ARN, "operator", undo=True, now=NOW)
    assert cases.route_of(ARN)["decision"] == {} and "expires_at" in cases.route_of(ARN)
    cases.decide(ARN + "-new", "operator", repo="orders", now=NOW)
    assert cases.route_of(ARN + "-new")["decision"]["repo"] == "orders" and len(cases.history()) == 3
    assert [r["sk"] for r in cases.routes(24, now=NOW + 2 * HOUR)] == [ARN]  # the other one never went off
    with pytest.raises(ValueError):
        cases.decide(ARN, "operator", repo="orders", ignore=True)


def test_a_decision_and_a_firing_at_the_same_moment_both_count(db):  # noqa: F811
    opened()
    db.before_write.append(lambda: cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60))
    cases.decide(ARN, "operator", repo="orders", now=NOW + 60)
    route = cases.route_of(ARN)
    assert route["firedCount"] == 2 and route["decision"]["repo"] == "orders" and "expires_at" not in route


def test_an_ignored_alarm_leaves_a_row_and_no_case(db):  # noqa: F811
    for _ in range(2):
        cases.ignore_alarm(alarm(), "aws-managed", now=NOW)
    assert cases.route_of(ARN)["ignoredWhy"] == "aws-managed" and cases.route_of(ARN)["firedCount"] == 1
    assert not db.all("CASE") and not db.jobs()


# --- tickets ----------------------------------------------------------------------------------------

def test_one_ticket_is_one_case_however_often_it_is_edited(db):  # noqa: F811
    case, how = cases.open_ticket(ticket(), now=NOW)
    assert how == "new" and "-t-" in case["sk"] and case["title"] == "INC0010001: Orders are slow"
    for minute in range(50):
        assert cases.open_ticket(ticket(f"2026-12-11 11:{minute:02}:00"), now=NOW + minute)[1] == "known"
    assert len(db.all("CASE")) == 1 and len(db.jobs()) == 1 and "expires_at" not in db.all("TICKET")[0]


def test_two_polls_at_once_make_one_case(db):  # noqa: F811
    db.before_write.append(lambda: cases.open_ticket(ticket(), now=NOW))
    assert cases.open_ticket(ticket(), now=NOW)[1] == "known" and len(db.jobs()) == 1


def test_a_ticket_with_a_case_but_no_row_gets_its_row(db):  # noqa: F811
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    db.items = {k: v for k, v in db.items.items() if k[0] != "TICKET"}
    assert cases.open_ticket(ticket(), now=NOW)[0]["sk"] == cid and len(db.all("TICKET")) == 1 and len(db.jobs()) == 1


def test_a_closed_ticket_closes_a_waiting_case_and_opening_it_again_hands_it_over_each_time(db):  # noqa: F811
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    cases.hand_over(cid, "no-project", now=NOW)
    for turn in (1, 2):
        shut = ticket(f"2026-12-11 1{turn}:10:00", active=False)
        assert [cases.open_ticket(shut, now=NOW)[1] for _ in range(2)] == ["closed", "closed"]
        assert cases.get(cid)["reason"] == "ticket-closed" and db.all("TICKET")[0]["expires_at"] == NOW + 90 * DAY
        back = ticket(f"2026-12-11 1{turn}:20:00")
        assert [cases.open_ticket(back, now=NOW)[1] for _ in range(2)] == ["reopened", "known"]
        assert cases.get(cid)["reason"] == "ticket-reopened" and len(says(db, f"reopened-{turn}")) == 1
        assert "expires_at" not in db.all("TICKET")[0]


def test_an_old_copy_of_a_ticket_does_not_open_it_again(db):  # noqa: F811
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    cases.open_ticket(ticket("2026-12-11 11:00:00", active=False), now=NOW)
    assert cases.open_ticket(ticket("2026-12-11 10:50:00"), now=NOW)[1] == "known"
    assert state(cid) == "SETTLED" and db.all("TICKET")[0]["closed"]


def test_a_ticket_opened_again_after_its_case_expired_is_still_told(db):  # noqa: F811
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    cases.open_ticket(ticket("2026-12-11 11:00:00", active=False), now=NOW)
    del db.items[("CASE", cid)]
    case, how = cases.open_ticket(ticket("2026-12-12 11:00:00"), now=NOW + DAY)
    assert how == "reopened" and state(cid) == "HANDED_OVER" and len(says(db)) == 1


def test_a_ticket_closed_during_the_investigation_is_known(db):  # noqa: F811
    case = cases.open_ticket(ticket(), now=NOW)[0]
    cases.move(case["sk"], ("NEW",), "INVESTIGATING", now=NOW)
    assert not cases.ticket_closed(case) and not cases.ticket_closed({"source": "alarm"})
    cases.open_ticket(ticket("2026-12-11 11:00:00", active=False), now=NOW)
    assert cases.ticket_closed(case) and state(case["sk"]) == "INVESTIGATING"


@pytest.mark.parametrize("before", ["INVESTIGATING", "PR_OPEN", "MERGED"])
@pytest.mark.parametrize("during", [False, True])
def test_a_case_whose_ticket_was_closed_is_not_handed_over(db, before, during):  # noqa: F811
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    cases.move(cid, ("NEW",), before, {"mergedAt": NOW}, now=NOW)
    shut = ticket("2026-12-11 11:00:00", active=False)
    if during:  # the poll sees it while the hand-over is being written
        db.before_write.append(lambda: cases.open_ticket(shut, now=NOW))
    else:
        cases.open_ticket(shut, now=NOW)
        assert state(cid) == before
    assert cases.hand_over(cid, "needs-human", found="A slow query.", todo=["Look."], now=NOW + 60) == "moved"
    case = cases.get(cid)
    assert (case["state"], case["reason"], case["found"]) == ("SETTLED", "ticket-closed", "A slow query.") and not says(db)
    cases.open_ticket(ticket("2026-12-11 12:00:00"), now=NOW + 120)
    assert cases.get(cid)["reason"] == "ticket-reopened" and len(says(db)) == 1


def test_a_closed_ticket_with_an_alarm_that_is_still_on_is_handed_over(db):  # noqa: F811
    cid, joined = cases.open_ticket(ticket(), now=NOW)[0]["sk"], opened("INVESTIGATING")
    cases.move(cid, ("NEW",), "INVESTIGATING", now=NOW)
    assert cases.join(joined, cid, now=NOW)
    cases.open_ticket(ticket("2026-12-11 11:00:00", active=False), now=NOW)
    cases.hand_over(cid, "investigation-failed", now=NOW + 60)
    assert state(cid) == "HANDED_OVER" and len(says(db, "hand-over")) == 1


@pytest.mark.parametrize("what", ["alarm", "ticket"])
@pytest.mark.parametrize("over", [False, True])
def test_a_ticket_closed_after_the_hand_over_closes_only_what_needs_nobody(db, monkeypatch, what, over):  # noqa: F811
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    second = {"sysId": "b" * 32, "number": "INC0010002"}
    joined = opened("INVESTIGATING") if what == "alarm" else cases.open_ticket(ticket(**second), now=NOW)[0]["sk"]
    cases.move(cid, ("NEW",), "INVESTIGATING", now=NOW)
    assert cases.join(joined, cid, now=NOW)
    cases.hand_over(cid, "no-code-fix", found="A slow query.", now=NOW + 60)
    cases.follow(cid, now=NOW + 60)
    if over and what == "alarm":
        cases.alarm_ok(ARN, stamp(NOW + 90), now=NOW + 90)
    elif over:
        cases.open_ticket(ticket("2026-12-11 10:50:00", active=False, **second), now=NOW + 90)
    assert cases.open_ticket(ticket("2026-12-11 11:00:00", active=False), now=NOW + 120)[1] == "closed"
    cases.follow(cid, now=NOW + 120)
    assert state(cid) == ("SETTLED" if over else "HANDED_OVER") and cases.count_waiting() == (0 if over else 1)
    assert cases.shown(cases.get(joined)) == ("Closed" if over else "Waiting for you")
    if not over:
        assert "The ticket was closed." in cases.get(cid)["timeline"][-1]["text"]
        assert not [j for j in says(db) if j["caseId"] == joined and j["note"]["kind"] == notify.SETTLED]
        assert cases.done(cid, "operator", now=NOW + 180) == "closed"


def test_a_closed_ticket_does_not_wait_for_a_joined_alarm_that_has_a_newer_case(db):  # noqa: F811
    cid, joined = cases.open_ticket(ticket(), now=NOW)[0]["sk"], opened()
    assert cases.join(joined, cid, now=NOW)
    cases.hand_over(cid, "no-code-fix", found="A slow query.", now=NOW + 60)
    assert cases.open_alarm(alarm(NOW + 2 * HOUR), 60, now=NOW + 2 * HOUR)[1] == "new"
    cases.open_ticket(ticket("2026-12-11 13:00:00", active=False), now=NOW + 3 * HOUR)
    assert state(cid) == "SETTLED"


def test_a_ticket_that_was_closed_before_we_saw_it_is_left_alone(db):  # noqa: F811
    assert cases.open_ticket(ticket(active=False), now=NOW) == ({}, "closed") and not db.all("CASE")


def test_the_text_of_a_ticket_is_not_stored(db):  # noqa: F811
    cases.open_ticket(ticket(text="private words", mentions=[ARN]), now=NOW)
    assert "private words" not in repr(db.items)
    assert [c["source"] for c in cases.tickets_about(ARN, now=NOW)] == ["ticket"]
    assert not cases.tickets_about(ARN, now=NOW + 2 * DAY) and not cases.tickets_about(ARN + "-2", now=NOW)


# --- joining ------------------------------------------------------------------------------------------

def joined_ticket(monkeypatch, parent):
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    child = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    assert cases.join(child, parent, now=NOW)
    return child


def test_a_joined_ticket_gets_the_parents_outcome_and_its_note_once(db, monkeypatch):  # noqa: F811
    parent = opened("INVESTIGATING")
    child = joined_ticket(monkeypatch, parent)
    assert [j["target"] for j in says(db)] == ["servicenow"] and cases.shown(cases.get(child)) == "Working on it"
    cases.hand_over(parent, "no-code-fix", found="It is full.", now=NOW + 60)
    assert "follow" in {j["kind"] for j in db.jobs()}
    assert [cases.follow(parent, now=NOW + 60) for _ in range(3)] == [1, 0, 0]
    got = cases.get(child)
    assert got["state"] == "JOINED" and got["outcome"] == "HANDED_OVER" and got["found"] == "It is full."
    assert cases.shown(got) == "Waiting for you"
    last = max(says(db), key=lambda j: j["order"])
    note_, = [j for j in says(db) if j["caseId"] == child and j["key"].startswith("joined-")]
    assert note_["target"] == "servicenow" and note_["note"]["found"] == "It is full." and last


def test_joining_a_case_that_ended_gives_the_outcome_at_once(db, monkeypatch):  # noqa: F811
    parent = opened("HANDED_OVER", code="no-code-fix", found="It is full.")
    child = joined_ticket(monkeypatch, parent)
    assert db.jobs("follow")[0]["caseId"] == parent and cases.follow(parent, now=NOW) == 1
    assert cases.get(child)["outcome"] == "HANDED_OVER"


def test_join_follows_the_chain_and_takes_the_childs_followers_along(db):  # noqa: F811
    a, b, c, d = (opened("INVESTIGATING", f"{ARN}-{x}") for x in "abcd")
    assert cases.join(b, a, now=NOW) and cases.join(c, b, now=NOW)  # b is joined: c goes to a
    assert cases.get(c)["joinedTo"] == a and cases.join(c, a, now=NOW)
    assert cases.join(a, d, now=NOW) and cases.get(d)["followers"] == {a, b, c}
    assert cases.root(cases.get(c))["sk"] == d
    assert not cases.join(d, c, now=NOW) and not cases.join(d, d, now=NOW) and not cases.join("no", d) and not cases.join(d, "no")
    cases.hand_over(d, "no-code-fix", now=NOW)
    assert cases.follow(d, now=NOW) == 3


def test_two_cases_joined_to_each_other_at_once_do_not_make_a_circle(db):  # noqa: F811
    a, b = opened("INVESTIGATING", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    db.before_write.append(lambda: cases.join(b, a, now=NOW))
    assert not cases.join(a, b, now=NOW)
    assert (state(a), state(b)) == ("INVESTIGATING", "JOINED")


def test_a_join_while_the_parent_ends_is_not_left_behind(db):  # noqa: F811
    parent, child = opened("INVESTIGATING", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    db.before_write.append(lambda: cases.hand_over(parent, "no-code-fix", now=NOW))
    assert cases.join(child, parent, now=NOW) and db.jobs("follow")
    db.items = {k: v for k, v in db.items.items() if k[0] != "JOB"}
    third = opened("INVESTIGATING", ARN + "-c")
    db.before_write.append(lambda: cases.join(third, parent, now=NOW))
    cases.done(parent, "operator", now=NOW)
    assert db.jobs("follow") and cases.follow(parent, now=NOW) == 2


def test_a_slow_follow_run_does_not_undo_a_later_one(db):  # noqa: F811
    parent, child = opened("INVESTIGATING", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    cases.join(child, parent, now=NOW)
    cases.hand_over(parent, "no-findings", now=NOW)
    cases.alarm_ok(ARN + "-b", stamp(NOW + 30), now=NOW + 30)  # the parent is not over while this one is on

    def later():
        cases.alarm_ok(ARN + "-a", stamp(NOW + 60), now=NOW + 60)
        cases.follow(parent, now=NOW + 60)
    db.before_write.append(later)
    assert cases.follow(parent, now=NOW) == 0 and cases.get(child)["outcome"] == "SETTLED"


def test_a_case_with_its_own_fix_is_not_joined(db):  # noqa: F811
    parent, child = opened("INVESTIGATING", ARN + "-a"), opened("PR_OPEN", ARN + "-b")
    assert not cases.join(child, parent, now=NOW) and state(child) == "PR_OPEN"


def test_a_firing_of_a_joined_alarm_counts_on_the_case_it_follows(db):  # noqa: F811
    parent, child = opened("MERGED", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    cases.join(child, parent, now=NOW)
    case, how = cases.open_alarm(alarm(NOW + 60, ARN + "-b"), 60, now=NOW + 60)
    assert how == "again" and case["sk"] == parent and state(parent) == "HANDED_OVER"


def test_the_third_alarm_of_a_storm_joins_the_first(db):  # noqa: F811
    ids = [opened(arn=f"{ARN}-{i}", at=NOW + i) for i in range(5)]
    got = [cases.storm_parent(cases.get(i), "orders", now=NOW + 10) for i in ids]
    assert got == ["", "", ids[0], ids[0], ids[0]]
    assert [cases.storm_parent(cases.get(i), "orders", now=NOW + 20) for i in ids] == got  # a retry
    other = opened(arn=ARN + "-other", at=NOW + 20)
    assert cases.storm_parent(cases.get(other), "billing", now=NOW + 20) == ""
    late = opened(arn=ARN + "-late", at=NOW + 400)
    assert cases.storm_parent(cases.get(late), "orders", now=NOW + 400) == ""


def test_five_alarms_of_a_storm_at_the_same_moment_start_two_investigations(db):  # noqa: F811
    ids = [opened(arn=f"{ARN}-{i}") for i in range(5)]
    got = {}
    for i in ids[1:]:
        db.before_write.append(lambda i=i: got.update({i: cases.storm_parent(cases.get(i), "orders", now=NOW)}))
    got[ids[0]] = cases.storm_parent(cases.get(ids[0]), "orders", now=NOW)
    assert sorted(bool(v) for v in got.values()) == [False, False, True, True, True]


def test_an_alarm_does_not_vanish_into_a_storm_that_is_over(db):  # noqa: F811
    ids = [opened("HANDED_OVER", f"{ARN}-{i}", code="no-findings") for i in range(2)]
    for i, cid in enumerate(ids):
        cases.storm_parent(cases.get(cid), "orders", now=NOW)
        cases.alarm_ok(f"{ARN}-{i}", stamp(NOW + 10), now=NOW + 10)
    third = opened(arn=ARN + "-3", at=NOW + 20)
    assert cases.storm_parent(cases.get(third), "orders", now=NOW + 20) == ""


# --- people --------------------------------------------------------------------------------------------

def test_take_and_done_are_for_one_person_and_logged(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    db.before_write.append(lambda: cases.take(cid, "first", now=NOW))
    assert cases.take(cid, "second", now=NOW) == "already" and cases.get(cid)["takenBy"] == "first"
    assert cases.done(cid, "second", now=NOW + 9) == "closed" and cases.done(cid, "second", now=NOW + 9) == "already"
    got = cases.get(cid)
    assert (got["state"], got["closedBy"], got["closedAt"]) == ("SETTLED", "second", NOW + 9) and cases.shown(got) == "Closed"
    assert [line["what"].split(":")[0] for line in cases.history()] == ["closed", "took"]
    assert "first" not in json.dumps(got["timeline"])  # names stay out of what is shown to all
    assert cases.take(opened(arn=ARN + "-2"), "x") == "wrong-state" and cases.done("nothing", "x") == "missing"


def test_a_case_is_taken_over_only_from_the_person_who_has_it(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    assert cases.take(cid, "first", now=NOW, instead_of="nobody") == "taken"
    assert cases.take(cid, "second", now=NOW + 5) == cases.take(cid, "second", now=NOW + 5, instead_of="third") == "already"
    assert cases.take(cid, "first", now=NOW + 5, instead_of="first") == "already" and cases.get(cid)["takenAt"] == NOW
    assert cases.take(cid, "second", now=NOW + 9, instead_of="first") == "taken"
    got = cases.get(cid)
    assert (got["takenBy"], got["takenAt"], got["timeline"][-1]["text"]) == ("second", NOW + 9, "A person took it over.")
    line = cases.history()[0]
    assert (line["by"], line["what"], line["old"], line["new"]) == ("second", f"took over: {got['title']}", "first", "second")


def test_investigate_again_shows_the_project_a_person_chose_at_once(db):  # noqa: F811
    cid = opened("HANDED_OVER", code="no-project")
    cases.update(cid, {"links": {"repo": "https://github.com/acme-ab/old"}})
    cases.decide(ARN, "operator", repo="orders", now=NOW)
    cases.restart(cid, "operator", now=NOW + 60)
    got = cases.get(cid)
    assert (got["repo"], got["how"], got["state"]) == ("orders", "operator", "NEW") and "repo" not in got["links"]
    cases.decide(ARN, "operator", undo=True, now=NOW + 61)
    cases.hand_over(cid, "no-agent", now=NOW + 62)
    cases.restart(cid, "operator", now=NOW + 63)
    assert cases.get(cid)["repo"] == "orders"  # what is known stays


def test_a_joined_case_is_taken_through_its_parent(db):  # noqa: F811
    parent, child = opened("HANDED_OVER", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    cases.join(child, parent, now=NOW)
    assert cases.take(child, "operator", now=NOW) == "taken" and cases.get(parent)["takenBy"] == "operator"
    assert cases.done(child, "operator", now=NOW) == "closed" and state(parent) == "SETTLED"


def test_investigate_again_twice_is_one_new_attempt(db):  # noqa: F811
    cid = opened("HANDED_OVER", found="old")
    db.before_write.append(lambda: cases.restart(cid, "first", now=NOW + 60))
    assert cases.restart(cid, "second", now=NOW + 60) == "open"
    got = cases.get(cid)
    assert got["attempt"] == 2 and got["state"] == "NEW" and got["found"] == "" and got["taskId"] == ""
    assert f"{cid}#2#start#desk" in {j["sk"] for j in db.jobs("start")} and len(cases.history()) == 1


def test_investigate_again_makes_it_the_alarms_case_unless_a_newer_one_is_open(db):  # noqa: F811
    old = opened("HANDED_OVER")
    new = opened("INVESTIGATING", at=NOW + 2 * HOUR)
    assert cases.restart(old, "operator", now=NOW + 3 * HOUR) == "other-open"
    cases.hand_over(new, "no-findings", now=NOW + 3 * HOUR)
    assert cases.restart(old, "operator", now=NOW + 3 * HOUR) == "restarted" and cases.route_of(ARN)["caseId"] == old
    # One live case: the next OK reaches the newer one through this one.
    assert (state(new), cases.get(new)["joinedTo"]) == ("JOINED", old)
    cases.hand_over(old, "daily-limit", now=NOW + 3 * HOUR)
    assert "Also waiting" not in cases.get(old)["reasonText"]  # it is the same alarm
    assert cases.alarm_ok(ARN, stamp(NOW + 4 * HOUR), now=NOW + 4 * HOUR) == "settled"
    cases.follow(old, now=NOW + 4 * HOUR)
    assert {cases.shown(c) for c in db.all("CASE")} == {"Closed"} and cases.count_waiting() == 0


def test_investigate_again_takes_a_joined_case_out_of_its_group(db):  # noqa: F811
    parent, child = opened("HANDED_OVER", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    cases.join(child, parent, now=NOW)
    assert cases.restart(child, "operator", now=NOW) == "restarted"
    cases.done(parent, "operator", now=NOW)
    assert cases.follow(parent, now=NOW) == 0 and state(child) == "NEW"


@pytest.mark.parametrize("chosen", ["", "look", "suggest", "auto", "nonsense"])
@pytest.mark.parametrize("fixes,auto", [(False, False), (False, True), (True, False), (True, True)])
@pytest.mark.parametrize("source", ["alarm", "ticket"])
def test_the_policy_is_never_more_than_the_settings_allow(chosen, fixes, auto, source):
    order = ["look", "suggest", "auto"]
    ceiling = "look" if not fixes else "auto" if auto and source == "alarm" else "suggest"
    got = cases.effective_policy({"policy": chosen} if chosen else None, fixes, auto, source)
    assert order.index(got) <= order.index(ceiling)
    wanted = {"": "auto", "nonsense": "look"}.get(chosen, chosen)  # no choice: whatever is allowed
    assert got == min(wanted, ceiling, key=order.index)
    # What the agent read outside this AWS account never merges by itself, and changes nothing else.
    outside = cases.effective_policy({"policy": chosen} if chosen else None, fixes, auto, source, outside=True)
    assert outside == ("suggest" if got == "auto" else got)


def test_people_see_four_states():
    case = {"state": "", "autoMerge": False}
    seen = {s: cases.shown({**case, "state": s}) for s in (*cases.OPEN, *cases.ENDED)}
    assert seen == {"NEW": "Working on it", "INVESTIGATING": "Working on it", "PR_OPEN": "Waiting for you", "MERGED": "Working on it",
                    "FIXED": "Fixed", "HANDED_OVER": "Waiting for you", "SETTLED": "Closed", "IGNORED": "Closed", "JOINED": "Working on it"}
    assert cases.shown({"state": "PR_OPEN", "autoMerge": True}) == "Working on it"


def test_pages_of_cases(db):  # noqa: F811
    ids = [opened("HANDED_OVER" if i % 2 else "NEW", f"{ARN}-{i}", NOW + i) for i in range(230)]
    waiting, before = [], ""
    while True:
        found, before = cases.page("waiting", before, 50)
        waiting += [c["sk"] for c in found]
        if not before:
            break
    assert waiting == [i for n, i in enumerate(ids) if n % 2][::-1]
    assert len(cases.page("all", limit=300)[0]) == 230 and cases.page("done") == ([], "")


# --- deadlines ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("start,seconds,answer", [
    ("NEW", 29 * 60, ""), ("NEW", 30 * 60, "could-not-start"),
    ("INVESTIGATING", 44 * 60, ""), ("INVESTIGATING", 45 * 60, "still-looking"), ("INVESTIGATING", 2 * HOUR, "investigation-timed-out"),
    ("PR_OPEN", 23 * HOUR, ""), ("PR_OPEN", DAY, "fix-reminder"), ("PR_OPEN", 7 * DAY, "fix-waiting"),
    ("MERGED", 14 * 60, ""), ("MERGED", 15 * 60, "check-alarm"), ("MERGED", 2 * HOUR, "check-alarm"), ("MERGED", DAY, "merged-unproven"),
    ("HANDED_OVER", 29 * 60, ""), ("HANDED_OVER", 30 * 60, "reminder")])
def test_deadlines(db, start, seconds, answer):  # noqa: F811
    cid = opened(start)
    assert cases.overdue(cases.get(cid), NOW + seconds) == answer
    if answer in ("still-looking", "fix-reminder", "reminder"):
        cases.say(cid, note(answer), now=NOW + seconds)
        assert cases.overdue(cases.get(cid), NOW + seconds) == ""


def test_nobody_is_reminded_of_a_case_that_was_taken_or_has_no_project(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    cases.take(cid, "operator", now=NOW)
    other = opened(arn=ARN + "-2")
    cases.unplaced(other, "no-project", now=NOW)
    assert [cases.overdue(cases.get(i), NOW + DAY) for i in (cid, other)] == ["", ""]


# --- daily limit -----------------------------------------------------------------------------------------

def test_the_daily_limit_counts_an_attempt_once_and_tickets_get_half(db):  # noqa: F811
    ids = [opened(arn=f"{ARN}-{i}") for i in range(5)]
    tickets = [cases.open_ticket(ticket(sysId=str(i) * 32), now=NOW)[0]["sk"] for i in range(3)]
    assert [cases.reserve(t, 4, now=NOW) for t in tickets] == [True, True, False]
    assert [cases.reserve(ids[0], 4, now=NOW) for _ in range(3)] == [True] * 3
    assert [cases.reserve(i, 4, now=NOW) for i in ids[1:]] == [True, False, False, False]
    assert db.get("COUNT", "2026-12-11#investigations")["n"] == 4
    assert cases.reserve(ids[4], 4, now=NOW + DAY)  # a new day
    assert len(says(db, "limit-80")) == 1 and says(db, "limit-80")[0]["caseId"] == ""


def test_the_last_place_of_the_day_goes_to_one_of_two(db):  # noqa: F811
    a, b = opened(arn=ARN + "-a"), opened(arn=ARN + "-b")
    db.before_write.append(lambda: cases.reserve(b, 1, now=NOW))
    assert not cases.reserve(a, 1, now=NOW) and cases.reserve(b, 1, now=NOW)
    assert db.get("COUNT", "2026-12-11#investigations")["n"] == 1 and len(says(db, "limit-80")) == 1


def test_two_that_pass_80_percent_together_warn_once(db):  # noqa: F811
    db.items[("COUNT", "2026-12-11#investigations")] = {"pk": "COUNT", "sk": "2026-12-11#investigations", "n": 7}
    a, b = opened(arn=ARN + "-a"), opened(arn=ARN + "-b")

    def b_warns_and_it_is_sent():
        cases.reserve(b, 10, now=NOW)
        cases.sent(claimed(db, "limit-80", "slack-default"), now=NOW)
    db.before_write += [lambda: None, b_warns_and_it_is_sent]  # after a is counted, before it stores its warning
    assert cases.reserve(a, 10, now=NOW) and says(db) == [] and db.get("COUNT", "2026-12-11#investigations")["n"] == 9


def test_a_crash_after_the_count_does_not_count_again_and_still_warns(db):  # noqa: F811
    cid = opened()
    db.crash_after = 1
    with pytest.raises(Crash):
        cases.reserve(cid, 1, now=NOW)
    assert cases.reserve(cid, 1, now=NOW) and db.get("COUNT", "2026-12-11#investigations")["n"] == 1
    assert len(says(db, "limit-80")) == 1


# --- jobs ---------------------------------------------------------------------------------------------------

def test_one_job_is_run_by_one_worker_and_comes_back_when_that_one_died(db):  # noqa: F811
    opened()
    job, = cases.due_jobs(NOW)
    taken = []
    db.before_write.append(lambda: taken.append(cases.claim_job(job["sk"], 300, now=NOW)))
    assert cases.claim_job(job["sk"], 300, now=NOW) is None and taken[0]["attempts"] == 1
    assert cases.due_jobs(NOW + 299) == [] and cases.claim_job(job["sk"], 300, now=NOW + 299) is None
    second = cases.claim_job(job["sk"], 300, now=NOW + 300)  # the first one never came back
    assert second["attempts"] == 2
    assert not cases.finish_job(taken[0]) and not cases.retry_job(taken[0], "late", 60, now=NOW)  # it does, too late
    assert cases.finish_job(second) and not db.jobs() and not cases.finish_job(second)


def test_a_failed_job_waits_and_a_postponed_one_did_not_fail(db):  # noqa: F811
    opened()
    sk = db.jobs()[0]["sk"]
    assert cases.retry_job(cases.claim_job(sk, 300, now=NOW), "token=abc failed", 60, now=NOW)
    assert cases.due_jobs(NOW + 59) == [] and db.jobs()[0]["lastError"] == "token=[removed] failed"
    assert cases.postpone_job(cases.claim_job(sk, 300, now=NOW + 60), 60, now=NOW + 60) and db.jobs()[0]["attempts"] == 1


def test_a_job_queued_anew_while_it_runs_is_run_again(db):  # noqa: F811
    parent, child = opened("INVESTIGATING", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    cases.join(child, parent, now=NOW)
    sk = db.jobs("follow")[0]["sk"]
    running = cases.claim_job(sk, 120, now=NOW)
    cases.join(opened("INVESTIGATING", ARN + "-c"), parent, now=NOW)
    assert db.jobs("follow")[0]["lease"] == "" and not cases.finish_job(running)
    assert cases.claim_job(sk, 120, now=NOW)


def test_messages_of_a_case_wait_for_each_other_per_target(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.say(cid, note(), now=NOW)
    cases.say(cid, note("disk", notify.UPDATE), now=NOW)
    cases.say(cid, note("mail", notify.UPDATE), to=("email",), now=NOW)
    jobs, case = {j["key"]: j for j in says(db)}, cases.get(cid)
    assert [cases.waits_for(jobs[k], case) for k in ("working", "disk", "mail")] == [False, True, False]
    assert not cases.outdated(jobs["working"], case)
    cases.hand_over(cid, "no-findings", now=NOW)
    case = cases.get(cid)
    assert cases.outdated(jobs["working"], case) and not cases.waits_for(jobs["disk"], case)  # that one is dropped
    assert not cases.outdated(jobs["disk"], case) and cases.waits_for(says(db, "hand-over")[0], case)


def test_the_first_message_of_a_case_that_starts_handed_over_is_older_than_the_next(db):  # noqa: F811
    cases.open_ticket(ticket(), now=NOW)
    cid = cases.open_ticket(ticket("2026-12-11 11:00:00", active=False), now=NOW)[0]["sk"]
    del db.items[("CASE", cid)]
    cases.open_ticket(ticket("2026-12-11 12:00:00"), now=NOW)
    cases.say(cid, note("next", notify.UPDATE), now=NOW)
    assert says(db, "reopened-1")[0]["order"] < says(db, "next")[0]["order"]


def claimed(db, key, target, now=NOW):  # noqa: F811
    return cases.claim_job(next(j["sk"] for j in says(db, key) if j["target"] == target), 120, now=now)


def test_nobody_was_reached_only_when_every_channel_failed(db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    cid = opened("HANDED_OVER")
    slack, mail = claimed(db, "hand-over", "slack-default"), claimed(db, "hand-over", "email")
    assert cases.gave_up(slack, "Slack said no", now=NOW) and cases.get(cid)["delivery"] == ""  # the e-mail still tries
    assert cases.sent(mail, now=NOW) and cases.get(cid)["delivery"] == "ok" and not says(db)
    assert cases.get(cid)["timeline"][-1]["text"] == "Sent to e-mail: Not fixed yet: you need to act."
    assert not cases.sent(mail, now=NOW)


def test_two_channels_that_give_up_at_the_same_moment_are_seen_as_nobody(db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    cid = opened("HANDED_OVER")
    slack, mail = claimed(db, "hand-over", "slack-default"), claimed(db, "hand-over", "email")
    db.before_write.append(lambda: cases.gave_up(slack, "no", now=NOW))
    cases.gave_up(mail, "no", now=NOW)
    assert cases.get(cid)["delivery"] == "failed"


def test_without_any_channel_the_case_says_so_at_once_and_the_desk_gets_a_job_to_fail_on(db):  # noqa: F811
    del db.items[("SETTING", "notify")]
    cid = opened("HANDED_OVER")
    assert cases.get(cid)["delivery"] == "failed" and [j["target"] for j in says(db)] == ["nobody"]
    assert cases.gave_up(claimed(db, "hand-over", "nobody"), "", now=NOW) and cases.get(cid)["delivery"] == "failed"


def test_a_failing_project_channel_goes_to_the_default_channel_once(db):  # noqa: F811
    db.items[("REPO", "orders")] = {"pk": "REPO", "sk": "orders", "slackChannel": "C1", "teamsLabel": "Orders"}
    cid = opened("INVESTIGATING")
    cases.update(cid, {"repo": "orders"})
    cases.hand_over(cid, "needs-human", now=NOW)
    slack, teams = claimed(db, "hand-over", "slack"), claimed(db, "hand-over", "teams")
    assert cases.fall_back(slack, now=NOW) and not cases.fall_back(slack, now=NOW)
    cases.sent(claimed(db, "hand-over", "slack-default"), now=NOW)
    assert not cases.fall_back(teams, now=NOW)  # it was told there already
    assert cases.finish_job(slack) and [j["target"] for j in says(db)] == ["teams"]


def test_a_message_about_no_case_can_be_sent_and_given_up(db):  # noqa: F811
    assert cases.tell("test-1", note("test", notify.TEST), now=NOW)
    job = claimed(db, "test", "slack-default")
    assert not cases.waits_for(job, None) and cases.sent(job, now=NOW) and not db.jobs()


@pytest.mark.parametrize("about", ["a case", "no case"])
def test_a_shared_channel_that_fails_is_remembered_until_a_message_gets_through(db, about):  # noqa: F811
    def failures():
        return {k: v for k, v in cases.setting("channel-failures").items() if k not in ("pk", "sk")}

    def message(key, target):
        key = f"{key}-{target}"  # a key is used once per attempt
        if about == "a case":
            cases.say(cid, note(key, notify.UPDATE), to=[target], now=NOW)
        else:
            cases.tell(key, note(key, notify.TEST), to=[target], now=NOW)
        return claimed(db, key, target)
    cid = opened()
    history = len(cases.history())
    for target in ("slack-default", "teams-default", "email", "slack"):  # the last one is a project's own
        assert cases.gave_up(message("one", target), "The channel is gone. password=hunter22", now=NOW)
    assert set(failures()) == {"slack-default", "teams-default", "email"} and not says(db)
    assert failures()["email"] == {"at": NOW, "error": "The channel is gone. password=[removed]"}
    lost = message("two", "email")
    db.items[("JOB", lost["sk"])]["lease"] = "another run"
    assert not cases.gave_up(lost, "late", now=NOW + 9) and failures()["email"]["at"] == NOW
    assert cases.sent(message("three", "teams-default"), now=NOW) and set(failures()) == {"slack-default", "email"}
    assert len(cases.history()) == history


def test_waking_the_desk_never_fails_the_change(db, monkeypatch):  # noqa: F811
    calls = []

    class Lambda:
        def invoke(self, **kw):
            calls.append(json.loads(kw["Payload"]))
            raise RuntimeError("no")
    monkeypatch.setenv("DESK_FUNCTION_NAME", "x-desk")
    monkeypatch.setattr(cases, "_LAMBDA", [Lambda()])
    cid = opened()
    assert calls == [{"jobs": [f"{cid}#1#start#desk"]}]


# --- settings, pause, history --------------------------------------------------------------------------------

def test_long_lists_in_the_history_can_still_be_read(db):  # noqa: F811
    groups = [{"sysId": f"{n:032x}", "name": f"Operations of department number {n}"} for n in range(50)]
    routes = [{"kind": "ci", "sysId": f"{n:032x}", "name": f"Server group {n}", "repo": "orders-service"} for n in range(40)]
    cases.save("SETTING", "servicenow", {"groups": groups, "routes": routes, "minPriority": 2}, "operator", "ticket rules", now=NOW)
    cases.save("SETTING", "servicenow", {"routes": routes[:-1]}, "operator", "ticket rules", now=NOW + 1)
    last, first = cases.history(limit=2)
    assert json.loads(first["new"])["groups"][-1] == {"name": "Operations of department number 49"}
    assert json.loads(last["old"])["routes"][-1] == {"name": "Server group 39", "repo": "orders-service"}
    assert json.loads(last["new"])["routes"][-1]["name"] == "Server group 38" and json.loads(first["new"])["minPriority"] == 2


def test_a_huge_list_in_the_history_ends_with_how_many_more(db):  # noqa: F811
    rules = [{"name": f"{n} " + "x" * 200, "repo": "orders-service"} for n in range(500)]
    line = cases.log_op("operator", "ticket rules", {"routes": rules[:1]}, {"routes": rules, "note": "password=hunter2hunter2"})["put"]
    kept = json.loads(line["new"])
    assert len(line["new"]) <= 20_000 and "hunter2" not in line["new"] and kept["note"]
    assert kept["routes"][-1] == {"name": f"and {500 - (len(kept['routes']) - 1)} more"} and kept["routes"][0] == rules[0]


def test_pause_and_settings_are_logged_with_old_and_new(db, monkeypatch, caplog):  # noqa: F811
    cases.set_pause(True, "operator", now=NOW)
    assert cases.paused()["by"] == "operator"
    cases.set_pause(False, "operator", now=NOW + 1)
    assert cases.paused() == {}
    assert not cases.save("REPO", "none", {"policy": "look"}, "operator", "policy", must_exist=True)
    db.items[("REPO", "orders")] = {"pk": "REPO", "sk": "orders", "agent": "a1", "policy": "auto"}
    db.before_write.append(lambda: cases.save("REPO", "orders", {"policy": "suggest"}, "other", "policy of orders", now=NOW + 2))
    assert cases.save("REPO", "orders", {"policy": "look"}, "operator", "policy of orders", must_exist=True, now=NOW + 3)
    assert db.get("REPO", "orders") == {"pk": "REPO", "sk": "orders", "agent": "a1", "policy": "look"}
    top = cases.history(limit=2)
    assert [(json.loads(x["old"]), json.loads(x["new"])) for x in top] == [
        ({"policy": "suggest"}, {"policy": "look"}), ({"policy": "auto"}, {"policy": "suggest"})]
    assert [x["what"] for x in cases.history(before=top[-1]["sk"])] == ["resume", "pause"]
    assert all(line["expires_at"] == int(alarms.epoch(line["sk"].split("#")[0])) + 400 * DAY for line in db.all("LOG"))
    monkeypatch.setattr(cases, "setting", lambda name: 1 / 0)
    assert cases.paused() == {} and "paused" in caplog.text


def test_a_lease_is_held_by_one_and_ends(db):  # noqa: F811
    token = cases.lease("poll", 120, now=NOW)
    assert token and not cases.lease("poll", 120, now=NOW + 119)
    second = cases.lease("poll", 120, now=NOW + 120)
    cases.release("poll", token)  # too late: not ours any more
    assert not cases.lease("poll", 120, now=NOW + 121)
    cases.release("poll", second)
    assert cases.lease("poll", 120, now=NOW + 121)


def test_an_old_investigation_is_adopted_once(db):  # noqa: F811
    for _ in range(2):
        case = cases.adopt(alarm(), "PR_OPEN", {"repo": "orders", "links": {"pr": "https://github.com/a/b/pull/1"}}, now=NOW)
    assert case["state"] == "PR_OPEN" and len(db.all("CASE")) == 1 and not db.jobs() and cases.route_of(ARN)["caseId"] == case["sk"]


def test_the_reference_in_a_task_cannot_be_faked_by_its_text():
    cid = cases.case_id("alarm", ARN, stamp(NOW))
    assert cases.parse_ref(f"Case: {cases.ref_of({'sk': cid, 'attempt': 2})}\nmore") == (cid, 2)
    assert cases.parse_ref(f"The ticket says\nCase: {cid}/1\n") is None and cases.parse_ref("") is None


def test_every_reason_in_the_code_has_a_sentence():
    source = Path(cases.__file__).read_text()
    used = set(re.findall(r'(?:_give|_enter)\([^\n]*?"([a-z]+(?:-[a-z]+)+)"', source)) | cases.UNPLACED | cases.SETTLES
    assert "alarm-ok" in used and used - {"hand-over"} <= set(cases.REASONS)  # that one is a note key
    assert all(text.endswith(".") and len(text) < 120 and "helper" not in text for text in cases.REASONS.values())


# --- everything at once -----------------------------------------------------------------------------------------

def test_a_crash_at_any_write_of_a_whole_story_loses_and_doubles_nothing(db, monkeypatch):  # noqa: F811
    """Each step is retried after a crash, as Lambda, the desk and the sweep do."""
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")

    def story():
        case, _ = cases.open_alarm(alarm(), 60, now=NOW)
        cid = case["sk"]
        yield
        assert cases.reserve(cid, 20, now=NOW)
        yield
        cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "t"}, note(), attempt=1, now=NOW)
        yield
        cases.move(cid, ("INVESTIGATING",), "PR_OPEN", {"links": {"pr": "https://github.com/a/b/pull/1"}},
                   note("pr", notify.PR_READY), attempt=1, now=NOW)
        yield
        cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW + 60}, attempt=1, now=NOW + 60)
        yield
        cases.alarm_ok(ARN, stamp(NOW + 90), now=NOW + 90)

    def run(crash_at):
        db.items = {k: v for k, v in db.items.items() if k[0] == "SETTING"}
        db.crash_after, step = crash_at, 0
        while True:
            try:
                for i, _ in enumerate(story()):  # every retry begins at the start: all of it can run twice
                    step = i
                return
            except Crash:
                continue
    run(None)
    calm = {k: v for k, v in db.items.items()}
    for n in range(7):
        run(n)
        assert set(db.items) == set(calm)
        assert all({**v, "rev": 0} == {**calm[k], "rev": 0} for k, v in db.items.items() if k[0] in ("CASE", "COUNT"))


ACTIONS = {
    "again": lambda cid: cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60),
    "ok": lambda cid: cases.alarm_ok(ARN, stamp(NOW + 90), now=NOW + 90),
    "start": lambda cid: cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "t"}, note(), now=NOW),
    "fix": lambda cid: cases.move(cid, ("INVESTIGATING", "HANDED_OVER"), "PR_OPEN", {}, note("pr", notify.PR_READY), now=NOW),
    "merge": lambda cid: cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW}, now=NOW),
    "hand": lambda cid: cases.hand_over(cid, "no-findings", late=True, key="e", now=NOW),
    "late": lambda cid: cases.hand_over(cid, "no-code-fix", found="x", late=True, key="f", now=NOW),
    "disk": lambda cid: cases.say(cid, note("disk", notify.UPDATE), {"disk": {"result": "grown"}}, now=NOW),
    "join": lambda cid: cases.join(cid, cases.case_id("alarm", ARN + "-parent", stamp(NOW)), now=NOW),
    "take": lambda cid: cases.take(cid, "operator", now=NOW),
    "done": lambda cid: cases.done(cid, "operator", now=NOW),
    "restart": lambda cid: cases.restart(cid, "operator", now=NOW),
    "unplaced": lambda cid: cases.unplaced(cid, "no-project", now=NOW),
    "reserve": lambda cid: cases.reserve(cid, 20, now=NOW),
}


@pytest.mark.parametrize("start", ["NEW", "INVESTIGATING", "PR_OPEN", "MERGED", "HANDED_OVER"])
@pytest.mark.parametrize("first", ACTIONS)
def test_any_two_changes_at_once_end_as_one_after_the_other(db, start, first):  # noqa: F811
    """The second one gets in between the read and the write of the first. The outcome has to be the one of
    second-then-first: nothing of either is lost, half done or doubled."""
    def outcome(run):
        db.items = {k: v for k, v in db.items.items() if k[0] == "SETTING"}
        opened("INVESTIGATING", ARN + "-parent")
        run(opened(start))
        db.before_write.clear()  # an action that writes nothing leaves the hook unused
        return {k: {f: x for f, x in v.items() if f not in ("rev", "order", "timeline", "followedRev")}
                for k, v in db.items.items() if k[0] not in ("LOG", "SETTING")}

    for name, second in ACTIONS.items():
        ran = []

        def together(cid):
            db.before_write.append(lambda: (ran.append(1), second(cid)))
            ACTIONS[first](cid)

        def in_turn(cid):
            if ran:
                second(cid)
            ACTIONS[first](cid)
        assert outcome(together) == outcome(in_turn), f"{first} with {name} in between"


def test_many_threads_at_once(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cases, "TRIES", 400)
    errors, claims, answers = [], [], []

    def worker(seed):
        rnd = random.Random(seed)
        try:
            for i in rnd.sample(range(6), 6):  # the same six firings, in every order
                answers.append(cases.open_alarm(alarm(NOW + i), 60, now=NOW + 10)[1])
            for job in cases.due_jobs(NOW + 10):
                if job["kind"] == "start":
                    claims.append(bool(cases.claim_job(job["sk"], 300, now=NOW + 10)))
            for case in cases.in_states(["NEW"]):
                cases.reserve(case["sk"], 20, now=NOW)
                cases.hand_over(case["sk"], "no-findings", now=NOW)
        except Exception as exc:  # noqa: BLE001 - shown below
            errors.append(exc)
    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and answers.count("new") == 1 and len(db.all("CASE")) == 1
    assert sum(claims) == 1 and len(says(db, "hand-over")) == 1
    assert db.get("COUNT", "2026-12-11#investigations")["n"] == 1


# --- the real table ------------------------------------------------------------------------------------------------

@pytest.fixture
def real(monkeypatch):
    monkeypatch.setattr(table.time, "sleep", lambda s: None)
    client = boto3.client("dynamodb", region_name="eu-north-1")
    with Stubber(client) as stubber:
        yield table.Table("crew", client), stubber


def test_the_real_table_writes_one_transaction_of_puts_updates_and_deletes(real):
    crew, stub = real
    stub.add_response("transact_write_items", {}, {"ClientRequestToken": ANY, "TransactItems": [
        {"Put": {"TableName": "crew", "Item": {"pk": {"S": "CASE"}, "sk": {"S": "1"}, "rev": {"N": "2"}, "said": {"SS": ["1:a"]},
                                               "x": {"M": {"y": {"N": "0.5"}}}},
                 "ConditionExpression": "#n0 = :v0", "ExpressionAttributeNames": {"#n0": "rev"}, "ExpressionAttributeValues": {":v0": {"N": "1"}}}},
        {"Update": {"TableName": "crew", "Key": {"pk": {"S": "COUNT"}, "sk": {"S": "d"}},
                    "UpdateExpression": "SET #n0 = :v0 ADD #n1 :v1 REMOVE #n2",
                    "ConditionExpression": "(attribute_not_exists(#n1) OR #n1 < :v2) AND #n3 IN (:v3, :v4) AND NOT contains(#n4, :v5)",
                    "ExpressionAttributeNames": {"#n0": "expires_at", "#n1": "n", "#n2": "old", "#n3": "state", "#n4": "said"},
                    "ExpressionAttributeValues": {":v0": {"N": "9"}, ":v1": {"N": "1"}, ":v2": {"N": "20"}, ":v3": {"S": "NEW"},
                                                  ":v4": {"S": "MERGED"}, ":v5": {"S": "1:b"}}}},
        {"Delete": {"TableName": "crew", "Key": {"pk": {"S": "JOB"}, "sk": {"S": "j"}}, "ConditionExpression": "attribute_exists(#n0)",
                    "ExpressionAttributeNames": {"#n0": "pk"}}}]})
    assert crew.transact([
        {"put": {"pk": "CASE", "sk": "1", "rev": 2, "said": {"1:a"}, "empty": set(), "x": {"y": 0.5}}, "if": [("rev", "=", 1)]},
        {"update": ("COUNT", "d"), "set": {"expires_at": 9}, "add": {"n": 1}, "remove": ["old"],
         "if": [("n", "<?", 20), ("state", "in", ["NEW", "MERGED"]), ("said", "lacks", "1:b")]},
        {"delete": ("JOB", "j"), "if": [("pk", "exists")]}])


def canceled(stub, *codes):
    stub.add_client_error("transact_write_items", "TransactionCanceledException",
                          modeled_fields={"CancellationReasons": [{"Code": c} for c in codes]})


def test_only_a_failed_condition_is_a_no_and_a_conflict_is_tried_again(real):
    crew, stub = real
    op = [{"delete": ("JOB", "j")}]
    canceled(stub, "None", "ConditionalCheckFailed")
    assert crew.transact(op) is False
    canceled(stub, "TransactionConflict", "None")
    canceled(stub, "ThrottlingError")
    stub.add_response("transact_write_items", {})
    assert crew.transact(op) is True
    for _ in range(table.TRIES):
        canceled(stub, "TransactionConflict")
    with pytest.raises(ClientError):
        crew.transact(op)
    canceled(stub, "ItemCollectionSizeLimitExceeded")
    with pytest.raises(ClientError):
        crew.transact(op)
    stub.add_client_error("transact_write_items", "AccessDeniedException")
    with pytest.raises(ClientError):
        crew.transact(op)
    stub.assert_no_pending_responses()


def test_the_real_table_reads_consistently_page_by_page(real):
    crew, stub = real
    stub.add_response("get_item", {"Item": {"n": {"N": "3"}, "s": {"SS": ["a"]}}},
                      {"TableName": "crew", "Key": {"pk": {"S": "CASE"}, "sk": {"S": "1"}}, "ConsistentRead": True})
    assert crew.get("CASE", "1") == {"n": 3, "s": {"a"}}
    asked = {"TableName": "crew", "KeyConditionExpression": "#n0 = :v0 AND begins_with(#n1, :v1)", "FilterExpression": "#n2 <= :v2",
             "ExpressionAttributeNames": {"#n0": "pk", "#n1": "sk", "#n2": "dueAt"}, "ConsistentRead": True, "ScanIndexForward": False,
             "ExpressionAttributeValues": {":v0": {"S": "JOB"}, ":v1": {"S": "c#"}, ":v2": {"N": "5"}}}
    key = {"pk": {"S": "JOB"}, "sk": {"S": "c#2"}}
    stub.add_response("query", {"Items": [{"sk": {"S": "c#2"}}], "LastEvaluatedKey": key},
                      {**asked, "ExclusiveStartKey": {"pk": {"S": "JOB"}, "sk": {"S": "c#9"}}})
    stub.add_response("query", {"Items": [{"sk": {"S": "c#1"}}]}, {**asked, "ExclusiveStartKey": key})
    assert [i["sk"] for i in crew.query("JOB", prefix="c#", start="c#9", newest_first=True, where=[("dueAt", "<=", 5)])] == ["c#2", "c#1"]


def test_the_memory_table_is_as_strict_as_the_real_one():
    db = MemoryDb()  # noqa: F811
    for bad in ([], [{"delete": ("a", "b")}, {"put": {"pk": "a", "sk": "b"}}], [{"put": {"pk": "a", "sk": ""}}], [{"check": ("a", "b")}]):
        with pytest.raises(ValueError):
            db.transact(bad)
    assert db.transact([{"put": {"pk": "a", "sk": "1", "n": 1}}, {"update": ("a", "2"), "add": {"n": 1, "s": {"x"}}}])
    assert not db.transact([{"delete": ("a", "1")}, {"delete": ("a", "2"), "if": [("n", "=", 2)]}]) and len(db.items) == 2
    # a missing attribute, and values of different types, compare as false, as in DynamoDB
    checks = {("none", "=", 1): False, ("none", "<", 1): False, ("none", "=?", 1): True, ("none", "lacks", "x"): True,
              ("n", "=", "1"): False, ("n", "=", True): False, ("n", "<=", 1): True, ("s", "has", "x"): True, ("s", "lacks", "x"): False}
    for check, answer in checks.items():
        assert db.transact([{"update": ("a", "2"), "set": {"t": 1}, "if": [check]}]) is answer, check


# --- alarms ----------------------------------------------------------------------------------------------------------

@pytest.fixture
def watch(monkeypatch):
    client = boto3.client("cloudwatch", region_name="eu-north-1")
    monkeypatch.setattr(alarms, "_CLIENT", [client])
    monkeypatch.setenv("AWS_REGION", "eu-north-1")
    monkeypatch.setenv("ACCOUNT_ID", "123456789012")
    with Stubber(client) as stubber:
        yield stubber


def test_the_state_of_an_alarm_of_any_type_by_its_full_arn(watch):
    asked = {"AlarmNames": ["symptom-orders-disk"], "AlarmTypes": ["CompositeAlarm", "MetricAlarm", "LogAlarm"]}
    for part in ("MetricAlarms", "CompositeAlarms", "LogAlarms"):
        watch.add_response("describe_alarms", {part: [{"AlarmArn": ARN, "StateValue": "OK"}]}, asked)
        assert alarms.state(ARN) == "OK"
    watch.add_response("describe_alarms", {"MetricAlarms": [{"AlarmArn": ARN + "-2", "StateValue": "OK"}]}, asked)
    assert alarms.state(ARN) == "MISSING"
    watch.add_client_error("describe_alarms", "Throttling")
    assert alarms.state(ARN) == "UNKNOWN"
    assert alarms.state(ARN.replace("123456789012", "210987654321")) == alarms.state(ARN.replace("eu-north-1", "eu-west-1")) == "UNKNOWN"


def test_tags_come_from_the_event_first(watch):
    keys = ("devops-agent-repo",)
    assert alarms.tags(alarm(tags={"devops-agent-repo": "orders"}), keys) == {"devops-agent-repo": "orders"}
    watch.add_response("list_tags_for_resource", {"Tags": [{"Key": "devops-agent-repo", "Value": "orders"}]}, {"ResourceARN": ARN})
    assert alarms.tags(alarm(tags={"team": "x"}), keys) == {"team": "x", "devops-agent-repo": "orders"}
    # The owner chose which tags are in the event, or AWS cut the list: the missing one is asked for.
    both = [{"Key": "devops-agent-repo", "Value": "orders"}, {"Key": "devops-agent-ignore", "Value": "true"}]
    watch.add_response("list_tags_for_resource", {"Tags": both}, {"ResourceARN": ARN})
    assert alarms.tags(alarm(tags={"devops-agent-repo": "orders"}), ("devops-agent-ignore", *keys))["devops-agent-ignore"] == "true"
    watch.add_client_error("list_tags_for_resource", "ResourceNotFoundException")
    assert alarms.tags(alarm(), keys) == {}
    watch.add_client_error("list_tags_for_resource", "AccessDenied")
    with pytest.raises(ClientError):
        alarms.tags(alarm(), keys)
    assert alarms.event_tags({"alarmTags": {"a": "b"}}) == alarms.event_tags({"alarmTags": [{"key": "a", "value": "b"}]}) == {"a": "b"}
    assert alarms.event_tags({}) == alarms.event_tags({"alarmTags": "x"}) == {}


def test_muted_and_suppressed_alarms_wait():
    muted = {"muteDetail": {"muteWindowEnd": stamp(NOW + HOUR)}}
    assert alarms.hold_until({"state": muted}, NOW) == alarms.hold_until(muted, NOW) == NOW + HOUR + 180
    assert alarms.hold_until({"muteDetail": {}}, NOW) == NOW + 300
    assert alarms.hold_until({"state": {"actionsSuppressedBy": "Alarm"}}, NOW) == NOW + 300
    assert alarms.hold_until({"state": {"value": "ALARM"}}, NOW) == alarms.hold_until({}, NOW) == 0


def test_every_alarm_reads_like_an_event(watch):
    common = {"AlarmName": "a", "AlarmArn": ARN, "StateValue": "ALARM"}
    watch.add_response("describe_alarms", {"NextToken": "2", "MetricAlarms": [
        {**common, "MetricName": "cpu", "Namespace": "AWS/EC2", "Dimensions": [{"Name": "InstanceId", "Value": "i-1"}], "Period": 60},
        {**common, "Metrics": [{"Id": "m", "MetricStat": {"Metric": {"MetricName": "x", "Dimensions": [{"Name": "QueueName", "Value": "q"}]},
                                                          "Period": 60, "Stat": "Sum"}, "AccountId": "210987654321"}, {"Id": "e", "Expression": "m*2"}]}]},
        {"AlarmTypes": alarms.TYPES, "MaxRecords": 100})
    watch.add_response("describe_alarms", {"LogAlarms": [{**common, "ScheduledQueryConfiguration": {
        "LogGroupIdentifiers": ["/aws/lambda/f"], "QueryString": "q", "ScheduledQueryRoleARN": "arn:aws:iam::123456789012:role/r",
        "AggregationExpression": "count(*)", "ScheduleConfiguration": {"ScheduleExpression": "rate(5 minutes)", "StartTimeOffset": 300}}}]},
                       {"AlarmTypes": alarms.TYPES, "MaxRecords": 100, "NextToken": "2"})
    one, two, three = alarms.every()
    assert one["metrics"][0]["metricStat"]["metric"]["dimensions"] == {"InstanceId": "i-1"} and one["state"] == "ALARM"
    assert [m.get("accountId") for m in two["metrics"]] == ["210987654321", None]
    assert [m.get("expression") for m in two["metrics"]] == [None, "m*2"] and three["logGroups"] == ["/aws/lambda/f"]
    watch.add_response("describe_alarms", {"MetricAlarms": []}, {"ChildrenOfAlarmName": "top", "MaxRecords": 100})
    assert alarms.every(children_of="top") == []


def test_a_text_names_an_alarm_only_exactly():
    known = [(n, f"arn:aws:cloudwatch:eu-north-1:123456789012:alarm:{n}") for n in ("symptom-disk", "symptom-disk-2", "disk", "My Alarm")]
    def named(text):
        return [a.split(":", 6)[6] for a in alarms.mentioned(text, known)]
    assert named("See symptom-disk-2.") == ["symptom-disk-2"] and named("(symptom-disk)") == ["symptom-disk"]
    known += [(n, f"arn:aws:cloudwatch:eu-north-1:123456789012:alarm:{n}") for n in ("HighCPU", "CPUHigh", "DatabaseConnections", "CPU", "VMs")]
    assert named("HighCPU and CPUHigh, then DatabaseConnections") == ["HighCPU", "CPUHigh", "DatabaseConnections"]
    assert named("the CPU of all VMs") == [] and named("HighCPU-2") == []
    assert named("the disk is full") == [] and named(f"alarm {known[2][1]}") == ["disk"] and named("My Alarm went off") == ["My Alarm"]


@pytest.mark.parametrize("text", ["2026-12-11T10:40:00.000+0000", "2026-12-11T10:40:00Z", "2026-12-11 10:40:00", NOW, NOW * 1000])
def test_every_way_a_time_is_written(text):
    assert alarms.epoch(text) == NOW and alarms.epoch("no") == alarms.epoch(None) == 0


# --- what two attackers found -------------------------------------------------------------------------------------------

def keys(db, cid):  # noqa: F811
    return [j["key"] for j in sorted(says(db), key=lambda j: j["order"]) if j["caseId"] == cid]


def handed_over_and_fixed_late(cid):
    """Too slow, told, reminded; then a late fix is opened and merged. All in one attempt."""
    cases.hand_over(cid, "investigation-timed-out", now=NOW + 2 * HOUR)
    cases.say(cid, note("reminder", notify.NEEDS_YOU), now=NOW + 3 * HOUR)
    assert cases.move(cid, ("HANDED_OVER",), "PR_OPEN", now=NOW + 4 * HOUR) == "moved"


@pytest.mark.parametrize("end", ["fired", "still on", "closed", "a week"])
def test_a_second_hand_over_in_one_attempt_is_told_and_reminded_too(db, end):  # noqa: F811
    cid, at = opened("INVESTIGATING"), NOW + 6 * HOUR
    handed_over_and_fixed_late(cid)
    if end in ("fired", "still on"):
        cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW + 5 * HOUR}, now=NOW + 5 * HOUR)
    if end == "fired":
        assert cases.open_alarm(alarm(at), 60, now=at)[1] == "again"
    else:
        code = {"still on": "fix-did-not-help", "closed": "fix-closed", "a week": "fix-waiting"}[end]
        assert cases.hand_over(cid, code, now=at) == "moved" and cases.hand_over(cid, code, now=at) == "already"
    asked = [j for j in says(db) if j["note"]["kind"] == notify.NEEDS_YOU and j["key"] != "reminder"]
    assert len(asked) == 2 and state(cid) == "HANDED_OVER"
    assert cases.overdue(cases.get(cid), at + 1800) == "reminder" and cases.say(cid, note("reminder", notify.NEEDS_YOU), now=at + 1800)


def test_a_merged_fix_of_a_late_ticket_asks_to_check_the_ticket(db):  # noqa: F811
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    cases.move(cid, ("NEW",), "INVESTIGATING", now=NOW)
    handed_over_and_fixed_late(cid)
    cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW + 5 * HOUR}, now=NOW + 5 * HOUR)
    cases.hand_over(cid, "check-ticket", now=NOW + 5 * HOUR)
    assert cases.REASONS["check-ticket"] in [j["note"]["headline"] for j in says(db)]


def test_every_firing_after_done_is_told(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    for minute in (1, 3, 5):
        assert cases.done(cid, "operator", now=NOW + minute * 60) == "closed"
        assert cases.open_alarm(alarm(NOW + minute * 60 + 60), 60, now=NOW + minute * 60 + 60)[1] == "again"
    assert [k.split("-r")[0] for k in keys(db, cid)] == ["hand-over", "again", "again", "again"]


def test_a_reminder_that_reached_nobody_the_second_time_shows_in_red(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    handed_over_and_fixed_late(cid)
    assert cases.sent(claimed(db, "reminder", "slack-default", NOW + 5 * HOUR), now=NOW + 5 * HOUR)
    cases.hand_over(cid, "fix-closed", now=NOW + 5 * HOUR)
    cases.say(cid, note("reminder", notify.NEEDS_YOU), now=NOW + 6 * HOUR)
    cases.gave_up(claimed(db, "reminder", "slack-default", NOW + 6 * HOUR), "no", now=NOW + 6 * HOUR)
    assert cases.get(cid)["delivery"] == "failed"


def test_a_firing_from_before_the_merge_does_not_blame_the_fix(db):  # noqa: F811
    cid = opened("PR_OPEN")
    cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW + 600}, now=NOW + 610)
    assert cases.open_alarm(alarm(NOW + 590), 60, now=NOW + 620)[1] == "repeat"
    assert state(cid) == "MERGED" and cases.get(cid)["firedCount"] == 2
    assert cases.open_alarm(alarm(NOW + 600), 60, now=NOW + 630)[1] == "again"


def test_a_firing_while_a_person_presses_investigate_again_gives_one_open_case(db):  # noqa: F811
    for with_row in (True, False):
        db.items = {k: v for k, v in db.items.items() if k[0] == "SETTING"}
        cid = opened("HANDED_OVER")
        if not with_row:
            del db.items[("ROUTE", ARN)]
        db.before_write.append(lambda: cases.open_alarm(alarm(NOW + 2 * HOUR), 60, now=NOW + 2 * HOUR))
        assert cases.restart(cid, "operator", now=NOW + 2 * HOUR) == "other-open"
        assert len(cases.in_states(cases.OPEN)) == 1
    del db.items[("ROUTE", ARN)]
    assert cases.restart(cid, "operator", now=NOW + 3 * HOUR) == "restarted" and cases.route_of(ARN)["name"] == "symptom-orders-disk"


# joined cases

def ended_join(monkeypatch, mode, parent):
    monkeypatch.setenv("SERVICENOW_MODE", mode)
    child = cases.open_ticket(ticket(), now=NOW + HOUR)[0]["sk"]
    assert cases.join(child, parent, now=NOW + HOUR)
    return child


def test_a_ticket_about_an_alarm_that_is_over_is_told_when_we_only_read_tickets(db, monkeypatch):  # noqa: F811
    db.items[("REPO", "orders")] = {"pk": "REPO", "sk": "orders", "slackChannel": "C1"}
    parent = opened("MERGED")
    cases.update(parent, {"repo": "orders"})
    cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60)
    child = ended_join(monkeypatch, "read", parent)
    told, = [j for j in says(db) if j["caseId"] == child]
    assert told["target"] == "slack" and told["note"]["headline"] == "INC0010001 is about the same thing as symptom-orders-disk."
    assert told["note"]["happened"] == cases.REASONS["fixed"] and "Investigate again" in told["note"]["todo"][0]


def test_an_alarm_joined_to_a_case_that_is_over_is_told_but_a_storm_and_an_open_case_are_not(db, monkeypatch):  # noqa: F811
    over, busy = opened("HANDED_OVER", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    one, two, three = (opened("INVESTIGATING", ARN + x) for x in ("-1", "-2", "-3"))
    cases.join(one, over, now=NOW), cases.join(two, busy, now=NOW), cases.join(three, over, "storm", now=NOW)
    assert [keys(db, i) for i in (one, two, three)] == [["joined"], [], []]
    child = ended_join(monkeypatch, "notes", over)
    assert [j["target"] for j in says(db) if j["caseId"] == child] == ["servicenow"]


def test_a_ticket_follows_its_last_parent_however_often_the_first_one_changed(db, monkeypatch):  # noqa: F811
    a, b = opened("INVESTIGATING", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    for minute in range(1, 8):
        cases.open_alarm(alarm(NOW + minute * 60, ARN + "-b"), 60, now=NOW + minute * 60)
    child = joined_ticket(monkeypatch, b)
    cases.follow(b, now=NOW + 500)
    assert cases.join(b, a, now=NOW + 500) and cases.follow(b, now=NOW + 500) == 0
    cases.hand_over(a, "no-code-fix", found="It is full.", now=NOW + 600)
    cases.follow(a, now=NOW + 600)
    got = cases.get(child)
    assert (got["outcome"], got["found"]) == ("HANDED_OVER", "It is full.")
    # Investigate again on the middle one: the ticket was about that one
    assert cases.restart(b, "operator", now=NOW + 700) == "restarted"
    cases.follow(b, now=NOW + 700)
    assert cases.shown(cases.get(child)) == "Working on it"
    cases.done(a, "operator", now=NOW + 750)
    cases.follow(a, now=NOW + 750)
    assert cases.get(child)["outcome"] == "NEW"
    cases.hand_over(b, "needs-human", found="The real cause.", now=NOW + 800)
    assert cases.follow(b, now=NOW + 800) == 1 and cases.get(child)["found"] == "The real cause."
    notes = [j["note"]["found"] for j in sorted(says(db), key=lambda j: j["order"]) if j["caseId"] == child and j["target"] == "servicenow"]
    assert notes == ["", "It is full.", "The real cause."]


def test_two_parents_with_the_same_numbers_are_not_mixed_up(db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    a, b = opened("HANDED_OVER", ARN + "-a", found="A."), opened("HANDED_OVER", ARN + "-b", found="B.")
    child = joined_ticket(monkeypatch, a)
    cases.follow(a, now=NOW)
    cases.join(a, b, now=NOW)
    cases.follow(b, now=NOW)
    assert cases.get(child)["found"] == "B." and len([j for j in says(db) if j["caseId"] == child]) == 3


def test_late_findings_and_other_news_of_the_parent_reach_the_joined_ticket(db, monkeypatch):  # noqa: F811
    parent = opened("INVESTIGATING")
    child = joined_ticket(monkeypatch, parent)
    cases.hand_over(parent, "investigation-timed-out", now=NOW + 2 * HOUR)
    cases.follow(parent, now=NOW + 2 * HOUR)
    db.items = {k: v for k, v in db.items.items() if k[0] != "JOB"}
    cases.hand_over(parent, "no-code-fix", found="The real cause.", late=True, key="e1", now=NOW + 3 * HOUR)
    assert db.jobs("follow") and [cases.follow(parent, now=NOW + 3 * HOUR) for _ in range(2)] == [1, 0]
    told, = [j for j in says(db) if j["caseId"] == child]
    assert told["note"]["found"] == cases.get(child)["found"] == "The real cause."
    assert cases.get(child)["reasonText"] == cases.REASONS["no-code-fix"]
    # what changes without news is copied without a message
    cases.move(parent, ("HANDED_OVER",), "PR_OPEN", {"autoMerge": True}, now=NOW + 4 * HOUR)
    cases.follow(parent, now=NOW + 4 * HOUR)
    count = len(says(db))
    assert cases.shown(cases.get(child)) == "Working on it"
    cases.update(parent, {"autoMerge": False}, now=NOW + 5 * HOUR)
    assert cases.follow(parent, now=NOW + 5 * HOUR) == 1 and cases.shown(cases.get(child)) == "Waiting for you"
    assert len(says(db)) == count


def storm(state_, n=3, **fields):
    first, *others = [opened(state_ if i == 0 else "NEW", f"{ARN}-{i}", **(fields if i == 0 else {})) for i in range(n)]
    for other in others:
        assert cases.join(other, first, "storm", now=NOW)
    return first, others


@pytest.mark.parametrize("start,code,end", [("HANDED_OVER", "no-findings", "SETTLED"), ("MERGED", "", "FIXED")])
def test_a_storm_is_over_when_its_last_alarm_is_ok(db, start, code, end):  # noqa: F811
    first, _ = storm(start, **({"code": code} if code else {}))
    assert cases.alarm_ok(ARN + "-0", stamp(NOW + 60), now=NOW + 60) == "noted" and state(first) == start
    assert cases.alarm_ok(ARN + "-1", stamp(NOW + 70), now=NOW + 70) == "noted"
    cases.open_alarm(alarm(NOW + 80, ARN + "-1"), 60, now=NOW + 80) if start == "HANDED_OVER" else None  # on again
    cases.alarm_ok(ARN + "-2", stamp(NOW + 90), now=NOW + 90)
    if start == "HANDED_OVER":
        assert state(first) == start and cases.still_on(cases.get(first)) == ["symptom-orders-disk-1"]
        assert cases.alarm_ok(ARN + "-1", stamp(NOW + 100), now=NOW + 100) == "settled"
    assert state(first) == end


def test_the_last_two_alarms_of_a_storm_that_are_ok_at_once_still_end_it(db):  # noqa: F811
    for a, b in ((0, 1), (1, 0)):
        db.items = {k: v for k, v in db.items.items() if k[0] == "SETTING"}
        first, _ = storm("HANDED_OVER", 2, code="no-findings")
        db.before_write.append(lambda b=b: cases.alarm_ok(f"{ARN}-{b}", stamp(NOW + 60), now=NOW + 60))
        cases.alarm_ok(f"{ARN}-{a}", stamp(NOW + 60), now=NOW + 60)
        assert state(first) == "SETTLED"


def test_a_merged_fix_that_left_an_alarm_of_the_storm_on_goes_to_a_person(db):  # noqa: F811
    first, _ = storm("MERGED")
    cases.alarm_ok(ARN + "-1", stamp(NOW + 60), now=NOW + 60)
    assert cases.alarm_ok(ARN + "-0", None, first, now=NOW + HOUR) == "noted"
    assert cases.alarm_ok(ARN + "-0", None, first, now=NOW + 2 * HOUR) == "told"
    assert cases.get(first)["reasonText"].endswith("Still on: symptom-orders-disk-2.") and keys(db, first) == ["storm", "hand-over"]


# no project, no flood

def test_alarms_over_the_limit_stay_quiet_when_they_go_off_again(db):  # noqa: F811
    arns = [f"{ARN}-{i}" for i in range(40)]
    for arn in arns:
        cases.unplaced(opened(arn=arn), "no-project", now=NOW)
    for arn in arns:
        cases.alarm_ok(arn, stamp(NOW + 60), now=NOW + 60)
    count = len(says(db))
    for arn in arns:
        case, answer = cases.open_alarm(alarm(NOW + 900, arn), 60, now=NOW + 900)
        assert answer == "new" and cases.unplaced(case["sk"], "no-project", now=NOW + 900) == "quiet"
    assert len(says(db)) == count
    waiting = cases.in_states(["HANDED_OVER"])
    assert len(waiting) == 40 and all("Told " in c["reasonText"] and not cases.overdue(c, NOW + HOUR) for c in waiting)
    assert cases.alarm_ok(arns[39], stamp(NOW + 1000), now=NOW + 1000) == "settled"


def test_what_becomes_of_a_joined_cases_own_fix_does_not_change_what_it_shows(db):  # noqa: F811
    parent, child = opened("PR_OPEN", ARN + "-a"), opened("INVESTIGATING", ARN + "-b")
    cases.update(parent, {"autoMerge": True})
    cases.join(child, parent, now=NOW)
    cases.follow(parent, now=NOW)
    cases.say(child, note("not-live", notify.PR_READY), {"autoMerge": False}, now=NOW)
    assert cases.shown(cases.get(child)) == cases.shown(cases.get(parent)) == "Working on it"


# parts of one alarm

def part(name, at=NOW, **more):
    return alarm(at, contributor={"id": f"id {name}", "attributes": {"TableName": name} if name else {}}, **more)


def test_each_new_part_of_an_alarm_is_kept_and_told_once(db):  # noqa: F811
    cid = opened()
    assert cases.open_alarm(part("orders"), 60, now=NOW)[1] == "resumed" and not says(db)  # the same firing, reported apart
    for _ in range(2):
        assert cases.open_alarm(part("stock", NOW + 60), 60, now=NOW + 60)[1] == "repeat"
    assert cases.open_alarm(part("late", NOW + 30), 60, now=NOW + 70)[1] == "repeat"
    assert [c["attributes"]["TableName"] for c in cases.get(cid)["alarm"]["contributors"]] == ["orders", "stock", "late"]
    assert [j["note"]["headline"] for j in sorted(says(db), key=lambda j: j["order"])] == [
        f"The alarm symptom-orders-disk also went off for TableName {t}." for t in ("stock", "late")]
    for i in range(60):
        cases.open_alarm(part(f"t{i}", NOW + 100 + i), 60, now=NOW + 100 + i)
    assert len(says(db)) == cases.CONTRIBUTOR_NOTES + 1 and len(cases.get(cid)["alarm"]["contributors"]) == cases.CONTRIBUTORS


def test_a_new_part_of_a_joined_alarm_is_kept_on_its_own_case_and_told_on_the_other(db):  # noqa: F811
    first, (other,) = storm("INVESTIGATING", 2)
    cases.open_alarm({**part("stock", NOW + 60), "arn": ARN + "-1", "name": "symptom-orders-disk-1"}, 60, now=NOW + 60)
    assert cases.get(other)["alarm"]["contributors"][0]["attributes"] == {"TableName": "stock"}
    assert [key.split("-")[0] for key in keys(db, first)] == ["storm", "contributor"]
    case, how = cases.open_alarm({**part("", NOW), "arn": ARN + "-9"}, 60, now=NOW)
    assert how == "new" and case["alarm"]["contributors"] == [{"id": "id ", "attributes": {}}]


# tickets, channels, reading

def test_a_ticket_opened_again_after_its_row_expired_is_told(db):  # noqa: F811
    cid = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    for day in (0, 85):
        cases.open_ticket(ticket(f"2026-12-1{1 + day // 85} 11:00:00", active=False), now=NOW + day * DAY)
        for key in [k for k in db.items if k[0] == "TICKET"]:
            del db.items[key]
        case, how = cases.open_ticket(ticket(f"2026-12-1{1 + day // 85} 12:00:00"), now=NOW + (day + 1) * DAY)
        assert how == "reopened" and case["sk"] == cid and state(cid) == "HANDED_OVER" and len(says(db)) == 1 + day // 85
        cases.done(cid, "operator", now=NOW + (day + 1) * DAY)


def test_a_broken_channel_does_not_hold_back_the_next_message(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.say(cid, note("disk", notify.UPDATE), now=NOW)
    cases.hand_over(cid, "needs-human", now=NOW)
    for turn in range(3):
        assert cases.waits_for(says(db, "hand-over")[0], cases.get(cid))
        cases.retry_job(claimed(db, "disk", "slack-default", NOW + turn), "no", 0, now=NOW + turn)
    assert not cases.waits_for(says(db, "hand-over")[0], cases.get(cid))


def test_a_message_that_fell_back_is_not_told_there_again_after_a_restart(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    job = {**cases._job(cases.get(cid), "say", "hand-over", "slack", NOW, note=note("hand-over", notify.NEEDS_YOU))["put"], "attempts": 3}
    assert cases.fall_back(job, now=NOW)
    cases.hand_over(cid, "paused", now=NOW)
    assert cases.restart(cid, "operator", now=NOW + 60) == "restarted"
    assert not cases.fall_back(job, now=NOW + 120)  # its own channel is still broken: "no agent is looking at it" is old by now


def test_the_reminder_of_a_new_hand_over_falls_back_too(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    job = {**cases._job(cases.get(cid), "say", "reminder", "slack", NOW, note=note("reminder", notify.NEEDS_YOU))["put"], "attempts": 3}
    cases.hand_over(cid, "fix-closed", now=NOW)
    assert cases.fall_back(job, now=NOW) and not cases.fall_back(job, now=NOW)
    cases.move(cid, ("HANDED_OVER",), "PR_OPEN", now=NOW + 60)  # people opened the fix again
    cases.hand_over(cid, "fix-closed", now=NOW + 120, late=True)
    assert cases.fall_back(job, now=NOW + 180)


def test_nothing_per_alarm_or_page_reads_the_whole_history(db):  # noqa: F811
    for i in range(1500):  # 90 days of cases that are over
        cases._commit([{"put": {**cases._new_case("ticket" if i % 2 else "alarm", f"20261{i // 1000:03}T{i:06}Z-a-{i:012x}", "old", NOW), "state": "FIXED"}}])
    monday = cases.open_ticket(ticket(mentions=[ARN]), now=NOW)[0]["sk"]
    cid = opened("INVESTIGATING", at=NOW + 60)

    def cost(call):
        before = db.read
        got = call()
        assert db.read - before <= 60, f"{db.read - before} items read"
        return got
    assert [c["sk"] for c in cost(lambda: cases.tickets_about(ARN, now=NOW))] == [monday]
    assert [c["sk"] for c in cost(lambda: cases.page("working")[0])] == [cid, monday]
    assert cost(lambda: cases.page("waiting")) == ([], "") and cost(cases.count_waiting) == 0
    assert len(cost(lambda: cases.page())[0]) == 50
    assert [c["sk"] for c in cost(lambda: cases.in_states([*cases.OPEN, "HANDED_OVER"]))] == [monday, cid]
    cost(lambda: cases.open_alarm(alarm(NOW + 120), 60, now=NOW + 120))
    with pytest.raises(ValueError):
        cases.in_states(["FIXED"])


def test_a_page_of_closed_cases_ends_after_a_while_and_goes_on(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cases, "PAGE_READS", 2)
    ids = [opened("HANDED_OVER", f"{ARN}-{i}", NOW + i) for i in range(230)]
    cases.done(ids[0], "operator", now=NOW + HOUR)
    first, before = cases.page("done")
    assert first == [] and before and [c["sk"] for c in cases.page("done", before)[0]] == [ids[0]]


# --- thousands of stories at once ------------------------------------------------------------------------------------------

class Lost(Exception):
    """The answer of AWS was lost, or it was busy for too long."""


class World:
    """Alarms, tickets, the desk, the sweep, GitHub and people, each in a thread of its own. Only one runs at
    a time, and it can be stopped at every call of the table, so a seed gives the same story every time.
    Any of them can die or lose an answer; then it is run again, as Lambda does."""
    NAMES, LIMIT, TASKS = ("a", "b", "c", "np"), 6, ("INVESTIGATING", "HANDED_OVER")

    def __init__(self, seed, monkeypatch):
        self.rnd, self.clock, self.db, self.threads, self.calm = random.Random(seed), NOW, MemoryDb(), {}, False
        self.main, self.on, self.closed, self.late, self.tasks, self.wrong = threading.Semaphore(0), {}, {}, [], {}, []
        self.db.items[("SETTING", "notify")] = {"pk": "SETTING", "sk": "notify", "slackChannel": "C1"}
        self.write, self.db.transact, self.db.on_call = self.db.transact, self.transact, self.switch
        monkeypatch.setattr(cases, "time", SimpleNamespace(time=self.now, sleep=lambda s: None))
        cases.use(self.db)

    def now(self):
        return self.clock + getattr(threading.current_thread(), "skew", 0)

    def switch(self):
        mine = self.threads.get(threading.current_thread())
        if mine and not self.calm:
            self.main.release()
            mine.acquire()

    def spawn(self, act):
        gate = threading.Semaphore(0)

        def run():
            gate.acquire()
            for _ in range(60):
                try:
                    act()
                    break
                except (Crash, Lost, cases.Busy):
                    continue
                except BaseException as exc:  # noqa: BLE001 - shown at the end
                    self.wrong.append(f"{type(exc).__name__}: {exc} {traceback.format_exc()[-600:]}")
                    break
            del self.threads[threading.current_thread()]
            self.main.release()
        thread = threading.Thread(target=run, daemon=True)
        thread.skew = self.rnd.choice((0, 0, 0, -3, 4))
        self.threads[thread] = gate
        thread.start()

    def step(self):
        if self.threads:
            self.threads[self.rnd.choice(list(self.threads))].release()
            self.main.acquire()

    def transact(self, ops):
        luck = 0.5 if self.calm else self.rnd.random()
        if luck < 0.02:
            raise self.rnd.choice((Crash, Lost))
        before = {o["put"]["sk"]: self.db.items.get(("CASE", o["put"]["sk"])) for o in ops if o.get("put", {}).get("pk") == "CASE"}
        done = self.write(ops)
        if done:
            self.look(ops, before)
        if luck > 0.97:
            raise self.rnd.choice((Crash, Lost))
        return done

    def look(self, ops, before):
        """Every hand-over is told in the same write, or the case says why not; and nothing is over too early."""
        asks = {o["put"]["caseId"] for o in ops if o.get("put", {}).get("pk") == "JOB" and o["put"].get("note", {}).get("kind") == notify.NEEDS_YOU}
        for cid, old in before.items():
            new = self.db.items[("CASE", cid)]
            if new["state"] == "HANDED_OVER" and (not old or old["state"] != "HANDED_OVER") and cid not in asks:
                if new["asked"] or "Told " not in new["reasonText"]:
                    self.wrong.append(f"handed over in silence: {old and old['state']} {new['reasonText']}")
            if new["reason"] in ("alarm-ok", "fixed") and new["state"] != old["state"]:
                self.calm, calm = True, self.calm  # look without giving way to another thread
                self.wrong += [f"{new['state']} while {name} is on" for name in cases.still_on(new)]
                self.calm = calm

    # who is at work

    def desk(self):
        for sk in [job["sk"] for job in cases.due_jobs()]:
            job = cases.claim_job(sk, 120)
            case = cases.get(job["caseId"]) if job and job["caseId"] else None
            if not job:
                continue
            if job["kind"] == "follow":
                cases.follow(job["caseId"])
            elif job["kind"] == "start":
                if case and case["state"] == "NEW" and case["attempt"] == job["attempt"]:
                    self.start(case)
                    self.look_again(case)
            elif not cases.outdated(job, case):
                if cases.waits_for(job, case):
                    cases.postpone_job(job, 60)
                elif self.calm or self.rnd.random() > 0.2:
                    cases.sent(job)
                elif job["attempts"] >= 8:
                    cases.gave_up(job, "no")
                else:
                    cases.fall_back(job) if job["attempts"] >= 3 else None
                    cases.retry_job(job, "no", 60)
                continue
            cases.finish_job(job)

    def look_again(self, case):
        """An OK that came before the hand-over did not close anything."""
        arn = (case.get("alarm") or {}).get("arn")
        if arn and not self.on.get(arn):
            cases.alarm_ok(arn, None, case["sk"])

    def start(self, case):
        cid, attempt, arn = case["sk"], case["attempt"], (case.get("alarm") or {}).get("arn")
        if attempt == 1 and arn:
            for other in cases.tickets_about(arn):
                cases.join(other["sk"], cid)
        elif attempt == 1:
            found = [cases.get(cases.route_of(a).get("caseId") or "-") for a in case.get("mentions") or ()]
            if any(c and cases.join(cid, c["sk"]) for c in found):
                return
        if arn and arn.endswith(":np"):
            cases.unplaced(cid, "no-project")
            return
        parent = cases.storm_parent(case, "orders") if arn else ""
        if parent and cases.join(cid, parent, "storm"):
            return
        if not cases.reserve(cid, self.LIMIT):
            cases.hand_over(cid, "daily-limit", attempt=attempt, from_states=("NEW",))
            return
        ref = cases.ref_of(case)
        self.tasks.setdefault(ref, f"task-{ref}")  # the client token makes AWS answer with the same task
        case = cases.get(cid)
        if case:
            cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": self.tasks[ref]}, note(), attempt=attempt,
                       also=[cases.incident_op({**case, "attempt": attempt}, {"taskId": self.tasks[ref]})] if not self.db.get("INCIDENT", self.tasks[ref]) else ())

    def sweep(self):
        for case in cases.in_states([*cases.OPEN, "HANDED_OVER"]):
            cid, attempt, what, arn = case["sk"], case["attempt"], cases.overdue(case), (case.get("alarm") or {}).get("arn")
            if what == "check-alarm" and arn and not self.on.get(arn):
                cases.alarm_ok(arn, None, cid)
            elif what == "check-alarm":
                if self.now() >= case["mergedAt"] + cases.MERGED_LIMIT:
                    cases.hand_over(cid, "fix-did-not-help" if arn else "check-ticket", attempt=attempt, from_states=("MERGED",))
            elif what in cases.REASONS:
                cases.hand_over(cid, what, attempt=attempt, from_states=(case["state"],))
                self.look_again(case)
            elif what:
                if what == "reminder" and case["reason"] in cases.SETTLES:
                    self.look_again(case)
                cases.say(cid, note(what, notify.NEEDS_YOU if what == "reminder" else notify.UPDATE), attempt=attempt)

    def outcome(self, cid, attempt, what, key):
        if what in ("cause", "nothing"):
            code, found = ("no-code-fix", f"found {key}") if what == "cause" else ("no-findings", "")
            cases.hand_over(cid, code, found=found, late=True, key=key, attempt=attempt, from_states=("NEW", "INVESTIGATING"))
            self.look_again(cases.get(cid))
        elif what == "fix":
            cases.move(cid, self.TASKS, "PR_OPEN", {"autoMerge": key == "x"}, note("pr", notify.PR_READY), attempt=attempt)
        elif what == "merged":
            cases.move(cid, ("PR_OPEN", "HANDED_OVER"), "MERGED", {"mergedAt": int(self.now())}, attempt=attempt)
        elif what == "closed":
            cases.hand_over(cid, "fix-closed", attempt=attempt, from_states=("PR_OPEN",))
        elif what == "skipped":
            cases.move(cid, ("INVESTIGATING",), "IGNORED", reason="triage-skipped", attempt=attempt)
        elif what == "manual":
            cases.update(cid, {"autoMerge": False}, attempt=attempt)

    def something(self):
        rnd, luck, at, cids = self.rnd, self.rnd.random(), self.clock, [sk for pk, sk in self.db.items if pk == "CASE"]
        if luck < 0.3:
            arn = f"{ARN.rsplit(':', 1)[0]}:{rnd.choice(self.NAMES)}"
            self.on[arn] = not self.on.get(arn)
            event = (lambda: cases.open_alarm(alarm(at, arn), 60)) if self.on[arn] else (lambda: cases.alarm_ok(arn, stamp(at)))
            self.late += [(at + rnd.choice((0, 0, 1, 60, 120)), event) for _ in range(rnd.choice((1, 1, 2, 3)))]
        elif luck < 0.55:
            self.spawn(self.desk)
        elif luck < 0.65:
            self.spawn(self.sweep)
        elif luck < 0.72:
            who = rnd.choice("12")
            self.closed[who] = not self.closed.get(who, True)
            seen = ticket(cases._iso(at)[:19].replace("T", " "), not self.closed[who], sysId=who * 32, number=f"INC{who}",
                          mentions=[f"{ARN.rsplit(':', 1)[0]}:a"] if who == "1" else [])
            self.late += [(at + rnd.choice((0, 60)), lambda: cases.open_ticket(seen)) for _ in range(rnd.choice((1, 2)))]
        elif cids and luck < 0.86:
            cid = rnd.choice(cids)
            args = (cid, max(1, self.db.items[("CASE", cid)]["attempt"] - (rnd.random() < 0.1)),
                    rnd.choice(("cause", "nothing", "fix", "fix", "merged", "merged", "closed", "skipped", "manual")), rnd.choice("xy"))
            for _ in range(rnd.choice((1, 2))):
                self.spawn(lambda: self.outcome(*args))
        elif cids:
            cid, other = rnd.choice(cids), rnd.choice(cids)
            act = rnd.choice((cases.take, cases.done, cases.restart, cases.restart, cases.join, cases.join))
            self.spawn(lambda: act(cid, other if act is cases.join else "operator"))

    def run(self):
        for _ in range(60):
            self.clock += self.rnd.choice((0, 0, 1, 5, 60, 400, 2000))
            self.something()
            for due in [x for x in self.late if x[0] <= self.clock]:
                self.late.remove(due)
                self.spawn(due[1])
            for _ in range(self.rnd.randrange(25)):
                self.step()
        for _, event in self.late:
            self.spawn(event)
        while self.threads:
            self.step()
        self.calm = True
        self.clock += 200
        for _ in range(30):  # every message goes out, every joined case catches up
            self.desk()
            self.clock += 61
        self.check()
        for _ in range(12):  # nobody does anything any more: the deadlines end everything
            self.clock += 20 * HOUR
            for _ in range(8):
                self.sweep()
                self.desk()
                self.clock += 61
        self.check()
        left = [c["state"] for c in self.db.all("CASE") if c["state"] in cases.OPEN]
        self.wrong += [f"open for ever: {left}"] if left else []
        return self.wrong

    def check(self):
        wrong, every, jobs = self.wrong, self.db.all("CASE"), self.db.jobs()
        wrong += [f"a job is stuck: {j['sk']} {j['attempts']}" for j in jobs]
        for case in every:
            cid, seen = case["sk"], cases.shown(case)
            if case["state"] in cases.OPEN and not any(cases.overdue(case, self.clock + d) for d in (0, DAY + 1, 8 * DAY)):
                wrong.append(f"no job and no deadline: {case['state']}")
            for pk, people_see in cases.POINTERS.items():
                if ((pk, cid) in self.db.items) != (seen == people_see):
                    wrong.append(f"wrong pointer {pk}: {seen}")
            if case["state"] == "JOINED":
                parent = cases.root(case)
                shows, ought = [case["outcome"], case["autoMerge"]], [parent["state"], parent["autoMerge"]]
                if parent["reasonText"]:
                    shows, ought = [*shows, case["reasonText"]], [*ought, parent["reasonText"]]
                if not any(key.startswith(f"{case['attempt']}:findings-") for key in case.get("said") or ()):  # else it has its own
                    shows, ought = [*shows, case["found"]], [*ought, parent["found"]]
                if shows != ought or cid not in parent["followers"]:
                    wrong.append(f"a joined case shows {shows}, its parent {ought}")
        refs = Counter((i["caseId"], i["attempt"]) for i in self.db.all("INCIDENT"))
        wrong += [f"two tasks for {ref}" for ref, n in refs.items() if n > 1]
        wrong += [f"{c['taskId']} is not of this attempt" for c in every if c["taskId"] and c["taskId"] != f"task-{cases.ref_of(c)}"]
        young = Counter(c["alarm"]["arn"] for c in every if c.get("alarm") and c["state"] in ("NEW", "INVESTIGATING"))
        wrong += [f"two investigations of {arn}" for arn, n in young.items() if n > 1]
        for (pk, sk), row in self.db.items.items():
            if pk == "COUNT" and sk.endswith("investigations") and (row.get("n", 0) > self.LIMIT or row.get("tickets", 0) > self.LIMIT // 2):
                wrong.append(f"over the limit: {row}")


@pytest.mark.parametrize("block", range(4))
def test_random_stories_never_lose_a_person(monkeypatch, block):
    """CASES_STORIES=5000 runs more of them than the few seconds of every build."""
    monkeypatch.setattr(cases, "_pause_between", lambda turn: None)
    monkeypatch.setenv("SERVICENOW_MODE", ("notes", "read")[block % 2])
    count = int(os.environ.get("CASES_STORIES", "120")) // 4
    try:
        found = {seed: wrong for seed in range(block * 1_000_000, block * 1_000_000 + count) if (wrong := World(seed, monkeypatch).run())}
    finally:
        cases.use(None)
    assert not found, f"{len(found)} of {count}: " + "\n".join(f"{seed}: {wrong[0]}" for seed, wrong in list(found.items())[:8])


# --- what people read, story by story -------------------------------------------------------------------

STEPS = ["Open the pull request and check that the change makes sense.", "Press Merge on GitHub. Your pipeline puts it live."]


def merged_with_steps():
    """A case whose fix a person checked and merged, as fixer.opened stores it."""
    cid = opened("INVESTIGATING")
    cases.move(cid, ("INVESTIGATING",), "PR_OPEN", {"todo": STEPS}, notify.note("pr", notify.PR_READY, "A fix is ready.", todo=STEPS), now=NOW)
    cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW}, now=NOW)
    return cid


@pytest.mark.parametrize("end", ["fires", "a storm alarm stays on", "fixed"])
def test_nobody_is_asked_to_merge_a_fix_that_is_merged(db, monkeypatch, end):  # noqa: F811
    cid = merged_with_steps()
    assert cases.get(cid)["todo"] == []
    joined_ticket(monkeypatch, cid)
    if end == "a storm alarm stays on":
        cases.join(opened(arn=ARN + "-1"), cid, "storm", now=NOW)
    if end == "fires":
        cases.open_alarm(alarm(NOW + 960), 60, now=NOW + 960)
    else:
        cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 3 * HOUR)
    cases.follow(cid, now=NOW + 3 * HOUR)
    later = [j["note"] for j in says(db) if j["key"] != "pr"]
    assert later and not any("Press Merge" in step for n in later for step in n["todo"])
    if end != "fixed":
        assert "pipeline finished" in cases.get(cid)["todo"][0] and state(cid) == "HANDED_OVER"
    else:
        assert state(cid) == "FIXED" and cases.get(cid)["todo"] == []


def test_steps_given_with_a_fixed_case_stay_and_those_of_a_settled_one_are_not_repeated(db, monkeypatch):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.move(cid, ("INVESTIGATING",), "FIXED", {"todo": ["Clean up."]}, reason="disk-grown", now=NOW)
    assert cases.get(cid)["todo"] == ["Clean up."]
    other = opened(arn=ARN + "-np")
    cases.unplaced(other, "no-project", todo=["Add the tag."], now=NOW)
    child = joined_ticket(monkeypatch, other)
    cases.alarm_ok(ARN + "-np", stamp(NOW + 60), now=NOW + 60)
    cases.follow(other, now=NOW + 60)
    assert [j["note"]["todo"] for j in says(db) if j["caseId"] == child and "SETTLED" in j["key"]] == [[]]


def test_a_fix_that_was_only_slow_is_not_called_useless_when_the_alarm_is_ok(db):  # noqa: F811
    cid = merged_with_steps()
    cases.hand_over(cid, "fix-did-not-help", now=NOW + 2 * HOUR)
    assert cases.alarm_ok(ARN, stamp(NOW + 2 * HOUR + 60), now=NOW + 2 * HOUR + 60) == "told"
    told = says(db, "alarm-ok")[0]["note"]
    assert "cause" not in told["headline"] + told["waiting"] and "press Done" in told["waiting"]


def test_a_storm_is_told_once_and_every_later_message_shows_its_size(db):  # noqa: F811
    db.items[("REPO", "orders")] = {"pk": "REPO", "sk": "orders", "slackChannel": "C1"}
    first = opened("INVESTIGATING")
    cases.update(first, {"repo": "orders"}, now=NOW)
    others = [opened(arn=f"{ARN}-{i}") for i in range(3)]
    assert all(cases.join(i, first, "storm", now=NOW) for i in others)
    told, = says(db)
    assert (told["caseId"], told["key"], told["target"], told["note"]["kind"]) == (first, "storm", "slack", notify.UPDATE)
    assert told["note"]["headline"] == "More alarms of orders went off: symptom-orders-disk-0. They are handled together."
    assert "Alarm symptom-orders-disk and 3 more | went off" in notify.about(cases.get(first))


@pytest.mark.parametrize("code", ["could-not-start", "daily-limit", "paused"])
def test_a_storm_does_not_follow_a_case_that_nobody_investigates(db, code):  # noqa: F811
    ids = [opened(arn=f"{ARN}-{i}", at=NOW + i) for i in range(4)]
    assert [cases.storm_parent(cases.get(i), "orders", now=NOW + 5) for i in ids[:2]] == ["", ""]
    cases.hand_over(ids[0], code, now=NOW + 5)
    assert cases.storm_parent(cases.get(ids[2]), "orders", now=NOW + 6) == ids[1]  # that one is looked at
    assert not cases.join(ids[2], ids[0], "storm", now=NOW + 6) and state(ids[2]) == "NEW"  # handed over in between
    cases.hand_over(ids[1], code, now=NOW + 6)
    assert cases.storm_parent(cases.get(ids[2]), "orders", now=NOW + 7) == ""
    assert cases.storm_parent(cases.get(ids[3]), "orders", now=NOW + 7) == ""


def test_a_storm_whose_start_fails_names_every_alarm_that_joined(db):  # noqa: F811
    first, _ = storm("NEW", 14)
    cases.hand_over(first, "could-not-start", detail="AWS refused it.", now=NOW + 1800)
    why = says(db, "hand-over")[0]["note"]["why"]
    assert sum(f"disk-{n}" in re.findall(r"disk-\d+", why) for n in range(1, 14)) == cases.NAMED
    assert "AWS refused it. Also waiting: " in why and why.endswith(" and 3 more.")
    cases.restart(first, "operator", now=NOW + 1900)
    cases.move(first, ("NEW",), "INVESTIGATING", {"taskId": "t"}, now=NOW + 1900)
    cases.hand_over(first, "no-findings", now=NOW + 2000)
    assert "Also waiting" not in cases.get(first)["reasonText"]  # these were looked at


def test_an_alarm_that_comes_back_after_nothing_urgent_is_told_also_when_nobody_took_it(db):  # noqa: F811
    cid = opened("HANDED_OVER", found="A slow query.", todo=["Stop the report."])
    assert cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60)[1] == "repeat" and keys(db, cid) == ["hand-over"]  # it was on all the time
    assert cases.alarm_ok(ARN, stamp(NOW + 2400), now=NOW + 2400) == "told"
    assert cases.open_alarm(alarm(NOW + 2700), 60, now=NOW + 2700)[1] == "repeat"
    told = says(db, "again-3")[0]["note"]
    assert (told["kind"], told["found"], told["todo"]) == (notify.NEEDS_YOU, "A slow query.", ["Stop the report."])
    cases.sent(claimed(db, "alarm-ok", "slack-default", NOW + 2700), now=NOW + 2700)
    assert cases.alarm_ok(ARN, stamp(NOW + 2800), now=NOW + 2800) == "told" and says(db, "alarm-ok")
    cases.sent(claimed(db, "alarm-ok", "slack-default", NOW + 2800), now=NOW + 2800)
    cases.open_alarm(alarm(NOW + 2900), 60, now=NOW + 2900)
    assert "keeps going off" in says(db, "again-4")[0]["note"]["headline"]  # the last word is not "back to normal"
    for i in range(3):  # and after that nothing more in this window
        assert cases.alarm_ok(ARN, stamp(NOW + 3000 + 200 * i), now=NOW + 3000 + 200 * i) != "told"
        cases.open_alarm(alarm(NOW + 3100 + 200 * i), 60, now=NOW + 3100 + 200 * i)
    assert not says(db, "alarm-ok") and not [k for k in keys(db, cid) if k in ("again-5", "again-6", "again-7")]


def test_the_case_of_a_fix_that_did_not_help_goes_on_in_the_new_one(db):  # noqa: F811
    old = opened("MERGED")
    cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60)
    new, how = cases.open_alarm(alarm(NOW + 600), 60, now=NOW + 600)
    assert how == "new" and state(old) == "JOINED" and cases.root(cases.get(old))["sk"] == new["sk"]
    assert cases.overdue(cases.get(old), NOW + 2 * HOUR) == "" and len(says(db)) == 1
    assert " more" not in notify.about(cases.get(new["sk"]))  # it is the same alarm
    cases.move(new["sk"], ("NEW",), "MERGED", {"mergedAt": NOW + 700}, now=NOW + 700)
    assert cases.alarm_ok(ARN, stamp(NOW + 800), now=NOW + 800) == "fixed" and cases.follow(new["sk"], now=NOW + 800) == 1
    assert cases.shown(cases.get(old)) == "Fixed"


def test_a_fix_that_did_not_help_stays_with_the_person_who_has_it(db):  # noqa: F811
    cid = opened("MERGED")
    cases.open_alarm(alarm(NOW + 60), 60, now=NOW + 60)
    assert cases.take(cid, "operator", now=NOW + 120) == "taken"
    starts = len(db.jobs("start"))
    case, how = cases.open_alarm(alarm(NOW + 600), 60, now=NOW + 600)
    assert (how, case["sk"], case["takenBy"]) == ("repeat", cid, "operator")
    assert len(db.all("CASE")) == 1 and len(db.jobs("start")) == starts
    assert cases.open_alarm(alarm(NOW + 26 * HOUR), 60, now=NOW + 26 * HOUR)[1] == "new"  # a day later nobody counts on that


@pytest.mark.parametrize("why", ["tag gone", "tag still there", "project chosen", "skipped by AWS"])
def test_an_alarm_that_is_not_ignored_any_more_is_looked_at_at_once(db, why):  # noqa: F811
    cid, more = opened(), {}
    if why == "project chosen":
        cases.unplaced(cid, "no-project", now=NOW)
        cases.decide(ARN, "operator", ignore=True, now=NOW + 60)
        cases.decide(ARN, "operator", repo="shop", now=NOW + 120)
    else:
        cases.move(cid, ("NEW",), "IGNORED", reason="triage-skipped" if why == "skipped by AWS" else "tag-ignore", now=NOW)
    assert state(cid) == "IGNORED"
    if why == "tag still there":
        more = {"tags": {"devops-agent-ignore": "true"}}
    cases.alarm_ok(ARN, stamp(NOW + 300), now=NOW + 300)
    case, how = cases.open_alarm(alarm(NOW + 1500, **more), 60, now=NOW + 1500)
    if why in ("tag gone", "project chosen"):
        assert how == "new" and any(j["caseId"] == case["sk"] for j in db.jobs("start"))
    else:
        assert how == "repeat" and case["sk"] == cid


@pytest.mark.parametrize("followed", ["alarm", "ticket"])
def test_the_message_names_the_joined_alarm_that_went_off_again(db, followed):  # noqa: F811
    first = opened("INVESTIGATING", ARN + "-a") if followed == "alarm" else cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    assert cases.join(opened(arn=ARN + "-b"), first, now=NOW)
    cases.hand_over(first, "no-code-fix", found="A slow query.", now=NOW)
    if followed == "ticket":
        cases.say(first, note("alarm-ok", notify.UPDATE), now=NOW + 60)
    for name in "ba":
        cases.alarm_ok(f"{ARN}-{name}", stamp(NOW + 60), now=NOW + 60)
    cases.open_alarm(alarm(NOW + 600, ARN + "-b"), 60, now=NOW + 600)
    (told,) = [j["note"] for j in says(db) if j["key"].startswith("again-")]
    assert told["headline"] == "The alarm symptom-orders-disk-b went off again."
    cases.say(first, note("alarm-ok", notify.UPDATE), now=NOW + 700)
    cases.open_alarm(alarm(NOW + 800, ARN + "-b"), 60, now=NOW + 800)
    assert [j["note"]["headline"] for j in says(db) if j["key"].startswith("again-")][-1] == "The alarm symptom-orders-disk-b keeps going off and back to normal."


def test_the_message_during_a_pause_names_the_joined_alarm(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cases, "paused", lambda: True)
    first = opened("INVESTIGATING", ARN + "-a")
    assert cases.join(opened(arn=ARN + "-b"), first, now=NOW)
    cases.hand_over(first, "paused", now=NOW)
    for name in "ba":
        cases.alarm_ok(f"{ARN}-{name}", stamp(NOW + 60), now=NOW + 60)
    assert state(first) == "SETTLED"
    cases.open_alarm(alarm(NOW + 600, ARN + "-b"), 60, now=NOW + 600)
    (told,) = [j["note"] for j in says(db) if j["key"].startswith("again-")]
    assert told["headline"] == "The alarm symptom-orders-disk-b went off again. The agent is still paused."


def test_a_storm_case_whose_fix_did_not_help_stays_when_one_of_its_other_alarms_goes_off(db):  # noqa: F811
    first, (other,) = storm("MERGED", 2)
    cases.open_alarm(alarm(NOW + 60, ARN + "-0"), 60, now=NOW + 60)
    assert cases.open_alarm(alarm(NOW + 600, ARN + "-1"), 60, now=NOW + 600)[1] == "new"
    assert state(first) == "HANDED_OVER" and state(other) == "JOINED"


@pytest.mark.parametrize("auto,fix", [(False, "Waiting for you. A fix is ready as a pull request."),
                                      (True, "Working on it. A fix is ready. It is merged when your checks pass.")])
def test_the_story_says_when_the_fix_was_made_and_merged(db, monkeypatch, auto, fix):  # noqa: F811
    cid = opened("INVESTIGATING")
    child = joined_ticket(monkeypatch, cid)
    cases.move(cid, ("INVESTIGATING",), "PR_OPEN", {"autoMerge": auto}, now=NOW)
    cases.follow(cid, now=NOW)
    cases.move(cid, ("PR_OPEN",), "MERGED", {"mergedAt": NOW}, now=NOW)
    cases.follow(cid, now=NOW)
    ends = [fix, "Working on it. The fix was merged."]
    assert [line["text"] for line in cases.get(cid)["timeline"] if "Joined" not in line["text"]] == [
        "The alarm went off.", "Working on it. The agent started to look at it.", *ends]
    assert [line["text"] for line in cases.get(child)["timeline"][-2:]] == ends and cases.get(cid)["reasonText"] == ""


@pytest.mark.parametrize("source", ["alarm", "ticket"])
def test_a_place_is_given_back_once_and_to_the_day_it_was_taken_from(db, source):  # noqa: F811
    cid = opened() if source == "alarm" else cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    used = lambda: {k: v for k, v in db.get("COUNT", "2026-12-11#investigations").items() if k in ("n", "tickets")}  # noqa: E731
    none = {"n": 0} if source == "alarm" else {"n": 0, "tickets": 0}
    assert not cases.unreserve(cid, 1, now=NOW)
    assert cases.reserve(cid, 20, now=NOW) and not cases.unreserve(cid, 2, now=NOW)
    assert [cases.unreserve(cid, 1, now=NOW + DAY) for _ in range(2)] == [True, False] and used() == none
    assert db.get("COUNT", "2026-12-12#investigations") is None
    assert cases.reserve(cid, 20, now=NOW) and used()["n"] == 1
    cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "t"}, now=NOW)
    assert not cases.unreserve(cid, 1, now=NOW) and used()["n"] == 1


# --- messages ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("secret", [
    "AKIAIOSFODNN7EXAMPLE", "aws_secret_access_key = wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY", "ghp_" + "a1" * 18, "github_pat_" + "b2" * 20,
    "xoxb-1234567890-abcdef", "Authorization: Bearer abc.def-ghi123456", "eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0", "postgres://app:s3cret@db:5432/x",
    "DB_PASSWORD=s3cret!", '"password": "two words"', "AccountKey=abcd1234==", "https://a.example/hook?sp=1&sig=AbCd%2F",
    "-----BEGIN RSA PRIVATE KEY-----\nMIIE\nabc\n-----END RSA PRIVATE KEY-----", "-----BEGIN PRIVATE KEY-----\ncut off"])
def test_secrets_are_removed(secret):
    value = re.split(r"[=:]\s*\"?|\s", secret, maxsplit=1)[-1]
    out = notify.redact(f"before {secret} after")
    assert notify.REMOVED in out and value not in out and out.startswith("before ") and notify.redact(out) == out


def test_ordinary_text_is_left_alone():
    text = ("The disk vol-0123456789abcdef0 at commit 3bae2c8f0d1e2a3b4c5d6e7f8091a2b3c4d5e6f7 is 95 % full. Set size = 40 in "
            "terraform/disk.tf (https://github.com/acme-ab/orders). Tokens expire. No password is needed.")
    assert notify.redact(text) == text


def test_a_note_is_plain_short_and_has_a_good_key():
    made = notify.note("k-1", notify.NEEDS_YOU, "x" * 999, found="password: abc", todo=["", "a"] * 20)
    assert len(made["headline"]) == 300 and "abc" not in made["found"] and made["todo"] == ["a"] * 10
    assert json.loads(json.dumps(made)) == made
    for key, kind in (("a#b", notify.FIXED), ("", notify.FIXED), ("ok", "loud")):
        with pytest.raises(ValueError):
            notify.note(key, kind, "x")
    assert notify.note("k", notify.FIXED, "x", todo="one step")["todo"] == ["one step"]


def test_links_come_in_order_and_only_from_us():
    case = {"ticket": {"number": "INC1"}, "links": {"alarm": "https://a", "pr": "http://plain", "ticket": "https://t", "repo": "",
                                                     "investigation": "https://i", "evil": "https://e"}}
    assert notify.links_of(case) == [("Investigation", "https://i"), ("ServiceNow INC1", "https://t"), ("Alarm", "https://a")]
    assert notify.links_of({}) == []


def test_every_configured_channel_gets_its_own_message(db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    settings = db.items[("SETTING", "notify")]
    db.items[("REPO", "orders")] = {"pk": "REPO", "sk": "orders", "slackChannel": "C1", "teamsLabel": "Orders"}
    ask, tell = note(kind=notify.NEEDS_YOU), note()
    assert notify.targets({"repo": "orders"}, ask) == ["slack", "teams", "email"]
    assert notify.targets({"repo": "orders"}, tell) == ["slack", "teams"]
    assert notify.targets({"repo": "other"}, tell) == notify.targets({}, tell) == ["slack-default"]
    settings["alwaysEmail"] = False
    assert notify.targets({"repo": "orders"}, ask) == ["slack", "teams"]
    settings["slackChannel"] = ""
    assert notify.targets({}, tell) == ["email"]  # better than nobody
    monkeypatch.setenv("SERVICENOW_MODE", "notes")
    assert notify.targets({"ticket": {"number": "1"}}, tell) == ["email", "servicenow"]
    monkeypatch.setenv("ALERT_EMAILS_SET", "false")
    assert notify.targets({"ticket": {"number": "1"}}, tell) == ["nobody", "servicenow"]
    monkeypatch.setenv("SERVICENOW_MODE", "read")
    assert notify.targets({"ticket": {"number": "1"}}, tell) == ["nobody"]


# --- outbound ----------------------------------------------------------------------------------------------------------

class Connection:
    """http.client.HTTPSConnection, without a network."""
    answer = (302, {"Location": "https://evil.example", "Retry-After": "5"}, b"hello")
    fail = ""
    asked = []

    def __init__(self, host, port, timeout):
        self.where = (host, port, timeout)

    def connect(self):
        if self.fail == "connect":
            raise OSError("https://secret.example/hook refused")

    def request(self, method, path, body=None, headers=None):
        self.asked.append((*self.where, method, path, body, headers))
        if self.fail == "answer":
            raise TimeoutError("https://secret.example/hook")

    def getresponse(self):
        response = io.BytesIO(self.answer[2])
        response.status, response.getheaders = self.answer[0], lambda: list(self.answer[1].items())
        return response

    def close(self):
        pass


def test_outbound_follows_no_redirect_and_names_no_address(monkeypatch, caplog):
    monkeypatch.setattr(outbound.http.client, "HTTPSConnection", Connection)
    reply = outbound.request("POST", "https://secret.example/hook?sig=1", {"A": "b"}, b"x")
    assert (reply.status, reply.headers["retry-after"], reply.body) == (302, "5", b"hello") and len(Connection.asked) == 1
    assert Connection.asked[0] == ("secret.example", 443, 10, "POST", "/hook?sig=1", b"x", {"A": "b"})
    for fail, maybe in (("connect", False), ("answer", True)):
        monkeypatch.setattr(Connection, "fail", fail)
        with pytest.raises(outbound.Unreachable) as err:
            outbound.request("GET", "https://secret.example/hook")
        assert err.value.maybe_sent is maybe and "secret" not in str(err.value) + caplog.text and err.value.__suppress_context__
    for bad in ("http://secret.example", "https://user:pw@secret.example", "https://", "https://[x", "https://h:port/"):
        with pytest.raises(ValueError) as err:
            outbound.request("GET", bad)
        assert "secret" not in str(err.value)


# an alarm nobody could look into goes off again

@pytest.mark.parametrize("code", ["no-project", "no-agent"])
def test_an_alarm_that_had_no_project_or_agent_is_looked_at_again(db, code):  # noqa: F811
    cid = opened()
    cases.unplaced(cid, code, now=NOW)
    cases.decide(ARN, "a person", repo="orders", now=NOW + 60)
    assert cases.alarm_ok(ARN, stamp(NOW + 120), now=NOW + 120) == "settled"
    case, answer = cases.open_alarm(alarm(NOW + 600), 60, now=NOW + 600)
    assert answer == "new" and case["sk"] != cid and db.jobs("start")


def test_an_alarm_that_was_muted_and_fine_again_is_looked_at_when_it_really_goes_off(db):  # noqa: F811
    first, _ = cases.open_alarm(alarm(holdUntil=NOW + 600), 60, now=NOW)
    cases.move(first["sk"], ("NEW",), "SETTLED", reason="alarm-ok", now=NOW + 600)
    assert cases.open_alarm(alarm(NOW + 900), 60, now=NOW + 900)[1] == "new"


def test_a_muted_alarm_waits_also_when_it_had_a_case(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.hand_over(cid, "no-findings", now=NOW)
    cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60)
    count = len(says(db))
    case, answer = cases.open_alarm(alarm(NOW + 600, holdUntil=NOW + 8 * HOUR), 60, now=NOW + 600)
    assert answer == "new" and case["holdUntil"] == NOW + 8 * HOUR and len(says(db)) == count


@pytest.mark.parametrize("then", ["back to normal", "still on", "taken"])
def test_a_muted_alarm_calls_nobody_when_its_case_waits_for_a_person(db, then):  # noqa: F811
    cid = opened("HANDED_OVER", found="A slow query.")
    if then != "still on":
        assert cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60) == "told"
    if then == "taken":
        cases.take(cid, "operator", now=NOW + 90)
    count = len(says(db))
    case, answer = cases.open_alarm(alarm(NOW + 1500, holdUntil=NOW + 8 * HOUR), 60, now=NOW + 1500)
    assert state(cid) == "HANDED_OVER" and cases.get(cid)["found"] == "A slow query."
    if then == "back to normal":
        assert answer == "new" and len(says(db)) == count
        assert [j["dueAt"] for j in db.jobs("start") if j["caseId"] == case["sk"]] == [NOW + 8 * HOUR]
    else:
        assert answer == "repeat" and case["sk"] == cid


def test_a_muted_firing_after_a_merge_does_not_call_the_fix_useless(db):  # noqa: F811
    cid = merged_with_steps()
    assert cases.open_alarm(alarm(NOW + 600, holdUntil=NOW + 8 * HOUR), 60, now=NOW + 600)[1] == "repeat"
    assert state(cid) == "MERGED" and not cases.get(cid)["okAt"]


def test_the_alarms_that_also_wait_are_counted_when_their_names_do_not_fit(db):  # noqa: F811
    first = opened()
    names = [f"symptom-{i}-" + "x" * 65 for i in range(12)]
    for name in names:
        case, _ = cases.open_alarm({**alarm(arn=f"{ARN}-{name}"), "name": name}, 60, now=NOW)
        assert cases.join(case["sk"], first, "storm", now=NOW)
    cases.hand_over(first, "could-not-start", now=NOW)
    why = says(db, "hand-over")[0]["note"]["why"]
    shown = sum(name in why for name in names)
    assert 1 < shown < 10 and why.endswith(f"and {12 - shown} more.")


@pytest.mark.parametrize("letter", ["x", "\u969c", "\u00e5"])
def test_an_alarm_with_very_long_texts_keeps_what_the_task_needs(db, letter):  # noqa: F811
    parts = [{"arn": f"{ARN}-{i}", "name": letter * 200} for i in range(100)]
    big = alarm(description=letter * 1024, reason=letter * 1023, reason_data=letter * 4000, alarmRule=letter * 9000, triggeringAlarms=parts,
                metrics=[{"id": letter * 250}] * 100)
    kept = cases.get(cases.open_alarm(big, 60, now=NOW)[0]["sk"])["alarm"]
    assert isinstance(kept["metrics"], list) and isinstance(kept["triggeringAlarms"], list)
    assert len(json.dumps(kept, ensure_ascii=False, default=str).encode()) < 40_000
    assert kept["triggeringAlarms"] or letter == "\u969c"


def test_an_alarm_that_another_one_suppresses_does_not_get_a_case_per_flap(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.hand_over(cid, "no-findings", now=NOW)
    for i in range(1, 4):
        at = NOW + 600 * i
        cases.alarm_ok(ARN, stamp(at), now=at)
        case, _ = cases.open_alarm(alarm(at + 60, holdUntil=at + 60 + 300), 60, now=at + 60)
        assert case["sk"] == cid


def test_after_a_new_hand_over_the_last_word_is_not_back_to_normal(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    cases.update(cid, {"flapping": True, "againAt": NOW})
    assert cases.alarm_ok(ARN, stamp(NOW + 30), now=NOW + 30) and cases.done(cid, "a person", now=NOW + 60)
    cases.open_alarm(alarm(NOW + 120), 60, now=NOW + 120)
    assert state(cid) == "HANDED_OVER" and not cases.get(cid)["flapping"]


@pytest.mark.parametrize("hold,due", [(0, 0), (NOW + HOUR, 0), (NOW + 2 * HOUR, 2 * HOUR)])
def test_a_mute_that_ends_early_no_longer_keeps_the_alarm_waiting(db, hold, due):  # noqa: F811
    first, _ = cases.open_alarm(alarm(holdUntil=NOW + 8 * HOUR), 60, now=NOW)
    cases.alarm_ok(ARN, stamp(NOW + 1800), now=NOW + 1800)
    at = NOW + 5400
    assert cases.open_alarm(alarm(at, holdUntil=hold), 60, now=at)[1] == "repeat"
    case = cases.get(first["sk"])
    (job,) = [j for j in db.all("JOB") if j["kind"] == "start"]
    assert job["dueAt"] == case["holdUntil"] == max(at, NOW + due) and not case["okAt"]
    assert not cases.overdue(case, now=at)


def test_a_later_mute_does_not_make_the_alarm_wait_longer(db):  # noqa: F811
    first, _ = cases.open_alarm(alarm(holdUntil=NOW + HOUR), 60, now=NOW)
    cases.open_alarm(alarm(NOW + 600, holdUntil=NOW + 8 * HOUR), 60, now=NOW + 600)
    assert cases.get(first["sk"])["holdUntil"] == NOW + HOUR


def test_the_parts_that_went_off_during_a_mute_are_kept_when_it_ends_early(db):  # noqa: F811
    part = lambda n: {"contributor": {"id": n, "attributes": {"TableName": n}}}  # noqa: E731
    first, _ = cases.open_alarm(alarm(holdUntil=NOW + 8 * HOUR, **part("orders")), 60, now=NOW)
    cases.open_alarm(alarm(NOW + 600, **part("late")), 60, now=NOW + 600)
    assert [c["id"] for c in cases.get(first["sk"])["alarm"]["contributors"]] == ["orders", "late"]


# --- what people read after a pause, a limit or Investigate again ------------------------------------------------

@pytest.mark.parametrize("found,ends", [("", "SETTLED"), ("The disk is full of logs.", "HANDED_OVER")])
def test_a_pause_leaves_a_case_open_only_when_something_was_found(db, found, ends):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.hand_over(cid, "paused", found=found, now=NOW)
    cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60)
    assert state(cid) == ends


@pytest.mark.parametrize("still", [True, False])
def test_an_alarm_that_comes_back_after_the_pause_is_investigated(db, still):  # noqa: F811
    cases.set_pause(True, "op", now=NOW)
    cid = opened()
    cases.hand_over(cid, "paused", now=NOW)
    cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60)
    cases.set_pause(still, "op", now=NOW + 90)
    assert cases.open_alarm(alarm(NOW + 120), 60, now=NOW + 120)[1] == ("repeat" if still else "new")


def test_an_alarm_that_goes_on_and_off_during_a_pause_is_investigated_after_it(db):  # noqa: F811
    cases.set_pause(True, "op", now=NOW)
    cid = opened()
    cases.hand_over(cid, "paused", now=NOW)
    for at in (60, 180, 300):  # OK, and on again a minute later
        cases.alarm_ok(ARN, stamp(NOW + at), now=NOW + at)
        assert state(cid) == "SETTLED"
        cases.open_alarm(alarm(NOW + at + 60), 60, now=NOW + at + 60)
        assert state(cid) == "HANDED_OVER" and cases.get(cid)["reason"] == "paused"
    kinds = [j["note"]["kind"] for j in says(db)]
    assert kinds.count(notify.NEEDS_YOU) == 1 and kinds.count(notify.UPDATE) == 1  # asked once, and told once that it came back
    cases.alarm_ok(ARN, stamp(NOW + 420), now=NOW + 420)
    assert state(cid) == "SETTLED"
    cases.set_pause(False, "op", now=NOW + 430)
    new, how = cases.open_alarm(alarm(NOW + 440), 60, now=NOW + 440)
    assert how == "new" and new["sk"] != cid and new["state"] == "NEW"


@pytest.mark.parametrize("end", ["IGNORED", "SETTLED"])
def test_every_end_without_new_findings_shows_the_earlier_ones(db, end):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.hand_over(cid, "needs-human", found="The queue is full.", now=NOW)
    cases.restart(cid, "op", now=NOW + 1)
    cases.move(cid, ("NEW",), end, reason="operator-ignore" if end == "IGNORED" else "ticket-closed", now=NOW + 2)
    case = cases.get(cid)
    assert case["found"] == "The queue is full." and case["reasonText"].endswith(cases.EARLIER) and "lastLook" not in case


def test_an_old_case_with_steps_of_the_disk_fix_stays_open(db):  # noqa: F811
    cid = opened()
    cases.update(cid, {"disk": {"result": "not-grown", "text": "", "size": 0, "at": NOW, "todo": ["Finish on the server."]}}, now=NOW)
    cases.hand_over(cid, "daily-limit", now=NOW)
    at = NOW + 25 * HOUR
    assert cases.open_alarm(alarm(at), 60, now=at)[1] == "new"
    assert state(cid) == "HANDED_OVER" and cases.get(cid)["disk"]["todo"] == ["Finish on the server."]


@pytest.mark.parametrize("code", ["daily-limit", "paused", "could-not-start", "investigation-failed"])
def test_investigate_again_that_finds_nothing_keeps_what_was_found_before(db, code):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.hand_over(cid, "needs-human", found="The queue is full.", did="Nothing.", now=NOW)
    cases.update(cid, {"links": {"investigation": "https://example.com/i"}}, now=NOW)
    for turn in (1, 2):  # also when it is pressed twice
        assert cases.restart(cid, "op", now=NOW + turn) == "restarted" and cases.get(cid)["found"] == ""
        if code == "investigation-failed":
            cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "task-2"}, now=NOW + turn)
        cases.hand_over(cid, code, now=NOW + turn)
        case = cases.get(cid)
        assert case["found"] == "The queue is full." and case["did"] == "Nothing." and case["reasonText"].count(cases.EARLIER) == 1
        assert case["links"]["investigation"] == "https://example.com/i"
    cases.alarm_ok(ARN, stamp(NOW + 60), now=NOW + 60)
    assert state(cid) == "HANDED_OVER"  # those findings still need a person


def test_new_findings_replace_the_earlier_ones(db):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.hand_over(cid, "needs-human", found="Old.", now=NOW)
    cases.restart(cid, "op", now=NOW + 1)
    cases.move(cid, ("NEW",), "INVESTIGATING", {"taskId": "task-2"}, now=NOW + 1)
    cases.hand_over(cid, "needs-human", found="New.", now=NOW + 2)
    assert cases.get(cid)["found"] == "New." and cases.EARLIER not in cases.get(cid)["reasonText"] and "lastLook" not in cases.get(cid)


@pytest.mark.parametrize("kept", ["found", "taken", "investigated", ""])
def test_an_old_case_nobody_looked_into_goes_on_in_the_new_one(db, kept):  # noqa: F811
    cid = opened("INVESTIGATING" if kept == "investigated" else "NEW")
    cases.hand_over(cid, "daily-limit", found="The cause." if kept == "found" else "", now=NOW)
    if kept == "taken":
        cases.take(cid, "op", now=NOW)
    at = NOW + 25 * HOUR
    new, how = cases.open_alarm(alarm(at), 60, now=at)
    assert how == "new" and state(cid) == ("HANDED_OVER" if kept else "SETTLED")
    if not kept:
        cases.hand_over(new["sk"], "daily-limit", now=at)
        assert cases.count_waiting() == 1


def test_a_ticket_joined_to_an_old_case_goes_on_with_the_new_one(db):  # noqa: F811
    cid = opened()
    child = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
    assert cases.join(child, cid, now=NOW)
    cases.hand_over(cid, "daily-limit", now=NOW)
    new, _ = cases.open_alarm(alarm(NOW + 25 * HOUR), 60, now=NOW + 25 * HOUR)
    assert state(cid) == "JOINED" and cases.root(cases.get(child))["sk"] == new["sk"]


def test_failed_runs_and_a_full_day_send_the_warning_too(db):  # noqa: F811
    assert [cases.count_run(4, now=NOW) for _ in range(3)] == [True] * 3 and not says(db, "limit-80")
    assert cases.count_run(4, now=NOW) and len(says(db, "limit-80")) == 1
    assert not cases.count_run(4, now=NOW) and len(says(db, "limit-80")) == 1
    db.items[("COUNT", "2026-12-12#investigations")] = {"pk": "COUNT", "sk": "2026-12-12#investigations", "n": 4}
    assert not cases.reserve(opened(at=NOW + DAY), 4, now=NOW + DAY) and len(says(db, "limit-80")) == 2


def test_a_run_that_did_not_start_gives_its_place_back(db):  # noqa: F811
    assert cases.count_run(2, now=NOW) and cases.count_run(2, now=NOW)
    cases.uncount_run(NOW)
    assert cases.investigations_today(NOW) == 1 and cases.count_run(2, now=NOW)


def test_a_warning_that_cannot_be_stored_does_not_count_a_run_twice(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cases, "tell", lambda *a, **k: 1 / 0)
    assert cases.count_run(1, now=NOW)


def test_a_failing_default_channel_goes_to_the_alert_email_once(db, monkeypatch):  # noqa: F811
    cid = opened("INVESTIGATING")
    cases.say(cid, note("news", notify.UPDATE), now=NOW)
    job = claimed(db, "news", "slack-default")
    assert not cases.fall_back(job, now=NOW)  # no alert e-mail is set up
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    cases.say(cid, note("more", notify.UPDATE), now=NOW)
    job = claimed(db, "more", "slack-default")
    assert cases.fall_back(job, now=NOW) and not cases.fall_back(job, now=NOW)
    assert [j["target"] for j in says(db, "more")] == ["email", "slack-default"]
    cases.hand_over(cid, "needs-human", now=NOW)  # goes to the e-mail anyway
    assert not cases.fall_back(claimed(db, "hand-over", "slack-default"), now=NOW)
    cases.tell("limit-x", note("limit-80", notify.UPDATE), now=NOW)
    job = claimed(db, "limit-80", "slack-default")  # about no case
    assert cases.fall_back(job, now=NOW) and len(says(db, "limit-80")) == 2
    assert cases.sent(claimed(db, "limit-80", "email"), now=NOW)
    assert not cases.fall_back(job, now=NOW) and [j["target"] for j in says(db, "limit-80")] == ["slack-default"]


@pytest.mark.parametrize("why", ["two channels fail", "the other one works", "mailed at once", "a project's channel"])
def test_a_message_about_no_case_is_mailed_at_most_once(db, monkeypatch, why):  # noqa: F811
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    to = {"mailed at once": ["slack-default", "email"], "a project's channel": ["slack"]}.get(why, ["slack-default", "teams-default"])
    cases.tell("limit-x", note("limit-80", notify.UPDATE), to=to, now=NOW)
    first = claimed(db, "limit-80", to[0])
    if why == "the other one works":
        assert cases.sent(claimed(db, "limit-80", "teams-default"), now=NOW)
    assert cases.fall_back(first, now=NOW) is (why == "two channels fail")
    if why == "two channels fail":
        assert not cases.fall_back(claimed(db, "limit-80", "teams-default"), now=NOW)
        cases.tell("limit-x", note("limit-80", notify.UPDATE), to=to[:1], now=NOW + DAY)  # the same trouble another day
        assert cases.fall_back(claimed(db, "limit-80", to[0], NOW + DAY), now=NOW + DAY)


def test_a_message_another_default_channel_delivered_is_not_mailed(db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ALERT_EMAILS_SET", "true")
    db.items[("SETTING", "notify")]["teamsLabel"] = "Orders"
    cid = opened("INVESTIGATING")
    cases.say(cid, note("news", notify.UPDATE), now=NOW)
    cases.sent(claimed(db, "news", "teams-default"), now=NOW)
    assert not cases.fall_back(claimed(db, "news", "slack-default"), now=NOW)


@pytest.mark.parametrize("parent", ["INVESTIGATING", "PR_OPEN"])
@pytest.mark.parametrize("how", ["another account", "marked", "neither", "ticket the agent read", "ticket not started"])
def test_a_case_that_joins_brings_along_that_its_text_is_from_outside(db, monkeypatch, parent, how):  # noqa: F811
    monkeypatch.setenv("ACCOUNT_ID", "123456789012")
    first = opened(parent, ARN + "-a")
    if how.startswith("ticket"):
        child = cases.open_ticket(ticket(), now=NOW)[0]["sk"]
        if how == "ticket the agent read":
            cases.move(child, ("NEW",), "INVESTIGATING", {"taskId": "task-t"}, now=NOW)
    else:
        child = opened("INVESTIGATING", (ARN.replace("123456789012", "210987654321") if how == "another account" else ARN) + "-b")
    if how == "marked":
        cases.update(child, {"outside": True})
    assert cases.join(child, first, now=NOW)
    assert bool(cases.get(first).get("outside")) is (how not in ("neither", "ticket not started"))


def test_investigate_again_does_not_forget_what_was_read_outside(db):  # noqa: F811
    cid = opened("HANDED_OVER")
    cases.update(cid, {"outside": True})
    assert cases.restart(cid, "operator", now=NOW) == "restarted" and cases.get(cid)["outside"] is True
