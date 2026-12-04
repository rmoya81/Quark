---
name: concurrency-testing
description: Write a non-flaky test for threaded code — a race, or the order threads process work in. Use before testing threading, locks, or worker queues.
---

# Testing concurrent code without a flaky test

A concurrency test fails in two typical ways, and each one needs a
different technique. Before writing the test, work out which of the two
you're actually testing:

## 1. Reproducing a race condition deterministically

If you want to show that two threads step on a shared update (e.g. a
counter `+= 1` without a lock), launching many threads and hoping it
fails "sometimes" isn't enough: that's a flaky test, not a proof.

Force the interference with a barrier (`threading.Barrier`) so every
thread reaches the same conflicting point at exactly the same time,
instead of relying on the scheduler's luck. Against the unprotected
code, the test should fail every time (not just sometimes); against the
fixed code, it should pass every time.

## 2. Verifying the ORDER in which several threads process something (e.g. a priority queue)

The typical mistake here is checking order by looking at when each job
*finishes* (for example, the order items appear in a list each thread
fills in as it's done). That finishing order depends on the OS
scheduler, not on your code — so the test comes out flaky even when the
implementation is correct.

Instead, instrument the method that actually *dequeues* the next item
(the point where the order is truly decided) to record that order
deterministically, independently of how long each thread takes to
finish its work afterwards. For example, if the queue has a private
method that does the "pop" under a lock, wrap it temporarily in the
test to log each extraction, instead of trusting the threads' finishing
order.

This avoids rewriting the test two or three times after watching it
fail intermittently: the decision of what to instrument is made before
writing the first version, not after it fails.
