"""Load ``talks-src/<slug>/talk.yaml`` (docs/SPEC.md section 1.2)."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .patches import PatchSpec
from .manifest import dropbox_download_format
from .youtube import BEFORE_START, YouTubeSpec

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
UUID_RE = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$")
YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
DOWNLOAD_FORMATS = ("pdf", "pptx", "key")
# URL characters RFC 3986 allows, ASCII only: PDF link targets must be ASCII.
LINK_URL_RE = re.compile(r"^https://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")
HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")

LABEL_ILLEGAL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")


def link_label(label) -> bool:
    """A non-blank label without control characters (they break the PowerPoint XML)."""
    return isinstance(label, str) and bool(label.strip()) and not LABEL_ILLEGAL_RE.search(label)


def https_url(url) -> bool:
    """An absolute https:// URL with a host name and no user info (SPEC 1.2 links)."""
    from urllib.parse import urlsplit

    if not isinstance(url, str) or not LINK_URL_RE.match(url):
        return False
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # raises ValueError for a malformed or out-of-range port
    except ValueError:
        return False
    return parts.scheme == "https" and bool(host) and bool(HOST_RE.match(host)) and "@" not in parts.netloc


class TalkError(ValueError):
    pass


@dataclass(frozen=True)
class LinkSpec:
    """A clickable area on a slide (a QR code, a printed address), SPEC 1.2."""

    slide: str
    rect: tuple[int, int, int, int]
    url: str
    label: str


@dataclass
class Talk:
    path: Path
    slug: str
    title: str
    subtitle: str
    speaker: str
    venue_note: str
    updated: str
    media_base: str
    loop: bool
    spans: str
    max_scale: float
    youtube: list[YouTubeSpec] = field(default_factory=list)
    patches: list[PatchSpec] = field(default_factory=list)
    changelog: list[dict] = field(default_factory=list)
    # Slide UUID -> title, where the title derived from the slide's text is wrong.
    titles: dict[str, str] = field(default_factory=dict)
    # Downloadable copies offered on the talk page, in this order.
    downloads: list[str] = field(default_factory=list)
    download_links: list[dict] = field(default_factory=list)
    # Outgoing slide UUID -> Magic Move duration in seconds (the next slide's
    # first state glides the shared video into place; SPEC 1.2 and 3.2).
    magic_move: dict[str, float] = field(default_factory=dict)
    # Clickable areas on slides, in reading order (SPEC 1.2).
    links: list[LinkSpec] = field(default_factory=list)
    collection: str = ""


def _date(value, what: str) -> str:
    if isinstance(value, dt.date):
        return value.isoformat()
    text = str(value)
    try:
        dt.date.fromisoformat(text)
    except ValueError as exc:
        raise TalkError(f"{what}: not an ISO date: {text!r}") from exc
    return text


def _str(data: dict, key: str, required: bool = True) -> str:
    value = data.get(key)
    if value is None:
        if required:
            raise TalkError(f"talk.yaml: missing {key}")
        return ""
    if not isinstance(value, str):
        raise TalkError(f"talk.yaml: {key} must be a string")
    return value.strip()


