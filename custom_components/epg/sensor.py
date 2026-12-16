"""One coordinator per entry. Poll the clock locally, cache both providers."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from math import ceil
from xml.etree.ElementTree import ParseError
from zlib import error as ZlibError

import aiohttp
from homeassistant.components.sensor import SensorEntity
from homeassistant.core import SupportsResponse
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import DOMAIN
from .providers import CHANNELS, OPEN_URL, active, open_epg, yandex

_LOGGER = logging.getLogger(__name__)
ERRORS = (aiohttp.ClientError, OSError, ValueError, KeyError, TypeError, AttributeError,
          IndexError, EOFError, ParseError, ZlibError)


class Schedule(DataUpdateCoordinator):
    def __init__(self, hass, entry):
        super().__init__(hass, _LOGGER, name=f"epg {entry.entry_id}", config_entry=entry,
                         update_interval=timedelta(minutes=1))
        self.options = {**entry.data, **entry.options}
        self.keys = self.options["selected_channels"]
        self.region = self.options.get("region", 213)
        self.store = Store(hass, 1, f"epg.guide_{entry.entry_id}")
        self.cache = {}
        self.retry = {}
        self.session = async_get_clientsession(hass)
        self.lock = asyncio.Lock()

    async def _async_setup(self):
        saved = await self.store.async_load()
        if saved and saved["region"] == self.region:
            self.cache = saved

    async def fetch_yandex(self, key, day):
        slug = CHANNELS[key][1]
        url = f"https://tv.yandex.ru/{self.region}/channel/{slug}?date={day}"
        async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as response:
            response.raise_for_status()
            html = await response.text(encoding="utf-8")
        return await self.hass.async_add_executor_job(yandex, html, slug)

    async def refresh(self, force=False):
        async with self.lock:
            now = time.time()
            today = dt_util.now().date()
            self.cache["region"] = self.region
            guides = self.cache.setdefault("yandex", {})
            changed = False
            for key in self.keys:
                if not CHANNELS[key][1]:
                    continue
                old = guides.get(key, {})
                if not force and now < self.retry.get(key, old.get("next", 0)):
                    continue
                rows = {r["start"]: r for r in old.get("rows", []) if r["end"] > now}
                success = True
                # Broadcast days start before dawn and may cross midnight.
                days = [today, today + timedelta(days=1)]
                if dt_util.now().hour < 6 and not any(r["start"] <= now for r in rows.values()):
                    days.insert(0, today - timedelta(days=1))
                for day in days:
                    try:
                        data = await self.fetch_yandex(key, day)
                    except ERRORS as err:
                        _LOGGER.warning("Yandex %s %s: %s", key, day, err)
                        success = False
                        break
                    # Replace the entire broadcast window if times changed.
                    first = data["rows"][0]["start"]
                    last = data["rows"][-1]["end"]
                    rows = {t: r for t, r in rows.items() if r["end"] <= first or t >= last}
                    rows.update((r["start"], r) for r in data["rows"] if r["end"] > now)
                    guides[key] = dict(data, rows=sorted(rows.values(), key=lambda r: r["start"]),
                                       next=now + 4 * 3600)
                    changed = True
                if not success or not any(r["start"] <= now < r["end"] for r in rows.values()):
                    self.retry[key] = now + 1800
                else:
                    self.retry.pop(key, None)

            ids = {CHANNELS[k][2] for k in self.keys}
            backup = self.cache.get("open_epg", {})
            due = self.cache.get("next_open", 0) if ids <= backup.keys() else 0
            if force or now >= self.retry.get("open_epg", due):
                try:
                    async with self.session.get(OPEN_URL, headers={"User-Agent": "Mozilla/5.0"},
                                                timeout=aiohttp.ClientTimeout(total=90)) as response:
                        response.raise_for_status()
                        blob = await response.read()
                    fresh = await self.hass.async_add_executor_job(open_epg, blob, ids)
                    valid = {k: g for k, g in fresh.items()
                             if any(r["start"] <= now < r["end"] for r in g["rows"])}
                    for guide in valid.values():
                        guide["rows"].sort(key=lambda row: row["start"])
                    self.cache["open_epg"] = {**backup, **valid}
                    self.cache["next_open"] = now + 4 * 3600
                    changed = True
                    self.retry.pop("open_epg", None)
                    if ids - valid.keys():
                        raise ValueError(f"No live schedule for {ids - valid.keys()}")
                except ERRORS as err:
                    self.retry["open_epg"] = now + 1800
                    _LOGGER.warning("Open-EPG: %s", err)
            if changed:
                await self.store.async_save(self.cache)

    async def _async_update_data(self):
        await self.refresh()
        return {key: active(self.cache, key, time.time()) for key in self.keys}


def local(stamp):
    return datetime.fromtimestamp(stamp, dt_util.DEFAULT_TIME_ZONE)


def schedule(guide, full):
    now = time.time()
    today = local(now).date()
    result = {"today": {}}
    if full:
        result["tomorrow"] = {}
    for row in guide["rows"]:
        if row["end"] <= now:
            continue
        start = local(row["start"])
        delta = (start.date() - today).days
        if delta > int(full):
            continue
        clock = start.strftime("%H:%M")
        result["tomorrow" if delta == 1 else "today"][clock] = dict(
            title=row["title"], desc=row["desc"], sub_title=row["sub_title"],
            start=clock, end=local(row["end"]).strftime("%H:%M"))
    return result


class ChannelSensor(CoordinatorEntity, SensorEntity):
    _attr_icon = "mdi:television-guide"
    _attr_has_entity_name = False
    _unrecorded_attributes = frozenset({"today", "tomorrow", "remaining_minutes"})

    def __init__(self, coordinator, key):
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self.key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = CHANNELS[key][0]
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "name": f"EPG {entry.title}",
            "manufacturer": "Яндекс / Open-EPG",
            "entry_type": "service",
        }

    @property
    def available(self):
        return super().available and self.coordinator.data[self.key] is not None

    @property
    def native_value(self):
        current = self.coordinator.data[self.key]
        if current:
            _, guide, index = current
            return guide["rows"][index]["title"][:255]
        return None

    @property
    def extra_state_attributes(self):
        current = self.coordinator.data[self.key]
        if not current:
            return {}
        source, guide, index = current
        rows = guide["rows"]
        row = rows[index]
        attrs = schedule(guide, self.coordinator.options.get("full_schedule", False))
        attrs.update(channel_id=self.key, channel_display_name=self.name,
                     channel_icon=guide["icon"], source=source,
                     kinopoisk_url=guide.get("link"), program_image=row.get("image"),
                     category=row.get("category"), title=row["title"],
                     desc=row["desc"] or "No description",
                     sub_title=row["sub_title"] or "No subtitle",
                     start_time=local(row["start"]).strftime("%H:%M"),
                     end_time=local(row["end"]).strftime("%H:%M"),
                     remaining_minutes=max(0, ceil((row["end"] - time.time()) / 60)),
                     next_program_title="Unavailable")
        if index + 1 < len(rows):
            nxt = rows[index + 1]
            attrs.update(next_program_title=nxt["title"],
                         next_program_start_time=local(nxt["start"]).strftime("%H:%M"),
                         next_program_end_time=local(nxt["end"]).strftime("%H:%M"),
                         next_program_desc=nxt["desc"] or "No description",
                         next_program_sub_title=nxt["sub_title"] or "No subtitle")
        return attrs


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = Schedule(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entries = hass.data.setdefault(DOMAIN, {})
    entries[entry.entry_id] = coordinator
    async_add_entities(ChannelSensor(coordinator, k) for k in coordinator.keys)
    if hass.services.has_service(DOMAIN, "search_program"):
        return

    def targets(call):
        target = call.data.get("entry_id")
        return [entries[target]] if target else list(entries.values())

    async def update(call):
        for coord in targets(call):
            await coord.refresh(force=True)
            await coord.async_refresh()

    async def search(call):
        title = call.data.get("title", "").casefold()
        channel = call.data.get("channel_name")
        period = call.data.get("date_filter", "any")
        results = []
        now = time.time()
        today = local(now).date()
        for coord in targets(call):
            for key in coord.keys:
                name = CHANNELS[key][0]
                if channel and name != channel:
                    continue
                current = coord.data[key]
                if not current:
                    continue
                for row in current[1]["rows"]:
                    if row["end"] <= now or title not in row["title"].casefold():
                        continue
                    start = local(row["start"])
                    delta = (start.date() - today).days
                    if (period == "today" and delta != 0) or (period == "tomorrow" and delta != 1):
                        continue
                    results.append(dict(channel_name=name, title=row["title"], description=row["desc"],
                                        start_time=start.strftime("%H:%M"),
                                        end_time=local(row["end"]).strftime("%H:%M"),
                                        date=start.date().isoformat(), start_datetime_iso=start.isoformat()))
        return {"results": sorted(results, key=lambda x: x["start_datetime_iso"])}

    hass.services.async_register(DOMAIN, "handle_update_channels", update)
    hass.services.async_register(DOMAIN, "search_program", search, supports_response=SupportsResponse.ONLY)
