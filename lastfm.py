# listenbrainz.py - ListenBrainz plugin for Ultroid
# Variables: LISTENBRAINZ_USERNAME (optional: LISTENBRAINZ_TOKEN)

import asyncio
from collections import OrderedDict
from urllib.parse import quote_plus

import aiohttp

from . import udB, ultroid_cmd

LB_API = "https://api.listenbrainz.org/1"
CAA_API = "https://coverartarchive.org"
ITUNES_API = "https://itunes.apple.com/search"

_SESSION: aiohttp.ClientSession | None = None
_COVER_CACHE: OrderedDict[tuple, str | None] = OrderedDict()
_MAX_CACHE = 250


def _get_creds():
    return (
        udB.get_key("LISTENBRAINZ_USERNAME"),
        udB.get_key("LISTENBRAINZ_TOKEN"),
    )


def _headers(token=None):
    headers = {"User-Agent": "Ultroid-ListenBrainz-Plugin/1.0"}
    if token:
        headers["Authorization"] = f"Token {token}"
    return headers


def _get_session() -> aiohttp.ClientSession:
    """Reuse a persistent aiohttp session to avoid repeated TLS handshakes."""
    global _SESSION
    if _SESSION is None or _SESSION.closed:
        connector = aiohttp.TCPConnector(limit=20, ttl_dns_cache=300)
        _SESSION = aiohttp.ClientSession(connector=connector)
    return _SESSION


def _cache_set(key: tuple, value: str | None):
    if key in _COVER_CACHE:
        _COVER_CACHE.move_to_end(key)
    _COVER_CACHE[key] = value
    if len(_COVER_CACHE) > _MAX_CACHE:
        _COVER_CACHE.popitem(last=False)


async def _probe_caa(session: aiohttp.ClientSession, release_mbid: str | None) -> str | None:
    if not release_mbid:
        return None
    caa_url = f"{CAA_API}/release/{release_mbid}/front-500"
    try:
        async with session.head(caa_url, allow_redirects=True, timeout=2.5) as resp:
            if resp.status == 200:
                return str(resp.url)
    except Exception:
        pass
    return None


async def _probe_itunes(session: aiohttp.ClientSession, artist: str, title: str) -> str | None:
    search_term = f"{artist} {title}".strip()
    if not search_term:
        return None
    params = {
        "term": search_term,
        "media": "music",
        "entity": "song",
        "limit": 1,
    }
    try:
        async with session.get(ITUNES_API, params=params, timeout=2.5) as resp:
            if resp.status == 200:
                data = await resp.json(content_type=None)
                results = data.get("results", [])
                if results and results[0].get("artworkUrl100"):
                    return results[0]["artworkUrl100"].replace("100x100bb", "600x600bb")
    except Exception:
        pass
    return None


async def _fetch_cover_art(
    session: aiohttp.ClientSession,
    mbid_mapping: dict,
    release_mbid: str | None = None,
    title: str = "",
    artist: str = "",
) -> str | None:
    """Resolve cover art via direct CAA URL, memory cache, or parallel CAA + iTunes race."""
    caa_id = mbid_mapping.get("caa_id")
    caa_release_mbid = mbid_mapping.get("caa_release_mbid")

    # 1. Instant direct URL (0ms network wait)
    if caa_id and caa_release_mbid:
        return f"{CAA_API}/release/{caa_release_mbid}/{caa_id}-500.jpg"

    target_release = caa_release_mbid or release_mbid
    cache_key = (artist.lower(), title.lower(), target_release or "")

    # 2. Instant in-memory cache hit
    if cache_key in _COVER_CACHE:
        _COVER_CACHE.move_to_end(cache_key)
        return _COVER_CACHE[cache_key]

    # 3. Run CAA release lookup and iTunes search concurrently instead of sequentially
    caa_res, itunes_res = await asyncio.gather(
        _probe_caa(session, target_release),
        _probe_itunes(session, artist, title),
    )
    cover_url = caa_res or itunes_res

    # Cache valid hits (don't cache None permanently in case metadata updates)
    if cover_url:
        _cache_set(cache_key, cover_url)

    return cover_url


