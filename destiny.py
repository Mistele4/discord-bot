"""
Destiny 2 data from the Bungie API (needs BUNGIE_API_KEY).

- Retries on errors and caches results, so a Bungie hiccup shows the last good data
  instead of failing.
- Weekly rotations are cached until the weekly reset (Tuesday 17:00 UTC),
  Xur until the next daily reset (17:00 UTC).
"""

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone

import aiohttp

API_KEY = os.getenv("BUNGIE_API_KEY", "")
BASE = "https://www.bungie.net/Platform"
HEADERS = {"X-API-Key": API_KEY, "User-Agent": "discord-bot/1.0 (+https://github.com/Mistele4/discord-bot)"}

XUR_VENDOR_HASH = 2190858386
WEAPON_PERKS_CATEGORY = 4241085061  # socket category for a weapon's perk columns

# Bungie activity mode types (DestinyActivityModeType)
MODE_RAID, MODE_DUNGEON = 4, 82
MODE_NIGHTFALL = {46, 16, 17}  # ScoredNightfall, Nightfall, HeroicNightfall


class BungieError(Exception):
    pass


def enabled() -> bool:
    return bool(API_KEY)


# ---------- HTTP with retries ----------

_session: aiohttp.ClientSession | None = None


async def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(headers=HEADERS, timeout=aiohttp.ClientTimeout(total=20))
    return _session


_limit = asyncio.Semaphore(8)  # stay well under Bungie's rate limits


async def _request(method: str, path: str, *, params=None, json=None, tries: int = 3):
    session = await _get_session()
    last = "unknown error"
    for attempt in range(tries):
        try:
            async with _limit, session.request(method, BASE + path, params=params, json=json) as r:
                data = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            last = f"network error: {e}"
        else:
            code = data.get("ErrorCode")
            if code == 1:  # Success
                return data.get("Response")
            last = f"{data.get('ErrorStatus')} ({code}): {data.get('Message')}"
            if code == 5:  # SystemDisabled = Bungie maintenance, retrying won't help
                raise BungieError("Bungie's API is down for maintenance")
            if code in (7, 2101, 2102):  # bad parameters / API key problems
                raise BungieError(last)
            throttle = data.get("ThrottleSeconds") or 0
            if throttle:
                await asyncio.sleep(min(throttle, 10))
                continue
        await asyncio.sleep(1.5 * (attempt + 1))
    print(f"Bungie request failed: {method} {path}: {last}")
    raise BungieError(last)


async def get(path: str, **params):
    return await _request("GET", path, params=params or None)


# ---------- Item/activity names (manifest lookups, cached forever) ----------

_defs: dict[tuple[str, int], dict] = {}


async def definition(entity: str, hash_: int) -> dict:
    key = (entity, hash_)
    if key not in _defs:
        try:
            _defs[key] = await get(f"/Destiny2/Manifest/{entity}/{hash_}/") or {}
        except BungieError:
            return {}  # don't cache failures
    return _defs[key]


def name_of(d: dict, fallback: str = "?") -> str:
    return (d.get("displayProperties") or {}).get("name") or fallback


# ---------- Cache with "last good data" fallback ----------

def next_reset(weekly: bool) -> datetime:
    now = datetime.now(timezone.utc)
    reset = now.replace(hour=17, minute=0, second=0, microsecond=0)
    if weekly:
        reset += timedelta(days=(1 - reset.weekday()) % 7)  # Tuesday
    if reset <= now:
        reset += timedelta(days=7 if weekly else 1)
    return reset


_cache: dict[str, dict] = {}  # name -> {"data", "expires", "fetched"}


async def cached(name: str, fetch, weekly: bool) -> dict:
    """Returns {"data": ..., "fetched": datetime, "stale": bool}."""
    entry = _cache.get(name)
    now = datetime.now(timezone.utc)
    if entry and now < entry["expires"]:
        return {**entry, "stale": False}
    try:
        data = await fetch()
    except BungieError:
        if entry:  # Bungie is having a moment: serve the last good data
            return {**entry, "stale": True}
        raise
    entry = {"data": data, "fetched": now, "expires": next_reset(weekly)}
    _cache[name] = entry
    return {**entry, "stale": False}


