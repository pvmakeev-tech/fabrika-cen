# Demo data

`photos/` contains two **synthetic** shelf photos (`DEMO_0001.jpg` — fruit, `DEMO_0002.jpg` — vegetables) with made-up price tags. They were drawn with Pillow by `generate_demo_photos.py`; there are no real store photos, logos or prices.

Run the recognition on them (OCR models must be in place, see the main README):

```bash
python -m fabrika run --photos demo/photos --chain pyat --out demo_out
```

The run writes an Excel report (`--out` folder, sheet «Ценники») with one row per price tag. Add `FABRIKA_VLM=0` in front of the command to skip the AI double-check (for example if the Qwen models are not installed).

The pictures in the main README were produced by exactly this run with the AI double-check switched off. On these synthetic tags the pipeline read all 12 prices correctly; 5 tags were flagged CHECK by the rule «рядом ещё крупное число» (another large number near the tag), which sends them to a human review.
