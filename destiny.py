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

def _base_name(name: str) -> tuple[str, str]:
    """'Vow of the Disciple: Master' -> ('Vow of the Disciple', 'Master')"""
    base, _, variant = name.partition(": ")
    return base.strip(), variant.strip()


def _pick_featured(groups: dict) -> tuple[list[str], str]:
    """Featured raids/dungeons have all their challenges active; the rest have one.
    -> (featured names, how we decided)"""
    flagged = [n for n, g in groups.items() if g["flagged"]]
    if flagged:
        return sorted(flagged), "marked featured by Bungie"
    # Older format: featured ones have all their challenges, the rest have one
    counts = {n: len(g["challenges"]) for n, g in groups.items()}
    if counts and max(counts.values()) >= 2 and max(counts.values()) > min(counts.values()):
        return sorted(n for n, c in counts.items() if c >= 2), "has all challenges active"
    # Current game: only the featured ones carry a challenge objective ("Weekly Raid Challenge")
    with_challenge = [n for n, g in groups.items() if g["challenges"]]
    if with_challenge and len(with_challenge) < len(groups):
        return sorted(with_challenge), "only these have the weekly challenge"
    # Rotating milestones usually end at reset; permanent ones have no end date
    ending = [n for n, g in groups.items() if g["ends"]]
    if ending and len(ending) < len(groups):
        return sorted(ending), "milestone ends this reset"
    return [], "couldn't tell"


async def _fetch_weekly() -> dict:
    milestones = await get("/Destiny2/Milestones/") or {}
    raw = []  # everything we saw, for /d2 weekly debug

    async def one(m):
        mdef = await definition("DestinyMilestoneDefinition", m["milestoneHash"])
        rows = []
        for a in m.get("activities") or []:
            adef = await definition("DestinyActivityDefinition", a["activityHash"])
            mods = [name_of(await definition("DestinyActivityModifierDefinition", h), "")
                    for h in (a.get("modifierHashes") or [])[:12]]
            challenges = []
            for h in a.get("challengeObjectiveHashes") or []:
                o = await definition("DestinyObjectiveDefinition", h)
                challenges.append(name_of(o, "") or o.get("progressDescription") or str(h))
            rows.append({
                "milestone": name_of(mdef, ""),
                "milestone_hash": m["milestoneHash"],
                "start": m.get("startDate"),
                "end": m.get("endDate"),
                "order": m.get("order"),
                "activity": name_of(adef, ""),
                "activity_hash": a["activityHash"],
                "modes": sorted({adef.get("directActivityModeType"), *(adef.get("activityModeTypes") or [])} - {None}),
                "challenges": challenges,
                "modifiers": [x for x in mods if x],
            })
        if not rows:
            rows.append({"milestone": name_of(mdef, ""), "milestone_hash": m["milestoneHash"],
                         "activity": "", "modes": [], "challenges": [], "modifiers": []})
        return rows

    for res in await asyncio.gather(*(one(m) for m in milestones.values()), return_exceptions=True):
        if not isinstance(res, Exception):
            raw.extend(res)
    return summarize_weekly(raw)


# Modifiers that are just filler, not a raid challenge
_NOT_CHALLENGES = ("boost", "foes", "modifiers", "overcharged", "surge", "champion", "shield", "match game",
                   "locked loadout", "extinguish", "featured", "pinnacle")


def _active_challenge(modifiers: list[str]) -> str | None:
    """Bungie lists raid challenges as modifiers; the first real one is this week's (matches Charlemagne)."""
    for m in modifiers:
        if not any(word in m.lower() for word in _NOT_CHALLENGES):
            return m
    return None


def summarize_weekly(raw: list[dict]) -> dict:
    def group(mode_test):
        groups = {}
        for r in raw:
            if not r["activity"] or not mode_test(set(r["modes"])):
                continue
            base, variant = _base_name(r["activity"])
            g = groups.setdefault(base, {"variants": [], "challenges": [], "modifiers": [], "flagged": False,
                                         "ends": False})
            g["ends"] = g["ends"] or bool(r.get("end"))
            if variant and variant not in g["variants"]:
                g["variants"].append(variant)
            g["challenges"] += [c for c in r["challenges"] if c not in g["challenges"]]
            g["modifiers"] += [x for x in r["modifiers"] if x not in g["modifiers"]]
            if any("featured" in x.lower() for x in r["modifiers"]):
                g["flagged"] = True
        return groups

    raids = group(lambda m: MODE_RAID in m)
    dungeons = group(lambda m: MODE_DUNGEON in m)
    nightfalls = group(lambda m: bool(m & MODE_NIGHTFALL))
    featured_raids, raid_how = _pick_featured(raids)
    featured_dungeons, dungeon_how = _pick_featured(dungeons)

    return {
        "featured_raids": featured_raids,
        "featured_raids_how": raid_how,
        "featured_dungeons": featured_dungeons,
        "featured_dungeons_how": dungeon_how,
        "raids": raids,
        "dungeons": dungeons,
        "nightfall": [{"name": n, "modifiers": g["modifiers"]} for n, g in nightfalls.items()],
        "raid_challenges": {n: c for n, g in raids.items() if (c := _active_challenge(g["modifiers"]))},
        "resets": next_reset(weekly=True).isoformat(),
        "raw": raw,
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
                    "(with modifiers) and active raid challenges. 'raids'/'dungeons' list everything Bungie "
                    "reports; only featured_raids/featured_dungeons are this week's featured rotation. Use for "
                    "any question about what's featured/rotating this week.",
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
    out = {k: v for k, v in result["data"].items() if k != "raw"}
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
    missing = "*Bungie isn't reporting this right now*"
    lines = ["## Weekly Rotations"]

    def names(featured, groups):
        out = []
        for n in featured:
            v = [x for x in groups.get(n, {}).get("variants", []) if x.lower() != "standard"]
            out.append(f"• **{n}**" + (f" (also {', '.join(v)})" if v else ""))
        return out

    def section(title, featured, groups):
        lines.append(f"**{title}**")
        if featured:
            lines.extend(names(featured, groups))
        elif groups:  # Bungie listed them but nothing says which are featured
            lines.append(" | ".join(sorted(groups)))
            lines.append("-# Bungie's data didn't say which of these are featured this week")
        else:
            lines.append(missing)

    section("Featured Raids", d["featured_raids"], d["raids"])
    section("Featured Dungeon", d["featured_dungeons"], d["dungeons"])
    lines.append("**Nightfall**")
    if d["nightfall"]:
        for nf in d["nightfall"]:
            mods = f" — {', '.join(nf['modifiers'][:6])}" if nf["modifiers"] else ""
            lines.append(f"• {nf['name']}{mods}")
    else:
        lines.append(missing)
    if d["raid_challenges"]:
        lines.append("**Raid Challenges**")
        lines.append(" | ".join(d["raid_challenges"].values()))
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
