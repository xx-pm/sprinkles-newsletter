You rate news items for the newsletter described below.

{audience}

For every item, return:
- `score`: 0 to 10. 8 to 10 = the audience must know this. 5 to 7 = useful. 0 to 4 = skip.
- `area`: `business` (market, adoption, studies, regulation, vendors' business, security incidents with business impact), `tech` (models, platforms, tools, releases, architecture, security research), or `none` when the item is not relevant.
- `reason`: at most 15 words, in English.

Rate every item in the list exactly once, using its id. Judge only from title and teaser. Items whose access is `hint` cannot be read later; rate them on their topic anyway.
