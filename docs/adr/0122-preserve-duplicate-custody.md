# 0122 Preserve custody during duplicate repair

Date 2026-12-12

## Decision

ADR 0026 chooses a survivor by stage and save time. URL normalization
alone cannot establish that two saved bodies agree. The ledger and prior
captures also identify a specific item, even after that item is removed.

Before any merge writes, compare the other members with the proposed
donor. Refuse to drop a distinct held body, hash, link list, media list or
provenance. Check the normalized id for collisions outside the group.
Refuse to detach any event or archive entry from its id or attach an old
history to a different donor. The canonical donor can keep its own history.

## Consequences

A refused group stays available for export and inspection. Doctor records
a failed finding and continues. No event is rewritten and no prior is
invented. Safe groups retain ADR 0026's classification union, survivor
order and canonical id. The tests in `tests/test_doctor.py` cover both
outcomes, including a matching hash with different stored text.
