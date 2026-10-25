# Bricky

Catalogue your LEGO bricks and find out which sets you can build.

    python3 -m venv .venv && .venv/bin/pip install -e . pytest httpx
    # download colors, part_categories, parts, sets, themes, inventories, inventory_parts
    # (.csv.gz) from https://rebrickable.com/downloads/ into data/raw
    .venv/bin/bricky import data/raw
    .venv/bin/bricky serve          # http://127.0.0.1:8000
    .venv/bin/python -m pytest

Re-running `import` refreshes the catalogue and keeps your collection.
Minifigs and spare parts are ignored. Set parts come from inventory version 1.
