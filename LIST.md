# Candidate Line

next id: 2
closer ran: 2026-12-23T02:24:28Z

## Active

## Ready

## Waiting

## New, not yet ranked

- L-1 Two tests in tests/test_probe_hand_offs.py (a call out dialled to the probe number is held; with the setting unset both dialled calls post) failed with 'timed out' on main's push run cd3d165 on 2026-12-23 and passed on a re-run and on the pull request's run of the same code: a wait loop that is too short for a loaded runner. Make the wait event-driven or longer, and say what the timing was
