"""Finds music in the local Jellyfin server.

Speech-to-text gets song names only roughly right ("play bohemian rap city"),
so besides Jellyfin's own search we fuzzy-match against every artist, album,
playlist and song name in the library.
"""
import difflib
import os
import re
import time
import urllib.parse

from .common import STATE_DIR, http_json, setting

KEY_FILE = os.path.join(STATE_DIR, "jellyfin.env")


def norm(s):
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)  # "(Remastered 2011)"
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class Jellyfin:
    def __init__(self):
        self.url = setting("JELLYFIN_URL").rstrip("/")
        self.key = None
        self.user = None
        self._index = (0, [])

    def ready(self):
        if not self.key:
            try:
                for line in open(KEY_FILE):
                    k, _, v = line.strip().partition("=")
                    if k == "JELLYFIN_API_KEY":
                        self.key = v
                    elif k == "JELLYFIN_USER_ID":
                        self.user = v
            except OSError:
                return False
        return bool(self.key and self.user)

    def get(self, path, **params):
        if not self.ready():
            raise RuntimeError("Jellyfin isn't set up yet")
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return http_json(f"{self.url}{path}?{q}", headers=self.auth_header(), timeout=10)

    def post(self, path):
        return http_json(f"{self.url}{path}", data={}, headers=self.auth_header(), timeout=10)

    def auth_header(self):
        # Jellyfin 12 only accepts this form (the old X-Emby-Token header and
        # api_key= parameter are refused with 401).
        return {"Authorization": f'MediaBrowser Token="{self.key}"'}

    def items(self, **params):
        params.setdefault("Recursive", "true")
        return self.get("/Items", userId=self.user, **params).get("Items", [])

    def stream_url(self, item_id):
        return f"{self.url}/Audio/{item_id}/stream?static=true&ApiKey={self.key}"

    def song_count(self):
        return self.get("/Items", userId=self.user, Recursive="true", IncludeItemTypes="Audio",
                        Limit=0).get("TotalRecordCount", 0)

    def index(self):
        """[(normalized name, item)] for the whole library, cached for 10 minutes."""
        if time.time() - self._index[0] < 600 and self._index[1]:
            return self._index[1]
        out = []
        for it in self.items(IncludeItemTypes="MusicArtist,MusicAlbum,Playlist,Audio",
                             Fields="AlbumArtist", Limit=20000):
            out.append((norm(it.get("Name", "")), it))
            if it["Type"] == "Audio" and it.get("AlbumArtist"):
                out.append((norm(f"{it['Name']} by {it['AlbumArtist']}"), it))
        self._index = (time.time(), out)
        return out

    def find(self, query, types=None):
        """Best matching item for a spoken query, or None."""
        q = norm(query)
        if not q:
            return None
        type_list = types or ["MusicArtist", "MusicAlbum", "Playlist", "Audio"]
        try:
            hits = self.items(searchTerm=query, IncludeItemTypes=",".join(type_list), Limit=10)
        except Exception:
            hits = []
        order = {t: i for i, t in enumerate(type_list)}
        exact = [h for h in hits if norm(h.get("Name", "")) == q]
        if exact:
            return min(exact, key=lambda h: order.get(h["Type"], 9))
        best, best_score = None, 0.0
        for name, it in self.index():
            if it["Type"] not in type_list or not name:
                continue
            score = difflib.SequenceMatcher(None, q, name).ratio()
            if score > best_score or (score == best_score and best and
                                      order.get(it["Type"], 9) < order.get(best["Type"], 9)):
                best, best_score = it, score
        if best_score >= 0.6:
            return best
        return hits[0] if hits else None

    def songs_for(self, item, shuffle=False):
        t, iid = item["Type"], item["Id"]
        if t == "Audio":
            return [item]
        if t == "MusicArtist":
            return self.items(ArtistIds=iid, IncludeItemTypes="Audio", SortBy="Random", Limit=200)
        if t == "Playlist":
            return self.get(f"/Playlists/{iid}/Items", userId=self.user).get("Items", [])
        sort = "Random" if shuffle else "ParentIndexNumber,IndexNumber,SortName"
        return self.items(ParentId=iid, IncludeItemTypes="Audio", SortBy=sort, Limit=500)

    def random_songs(self, n=100):
        return self.items(IncludeItemTypes="Audio", SortBy="Random", Limit=n)

    def refresh(self):
        self.post("/Library/Refresh")
