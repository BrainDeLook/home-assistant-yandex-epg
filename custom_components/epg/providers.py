"""Russian TV schedules. Keep the original HA channel keys across providers."""
import gzip
import io
import json
from datetime import datetime
from urllib.parse import urljoin

from defusedxml.ElementTree import iterparse

# Legacy key -> display name, Yandex family slug, Open-EPG XMLTV ID
CHANNELS = {
    "rossiya 1.ru": ("Россия 1", "rossiya-1-31", "Rossia1.ru"),
    "pervyj kanal hd.ru": ("Первый канал HD", "pervyy-hd-763", "PervyjKanal.ru"),
    "rossiya 24.ru": ("Россия‑24", None, "Rossia24.ru"),
    "sts.ru": ("СТС", "sts-8", "STS.ru"),
    "pervyj kanal.ru": ("Первый канал", "pervyy-16", "PervyjKanal.ru"),
    "ntv.ru": ("НТВ", "ntv-11", "ntv.ru"),
    "tnt.ru": ("ТНТ", "tnt-33", "tnt.ru"),
    "match tv.ru": ("Матч ТВ", "match-tv-49", "MatchTV.ru"),
    "rossiya k.ru": ("Россия К", "kultura-14", "RossiaK.ru"),
    "karusel.ru": ("Карусель", "karusel-20", "Karusel.ru"),
    "ren.ru": ("РЕН ТВ", "ren-30", "ren.ru"),
    "domashnij.ru": ("Домашний", "domashniy-5", "Domashnij.ru"),
    "pyatyj kanal.ru": ("Пятый канал", "pyatyy-kanal-12", "PiatyjKanal.ru"),
    "zvezda.ru": ("Звезда", "zvezda-15", "Zvezda.ru"),
    "mir.ru": ("Мир", "mir-54", "Mir.ru"),
    "muz tv.ru": ("Муз ТВ", "muz-tv-55", "MuzTV.ru"),
    "spas.ru": ("Спас", "spas-52", "Spas.ru"),
}
OPEN_URL = "https://www.open-epg.com/files/russia.xml.gz"


def programme(start, stop, title, desc, subtitle):
    if not title or not start.tzinfo or not stop.tzinfo or stop <= start:
        raise ValueError("Invalid programme")
    return dict(start=start.timestamp(), end=stop.timestamp(), title=title,
                desc=desc or "", sub_title=subtitle or "")


def yandex(html: str, slug: str) -> dict:
    _, marker, raw = html.partition("window.__INITIAL_STATE__ = ")
    if not marker:
        raise ValueError("Yandex schedule missing")
    data = json.JSONDecoder().raw_decode(raw.lstrip())[0]["channel"]
    channel = data["channel"]
    if str(channel["familyId"]) != slug.rsplit("-", 1)[1]:
        raise ValueError("Wrong Yandex channel")
    logo = channel.get("logo") or {}
    icon = logo.get("original", {}).get("src")
    content = data.get("channelContentId")
    rows = []
    for event in data["schedule"]["events"]:
        episode = event.get("episode") or {}
        info = event.get("program") or {}
        item = programme(datetime.fromisoformat(event["start"]),
                         datetime.fromisoformat(event["finish"]), event["title"],
                         episode.get("description") or info.get("description"),
                         event.get("episodeTitle") if event.get("episodeTitle") != event["title"] else "")
        item["category"] = (info.get("type") or {}).get("name")
        images = info.get("images") or []
        if images and isinstance(images[0], dict):
            src = (images[0].get("original") or {}).get("src")
            if src:
                item["image"] = urljoin("https://tv.yandex.ru", src)
        rows.append(item)
    if not rows:
        raise ValueError("No broadcasts")
    return dict(rows=rows, icon=urljoin("https://tv.yandex.ru", icon) if icon else None,
                link=f"https://hd.kinopoisk.ru/channels?openedChannelId={content}" if content else None)


def open_epg(blob: bytes, ids: set[str]) -> dict:
    """Parse only selected stations, releasing each XMLTV node immediately."""
    result = {key: {"rows": [], "icon": None} for key in ids}
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as stream:
        parser = iterparse(stream, events=("start", "end"))
        _, root = next(parser)
        for action, node in parser:
            if action != "end" or node.tag not in ("channel", "programme"):
                continue
            key = node.get("channel") or node.get("id")
            if key in ids:
                icon = node.find("icon")
                if node.tag == "channel":
                    if icon is not None:
                        result[key]["icon"] = icon.get("src")
                elif node.findtext("title"):
                    fmt = "%Y%m%d%H%M%S %z"
                    row = programme(datetime.strptime(node.attrib["start"], fmt),
                                    datetime.strptime(node.attrib["stop"], fmt),
                                    node.findtext("title"), node.findtext("desc"),
                                    node.findtext("sub-title"))
                    if icon is not None:
                        row["image"] = icon.get("src")
                    result[key]["rows"].append(row)
            node.clear()
            root.clear()
    return result


def active(cache, key, now):
    for source, station in (("yandex", key), ("open_epg", CHANNELS[key][2])):
        guide = cache.get(source, {}).get(station)
        if guide:
            for index, row in enumerate(guide["rows"]):
                if row["start"] <= now < row["end"]:
                    return source, guide, index
    return None
