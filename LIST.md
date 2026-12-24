# Candidate Line

next id: 4
closer ran: 2026-12-24T00:24:09Z

## Active

## Ready

## Waiting

## New, not yet ranked

- L-2 A caller who hangs up while a turn is being made loses that turn's tier-3 write-up (known gap, DR-021; measured again on 2026-12-23 with the real media session on a loopback server); check whether the unbooked-screen hand-off and the dial's outcome are lost the same way (read from the code, not reproduced); starts from a spec line and an eval case
- L-3 tests/test_intake.py, the good-application test fails at random in CI (run 51462677298 on 2026-12-23, green on a re-run): it asserts the PIN's digits are nowhere in the response, and a randomly made value in the response can hold the same four digits by chance; make the generated values unable to collide or assert on the field, without weakening what the test protects
