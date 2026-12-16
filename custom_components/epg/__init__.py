"""Local EPG, compatible with yohaybn/HomeAssistant-EPG 2.8.2 entries."""

DOMAIN = "epg"


async def async_setup_entry(hass, entry):
    entry.async_on_unload(entry.add_update_listener(reload_entry))
    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    return True


async def reload_entry(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, ["sensor"]):
        return False
    hass.data[DOMAIN].pop(entry.entry_id, None)
    if not hass.data[DOMAIN]:
        for service in ("search_program", "handle_update_channels"):
            hass.services.async_remove(DOMAIN, service)
    return True
