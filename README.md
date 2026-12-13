# Fabrika Cen — local price-tag recognition with an AI double-check

**Photos of shelf price tags in, a verified Excel sheet out. Fully local, no cloud, no data leaves your machine.**

Fabrika Cen ("Price Factory", Russian: «Фабрика цен») is a desktop/CLI tool I built for retail price monitoring in Moscow. Field staff photograph shelves; the tool reads every price tag, matches it to the products you monitor and fills an Excel file. Since 0.5.1 each recognized price is **re-read by a small local vision-language model** and anything the models disagree on is flagged for a human — prices are never silently changed.

> Built with Grok. Developed together with Grok Bot (xAI) — planning, code, benchmarks and release engineering.

## Features

- **Photo ingestion** — folders of HEIC/JPG/PNG/video, or a public link: shared iCloud album (original quality, byte-for-byte), Yandex Disk, Google Drive. Duplicate photos/Live-Photo clips are detected and skipped.
- **Price-tag recognition** — OCR (RapidOCR / PaddleOCR ONNX models) plus geometry rules: tag rectangle detection, big price + small kopecks, "regular vs. card/loyalty price", per-100 g / per-kg units, cut-off and overlapped tags are rejected. Tag profiles for several Russian retail chains (see `fabrika/core.py`).
- **Matching** — product names are normalized (abbreviations, private-label brands, synonyms) and matched to *your* monitoring template rows; monitoring groups: vegetables, fruit, mushrooms, greens, poultry, meat (`fabrika/sections.json`).
- **AI double-check (0.5.1)** — Qwen3.5-2B re-reads every tag crop; on disagreement Qwen3.5-4B acts as judge ("2 out of 3"). Details below.
- **Excel export** — run report with per-tag crops, status and reasons, plus "fill my working sheet" (`python -m fabrika fill`).
- **Crash-safe batch processing** — progress file for resume, worker pool with per-photo timeout and restart.
- **Private by design** — everything runs on your Mac; the only network access is downloading the photos you point it at.

## Architecture

```mermaid
flowchart LR
    A[Photos / video<br/>folder or share link] --> B[download.py<br/>iCloud · Yandex Disk · GDrive]
    B --> C[core.py<br/>OCR + tag geometry + chain profile]
    C --> D[match.py / sections.py<br/>normalize · match to template rows · groups]
    D --> E{vlmcheck.py<br/>AI double-check}
    E -->|agree| F[export.py / fill.py<br/>Excel]
    E -->|disagree| G[flag CHECK + reason]
    G --> F
    subgraph local llama.cpp, Metal
      E --- M2[Qwen3.5-2B re-reader]
      E --- M4[Qwen3.5-4B judge]
    end
```

## How the AI double-check works

1. After classic recognition, every tag is cropped from the original photo (price box + margin, title area above it, ≤768 px).
2. **Qwen3.5-2B** (llama.cpp server on localhost, Metal, temperature 0) reads the crop independently: name, big price, "old/regular" price.
3. If it equals the pipeline's reading → accepted.
4. Otherwise **Qwen3.5-4B** judges the same crop. If the judge agrees with the pipeline (2 of 3) → accepted.
5. If neither model agrees with the pipeline, the tag is flagged **CHECK** (Russian UI: «Проверить») with a human-readable reason and the alternative reading: `AI re-check: reads 129.99 (2 of 3), pipeline — 99.99`.
6. **The pipeline's price is never overwritten** — the models only raise flags. Switch off with `FABRIKA_VLM=0` or `scripts/toggle_ai_check.command`.

Internal benchmark (110 price tags of one chain, author's data, not published): the pipeline alone read both prices correctly in 89 % of tags; with the double-check all 12 mistakes were flagged, at the cost of ~15–20 % of tags going to manual review. Treat these numbers as indicative: the dataset is small and private.

## Setup (macOS, Apple Silicon)

```bash
git clone <this repo> && cd fabrika-cen
python3.12 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# OCR models (PaddleOCR models converted to ONNX, Apache-2.0; see the RapidOCR model zoo
# https://github.com/RapidAI/RapidOCR) -> put into fabrika/models/ (or point TS_MODELS to the folder)
#   PP-OCRv6_det_small.onnx
#   cyrillic_PP-OCRv5_rec_mobile.onnx

# AI double-check: llama.cpp b13083 (macOS arm64) + Qwen3.5-2B + Qwen3.5-4B GGUF (~5 GB), no sudo
bash scripts/setup_ai_check.sh
```

Model weights and llama.cpp binaries are **not** in this repo (see `.gitignore`). The script downloads:

| What | Source |
|---|---|
| llama.cpp `b13083` | https://github.com/ggml-org/llama.cpp/releases/tag/b13083 (`llama-b13083-bin-macos-arm64.tar.gz`) |
| Qwen3.5-2B Q4_K_M + mmproj F16 | https://huggingface.co/unsloth/Qwen3.5-2B-GGUF (Apache-2.0) |
| Qwen3.5-4B Q4_K_M + mmproj Q8_0 | https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF (Apache-2.0) |

Data lives in `~/FabrikaNeutral` by default; override with `FABRIKA_HOME` (data) and `FABRIKA_VLM_ROOT` (models + llama.cpp). Results go to `~/Desktop/<results folder>` (`FABRIKA_RESULTS` to change).

## Usage

```bash
python -m fabrika selftest                                   # check libraries and models
python -m fabrika run --photos ~/Photos/shelf --chain perek  # recognize a folder (chains: pyat perek magnit dixy kb, or auto)
python -m fabrika run --url "<public album / disk link>" --chain auto
python -m fabrika fill --excel run.xlsx --file my_sheet.xlsx # copy prices into a COPY of your working file
python -m fabrika.vlmcheck                                   # AI double-check status
```

Your own monitoring template (Excel) is chosen in the company profile (`fabrika/profiles/company.json`, `fabrika/company.py`). No client templates, photos or price data are shipped.

## Scope of this release

This is the open-source **core**: recognition, matching, AI double-check, Excel export/fill, photo download, CLI and a simple Tk window. Not included: the web-style desktop UI, per-company profiles/rules, the browser-based site collectors and the Chrome helper extension. Some modules still contain references to those parts (guarded by `try/except`), so a few optional screens/commands will not work yet — see [docs/SCOPE.md](docs/SCOPE.md).

## Privacy

Photos, price data and model inference stay on your computer. The app contacts the network only to download the photo links you give it (and, once, to fetch models/llama.cpp during setup). No telemetry, no accounts, no API keys.

## Tests

```bash
pip install -r requirements-dev.txt && pytest tests/
```

## License

MIT © Petr Makeev. Third-party models keep their own licenses (Qwen3.5: Apache-2.0; PaddleOCR/RapidOCR models: Apache-2.0; llama.cpp: MIT).
