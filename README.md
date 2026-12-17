# The Offline Wiki

A survival and emergency library that works with no internet, and a local AI that answers from it and shows
where each fact came from. Everything runs on your own Windows computer: no account, no cloud, nothing leaves it.

The app inside is called **The Offline Ark**.

![The Offline Ark answering a heat illness question with numbered sources from army and medical manuals](docs/screenshots/chat.jpg)

> [!WARNING]
> The AI is small and runs offline, so it can be wrong. For medicine, wounds, bites, edible plants and water
> chemicals, open the cited page and read it before acting. In an emergency, call **999** (Bahrain, Qatar),
> **911** (Saudi Arabia) or **112** if any signal exists. This project is not medical advice.

## What it does

**Ask in plain words, get answers with sources.** Every reply searches your libraries and manuals first and numbers
each fact with its source. Click a number to read the page it came from. Follow-up questions work like a normal chat.

**Answers are checked before you rely on them.** Quotes, numbers and names must appear in the cited passage, and the
AI has to back each cited sentence with words copied from its source. If something does not match, the answer is
rewritten once; anything still unmatched is marked "Check this before acting".

**What the AI adds from memory is kept apart.** It sits in a separate box labelled as unchecked, and it is removed
when it contains names, numbers or medicines.

**A library you can read.** Every manual (PDF, EPUB) and every library article opens inside the app. Add your own books
and most become searchable within a minute or two.

![The Library tab listing manuals, a water treatment collection and encyclopedias](docs/screenshots/library.jpg)

**An offline map of the Gulf.** Street-level maps of Bahrain, Qatar, Riyadh and the Saudi Eastern Province, plus main
roads, towns and services across Saudi Arabia and the Gulf. Hospitals, clinics, pharmacies, police, fuel, airports and
border crossings. Driving and walking directions, a "route to nearest hospital" button, and turn-by-turn navigation
that updates the arrival time as you move.

![Driving directions from Bahrain International Airport to Bab Al Bahrain on the offline map](docs/screenshots/map.jpg)

**Light and dark.** The interface follows your system theme, or switch it with the button in the corner.

![The same answer in the dark theme](docs/screenshots/chat-dark.jpg)

## Install

You need Windows 10 or 11 and, for the Essentials set, about 10 GB of free space. A graphics card with 6 GB or more
(NVIDIA or AMD) gives answers in about 10 to 30 seconds; without one, the AI runs on the processor and is much slower.

1. Download this repository: **Code > Download ZIP** (then unzip it), or `git clone https://github.com/gb050505/offline-wiki`.
2. Double-click **`Set Up The Offline Ark.cmd`**. It walks you through everything below and is safe to run again.
3. Double-click **`Open The Offline Ark.cmd`**. The app opens in your browser. Keep its window open while you use it.

Setup does the following, asking first where it matters:

| Step | What | Size |
|---|---|---|
| Python | Creates `search\.venv` with libzim, PyMuPDF and NumPy. Offers to install Python 3.12 if you have none. | small |
| AI | Offers to install [Ollama](https://ollama.com), then downloads Qwen3 8B and Qwen3 Embedding 0.6B and creates the `survival` model from `ollama\Modelfile`. | about 6 GB |
| Libraries | Downloads the newest editions from [Kiwix](https://library.kiwix.org) and checks each against its published checksum. Broken downloads resume. | Essentials about 3.5 GB, Full about 21 GB |
| Starter manuals | Five public-release documents: FM 4-25.11 First Aid, ATP 3-50.21 Survival, TB MED 507 Heat Stress, FDA guidance on potassium iodide, and a review of venomous animals of the Middle East and North Africa. | 31 MB |
| Map | Bahrain, Qatar, Riyadh, Eastern Province and Gulf main roads, with the road network for directions. | 54 MB |
| Index | Reads your manuals and the PDFs inside the libraries, then builds the meaning-based search. | done once |

**Essentials** covers WikiMed (English and Arabic), the Post Disaster Resource Library, the Medical Library, Military
Medicine, NHS Medicines A to Z, water treatment, food preparation and canning, knots, and Wikivoyage. **Full** adds
Wikipedia summaries (the opening section of every English article) and iFixit repair guides.

Options for `setup.ps1`: `-Libraries Essentials|Full|None`, `-Yes` (accept every default), `-SkipModels`,
`-SkipManuals`, `-SkipMap`, `-SkipIndex`, and `-Ocr` (also download the model that reads scanned books).

### Your own books

Put PDF, EPUB, TXT or Markdown files in the `manuals` folder, or use **Add books** in the Library tab. Only add books you
have the right to use. Scanned books (page images with no text) need one extra step: run setup with `-Ocr` once, then
`Read Scanned Books.cmd` (it takes hours on a graphics card and resumes if stopped).

### Copying it for family

Copy the whole folder to a USB stick formatted exFAT (FAT32 cannot hold files over 4 GB) and leave out your saved
conversations:

```bat
robocopy "C:\path\to\offline-wiki" "E:\Offline Ark" /E /XD conversations .venv .git
```

On the other computer, run `Set Up The Offline Ark.cmd` once. It finds the libraries, manuals and index already there
and only installs Python packages and the AI.

## How it works

```
question
  -> plan:     rewrite a follow-up into a stand-alone question and a few search queries
  -> search:   Kiwix full-text search and article titles, SQLite full-text search over the books,
               and meaning-based search with embeddings, merged by reciprocal rank fusion
  -> filter:   the AI keeps the 5 most relevant passages and prefers newer guidance
  -> answer:   written only from those passages, every fact numbered with its source
  -> check:    quotes, numbers and names must be in the cited passage; each cited sentence must be
               backed by an exact quote that is then found in the source
  -> repair:   one rewrite if anything failed; whatever still fails is shown as "Check this before acting"
```

- **Model:** Qwen3 8B through Ollama, with a 16k context on 8 GB graphics cards (8k or 4k on smaller ones), set by
  `search\common.py`. Answers stream as they are written; checks run after.
- **Server:** Python standard library only (`search\server.py`), on `127.0.0.1:8787`. It answers only to pages on this
  computer.
- **Map:** Leaflet with pre-built vector data, no map tiles. Directions use A* over the road network in `routing.npz`.

| Folder | Holds |
|---|---|
| `search\` | The app: answer pipeline (`answer.py`), search (`search.py`), book index (`index_books.py`), server, reader, OCR, map routing |
| `search\static\` | The interface (one HTML file and one stylesheet) and Leaflet |
| `search\eval\` | The accuracy test: questions and the script that scores them |
| `map\` | Scripts that build the map pack from OpenStreetMap |
| `ollama\Modelfile` | The `survival` model: Qwen3 8B with a calm, safety-first system prompt |
| `library\`, `manuals\` | Your libraries and books (not in the repository) |

## Accuracy

`search\eval\questions.json` holds 23 test questions: water purification, bleeding, bites and stings, heat illness, CPR,
burns, signalling, knots, radiation, edible plants, a current-events question and one the libraries cannot answer.
`python eval\run_eval.py <label>` (from the `search` folder) scores whether the right source was found, whether the
answer states the expected fact, how many checks failed, and whether it said anything it must not (such as ice on burns).

On the author's copy (Full libraries plus personal books, RTX 4070 Laptop GPU, November 2026): the right source was
found for every question that has one, all 23 answers stated the expected fact, no checks failed, nothing unsafe was
said, and answers took about 23 seconds on average. This is a small internal test, not a medical benchmark. Your results
depend on which libraries and books you install.

## Rebuilding the map (optional)

The map pack is built by the scripts in `map\`. They need `pip install osmium` and the Geofabrik GCC extract
(`gcc-states-latest.osm.pbf` from https://download.geofabrik.de/asia/gcc-states.html) in the `map` folder;
`fetch_map.ps1` fetches the Qatar and Saudi layers from the Overpass API, and `build_map.py` and `build_routing.py`
write the files the app reads. The Bahrain layer came from an earlier Overpass export that is not scripted yet.

## Licence and credits

The code is MIT licensed (`LICENSE`). Libraries, manuals, map data and models keep their own licences, listed in
`NOTICE.md`. Map data © OpenStreetMap contributors (ODbL).

Made by Gautham Babu.
