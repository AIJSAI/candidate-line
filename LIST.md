# Candidate Line

next id: 7
closer ran: 2027-01-02T03:25:15Z

## Active

## Ready

## Waiting

## New, not yet ranked

- L-2 A caller who hangs up while a turn is being made loses that turn's tier-3 write-up (known gap, DR-021; measured again on 2026-12-23 with the real media session on a loopback server); check whether the unbooked-screen hand-off and the dial's outcome are lost the same way (read from the code, not reproduced); starts from a spec line and an eval case
- L-3 tests/test_intake.py, the good-application test fails at random in CI (run 51462677298 on 2026-12-23, green on a re-run): it asserts the PIN's digits are nowhere in the response, and a randomly made value in the response can hold the same four digits by chance; make the generated values unable to collide or assert on the field, without weakening what the test protects
- L-4 Random CI failure in tests/test_webhook.py (test_a_full_scripted_outbound_call_leaves_the_raw_number_in_no_span_log_post_or_cockpit_page, line 776, timed out waiting): seen 2026-12-24 on pull request 23, run 51520203587, a change that touches no test. Candidate cure from that review, unproven: move the wait_for on ended_at inside the websocket block, right after the stop event is sent. Reproduce first (a repeat loop as in pull request 22), then cure and show 0 failures.
- L-5 Model: the code names claude-sonnet-5-5 by full id (5 files); Sonnet 5.6 is out (seen 2026-12-24). A full id does not move by itself. Run the line's evals on 5.6 against 5.5 and move the id only on their numbers (AGENTS.md: a model change is decided by the product's eval).
- L-6 Twilio sent an account notice dated 2026-12-24 titled Preparing your connections for post-quantum security; its body has not been read. Read it at Twilio's own page, and check whether the line's webhook endpoint and its outbound calls to Twilio need any TLS change by the date it names.
