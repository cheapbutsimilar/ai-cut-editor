# ai-cut-editor

**Plan music- or dialogue-driven edit sheets, approve them, and assemble a 10-track Premiere XML — with forbidden-frame guards, subtitle sidecars and frame-exact QC boards.**

`ai-cut-editor` is an agent skill (`SKILL.md`) and a plain Python CLI for editing existing footage: openings, music videos, drama scenes and short films. It never re-encodes, renders or overwrites your sources. It reads the rushes, proposes a cut sheet, waits for your approval, and only then writes a Final Cut Pro 7 XML timeline (`V1–V6`, `A1–A4`) that Premiere Pro imports, together with `ASS` / `SRT` subtitles and inspection boards.

![Dual-mode cut sheet, approval gate and 10-track Premiere XML pipeline](docs/assets/hero-pipeline.gif)

Works with Python 3.10+, FFmpeg and NumPy/Pillow. No Adobe app, network service or API key is needed to run the CLI — Premiere is only used to import `timeline.xml` and to export the director's manual edit back as XML.

---

## Why AI Cut Editor

- **Plan first, build only on approval.** Planning writes only `ai-cut/cut_sheet.csv`, `audio_sheet.csv`, `plan.json` and `analysis.json`. `build` refuses to run without `--approve`, and nothing renders during planning.
- **Two timing engines, one artifact.** `--mode music` cuts on RMS energy and beat peaks; `--mode dialogue` cuts on speech markers and adds J-cut / L-cut offsets of 0.3–0.5 s. Both produce the same editable cut sheet.
- **A 10-track standard map.** Every approved cut becomes `V1–V6` picture tracks and `A1–A4` audio tracks — source, adjustment layers, titles, subtitles, master audio, SFX, spare and a muted original.
- **Zero-slop cut guard.** Source edges are trimmed 0.2 s, forbidden frames live in `exclude_ranges.json`, cuts must keep ≥ 80 % hard boundaries, and faces are never overlapped or hidden behind a white flash — only a 4-frame 14 % black `dip` is allowed as an exception.
- **Directors can edit; you stay in sync.** After the director rolls cuts in Premiere and exports one sequence as Final Cut Pro XML, `sync-manual` reconciles `V3–V6` and `A4` to the new shots while `A1`/`A2` keep absolute time. Ambiguous edits are rejected, not guessed.
- **Frame-exact inspection boards for free.** Every build writes `06_Overview.jpg` (32 samples, first to last) and `07_Details*.jpg` with −2, −1, 0, +1 frames at every boundary, plus brightness flags (`WHITE`, `BLACK`, `LUMA JUMP`).
- **An agent skill by design.** `SKILL.md` describes the workflow, `references/formats.md` the I/O contract. Any coding agent can run the four steps from the CLI.

---

## Dual-mode comparison

| | `--mode music` | `--mode dialogue` |
|---|---|---|
| Timing source | 10 ms RMS envelope + beat / onset peaks | Speech markers from `markers.csv` (energy-gated activity is only a provisional fallback) |
| First pass | Section anchors at energy changes, then phrases that stretch in calm passages and tighten at high energy | Cuts on dialogue starts and SFX hits; holds and silences stay protected |
| Cut snapping | Nearest beat peak to the phrase target; one short accent insert per ~6 s | Picture cut offset from the audio boundary: J-cut (`−10f` at 24p ≈ 0.42 s, sound leads) or L-cut (`+10f`, picture leads) |
| Rhythm rules | Phrase length 1.1–3.6 s depending on energy; accents are extra short inserts | 3–4 s holds, 0.4 s bursts and 1 s silences outrank dialogue timing |
| A1 audio | One continuous soundtrack master at unity speed | Radio master or production sound with unbroken takes per line; offsets are stored per row |
| Output rows | `offset = 0`, `reason = open / beat / accent / pace` | `offset = −10 / +10`, `reason = J / L / beat / line` |
| Good for | Openings, MV, AMV, montage, trailers | Dialogue scenes, skits, shorts, promo with voice-over |

Both modes share the same review gate, cut guard, track map and QC boards. `cut_sheet.csv` is plain UTF-8 CSV: edit `src_in`, `src_out`, `transition`, `reason` or `offset` by hand, then build.

---

## Quickstart (CLI)

```bash
git clone https://github.com/cheapbutsimilar/ai-cut-editor.git
cd ai-cut-editor
python3 -m pip install -r scripts/requirements.txt   # NumPy + Pillow
# ffmpeg and ffprobe must be on PATH
```

