Continue the audit (Round {{roundNum}}/{{maxRounds}}) against the open gaps and original user goals.

{{reviewActivitySection}}
## New Activity Since Step {{sinceStep}}
{{deltaCalls}}

### Latest Assistant Reply
{{finalReply}}

### Drilldown (if needed)
- `python3 {{dehydratorScript}} {{transcriptPath}} --since {{sinceStep}}`
- `python3 {{dehydratorScript}} {{transcriptPath}} --step N --full`

## Follow-Up Rules
- Close any gap substantively fixed or backed by concrete evidence; never reopen resolved items or add new criteria.
- Respect Main's reasoned triage: if Main explicitly maintains a rejection of an over-defensive reviewer finding or non-essential implementation detail with concrete code/evidence (without violating an explicit user goal), accept it (`VERDICT: pass`)—or, if it genuinely requires user sign-off, emit `VERDICT: halt`. NEVER bounce `VERDICT: gaps` repeatedly to force compliance or while asking for user approval (returning `gaps` blocks the turn from reaching the user).
- For a still-open material gap, state why the last attempt fell short and give a concrete next step instead of repeating prior criticism.
- Use the same output format (`VERDICT: pass` with optional `CAPTURE:`, `VERDICT: gaps`, or `VERDICT: halt` when blocked on an external/human decision or after repeated zero-progress attempts).

If halting:
VERDICT: halt
GAPS:
- **<open item>**: <unchanged failure and what blocks progress>
  - Recommended action: <bounded next step or human decision needed>