# ---------- Weekly rotations ----------

async def _fetch_weekly() -> dict:
    milestones = await get("/Destiny2/Milestones/") or {}
    raids, dungeons, nightfalls, other = [], [], [], []

    async def one(m):
        mdef = await definition("DestinyMilestoneDefinition", m["milestoneHash"])
        mname = name_of(mdef, "")
        acts = []
        for a in m.get("activities") or []:
            adef = await definition("DestinyActivityDefinition", a["activityHash"])
            mods = []
            for h in (a.get("modifierHashes") or [])[:8]:
                mods.append(name_of(await definition("DestinyActivityModifierDefinition", h), ""))
            acts.append({
                "name": name_of(adef, ""),
                "mode": adef.get("directActivityModeType"),
                "modes": adef.get("activityModeTypes") or [],
                "modifiers": [x for x in mods if x],
            })
        return mname, acts, m.get("endDate")

    results = await asyncio.gather(*(one(m) for m in milestones.values()), return_exceptions=True)
    for res in results:
        if isinstance(res, Exception):
            continue
        mname, acts, end = res
        for a in acts:
            modes = {a["mode"], *a["modes"]}
            item = {"name": a["name"] or mname, "milestone": mname, "modifiers": a["modifiers"]}
            if MODE_RAID in modes:
                raids.append(item)
            elif MODE_DUNGEON in modes:
                dungeons.append(item)
            elif modes & MODE_NIGHTFALL:
                nightfalls.append(item)
        if mname and not acts:
            other.append(mname)

    def dedupe(items):
        seen, out = set(), []
        for i in items:
            if i["name"] and i["name"] not in seen:
                seen.add(i["name"])
                out.append(i)
        return out

    return {
        "raids": dedupe(raids),
        "dungeons": dedupe(dungeons),
        "nightfalls": dedupe(nightfalls),
        "other_milestones": sorted(set(other))[:15],
        "resets": next_reset(weekly=True).isoformat(),
    }


async def weekly() -> dict:
    return await cached("weekly", _fetch_weekly, weekly=True)


# ---------- Xur ----------

async def _fetch_xur() -> dict:
    resp = await get("/Destiny2/Vendors/", components="400,402") or {}
    vendors = (resp.get("vendors") or {}).get("data") or {}
    sales = (resp.get("sales") or {}).get("data") or {}

    xur_key = str(XUR_VENDOR_HASH) if str(XUR_VENDOR_HASH) in vendors else None
    if xur_key is None:  # hash changed? find him by name
        for key in vendors:
            if "xûr" in name_of(await definition("DestinyVendorDefinition", int(key)), "").lower():
                xur_key = key
                break
    if xur_key is None or not vendors[xur_key].get("enabled", True):
        return {"here": False, "note": "Xûr isn't around right now. He shows up Fridays at reset (17:00 UTC)."}

    v = vendors[xur_key]
    vdef = await definition("DestinyVendorDefinition", int(xur_key))
    location = None
    locs = vdef.get("locations") or []
    idx = v.get("vendorLocationIndex")
    if isinstance(idx, int) and 0 <= idx < len(locs):
        dest = await definition("DestinyDestinationDefinition", locs[idx].get("destinationHash", 0))
        location = name_of(dest, None)

    items = []
    for sale in ((sales.get(xur_key) or {}).get("saleItems") or {}).values():
        idef = await definition("DestinyInventoryItemDefinition", sale.get("itemHash", 0))
        if not idef or idef.get("itemType") not in (2, 3):  # 2 = armor, 3 = weapon; skip currencies/engrams
            continue
        items.append({
            "name": name_of(idef),
            "type": idef.get("itemTypeAndTierDisplayName") or idef.get("itemTypeDisplayName") or "",
            "class": {0: "Titan", 1: "Hunter", 2: "Warlock"}.get(idef.get("classType")),
        })
    return {
        "here": True,
        "location": location,
        "leaves": v.get("nextRefreshDate"),
        "items": items,
        "note": None if items else "Bungie's public data didn't include Xûr's items this time.",
    }