**1. Plan (draft only — no video is rendered)**

```bash
# Music mode: RMS + beat snapping, 23.976 fps sequence, 89.5 s target
python3 scripts/ai_cut_editor.py plan --project-dir "PROJECT" --sources rushes \
    --mode music --audio "audio/song.wav" --fps 24000/1001 --duration 89.5

# Dialogue mode: radio master, 0.4 s J/L lead, default fps from the first source
python3 scripts/ai_cut_editor.py plan --project-dir "PROJECT" --mode dialogue --audio "radio.wav"

# Dialogue timing without a master audio track
python3 scripts/ai_cut_editor.py plan --project-dir "PROJECT" --mode dialogue --audio none --trim 0.2
```

**2. Review `ai-cut/cut_sheet.csv`** — the row order is the screen order; agree on the sensitive boundaries (timecode and reason). Re-plan with `--replan` if needed (existing drafts are archived to `draftNNN/`).

**3. Build with explicit approval**

```bash
python3 scripts/ai_cut_editor.py build --project-dir "PROJECT" --approve
```

Creates a new `ai-cut/vNNN/` with `timeline.xml`, `subtitles.ass`, `subtitles.srt`, inspection boards and — only after QC succeeds — `manifest.json`.

**4. Follow the director's edit**

```bash
python3 scripts/ai_cut_editor.py sync-manual --project-dir "PROJECT" --base v001 --xml "director.xml"
```

**5. Optional QC boards on a rendered master, and Premiere adjustment layers**

```bash
python3 scripts/ai_cut_editor.py boards --project-dir "PROJECT" --base v002 --preview "master.mp4"
python3 scripts/ai_cut_editor.py activate-di --project-dir "PROJECT" --prproj "import.prproj"
```

### Project layout

```text
PROJECT/
├─ rushes/…                source clips (scanned recursively; hidden folders skipped)
├─ audio/…                 music or dialogue master
├─ exclude_ranges.json     optional: forbidden source-frame ranges
├─ markers.csv             optional: dialogue / sfx / beat / hold / silence / title / subtitle
└─ ai-cut/
   ├─ cut_sheet.csv        the approval artifact
   ├─ audio_sheet.csv      A1 proposal and real source ranges
   ├─ plan.json            media signatures, safe windows, markers, warnings
   ├─ analysis.json        10 ms RMS, beats, passes, audio boundaries
   └─ v001/
      ├─ timeline.xml      Final Cut Pro 7 xmeml — V1–V6 + A1–A4
      ├─ subtitles.ass · subtitles.srt
      ├─ ai-cut-V3.png · ai-cut-V4.png   (transparent adjustment stills)
      ├─ 06_Overview.jpg · 07_Details*.jpg · board_index.json
      └─ manifest.json     commit marker, written last
```

### Optional inputs

`exclude_ranges.json` — source-frame `[IN, OUT)` ranges that must never be used (first frame is 0, OUT is exclusive):

```json
{
  "rushes/a.mp4": [[15, 24], [61, 68]],
  "rushes/b.mov": [[0, 120]]
}
```

`markers.csv` — sequence-frame markers (start and end are half-open; end before the subtitle trim):

```csv
start,end,kind,text,source,src_in
0,48,title,First cut,,
12,72,dialogue,Let's go.,,
79,91,sfx,door close,audio/door.wav,0
96,120,silence,,,
120,168,dialogue,You hear that?,rushes/a.mp4,12
```

### Use as an agent skill

Copy this folder into your agent's skills directory. `SKILL.md` is the workflow the agent follows (ingest → time design → approval → Premiere assembly → QC), `references/formats.md` is the full I/O contract, and `agents/openai.yaml` holds the interface metadata. The CLI and tests are the same either way.

---

## Zero-Slop Cut Guard

![Forbidden frames, 0.2s safety handles, transition guard and 80% hard cut floor](docs/assets/boundary-guard.gif)

