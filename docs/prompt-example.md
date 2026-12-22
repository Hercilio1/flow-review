Please work through my code review of the uncommitted changes in `flow-review-demo` (branch `master`). Each comment is pinned to a file and a line range (new-side line numbers; "old" means removed lines), with the code I selected.

For each comment, either:
- address it: make the change, then say in one line what you changed; or
- reply to it: explain why the code should stay as it is, or ask what you need to know.

Answer per comment, by its number. Change only what the comments ask for.

Then look into each failed manual check (F1, F2, ...): find the cause and fix it, or say why the result is expected.

**Overall:** Nice and small. One real bug: the shared idempotency key.

---

### 1. `app/payments/charge.py` L19
_Flow: Declined card at checkout › charge(): paid or declined?_

```python
   19 +     result = gateway.charge(card, order.total, key=f"{order.id}:charge")
```

**Comment:** Use a key per attempt (e.g. f"{order.id}:charge:{attempt}"), or the retry just replays the first decline.

---

### Manual checks that failed

**F1. The retry can succeed** (AC1)
1. Wait for the worker to run `retry_charge`.
- Expected: The order is `paid`, with one charge on the card.
- What happened: Order went to failed. The gateway returned the cached decline.