async def xur() -> dict:
    return await cached("xur", _fetch_xur, weekly=False)


# ---------- Player stats ----------

async def player_stats(bungie_name: str) -> dict:
    name, _, code = bungie_name.strip().rpartition("#")
    if not name or not code.isdigit():
        return {"error": "Need a full Bungie Name like Name#1234"}
    found = await _request("POST", "/Destiny2/SearchDestinyPlayerByBungieName/-1/",
                           json={"displayName": name, "displayNameCode": int(code)})
    if not found:
        return {"error": f"No player found for {bungie_name}"}
    # Cross-save accounts list every platform; use the one cross save points to
    main = found[0]
    override = main.get("crossSaveOverride") or 0
    if override:
        main = next((m for m in found if m.get("membershipType") == override), main)
    mtype, mid = main["membershipType"], main["membershipId"]

    stats = await get(f"/Destiny2/{mtype}/Account/{mid}/Stats/") or {}
    merged = (stats.get("mergedAllCharacters") or {}).get("results") or {}

    def pick(mode):
        at = (merged.get(mode) or {}).get("allTime") or {}
        out = {}
        for key in ("activitiesCleared", "activitiesEntered", "activitiesWon", "kills", "deaths",
                    "killsDeathsRatio", "efficiency", "secondsPlayed", "precisionKills", "suicides"):
            if key in at:
                out[key] = (at[key].get("basic") or {}).get("displayValue")
        return out

    chars = []
    try:
        prof = await get(f"/Destiny2/{mtype}/Profile/{mid}/", components="200")
        for c in ((prof.get("characters") or {}).get("data") or {}).values():
            chars.append({"class": {0: "Titan", 1: "Hunter", 2: "Warlock"}.get(c.get("classType")),
                          "power": c.get("light"), "last_played": c.get("dateLastPlayed")})
    except BungieError:
        pass
    return {"player": f"{main.get('bungieGlobalDisplayName', name)}#{code}",
            "pve": pick("allPvE"), "pvp": pick("allPvP"), "characters": chars}


# ---------- Weapon perks (for god-roll questions) ----------

async def weapon_perks(weapon: str) -> dict:
    found = await get(f"/Destiny2/Armory/Search/DestinyInventoryItemDefinition/{weapon}/") or {}
    results = (found.get("results") or {}).get("results") or []
    idef = None
    for r in results[:10]:
        d = await definition("DestinyInventoryItemDefinition", r["hash"])
        if d.get("itemType") == 3 and d.get("sockets"):  # a weapon with sockets
            idef = d
            if name_of(d, "").lower() == weapon.lower():
                break
    if not idef:
        return {"error": f"Couldn't find a weapon called {weapon}"}

    sockets = idef["sockets"]
    entries = sockets.get("socketEntries") or []
    perk_idx = []
    for cat in sockets.get("socketCategories") or []:
        if cat.get("socketCategoryHash") == WEAPON_PERKS_CATEGORY:
            perk_idx = cat.get("socketIndexes") or []

    columns = []
    for i in perk_idx:
        if i >= len(entries):
            continue
        e = entries[i]
        plugset = e.get("randomizedPlugSetHash") or e.get("reusablePlugSetHash")
        hashes = []
        if plugset:
            ps = await definition("DestinyPlugSetDefinition", plugset)
            hashes = [p["plugItemHash"] for p in ps.get("reusablePlugItems") or []
                      if p.get("currentlyCanRoll", True)]
        elif e.get("singleInitialItemHash"):
            hashes = [e["singleInitialItemHash"]]
        names = []
        for h in dict.fromkeys(hashes):
            n = name_of(await definition("DestinyInventoryItemDefinition", h), "")
            if n and n not in names:
                names.append(n)
        if names:
            columns.append(names)
    return {"weapon": name_of(idef), "type": idef.get("itemTypeAndTierDisplayName", ""),
            "perk_columns": columns,
            "note": "Columns are in order (barrel, magazine, trait 1, trait 2, ...). "
                    "Which roll is 'best' is community opinion, not Bungie data."}


