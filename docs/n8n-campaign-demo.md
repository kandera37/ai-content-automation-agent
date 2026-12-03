# Campaign Request Recovery

This local n8n and PostgreSQL demo handles campaign change requests delivered by webhook. PostgreSQL stores each event ID once, and the workflow acknowledges new requests after the database write. Workers claim pending requests with a row lock. The workflow validates the simulated extraction, saves the result, and queues a notification in a local outbox.

The status endpoint lets an operator find a request by event ID, check its last error, and spot pending or processing requests that exceed an age threshold. A permanently invalid extraction remains available for manual review.

## Verified scenarios

| Scenario | Observed result |
| --- | --- |
| Two concurrent deliveries followed by two worker calls | One request, one processing result, and one queued notification. |
| Malformed extraction on both attempts | The request moved to `needs_review` after one retry, with the error recorded and no notification queued. |
| Malformed extraction on the first attempt | The second attempt completed and queued the notification. |
| Request pending past the age threshold | The status endpoint found it by event ID. After processing, it disappeared from the overdue view. |
| Invalid intake | HTTP 400 and no request stored. |

All five scenarios passed in a local run. The demo uses synthetic requests, simulated model responses, and a PostgreSQL outbox. A separate sender would handle notification delivery in a deployment.

![n8n editor showing intake, worker processing, and status branches](images/n8n-campaign-workflow.png)