@ultroid_cmd(
    pattern="np$",
)
async def now_playing(event):
    """Show currently playing (or last played) track from ListenBrainz."""
    msg = await event.eor("🎧 **Fetching your current song...**")

    username, token = _get_creds()
    if not username:
        return await msg.edit(
            "❌ **ListenBrainz not configured!**\n\n"
            "Set this variable:\n"
            "• `LISTENBRAINZ_USERNAME`\n"
            "• `LISTENBRAINZ_TOKEN` *(optional)*"
        )

    headers = _headers(token)
    session = _get_session()

    try:
        # 1. Check currently playing track
        np_url = f"{LB_API}/user/{username}/playing-now"
        async with session.get(np_url, headers=headers, timeout=6) as resp:
            if resp.status == 404:
                return await msg.edit(f"❌ **User `{username}` not found on ListenBrainz.**")
            resp.raise_for_status()
            np_data = await resp.json()

        listens = np_data.get("payload", {}).get("listens", [])
        if listens:
            listen = listens[0]
            status = "▶️ **Now Playing**"
        else:
            # 2. Fallback to most recent listen
            recent_url = f"{LB_API}/user/{username}/listens?count=1"
            async with session.get(recent_url, headers=headers, timeout=6) as resp:
                resp.raise_for_status()
                recent_data = await resp.json()

            listens = recent_data.get("payload", {}).get("listens", [])
            if not listens:
                return await msg.edit("😶 **No listening history found.**")
            listen = listens[0]
            status = "⏹ **Last Played**"

        meta = listen.get("track_metadata", {})
        mbid_mapping = meta.get("mbid_mapping", {})
        additional_info = meta.get("additional_info", {})

        title = meta.get("track_name") or "Unknown Track"
        artist = meta.get("artist_name") or "Unknown Artist"
        album = meta.get("release_name") or "Unknown"

        recording_mbid = mbid_mapping.get("recording_mbid") or additional_info.get("recording_mbid")
        release_mbid = mbid_mapping.get("release_mbid") or additional_info.get("release_mbid")
        artist_mbids = mbid_mapping.get("artist_mbids") or additional_info.get("artist_mbids") or []
        artist_mbid = artist_mbids[0] if artist_mbids else None

        track_url = f"https://musicbrainz.org/recording/{recording_mbid}" if recording_mbid else None
        artist_url = f"https://musicbrainz.org/artist/{artist_mbid}" if artist_mbid else None

        query = quote_plus(f"{title} {artist}")
        spotify_url = f"https://open.spotify.com/search/results/{query}"

        cover_url = await _fetch_cover_art(
            session,
            mbid_mapping=mbid_mapping,
            release_mbid=release_mbid,
            title=title if title != "Unknown Track" else "",
            artist=artist if artist != "Unknown Artist" else "",
        )

        track_link = f"[{title}]({track_url})" if track_url else f"**{title}**"
        artist_link = f"[{artist}]({artist_url})" if artist_url else f"**{artist}**"

        caption = (
            f"🎵 **ListenBrainz Status**\n\n"
            f"{status}\n\n"
            f"**Track:** __{track_link}__\n"
            f"**Artist:** __{artist_link}__\n"
            f"**Album:** `{album}`\n\n"
            f"🎧 [Listen on Spotify]({spotify_url})\n\n"
            f"💿 Powered by ListenBrainz"
        )

        if cover_url:
            try:
                await event.client.send_file(
                    event.chat_id,
                    cover_url,
                    caption=caption,
                    reply_to=event.reply_to_msg_id or event.id,
                    link_preview=False,
                )
                return await msg.delete()
            except Exception:
                # If Telegram fails to fetch the remote image URL, fall back to text immediately
                pass

        await msg.edit(caption, link_preview=False)

    except Exception as e:
        await msg.edit(f"⚠️ **Error:** `{e}`")


@ultroid_cmd(
    pattern="(lfm|lb)$",
)
async def listenbrainz_profile(event):
    """Show ListenBrainz profile stats."""
    msg = await event.eor("🔍 **Fetching ListenBrainz profile...**")

    username, token = _get_creds()
    if not username:
        return await msg.edit(
            "❌ **ListenBrainz not configured!**\n\n"
            "Set this variable:\n"
            "• `LISTENBRAINZ_USERNAME`"
        )

    headers = _headers(token)
    session = _get_session()

    try:
        count_url = f"{LB_API}/user/{username}/listen-count"
        async with session.get(count_url, headers=headers, timeout=6) as resp:
            if resp.status == 404:
                return await msg.edit(f"❌ **User `{username}` not found on ListenBrainz.**")
            resp.raise_for_status()
            data = await resp.json()

        playcount = data.get("payload", {}).get("count", 0)
        profile_url = f"https://listenbrainz.org/user/{username}/"

        caption = (
            f"👤 **ListenBrainz Profile**\n\n"
            f"**User:** `{username}`\n"
            f"**Total Listens:** `{playcount:,}`\n\n"
            f"🔗 [View Profile]({profile_url})"
        )

        await msg.edit(caption, link_preview=False)

    except Exception as e:
        await msg.edit(f"⚠️ **Error:** `{e}`")