def load_talk(path: Path) -> Talk:
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TalkError("talk.yaml: top level must be a mapping")
    slug = _str(data, "slug")
    if not SLUG_RE.match(slug):
        raise TalkError(f"talk.yaml: bad slug {slug!r}")
    media_base = _str(data, "media_base")
    want = f"https://media.comphy-lab.org/talks/{slug}/"
    if media_base != want:
        raise TalkError(f"talk.yaml: media_base must be {want}")
    video = data.get("video") or {}
    youtube = []
    for i, y in enumerate(data.get("youtube") or []):
        where = f"talk.yaml youtube[{i}]"
        if not UUID_RE.match(str(y.get("slide", ""))):
            raise TalkError(f"{where}: slide must be a Keynote slide UUID")
        if not YOUTUBE_ID_RE.match(str(y.get("id", ""))):
            raise TalkError(f"{where}: bad YouTube id")
        start, end = float(y.get("start", 0)), float(y.get("end", 0))
        if not 0 <= start < end:
            raise TalkError(f"{where}: need 0 <= start < end")
        rect = y.get("rect")
        if rect is not None:
            if not (isinstance(rect, list) and len(rect) == 4):
                raise TalkError(f"{where}: rect must be [x, y, w, h] or null")
            rect = tuple(int(round(float(v))) for v in rect)
        before_start = str(y.get("before_start") or "poster")
        if before_start not in BEFORE_START:
            raise TalkError(f"{where}: before_start must be one of {', '.join(BEFORE_START)}")
        youtube.append(
            YouTubeSpec(
                slide=str(y["slide"]),
                movie=str(y.get("movie") or ""),
                id=str(y["id"]),
                start=start,
                end=end,
                title=str(y.get("title") or ""),
                credit=str(y.get("credit") or ""),
                rect=rect,
                before_start=before_start,
            )
        )
        if not youtube[-1].movie:
            raise TalkError(f"{where}: movie (file-name prefix) is required")
    patches = []
    for i, p in enumerate(data.get("patches") or []):
        where = f"talk.yaml patches[{i}]"
        if not UUID_RE.match(str(p.get("slide", ""))):
            raise TalkError(f"{where}: slide must be a Keynote slide UUID")
        find, replace = p.get("find"), p.get("replace")
        if not isinstance(find, str) or not find.strip():
            raise TalkError(f"{where}: find must be non-empty text")
        if not isinstance(replace, str) or not replace.strip():
            raise TalkError(f"{where}: replace must be non-empty text")
        patches.append(PatchSpec(slide=str(p["slide"]), find=find.strip(), replace=replace.strip(), doi=p.get("doi")))
    titles: dict[str, str] = {}
    raw_titles = data.get("titles") or {}
    if not isinstance(raw_titles, dict):
        raise TalkError("talk.yaml: titles must map slide UUIDs to text")
    for sid, title in raw_titles.items():
        if not UUID_RE.match(str(sid)):
            raise TalkError(f"talk.yaml titles: {sid!r} is not a Keynote slide UUID")
        if not isinstance(title, str) or not title.strip():
            raise TalkError(f"talk.yaml titles[{sid}]: title must be non-empty text")
        titles[str(sid)] = title.strip()
    magic_move: dict[str, float] = {}
    raw_mm = data.get("magic_move") or []
    if not isinstance(raw_mm, list):
        raise TalkError("talk.yaml: magic_move must be a list of {slide, duration}")
    for i, e in enumerate(raw_mm):
        where = f"talk.yaml magic_move[{i}]"
        if not isinstance(e, dict) or not UUID_RE.match(str(e.get("slide", ""))):
            raise TalkError(f"{where}: slide must be the outgoing slide's Keynote UUID")
        try:
            duration = float(e.get("duration"))
        except (TypeError, ValueError) as exc:
            raise TalkError(f"{where}: duration must be a number of seconds") from exc
        if not 0 < duration <= 5:
            raise TalkError(f"{where}: duration must be in (0, 5] seconds")
        if str(e["slide"]) in magic_move:
            raise TalkError(f"{where}: slide listed twice")
        magic_move[str(e["slide"])] = duration
    links = []
    raw_links = data.get("links", [])
    if not isinstance(raw_links, list):
        raise TalkError("talk.yaml: links must be a list of {slide, rect, url, label}")
    for i, ln in enumerate(raw_links):
        where = f"talk.yaml links[{i}]"
        if not isinstance(ln, dict) or set(ln) != {"slide", "rect", "url", "label"}:
            raise TalkError(f"{where}: needs exactly slide, rect, url and label")
        if not UUID_RE.match(str(ln["slide"])):
            raise TalkError(f"{where}: slide must be a Keynote slide UUID")
        rect = ln["rect"]
        if not (isinstance(rect, list) and len(rect) == 4 and all(type(v) is int for v in rect)):
            raise TalkError(f"{where}: rect must be [x, y, w, h] in whole canvas pixels")
        x, y, w, h = rect
        if not (w > 0 and h > 0 and x >= 0 and y >= 0 and x + w <= 1920 and y + h <= 1080):
            raise TalkError(f"{where}: rect must be non-empty and inside the 1920 x 1080 canvas")
        url, label = ln["url"], ln["label"]
        if not https_url(url):
            raise TalkError(f"{where}: url must be an https:// address with a host name")
        if not link_label(label):
            raise TalkError(f"{where}: label must be non-empty text without control characters")
        links.append(LinkSpec(slide=str(ln["slide"]), rect=(x, y, w, h), url=url, label=label.strip()))
    changelog = []
    for i, c in enumerate(data.get("changelog") or []):
        changelog.append({"date": _date(c.get("date"), f"changelog[{i}]"), "note": str(c.get("note") or "").strip()})
    raw_downloads = data.get("downloads") or []
    if not isinstance(raw_downloads, list):
        raise TalkError("talk.yaml: downloads must be a list of formats or Dropbox download entries")
    download_links = []
    if raw_downloads and all(isinstance(d, dict) for d in raw_downloads):
        for d in raw_downloads:
            if (set(d) != {"format", "url", "bytes"} or d["format"] not in DOWNLOAD_FORMATS
                    or dropbox_download_format(d["url"]) != d["format"]
                    or type(d["bytes"]) is not int or not 0 < d["bytes"] <= 2**53 - 1):
                raise TalkError("talk.yaml: downloads need a matching Dropbox dl=1 URL and positive integer bytes")
            download_links.append(dict(d))
        downloads = [d["format"] for d in download_links]
    elif all(isinstance(d, str) for d in raw_downloads):
        downloads = raw_downloads
    else:
        raise TalkError("talk.yaml: downloads must be all formats or all Dropbox download entries")
    bad = [d for d in downloads if d not in DOWNLOAD_FORMATS]
    if bad or len(set(downloads)) != len(downloads):
        raise TalkError(f"talk.yaml: downloads must be distinct values from {', '.join(DOWNLOAD_FORMATS)}")
    max_scale = float(video.get("max_scale", 2.0))
    if not 0 < max_scale <= 8:
        raise TalkError("talk.yaml: video.max_scale out of range")
    return Talk(
        path=path,
        slug=slug,
        title=_str(data, "title"),
        subtitle=_str(data, "subtitle", required=False),
        speaker=_str(data, "speaker"),
        venue_note=_str(data, "venue_note", required=False),
        collection=_str(data, "collection", required=False),
        updated=_date(data.get("updated"), "updated"),
        media_base=media_base,
        loop=bool(video.get("loop", True)),
        spans=str(video.get("spans", "auto")),
        max_scale=max_scale,
        youtube=youtube,
        patches=patches,
        changelog=changelog,
        titles=titles,
        downloads=list(downloads),
        download_links=download_links,
        magic_move=magic_move,
        links=links,
    )
