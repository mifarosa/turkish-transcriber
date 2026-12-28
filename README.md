# turkish-transcriber

Transcribe Turkish podcasts and videos to text and SRT subtitles, locally with
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) (`large-v3-turbo`).
No GPU is needed. Audio is not uploaded anywhere.

## Setup

Requires Windows, Python 3.12 and [ffmpeg](https://ffmpeg.org/) on the `PATH`.
YouTube links also need [Node.js](https://nodejs.org/).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

The first run downloads the model (about 1.6 GB).

## Usage

```powershell
.\.venv\Scripts\python.exe server.py
```

Open <http://localhost:8765> and add an Apple Podcasts link, a link to a video
(YouTube or another site that [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports),
or a video or audio file from your computer. Jobs run one at a time.

You can follow the text live, pause, stop and continue a job, and download the
result as TXT or SRT. Earlier transcripts stay in the list on the left. A job that
was interrupted continues where it stopped when the server starts again.

The page is available in Turkish, English and Chinese, with a light and a dark theme.
Speech recognition itself is set to Turkish.

Only download content that you are allowed to use.

### Command line

```powershell
# Download a podcast episode
.\.venv\Scripts\python.exe fetch_episode.py "<Apple Podcasts link>"

# Check the quality on the first two minutes, then transcribe everything
.\.venv\Scripts\python.exe transcribe.py audio\episode.mp3 --preview 120 --out output\preview
.\.venv\Scripts\python.exe transcribe.py audio\episode.mp3
```

## Output

Each job has its own folder in `jobs/`:

| File | Content |
|---|---|
| `transkript.txt` | Plain text in paragraphs |
| `transkript.srt` | Subtitles with timestamps |
| `low_confidence.tsv` | Words the model was unsure about, for manual review |
| `segments.jsonl` | Raw segments with word timestamps, used to continue a job |

Names and technical terms are often misheard, so review the text before you publish it.
