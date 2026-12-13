# Scope of the public edition

Included (`fabrika/`): download of photos (iCloud shared albums, Yandex Disk, Google Drive), recognition core (`core.py`, `detect.py`, `video.py`, `guard_pool.py`), matching and grouping (`match.py`, `names.py`, `sections.py`, `rules.py`, `weightrule.py`, `packrule.py`), review/edit state (`store.py`, `steps.py`), Excel export and fill (`export.py`, `fill.py`), batch queue (`batch.py`), Tk window (`gui.py`), and the local AI double-check (`vlmcheck.py`).

Deliberately removed from this edition:

- all photos, spreadsheets, templates, registries, price databases, logs and results;
- company-specific profiles, templates and fill rules (built-in pack-rule table and template row list are empty; add your own);
- web-style desktop UI (`gui_web`, `webui/`), the price database screens, site collectors and the Chrome extension;
- store/geo data, retailer logos, SKU catalogue data;
- OCR and LLM model weights and llama.cpp binaries (download instructions in the README).

Known limitations: some modules still import the removed parts inside `try/except`; the matching step needs a template Excel supplied by you; `fabrika/match.py` looks for demo templates that are not shipped.
