# turkish-transcriber

Transcribe Turkish podcasts and videos to text and SRT subtitles, locally with
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) (`large-v3-turbo`).
No GPU is needed. Audio is not uploaded anywhere.

## Setup

Requires Windows, Python 3.12 and [ffmpeg](https://ffmpeg.org/) on the `PATH`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The first run downloads the model (about 1.6 GB).

## Usage

Download a podcast episode from its Apple Podcasts link:

```powershell
.\.venv\Scripts\python.exe fetch_episode.py "<Apple Podcasts link>"
```

Transcribe an audio or video file:

```powershell
# Check the quality on the first two minutes
.\.venv\Scripts\python.exe transcribe.py audio\episode.mp3 --preview 120 --out output\preview

# Transcribe everything
.\.venv\Scripts\python.exe transcribe.py audio\episode.mp3

# Continue the same file after an interruption
.\.venv\Scripts\python.exe transcribe.py audio\episode.mp3 --resume
```

Follow the progress, pause and resume at <http://localhost:8765>:

```powershell
.\.venv\Scripts\python.exe server.py
```

## Output

Files are written to `output/`:

| File | Content |
|---|---|
| `transkript.txt` | Plain text in paragraphs |
| `transkript.srt` | Subtitles with timestamps |
| `low_confidence.tsv` | Words the model was unsure about, for manual review |
| `segments.jsonl` | Raw segments with word timestamps, used by `--resume` |

Names and technical terms are often misheard, so review the text before you publish it.
