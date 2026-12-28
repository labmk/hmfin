"""Jurisdiction plugins (docs/architecture.md, "Building blocks"): what one country adds to the household record.

A plugin is a module with:

- `NAME`, the country as the settings dropdown shows it;
- `CATEGORIES`, `[(slug, name, parent_slug | None)]`, the base category tree;
- `GROUPS`, `[(slug, name)]` and `GROUP`, `{category slug: group slug}`: the few budget groups and the
  one each category belongs to; the groups include `income` and `other`;
- `TAX_TAGS`, `[(slug, name, help)]`, slugs prefixed `<code>:`, so two countries never share one;
- `PROMPT`, one paragraph the extraction prompt carries about this country's documents.

- `SECTIONS`, the tax return's sections (hmfin#1, tax.py): each fed by one tax tag, with the
  form it belongs to; see de.py for the keys.

A second country is a second module here and one line in `PLUGINS`.
"""
from __future__ import annotations

from . import de

PLUGINS = {"de": de}


def get(code: str):
    return PLUGINS.get(code) or PLUGINS["de"]
