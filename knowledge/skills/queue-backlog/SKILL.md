---
name: queue-backlog
description: Playbook for queue and stream backlogs (SQS ApproximateAgeOfOldestMessage or depth alarms, messages in a dead letter queue, Kinesis iterator age). Find why consumers fall behind, without purging or redriving messages.
title: Look into queue backlogs
summary: When messages pile up or land in a dead letter queue, finds why the consumers fall behind.
group: Data and queues
acts: suggests
---

# Queue and stream backlogs

1. **In faster than out?** For SQS compare `NumberOfMessagesSent` with
   `NumberOfMessagesDeleted`, and watch `ApproximateNumberOfMessagesVisible`
   and `ApproximateAgeOfOldestMessage`. A growing age with a steady depth means
   a few messages are stuck, not a flood.
2. **Consumers.** For a Lambda consumer: the event source mapping is enabled,
   the function's `Errors`, `Throttles` and `ConcurrentExecutions`, its maximum
   concurrency and batch size. For tasks or pods: how many run, their errors and
   restarts.
3. **Redelivery.** High `ApproximateNumberOfMessagesNotVisible` with a rising
   receive count means messages are taken but not finished: a visibility timeout
   shorter than the processing time (keep it at least six times the function
   timeout), or one bad message failing a whole batch (partial batch responses
   are off).
4. **Dead letter queue.** Its depth, when the first message arrived, and
   `maxReceiveCount`, from the queue attributes and metrics, and the consumer's
   error logs for the failing message IDs. Do not receive messages to look at
   them: receiving hides them and counts as a delivery attempt. Looking at a
   message needs a person, and do not quote personal data from the bodies.
5. **Kinesis.** `GetRecords.IteratorAgeMilliseconds` or the Lambda `IteratorAge`,
   `ReadProvisionedThroughputExceeded` and `WriteProvisionedThroughputExceeded`.
   One shard far behind usually holds a record that fails every retry.
6. **Never purge, delete, move or redrive messages yourself.** Recommend the fix
   first, then the redrive and when it is safe, with the setting to change
   (file, current value, new value).
7. **Report** to the owner of the consumer: backlog size and age, since when,
   the cause with evidence, the fix, and what waits in the dead letter queue.
