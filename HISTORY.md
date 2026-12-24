# Candidate Line: history

- L-1 | done | 2026-12-24 | PR #22 merge 558113663581a1ff9d5a0440777cf3cf5d1a9e80 | Two tests in tests/test_probe_hand_offs.py (a call out dialled to the probe number is held; with the setting unset both dialled calls post) failed with 'timed out' on main's push run cd3d165 on 2026-12-23 and passed on a re-run and on the pull request's run of the same code: a wait loop that is too short for a loaded runner. Make the wait event-driven or longer, and say what the timing was
