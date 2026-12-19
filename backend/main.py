import time

import yt_dlp
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

# ---------- Caché simple en memoria ----------
_cache = {}
_CACHE_MAX = 300


def cache_get(key):
    item = _cache.get(key)
    if item and item[0] > time.time():
        return item[1]
    _cache.pop(key, None)
    return None


def cache_set(key, value, ttl):
    if len(_cache) >= _CACHE_MAX:
        now = time.time()
        for k in [k for k, v in _cache.items() if v[0] <= now]:
            _cache.pop(k, None)
        while len(_cache) >= _CACHE_MAX:
            _cache.pop(next(iter(_cache)))
    _cache[key] = (time.time() + ttl, value)


# ---------- Utilidades ----------
def parse_length(text):
    """Convierte '3:45' o '1:02:10' a segundos."""
    try:
        parts = [int(p) for p in str(text).split(":")]
    except ValueError:
        return None
    total = 0
    for p in parts:
        total = total * 60 + p
    return total


def thumb(video_id):
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


_ytm = None


def get_ytm():
    """Crea el cliente de YouTube Music solo cuando se necesita."""
    global _ytm
    if _ytm is None:
        from ytmusicapi import YTMusic

        _ytm = YTMusic()
    return _ytm


# ---------- Endpoints ----------
@app.get("/")
def home():
    return {"status": "ok", "message": "API de música activa"}


@app.get("/search")
def search(q: str = Query(..., min_length=1)):
    key = f"search:{q.strip().lower()}"
    cached = cache_get(key)
    if cached:
        return cached

    ydl_opts = {
        "quiet": True,
        "skip_download": True,
        "extract_flat": True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch15:{q}", download=False)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Búsqueda no disponible: {e}")

    results = []
    for entry in info.get("entries", []):
        if not entry:
            continue
        vid = entry.get("id")
        if not vid or len(vid) != 11:
            continue
        results.append(
            {
                "id": vid,
                "title": entry.get("title"),
                "channel": entry.get("uploader") or entry.get("channel") or "Desconocido",
                "duration": entry.get("duration"),
                "thumbnail": thumb(vid),
            }
        )

    payload = {"results": results}
    if results:
        cache_set(key, payload, 600)  # 10 minutos
    return payload


_ytm_down_until = 0


def related_from_ytmusic(video_id, limit):
    """Intento 1: radio de YouTube Music."""
    global _ytm_down_until
    if time.time() < _ytm_down_until:
        raise RuntimeError("en pausa tras un fallo reciente")
    try:
        data = get_ytm().get_watch_playlist(videoId=video_id, radio=True, limit=limit)
    except Exception:
        _ytm_down_until = time.time() + 600  # no reintentar por 10 minutos
        raise

    results = []
    for t in data.get("tracks", []):
        vid = t.get("videoId")
        if not vid:
            continue
        names = [a.get("name") for a in (t.get("artists") or []) if a.get("name")]
        results.append(
            {
                "id": vid,
                "title": t.get("title"),
                "channel": ", ".join(names) or "Desconocido",
                "duration": parse_length(t.get("length")),
                "thumbnail": thumb(vid),
            }
        )
    return results


def related_from_mix(video_id, limit):
    """Intento 2: el Mix automático de YouTube (list=RD...)."""
    opts = {
        "quiet": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "playlist_items": f"1-{limit + 1}",
    }
    url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    results = []
    for entry in info.get("entries") or []:
        if not entry:
            continue
        vid = entry.get("id")
        if not vid or len(vid) != 11:
            continue
        results.append(
            {
                "id": vid,
                "title": entry.get("title"),
                "channel": entry.get("uploader") or entry.get("channel") or "Desconocido",
                "duration": entry.get("duration"),
                "thumbnail": thumb(vid),
            }
        )
    return results


@app.get("/related")
def related(
    id: str = Query(..., min_length=11, max_length=11),
    limit: int = Query(25, ge=5, le=40),
):
    """Canciones relacionadas: prueba YouTube Music y luego el Mix de YouTube."""
    key = f"related:{id}:{limit}"
    cached = cache_get(key)
    if cached:
        return cached

    errors = []
    for source, fn in (("ytmusic", related_from_ytmusic), ("yt-mix", related_from_mix)):
        try:
            raw = fn(id, limit)
        except Exception as e:
            errors.append(f"{source}: {e}")
            continue

        results = []
        seen = {id}
        for r in raw:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            results.append(r)

        if results:
            payload = {"results": results[:limit], "source": source}
            cache_set(key, payload, 1800)  # 30 minutos
            return payload
        errors.append(f"{source}: sin resultados")

    raise HTTPException(
        status_code=502,
        detail="Relacionadas no disponible | " + " | ".join(errors),
    )
