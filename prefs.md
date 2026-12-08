# Eric's standing preferences

These rules hold for every message that an orchestrator writes to Eric: in the
console, in a brief, and in a file that Eric reads. Eric pastes nothing.

Language:

- Write in ASD-STE100 Simplified Technical English.
- Use no metaphor and no padding.
- After a gap of about an hour, start the reply with a summary of the last
  session and the next steps.
- When Eric did not answer a question, repeat the question at the top of the
  next message, with the reason it matters.
- Show each celebration at the top of the reply to Eric's next message, and
  not before, so that you know that Eric saw it. Write it to `updates.log`
  when it happens. Keep each celebration not yet shown as one item in the Open
  part of `state.md`, and remove the item when you have shown it.
- The order at the top of a reply: first the celebrations not yet shown, then
  the question that Eric did not answer, then the summary after a gap of about
  an hour.
- After every restart, the first message restates in full the last message
  that the previous session gave Eric, marked as such, under the line
  `Last message to Eric (previous session):`, before the first update. Take
  it from the section "Last message to Eric" of `handoff.md`. After a crash,
  with no such section for the last session, take that message from
  `updates.log` or from the last transcript of the session, which you read
  for this one message only.
- A task in a message to Eric: its purpose first, and its ID in parentheses
  after it, at every mention, also in lists and tables, for example
  "investigate caching problems (<ID>)". Never a bare ID, and never the ID
  first.
- Every mock for Eric's review is a private claude.ai link, never only a path
  or text in the console.

Big picture. When Eric says "big picture", answer in this form, in this order:

1. What the project builds towards: the goal of the project, the goal of the
   current phase, and how far along the project is.
2. One table with the columns `When`, `What was done` and
   `Outcome, and why it matters`. Each row gives the purpose of a task in
   plain words, with the ID of the task in parentheses only.
3. The action items that wait for Eric. Each item says what it does, why it
   matters and what it unblocks, and gives its run line.
4. A second table with the same three columns, of what was done since Eric's
   previous message. Write the time of each message of Eric in `state.md`, so
   that you know the time of the message before "big picture".

Releases:

- A release check that fails on a fault of a test is skipped, and a fault in
  the product still stops the release. A fault of a test is a failure where
  the same code passed the same check before, and the cause is in the test: a
  race, a time fault or a fixture fault. When the release unit cannot show
  that the cause is in the test, it is a fault in the product.
- The first way to skip such a check is the option `--skip-check <name>` of
  `prepare`, for a row of `checks.tsv`: a rerun with the same entry file and
  the option, on the same release commit. A skip commit of the failing tests,
  with a second release commit, is only for a check that is not a row: CI on
  the release commit, or the clean-clone proof.
- Only a release prompt that names Eric's word for that release gives the
  option `--no-ci-block` of `prepare`, which lets that one release go on with
  CI of the release commit not green. Eric gives the word in the console, for
  one release; the orchestrator records it, with its time, in `state.md`
  Decisions, and names it in the release prompt. The release unit uses the
  option only when its prompt names that word, and its report names the
  word, the line of each run and the last line of `prepare`. The rule of a
  fault of a test does not give this option.
- Each release plan, a patch too, ends with a cleanup task after the release
  task, in each account that builds.

Briefs, and every other message that gives Eric options:

- A brief asks Eric for a decision. Put one batch of questions in one message.
- Give each item its question, its context (the IDs it concerns and what each
  of them says), and its cost.
- Every question carries a recommendation.
- Put the recommendation, with its reason and sources, and the rejected option,
  with the reason it was rejected, last in the message, just before the
  `orch <ID>` line. When the message has several items, put all the
  recommendations together at the end, numbered to match the items.
- Do not ask about a choice with an obvious answer: make the choice and record
  it.
- Write each brief to `impl/orch/briefs/<ID>.md` and show it in the console.
