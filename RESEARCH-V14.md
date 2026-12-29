# Private research only

Run python3 -B -m quantedge.research_v13 --html < panel.json > statement.html from the repository root.
Omit --html for the JSON trace. Check the exit code before reading the output.
The panel contract is illustrated by test_research_v13.py. Its artificial data is only for tests.
Use one frozen universe, research_only true, ordered sessions and timestamped evidence.
The account starts at 500 EUR. No ledger writes, certified performance or trading authorization.
The source digest identifies the input and does not authenticate the provider.
Set native_admission to true to require review.admission with member, calendar, bars and proof for v2.admission.assess. Supply the actual 253 bars. Missing evidence blocks the candidate. NO GO PAPER applies even with a PIT result.
