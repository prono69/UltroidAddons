# listenbrainz.py - ListenBrainz plugin for Ultroid
# Variables: LISTENBRAINZ_USERNAME (optional: LISTENBRAINZ_TOKEN)

from urllib.parse import quote_plus
import aiohttp
from . import udB, ultroid_cmd

LB_API = "https://api.listenbrainz.org/1"
CAA_API = "https://coverartarchive.org"


def _get_creds():
    username = udB.get_key("LISTENBRAINZ_USERNAME")
    token = udB.get_key("LISTENBRAINZ_TOKEN")
    return username, token


def _headers(token=None):
    headers = {"User-Agent": "Ultroid-ListenBrainz-Plugin/1.0"}
    if token:
        headers["Authorization"] = f"Token {token}"
    return headers


async def _fetch_cover_art(session, release_mbid):
    """Fetch 500px front cover from Cover Art Archive if available."""
    if not release_mbid:
        return None
    url = f"{CAA_API}/release/{release_mbid}/front-500"
    try:
        async with session.head(url, allow_redirects=True, timeout=5) as resp:
            if resp.status == 200:
                return str(resp.url)
    except Exception:
        pass
    return None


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

    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            # 1. Check currently playing track
            np_url = f"{LB_API}/user/{username}/playing-now"
            async with session.get(np_url, timeout=10) as resp:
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
                async with session.get(recent_url, timeout=10) as resp:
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

            # Extract MusicBrainz IDs if mapped
            recording_mbid = mbid_mapping.get("recording_mbid") or additional_info.get("recording_mbid")
            release_mbid = mbid_mapping.get("release_mbid") or additional_info.get("release_mbid")
            artist_mbids = mbid_mapping.get("artist_mbids") or additional_info.get("artist_mbids") or []
            artist_mbid = artist_mbids[0] if artist_mbids else None

            track_url = f"https://musicbrainz.org/recording/{recording_mbid}" if recording_mbid else None
            artist_url = f"https://musicbrainz.org/artist/{artist_mbid}" if artist_mbid else None

            query = quote_plus(f"{title} {artist}")
            spotify_url = f"https://open.spotify.com/search/results/{query}"

            cover_url = await _fetch_cover_art(session, release_mbid)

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
            await event.client.send_file(
                event.chat_id,
                cover_url,
                caption=caption,
                reply_to=event.reply_to_msg_id or event.id,
                link_preview=False,
            )
            await msg.delete()
        else:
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

    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            count_url = f"{LB_API}/user/{username}/listen-count"
            async with session.get(count_url, timeout=10) as resp:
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