- **0.2 s edge trim.** Both ends of every clip are excluded by default (5 frames at 24p, 6 at 30p).
- **Blacklisted frames never reach the timeline.** `exclude_ranges.json` is checked at plan, build and resync. Exclusions are re-read live: deleting or relaxing the file later does not unlock shots in an already approved sheet — re-plan intentionally instead.
- **Safety handles are reported, not assumed.** Each row carries `safe_head` and `safe_tail` — the frames left between the cut's IN/OUT and the nearest exclusion or trim. Handles that would touch a forbidden range fail the build.
- **Hard cuts by default.** At least 80 % of boundaries must be `cut`. The only exception is `transition=dip`: a 4-frame, 14 % black overlay applied on the incoming boundary (needs both sides ≥ 6 frames). Faces are never overlapped and there is no white flash.
- **Ambiguity is rejected.** Reordering, adding or deleting shots, speed changes, extra transitions and keyframes outside the new source span all stop `sync-manual` instead of being guessed.
- **Brightness flags are review hints.** `06_Overview` / `07_Details` mark frames that are ≥ 95 % white or black, and boundaries whose mean luma jumps by 64/255 or more (`LUMA JUMP`). Check the suspect area for 1–2 s with sound.

## Director Resync & ±2-frame Inspection Boards

![Director XML resync and 06_Overview / 07_Details boards](docs/assets/resync-boards.gif)

The director edits **one sequence** in Premiere and exports it as **Final Cut Pro XML**. `sync-manual --base v001 --xml director.xml` keeps the director's XML tree (including filters) and rebuilds a new version `vNNN/`:

- **V1/V2** carry the director's roll / move edits as exported.
- **V3** (per-cut adjustment stills) and **A4** (muted original) follow the new shot spans; **V4** (global adjustment still) follows the whole sequence length.
- **V5** titles and dips stay anchored to cut boundaries; **V6** subtitle start/end items follow a boundary they touch (or keep their gap to a boundary within 0.5 s).
- **A1 / A2** keep absolute time — subtitles that were near a boundary are re-checked against the voice after the roll.
- `sync_report.json` lists every changed cut (`old` → `new` frames) and the track counts. `--captions corrected.ass|srt` transfers plain wording edits only; timing stays cut-relative.
- Every build and resync also writes the inspection boards: `06_Overview.jpg` (32 samples from first to last frame) and `07_Details*.jpg` (8 boundaries per page, each showing **−2, −1, 0, +1** frames around the cut, source frame numbers, and brightness flags).

---

## Standard track map

| Track | Content | Follows |
|---|---|---|
| `V1` / `V2` | Approved source shots, alternating per cut | The approved cut sheet / director's XML |
| `V3` | Per-cut adjustment still (`ai-cut-V3.png`, transparent PNG) | Each shot's span |
| `V4` | Global adjustment still (`ai-cut-V4.png`, transparent PNG) | Whole sequence length |
| `V5` | Titles and 4-frame `dip` overlays (`ai-cut-dip.png`, 14 % black) | Boundary-anchored; title/dip within 0.5 s of a boundary keeps its offset |
| `V6` | Subtitles as XML Text generators (ASS/SRT provided as sidecars) | Start/end follow touching boundaries; ends 0.1 s before speech |
| `A1` | Music master, or radio dialogue / production sound with unbroken takes | Absolute time (locked) |
| `A2` | SFX hits from `markers.csv` | Absolute time |
| `A3` | Spare track | — |
| `A4` | Muted original source audio (disabled in the XML) | Each shot's span |

`build` creates `timeline.xml` as FCP 7 `xmeml` with local absolute file URIs. `V3`/`V4` are length-only transparent stills; for real native adjustment layers, import the XML into Premiere, save the project, then run `activate-di --prproj` to write a `*.adjustments.prproj` copy with the master flags enabled (Lumetri values are never invented). Subtitles are never burned in — if a Premiere build drops `V6` Text generators on import, import `subtitles.srt` as a caption track and disable `V6`.

---

## Requirements

- Python 3.10 or newer
- FFmpeg and FFprobe on `PATH` (CFR sources; 23.976 / 29.97 / 59.94 and integer rates supported)
- Python packages: `numpy>=1.23`, `Pillow>=10.1` (`scripts/requirements.txt`)
- No Adobe app, network service or API key for the CLI. Premiere Pro is only needed to import `timeline.xml` and to export the director's Final Cut Pro XML.

Run the regression suite (synthetic media, temporary projects, Premiere not required):

```bash
python3 -B -m unittest discover -s tests -v   # 49 tests
```

Repository layout: `SKILL.md` · `references/formats.md` · `scripts/` (CLI and modules) · `tests/` · `agents/openai.yaml` · `docs/assets/` (demo GIFs).

## License

MIT — see [LICENSE](LICENSE).
