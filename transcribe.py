"""Transcribe an audio file with faster-whisper into transkript.txt and transkript.srt."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel

# Paragraph rules: break at a sentence end after a pause or once long enough.
PARAGRAPH_PAUSE = 1.0
PARAGRAPH_CHARS = 600
# Subtitle cue limits.
CUE_CHARS = 84
CUE_SECONDS = 6.0
# Words below this probability go to the review list.
LOW_CONFIDENCE = 0.5
SAMPLE_RATE = 16000


def load_audio(source, seconds=None):
    """Decode to 16 kHz mono float32 with ffmpeg.

    faster-whisper 1.2.1 cannot decode files itself with PyAV 19.
    """
    limit = ["-t", str(seconds)] if seconds else []
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(source), *limit,
         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
        check=True, stdout=subprocess.PIPE,
    )
    return np.frombuffer(result.stdout, np.int16).astype(np.float32) / 32768.0


def format_time(seconds, separator=","):
    ms = round(seconds * 1000)
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    secs, ms = divmod(ms, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02}{separator}{ms:03}"


def ends_sentence(text):
    return text.rstrip().endswith((".", "?", "!", "…"))


def build_paragraphs(segments):
    paragraphs, current, previous_end = [], "", None
    for segment in segments:
        pause = segment["start"] - previous_end if previous_end is not None else 0
        if current and ends_sentence(current) and (
            pause >= PARAGRAPH_PAUSE or len(current) >= PARAGRAPH_CHARS
        ):
            paragraphs.append(current)
            current = ""
        current = f"{current} {segment['text'].strip()}".strip()
        previous_end = segment["end"]
    if current:
        paragraphs.append(current)
    return paragraphs


def build_cues(segments):
    """Split segments into short subtitle cues along word boundaries."""
    cues = []
    for segment in segments:
        cue = []
        for word in segment["words"]:
            if cue:
                length = sum(len(w["word"]) for w in cue) + len(word["word"])
                if length > CUE_CHARS or word["end"] - cue[0]["start"] > CUE_SECONDS:
                    cues.append(cue)
                    cue = []
            cue.append(word)
        if cue:
            cues.append(cue)
    return [
        (cue[0]["start"], cue[-1]["end"], "".join(w["word"] for w in cue).strip())
        for cue in cues
    ]


def write_outputs(segments, out):
    text = "\n\n".join(build_paragraphs(segments)) + "\n"
    (out / "transkript.txt").write_text(text, encoding="utf-8")

    srt = "\n".join(
        f"{number}\n{format_time(start)} --> {format_time(end)}\n{line}\n"
        for number, (start, end, line) in enumerate(build_cues(segments), 1)
    )
    (out / "transkript.srt").write_text(srt, encoding="utf-8")

    # Raw material for the manual review of names and terms.
    rows = [
        f"{format_time(w['start'], '.')}\t{w['probability']:.2f}\t{w['word'].strip()}\t{s['text'].strip()}"
        for s in segments for w in s["words"] if w["probability"] < LOW_CONFIDENCE
    ]
    (out / "low_confidence.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")


def load_finished(out):
    """Return the segments saved by an interrupted run."""
    log = out / "segments.jsonl"
    if not log.exists():
        return []
    # The text after the last newline is a record cut off by the interruption.
    lines = log.read_text(encoding="utf-8").split("\n")[:-1]
    return [json.loads(line) for line in lines if line]


def transcribe(audio, args):
    segments = load_finished(args.out) if args.resume else []
    offset = segments[-1]["end"] if segments else 0.0
    duration = len(audio) / SAMPLE_RATE
    if segments:
        print(f"Resuming at {format_time(offset, '.')}", flush=True)
    print(f"Loading model {args.model} ({args.device}, {args.compute_type})", flush=True)
    model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type)
    started = time.time()
    stream, _ = model.transcribe(
        audio[int(offset * SAMPLE_RATE):],
        language=args.language,
        vad_filter=True,
        word_timestamps=True,
        # Avoids repetition loops carrying over in long recordings.
        condition_on_previous_text=False,
    )
    # Read by server.py to show progress.
    status = {"title": args.audio.stem, "duration": duration,
              "started": started, "pid": os.getpid()}
    (args.out / "status.json").write_text(
        json.dumps(status, ensure_ascii=False), encoding="utf-8")
    # Each segment is saved at once, so a crash does not lose finished work.
    with open(args.out / "segments.jsonl", "w", encoding="utf-8") as log:
        for record in segments:
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
        log.flush()
        for segment in stream:
            record = {
                "start": segment.start + offset,
                "end": segment.end + offset,
                "text": segment.text,
                "words": [
                    {"start": w.start + offset, "end": w.end + offset, "word": w.word,
                     "probability": round(w.probability, 3)}
                    for w in segment.words
                ],
            }
            segments.append(record)
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
            log.flush()
            print(f"[{format_time(record['end'], '.')} / {format_time(duration, '.')}]"
                  f"{segment.text}", flush=True)
    elapsed = time.time() - started
    print(f"Done: {duration - offset:.0f} s of audio in {elapsed:.0f} s", flush=True)
    return segments


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("--out", type=Path, default=Path("output"))
    parser.add_argument("--preview", type=float, metavar="SECONDS",
                        help="transcribe only the first SECONDS")
    parser.add_argument("--resume", action="store_true",
                        help="continue an interrupted run of the same file")
    parser.add_argument("--model", default="large-v3-turbo")
    parser.add_argument("--language", default="tr")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute-type", default="int8")
    args = parser.parse_args()

    if not args.audio.is_file():
        sys.exit(f"File not found: {args.audio}")
    args.out.mkdir(parents=True, exist_ok=True)

    segments = transcribe(load_audio(args.audio, args.preview), args)
    write_outputs(segments, args.out)
    print(f"Written to {args.out}")


if __name__ == "__main__":
    main()
