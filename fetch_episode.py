"""Download the audio of one podcast episode, given its Apple Podcasts link."""

import argparse
import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

LOOKUP_URL = "https://itunes.apple.com/lookup"
USER_AGENT = "Mozilla/5.0 (podcast-transcriber)"


def http_get(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(request, timeout=60)


def parse_apple_link(link):
    """Return (podcast_id, episode_id, country); episode_id may be None."""
    parts = urllib.parse.urlparse(link)
    podcast = re.search(r"/id(\d+)", parts.path)
    if not podcast:
        sys.exit("No podcast id (idNNNN) found in the link.")
    country = re.match(r"/([a-z]{2})/", parts.path)
    episode_id = urllib.parse.parse_qs(parts.query).get("i", [None])[0]
    return podcast.group(1), episode_id, country.group(1) if country else "us"


def lookup(podcast_id, episode_id, country):
    """Return (feed_url, episode_guid, episode_title) from the iTunes API."""
    query = urllib.parse.urlencode(
        {"id": podcast_id, "country": country, "entity": "podcastEpisode", "limit": 200}
    )
    with http_get(f"{LOOKUP_URL}?{query}") as response:
        results = json.load(response)["results"]
    feed_url = next((r["feedUrl"] for r in results if r.get("feedUrl")), None)
    if not feed_url:
        sys.exit("The iTunes lookup returned no feedUrl.")
    for item in results:
        if episode_id and str(item.get("trackId")) == episode_id:
            return feed_url, item.get("episodeGuid"), item.get("trackName")
    return feed_url, None, None


def normalize(text):
    """Fold case and punctuation so that titles can be compared."""
    text = unicodedata.normalize("NFKD", text.replace("ı", "i").replace("İ", "i"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\W+", " ", text.lower()).strip()


def find_episode(feed_url, guid, title):
    """Return (title, audio_url); exit with candidates unless exactly one matches."""
    with http_get(feed_url) as response:
        items = ET.fromstring(response.read()).findall("./channel/item")

    matches = [i for i in items if guid and (i.findtext("guid") or "").strip() == guid]
    if not matches and title:
        wanted = normalize(title)
        matches = [i for i in items if wanted in normalize(i.findtext("title") or "")]

    if len(matches) != 1:
        print(f"{len(matches)} matching episodes. Episodes in the feed:", file=sys.stderr)
        for item in matches or items:
            print(f"  - {item.findtext('title')}", file=sys.stderr)
        sys.exit("Episode is ambiguous; pass --title with the exact name.")

    enclosure = matches[0].find("enclosure")
    if enclosure is None or not enclosure.get("url"):
        sys.exit("The episode has no enclosure in the feed.")
    return matches[0].findtext("title"), enclosure.get("url")


def download(url, target):
    """Stream to a .part file so that an interrupted download is never reused."""
    partial = target.with_suffix(target.suffix + ".part")
    with http_get(url) as response, open(partial, "wb") as out:
        expected = int(response.headers.get("Content-Length") or 0)
        while chunk := response.read(1 << 20):
            out.write(chunk)
    size = partial.stat().st_size
    if expected and size != expected:
        sys.exit(f"Incomplete download: {size} of {expected} bytes.")
    partial.replace(target)
    return size


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("link", help="Apple Podcasts link")
    parser.add_argument("--title", help="episode title, if the link has no ?i= id")
    parser.add_argument("--out", type=Path, default=Path("audio"))
    args = parser.parse_args()

    podcast_id, episode_id, country = parse_apple_link(args.link)
    feed_url, guid, title = lookup(podcast_id, episode_id, country)
    title, audio_url = find_episode(feed_url, guid, args.title or title)
    print(f"Feed:    {feed_url}\nEpisode: {title}")

    extension = Path(urllib.parse.unquote(audio_url).split("?")[0]).suffix or ".mp3"
    slug = normalize(title).replace(" ", "-")[:80]
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{slug}{extension}"
    if target.exists():
        print(f"Already downloaded: {target}")
        return
    size = download(audio_url, target)
    print(f"Saved:   {target} ({size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
