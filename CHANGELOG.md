# Changelog

## 0.5.1 — AI double-check of recognized prices (2026-12-09)

- After recognition every tag is re-read by Qwen3.5-2B (local, llama.cpp + Metal, no internet). Agreement with the pipeline → accepted.
- On disagreement Qwen3.5-4B is the judge ("2 out of 3"). No agreement → the tag goes to CHECK with the reason and the alternative reading. Pipeline prices are never changed; the Excel format is unchanged (the note goes to the reasons column).
- Internal benchmark (110 tags of one chain): pipeline alone 89 % both prices correct; with the double-check all 12 errors were flagged, ~15–20 % of tags go to review.
- Switch: `scripts/toggle_ai_check.command` or `FABRIKA_VLM=0`. Models: `models_ii/`, llama.cpp: `runtime/llama/`.

## 0.5.0 — recognition: tags of any colour are not lost (2026-11-28)

- "99R" (Latin R instead of ₽) is read as kopecks.
- A big price read on the whole frame but lost in the tag crop is taken from the frame (only inside its own tag, only with kopecks read); such records are flagged for review.
- A tag of any colour (white, yellow, red, promo) with a confidently read price and kopecks inside its paper rectangle is no longer dropped when OCR misses captions ("card", "kg"); flagged for review.
- Frame summary now counts "rectangles found / records / skipped". Cut-off and overlapped tags are still rejected.
- Disable without rollback: `TS_FRAME50=0`.

## Earlier versions (0.2 – 0.4.x)

Internal development history (photo download, OCR pipeline, matching, batch queue, Excel export and fill, review screens, site collectors) is summarized in the commit history of the private project and is omitted from the public changelog.