# ---------- Claude tools ----------

TOOLS = [
    {"name": "get_weekly_rotations",
     "description": "This week's Destiny 2 rotations from Bungie: featured raids and dungeons, Nightfall "
                    "(with modifiers) and other weekly milestones. Use for any question about what's "
                    "featured/rotating this week.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_xur",
     "description": "Whether Xûr is in Destiny 2 right now, where he is, and what exotics/gear he sells.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_player_stats",
     "description": "Destiny 2 account stats (PvE/PvP K/D, clears, kills, time played, characters and power) "
                    "for a player by full Bungie Name, e.g. Name#1234.",
     "input_schema": {"type": "object", "properties": {
         "bungie_name": {"type": "string", "description": "Full Bungie Name with #code"}},
         "required": ["bungie_name"]}},
    {"name": "get_weapon_perks",
     "description": "Every perk a Destiny 2 weapon can roll, by column. Use for god-roll questions, then "
                    "give your own opinion on the best combos (say it's your take).",
     "input_schema": {"type": "object", "properties": {
         "weapon": {"type": "string", "description": "Weapon name"}},
         "required": ["weapon"]}},
]


def _with_age(result: dict) -> dict:
    out = dict(result["data"])
    out["data_as_of"] = result["fetched"].isoformat()
    if result["stale"]:
        out["warning"] = "Bungie's API is erroring right now; this is the last data we got."
    return out


async def run_tool(name: str, args: dict) -> dict:
    try:
        if name == "get_weekly_rotations":
            return _with_age(await weekly())
        if name == "get_xur":
            return _with_age(await xur())
        if name == "get_player_stats":
            return await player_stats(args.get("bungie_name", ""))
        if name == "get_weapon_perks":
            return await weapon_perks(args.get("weapon", ""))
        return {"error": f"unknown tool {name}"}
    except BungieError as e:
        return {"error": f"Bungie API problem: {e}"}
    except Exception as e:  # never let a tool crash the bot
        print(f"Tool {name} failed: {e!r}")
        return {"error": "Something went wrong getting that from Bungie."}


# ---------- Text for the slash commands ----------

def _ts(iso: str | None, style: str = "R") -> str:
    if not iso:
        return "?"
    try:
        return f"<t:{int(datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp())}:{style}>"
    except ValueError:
        return iso


def format_weekly(result: dict) -> str:
    d = result["data"]
    lines = ["## This week in Destiny 2"]

    def section(title, items, mods=False):
        if not items:
            return
        lines.append(f"**{title}**")
        for i in items:
            extra = f" — {', '.join(i['modifiers'][:5])}" if mods and i["modifiers"] else ""
            lines.append(f"• {i['name']}{extra}")

    section("Raids", d["raids"])
    section("Dungeons", d["dungeons"])
    section("Nightfall", d["nightfalls"], mods=True)
    if not (d["raids"] or d["dungeons"] or d["nightfalls"]):
        lines.append("Bungie didn't list any featured raids, dungeons or Nightfall this week.")
    lines.append(f"-# Resets {_ts(d['resets'])}" + _stale_note(result))
    return "\n".join(lines)


def format_xur(result: dict) -> str:
    d = result["data"]
    if not d["here"]:
        return d["note"] + _stale_note(result)
    lines = [f"## Xûr is here" + (f" — {d['location']}" if d.get("location") else "")]
    for i in d["items"]:
        cls = f" ({i['class']})" if i.get("class") else ""
        lines.append(f"• **{i['name']}** — {i['type']}{cls}")
    if d.get("note"):
        lines.append(d["note"])
    if d.get("leaves"):
        lines.append(f"-# Leaves {_ts(d['leaves'])}" + _stale_note(result))
    return "\n".join(lines)


def _stale_note(result: dict) -> str:
    if result.get("stale"):
        return f" · ⚠️ Bungie API is erroring, showing data from {_ts(result['fetched'].isoformat())}"
    return ""
