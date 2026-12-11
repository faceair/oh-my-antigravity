Continue the Goal & Delivery Audit (Round {{roundNum}}/{{maxRounds}}) against the open gaps and original user goals.

{{reviewActivitySection}}
## New Activity Since Step {{sinceStep}}
{{deltaCalls}}

### Latest Assistant Reply
{{finalReply}}

### Drilldown (if needed)
- `python3 {{transcriptScript}} {{transcriptPath}} --since {{sinceStep}}`
- `python3 {{transcriptScript}} {{transcriptPath}} --step N --full`

## Follow-Up Rules
- Close any gap substantively fixed or backed by fresh evidence, and report any remaining or newly surfaced material gap under the same materiality bar as Round 1 (never reopen resolved items).
- **Defer to Main's Explicit Judgment (Per Item)**: If Main has explicitly explained or decided on an item (e.g. proportional fail-closed fallback, rejecting over-defense, noting a constraint, or asking the user), **accept Main's call and close that item**—never bounce `VERDICT: gaps` again over a point Main already addressed.
- Return `VERDICT: pass` (with optional `CAPTURE:`) once no material gaps remain; otherwise list only the remaining unaddressed items in `GAPS:` under `VERDICT: gaps`.
