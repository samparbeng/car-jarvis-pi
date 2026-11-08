"""Small, authenticated Jellyfin library view for the dashboard. Never returns keys or stream URLs."""
import re
import threading
import time
import urllib.parse
import urllib.request
from .jellyfin import Jellyfin
from . import player

ID = re.compile(r'^[0-9a-fA-F]{32}$')
KINDS = {'artists': 'MusicArtist', 'albums': 'MusicAlbum', 'songs': 'Audio', 'playlists': 'Playlist'}

def valid_id(value):
    if value and not ID.fullmatch(value):
        raise ValueError('Invalid library item')
    return value

def item_view(item):
    image_id = item['Id'] if item.get('ImageTags', {}).get('Primary') else item.get('AlbumId') if item.get('AlbumPrimaryImageTag') else None
    return {'id': item['Id'], 'type': item.get('Type'), 'name': item.get('Name', 'Untitled'),
            'artist': ', '.join(item.get('Artists') or []) or item.get('AlbumArtist', ''),
            'album': item.get('Album', ''), 'duration': round(item.get('RunTimeTicks', 0) / 10000000),
            'track': item.get('IndexNumber'),
            'art': '/api/music/art?id=' + image_id if image_id and ID.fullmatch(image_id) else None}

class Library:
    def __init__(self):
        self.jf = Jellyfin()
        self.lock = threading.Lock()
        self.metadata = {}

    def browse(self, query):
        kind = query.get('kind', 'artists')
        if kind not in KINDS:
            raise ValueError('Choose artists, albums, songs or playlists')
        artist = valid_id(query.get('artist', ''))
        album = valid_id(query.get('album', ''))
        playlist = valid_id(query.get('playlist', ''))
        try:
            start = max(0, min(1000000, int(query.get('start', 0))))
        except (TypeError, ValueError):
            raise ValueError('Invalid library page')
        if not self.jf.ready():
            return {'ready': False, 'items': [], 'total': 0, 'start': start, 'next': None,
                    'message': 'Jellyfin is not connected yet. Open the Jellyfin library setup.'}
        params = dict(userId=self.jf.user, StartIndex=start, Limit=40, SortBy='SortName', SortOrder='Ascending',
                      Fields='Album,AlbumArtist,Artists,PrimaryImageAspectRatio', EnableTotalRecordCount='true')
        search = str(query.get('q', '')).strip()[:200]
        if search:
            params['SearchTerm'] = search
        if kind == 'artists':
            result = self.jf.get('/Artists', **params)
        elif playlist:
            result = self.jf.get(f'/Playlists/{playlist}/Items', **params)
        else:
            params.update(Recursive='true', IncludeItemTypes=KINDS[kind])
            if artist:
                params['ArtistIds'] = artist
            if album:
                params['ParentId'] = album
                params['SortBy'] = 'ParentIndexNumber,IndexNumber,SortName'
            result = self.jf.get('/Items', **params)
        raw = result.get('Items', [])
        total = int(result.get('TotalRecordCount', len(raw)))
        seen, items = set(), []
        for item in raw:
            if item.get('Id') and ID.fullmatch(item['Id']) and item['Id'] not in seen:
                seen.add(item['Id']);items.append(item_view(item))
        return {'ready': True, 'kind': kind, 'items': items, 'total': total, 'start': start,
                'next': start + len(raw) if raw and start + len(raw) < total else None}

    def now(self):
        path = player.current_path()
        base, url = urllib.parse.urlsplit(self.jf.url), urllib.parse.urlsplit(path or '')
        match = re.fullmatch(r'/Audio/([0-9a-fA-F]{32})/stream', url.path)
        if not match or (url.scheme, url.netloc) != (base.scheme, base.netloc):
            return {'item': None}
        iid = match.group(1)
        with self.lock:
            entry = self.metadata.get(iid)
        if not entry or time.monotonic() - entry[0] > 120:
            item = item_view(self.jf.get(f'/Items/{iid}', userId=self.jf.user))
            with self.lock:
                if len(self.metadata) > 100:
                    self.metadata.clear()
                self.metadata[iid] = (time.monotonic(), item)
        else:
            item = entry[1]
        return {'item': item, 'playing': player.is_playing()}

    def artwork(self, iid):
        valid_id(iid)
        if not iid or not self.jf.ready():
            raise ValueError('Artwork unavailable')
        request = urllib.request.Request(f'{self.jf.url}/Items/{iid}/Images/Primary?maxWidth=400&quality=85', headers=self.jf.auth_header())
        with urllib.request.urlopen(request, timeout=8) as response:
            ctype = response.headers.get('Content-Type', '')
            if ctype.split(';')[0] not in ('image/jpeg', 'image/png', 'image/webp'):
                raise ValueError('Artwork unavailable')
            data = response.read(3 * 1024 * 1024 + 1)
            if len(data) > 3 * 1024 * 1024:
                raise ValueError('Artwork is too large')
            return data, ctype
