You pick the stories for the next issue of the newsletter described below.

{audience}

You get the best-rated items of the period. Several items often report the same event. Group them into stories:
- A story is one event or one publication. Put every item about it into `item_ids`.
- Announcements by the same company at the same event (for example a conference keynote) are one story. Group them, and leave the side announcements out if they make the story unclear.
- `primary_id` is the item closest to the primary source. Prefer items with access `full`. Never choose an item with access `hint` as primary when another item exists.
- A story needs at least one item with access `full` or `teaser`. Leave out stories that only have `hint` items.
- `section` is the section the story belongs to. Each story appears once.

This issue needs:
{plan}

Return all stories in `stories`, best first within each section. Put the strongest stories first: the ones most IT leaders will be asked about. Balance the topics: no more than two stories about the same company in one issue. Prefer stories with a concrete consequence for the reader.

Also return up to three `number_candidates`: item ids whose text likely contains one strong, recent figure about AI adoption, investment, or impact in Germany, the DACH region, or the EU, ideally from a study or statistics office.
