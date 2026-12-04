# Issue #163 — the wire a record's `from_dict` receives

Issue #163 reports two shapes the `record-shape` literal arm fires on where a
class already names the shape. This plan records what each claim said, what the
code on `main` does, and the change this round makes.

## Claims and verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | A dict literal passed straight to `Record.from_dict(...)` is reported as an unnamed record | `TRUE` | `Person.from_dict({"id": row["person_id"], "name": row["name"]})` reports `record-shape` at the literal; `scanner/src/checks/record_shape.rs` scanned every dict literal with no notion of the call it feeds |
| 2 | A vocabulary table (`CONTENT_FILES = {"story": "story.txt", ...}`) is reported as a record | `FALSE` on `main` | every value of the quoted example is a scalar literal, and the literal arm's scalar-map path (`is_literal_record` → `scalar_map`) already passes it. `tools/records.py`'s `CONTENT_FILES` carries no finding. The variant that does fire is a table whose values are collections (`_READ_MARKERS`, tuples of suffixes); the rule deliberately keeps collection values (`record_collection_value_dict_still_fires`) |
| — | The quoted message is "Make a class with those fields and build the wire from it" | `TRUE` in effect | the actual text is "the keys are fields of one record … Make a class with these fields and build it once." |

## What changed

The ladder's rung 3: narrow the literal arm for a shape it gets wrong, with the
positive cases pinned.

A dict literal (or its `dict(...)` call-form) that is a **direct** argument of
`<Record>.from_dict(...)` is that record's wire. The class names the shape; the
call site names the ingestion. The receiver must be rooted at a name the module
binds — a class it declares, or an imported name (`from tools.records import
Item`, `from tools import records` → `records.Item`). A receiver the module does
not bind (`codec`, `self`, `x.y`) names no record, so its literal keeps the
finding.

The exemption is applied at scan time (a pre-pass collects the wire literals'
source offsets), so a `lucidlint: ignore record-shape` comment above one of these
literals becomes a correct `stale-suppression` finding.

### What still fires

- a literal bound to a name first and passed later (`raw = {...};
  Person.from_dict(raw)`) — the record is being passed around;
- a literal at an ingestion whose receiver is a parameter or other unbound name;
- a literal at a call that is not a `from_dict` ingestion;
- a nested literal inside a wire value (the ingestion owns the top-level wire,
  not the shapes nested in it);
- a literal returned, assigned, or built anywhere else.

The uncovered-key case is exempt too: `Person.from_dict({"id": …, "age": …})`
is a wire mismatch (the parse rejects or ignores the key), not an unnamed
shape the record-shape message can act on. Its message ("make a class with these
fields") was false there — the class exists — so reporting it was the harm.

## Measurement

Two-repo scan at `main`, old binary vs new (`--warn`, tests excluded):

- `houses` (`a909d414`): no finding added or removed.
- `family-history-album` (`ce9f93dc`): two `record-shape` findings no longer
  fire — `loft/live/identity/org.py:37` (the `Org.from_dict` row wire) and
  `pipeline/evals/eval_claims.py:56` (the `Item.from_dict` eval wire). Both were
  already comment-suppressed; the suppression is now reported as
  `stale-suppression` (2 new mechanical fails, removable by deleting the
  comment). No true positive was removed.

## Residuals

- A wire literal nested in another literal, or inside a comprehension/lambda
  argument, is still reported: the wire pre-pass walks statement expressions,
  and the scan still descends the nested node without the ingestion context.
- The message's lookup-table escape ("If the values select behavior (handlers,
  nodes), keep the dict as a lookup table") is not what the detector implements
  — the scalar-map path passes every all-scalar dict, and a dict of handler
  names still fires. That is a message/rule disagreement in its own right and
  was not changed here.
- `Item(sidecar)` (a record constructor that takes its wire dict) is the same
  shape one step further out; only `from_dict` calls are exempt.
